#!/usr/bin/env python3
"""Add, change or remove the paths and devices of one member of an installed
multi-container application, without rebuilding any of its containers."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import oci_accelerators as accelerators
import oci_gpu_devices as gpu_devices
import oci_host_mounts as host_mounts
import oci_instance_reconcile as reconcile
import oci_instance_transaction as transaction
import oci_instances as instances
import oci_mount_idmap as mount_idmap
import oci_native_modify as native_modify
import oci_nested_mounts
import oci_stack_adapters as adapters
import oci_stack_replay as replay
import oci_usb_passthrough as usb_passthrough
from oci_ui import msg_error, msg_info, msg_info2, msg_ok, msg_warn, translate

CONVERTERS = adapters.converters()


VARIABLE_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def run(*command):
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or ['']
        raise RuntimeError(f"{' '.join(command[:3])}: {detail[0]}")
    return result.stdout


def entries(vmid, prefix):
    """The `prefix`N lines of the container configuration, in order."""
    result = {}
    for line in run('pct', 'config', str(vmid)).splitlines():
        key, separator, value = line.partition(': ')
        if separator and re.fullmatch(prefix + '[0-9]+', key):
            result[key] = value
    return result


def options(value):
    return dict(part.split('=', 1) for part in value.split(',')[1:] if '=' in part)


def free_key(vmid, prefix):
    used = entries(vmid, prefix)
    return next(f'{prefix}{index}' for index in range(256) if f'{prefix}{index}' not in used)


def device_path(value):
    fields = dict(part.split('=', 1) for part in value.split(',') if '=' in part)
    return fields.get('path') or value.split(',', 1)[0]


def settings_of(changes):
    """The resources and variables of a change, empty when it asks for none."""
    environment = {'set': {}, 'unset': [], **(changes.get('environment') or {})}
    return changes.get('resources') or {}, environment


def validate_settings(changes):
    """The resources and variables asked for, refused before anything changes."""
    resources, environment = settings_of(changes)
    for key, value in resources.items():
        minimum = {'cores': 1, 'memory_mb': 64, 'swap_mb': 0}.get(key)
        if minimum is None or isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{translate('Invalid resource value:')} {key}")
    for name, value in environment['set'].items():
        if not VARIABLE_NAME.fullmatch(name) or not isinstance(value, str) \
                or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError(translate('The value contains an unsupported character'))
    for name in environment['unset']:
        if not VARIABLE_NAME.fullmatch(name) or name in environment['set']:
            raise ValueError(translate('The value contains an unsupported character'))


def settings_values(record, config, changes):
    """The Proxmox settings that carry the requested resources and variables,
    with the values an adapter derives from them."""
    values = {}
    cfg = transaction.settings(config)
    resources, environment = settings_of(changes)
    if 'cores' in resources:
        # A container limited by CPU time keeps that kind of limit.
        values['cpulimit' if 'cpulimit' in cfg and 'cores' not in cfg else 'cores'] = resources['cores']
    if 'memory_mb' in resources:
        values['memory'] = resources['memory_mb']
    if 'swap_mb' in resources:
        values['swap'] = resources['swap_mb']
    wanted = dict(environment['set'])
    profile = record['deployment'].get('replay_profile') or {}
    # A derived variable the user set with a plain lxc.environment line keeps
    # that value: a copy in env would outlive the line.
    derived = {name: source for name, source in adapters.derived(profile.get('adapter'), profile.get('role')).items()
               if source in resources}
    plain = accelerators.plain_environment(config, record['deployment']) if derived else {}
    for name, source in derived.items():
        if name not in plain:
            wanted.setdefault(name, str(resources[source]))
    if wanted or environment['unset']:
        current = native_modify.environment(config)
        env = native_modify.edited_environment(current, record['observed'].get('image'), wanted, environment['unset'])
        if env != current:
            values['env'] = native_modify.encode_environment(env)
    return values


def refuse_plain_environment(vmid, changes, record=None):
    """A variable the user set in Proxmox with a plain lxc.environment line
    is changed in that line: LXC applies it after the variables this edit
    writes, which cannot remove it."""
    _, environment = settings_of(changes)
    names = set(environment['set']) | set(environment['unset'])
    if not names:
        return
    plain = accelerators.plain_environment(run('pct', 'config', str(vmid)), (record or {}).get('deployment'))
    taken = sorted(names & plain.keys())
    if taken:
        raise ValueError(f"{translate('These variables are set in Proxmox with an lxc.environment line. Change or remove that line in Proxmox; nothing was changed:')} "
                         f"{', '.join(taken)}")


def recorded_usb(record):
    return [device for device in (record or {}).get('deployment', {}).get('devices', [])
            if usb_passthrough.recorded(device)]


def validate(vmid, changes, record=None):
    """Everything that can be refused is refused before the container stops.
    Returns the mount point key of each path to remove or change, as found
    now, so a path removed and added again is never taken for the other."""
    validate_settings(changes)
    refuse_plain_environment(vmid, changes, record)
    usb = {device.get('id'): device for device in recorded_usb(record)}
    mounts = {options(value).get('mp'): (key, value) for key, value in entries(vmid, 'mp').items()}
    devices = {device_path(value): key for key, value in entries(vmid, 'dev').items()}
    for path in changes['remove_mounts']:
        if path not in mounts:
            raise ValueError(f"{translate('The path to remove is not mounted:')} {path}")
    for path in changes['remove_devices']:
        # A USB device passed by its identity is named by its id.
        if path.startswith('usb:') and path[4:] in usb:
            continue
        if path not in devices:
            raise ValueError(f"{translate('The device to remove is not attached:')} {path}")
    for path, change in changes.get('change_mounts', {}).items():
        if path not in mounts or path in changes['remove_mounts']:
            raise ValueError(f"{translate('The path to change is not mounted:')} {path}")
        if set(change) - {'source', 'read_only'}:
            raise ValueError(f"{translate('Unsupported change of a path:')} {path}")
        if 'source' in change:
            if not mounts[path][1].split(',', 1)[0].startswith('/'):
                raise ValueError(f"{translate('Only a path mounted from the host can change its directory:')} {path}")
            host_mounts.validate_source(host_mounts.valid_path(change['source']), allow_missing=True)
            host_mounts.refuse_unmounted(change['source'])
    kept = [path for path in mounts if path not in changes['remove_mounts']]
    for mount in changes['add_mounts']:
        target = host_mounts.valid_path(mount['container_path'])
        if any(target == other or target.startswith(other.rstrip('/') + '/')
               or other.startswith(target.rstrip('/') + '/') for other in kept):
            raise ValueError(f"{translate('The custom path overlaps another mount')}: {target}")
        kept.append(target)
        if mount['type'] == 'managed-volume':
            if not isinstance(mount.get('size_gb'), int) or mount['size_gb'] < 1 \
                    or not re.fullmatch(r'[A-Za-z0-9_-]+', mount.get('source') or ''):
                raise ValueError(f"{translate('Invalid volume size:')} {target}")
        elif mount['type'] == 'host-bind':
            host_mounts.validate_source(mount['source'], allow_missing=True)
            host_mounts.refuse_unmounted(mount['source'])
        else:
            raise ValueError(f"{translate('Unsupported mount type:')} {mount['type']}")
    usb_kept = [device for device in usb.values() if f"usb:{device.get('id')}" not in changes['remove_devices']]
    for device in changes['add_devices']:
        if usb_passthrough.recorded(device):
            identity = (device.get('usb'), device.get('serial_link'), bool(device.get('tree')))
            if any((other.get('usb'), other.get('serial_link'), bool(other.get('tree'))) == identity
                   for other in usb_kept):
                raise ValueError(f"{translate('This device is already attached')}: {device.get('container_path')}")
            usb_kept.append(device)
            # Its record must be one the container lines can come from.
            usb_passthrough.lines({'devices': usb_kept})
            continue
        path = device.get('host_path')
        if device.get('kind') != 'character-device' or not (
                gpu_devices.gpu_path(path) or gpu_devices.peripheral_path(path)):
            raise ValueError(f"{translate('Device outside the supported profiles; NVIDIA and device trees require another profile')}: {path}")
        if path in devices and path not in changes['remove_devices']:
            raise ValueError(f"{translate('This device is already attached')}: {path}")
        gpu_devices.snapshot(path)
    check_room(changes)
    return {'remove': {path: mounts[path][0] for path in changes['remove_mounts']},
            'change': {path: mounts[path][0] for path in changes.get('change_mounts', {})}}


def creatable(path):
    """Whether a host directory is there or can be created."""
    path = Path(path)
    if path.exists():
        return True
    parent = path.parent
    while not parent.exists():
        parent = parent.parent
    return parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)


def check_room(changes):
    """Before the container stops: each new volume goes to a storage active on
    this node, with room for it on a thick LVM, which takes its full size at
    once, and each new host directory can be created."""
    volumes = [mount for mount in changes['add_mounts'] if mount['type'] == 'managed-volume']
    free = None
    if volumes:
        try:
            free = transaction.storages_free()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            transaction.log(f'room for the new volumes not checked: {error}')
    if free is not None:
        needed = {}
        for mount in volumes:
            if mount['source'] not in free:
                raise ValueError(f"{translate('The chosen storage is unavailable for this purpose.')} {mount['source']}")
            needed[mount['source']] = needed.get(mount['source'], 0) + mount['size_gb'] * 1024 ** 3
        for storage, amount in sorted(needed.items()):
            if free[storage][0] == 'lvm' and amount > free[storage][1]:
                raise ValueError(translate('Not enough free space on {storage}. Free some space or select another '
                                           'storage.').format(storage=storage))
    sources = [mount['source'] for mount in changes['add_mounts'] if mount['type'] == 'host-bind']
    sources += [change['source'] for change in changes.get('change_mounts', {}).values() if 'source' in change]
    for source in sources:
        if not creatable(source):
            raise ValueError(f"{translate('The container is not modified because a host directory is not available:')} {source}")


def host_id(text, kind, value, unprivileged):
    """The host ID a container ID has: through the lxc.idmap lines set in
    Proxmox when there are any, else the standard map of the container."""
    ranges = []
    for line in text.splitlines():
        fields = line.partition(':')[2].split() if line.startswith('lxc.idmap:') else []
        if len(fields) == 4 and fields[0] in 'ug' and all(field.isdigit() for field in fields[1:]):
            ranges.append((fields[0], *map(int, fields[1:])))
    for map_kind, inside, outside, count in ranges:
        if map_kind == kind and inside <= value < inside + count:
            return outside + value - inside
    return value + (100000 if unprivileged else 0)


def directory_owner(record, config):
    """The host owner of a directory Modify creates: the application user of
    the member, as the installer resolves it, through the user map of the
    container. The variables are those of the container now, as `config`
    shows them after this Modify set its own."""
    unprivileged = str(transaction.settings(config).get('unprivileged', '0')).strip() == '1'
    text = config.decode() if isinstance(config, bytes) else str(config)
    try:
        deployment = dict(record['deployment'])
        try:
            # Plain lxc.environment lines of the user are variables too.
            variables = accelerators.with_plain_environment(text, deployment).decode()
        except ValueError:
            variables = text
        if any(line.startswith(('env: ', 'lxc.environment.runtime: ')) for line in variables.splitlines()):
            live = native_modify.environment(variables.encode())
            deployment['environment'] = [{'name': name, 'value': value} for name, value in live.items()]
        uid, gid = mount_idmap.application_ids(deployment, record.get('template'), config)
    except (ValueError, KeyError, TypeError, AttributeError):
        uid, gid = 0, 0
    return host_id(text, 'u', uid, unprivileged), host_id(text, 'g', gid, unprivileged)


def host_directory(path, owner=(100000, 100000), target='', writable=True):
    """A host directory for a path, created for the application user when
    missing. One that is there keeps its owner, and a warning when the
    application cannot write to it."""
    source = Path(path)
    if not source.exists():
        source.mkdir(parents=True)
        if host_mounts.give(source, *owner, 0o775):
            return source
    if writable and host_mounts.unwritable(str(source), *owner, target):
        msg_warn(host_mounts.unwritable_warning(str(source), *owner))
    return source


def new_progress():
    """What a Modify has changed so far: the keys it set or deleted, the
    volumes and host directories it created, the volumes of removed paths
    still kept as unused, and whether it rewrote the USB lines."""
    return {'values': set(), 'keys': set(), 'created': [], 'detached': [], 'directories': [], 'usb': False}


def new_directory(path, progress):
    """Note the first directory of `path` that is not there yet, before it is
    created, so a failure removes what it created, and only while empty."""
    path = Path(path)
    if path.exists():
        return
    top = path
    while not top.parent.exists():
        top = top.parent
    progress['directories'].append((str(path), str(top)))


def remove_new_directories(progress):
    for path, top in reversed(progress['directories']):
        current = Path(path)
        while True:
            try:
                current.rmdir()
            except OSError:
                break
            if str(current) == top:
                break
            current = current.parent


def apply(vmid, changes, owner=(100000, 100000), targets=None, progress=None):
    """Removals first, each by the key validate found, then changes and
    additions. The volume of a removed path is only detached: it is deleted
    once the new configuration is saved, so a failure can still give it back."""
    if targets is None:
        mounts = {options(value).get('mp'): key for key, value in entries(vmid, 'mp').items()}
        targets = {'remove': {path: mounts[path] for path in changes['remove_mounts']},
                   'change': {path: mounts[path] for path in changes.get('change_mounts', {})}}
    progress = new_progress() if progress is None else progress
    for path in changes['remove_mounts']:
        key = targets['remove'][path]
        source = entries(vmid, 'mp')[key].split(',', 1)[0]
        progress['keys'].add(key)
        run('pct', 'set', str(vmid), '--delete', key)
        if not source.startswith('/'):
            progress['detached'].append(source)
        msg_ok(f"{translate('Path removed:')} {path}")
    for path in changes['remove_devices']:
        if path.startswith('usb:'):
            continue
        key = next(key for key, value in entries(vmid, 'dev').items() if device_path(value) == path)
        progress['keys'].add(key)
        run('pct', 'set', str(vmid), '--delete', key)
        msg_ok(f"{translate('Device removed:')} {path}")
    for path, change in changes.get('change_mounts', {}).items():
        key = targets['change'][path]
        source, *fields = entries(vmid, 'mp')[key].split(',')
        if 'source' in change:
            read_only = change['read_only'] if 'read_only' in change else 'ro=1' in fields
            new_directory(change['source'], progress)
            source = str(host_directory(change['source'], owner, path, not read_only))
        elif change.get('read_only') is False and source.startswith('/') and Path(source).is_dir():
            host_directory(source, owner, path)
        if 'read_only' in change:
            fields = [field for field in fields if not field.startswith('ro=')]
            if change['read_only']:
                fields.append('ro=1')
        progress['keys'].add(key)
        run('pct', 'set', str(vmid), '--' + key, ','.join([source, *fields]))
        msg_ok(f"{translate('Path changed:')} {path}")
    for mount in changes['add_mounts']:
        target = mount['container_path']
        if mount['type'] == 'managed-volume':
            value = f"{mount['source']}:{mount['size_gb']},mp={target},backup=1"
        else:
            new_directory(mount['source'], progress)
            value = f"{host_directory(mount['source'], owner, target, not mount.get('read_only'))},mp={target},backup=0"
        if mount.get('read_only'):
            value += ',ro=1'
        key = free_key(vmid, 'mp')
        progress['keys'].add(key)
        run('pct', 'set', str(vmid), '--' + key, value)
        if mount['type'] == 'managed-volume':
            progress['created'].append(entries(vmid, 'mp')[key].split(',', 1)[0])
        msg_ok(f"{translate('Path added:')} {target}")
    for device in changes['add_devices']:
        if usb_passthrough.recorded(device):
            continue
        path = device['host_path']
        value = (f"path={path},mode={device.get('mode', '0660')},"
                 f"deny-write={'1' if device.get('deny_write') else '0'},gid={os.stat(path).st_gid}")
        key = free_key(vmid, 'dev')
        progress['keys'].add(key)
        run('pct', 'set', str(vmid), '--' + key, value)
        msg_ok(f"{translate('Device added:')} {path}")
    if changes['add_mounts'] or changes['remove_mounts'] or changes.get('change_mounts'):
        oci_nested_mounts.follow(vmid)
    return progress


def delete_detached(vmid, volumes):
    """The volumes of the removed paths, as confirmed: a detached disk would be
    destroyed with the container on its next update anyway."""
    for volume in volumes:
        key = next((key for key, value in entries(vmid, 'unused').items() if value == volume), None)
        if key:
            run('pct', 'set', str(vmid), '--delete', key)


def config_values(config):
    text = config.decode() if isinstance(config, bytes) else config
    return dict(line.split(': ', 1) for line in text.split('\n[', 1)[0].splitlines() if ': ' in line)


def undo(vmid, installation_id, before, progress):
    """Put back what a failed Modify changed, as the configuration saved
    before it shows it, and delete only the volumes it created. A volume of
    a removed path is attached again; Proxmox then drops it from the unused
    ones. Returns the keys that could not be put back."""
    failed = []
    original = config_values(before)
    if progress['values']:
        try:
            now = instances.command('pct', 'config', str(vmid))
            current = config_values(now)
            restore = {key: original[key] for key in progress['values']
                       if key in original and key != 'env' and current.get(key) != original[key]}
            remove = [key for key in progress['values'] if key not in original and key != 'env' and key in current]
            env = native_modify.environment(before)
            if 'env' in progress['values'] and env != native_modify.environment(now):
                if env:
                    restore['env'] = native_modify.encode_environment(env)
                elif native_modify.environment(now):
                    remove.append('env')
            if restore or remove:
                native_modify.set_config(vmid, installation_id, now, restore, remove)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            failed += sorted(progress['values'])
    for key in sorted(progress['keys']):
        try:
            current = config_values(run('pct', 'config', str(vmid)))
            if key in original:
                if current.get(key) != original[key]:
                    run('pct', 'set', str(vmid), '--' + key, original[key])
            elif key in current:
                run('pct', 'set', str(vmid), '--delete', key)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            failed.append(key)
    try:
        for key, value in entries(vmid, 'unused').items():
            if value in progress['created']:
                try:
                    run('pct', 'set', str(vmid), '--delete', key)
                except RuntimeError:
                    failed.append(key)
        if any(key.startswith('mp') for key in progress['keys']):
            oci_nested_mounts.follow(vmid)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        failed.append('lxc.mount.entry')
    remove_new_directories(progress)
    return failed


def usb_name(device):
    if device.get('serial_link'):
        return device['serial_link']
    usb = device.get('usb') or {}
    return f"USB {usb.get('vendor', '')}:{usb.get('product', '')}" if usb else 'USB'


def apply_usb(root, vmid, changes):
    """The USB devices passed by their identity: their record is where they
    live, and from it come the lines of the container and its udev rule."""
    removed = {path[4:] for path in changes['remove_devices'] if path.startswith('usb:')}
    added = [device for device in changes['add_devices'] if usb_passthrough.recorded(device)]
    if not removed and not added:
        return
    record = instances.read(root, vmid)
    plan = record['deployment']
    kept = [device for device in plan.get('devices', [])
            if not (usb_passthrough.recorded(device) and device.get('id') in removed)]
    taken = {device.get('id') for device in kept}
    for device in added:
        base, number = device['id'], 2
        while device['id'] in taken:
            device['id'], number = f'{base}-{number}', number + 1
        taken.add(device['id'])
    plan['devices'] = kept + added
    usb_passthrough.apply(vmid, plan, record['installation_id'])
    instances.write(instances.location(root, vmid), record)
    for device in added:
        msg_ok(f"{translate('Device added:')} {usb_name(device)}")
    for device_id in sorted(removed):
        msg_ok(f"{translate('Device removed:')} {device_id}")


def recorded_mounts(config):
    """The mounts of a member as its installation recorded them."""
    result = []
    for key, value in transaction.settings(config.encode()).items():
        if not re.fullmatch(r'mp[0-9]+', key):
            continue
        source = value.split(',', 1)[0]
        mount = options(value)
        result.append({'container_path': mount['mp'], 'source': source,
                       'type': 'host-bind' if source.startswith('/') else 'managed-volume',
                       'backup': mount.get('backup') == '1', 'read_only': mount.get('ro') == '1',
                       'existing_volume': True})
    return result


def declared_paths(record):
    return {volume.get('container_path') for volume in
            ((record.get('template') or {}).get('container_contract') or {}).get('volumes', [])}


def mark_extra(previous, mounts, declared):
    """A path added after the installation, through Modify or in Proxmox, is
    an extra one and can be removed again; a path the recipe declares never is."""
    known = {mount.get('container_path'): mount for mount in previous}
    for mount in mounts:
        before = known.get(mount['container_path'])
        if (before.get('custom') if before else mount['container_path'] not in declared):
            mount['custom'] = True
    return mounts


def out_of_date(mount, value):
    """Whether a recorded mount no longer says where its mount point is
    mounted from or whether it is read-only."""
    source = value.split(',', 1)[0]
    if (mount.get('type') == 'host-bind') != source.startswith('/'):
        return True
    if source.startswith('/'):
        if not transaction.same_directory(source, mount.get('source') or ''):
            return True
    elif not source.startswith(f"{mount.get('source')}:"):
        return True
    return (options(value).get('ro', '0') == '1') != bool(mount.get('read_only'))


def current_mounts(vmid, plan, previous_config, config, declared):
    """The mounts of a member as Proxmox has them now. A path that was there
    takes from its mount point where it is mounted from and how, as an
    adoption does, and keeps what only the record knows of it."""
    known = {mount['container_path']: mount for mount in plan.get('mounts', [])}
    before = {options(value).get('mp'): value for key, value in config_values(previous_config).items()
              if re.fullmatch(r'mp[0-9]+', key)}
    unprivileged = reconcile.is_unprivileged(transaction.settings(config.encode()))
    result = []
    for key, value in entries(vmid, 'mp').items():
        path = options(value).get('mp')
        mount = known.get(path)
        if mount is None:
            mount = reconcile._mount(key, value, vmid, unprivileged)
        elif before.get(path) != value or out_of_date(mount, value):
            holder = {'mounts': [copy.deepcopy(mount)]}
            mount = reconcile._storage_change(key, value, holder, vmid, unprivileged) or holder['mounts'][0]
        result.append(mount)
    return mark_extra(plan.get('mounts', []), result, declared)


def register(root, vmid, restored=False):
    """Record the member as it is now, the way a stack update leaves it, and
    refresh the copy its main container keeps. A `restored` one can be on
    another host, whose shared directories are its own."""
    record = instances.read(root, vmid)
    refresh_member(record, vmid, restored)
    instances.write(instances.location(root, vmid), record)
    snapshot(root, vmid)


def refresh_member(record, vmid, restored=False):
    """Observe and validate a member without publishing its new contract."""
    previous = record['observed']
    record['observed'] = instances.observe(vmid, record['installation_id'], previous['archive_path'],
                                           previous['resolved_registry_digest'], previous['image'])
    if not restored:
        host_mounts.keep_recorded(previous, record['observed'])
        accelerators.keep_recorded(previous, record['observed'])
    plan = record['deployment']
    previous_mounts = copy.deepcopy(plan.get('mounts', []))
    declared = declared_paths(record)
    adapter = (plan.get('replay_profile') or {}).get('adapter')
    if adapter in CONVERTERS:
        if 'native_config' in plan:
            plan['native_config'] = record['observed']['config']
            if 'member_replay_projection' in plan:
                plan['member_replay_projection'] = replay.normalize(record)
            plan['mounts'] = recorded_mounts(record['observed']['config'])
        else:
            converted = CONVERTERS[adapter](record)
            plan['mounts'] = converted['deployment']['mounts']
            plan['devices'] = converted['deployment'].get('devices', [])
            # The paths an update must find are the ones mounted now.
            record['template']['container_contract']['volumes'] = \
                converted['template']['container_contract']['volumes']
        mark_extra(previous_mounts, plan['mounts'], declared)
        # The stack must stay updatable with what was just changed.
        CONVERTERS[adapter](record)
    else:
        plan['mounts'] = current_mounts(vmid, plan, previous.get('config') or '',
                                        record['observed'].get('config') or '', declared)
        attached = {device_path(value): (key, value) for key, value in entries(vmid, 'dev').items()}
        kept = [device for device in plan.get('devices', [])
                if device.get('kind', 'character-device') not in ('character-device', 'block-device')
                or device.get('host_path') in attached]
        listed = {device.get('host_path') for device in kept}
        plan['devices'] = kept + [reconcile._device(key, value) for path, (key, value) in attached.items()
                                  if path not in listed and gpu_devices.known_path(path)]


def adopt(root, vmid):
    """Take into the record what was changed in Proxmox on a member, so an
    operation on the stack keeps it. The caller holds the registry lock."""
    record = instances.read(root, vmid)
    config = instances.command('pct', 'config', str(vmid))
    details = []
    if oci_nested_mounts.stale(config):
        # A path changed in Proxmox leaves behind the line of its old directory.
        if instances.identity(config) != record['installation_id']:
            raise ValueError(translate('The container identity changed; nothing was adopted'))
        reconcile.refuse_pending(vmid)
        if oci_nested_mounts.idmapped_overlays(config):
            raise ValueError(translate('An ID-mapped mount is shadowed by a recursive bind. Revert the manual mapping and apply it through OCI Modify.'))
        oci_nested_mounts.follow(vmid)
        config = instances.command('pct', 'config', str(vmid))
    if not instances.same_config_except_notes(record, config, ignore_tags=True):
        reconcile.refuse_pending(vmid)
        if (record['deployment'].get('replay_profile') or {}).get('adapter') in CONVERTERS:
            details = record_member(root, vmid)
        else:
            proposal = reconcile.propose(record, config, member=True)
            if proposal:
                reconcile.commit_locked(root, vmid, proposal, member=True)
                snapshot(root, vmid)
                details = proposal['details']
    if details:
        msg_ok(f"{translate('Changes made in Proxmox kept in the application record')}: CT {vmid}")
        for line in details:
            msg_info2(line)
            transaction.log(f'adopted from Proxmox: CT {vmid}: {line}')
    rebind_job(root, vmid)


def rebind_job(root, vmid):
    """A completed job runs once for the configuration its container has, and
    the start hook of the main container checks that binding. When the
    configuration changes, the binding follows it and the job runs again on
    the next start of the application. Returns whether it changed."""
    import oci_compose_jobs as compose_jobs
    import oci_stack_native as stack_native
    record = instances.read(root, vmid)
    member = record.get('stack_member')
    primary_id = member.get('primary_vmid') if isinstance(member, dict) else None
    if primary_id in (None, vmid) or record.get('pending_transaction') or record.get('pending_stack_transaction'):
        return False
    primary = instances.read(root, primary_id)
    services = primary.get('stack', {}).get('deployment', {}).get('services', [])
    service = next((service for service in services if service.get('vmid') == vmid
                    and (service.get('healthcheck') or {}).get('type') == 'completed'), None)
    if service is None:
        return False
    timeout = service['healthcheck'].get('timeout_seconds', 300)
    check = {'type': 'completed', 'timeout_seconds': timeout,
             'job': compose_jobs.job_spec_from_record(record, instances.command('pct', 'config', str(vmid)), timeout)}
    if service['healthcheck'] == check:
        return False
    path = stack_native.hook_contract_path(primary_id)
    previous = json.loads(path.read_text())
    contract = copy.deepcopy(previous)
    for item in contract.get('dependencies') or []:
        if item.get('vmid') == vmid:
            item['healthcheck'] = check
    service['healthcheck'] = check
    stack_native.write_hook_contract(path, contract)
    try:
        instances.write(instances.location(root, primary_id), primary)
    except BaseException:
        stack_native.write_hook_contract(path, previous)
        raise
    try:
        compose_jobs.forget_completed(vmid, record['installation_id'])
    except (compose_jobs.JobError, OSError) as error:
        transaction.log(f'completion of the job of CT {vmid} kept: {error}')
    transaction.log(f'completed job of CT {vmid} bound to its current configuration')
    msg_info2(f"{translate('The job of this container runs again on the next start of the application:')} CT {vmid}")
    return True


def record_member(root, vmid):
    """Take the member as it is now into its record: its settings through the
    common adoption every container uses, then what its adapter reads itself.
    Returns what the common adoption took."""
    record = instances.read(root, vmid)
    details = adopt_member_settings(record, instances.command('pct', 'config', str(vmid)))
    if details is not None:
        instances.write(instances.location(root, vmid), record)
    register(root, vmid)
    return details or []


def adopt_member_settings(record, config):
    """Adopt the common settings into `record`. Returns what was taken, or
    None when the member's adapter reads its own configuration instead."""
    plan = record['deployment']
    cards = adopt_member_nvidia(record, config)
    # A member an adapter installed and no stack update has rebuilt yet is
    # read from its native configuration by the adapter itself. Any other is
    # rebuilt from its record, so what changed goes into it first.
    if not ((plan.get('replay_profile') or {}).get('adapter') in CONVERTERS and 'native_config' in plan):
        keys = (transaction.settings(record['observed']['config'].encode()).keys()
                | transaction.settings(config).keys())
        before = copy.deepcopy(record)
        details = reconcile.adopt_settings(record, config, plan,
                                           owned=[key for key in keys if reconcile.MOUNT_OR_DEVICE.fullmatch(key)])
        transaction.remember_application_ids(before, record)
        return details + cards
    return cards or None


