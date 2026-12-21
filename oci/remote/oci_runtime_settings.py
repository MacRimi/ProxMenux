"""Validate declared volatile mounts and native network sysctl includes."""
import argparse
from collections import Counter
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import posixpath
import stat
import subprocess
import tempfile
import time

import oci_nested_mounts as nested_mounts
import oci_usb_passthrough as usb_passthrough
from oci_ui import translate


def sysctl_content(deployment):
    result = []
    seen = set()
    for item in deployment.get('security', {}).get('sysctls', []):
        name, value = item['name'], str(item['value'])
        if (not re.fullmatch(r'net\.(ipv4|ipv6)\.[A-Za-z0-9_.-]+', name)
                or name in seen or not value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise ValueError(translate('Invalid or duplicated network sysctl'))
        seen.add(name)
        result.append(f'lxc.sysctl.{name} = {value}\n')
    # Proxmox does not take this setting in the configuration of a container.
    if (deployment.get('security', {}).get('options') or {}).get('no_new_privileges'):
        result.append('lxc.no_new_privs = 1\n')
    return ''.join(result)


def _config_ids(config):
    """Read the effective OCI init identity written by Proxmox."""
    if config is None:
        return 0, 0
    text = config.decode() if isinstance(config, bytes) else str(config)
    values = {}
    for line in text.splitlines():
        if ': ' not in line:
            continue
        key, value = line.split(': ', 1)
        if key in ('lxc.init.uid', 'lxc.init.gid'):
            if key in values:
                raise ValueError(translate('The OCI image user or group is ambiguous'))
            if not re.fullmatch(r'[0-9]{1,10}', value):
                raise ValueError(translate('The OCI image user or group is not numeric'))
            number = int(value)
            if number > 4294967294:
                raise ValueError(translate('The OCI image user or group is outside the supported range'))
            values[key] = number
    return values.get('lxc.init.uid', 0), values.get('lxc.init.gid', 0)


def _application_ids(deployment, item):
    """Resolve Compose-style application IDs inside the LXC user namespace."""
    environment = {}
    for variable in deployment.get('environment', []):
        environment[variable.get('name')] = variable.get('value')
    uid = item.get('uid')
    gid = item.get('gid')
    if uid is None:
        uid = next((environment[name] for name in ('PUID', 'USER_ID', 'UID')
                    if environment.get(name) not in (None, '')), 0)
    if gid is None:
        gid = next((environment[name] for name in ('PGID', 'GROUP_ID', 'GID')
                    if environment.get(name) not in (None, '')), 0)
    result = []
    for value in (uid, gid):
        if isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,10}', str(value)):
            raise ValueError(translate('The application user or group is not numeric'))
        number = int(value)
        if number > 4294967294:
            raise ValueError(translate('The application user or group is outside the supported range'))
        result.append(number)
    return tuple(result)


def tmpfs_lines(deployment, config=None):
    result = []
    targets = set()
    persistent = [('/' + posixpath.normpath(m['container_path']).lstrip('/')).rstrip('/')
                  for m in deployment.get('mounts', [])]
    for item in deployment.get('tmpfs_mounts', []):
        target, size = item['container_path'], item['size_mb']
        owner_strategy = item.get('owner_strategy')
        if (not re.fullmatch(r'/[A-Za-z0-9_./-]+', target) or '..' in target.split('/')
                or '//' in target or target.endswith('/') or target in ('/etc','/usr','/bin','/lib','/lib64','/sbin','/proc','/sys','/dev')
                or target == '/run' and owner_strategy not in ('mapped-root', 'mapped-application-user', 'image-user')
                or not (target in ('/run', '/tmp', '/dev/shm') or target.startswith(('/run/', '/tmp/', '/var/cache/')))
                or isinstance(size, bool) or not isinstance(size, int) or size < 1):
            raise ValueError(translate('The tmpfs path or size is outside the supported profile'))
        if any(target == p or target.startswith(p+'/') or p.startswith(target+'/') for p in [*persistent,*targets]):
            raise ValueError(translate('A tmpfs mount overlaps another mount'))
        options = list(item.get('mount_options', []))
        if not options or any(not re.fullmatch(r'rw|ro|nosuid|nodev|noexec|mode=0[0-7]{3,4}', opt) for opt in options):
            raise ValueError(translate('Unsupported tmpfs options'))
        if len(options) != len(set(options)) or ('rw' in options and 'ro' in options):
            raise ValueError(translate('Contradictory tmpfs options'))
        mode = item.get('mode')
        if mode is not None:
            if not isinstance(mode, str) or not re.fullmatch(r'0[0-7]{3,4}', mode):
                raise ValueError(translate('Unsupported tmpfs mode'))
            if any(option.startswith('mode=') for option in options):
                raise ValueError(translate('The tmpfs mode is specified more than once'))
        if owner_strategy is not None:
            if owner_strategy == 'mapped-root':
                uid, gid = 0, 0
            elif owner_strategy == 'mapped-application-user':
                uid, gid = _application_ids(deployment, item)
            elif owner_strategy == 'image-user':
                uid, gid = _config_ids(config)
            else:
                raise ValueError(translate('Unsupported tmpfs owner strategy'))
            options = [*options, f'uid={uid}', f'gid={gid}']
        if mode is not None:
            options.append(f'mode={mode}')
        targets.add(target)
        result.append(f'tmpfs {target.lstrip("/")} tmpfs {",".join(options)},size={size}M,create=dir 0 0')
    return result


