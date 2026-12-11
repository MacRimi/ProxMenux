#!/usr/bin/env python3

# ==========================================================
# ProxMenux - Proxmox boot disks on ZFS
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# ==========================================================
# Description:
# Privileged JSON entry point, shared by the console menu and ProxMenux
# Monitor, that keeps the ZFS root pool of a Proxmox host bootable from every
# disk: it replaces a disk of the pool, adds a mirror to a single-disk pool and
# grows the pool after larger disks. It follows the procedure of the Proxmox
# VE documentation: the partition table of a healthy disk is copied, the ZFS
# partition is replaced or attached, and proxmox-boot-tool prepares the boot
# partition of the new disk. A plan is checked and pinned to the state of the
# pool; a confirmed plan is recorded before anything is written.
# ==========================================================
"""Proxmox boot disks on ZFS: context, plan, run."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

STATE = Path('/usr/local/share/proxmenux/state/zfs-boot-disk')
LOCK = Path('/run/proxmenux-zfs-boot-disk.lock')
ENGINE = Path(__file__).resolve()
MAX_BODY = 65536
BOOT_UUIDS = '/etc/kernel/proxmox-boot-uuids'
ESP_TYPE = 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b'
ZFS_TYPE = '6a898cc3-1dd2-11b2-99a6-080020736631'
MIB = 1024 ** 2
OPERATIONS = ('replace', 'attach', 'grow')
BY_ID = Path('/dev/disk/by-id')
# The stable names a disk is given, in the order the Proxmox installer uses.
BY_ID_PREFERENCE = ('ata-', 'nvme-', 'scsi-', 'usb-', 'virtio-', 'wwn-')


class BootDiskError(Exception):
    def __init__(self, code, field=None):
        super().__init__(code)
        self.code, self.field = code, field


# ==========================================================
# Host
# ==========================================================
class Host:
    """Runs the commands of the host; the tests give a fake one."""

    def run(self, command, timeout=60, check=True, merge=False):
        try:
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                                    env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C.UTF-8'})
        except (OSError, subprocess.SubprocessError):
            if not check:
                return ''
            raise BootDiskError('command_failed', ' '.join(command[:3])) from None
        if check and result.returncode:
            raise BootDiskError('command_failed', ' '.join(command[:3]))
        return (result.stdout + (result.stderr if merge else b'')).decode(errors='replace')

    def realpath(self, path):
        return os.path.realpath(path)

    def exists(self, path):
        return os.path.exists(path)

    def write(self, path, text):
        temporary = Path(f'{path}.proxmenux-tmp')
        temporary.write_text(text)
        temporary.replace(path)

    def by_id_links(self):
        try:
            return {entry.name: os.path.realpath(entry) for entry in BY_ID.iterdir()}
        except OSError:
            return {}

    def read(self, path):
        try:
            return Path(path).read_text()
        except OSError:
            return ''

    def guest_configs(self):
        text = []
        for folder in ('/etc/pve/qemu-server', '/etc/pve/lxc'):
            try:
                text += [path.read_text() for path in Path(folder).glob('*.conf')]
            except OSError:
                pass
        return '\n'.join(text)

    def sleep(self, seconds):
        time.sleep(seconds)


# ==========================================================
# Reading the pool, the disks and the boot partitions
# ==========================================================
def root_pool(host):
    raw = host.run(['findmnt', '-n', '-o', 'SOURCE,FSTYPE', '/']).split()
    if len(raw) != 2 or raw[1] != 'zfs' or '/' not in raw[0]:
        raise BootDiskError('root_not_zfs')
    return raw[0].split('/', 1)[0]


SIZE_UNITS = {'B': 1, 'K': 1024, 'M': 1024 ** 2, 'G': 1024 ** 3, 'T': 1024 ** 4, 'P': 1024 ** 5}


def parse_status(text):
    """The vdev tree, state and scan of `zpool status -P <pool>`."""
    state = re.search(r'^\s*state:\s*(\S+)', text, re.M)
    scan = re.search(r'^\s*scan:\s*(.*(?:\n\t.*)*)', text, re.M)
    scan_text = scan.group(1) if scan else ''
    progress = re.search(r'([0-9]+(?:\.[0-9]+)?)% done', scan_text)
    nodes, stack, pool = [], [], None
    in_config = False
    for line in text.splitlines():
        if line.strip().startswith('NAME') and 'STATE' in line:
            in_config = True
            continue
        if not in_config:
            continue
        if not line.strip():
            if nodes:
                break
            continue
        if not line.startswith('\t'):
            break
        body = line[1:]
        depth = (len(body) - len(body.lstrip(' '))) // 2
        fields = body.split()
        name, vstate = fields[0], fields[1] if len(fields) > 1 else ''
        was = re.search(r'was (\S+)', body)
        if depth == 0:
            if pool is not None:
                break
            pool = name
            continue
        node = {'name': name, 'state': vstate, 'depth': depth, 'children': [],
                'was': was.group(1) if was else None}
        while stack and stack[-1]['depth'] >= depth:
            stack.pop()
        (stack[-1]['children'] if stack else nodes).append(node)
        stack.append(node)
    return {'pool': pool, 'state': state.group(1) if state else '', 'vdevs': nodes,
            'resilvering': 'resilver in progress' in scan_text,
            'progress': float(progress.group(1)) if progress else None, 'scan': scan_text.strip()}


def leaves(vdevs, parent=None):
    """The disks of the pool, with the top-level vdev they belong to."""
    found = []
    for vdev in vdevs:
        top = parent or vdev
        if vdev['children']:
            found += leaves(vdev['children'], top)
        else:
            found.append({**vdev, 'top': top['name'] if parent else None})
    return found


def layout(status):
    tops = status['vdevs']
    if len(tops) == 1 and not tops[0]['children']:
        return 'single'
    if len(tops) == 1 and tops[0]['name'].startswith('mirror'):
        return 'mirror'
    return 'other'


def parse_boot_tool(text):
    booted = re.search(r'System currently booted with (uefi|legacy)', text)
    entries = dict(re.findall(r'^([0-9A-F]{4}-[0-9A-F]{4}) is configured with: (uefi|grub)', text, re.M))
    missing = re.findall(r'/dev/disk/by-uuid/([0-9A-F]{4}-[0-9A-F]{4}) does not exist', text)
    return {'booted': booted.group(1) if booted else None, 'entries': entries, 'missing': missing}


def disks(host):
    raw = json.loads(host.run(['lsblk', '-J', '-b', '-o',
                               'NAME,PATH,TYPE,SIZE,SERIAL,MODEL,PHY-SEC,LOG-SEC,FSTYPE,UUID,PARTTYPE,PTTYPE,'
                               'MOUNTPOINTS,RO,RM,TRAN']))
    result = {}
    for device in raw.get('blockdevices', []):
        if device.get('type') != 'disk':
            continue
        children = [child for child in device.get('children') or [] if child.get('type') == 'part']
        result[device['path']] = {
            'path': device['path'], 'size': int(device.get('size') or 0),
            'serial': (device.get('serial') or '').strip(), 'model': (device.get('model') or '').strip(),
            'log_sec': int(device.get('log-sec') or 512), 'phy_sec': int(device.get('phy-sec') or 512),
            'fstype': device.get('fstype'), 'pttype': device.get('pttype'), 'ro': bool(device.get('ro')),
            'removable': bool(device.get('rm')), 'transport': device.get('tran') or '',
            'mounted': any(point for point in device.get('mountpoints') or [] if point),
            'partitions': [{'path': part['path'], 'size': int(part.get('size') or 0),
                            'fstype': part.get('fstype'), 'uuid': part.get('uuid'),
                            'parttype': (part.get('parttype') or '').lower(),
                            'mounted': any(point for point in part.get('mountpoints') or [] if point)}
                           for part in children],
        }
    return result


def stable_name(links, device):
    names = [name for name, target in links.items() if target == device and '-part' not in name
             and not name.startswith(('nvme-eui.', 'nvme-nvme.', 'scsi-1', 'scsi-3'))]
    for prefix in BY_ID_PREFERENCE:
        matches = sorted(name for name in names if name.startswith(prefix))
        if matches:
            return matches[0]
    return sorted(names)[0] if names else None


def ashift(host, pool):
    values = [int(value) for value in re.findall(r'ashift:\s*([0-9]+)', host.run(['zdb', '-C', pool], check=False))]
    return min(values) if values else 12


def growable(host, pool):
    """Bytes the pool gains with `zpool online -e`: the smallest disk of each
    group against the size of the group. ZFS keeps about 3 % of a disk for
    itself, so less than 1 GiB or 5 % is not counted."""
    rows = [line.split('\t') for line in host.run(['zpool', 'list', '-v', '-p', '-H', '-P', pool], check=False).splitlines()]
    rows = [row for row in rows if len(row) > 2 and row[2 if row[0] == '' else 1].strip().isdigit()]
    if not rows:
        return 0
    pool_size = int(rows[0][1])
    groups, current = [], None
    for row in rows[1:]:
        name, size = row[1].strip(), int(row[2])
        if name.startswith('/') or name.isdigit():
            if current is None:
                groups.append({'size': pool_size, 'disks': [size]})
            else:
                current['disks'].append(size)
        else:
            current = {'size': size, 'disks': []}
            groups.append(current)
    gain = 0
    for group in groups:
        if group['disks']:
            extra = min(group['disks']) - group['size']
            if extra > max(1024 ** 3, group['size'] // 20):
                gain += extra
    return gain


def disks_in_use(host, inventory, links):
    """Disks some other part of the host uses, by device path."""
    used = set()
    status = host.run(['zpool', 'status', '-P'], check=False)
    lvm = host.run(['pvs', '--noheadings', '-o', 'pv_name'], check=False)
    mdstat = host.read('/proc/mdstat')
    guests = host.guest_configs()
    for path, disk in inventory.items():
        names = [name for name, target in links.items() if target == path]
        base = path.rsplit('/', 1)[1]
        members = [path] + [part['path'] for part in disk['partitions']]
        if (any(re.search(re.escape(member) + r'\b', status + lvm) for member in members)
                or any(name in status or name in guests for name in names)
                or re.search(r'\b' + re.escape(base) + r'[0-9p]*\[', mdstat)
                or re.search(r'/dev/' + re.escape(base) + r'\b', guests)):
            used.add(path)
    return used


def boot_partition(disk):
    return next((part for part in disk['partitions'] if part['parttype'] == ESP_TYPE), None)


def context(host):
    pool = root_pool(host)
    status = parse_status(host.run(['zpool', 'status', '-P', pool]))
    uuids = [line.strip() for line in host.read(BOOT_UUIDS).splitlines() if line.strip()]
    if not uuids:
        raise BootDiskError('boot_tool_not_used')
    boot = parse_boot_tool(host.run(['proxmox-boot-tool', 'status'], check=False, merge=True))
    inventory = disks(host)
    links = host.by_id_links()
    by_partition = {part['path']: disk for disk in inventory.values() for part in disk['partitions']}
    members = []
    for leaf in leaves(status['vdevs']):
        device = host.realpath(leaf['name']) if leaf['name'].startswith('/') else None
        disk = by_partition.get(device) if device else None
        esp = boot_partition(disk) if disk else None
        members.append({
            'id': leaf['name'], 'state': leaf['state'], 'top': leaf['top'], 'was': leaf['was'],
            'present': disk is not None,
            'disk': disk['path'] if disk else None, 'name': stable_name(links, disk['path']) if disk else None,
            'serial': disk['serial'] if disk else '', 'model': disk['model'] if disk else '',
            'size': disk['size'] if disk else 0,
            'esp': esp['path'] if esp else None, 'esp_uuid': esp['uuid'] if esp else None,
            'boot': boot['entries'].get(esp['uuid']) if esp and esp['uuid'] else None,
        })
    member_disks = {member['disk'] for member in members if member['disk']}
    used = disks_in_use(host, inventory, links) | member_disks
    candidates = []
    for path, disk in inventory.items():
        if path in used or disk['ro'] or disk['partitions'] or disk['fstype'] or disk['pttype'] or disk['mounted']:
            continue
        name = stable_name(links, path)
        if name:
            candidates.append({'disk': path, 'name': name, 'serial': disk['serial'], 'model': disk['model'],
                               'size': disk['size'], 'log_sec': disk['log_sec'], 'phy_sec': disk['phy_sec'],
                               'transport': disk['transport'], 'removable': disk['removable']})
    modes = set(boot['entries'].values())
    return {'pool': pool, 'state': status['state'], 'layout': layout(status), 'members': members,
            'resilvering': status['resilvering'], 'progress': status['progress'],
            'booted': boot['booted'], 'boot_mode': modes.pop() if len(modes) == 1 else None,
            'stale_boot_entries': boot['missing'], 'ashift': ashift(host, pool),
            'grow_size': growable(host, pool), 'candidates': candidates,
            'operations': [op for op, ok in (
                ('replace', bool(members)),
                ('attach', layout(status) == 'single' and members and members[0]['state'] == 'ONLINE'),
                ('grow', growable(host, pool) > 0)) if ok]}


# ==========================================================
# Plan
# ==========================================================
def fingerprint(ctx):
    """What the plan relies on: the members of the pool and their state."""
    return hashlib.sha256(json.dumps([[m['id'], m['state'], m['disk'], m['serial']] for m in ctx['members']],
                                     sort_keys=True).encode()).hexdigest()


def plan(host, spec):
    if type(spec) is not dict or spec.get('operation') not in OPERATIONS:
        raise BootDiskError('invalid_field', 'operation')
    ctx = context(host)
    operation = spec['operation']
    if ctx['resilvering']:
        raise BootDiskError('pool_busy')
    if operation not in ctx['operations']:
        raise BootDiskError('operation_unavailable', 'operation')
    steps, warnings = [], []
    result = {'operation': operation, 'pool': ctx['pool'], 'fingerprint': fingerprint(ctx)}
    if operation == 'grow':
        result.update(steps=['grow'], grow_size=ctx['grow_size'],
                      members=[member['id'] for member in ctx['members'] if member['present']])
        return {**result, 'warnings': warnings}
    if ctx['boot_mode'] is None:
        raise BootDiskError('boot_mode_unknown')
    new = next((disk for disk in ctx['candidates'] if disk['name'] == spec.get('new')), None)
    if new is None:
        raise BootDiskError('disk_unavailable', 'new')
    if operation == 'replace':
        old = next((member for member in ctx['members'] if member['id'] == spec.get('old')), None)
        if old is None:
            raise BootDiskError('invalid_field', 'old')
        healthy = [m for m in ctx['members'] if m['state'] == 'ONLINE' and m['present'] and m['id'] != old['id']]
        source = healthy[0] if healthy else (old if old['state'] == 'ONLINE' and old['present'] else None)
    else:
        old = None
        source = ctx['members'][0]
    if source is None or not source['present'] or not source['esp']:
        raise BootDiskError('no_healthy_disk')
    if new['size'] < source['size']:
        raise BootDiskError('disk_too_small', 'new')
    if new['log_sec'] > 2 ** ctx['ashift']:
        raise BootDiskError('sector_size_unsupported', 'new')
    if new['phy_sec'] > 2 ** ctx['ashift']:
        warnings.append('sector_size_slow')
    grow_partition = new['size'] - source['size'] >= 64 * MIB
    # The pool grows when its smallest disk, once this one is in, is larger
    # than its smallest disk today.
    present = [m for m in ctx['members'] if m['present']]
    kept = [m['size'] for m in present if old is None or m['id'] != old['id']]
    grow_pool = bool(present) and min(kept + [new['size']]) - min(m['size'] for m in present) >= 1024 ** 3
    steps = ['partition', operation, 'boot', 'resilver', 'clean'] + (['grow'] if grow_pool else [])
    if old is not None and old['present'] and old['state'] == 'ONLINE':
        warnings.append('old_disk_stays_readable')
    result.update(steps=steps, boot_mode=ctx['boot_mode'], ashift=ctx['ashift'],
                  source={'disk': source['disk'], 'name': source['name'], 'id': source['id'],
                          'size': source['size']},
                  new={key: new[key] for key in ('disk', 'name', 'serial', 'model', 'size')},
                  old={'id': old['id'], 'name': old['name'], 'serial': old['serial'], 'state': old['state'],
                       'esp_uuid': old['esp_uuid'] if old['present'] else None}
                  if old else None,
                  grow_partition=grow_partition, grow_pool=grow_pool)
    return {**result, 'warnings': warnings}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


# ==========================================================
# Run
# ==========================================================
@contextmanager
def exclusive():
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BootDiskError('operation_running') from None
        yield
    finally:
        os.close(fd)


class Journal:
    """Every operation is recorded before the disk is written, and kept."""

    def __init__(self, directory=STATE):
        self.directory = directory

    def save(self, operation):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.directory / f"{operation['id']}.json"
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(operation, indent=1))
        os.chmod(temporary, 0o600)
        temporary.replace(path)

    def load(self, operation_id):
        if not re.fullmatch(r'[a-f0-9]{32}', str(operation_id)):
            raise BootDiskError('invalid_field', 'id')
        try:
            return json.loads((self.directory / f'{operation_id}.json').read_text())
        except (OSError, ValueError):
            raise BootDiskError('operation_not_found') from None

    def pending(self):
        found = []
        for path in sorted(self.directory.glob('*.json')) if self.directory.is_dir() else []:
            try:
                operation = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if operation.get('status') in ('queued', 'running'):
                found.append(operation)
        return found


def by_id_partition(host, name, number):
    path = f'{BY_ID}/{name}-part{number}'
    for _ in range(30):
        if host.exists(path):
            return path
        host.run(['udevadm', 'settle'], check=False)
        host.sleep(1)
    raise BootDiskError('partition_missing')


def wait_resilver(host, pool, emit):
    while True:
        status = parse_status(host.run(['zpool', 'status', '-P', pool]))
        if not status['resilvering']:
            return status
        if emit:
            emit({'event': 'progress', 'value': status['progress']})
        host.sleep(5)


def admit(host, request, journal):
    """A plan confirmed for the pool as it is now, recorded before anything
    is written. Only one operation at a time."""
    checked = request.get('plan')
    if type(checked) is not dict or digest(checked) != request.get('plan_hash'):
        raise BootDiskError('plan_changed')
    try:
        current = plan(host, {'operation': checked['operation'], 'old': (checked.get('old') or {}).get('id'),
                              'new': (checked.get('new') or {}).get('name')})
    except BootDiskError:
        raise BootDiskError('plan_changed') from None
    if digest(current) != request['plan_hash']:
        raise BootDiskError('plan_changed')
    new = checked.get('new')
    if new is not None and request.get('confirm') not in (new['serial'] or new['name'],):
        raise BootDiskError('confirmation_required', 'confirm')
    # Admission holds the lock a running operation holds, so only an operation
    # queued for a runner that is still starting can be in the way.
    if any(op.get('status') == 'queued' and op.get('detached') and runner_active(op['id'])
           for op in journal.pending()):
        raise BootDiskError('operation_running')
    operation = {'id': secrets.token_hex(16), 'plan': checked, 'status': 'queued', 'phase': None,
                 'progress': None, 'admitted_at': time.time(), 'done': []}
    journal.save(operation)
    return operation


def perform(host, operation, journal, emit=None):
    """Runs the phases of an admitted operation, recording each one."""
    checked = operation['plan']
    operation.update(status='running', started_at=time.time())
    journal.save(operation)

    def progress(event):
        if event.get('event') == 'progress' and event.get('value') != operation.get('progress'):
            operation['progress'] = event.get('value')
            journal.save(operation)
        if emit:
            emit(event)

    def phase(name):
        operation['phase'] = name
        journal.save(operation)
        if emit:
            emit({'event': 'phase', 'phase': name})

    pool = checked['pool']
    try:
        if checked['operation'] == 'grow':
            phase('grow')
            for member in checked['members']:
                host.run(['zpool', 'online', '-e', pool, member])
            operation['done'].append('grow')
        else:
            # Stable names only: /dev/sdX can change between two boots.
            source, disk = f"{BY_ID}/{checked['source']['name']}", f"{BY_ID}/{checked['new']['name']}"
            phase('partition')
            host.run(['sgdisk', source, '-R', disk])
            host.run(['sgdisk', '-G', disk])
            if checked['grow_partition']:
                host.run(['sgdisk', '-e', disk])
                start = re.search(r'^\s*3\s+([0-9]+)\s', host.run(['sgdisk', '-p', disk]), re.M)
                if not start:
                    raise BootDiskError('partition_missing')
                host.run(['sgdisk', '-d', '3', '-n', f'3:{start.group(1)}:0', '-t', f'3:{ZFS_TYPE}', disk])
            host.run(['partx', '-u', disk], check=False)
            host.run(['udevadm', 'settle'], check=False)
            esp = by_id_partition(host, checked['new']['name'], 2)
            target = by_id_partition(host, checked['new']['name'], 3)
            host.run(['wipefs', '-a', esp, target])
            operation['done'].append('partition')
            phase(checked['operation'])
            if checked['operation'] == 'replace':
                host.run(['zpool', 'replace', '-f', pool, checked['old']['id'], target])
            else:
                host.run(['zpool', 'attach', '-f', pool, checked['source']['id'], target])
            operation['done'].append(checked['operation'])
            phase('boot')
            host.run(['proxmox-boot-tool', 'format', esp], timeout=300)
            # init finds the new file system by its UUID link, which udev
            # creates a moment after the format.
            for attempt in range(3):
                host.run(['udevadm', 'settle'], check=False)
                try:
                    host.run(['proxmox-boot-tool', 'init', esp] + (['grub'] if checked['boot_mode'] == 'grub' else []),
                             timeout=600)
                    break
                except BootDiskError:
                    if attempt == 2:
                        raise
                    host.sleep(3)
            operation['done'].append('boot')
            phase('resilver')
            final = wait_resilver(host, pool, progress)
            operation['progress'] = None
            operation['pool_state'] = final['state']
            operation['done'].append('resilver')
            phase('clean')
            # A replaced disk that is still connected keeps its boot partition,
            # which proxmox-boot-tool would go on refreshing: it leaves the list.
            stale = (checked.get('old') or {}).get('esp_uuid')
            if stale:
                kept = [line for line in host.read(BOOT_UUIDS).splitlines() if line.strip() and line.strip() != stale]
                host.write(BOOT_UUIDS, ''.join(f'{line}\n' for line in kept))
            host.run(['proxmox-boot-tool', 'clean'], check=False, timeout=300)
            operation['done'].append('clean')
            if growable(host, pool) > 0:
                phase('grow')
                for leaf in leaves(final['vdevs']):
                    if leaf['name'].startswith('/'):
                        host.run(['zpool', 'online', '-e', pool, leaf['name']], check=False)
                operation['done'].append('grow')
        operation.update(status='succeeded', phase=None, finished_at=time.time())
    except BootDiskError as error:
        operation.update(status='failed', reason=error.code, detail=error.field, finished_at=time.time())
    journal.save(operation)
    return public(operation)


PUBLIC = ('id', 'status', 'phase', 'progress', 'done', 'reason', 'detail', 'admitted_at', 'started_at', 'finished_at')


def public(operation):
    result = {key: operation[key] for key in PUBLIC if key in operation}
    checked = operation.get('plan') or {}
    result.update(operation_type=checked.get('operation'), pool=checked.get('pool'), steps=checked.get('steps', []),
                  new=(checked.get('new') or {}).get('name'), old=(checked.get('old') or {}).get('name')
                  or (checked.get('old') or {}).get('id'))
    return result


def runner_active(operation_id):
    result = subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', f'proxmenux-zfs-boot-{operation_id}'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


def status(journal, operation_id):
    """The operation as its runner records it. A detached operation whose
    runner is gone before it finished is reported as unknown."""
    operation = journal.load(operation_id)
    if operation.get('detached') and operation.get('status') in ('queued', 'running') \
            and not runner_active(operation_id):
        time.sleep(0.5)
        operation = journal.load(operation_id)
        if operation.get('status') in ('queued', 'running'):
            operation.update(status='unknown', reason='runner_stopped')
            journal.save(operation)
    return public(operation)


def run_admitted(operation_id, host=None, journal=None):
    """The detached runner: it runs an admitted operation once."""
    journal = journal or Journal()
    with exclusive():
        operation = journal.load(operation_id)
        if operation.get('status') != 'queued':
            raise BootDiskError('operation_not_runnable')
        return perform(host or Host(), operation, journal)


# ==========================================================
# Entry
# ==========================================================
def execute(request, host, journal=None, emit=None):
    if type(request) is not dict or request.get('schema_version') != 1:
        raise BootDiskError('unsupported_schema')
    action = request.get('action')
    if action == 'context':
        return context(host)
    if action == 'plan':
        checked = plan(host, request.get('spec'))
        return {'plan': checked, 'plan_hash': digest(checked)}
    journal = journal or Journal()
    if action == 'status':
        return status(journal, request.get('id'))
    if action == 'run':
        with exclusive():
            operation = admit(host, request, journal)
            if request.get('detach') is True:
                operation['detached'] = True
                journal.save(operation)
                started = subprocess.run(
                    ['/usr/bin/systemd-run', '--quiet', '--collect', f"--unit=proxmenux-zfs-boot-{operation['id']}",
                     '--property=KillMode=process', '/usr/bin/python3', '-I', '-B', str(ENGINE),
                     '--run', operation['id']], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                if started.returncode:
                    operation.update(status='failed', reason='runner_not_started')
                    journal.save(operation)
                return public(operation)
            return perform(host, operation, journal, emit)
    raise BootDiskError('invalid_action')


def main():
    os.umask(0o077)
    progress = sys.argv[1:] == ['--progress']

    def emit(event):
        try:
            print(json.dumps(event), flush=True)
        except OSError:
            pass
    try:
        if os.geteuid() != 0:
            raise BootDiskError('root_required')
        if len(sys.argv) == 3 and sys.argv[1] == '--run':
            result = run_admitted(sys.argv[2])
        else:
            raw = sys.stdin.buffer.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise BootDiskError('body_too_large')
            try:
                request = json.loads(raw)
            except ValueError:
                raise BootDiskError('invalid_json') from None
            result = execute(request, Host(), emit=emit if progress else None)
        print(json.dumps({'ok': True, 'data': result}))
    except BootDiskError as error:
        print(json.dumps({'ok': False, 'error': error.code, 'field': error.field}))
        return 1
    except (OSError, ValueError, KeyError, TypeError):
        print(json.dumps({'ok': False, 'error': 'local_operation_error'}))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
