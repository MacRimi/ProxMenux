#!/usr/bin/env python3
"""Copies of the record of an OCI application that outlive the host record.

The record of an installation lives on the disk of the node that installed
it. Two copies are kept with it, written together after every operation:

- inside the container, in its root filesystem, so a backup carries it: a
  container restored on another Proxmox host, or on this one after a
  reinstall, still has what is needed to register it again. The container
  could change this copy, so it is checked against the configuration Proxmox
  restored before anything is taken from it. The main container of a
  multi-container application keeps the plan of its members without their
  secrets;
- in /etc/pve, which every node of a cluster shares and only root of the host
  reads, so a container that migrates finds its record on the node it moves
  to. This one is trusted.

Neither is read back as a source of truth while the host record is current.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import datetime
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import uuid

import oci_instances as instances
from oci_installation_state import sha, parse_config
from oci_ui import translate
import oci_mount_lock

DIRECTORY = '.proxmenux'
NAME = 'oci-record.json'
KIND = 'proxmenux.oci-carried-record'
STAMP = 'carried.sha256'
CONFIG_CACHE = 'carried-config.json'
# The copies this host wrote into a container, by generation, with their
# digest: a snapshot or a backup brings one of them back as it was.
WRITTEN = 'carried-generations.json'
WRITTEN_LIMIT = 256
LOCAL_CONFIGS = Path('/etc/pve/lxc')
ROOTFS = Path('/var/lib/lxc')
LIMIT = 16 * 1024 * 1024
STACK_CONTRACT = '/etc/pve/priv/proxmenux-stack-{}.json'
NVIDIA_HOOK = re.compile(r'/usr/local/lib/proxmenux/oci/nvidia-mount-([a-f0-9]{64})\.sh')
SNIPPETS = Path('/var/lib/vz/snippets')
# Every node of a cluster reads this folder and only root of the host can:
# a container that moves to another node finds its record there.
CLUSTER = Path('/etc/pve/priv/proxmenux/oci')
RCLONE_HOOK = re.compile(r'^hookscript: local:snippets/(proxmenux-rclone-[0-9]+-fuse-hook\.sh)$', re.MULTILINE)
# The task lists of this node, where Proxmox notes a restore or a rollback.
TASKS = (Path('/var/log/pve/tasks/active'), Path('/var/log/pve/tasks/index'),
         Path('/var/log/pve/tasks/index.1'))
RESTORE_TASKS = {'vzrestore', 'vzrollback'}
# The clock of a task has one second of resolution.
TASK_TOLERANCE = 2


def _run(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=oci_mount_lock.timeout(args, 120), check=False)


def running_pid(vmid):
    result = _run('lxc-info', '-n', str(int(vmid)), '-pH')
    pid = result.stdout.strip()
    return int(pid) if result.returncode == 0 and pid.isdigit() else None


def _host_directory_missing(vmid):
    """Whether the container mounts a directory of the host that is not
    there. It is not mounted then: Proxmox would leave it locked."""
    from oci_host_mounts import missing_sources
    result = _run('pct', 'config', str(int(vmid)))
    return result.returncode != 0 or bool(missing_sources(result.stdout.encode()))


@contextlib.contextmanager
def container_root(vmid, mount_stopped=True):
    """The root filesystem of the container as the host sees it, or None. A
    running container is reached through its init process; a stopped one is
    mounted for as long as the block lasts."""
    pid = running_pid(vmid)
    if pid:
        yield Path(f'/proc/{pid}/root')
        return
    if not mount_stopped or _host_directory_missing(vmid) or not oci_mount_lock.mount(vmid, _run):
        yield None
        return
    try:
        yield Path(f'/var/lib/lxc/{int(vmid)}/rootfs')
    finally:
        oci_mount_lock.unmount(vmid, _run)


def mapped_root(config):
    """The host owner that is root inside the container."""
    owner = {}
    for line in config.splitlines():
        fields = line.partition(': ')[2].split()
        if line.startswith('lxc.idmap: ') and len(fields) == 4 and fields[1] == '0' and fields[0] in 'ug':
            owner.setdefault(fields[0], int(fields[2]))
    default = 100000 if re.search(r'^unprivileged: 1$', config, re.MULTILINE) else 0
    return owner.get('u', default), owner.get('g', default)


def _directory(root, owner=None):
    """The private folder of the copy, opened without following a link the
    container could have left in its place."""
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if owner is not None:
            with contextlib.suppress(FileExistsError):
                os.mkdir(DIRECTORY, 0o700, dir_fd=root_fd)
        fd = os.open(DIRECTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
    finally:
        os.close(root_fd)
    if owner is not None:
        os.fchown(fd, *owner)
        os.fchmod(fd, 0o700)
    return fd


def valid_copy(value):
    return (isinstance(value, dict) and value.get('kind') == KIND and value.get('schema_version') == 1
            and isinstance(value.get('record'), dict))


def read_cluster(vmid):
    """The copy the cluster keeps for a container, or None."""
    path = CLUSTER / f'{int(vmid)}.json'
    try:
        if path.is_symlink() or path.stat().st_size > LIMIT:
            return None
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if valid_copy(value) else None


def write_cluster(vmid, value):
    """Best effort: /etc/pve is read-only without quorum and takes files of
    up to 1 MiB. The copy inside the container does not depend on it."""
    try:
        CLUSTER.mkdir(parents=True, exist_ok=True)
        (CLUSTER / f'{int(vmid)}.json').write_text(json.dumps(value))
    except OSError:
        return False
    return True


def remove_cluster(vmid):
    with contextlib.suppress(OSError):
        (CLUSTER / f'{int(vmid)}.json').unlink()


def keep_cluster(vmid, value, generation):
    """Leave in the cluster the same copy the container carries."""
    shared = read_cluster(vmid)
    if shared is not None and digest(shared) == digest(value) and shared.get('generation') == generation:
        return
    write_cluster(vmid, dict(value, generation=generation, saved_at=value.get('saved_at')
                             or datetime.datetime.now(datetime.timezone.utc).isoformat()))


def replaced_elsewhere(record, record_path, shared, node):
    """Whether another node of the cluster wrote a different record for this
    container after the one of this host: the container was changed there and
    came back."""
    if shared is None or shared.get('node') == node or shared['record'] == record \
            or shared['record'].get('installation_id') != record['installation_id'] \
            or shared['record'].get('vmid') != record['vmid']:
        return False
    try:
        saved = datetime.datetime.fromisoformat(str(shared.get('saved_at')))
        return saved.timestamp() > record_path.stat().st_mtime
    except (ValueError, OSError, TypeError):
        return False


def read_copy(root):
    """The copy a container carries, or None when it has none that can be used."""
    try:
        directory = _directory(root)
    except OSError:
        return None
    try:
        fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
    except OSError:
        return None
    finally:
        os.close(directory)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
            return None
        try:
            value = json.loads(source.read(LIMIT))
        except ValueError:
            return None
    return value if valid_copy(value) else None


def write_copy(root, value, owner):
    directory = _directory(root, owner)
    temporary = f'.{NAME}.{os.getpid()}'
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'w') as output:
                json.dump(value, output)
                output.flush()
                os.fchown(output.fileno(), *owner)
                os.fsync(output.fileno())
            os.rename(temporary, NAME, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary, dir_fd=directory)
            raise
        os.fsync(directory)
    finally:
        os.close(directory)


def rclone_mount(config):
    """Where the hookscript of an Rclone container publishes its mount on the
    host. The hookscript itself is written again from the engine."""
    hook = RCLONE_HOOK.search(config)
    if not hook:
        return None
    path = SNIPPETS / hook[1]
    try:
        if path.is_symlink():
            return None
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return None
    name = re.search(r'^inside=/data/mounts/(\S+)$', text, re.MULTILINE)
    views = {key: re.search(rf'^{key}=(/\S+)/(\S+)$', text, re.MULTILINE) for key in ('published', 'published_ro')}
    parent = re.search(r'^\s*if ! mountpoint -q (/\S+); then$', text, re.MULTILINE)
    if not name or not parent or not all(views.values()) \
            or any(view[2] != name[1] for view in views.values()):
        return None
    return {'mount_name': name[1], 'shared_mount_root': views['published'][1],
            'shared_mount_read_only_root': views['published_ro'][1], 'shared_mount_root_parent': parent[1]}


def bundle(record, config):
    """What the container carries: its record and the host files a start of
    the application depends on."""
    vmid = record['vmid']
    value = {'schema_version': 1, 'kind': KIND, 'node': socket.gethostname().split('.', 1)[0],
             'vmid': vmid, 'record': record}
    contract = Path(STACK_CONTRACT.format(vmid))
    if contract.is_file() and not contract.is_symlink():
        with contextlib.suppress(OSError, ValueError):
            value['stack_contract'] = json.loads(contract.read_text())
    hook = NVIDIA_HOOK.search(config)
    if hook:
        path = Path(hook[0])
        with contextlib.suppress(OSError, UnicodeDecodeError):
            if path.is_file() and not path.is_symlink() and sha(path.read_bytes()) == hook[1]:
                value['nvidia_hook'] = {'sha256': hook[1], 'content': path.read_text()}
    mount = rclone_mount(config)
    if mount:
        value['rclone_mount'] = mount
    return value


ENV_LINE = re.compile(r'^(?:lxc\.environment[A-Za-z0-9._]*|env)\s*[:=]')


def _without_env_lines(text):
    if not any(ENV_LINE.match(line) for line in text.splitlines()):
        return text
    return ''.join(line for line in text.splitlines(keepends=True) if not ENV_LINE.match(line))


def _without_secrets(value):
    """A plan or record without the values of its environment: the names
    stay, and so do the identities and the structure."""
    if isinstance(value, str):
        return _without_env_lines(value)
    if isinstance(value, list):
        return [_without_secrets(item) for item in value
                if not (isinstance(item, str) and ENV_LINE.match(item))]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key == 'environment' and isinstance(item, list):
            result[key] = [{name: field for name, field in entry.items() if name != 'value'}
                           if isinstance(entry, dict)
                           else entry.partition('=')[0] if isinstance(entry, str) else entry
                           for entry in item]
        elif key == 'environment' and isinstance(item, dict):
            result[key] = {name: None for name in item}
        else:
            result[key] = _without_secrets(item)
    return result


def guest_record(record):
    """The record as its container carries it. The main container of a
    multi-container application keeps the plan of every member, but only
    its own secrets: each member carries its own full record, and the full
    copy stays in the cluster folder only root of the host reads."""
    stack = record.get('stack') if isinstance(record, dict) else None
    if not isinstance(stack, dict):
        return record
    vmid = record.get('vmid')
    projected = copy.deepcopy(record)
    stack = projected['stack']

    def others(items):
        return [item if not isinstance(item, dict) or item.get('vmid') == vmid else _without_secrets(item)
                for item in items]

    if isinstance(stack.get('members'), list):
        stack['members'] = others(stack['members'])
    deployment = stack.get('deployment')
    if isinstance(deployment, dict) and isinstance(deployment.get('services'), list):
        deployment['services'] = others(deployment['services'])
    return projected


def guest_copy(value):
    """What is written inside the container for a bundle."""
    return dict(value, record=guest_record(value['record']))


def digest(value):
    stable = {key: item for key, item in value.items() if key not in ('saved_at', 'generation')}
    return sha(json.dumps(stable, sort_keys=True, separators=(',', ':')).encode())


def read_stamp(path):
    """What this host last wrote into the container: the digest of the copy
    and the mark that tells that copy from any other."""
    try:
        text = path.read_text().strip()
    except OSError:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return {'digest': text}
    return value if isinstance(value, dict) else {}


def configuration(root, vmid, verify=False):
    """Reuse pct's formatted output only while its local source is unchanged.

    Opening Manage checks every carried copy. Starting a fresh pct process
    for each unchanged guest dominates that check. The private host cache is
    keyed by the complete native configuration, including notes, pending
    changes and snapshot sections. Lifecycle verification always calls pct.
    An unavailable source, invalid cache or concurrent edit falls back to pct.
    """
    source = LOCAL_CONFIGS / f'{int(vmid)}.conf'
    cache = instances.location(root, vmid).parent / CONFIG_CACHE

    def fingerprint():
        try:
            return sha(source.read_bytes())
        except OSError:
            return None

    before = fingerprint()
    if before is not None and not verify:
        try:
            if not cache.is_symlink() and cache.stat().st_size <= LIMIT:
                value = json.loads(cache.read_text())
                if (isinstance(value, dict) and value.get('schema_version') == 1
                        and value.get('source_sha256') == before
                        and isinstance(value.get('config'), str) and value['config']
                        and fingerprint() == before):
                    return value['config']
        except (OSError, ValueError):
            pass
    result = _run('pct', 'config', str(vmid))
    if result.returncode != 0:
        return None
    # Do not associate output from one revision with another revision's hash.
    if before is not None and fingerprint() == before:
        with contextlib.suppress(OSError, ValueError):
            instances.write(cache, {'schema_version': 1, 'source_sha256': before,
                                    'config': result.stdout})
    return result.stdout


def superseded(record, existing, stamp):
    """Whether the container carries a copy this host did not write, with a
    record that differs from the one of this host. That is a container that
    came back: migrated to another node and changed there, restored from a
    backup made before the last operation, or rolled back to a snapshot. Its
    content is the one its own copy describes."""
    if not stamp.get('generation') or existing.get('generation') == stamp['generation']:
        return False
    carried_record = existing['record']
    return (carried_record.get('installation_id') == record['installation_id']
            and carried_record.get('vmid') == record['vmid'] and carried_record != guest_record(record))


def restored_since(vmid, since):
    """Whether Proxmox restored the container from a backup, or rolled it back
    to a snapshot, on this node after `since`."""
    for path in TASKS:
        try:
            text = path.read_text(errors='ignore')
        except OSError:
            continue
        for line in text.splitlines():
            fields = line.split()
            parts = fields[0].split(':') if fields else []
            if len(parts) < 8 or parts[0] != 'UPID' or parts[5] not in RESTORE_TASKS \
                    or parts[6] != str(int(vmid)):
                continue
            try:
                started = int(parts[4], 16)
            except ValueError:
                continue
            if started >= since - TASK_TOLERANCE:
                return True
    return False


def written(directory):
    """The generations of the copies this host wrote, with their digest."""
    try:
        value = json.loads((directory / WRITTEN).read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def remember(directory, generation, value_digest):
    """Note a copy this host wrote, keeping the most recent ones."""
    history = written(directory)
    if not generation or history.get(generation) == value_digest:
        return
    history.pop(generation, None)
    history[generation] = value_digest
    for old in list(history)[:max(0, len(history) - WRITTEN_LIMIT)]:
        history.pop(old)
    instances.write(directory / WRITTEN, history)


def restore_confirmed(record, existing, stamp_path):
    """Whether the container came back with a copy this host wrote: a restore
    or a rollback task of Proxmox after this host last wrote the copy, or a
    copy that is, generation and content, one this host wrote before. What
    the container can produce by itself, such as a copy describing its own
    configuration, is not enough."""
    try:
        if restored_since(record['vmid'], stamp_path.stat().st_mtime):
            return True
    except OSError:
        pass
    generation = existing.get('generation')
    return bool(generation) and written(stamp_path.parent).get(generation) == digest(existing)


def carry(root, vmid, mount_stopped=True, verify=False, adopted=False):
    """Leave the current record inside its container. Returns 'carried',
    'current' when the copy was already up to date, 'skipped' when the
    instance is in the middle of an operation or cannot be reached, or
    'stale' when the container came back with another record: the record of
    this host is set aside, and the container is then recovered like any
    restored one. Only a restore or a rollback that Proxmox confirms, or a
    copy this host wrote before, sets it aside; a copy that changed otherwise
    is written again from this host. A
    stopped container is opened only when its copy is known to be old, or
    when `verify` asks to look anyway before an operation. A record
    that was just recovered is `adopted`: it replaces the copies it came from."""
    try:
        record = instances.read(root, vmid)
    except (OSError, ValueError, KeyError):
        return 'skipped'
    if record.get('status') != 'installed' or record.get('pending_transaction') \
            or record.get('pending_stack_transaction'):
        return 'skipped'
    oci_mount_lock.clear_stale(vmid, _run)
    config = configuration(root, vmid, verify)
    if config is None or instances.identity(config.encode()) != record['installation_id']:
        return 'skipped'
    value = bundle(record, config)
    expected = digest(guest_copy(value))
    record_path = instances.location(root, vmid)
    path = record_path.parent / STAMP
    stamp = read_stamp(path)
    if stamp.get('generation') and stamp.get('digest') and not (path.parent / WRITTEN).exists():
        # A copy written before this host kept their history: a snapshot or a
        # backup that brings it back is recognised like any later one.
        with contextlib.suppress(OSError, ValueError):
            remember(path.parent, stamp['generation'], stamp['digest'])
    if not adopted and replaced_elsewhere(record, record_path, read_cluster(vmid), value['node']):
        record_path.replace(record_path.with_name(f"retired-{record['installation_id']}.json"))
        with contextlib.suppress(OSError):
            path.unlink()
        return 'stale'
    if not running_pid(vmid):
        if stamp.get('digest') == expected and stamp.get('generation') and not verify:
            keep_cluster(vmid, value, stamp['generation'])
            return 'current'
        if not mount_stopped:
            return 'skipped'
    try:
        with container_root(vmid, mount_stopped) as rootfs:
            if rootfs is None:
                return 'skipped'
            existing = read_copy(rootfs)
            if existing is not None and not adopted and superseded(record, existing, stamp) \
                    and restore_confirmed(record, existing, path):
                outcome = 'stale'
            elif existing is not None and digest(existing) == expected and existing.get('generation') \
                    and existing.get('generation') == stamp.get('generation'):
                outcome = 'current'
            else:
                value['saved_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                value['generation'] = uuid.uuid4().hex
                write_copy(rootfs, guest_copy(value), mapped_root(config))
                stamp = {'generation': value['generation']}
                outcome = 'carried'
        if outcome == 'stale':
            record_path.replace(record_path.with_name(f"retired-{record['installation_id']}.json"))
            with contextlib.suppress(OSError):
                path.unlink()
            return outcome
        path.write_text(json.dumps({'digest': expected, 'generation': stamp.get('generation')}) + '\n')
        path.chmod(0o600)
        if stamp.get('generation'):
            remember(path.parent, stamp['generation'], expected)
            keep_cluster(vmid, value, stamp['generation'])
    except OSError:
        return 'skipped'
    return outcome


def carry_backup(root, vmid, original_record, validated_config_text):
    """Require a verified original record inside a stopped CT before vzdump.

    A coordinated transaction has already marked the host registry pending.
    The explicit original is the validated plan record, never that pending
    record or an untrusted copy from inside the guest. Unlike best-effort
    carry(), any missing copy, configuration drift or I/O failure aborts backup.
    """
    failure = translate('The carried record could not be verified before the backup')
    if isinstance(validated_config_text, bytes):
        validated_config_text = validated_config_text.decode('utf-8')
    if (not isinstance(original_record, dict) or original_record.get('vmid') != vmid
            or original_record.get('status') != 'installed'
            or original_record.get('pending_transaction') or original_record.get('pending_stack_transaction')
            or not isinstance(validated_config_text, str)):
        raise ValueError(failure)
    identity = original_record.get('installation_id')
    if not identity or instances.identity(validated_config_text.encode()) != identity:
        raise ValueError(failure)

    def checked_stopped():
        status = _run('pct', 'status', str(int(vmid)))
        if status.returncode or status.stdout.strip() != 'status: stopped':
            raise ValueError(failure)

    def checked_configuration():
        result = _run('pct', 'config', str(int(vmid)))
        if result.returncode or instances.identity(result.stdout.encode()) != identity:
            raise ValueError(failure)
        def projection(text):
            if re.search(r'^\[[^]\r\n]+\]\s*$', text, re.MULTILINE):
                raise ValueError(failure)
            values = parse_config(text.encode())
            # The identity is checked independently; notes and maintenance
            # locks do not change the image, mounts, network, user or devices.
            values.pop('description', None)
            lock = values.pop('lock', None)
            if lock not in (None, 'backup', 'mounted'):
                raise ValueError(failure)
            return values
        if projection(result.stdout) != projection(validated_config_text):
            raise ValueError(failure)
        return result.stdout

    checked_stopped()
    config = checked_configuration()
    if _host_directory_missing(vmid) or not oci_mount_lock.mount(vmid, _run):
        raise ValueError(failure)
    try:
        checked_stopped()
        checked_configuration()
        rootfs = ROOTFS / str(int(vmid)) / 'rootfs'
        value = bundle(original_record, config)
        value['saved_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        value['generation'] = uuid.uuid4().hex
        value = guest_copy(value)
        write_copy(rootfs, value, mapped_root(config))
        copied = read_copy(rootfs)
        if copied != value or digest(copied) != digest(value):
            raise ValueError(failure)
        checked_stopped()
        checked_configuration()
    finally:
        if not oci_mount_lock.unmount(vmid, _run):
            raise ValueError(failure)
    instances.write(instances.location(root, vmid).parent / STAMP,
                    {'digest': digest(value), 'generation': value['generation']})
    remember(instances.location(root, vmid).parent, value['generation'], digest(value))
    return {'status': 'carried', 'generation': value['generation'], 'digest': digest(value)}


def registered(root):
    if not root.is_dir():
        return []
    return sorted(int(d.name) for d in root.iterdir()
                  if d.name.isdecimal() and instances.has_contract(root, int(d.name)))


def sync(root, vmids=None, mount_stopped=True, verify=False):
    """Bring the copies of the given instances, or of all, up to date. The
    check before an operation, and the refresh after one, which may open a
    stopped container, wait for the registry like an operation does; the
    instances asked for are 'unchecked' when it could not be held, and
    'failed' when they could not be looked at. A refresh of the running ones
    only never waits: an operation in progress carries its own copy when it
    ends."""
    try:
        with instances.locked(root, timeout=instances.OPERATION_WAIT if verify or mount_stopped else 0):
            return {vmid: carry(root, vmid, mount_stopped, verify)
                    for vmid in (registered(root) if vmids is None else vmids)}
    except BlockingIOError:
        return dict.fromkeys(vmids or (), 'unchecked')
    except (OSError, ValueError, subprocess.SubprocessError):
        return dict.fromkeys(vmids or (), 'failed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int, nargs='*')
    parser.add_argument('--root', type=Path, default=instances.ROOT)
    parser.add_argument('--running-only', action='store_true')
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error(translate('Root privileges are required'))
    print(json.dumps(sync(args.root, args.vmid or None, not args.running_only, args.verify)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