def render_tmpfs(deployment_path, config_path):
    deployment = json.loads(Path(deployment_path).read_text())
    config = Path(config_path).read_bytes()
    return ''.join(f'lxc.mount.entry: {line}\n' for line in tmpfs_lines(deployment, config))


# /etc/pve/lxc is the folder of the local node only; this one is the same on
# every node of a cluster, so a migrated container still finds its include.
CLUSTER_DIR = Path('/etc/pve/proxmenux')


def include_path(vmid):
    return CLUSTER_DIR / f'{int(vmid)}.sysctls'


def legacy_include_path(vmid):
    """Where installations made before the cluster folder keep the include."""
    return Path(f'/etc/pve/lxc/{int(vmid)}.proxmenux-sysctls')


# A host monitor shares the process and network namespaces of the host. Proxmox
# takes those two settings from an include, the same for every monitor.
HOST_MONITOR_INCLUDES = (CLUSTER_DIR / 'host-monitor', Path('/etc/pve/lxc/proxmenux-host-monitor'))
HOST_MONITOR_CONTENT = 'lxc.namespace.share.pid = 1\nlxc.namespace.share.net = 1\n'


def host_monitor_include(includes):
    """Whether the includes are the one of a host monitor, unchanged."""
    if len(includes) != 1 or Path(includes[0]) not in HOST_MONITOR_INCLUDES:
        return False
    try:
        return Path(includes[0]).read_text() == HOST_MONITOR_CONTENT
    except OSError:
        return False


# The only seccomp profile the installer writes: the one of a container that
# asks for it relaxed.
SECCOMP_CONTENT = '2\ndenylist\n[all]\n'


def cluster_seccomp_path(vmid):
    """The relaxed seccomp profile of a container, in the folder every node
    reads, so a migrated or restored container still finds it."""
    return CLUSTER_DIR / f'{int(vmid)}.seccomp'


def seccomp_path(vmid):
    """Where installations made before the cluster folder keep the profile:
    the folder of the node that installed the container."""
    return Path(f'/etc/pve/lxc/{int(vmid)}.proxmenux-seccomp')


def seccomp_paths(vmid):
    return (cluster_seccomp_path(vmid), seccomp_path(vmid))


def restore_seccomp(config, deployment, vmid):
    """Write again the relaxed seccomp profile the configuration names, when
    the plan asks for it: a container that moved to another node or was
    restored does not bring it. Returns the profiles written."""
    if isinstance(config, bytes):
        config = config.decode()
    if ((deployment.get('security') or {}).get('options') or {}).get('seccomp_profile') != 'unconfined':
        return []
    written = []
    for line in config.split('\n[', 1)[0].splitlines():
        key, _, value = line.partition(': ')
        path = Path(value.strip())
        if key != 'lxc.seccomp.profile' or path not in seccomp_paths(vmid):
            continue
        if path.is_symlink():
            raise ValueError(translate('The seccomp profile is not restored over a symbolic link'))
        try:
            if path.read_text() == SECCOMP_CONTENT:
                continue
        except OSError:
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        # pmxcfs assigns its own permissions.
        path.write_text(SECCOMP_CONTENT)
        written.append(path)
    return written