def adopt_member_nvidia(record, config):
    """The NVIDIA cards taken out of a member or given back in Proxmox, which
    its configuration alone does not tell from one the host got later. An
    installation of an adapter has no device entry to keep them."""
    plan = record['deployment']
    before, now = (reconcile.nvidia_lines(transaction.settings(value))
                   for value in (record['observed']['config'].encode(), config))
    if before == now:
        return []
    if not accelerators.nvidia.enabled(plan):
        if (plan.get('replay_profile') or {}).get('adapter') not in CONVERTERS or not before:
            return []
        plan.setdefault('devices', []).append({'kind': 'nvidia-runtime', 'runtime_mode': 'dynamic'})
    return reconcile.adopt_nvidia(plan, before, now)


def snapshot(root, vmid):
    """Refresh the copy of a member its main container keeps."""
    record = instances.read(root, vmid)
    primary_id = (record.get('stack_member') or {}).get('primary_vmid', vmid)
    primary = instances.read(root, primary_id)
    copied = instances.read(root, vmid)
    copied.pop('stack', None)
    members = primary.get('stack', {}).get('members', [])
    for index, member in enumerate(members):
        if member.get('vmid') == vmid:
            members[index] = copied
    instances.write(instances.location(root, primary_id), primary)


def is_running(vmid):
    return 'running' in run('pct', 'status', str(vmid))


