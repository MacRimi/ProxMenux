#!/usr/bin/env python3
"""Private OCI instance contracts. Does not recreate or update containers."""
from __future__ import annotations

import argparse
import contextlib
import copy
from contextlib import contextmanager
from contextvars import ContextVar
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import unquote
import uuid

from oci_installation_state import command, image_from_archive, private_directory, sha, without_guest_identity
from oci_host_mounts import capture_sources
from oci_accelerators import capture as capture_gpu_devices
from oci_ui import translate, msg_error, msg_ok

ROOT = Path('/usr/local/share/proxmenux/oci/instances')
PVE = Path('/etc/pve')
MARKER = 'proxmenux-instance='
# Stands for the address of the container until the installation knows it.
ADDRESS_MARK = '@CONTAINER_ADDRESS@'
STACK_ADDRESS_MARK = '@STACK_LAN_IP@'
ACTIVE = {'installing', 'assembling', 'updating', 'recovering'}
# Background checks, such as the watchdog's look at a container that just
# stopped, hold the registry for moments; an operation waits this long for them.
OPERATION_WAIT = 30
# The starts the watchdog runs without the registry lock, one mark for each,
# naming the containers it brings up.
WATCHDOG_STARTS = Path('/run/proxmenux/oci-watchdog-starts')
_registry_lock = ContextVar('oci_registry_lock', default=None)
# The user the installer last gave the application, kept when a change made
# in Proxmox that gives it another one is saved before the next operation.
ADOPTED_FROM_IDS = 'application_ids_before_adoption'
# What an installation kept when its start check ran out of time saves to
# be checked again: its inputs and what its start learned.
RESUME = 'install-resume'


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def location(root, vmid):
    if not isinstance(vmid, int) or vmid < 100:
        raise ValueError(translate('Invalid VMID'))
    path = root / str(vmid)
    if path.is_symlink():
        raise ValueError(translate('Unsafe instance directory'))
    return path / 'oci-compose.json'


def _acquire_lock(fd, timeout):
    """Wait only for acquisition; a failure inside the operation is never replayed."""
    deadline = time.monotonic() + max(0, float(timeout))
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.2, remaining))


@contextmanager
def locked(root, timeout=0):
    private_directory(root)
    path = root / '.lock'
    if path.is_symlink():
        raise ValueError(translate('Unsafe registry lock'))
    inherited = os.environ.get('PROXMENUX_INSTANCE_LOCK_FD')
    if inherited:
        fd = int(inherited)
        if os.fstat(fd).st_ino != path.stat().st_ino or os.fstat(fd).st_dev != path.stat().st_dev:
            raise ValueError(translate('Wrong inherited registry lock'))
        with _held_registry_lock(path, fd, timeout):
            yield
    else:
        with path.open('a') as lock:
            os.chmod(path, 0o600)
            with _held_registry_lock(path, lock.fileno(), timeout):
                yield


@contextmanager
def _held_registry_lock(path, fd, timeout):
    _acquire_lock(fd, timeout)
    token = _registry_lock.set((path.resolve(), fd))
    try:
        yield
    finally:
        _registry_lock.reset(token)


class StartRunning(BlockingIOError):
    """The watchdog is starting a container the operation would act on."""


def mark_start(vmid, containers, pid, until):
    """Written by the watchdog before it launches the start of `vmid`, and
    again with the PID of the start; `containers` are the ones that start
    brings up."""
    import oci_operation_notice
    private_directory(WATCHDOG_STARTS)
    path = WATCHDOG_STARTS / f'{int(vmid)}.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'vmid': int(vmid), 'containers': sorted({int(item) for item in containers}),
                                     'process': oci_operation_notice.process(pid), 'until': until}))
    temporary.replace(path)


def clear_start(vmid):
    with contextlib.suppress(OSError):
        (WATCHDOG_STARTS / f'{int(vmid)}.json').unlink()


def watchdog_start(vmids, now=None):
    """The container whose start by the watchdog brings up one of `vmids`,
    or None. A mark counts while the start it names runs, up to its limit."""
    import oci_operation_notice
    now = time.time() if now is None else now
    wanted = {int(vmid) for vmid in vmids}
    try:
        paths = sorted(WATCHDOG_STARTS.glob('*.json'))
    except OSError:
        return None
    for path in paths:
        try:
            mark = json.loads(path.read_text())
            if (wanted & {int(item) for item in mark['containers']} and now < float(mark['until'])
                    and oci_operation_notice.alive(mark['process'])):
                return int(mark['vmid'])
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return None


def await_watchdog_start(vmids, timeout=None):
    """Called under the registry lock, before an operation reads or changes
    `vmids`: no new start of the watchdog begins while it is held, and one
    already running is waited for. StartRunning when it does not end in time.
    A lock left by an interrupted `pct mount` is removed."""
    deadline = time.monotonic() + (OPERATION_WAIT if timeout is None else timeout)
    while (vmid := watchdog_start(vmids)) is not None:
        if time.monotonic() >= deadline:
            raise StartRunning(translate('The watchdog is starting CT {vmid} again. Wait for it to finish and try again.')
                               .format(vmid=vmid))
        time.sleep(1)
    import oci_mount_lock
    for vmid in vmids:
        oci_mount_lock.clear_stale(vmid, command)


def busy_reason(error, default):
    """What an operation that was not started tells."""
    return str(error) if isinstance(error, StartRunning) else default


def registry_lock_fd(root):
    held = _registry_lock.get()
    if held is None or held[0] != (root / '.lock').resolve():
        raise RuntimeError('Candidate installation requires the OCI registry lock')
    return held[1]