LOCAL_CONFIGS = Path('/etc/pve/lxc')
GUEST_CONFIGS = Path('/etc/pve/nodes')
# The lock Proxmox takes around every change to a container's configuration,
# and how long it waits for it.
PVE_LOCKS = Path('/run/lock/lxc')
PVE_LOCK_WAIT = 10


def migrate_legacy_seccomp(root):
    """Move the relaxed seccomp profile of the containers of this node that
    still name it in the folder of the node that installed them to the folder
    every node reads, so a migrated container still starts. The configuration
    and the record change together, under the registry lock; a snapshot or
    another guest that still names the old profile keeps it. Returns the
    containers moved."""
    import oci_instances as instances
    moved = []
    with instances.locked(root):
        for path in sorted(root.glob('*/oci-compose.json')):
            try:
                vmid = int(path.parent.name)
                record = instances.read(root, vmid)
                options = (record.get('deployment', {}).get('security') or {}).get('options') or {}
                if (record.get('status') != 'installed' or record.get('pending_transaction')
                        or record.get('pending_stack_transaction') or options.get('seccomp_profile') != 'unconfined'):
                    continue
                if _move_seccomp(root, vmid, record):
                    moved.append(vmid)
                else:
                    # Kept earlier for a clone or a snapshot that named it.
                    _drop_unused_legacy(vmid)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
                continue
    return moved


@contextlib.contextmanager
def _pve_config_lock(vmid):
    """Proxmox's lock on the configuration of `vmid`: True while held, False
    when it was not free within the time Proxmox itself waits."""
    PVE_LOCKS.mkdir(parents=True, exist_ok=True)
    with open(PVE_LOCKS / f'pve-config-{int(vmid)}.lock', 'a') as handle:
        deadline = time.monotonic() + PVE_LOCK_WAIT
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.1)
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _profile_named(path):
    """Whether a guest configuration of the cluster, in any section, names
    the profile: a clone or a restored copy keeps the line of its original."""
    line = f'lxc.seccomp.profile: {path}'
    try:
        return any(line in conf.read_text(errors='ignore').split('\n')
                   for conf in GUEST_CONFIGS.glob('*/lxc/*.conf'))
    except OSError:
        return True


def _drop_unused_legacy(vmid):
    """Remove the node-local profile of `vmid` once no guest configuration of
    the cluster names it any more, in any section."""
    legacy = seccomp_path(vmid)
    if legacy.is_symlink() or not legacy.is_file() or _profile_named(legacy):
        return
    try:
        if legacy.read_text() == SECCOMP_CONTENT:
            legacy.unlink()
    except OSError:
        pass


def _move_seccomp(root, vmid, record):
    import oci_instances as instances
    from oci_installation_state import sha
    legacy, shared = seccomp_path(vmid), cluster_seccomp_path(vmid)
    old_line, new_line = f'lxc.seccomp.profile: {legacy}', f'lxc.seccomp.profile: {shared}'
    conf = LOCAL_CONFIGS / f'{vmid}.conf'
    if conf.is_symlink() or not conf.is_file():
        return False
    observed = record['observed']['config']
    if (observed.split('\n').count(old_line) != 1
            or old_line not in conf.read_text().partition('\n[')[0].split('\n')):
        return False
    # A start of the watchdog reads the profile the configuration names; the
    # registry lock held here keeps a new one from beginning.
    if instances.watchdog_start([vmid]) is not None:
        return False
    if shared.is_symlink():
        raise ValueError(translate('The seccomp profile is not restored over a symbolic link'))
    with _pve_config_lock(vmid) as held:
        if not held:
            return False
        if instances.identity(instances.command('pct', 'config', str(vmid))) != record['installation_id']:
            return False
        baseline = record['observed'].get('api_config_sha256')
        api_path = f'/nodes/{instances.local_node()}/lxc/{vmid}/config'
        unchanged = bool(baseline) and instances.api_hash(
            instances.command('pvesh', 'get', api_path, '--output-format', 'json')) == baseline
        text = conf.read_text()
        current, separator, snapshots = text.partition('\n[')
        lines = current.split('\n')
        # A backup, migration or snapshot in progress owns the configuration.
        if lines.count(old_line) != 1 or any(line.startswith('lock:') for line in lines):
            return False
        shared.parent.mkdir(parents=True, exist_ok=True)
        if not shared.is_file() or shared.read_text() != SECCOMP_CONTENT:
            # pmxcfs assigns its own permissions.
            shared.write_text(SECCOMP_CONTENT)
        lines[lines.index(old_line)] = new_line
        conf.write_text('\n'.join(lines) + separator + snapshots)
        try:
            config = '\n'.join(new_line if line == old_line else line for line in observed.split('\n'))
            updated = dict(record, observed=dict(record['observed'], config=config,
                                                 config_sha256=sha(config.encode())))
            if unchanged:
                updated['observed']['api_config_sha256'] = instances.api_hash(
                    instances.command('pvesh', 'get', api_path, '--output-format', 'json'))
            instances.write(instances.location(root, vmid), updated)
        except BaseException:
            conf.write_text(text)
            raise
        _drop_unused_legacy(vmid)
    try:
        import oci_carried_record
        # An edit in place, as any other change of settings: a container
        # restored or rolled back is still recognised as such.
        oci_carried_record.carry(root, vmid, mount_stopped=False)
    except Exception:
        # The copies are written again the next time the application is managed.
        pass
    return True


