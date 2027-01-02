"""Read-only identity checks for directory bind mounts; never manage their data."""
from __future__ import annotations

import contextlib
import errno
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess

from oci_installation_state import parse_config
from oci_ui import translate


def valid_path(value):
    """An absolute path, as written. A trailing slash names the same directory
    and is dropped: ProxMenux 1.2.8 accepted and saved host directories so."""
    if isinstance(value, str) and len(value) > 1 and value.endswith('/'):
        value = value.rstrip('/') or '/'
    if (not isinstance(value, str) or not value.startswith('/') or value == '/'
            or any(c.isspace() or ord(c) < 32 or c == ',' for c in value)
            or any(p in ('.', '..') for p in value.split('/'))
            or str(PurePosixPath(value)) != value or value.startswith('//')):
        raise ValueError(translate('Invalid absolute mount path'))
    return value


MOUNTINFO = Path('/proc/self/mountinfo')
BY_UUID = Path('/dev/disk/by-uuid')
# Filesystems that number their folders again every time they are mounted:
# FAT ones, and those the kernel builds anew on every boot (/run, /dev, /proc,
# /sys), whose folders come back with other numbers after a restart.
RENUMBERED = ('vfat', 'exfat', 'msdos', 'tmpfs', 'devtmpfs', 'ramfs', 'proc', 'sysfs')


def _field(value):
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match.group(1), 8)), value)


def mount_table():
    """Snapshot the host mounts once for a set of related directory checks."""
    try:
        lines = MOUNTINFO.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []
    mounts = []
    for line in lines:
        before, _, after = line.partition(' - ')
        fields, origin = before.split(), after.split()
        if len(fields) >= 5 and len(origin) >= 2:
            mounts.append((_field(fields[4]), origin[0], _field(origin[1])))
    return mounts


def _mounted_at(resolved, mounts=None):
    """Type and source of the filesystem a path is on: the mount with the
    longest mount point above it, the last one when several share it."""
    found = None
    for mount in mount_table() if mounts is None else mounts:
        if _inside(resolved, mount[0]) and (found is None or len(mount[0]) >= len(found[0])):
            found = mount
    return found and found[1:]