def write(path, value):
    private_directory(path.parent)
    if path.is_symlink():
        raise ValueError(translate('Unsafe instance record'))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.compose-')
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump(value, out, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read(root, vmid):
    path = location(root, vmid)
    if path.is_symlink():
        raise ValueError(translate('Unsafe instance record'))
    value = json.loads(path.read_text())
    if value.get('schema_version') != 1 or value.get('vmid') != vmid:
        raise ValueError(translate('Incompatible instance record'))
    uuid.UUID(value['installation_id'])
    return value


def has_contract(root, vmid):
    path = location(root, vmid)
    if path.is_symlink():
        raise ValueError(translate('Unsafe instance record'))
    if path.parent.exists() and not path.parent.is_dir():
        raise ValueError(translate('Incompatible instance directory'))
    return path.exists()


def local_node():
    """The name of this node in Proxmox: the host name without its domain."""
    return socket.gethostname().split('.', 1)[0]


def guest_exists(vmid):
    nodes = Path('/etc/pve/nodes')
    return any(nodes.glob(f'*/lxc/{vmid}.conf')) or any(nodes.glob(f'*/qemu-server/{vmid}.conf'))


def cluster_guests():
    """Every guest of the cluster as {vmid: 'lxc' or 'qemu'}, or None when the
    list cannot be trusted: the cluster filesystem is not mounted, this node
    has no folder in it, or Proxmox does not answer. Every guest would look
    deleted then."""
    node = local_node()
    if not os.path.ismount(PVE) or not (PVE / 'nodes' / node).is_dir():
        return None
    try:
        rows = json.loads(command('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))
        if not isinstance(rows, list):
            return None
        return {int(row['vmid']): row['type'] for row in rows
                if isinstance(row, dict) and row.get('type') in ('lxc', 'qemu')}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def operation_pending(record):
    """Whether an update or recovery of the installation was left halfway: its
    record and backup may still be needed."""
    return bool(record.get('status') in ('updating', 'recovering')
                or record.get('pending_transaction') or record.get('pending_stack_transaction'))


def retire(root, vmid, record):
    """Keep the record in the same directory as history; it no longer owns the VMID."""
    path = location(root, vmid)
    path.replace(path.with_name(f"retired-{record['installation_id']}.json"))
    discard_resume(root, vmid)


def resume_directory(root, vmid):
    return location(root, vmid).parent / RESUME


def discard_resume(root, vmid):
    directory = resume_directory(root, vmid)
    if directory.is_symlink():
        directory.unlink()
    else:
        shutil.rmtree(directory, ignore_errors=True)


# Lines of a configuration that are no setting the installation created.
NOT_CREATED_SETTINGS = ('description', 'digest', 'lock', 'meta', 'parent')


def _created_settings(config):
    """The lines of each setting of the current configuration, by name."""
    text = config.decode(errors='replace') if isinstance(config, bytes) else config
    result = {}
    for line in text.split('\n[', 1)[0].splitlines():
        key, separator, _ = line.partition(':')
        if separator and not key.startswith('#') and key not in NOT_CREATED_SETTINGS:
            result.setdefault(key, []).append(line)
    return result


def settings_changed(before, after):
    """The names of the settings that differ between two configurations."""
    first, second = _created_settings(before), _created_settings(after)
    return sorted(key for key in first.keys() | second.keys() if first.get(key) != second.get(key))


def with_settings_of(config, source, keys):
    """The configuration with these settings as `source` has them."""
    keys = set(keys or ())
    if not keys:
        return config
    wanted = _created_settings(source)
    main, separator, rest = config.partition('\n[')
    lines, placed = [], set()
    for line in main.splitlines():
        key = line.partition(':')[0]
        if key in keys:
            if key not in placed:
                lines.extend(wanted.get(key, []))
                placed.add(key)
            continue
        lines.append(line)
    for key in sorted(keys - placed):
        lines.extend(wanted.get(key, []))
    return '\n'.join(lines) + '\n' + (f'[{rest}' if separator else '')


def _saved_resume(directory, installation_id):
    try:
        saved = json.loads((directory / 'state.json').read_text())
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) and saved.get('installation_id') == installation_id else {}


def keep_resume(root, vmid, installation_id, state, template, deployment):
    """Save what a check of a kept installation needs to finish it as its
    installation would have: the image, read while its archive is still in
    the cache, and the configuration the installation created. A check that
    fails again keeps both as they were first saved."""
    value = read(root, vmid)
    if value.get('installation_id') != installation_id or value.get('status') != 'failed':
        raise ValueError(translate('The record does not belong to this installation'))
    if not isinstance(state, dict) or state.get('installation_id') != installation_id:
        raise ValueError(translate('The saved state of this installation cannot be read'))
    directory = resume_directory(root, vmid)
    if directory.is_symlink():
        raise ValueError(translate('Unsafe instance record'))
    previous = _saved_resume(directory, installation_id)
    state = dict(state)
    state['image'] = previous.get('image')
    if not state['image']:
        try:
            state['image'] = image_from_archive(state['archive']) if state.get('archive') else None
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
            state['image'] = None
    try:
        live = command('pct', 'config', str(vmid)).decode(errors='replace')
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        live = None
    if previous.get('config') and live is not None:
        # What the check found changed in Proxmox is still no setting the
        # installation created; what the check itself changed is.
        state['config'] = with_settings_of(live, previous['config'], previous.get('changed_in_proxmox'))
    else:
        state['config'] = previous.get('config') or live
    write(directory / 'template.json', json.loads(Path(template).read_text()))
    write(directory / 'deployment.json', json.loads(Path(deployment).read_text()))
    write(directory / 'state.json', state)


def resume_state(root, vmid, installation_id=None):
    """The directory of the saved state of a kept installation that can be
    checked again, or None: its record still says it did not complete and
    the state is the one of its installation."""
    try:
        value = read(root, vmid)
        directory = resume_directory(root, vmid)
        if value.get('status') != 'failed' or directory.is_symlink() or not directory.is_dir():
            return None
        state = json.loads((directory / 'state.json').read_text())
        if not all((directory / name).is_file() and not (directory / name).is_symlink()
                   for name in ('template.json', 'deployment.json', 'state.json')):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (not isinstance(state, dict) or state.get('installation_id') != value.get('installation_id')
            or (installation_id and installation_id != value.get('installation_id'))):
        return None
    return directory


def resume_changes(root, vmid, installation_id):
    """The settings changed in Proxmox since the installation was kept, saved
    for its completion: the record keeps the configuration the installation
    created, and the next update or Modify takes them as any change made in
    Proxmox."""
    directory = resume_state(root, vmid, installation_id)
    if directory is None:
        raise ValueError(translate('This installation can no longer be checked again; its container was not modified.'))
    saved = _saved_resume(directory, installation_id)
    changed = []
    if saved.get('config'):
        changed = settings_changed(saved['config'], command('pct', 'config', str(vmid)))
    saved['changed_in_proxmox'] = changed
    write(directory / 'state.json', saved)
    return changed


def release_orphan(root, vmid, replaced=False):
    """A record whose guest no longer exists on any node does not own the VMID:
    a failed install, or a container deleted from the Proxmox UI. With
    `replaced`, the caller proved that the guest now at the VMID is another
    one. An update or recovery left halfway keeps it, because its backup may
    still be needed. The record stays in the same directory as history."""
    path = location(root, vmid)
    if not path.exists():
        return True
    previous = read(root, vmid)
    if operation_pending(previous) or (not replaced and guest_exists(vmid)):
        return False
    retire(root, vmid, previous)
    return True


def held_vmids(root):
    """VMIDs a new installation cannot take from the registry: a record of an
    update or recovery left halfway, or one that cannot be read."""
    held = set()
    try:
        directories = [path for path in root.iterdir() if path.name.isdecimal() and int(path.name) >= 100]
    except FileNotFoundError:
        return held
    for directory in directories:
        vmid = int(directory.name)
        try:
            if has_contract(root, vmid) and operation_pending(read(root, vmid)):
                held.add(vmid)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            held.add(vmid)
    return held


def cluster_vmids(read=None):
    """Every VMID a guest holds in the cluster: VMs and containers, on any node."""
    rows = json.loads((read or command)('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))
    if not isinstance(rows, list) or any(not isinstance(row, dict) or 'vmid' not in row for row in rows):
        raise ValueError(translate('Could not read the cluster VMIDs'))
    return {int(row['vmid']) for row in rows}


def next_free(root, read=None):
    """The VMID Proxmox proposes, stepped past the guests of the cluster and
    past the records the registry still holds. Every new guest takes it: an
    installation, and the stage or probe container of an update."""
    read = read or command
    taken = cluster_vmids(read) | held_vmids(root)
    vmid = max(100, int(read('pvesh', 'get', '/cluster/nextid').strip()))
    while vmid in taken or guest_exists(vmid):
        vmid += 1
    if vmid > 999999999:
        raise ValueError(translate('Could not read the cluster VMIDs'))
    return vmid


def guest_config(vmid):
    """The configuration of the guest at the VMID on any node, VM or
    container; None when there is none."""
    for path in sorted(PVE.glob(f'nodes/*/lxc/{vmid}.conf')) + sorted(PVE.glob(f'nodes/*/qemu-server/{vmid}.conf')):
        try:
            return path.read_text(errors='ignore')
        except FileNotFoundError:
            continue
    return None


def abandon(root, vmid, installation_id, created):
    """The record of an installation that failed. One whose container was
    never created gives the VMID up when another guest took it meanwhile."""
    value = read(root, vmid)
    if installation_id and value.get('installation_id') != installation_id:
        return
    config = None if created else guest_config(vmid)
    if config is not None and f'{MARKER}{value["installation_id"]}' not in config:
        retire(root, vmid, value)
        return
    value.update(status='failed', failed_at=now())
    value.pop('installer', None)
    write(location(root, vmid), value)


def retire_absent(root, vmid):
    """The record left at a VMID a new installation takes: one whose guest is
    gone is retired with what it added to the host, as the orphan sweep
    does. False when it is kept."""
    if not has_contract(root, vmid):
        return True
    if operation_pending(read(root, vmid)) or guest_exists(vmid):
        return False
    import oci_remove
    return oci_remove.retire_absent(root, vmid)


def prepare(root, vmid, template, deployment):
    path = location(root, vmid)
    if not retire_absent(root, vmid):
        raise ValueError(f"VMID {vmid} {translate('belongs to another OCI installation')}")
    deployment = dict(deployment, vmid=vmid)
    value = {'schema_version': 1, 'vmid': vmid, 'installation_id': str(uuid.uuid4()),
             'created_at': now(), 'status': 'installing', 'template': template,
             'deployment': deployment, 'observed': None,
             'automatic_update_enabled': False}
    owner = os.environ.get('PROXMENUX_INSTANCE_LOCK_OWNER', '')
    if owner.isdecimal() and os.environ.get('PROXMENUX_INSTANCE_LOCK_FD'):
        # The installer that holds the registry while it runs: the watchdog
        # knows from it that the registry is not held by an operation on
        # another container.
        import oci_operation_notice
        value['installer'] = oci_operation_notice.process(int(owner))
    write(path, value)
    return value


def fixed_address(ipv4):
    """The address of a fixed IPv4 setting, None for dhcp, manual or host."""
    ipv4 = str(ipv4 or '')
    return ipv4.split('/', 1)[0] if re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}(?:/[0-9]+)?', ipv4) else None


def record_address_templates(deployment, template, record):
    """An installation made before the pattern of a variable built from the
    address of the container was recorded: a variable whose value is still
    that pattern filled with the fixed address the container had gets it,
    so it can follow a new address. Values are not changed."""
    observed = (record.get('observed') or {}).get('config') or ''
    net0 = re.search(r'^net0: (.*)$', observed, re.MULTILINE)
    fields = dict(part.split('=', 1) for part in (net0.group(1) if net0 else '').split(',') if '=' in part)
    previous = [address for address in dict.fromkeys((
        fixed_address(fields.get('ip')), fixed_address((record.get('deployment', {}).get('network') or {}).get('ipv4'))))
        if address]
    patterns = {item.get('name'): item['container_address']
                for item in ((template or {}).get('container_contract') or {}).get('environment') or []
                if isinstance(item.get('container_address'), str) and ADDRESS_MARK in item['container_address']}
    for item in deployment.get('environment', []):
        pattern = patterns.get(item.get('name'))
        if pattern is None or 'address_template' in item:
            continue
        address = next((address for address in previous if item.get('value') == pattern.replace(ADDRESS_MARK, address)),
                       None)
        if address:
            item.update(address_template=pattern, address=address)


def follow_address(deployment, template=None, record=None):
    """Variables built from the address of the container take its new fixed
    address. A variable changed by hand since it was built is left as the
    user wrote it. Returns the names of the variables changed."""
    if record is not None:
        record_address_templates(deployment, template, record)
    address = fixed_address((deployment.get('network') or {}).get('ipv4'))
    if address is None:
        return []
    followed = []
    for item in deployment.get('environment', []):
        template, built = item.get('address_template'), item.get('address')
        if not isinstance(template, str) or ADDRESS_MARK not in template or not isinstance(built, str) or built == address:
            continue
        if item.get('value') == template.replace(ADDRESS_MARK, address):
            # Set to the new address already: it goes on following.
            item['address'] = address
        elif item.get('value') == template.replace(ADDRESS_MARK, built):
            item.update(value=template.replace(ADDRESS_MARK, address), address=address)
            followed.append(item['name'])
    return followed


def follow_stack_addresses(services, records, address_of):
    """Variables of the members of a stack built from the fixed LAN address of
    one of its frontends take the address that frontend has now;
    address_of(vmid) gives it, None without a fixed one. A variable
    changed by hand since it was built is left as the user wrote it. Returns
    the names of the variables changed, by VMID."""
    by_name = {service.get('name'): service for service in services}
    changed = {}
    for service in services:
        record = records.get(int(service['vmid']))
        for name, binding in (service.get('public_environment_bindings') or {}).items():
            target = by_name.get((binding or {}).get('target_service'))
            pattern = (binding or {}).get('value')
            if (record is None or target is None or not isinstance(pattern, str)
                    or pattern.count(STACK_ADDRESS_MARK) != 1):
                continue
            address = address_of(int(target["vmid"]))
            if address is None:
                continue
            for item in record['deployment'].get('environment', []):
                if item.get('name') != name:
                    continue
                # Installed before the address was recorded: the one the
                # frontend was given then.
                built = item.get('frontend_address') or fixed_address(target.get('frontend_ipv4'))
                if built and item.get('value') == pattern.replace(STACK_ADDRESS_MARK, built):
                    if built != address:
                        item['value'] = pattern.replace(STACK_ADDRESS_MARK, address)
                        changed.setdefault(int(service['vmid']), []).append(name)
                    item['frontend_address'] = address
                elif item.get('value') == pattern.replace(STACK_ADDRESS_MARK, address):
                    # Set to the new address already: it goes on following.
                    item['frontend_address'] = address
    return changed


def stale_stack_addresses(services, records, environment_of):
    """The members whose container runs with another value of a variable
    that follows the address of a frontend than the one their record holds,
    such as after the address changed or after an operation that was undone;
    environment_of(vmid) gives the variables of the container. Returns their
    VMIDs."""
    stale = set()
    for service in services:
        vmid = int(service['vmid'])
        record = records.get(vmid)
        bindings = service.get('public_environment_bindings') or {}
        if record is None or not bindings:
            continue
        following = {}
        for item in record['deployment'].get('environment', []):
            pattern = (bindings.get(item.get('name')) or {}).get('value')
            address = item.get('frontend_address')
            if isinstance(pattern, str) and address and item.get('value') == pattern.replace(STACK_ADDRESS_MARK, address):
                following[item['name']] = item['value']
        if following:
            live = environment_of(vmid)
            if any(live.get(name) != value for name, value in following.items()):
                stale.add(vmid)
    return stale


def observe(vmid, installation_id, archive, digest, image=None):
    """Collect evidence before changing the current desired-state contract.
    An installation observed again passes its saved image metadata, since the
    downloaded archive may have been removed."""
    config = command('pct', 'config', str(vmid))
    if identity(config) != installation_id:
        raise ValueError(translate('The container identity does not match'))
    resources = json.loads(command('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))
    node = next(r['node'] for r in resources if r.get('type') == 'lxc' and int(r['vmid']) == vmid)
    api_config = command('pvesh', 'get', f'/nodes/{node}/lxc/{vmid}/config', '--output-format', 'json')
    observed = {
        'config': config.decode(), 'config_sha256': sha(config), 'api_config_sha256': api_hash(api_config),
        'image': image if image is not None else image_from_archive(archive), 'archive_path': archive,
        'resolved_registry_digest': digest}
    sources = capture_sources(config)
    if sources:
        observed['host_bind_sources'] = sources
    gpu = capture_gpu_devices(config)
    if gpu:
        observed['gpu_devices'] = gpu
    return observed


def _saved_image(record, archive, digest):
    """The image this record already read from the same archive."""
    observed = record.get('observed') or {}
    if observed.get('archive_path') != archive or observed.get('resolved_registry_digest') != digest:
        return None
    return observed.get('image') or None


def finish(root, vmid, archive, digest, address=None, created=None):
    """`created` is the configuration the installation left, when it ended
    before its record did."""
    value = read(root, vmid)
    # A kept installation checked again: the image it read when it was kept.
    resumed = resume_state(root, vmid, value['installation_id'])
    saved = _saved_resume(resumed, value['installation_id']) if resumed is not None else {}
    image = None
    if not Path(archive).is_file():
        image = saved.get('image') or _saved_image(value, archive, digest)
    if address:
        # The address the installation gave the application is recorded as the
        # value it is, the way one typed by the user would be, with what it
        # was built from, so it can follow a new address of the container.
        for item in value['deployment'].get('environment', []):
            if ADDRESS_MARK in item['value']:
                item.setdefault('address_template', item['value'])
                item['address'] = address
                item['value'] = item['value'].replace(ADDRESS_MARK, address)
    observed = observe(vmid, value['installation_id'], archive, digest, image)
    changed = saved.get('changed_in_proxmox') if saved.get('config') else None
    if created:
        saved, changed = {'config': created}, settings_changed(created, observed['config'])
    if changed:
        # Settings changed in Proxmox while the installation was kept: the
        # record says what the installation created, so the next operation
        # sees them as changes made in Proxmox and keeps them.
        kept = with_settings_of(observed['config'], saved['config'], changed).encode()
        observed.update(config=kept.decode(), config_sha256=sha(kept))
        observed.pop('api_config_sha256', None)
    value.update(status='assembling' if value['deployment'].get('stack_managed') else 'installed',
                 completed_at=now(), observed=observed)
    value.pop(ADOPTED_FROM_IDS, None)
    value.pop('installer', None)
    value.pop('failed_at', None)
    write(location(root, vmid), value)
    discard_resume(root, vmid)


def publish_stack(root, primary_id, template, deployment, members, configs=None):
    """Preserve each recipe AND a complete, nonrecursive copy in the principal.
    `configs` holds, by VMID, the configuration the installation left."""
    records = {}
    for member in members:
        vmid = int(member['vmid'])
        record = read(root, vmid)
        if identity(command('pct', 'config', str(vmid))) != record['installation_id']:
            raise ValueError(translate('A stack member has a different identity'))
        records[vmid] = record
    if primary_id is not None and primary_id not in records:
        raise ValueError(translate('The main member of the stack is missing'))
    stack_id = records[primary_id]['installation_id'] if primary_id is not None else None
    for member in members:
        vmid = int(member['vmid'])
        record = records[vmid]
        if 'deployment' in member:
            record['deployment'] = copy.deepcopy(member['deployment'])
            record['deployment']['vmid'] = vmid
        record['deployment']['stack_managed'] = primary_id is not None
        write(location(root, vmid), record)
        finish(root, vmid, record['observed']['archive_path'], record['observed']['resolved_registry_digest'],
               created=(configs or {}).get(vmid))
        record = read(root, vmid)
        record['status'] = 'installed'
        if stack_id:
            record['stack_member'] = {'stack_id': stack_id, 'primary_vmid': primary_id, 'name': member['name']}
        records[vmid] = record
    if primary_id is not None:
        recipes = [copy.deepcopy(records[int(m['vmid'])]) for m in members]
        for recipe in recipes:
            recipe.pop('stack', None)
        records[primary_id]['stack'] = {
            'id': stack_id, 'template': copy.deepcopy(template),
            'deployment': copy.deepcopy(deployment), 'members': recipes,
            'reconstruction_requires_volume_verification': True,
        }
        records[primary_id]['stack']['deployment']['services'] = copy.deepcopy(members)
        # Persist recovery recipes first, before publishing member completion.
        write(location(root, primary_id), records[primary_id])
    for vmid, record in records.items():
        if vmid != primary_id:
            write(location(root, vmid), record)


def stack_members_by_vmid(primary):
    return {int(member['vmid']): member for member in (primary.get('stack') or {}).get('members', [])}


def stack_member_matches(primary, saved, current):
    """A VMID can have been reassigned to another installation or stack."""
    link = current.get('stack_member')
    if not isinstance(link, dict) or not str(link.get('primary_vmid')).isdecimal():
        return False
    return (int(link['primary_vmid']) == primary['vmid']
            and link.get('stack_id', primary.get('installation_id')) == primary.get('installation_id')
            and saved.get('installation_id', current.get('installation_id')) == current.get('installation_id'))


def stack_primary(root, record):
    """The record of the main container of the stack `record` belongs to: the
    record itself when it is no member of another one. None when the record
    at the main container's VMID is not the stack the member names: deleted,
    retired, or another installation that took the VMID."""
    member = record.get('stack_member') or {}
    if not member:
        return record
    if not isinstance(member, dict):
        return None
    try:
        primary_id = int(member.get('primary_vmid'))
    except (TypeError, ValueError):
        return None
    if primary_id == record['vmid']:
        return record
    try:
        primary = read(root, primary_id)
    except (OSError, ValueError, KeyError):
        return None
    return primary if primary['installation_id'] == member.get('stack_id') else None


class UpdatesBlocked(ValueError):
    """The application was protected before the operation acquired the lock."""


def updates_blocked(primary):
    """Only the main record owns the switch. A missing setting means the
    installation predates it. A damaged setting is not permission to update."""
    return primary.get('deployment', {}).get('updates_blocked', False) is not False


def require_updates_allowed(root, record):
    """Check under the registry lock, even when called outside the menus."""
    primary = stack_primary(root, record)
    if primary is None:
        raise ValueError(translate('A stack member has a different identity'))
    if updates_blocked(primary):
        raise UpdatesBlocked(translate('Image updates are blocked for this application.'))


def identity(config):
    # Description is URL-escaped by pct; UUID characters remain unchanged.
    text = config.decode()
    try:
        description = json.loads(text).get('description', '')
    except ValueError:
        description = next((line[len('description: '):] for line in text.splitlines()
                            if line.startswith('description: ')), '')
    match = re.search(r'proxmenux-instance=([0-9a-f-]{36})(?![0-9a-f-])', description)
    return match.group(1) if match else None


def native_identity(config, *, strict=False):
    """The Notes of a local PVE config are comments. Never borrow the mark
    of a snapshot or of a pending configuration."""
    current = re.split(rb'(?m)^\[', config, maxsplit=1)[0].decode()
    description = '\n'.join(line[1:] for line in current.splitlines() if line.startswith('#'))
    found = identity(json.dumps({'description': description}).encode())
    if strict and MARKER in description and (not found or description.count(MARKER) != 1):
        raise ValueError('Ambiguous OCI instance marker')
    return found


def _option(options, name):
    return next((item.split('=', 1)[1] for item in options if item.startswith(name + '=')), '')


def _identifying(config):
    """What makes a container this installation's, whatever its Notes or
    hostname say: its disks and mount points, its network devices and the
    image it runs (architecture and OS type)."""
    text = config.decode(errors='ignore') if isinstance(config, bytes) else config
    values = {}
    for line in text.splitlines():
        if line.startswith('['):
            break
        key, separator, value = line.partition(': ')
        if not separator:
            continue
        value = value.strip()
        if key in ('arch', 'ostype'):
            values[key] = value
        elif key == 'rootfs' or re.fullmatch(r'unused[0-9]+', key):
            values[key] = value.split(',', 1)[0]
        elif re.fullmatch(r'mp[0-9]+', key):
            source, *options = value.split(',')
            values[key] = f"{source} mp={_option(options, 'mp')}"
        elif re.fullmatch(r'net[0-9]+', key):
            options = value.split(',')
            values[key] = ' '.join((_option(options, 'name'), _option(options, 'bridge'),
                                    _option(options, 'hwaddr').lower()))
    return values


def _seen_identifying(record, config):
    """What made the container the record saw its own, when the container of
    `config` carries no installation; None otherwise."""
    if identity(config) is not None:
        return None
    observed = (record.get('observed') or {}).get('config')
    if not isinstance(observed, str) or identity(observed.encode()) != record.get('installation_id'):
        return None
    return _identifying(observed) or None


def lost_mark(record, config):
    """Whether a container whose Notes carry no installation, as after they
    were edited, is still the container of this record: its disks, mount
    points, network and image are those the record saw. Its Notes and
    hostname are the user's to change."""
    before = _seen_identifying(record, config)
    return before is not None and before == _identifying(config)


def other_guest(record, config):
    """Whether a container whose Notes carry no installation differs from the
    container the record saw in its disks, mount points, network or image:
    it cannot be taken for the installation's without a person saying so."""
    before = _seen_identifying(record, config)
    return before is not None and before != _identifying(config)


def notes(config):
    """The Notes of a container configuration, as the user wrote them."""
    text = config.decode(errors='ignore') if isinstance(config, bytes) else config
    try:
        value = json.loads(text)
        return (value.get('description') or '') if isinstance(value, dict) else ''
    except ValueError:
        pass
    for line in text.splitlines():
        if line.startswith('['):
            break
        if line.startswith('description: '):
            return unquote(line[len('description: '):])
    return ''


def restore_mark(vmid, installation_id, config):
    """Put the mark of the installation back at the end of the Notes of its
    container, keeping what the user wrote."""
    text = notes(config).rstrip()
    mark = f'<!-- {MARKER}{installation_id} -->'
    subprocess.run(['pct', 'set', str(vmid), '--description', f'{text}\n{mark}' if text else mark],
                   check=True, capture_output=True)


def same_config_except_notes(record, config, ignore_tags=False):
    """Accept a presentation-only note edit, never a changed OCI identity or LXC setting.
    With `ignore_tags`, Proxmox tags may differ too: the operation keeps them as they are.
    The name of the latest snapshot is no setting: taking one changes nothing."""
    previous = record['observed']['config'].encode()
    expected = record['installation_id']
    if identity(previous) != expected or identity(config) != expected:
        return False

    def without_notes(value, recorded=False):
        lines = without_guest_identity(value).splitlines(keepends=True)
        notes = [line for line in lines if line.startswith(b'description: ')]
        if len(notes) != 1:
            return None
        dropped = ((b'description: ', b'tags: ') if ignore_tags else (b'description: ',)) + (b'parent: ',)
        # A lock is never part of the configuration: one recorded while the
        # container was locked for a moment (`pct mount`) is not compared. A
        # lock on the live container still is: something is under way.
        if recorded:
            dropped += (b'lock: ',)
        return b''.join(line for line in lines if not line.startswith(dropped))

    original = without_notes(previous, recorded=True)
    return original is not None and original == without_notes(config)


def changed_settings(record, config, ignore_tags=False):
    """The names of the settings that differ between the saved and the current
    configuration, for an error to say what changed; never their values."""
    def settings(value):
        value = value.decode() if isinstance(value, bytes) else value
        result, section = {}, ''
        for line in value.splitlines():
            if line.startswith('['):
                section = line.strip()
                continue
            key, separator, rest = line.partition(':')
            if not separator or key.startswith('#'):
                continue
            if key in ('description', 'digest', 'meta', 'parent') or (ignore_tags and key == 'tags'):
                continue
            name = f'{section} {key}' if section else key
            result.setdefault(name, []).append(rest.strip())
        return result
    before, after = settings(record['observed']['config']), settings(config)
    before.pop('lock', None)  # As in same_config_except_notes.
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


def save_assembly(root, primary_id, template, deployment, members):
    path = location(root, primary_id).parent / 'stack-assembly.json'
    if path.exists() or path.is_symlink():
        raise ValueError(translate('A pending stack assembly already exists; it is not overwritten'))
    ids = [int(m['vmid']) for m in members]
    if primary_id not in ids or len(set(ids)) != len(ids):
        raise ValueError(translate('Invalid stack members'))
    expected = {str(vmid): read(root, vmid)['installation_id'] for vmid in ids}
    configs = {}
    for vmid in ids:
        # What the installation created, for a registration that is finished later.
        try:
            configs[str(vmid)] = command('pct', 'config', str(vmid)).decode()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass
    import oci_operation_notice
    write(path, {'schema_version': 1, 'primary_vmid': primary_id, 'created_at': now(),
                 'installer': oci_operation_notice.process(),
                 'expected_installation_ids': expected, 'template': template,
                 'deployment': deployment, 'services': members, 'configs': configs})


def _read_assembly(path, primary_id):
    """Recovery and cleanup must agree on every member a journal protects."""
    if path.is_symlink():
        raise ValueError(f"{translate('Unsafe stack assembly')}: {path}")
    try:
        if not path.is_file():
            raise ValueError
        saved = json.loads(path.read_text())
        expected = saved['expected_installation_ids']
        services = saved['services']
        if (saved['schema_version'] != 1 or saved['primary_vmid'] != primary_id
                or not isinstance(services, list) or not isinstance(expected, dict)
                or not isinstance(saved['template'], dict) or not isinstance(saved['deployment'], dict)):
            raise ValueError
        ids = [int(str(m['vmid'])) for m in services]
        if (primary_id not in ids or len(set(ids)) != len(ids) or any(vmid < 100 for vmid in ids)
                or set(expected) != {str(vmid) for vmid in ids}):
            raise ValueError
        for identity in expected.values():
            uuid.UUID(str(identity))
        return saved, ids
    except (KeyError, TypeError, ValueError, RecursionError):
        # A decode or conversion error can contain private journal values.
        raise ValueError(f"{translate('Incompatible stack assembly')}: {path}") from None


def resume_assembly(root, primary_id):
    path = location(root, primary_id).parent / 'stack-assembly.json'
    saved, ids = _read_assembly(path, primary_id)
    records, configs = {}, {}
    for vmid in ids:
        expected = saved['expected_installation_ids'][str(vmid)]
        records[vmid] = read(root, vmid)
        if records[vmid]['installation_id'] != expected:
            raise ValueError(translate('The record of a member was replaced; the assembly is not resumed'))
        configs[vmid] = command('pct', 'config', str(vmid))
        if identity(configs[vmid]) != expected:
            raise ValueError(translate('The container of a member was replaced; the assembly is not resumed'))
    if not _published(records, primary_id):
        publish_stack(root, primary_id, saved['template'], saved['deployment'], saved['services'],
                      {int(member['vmid']): _installed_config(member, saved, records[int(member['vmid'])],
                                                              configs[int(member['vmid'])].decode())
                       for member in saved['services']})
    path.unlink()


def _published(records, primary_id):
    """Whether every record was saved and only the journal was left: what
    was changed in the application since then is not written over."""
    return bool(records[primary_id].get('stack')) and all(
        isinstance(record.get('stack_member'), dict) and record.get('status') not in ('assembling', 'installing', 'failed')
        for record in records.values())


def _installed_config(member, saved, record, live):
    """The configuration a member had when its installation ended. Older
    journals only carry it for some stacks; for the others, the resources
    and mount points that its creation did not leave are changes made in
    Proxmox since then."""
    expected = saved['expected_installation_ids'][str(member['vmid'])]

    def valid(config):
        return isinstance(config, str) and identity(config.encode()) == expected

    configs = saved.get('configs') if isinstance(saved.get('configs'), dict) else {}
    deployment = member.get('deployment') or {}
    for config in (configs.get(str(member['vmid'])), deployment.get('native_config')):
        if valid(config):
            return config
    recorded = (record.get('observed') or {}).get('config')
    if not valid(recorded):
        return live
    planned = {mount.get('container_path') for mount in deployment.get('mounts') or [] if isinstance(mount, dict)}
    created, current = _created_settings(recorded), _created_settings(live)
    changed = [key for key in settings_changed(recorded, live)
               if key in ('memory', 'swap', 'cores', 'cpulimit', 'cpuunits')
               or (re.fullmatch(r'mp[0-9]+', key) and key in current and key not in created
                   and _option(current[key][0].split(','), 'mp') not in planned)]
    return with_settings_of(live, recorded, changed)


def interrupted_assembly(root, vmid):
    """The main VMID of the stack whose registration was interrupted with
    this container in it, or None. One its installer is still saving was not."""
    import oci_operation_notice
    for directory in sorted(root.iterdir()) if root.is_dir() else ():
        journal = directory / 'stack-assembly.json'
        if directory.name.isdecimal() and (journal.is_symlink() or journal.exists()):
            try:
                saved, ids = _read_assembly(journal, int(directory.name))
                if int(vmid) in ids and not oci_operation_notice.alive(saved.get('installer')):
                    return int(directory.name)
            except (OSError, ValueError):
                continue
    return None


def resume_assemblies(root):
    """Finish every registration an interrupted installation left. Only
    records are written: no container is started, stopped or changed. The
    caller holds the registry lock, and an installation keeps it from its
    journal to its last record, so a journal seen here is never in use.
    Returns the VMIDs registered."""
    done = []
    for directory in sorted(root.iterdir()) if root.is_dir() else ():
        if not directory.name.isdecimal() or not (directory / 'stack-assembly.json').is_file():
            continue
        try:
            ids = _read_assembly(directory / 'stack-assembly.json', int(directory.name))[1]
            resume_assembly(root, int(directory.name))
        except (OSError, ValueError, KeyError, TypeError, StopIteration, RuntimeError, subprocess.SubprocessError):
            continue
        done.extend(ids)
    return done


def api_hash(config):
    return sha(json.dumps(json.loads(config), sort_keys=True, separators=(',', ':')).encode())


def unpublished_member(record):
    """A child kept before publication, not a member of a published stack."""
    return (record.get('status') in ('assembling', 'installing', 'failed')
            and (record.get('deployment') or {}).get('stack_managed') is True
            and not (record.get('stack') or record.get('stack_member')))


def pending_assembly_members(root):
    """An interrupted publication can hold members beyond the journal's own VMID."""
    pending = set()
    for directory in root.iterdir():
        if directory.name.isdecimal():
            journal = location(root, int(directory.name)).parent / 'stack-assembly.json'
            if journal.is_symlink() or journal.exists():
                _, ids = _read_assembly(journal, int(directory.name))
                pending.update(ids)
    return pending


def reconcile(root, resources, configs):
    """Caller holds lock and fetched a complete cluster inventory and configs."""
    if not isinstance(resources, list):
        raise ValueError(translate('Invalid Proxmox inventory'))
    for resource in resources:
        if (not isinstance(resource, dict) or resource.get('type') not in ('lxc', 'qemu')
                or not isinstance(resource.get('vmid'), int)):
            raise ValueError(translate('Incomplete or incompatible Proxmox inventory'))
    present = {int(r['vmid']): r for r in resources if r.get('type') in ('lxc', 'qemu')}
    decisions = []
    pending = pending_assembly_members(root)
    # Plan everything before removing anything: malformed records fail closed.
    for directory in sorted(root.iterdir()):
        if not directory.name.isdecimal():
            continue
        vmid = int(directory.name)
        if not has_contract(root, vmid):
            # Orphan cleanup intentionally retains transaction history/backups.
            continue
        value = read(root, vmid)
        row = {'vmid': vmid, 'status': value['status'], 'action': 'keep'}
        if value['status'] in ACTIVE or vmid in pending or value.get('pending_stack_transaction'):
            row['reason'] = 'operation-in-progress'
        elif vmid not in present or present[vmid]['type'] != 'lxc':
            row.update(action='delete', reason='container-absent-or-replaced')
        else:
            config = configs[vmid]
            marker = identity(config)
            if marker and marker != value['installation_id']:
                row.update(action='delete', reason='different-installation')
            elif not marker:
                row['reason'] = 'identity-unconfirmed'
            else:
                row['reason'] = 'matched'
                baseline = (value.get('observed') or {}).get('api_config_sha256')
                row['configuration_changed'] = api_hash(config) != baseline if baseline else None
        decisions.append(row)
        if value.get('stack'):
            row['missing_members'] = [m['vmid'] for m in value['stack']['members']
                                      if m['vmid'] not in present]
            row['replaced_members'] = [m['vmid'] for m in value['stack']['members']
                if m['vmid'] in present and (present[m['vmid']]['type'] != 'lxc' or
                    (m['vmid'] in configs and identity(configs[m['vmid']]) not in (None, m['installation_id'])))]
    for row in decisions:
        if row['action'] == 'delete':
            path = location(root, row['vmid'])
            # What a kept installation saved to be checked again holds its
            # credentials and environment values.
            discard_resume(root, row['vmid'])
            path.unlink()
            # Never recursively delete history, backups, or unexpected files.
            try:
                path.parent.rmdir()
            except OSError:
                pass
    return decisions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    sub = parser.add_subparsers(dest='action', required=True)
    for action in ('prepare', 'complete', 'failed'):
        p = sub.add_parser(action)
        p.add_argument('vmid', type=int)
        if action == 'prepare':
            p.add_argument('--template', required=True)
            p.add_argument('--deployment', required=True)
        if action == 'complete':
            p.add_argument('--archive', required=True)
            p.add_argument('--digest', required=True)
            p.add_argument('--address')
        if action == 'failed':
            p.add_argument('--instance')
            p.add_argument('--not-created', action='store_true')
    keep = sub.add_parser('keep-resume')
    keep.add_argument('vmid', type=int)
    keep.add_argument('--instance', required=True)
    keep.add_argument('--template', required=True)
    keep.add_argument('--deployment', required=True)
    resumable = sub.add_parser('resumable')
    resumable.add_argument('vmid', type=int)
    resumable.add_argument('--instance', required=True)
    sub.add_parser('reconcile')
    sub.add_parser('next-free')
    sub.add_parser('in-use').add_argument('vmid', type=int)
    resume = sub.add_parser('resume-stack-recording')
    resume.add_argument('vmid', type=int)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error(translate('Root privileges are required'))
    # Read-only questions about VMIDs, asked before the registry lock is taken.
    if args.action == 'in-use':
        return 3 if guest_exists(args.vmid) else 0
    if args.action == 'next-free':
        try:
            print(next_free(args.root))
            return 0
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            with contextlib.redirect_stdout(sys.stderr):
                msg_error(translate('Could not read the cluster VMIDs'))
            return 1
    try:
        with locked(args.root, timeout=OPERATION_WAIT):
            if args.action == 'resume-stack-recording':
                resume_assembly(args.root, args.vmid)
                msg_ok(translate('Stack records saved; no container was reinstalled.'))
            elif args.action == 'prepare':
                value = prepare(args.root, args.vmid, json.loads(Path(args.template).read_text()),
                                json.loads(Path(args.deployment).read_text()))
                print(value['installation_id'])
            elif args.action == 'complete':
                finish(args.root, args.vmid, args.archive, args.digest, args.address)
            elif args.action == 'failed':
                abandon(args.root, args.vmid, args.instance, not args.not_created)
            elif args.action == 'keep-resume':
                keep_resume(args.root, args.vmid, args.instance, json.loads(sys.stdin.read()),
                            args.template, args.deployment)
            elif args.action == 'resumable':
                changed = resume_changes(args.root, args.vmid, args.instance)
                if changed:
                    print(', '.join(changed))
            else:
                resources = json.loads(command('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))
                configs = {}
                wanted = set()
                for directory in args.root.iterdir():
                    if directory.name.isdecimal():
                        if not has_contract(args.root, int(directory.name)):
                            continue
                        record = read(args.root, int(directory.name))
                        wanted.add(record['vmid'])
                        wanted.update(m['vmid'] for m in record.get('stack', {}).get('members', []))
                for r in resources:
                    if r.get('type') == 'lxc' and int(r['vmid']) in wanted:
                        configs[int(r['vmid'])] = command('pvesh', 'get', f"/nodes/{r['node']}/lxc/{r['vmid']}/config", '--output-format', 'json')
                # pvesh JSON contains the description and all repeated LXC entries.
                print(json.dumps(reconcile(args.root, resources, configs), indent=2))
        return 0
    except (OSError, ValueError, KeyError, StopIteration, RuntimeError, subprocess.TimeoutExpired) as exc:
        # stdout carries data read by the installers; the error goes to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            msg_error(f"{translate('The instance record operation did not complete; no container was modified.')} ({exc})")
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