def rendered_ids(config):
    """The users the tmpfs mounts of a running container were rendered with,
    each as a configuration: a tmpfs owned by the image user keeps the one it
    was mounted with until a user set in Proxmox since reaches it on the
    next rebuild."""
    pairs = dict.fromkeys(re.findall(r'^lxc\.mount\.entry: tmpfs .*[ ,]uid=([0-9]+),gid=([0-9]+)[ ,]',
                                     config.decode(), re.MULTILINE))
    return [f'lxc.init.uid: {uid}\nlxc.init.gid: {gid}\n'.encode() for uid, gid in pairs]


def check(config, deployment, vmid, *ids_configs):
    """The tmpfs mounts and includes of a container. A tmpfs owned by the
    image user follows the user of the configuration, or the one of any of
    the ids_configs."""
    lines = config.decode().splitlines()
    actual = sorted(line.split(': ',1)[1] for line in lines if line.startswith('lxc.mount.entry: tmpfs '))
    if not any(actual == sorted(tmpfs_lines(deployment, source)) for source in (config, *ids_configs)):
        raise ValueError(translate('The tmpfs mounts of the container differ from the saved record'))
    includes = [line.split(': ',1)[1] for line in lines if line.startswith('lxc.include: ')]
    if deployment.get('host_monitor'):
        if not host_monitor_include(includes):
            raise ValueError(translate('The host monitor include is unknown or differs from the saved record'))
        return
    content = sysctl_content(deployment)
    allowed = [[str(include_path(vmid))], [str(legacy_include_path(vmid))]] if content else [[]]
    if includes not in allowed:
        raise ValueError(translate('The sysctl include is unknown or differs from the saved record'))
    if content:
        path = Path(includes[0])
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError(translate('The sysctl include is not a safe host file'))
        if path.read_text() != content:
            raise ValueError(translate('The sysctl content was modified outside the saved record'))


# Lines a user can set in Proxmox in place of the engine's: who the
# application runs as, where it starts and how it is stopped.
LXC_OVERRIDES = ('lxc.init.uid', 'lxc.init.gid', 'lxc.init.groups', 'lxc.init.cwd', 'lxc.signal.halt')


def lxc_key(line):
    return line.split(':', 1)[0].strip()


def without_custom_lxc(config, *deployments):
    """The configuration without the raw lxc.* lines the user added in Proxmox
    and the deployments carry: a new container gets them back as they are, and
    they are not part of what is checked. Each is taken out as many times as
    a deployment carries it: the same line written by the engine stays. A
    line in place of the engine's (LXC_OVERRIDES) stays as well: the container
    runs with it, its tmpfs owners included."""
    custom = Counter()
    for deployment in deployments:
        custom |= Counter(line for line in deployment.get('custom_lxc', []) if lxc_key(line) not in LXC_OVERRIDES)
    if not custom:
        return config
    kept = []
    for line in config.splitlines(keepends=True):
        text = line.decode().rstrip('\n')
        if custom[text] > 0:
            custom[text] -= 1
        else:
            kept.append(line)
    return b''.join(kept)