def modify(root, vmid, changes):
    record = instances.read(root, vmid)
    if record.get('status') != 'installed' or record.get('pending_transaction') \
            or record.get('pending_stack_transaction'):
        raise ValueError(translate('The container has an operation pending; finish or recover it first'))
    if not (record.get('stack_member') or record.get('stack')):
        raise ValueError(translate('This container is not a member of a multi-container application'))
    instances.await_watchdog_start([vmid])
    if instances.identity(instances.command('pct', 'config', str(vmid))) != record['installation_id']:
        raise ValueError(translate('The container identity does not match'))
    # The member is recorded as `pct config` shows it, which includes what
    # waits for a restart.
    reconcile.refuse_pending(vmid)
    targets = validate(vmid, changes, record)
    backup = instances.location(root, vmid).parent / f"config-before-recreate-{time.strftime('%Y%m%d-%H%M%S')}.conf"
    backup.write_text(run('pct', 'config', str(vmid)))
    backup.chmod(0o600)
    import oci_operation_notice
    import oci_update_current
    primary_id = (record.get('stack_member') or {}).get('primary_vmid', vmid)
    name = oci_update_current.application_name(instances.read(root, primary_id), primary_id)
    with oci_operation_notice.operation([vmid], 'modify', name, primary_id):
        _modify(root, vmid, changes, targets, backup)