def _uuid(device):
    """UUID of the filesystem on a block device, as the host publishes it."""
    try:
        number = os.stat(device).st_rdev
        for link in BY_UUID.iterdir():
            if os.stat(link).st_rdev == number:
                return link.name
    except OSError:
        pass
    try:
        result = subprocess.run(['blkid', '-o', 'value', '-s', 'UUID', device],
                                capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def filesystem(resolved):
    """What tells the filesystem of a directory apart across restarts, and its
    type. The device number does not: the host gives it again on every boot,
    and to a disk every time it is connected. A filesystem on a block device
    is told by its UUID; one without, as a ZFS dataset or a network share, by
    what is mounted. The identity is None when the host does not tell."""
    mounted = _mounted_at(resolved)
    if mounted is None:
        return None, None
    kind, origin = mounted
    if origin.startswith('/'):
        try:
            block = stat.S_ISBLK(os.stat(origin).st_mode)
        except OSError:
            block = False
        if block:
            uuid = _uuid(origin)
            return (f'uuid:{uuid}' if uuid else None), kind
    return f'{kind}:{origin}', kind


def snapshot(source, allow_missing=False):
    path = Path(source)
    resolved = str(path.resolve())
    try:
        info = path.stat()
    except FileNotFoundError:
        if not allow_missing or path.is_symlink():
            raise ValueError(f"{translate('The container is not modified because a host directory is not available:')} {source}")
        return {'resolved_path': resolved, 'exists': False}
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(translate('This profile only supports directory bind mounts'))
    identity, kind = filesystem(resolved)
    if kind == 'autofs':
        # Mounted when something looks inside it, which reading its own
        # attributes does not do.
        with contextlib.suppress(OSError):
            os.listdir(resolved)
            info = path.stat()
            identity, kind = filesystem(resolved)
    return {'resolved_path': resolved, 'exists': True, 'device': info.st_dev,
            'inode': info.st_ino, 'uid': info.st_uid, 'gid': info.st_gid,
            'mode': stat.S_IMODE(info.st_mode), 'filesystem': identity, 'fstype': kind}


def validate_source(source, allow_missing=False, declared=False):
    """`declared` is a source the recipe of the application names itself, as a
    host monitor does with /proc and /sys: it is not one the user typed."""
    valid_path(source)
    value = snapshot(source, allow_missing)
    if declared:
        return dict(value, declared=True)
    protected = ('/etc', '/usr', '/bin', '/sbin', '/lib', '/lib64', '/dev', '/proc', '/sys', '/run')
    protected += tuple(str(Path(p).resolve()) for p in protected)
    resolved = value['resolved_path']
    if resolved == '/' or any(resolved == p or resolved.startswith(p + '/') for p in protected):
        raise ValueError(translate('The shared directory points to a protected host path'))
    return value


def same_source(a, b):
    # Native application init may legitimately change permissions, not identity.
    if any(a.get(k) != b.get(k) for k in ('resolved_path', 'exists')):
        return False
    known = bool(a.get('filesystem') and b.get('filesystem'))
    if known and a['filesystem'] != b['filesystem']:
        return False
    if a.get('inode') != b.get('inode') and not (known and a.get('fstype') in RENUMBERED):
        return False
    if known:
        return True
    # A record written before the filesystem was looked at has only the device
    # number, which does not survive a restart: there is nothing to compare.
    if 'filesystem' not in a or 'filesystem' not in b:
        return True
    return a.get('device') == b.get('device')


class SourceChanged(ValueError):
    """A shared directory is not the one recorded. Only a person knows whether
    it was changed on purpose."""

    def __init__(self, source, previous, current):
        super().__init__(f"{translate('A shared source does not match its recorded identity')}: "
                         f"{describe_change(source, previous, current)}")


def source_label(value):
    """What a shared directory is on, for the user: a share or a dataset by
    its name, a disk by its filesystem."""
    identity, kind = value.get('filesystem') or '', value.get('fstype') or ''
    if not identity or identity.startswith('uuid:'):
        text = translate('disk of the host')
        detail = ' '.join(part for part in (kind, identity.replace('uuid:', 'UUID ', 1)) if part)
        return f'{text} ({detail})' if detail else text
    return f"{identity.partition(':')[2]} ({kind or identity.partition(':')[0]})"


def describe_change(source, previous, current):
    before, now = source_label(previous), source_label(current)
    if previous.get('resolved_path') != current.get('resolved_path'):
        before = f"{previous.get('resolved_path')} · {before}"
        now = f"{current.get('resolved_path')} · {now}"
    if before == now:
        return f"{source}: {now}, {translate('another directory with the same path')}"
    return f'{source}: {before} → {now}'


def refuse_changed(source, previous, current):
    """Stop when a directory is not the one recorded. One whose share is not
    mounted is told apart: there is nothing to accept, only to mount it."""
    if same_source(previous, current):
        return
    if current.get('fstype') == 'autofs':
        raise ValueError(f"{translate('The container is not modified because a host directory is not available:')} {source}")
    found = unmounted_mountpoint(current['resolved_path']) or unmounted_mountpoint(source)
    if found:
        raise ValueError(translate('The shared directory {path} is not available: {mountpoint}, declared in {file}, '
                                   'is not mounted. Mount it, or remove it from that file if it is no longer used, '
                                   'and try again; nothing was changed.')
                         .format(path=source, mountpoint=found[0], file=found[1]))
    raise SourceChanged(source, previous, current)


def changed_sources(observed, config):
    """The shared directories the container still mounts that are not the ones
    recorded, as {source: (recorded, current)}."""
    recorded, changed = observed.get('host_bind_sources') or {}, {}
    for key, value in parse_config(config).items():
        source = value.split(',', 1)[0]
        if not re.fullmatch(r'mp[0-9]+', key) or not recorded.get(source):
            continue
        current = snapshot(source)
        try:
            refuse_changed(source, recorded[source], current)
        except SourceChanged:
            changed[source] = (recorded[source], current)
    return changed


def keep_recorded(previous, observed):
    """An observation made for another reason does not accept a shared
    directory that changed: it keeps the identity recorded before."""
    recorded, current = previous.get('host_bind_sources') or {}, observed.get('host_bind_sources') or {}
    for source, value in current.items():
        if recorded.get(source) and not same_source(recorded[source], value):
            current[source] = recorded[source]
    return observed


def original_sources(state):
    """The shared directories a recovery must find: as the operation found
    them, or as they were recorded when that share is back in its place."""
    expected = dict(state.get('original_host_sources') or {})
    recorded = ((state.get('record') or {}).get('observed') or {}).get('host_bind_sources') or {}
    for source, previous in expected.items():
        if recorded.get(source) and not same_source(recorded[source], previous):
            with contextlib.suppress(OSError, ValueError):
                if same_source(recorded[source], snapshot(source)):
                    expected[source] = dict(recorded[source], declared=previous.get('declared', False))
    return expected


def verify_sources(expected):
    for source, previous in expected.items():
        current = validate_source(source, allow_missing=not previous['exists'],
                                  declared=previous.get('declared', False))
        if not same_source(previous, current):
            raise ValueError(f"{translate('The operation was stopped because a shared directory changed its identity:')} {source}")


def verify_observation(expected, observed):
    actual = observed.get('host_bind_sources', {})
    if actual.keys() != expected.keys() or any(not same_source(value, actual[source])
                                              for source, value in expected.items()):
        raise ValueError(translate('The mount evidence does not match the verified directories'))


def missing_sources(config):
    """Host directories a container mounts that are not there, as when their
    disk is not connected. Proxmox cannot mount the container without them,
    and leaves it locked when it tries."""
    return [value.split(',', 1)[0] for key, value in parse_config(config).items()
            if re.fullmatch(r'mp[0-9]+', key) and value.startswith('/')
            and not Path(value.split(',', 1)[0]).exists()]


FSTAB = Path('/etc/fstab')
STORAGE_CONFIG = Path('/etc/pve/storage.cfg')
# Storages Proxmox mounts itself, by default below /mnt/pve.
MOUNTED_STORAGES = ('nfs', 'cifs', 'cephfs', 'glusterfs')


def _inside(path, root):
    return path == root or path.startswith(root.rstrip('/') + '/')


def _storage_sections(text):
    sections = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if not line[0].isspace() and ':' in line:
            kind, _, name = line.partition(':')
            sections.append((kind.strip(), name.strip(), {}))
        elif sections:
            key, _, value = line.strip().partition(' ')
            sections[-1][2][key] = value.strip()
    return sections


def declared_mountpoints(fstab=None, storage_config=None, node=None):
    """The mount points the host declares, with the file that declares each:
    /etc/fstab and the storages of Proxmox this node mounts."""
    fstab, storage_config = fstab or FSTAB, storage_config or STORAGE_CONFIG
    node = node or os.uname().nodename.split('.')[0]
    found = []
    try:
        lines = fstab.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        lines = []
    for line in lines:
        fields = line.split()
        if len(fields) < 3 or fields[0].startswith('#') or fields[2] == 'swap':
            continue
        point = os.path.normpath(_field(fields[1]))
        if point.startswith('/') and point != '/':
            found.append((point, str(fstab)))
    try:
        text = storage_config.read_text(encoding='utf-8', errors='replace')
    except OSError:
        text = ''
    for kind, name, settings in _storage_sections(text):
        # A storage that is disabled, or kept for other nodes, is not mounted here.
        nodes = [value.strip() for value in settings.get('nodes', '').split(',') if value.strip()]
        if 'disable' in settings or (nodes and node not in nodes):
            continue
        point = None
        if kind in MOUNTED_STORAGES:
            point = settings.get('path') or f'/mnt/pve/{name}'
        elif kind in ('dir', 'btrfs') and settings.get('is_mountpoint', 'no') not in ('no', '0', 'off', ''):
            marker = settings['is_mountpoint']
            point = marker if marker.startswith('/') else settings.get('path')
        if point and point.startswith('/') and point != '/':
            found.append((os.path.normpath(point), str(storage_config)))
    return found


def mounted_points(mountinfo=None):
    try:
        lines = (mountinfo or MOUNTINFO).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return set()
    return {_field(fields[4]) for fields in (line.split() for line in lines) if len(fields) > 4}


def has_submount(resolved, mounts):
    """A plain bind includes the source itself but not a mount beneath it."""
    prefix = resolved.rstrip('/') + '/'
    return any(point.startswith(prefix) for point, _, _ in mounts)


def unmounted_mountpoint(path, fstab=None, storage_config=None, mountinfo=None, node=None):
    """The declared mount point holding `path` that is not mounted now, with
    the file that declares it: what is written there lands on the disk below
    and is hidden once it is mounted. None when there is none or the host does
    not tell what is mounted."""
    mounted = mounted_points(mountinfo)
    if not mounted:
        return None
    path = os.path.normpath(path)
    missing = [(point, origin) for point, origin in declared_mountpoints(fstab, storage_config, node)
               if _inside(path, point) and point not in mounted]
    return max(missing, key=lambda item: len(item[0])) if missing else None


def refuse_unmounted(source):
    """A missing host directory is never created below a declared mount point
    that is not mounted: it would land on the disk below and be hidden later."""
    if os.path.lexists(source):
        return
    found = unmounted_mountpoint(source)
    if found:
        raise ValueError(f"{translate('The host directory is below a mount point that is not mounted:')} "
                         f"{source} ({found[0]})")


SYSTEM_PATHS = ('/dev', '/proc', '/sys', '/run', '/var/run', '/etc', '/usr', '/bin', '/sbin', '/lib', '/lib64', '/boot')


def can_write(path, uid, gid):
    """Whether this identity of the host can create files in an existing
    directory, by its owner, its group, everybody else or an ACL entry. The
    root user of the host, as a privileged container runs, always can."""
    try:
        status = os.stat(path)
    except OSError:
        return False
    if uid == 0:
        return True
    if status.st_uid == uid:
        bits = status.st_mode >> 6
    elif status.st_gid == gid:
        bits = status.st_mode >> 3
    else:
        bits = status.st_mode
    if bits & 3 == 3:
        return True
    try:
        listing = subprocess.run(['getfacl', '-cpn', path], capture_output=True, text=True, check=False).stdout
    except OSError:
        return False
    for line in listing.splitlines():
        fields = line.split(':')
        if (len(fields) >= 3 and fields[0] in ('user', 'group') and fields[1] == str(uid if fields[0] == 'user' else gid)
                and 'w' in fields[2][:3] and 'x' in fields[2][:3]):
            return True
    return False


def give(source, uid, gid, mode):
    """Give a directory just created to the application. False when the share
    it is on keeps an owner of its own; it stays as the share made it."""
    try:
        os.chown(source, uid, gid)
    except OSError as error:
        if error.errno not in (errno.EPERM, errno.EACCES, errno.EINVAL, errno.EOPNOTSUPP):
            raise
        return False
    status = os.stat(source)
    if (status.st_uid, status.st_gid) != (uid, gid):
        return False
    os.chmod(source, mode)
    return True


def unwritable(source, uid, gid, target=''):
    """Whether an application writing as uid:gid on the host cannot create
    files in an existing host directory it mounts. Directories of the system
    are left out: what a recipe mounts from them is not data it writes."""
    values = [os.path.normpath(value) for value in (source, target) if value]
    if any(_inside(value, root) for value in values for root in SYSTEM_PATHS):
        return False
    return os.path.isdir(source) and not can_write(source, uid, gid)


def unwritable_warning(source, uid, gid):
    text = translate('The application cannot write to this existing host directory; give its user and group on '
                     'the host write access to it, or choose another directory:')
    return f'{text} {source} (UID {uid}, GID {gid})'


def capture_sources(config):
    result = {}
    for key, value in parse_config(config).items():
        if re.fullmatch(r'mp[0-9]+', key):
            source = value.split(',', 1)[0]
            if source.startswith('/'):
                result[source] = snapshot(source)
    return result


if __name__ == '__main__':
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == 'refuse-unmounted':
        try:
            refuse_unmounted(sys.argv[2])
        except ValueError as error:
            print(error, file=sys.stderr)
            raise SystemExit(1)
    elif len(sys.argv) == 6 and sys.argv[1] == 'unwritable' and sys.argv[4].isdigit() and sys.argv[5].isdigit():
        # Exit 0 and the warning when the application cannot write there.
        source, target, uid, gid = sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
        if not unwritable(source, uid, gid, target):
            raise SystemExit(1)
        print(unwritable_warning(source, uid, gid))
    else:
        raise SystemExit('usage: oci_host_mounts.py refuse-unmounted PATH | unwritable PATH TARGET UID GID')