def engine_lxc(deployment, config):
    """The raw lxc.* lines the engine writes for a deployment: those of its USB
    devices and of its tmpfs mounts."""
    try:
        written = set(usb_passthrough.lines(deployment))
    except ValueError:
        written = set()
    try:
        written |= {f'lxc.mount.entry: {line}' for line in tmpfs_lines(deployment, config)}
    except (ValueError, KeyError):
        pass
    return written


FILE_BIND = re.compile(r'(/\S+) \S+ none bind,create=file(,ro)? 0 0')


def file_binds(config):
    """The host files mounted in the container: {source: read only}. Proxmox
    takes a directory as a mount point and a single file as a raw LXC entry,
    so these are not among the mount points."""
    found = {}
    for line in config.decode().splitlines():
        match = FILE_BIND.fullmatch(line.split(': ', 1)[1]) if line.startswith('lxc.mount.entry: ') else None
        if match:
            found[match.group(1)] = bool(match.group(2))
    return found


def filter_config(config, deployment, *ids_configs):
    """The configuration without the entries of the mounts the deployment
    declares itself: what is left belongs to the acceleration profile."""
    import oci_console
    config = without_custom_lxc(oci_console.without_dhcp_hook(usb_passthrough.without(nested_mounts.without(config))),
                                deployment)
    declared = {line for source in (config, *ids_configs) for line in tmpfs_lines(deployment, source)}
    files = {m['source'] for m in deployment.get('mounts', []) if m.get('type') == 'host-bind'}

    def own(line):
        entry = line.decode().strip().split(': ', 1)[1]
        match = FILE_BIND.fullmatch(entry)
        return entry in declared or bool(match and match.group(1) in files)
    return b''.join(line for line in config.splitlines(keepends=True)
                    if not line.startswith(b'lxc.include: ') and not (
                        line.startswith(b'lxc.mount.entry: ') and own(line)))


def recovery_ids(state):
    """The configurations a tmpfs owned by the image user of a journal can
    have been rendered with: the one before the operation, and the owners its
    tmpfs mounts had then."""
    before_config = state.get('before_config')
    if not isinstance(before_config, str):
        return []
    return [before_config.encode(), *rendered_ids(before_config.encode())]


def check_recovery(config, state):
    plans = [state.get(key, {}).get('deployment', {}) for key in ('record', 'candidate_contract')]
    config = without_custom_lxc(config, *plans)
    configs = [config, *recovery_ids(state)]
    permitted = {line for plan in plans for source in configs for line in tmpfs_lines(plan, source)}
    for line in config.decode().splitlines():
        if line.startswith('lxc.mount.entry: tmpfs ') and line.split(': ', 1)[1] not in permitted:
            raise ValueError(translate('A tmpfs mount is not part of the journal; recovery blocked'))
        if line.startswith('lxc.include: '):
            path = Path(line.split(': ', 1)[1])
            if any(plan.get('host_monitor') for plan in plans) and host_monitor_include([str(path)]):
                continue
            if path not in (include_path(state['vmid']), legacy_include_path(state['vmid'])):
                raise ValueError(translate('An include is not part of the journal; recovery blocked'))
            contents = {sysctl_content(plan) for plan in plans} - {''}
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                    or path.read_text() not in contents):
                raise ValueError(translate('An include was modified outside the journal; recovery blocked'))


def restore(deployment, vmid):
    content = sysctl_content(deployment)
    if not content:
        return
    path = include_path(vmid)
    if path.is_symlink():
        raise ValueError(translate('The sysctl include is not restored over a symbolic link'))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.oci-sysctl-')
    try:
        with os.fdopen(fd, 'w') as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        # pmxcfs uses fixed permissions; ordinary filesystem fixtures still
        # receive an explicit restrictive mode.
        if Path('/etc/pve') not in path.parents:
            os.chmod(temporary, 0o640)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--render-tmpfs', nargs=2, metavar=('DEPLOYMENT', 'CONFIG'))
    parser.add_argument('--migrate-seccomp', action='store_true')
    args = parser.parse_args()
    if args.migrate_seccomp:
        import oci_instances
        migrate_legacy_seccomp(oci_instances.ROOT)
    elif args.render_tmpfs:
        print(render_tmpfs(*args.render_tmpfs), end='')