def _modify(root, vmid, changes, targets=None, backup=None):
    record = instances.read(root, vmid)
    primary_id = (record.get('stack_member') or {}).get('primary_vmid', vmid)
    primary = instances.read(root, primary_id)
    config = instances.command('pct', 'config', str(vmid))
    values = settings_values(record, config, changes)
    # Resources apply to a running container; paths, devices and variables
    # take effect on its next start.
    restart = 'env' in values or any(changes.get(key) for key in
                                     ('add_mounts', 'remove_mounts', 'change_mounts', 'add_devices', 'remove_devices'))
    running = is_running(vmid) and restart
    if running:
        # HA would stop and start it on its own time, under the change.
        transaction.refuse_high_availability(vmid)
        msg_info(translate('Stopping the container...'))
        try:
            run('pct', 'shutdown', str(vmid), '--timeout', '60')
        except RuntimeError:
            run('pct', 'stop', str(vmid))
        if is_running(vmid):
            raise ValueError(translate('The container did not stop; its disks are not touched'))
        msg_ok(translate('Container stopped'))
    progress = new_progress()
    try:
        if values:
            progress['values'].update(values)
            # Keep env in the undo set. PVE removes the last variable via delete.
            delete = []
            if values.get('env') == '':
                del values['env']
                delete.append('env')
            native_modify.set_config(vmid, record['installation_id'],
                                     instances.command('pct', 'config', str(vmid)), values, delete)
            msg_ok(translate('Resources and variables applied'))
        apply(vmid, changes, directory_owner(record, instances.command('pct', 'config', str(vmid))),
              targets, progress)
        progress['usb'] = any(path.startswith('usb:') for path in changes['remove_devices']) \
            or any(usb_passthrough.recorded(device) for device in changes['add_devices'])
        apply_usb(root, vmid, changes)
        msg_info(translate('Saving the new configuration of the application...'))
        record_member(root, vmid)
        rebind_job(root, vmid)
        msg_ok(translate('Configuration saved'))
    except Exception:
        restore(root, vmid, record, primary, config, progress, backup)
        raise
    else:
        if progress['detached']:
            try:
                delete_detached(vmid, progress['detached'])
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                transaction.log(f'removed volume cleanup: {error}')
                msg_warn(f"{translate('The volume of the removed path is still a detached disk of the container:')} "
                         + ', '.join(progress['detached']))
            register(root, vmid)
    finally:
        if running:
            msg_info(translate('Starting the container...'))
            run('pct', 'start', str(vmid))
            msg_ok(translate('Container started'))


def on_disk(path):
    """The record on disk, or None when it cannot be read."""
    try:
        return None if path.is_symlink() else json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def restore(root, vmid, record, primary, config, progress, backup=None):
    """After a failure, the records, the container and its USB lines are put
    back as they were before this Modify. Every step is tried, and what was
    put back and what was not is named."""
    unrecorded, unread = [], []
    records = [(vmid, record)]
    if primary.get('vmid', record.get('vmid')) != vmid:
        records.append((primary['vmid'], primary))
    for owner, value in records:
        path = instances.location(root, owner)
        if on_disk(path) == value:
            continue
        try:
            instances.write(path, value)
        except Exception as error:
            # A write that fails leaves the record as it was, which may be
            # the one before this Modify.
            current = on_disk(path)
            if current == value:
                continue
            transaction.log(f'record not put back: {path}: {error}')
            (unread if current is None else unrecorded).append(f'{path} ({error})')
    try:
        failed = undo(vmid, record['installation_id'], config, progress)
    except Exception as error:
        transaction.log(f'configuration not put back: CT {vmid}: {error}')
        failed = sorted(progress['values'] | progress['keys']) or ['pct config']
    if progress['usb']:
        try:
            usb_passthrough.apply(vmid, record['deployment'], record['installation_id'])
        except Exception:
            failed.append('lxc.cgroup2.devices.allow')
    if not failed and not unrecorded and not unread:
        msg_warn(translate('The change was undone; the container keeps its previous configuration.'))
        return
    if failed:
        text = translate('The change could not be undone completely; check these settings of the container '
                         'in Proxmox:') + ' ' + ', '.join(failed)
        if backup:
            text += f". {translate('Configuration before the change:')} {backup}"
        msg_error(text)
    else:
        msg_ok(translate('The container keeps its previous configuration.'))
    if unrecorded:
        msg_error(translate('These records of the application could not be put back and still describe '
                            'the change:') + ' ' + ', '.join(unrecorded))
    if unread:
        msg_error(translate('These records of the application could not be put back or read:')
                  + ' ' + ', '.join(unread))
    if not unrecorded and not unread:
        msg_ok(translate('The records of the application were put back.'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int)
    parser.add_argument('--changes', type=Path, required=True)
    parser.add_argument('--root', type=Path, default=instances.ROOT)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error(translate('Root privileges are required'))
    changes = {'remove_mounts': [], 'add_mounts': [], 'change_mounts': {}, 'remove_devices': [], 'add_devices': [],
               'resources': {}, **json.loads(args.changes.read_text())}
    changes['environment'] = {'set': {}, 'unset': [], **changes.get('environment', {})}
    try:
        with instances.locked(args.root, timeout=instances.OPERATION_WAIT):
            modify(args.root, args.vmid, changes)
    except BlockingIOError as error:
        msg_error(instances.busy_reason(
            error, translate('Another OCI operation is using the instance registry. Wait for it to finish.')))
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, StopIteration, subprocess.TimeoutExpired) as error:
        msg_error(f"{translate('The application could not be modified:')} {error}")
        return 1
    msg_ok(translate('The application has been modified with the new options.'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
