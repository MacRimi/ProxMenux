#!/usr/bin/env python3
"""Recoverable, explicit OCI operations using saved instance contracts.

First execution profile: local, unprivileged standalone CTs with backed-up
managed mounts and explicitly acknowledged host directories. No automatic
adoption, stack updates or storage migration.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import decimal
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import stat
import tarfile
import tempfile
import sys
import time
import uuid
from urllib.parse import unquote

import oci_instances as instances
import oci_native_reads as native_reads
from oci_installation_state import (container_curl, disk_size_gb, existing_disk_size, follow_moved_image,
                                    follow_catalog_volume_files,
                                    image_from_archive, parse_config, private_directory, proxmox_mount_options, same_image, sha,
                                    stated_image_volumes, transient_image_volumes, unmounted_image_volumes,
                                    guest_identity_override, without_guest_identity, is_port_variable, told_port,
                                    with_image_reference, listed_snapshots)
from verify_oci_archive import verify_archive
import oci_host_mounts as host_mounts
import oci_mount_idmap as mount_idmap
from oci_installation_state import catalog_rootfs_volumes, rootfs_volume_targets
import oci_nested_mounts as nested_mounts
import oci_usb_passthrough as usb_passthrough
import oci_accelerators as gpu_devices
import oci_runtime_settings as runtime_settings
import oci_stack_public_routes as public_routes
import oci_image_cache as image_cache
import oci_work_backup as work_backup
import oci_layer_paths as layer_paths
import oci_console
import oci_halt_relay as halt_relay
import oci_rootfs_carry as rootfs_carry
import oci_volume_files as volume_files
import oci_uncaught_log as uncaught_log
import oci_zfs_recovery as zfs_recovery
import oci_runtime
from oci_runtime import creatable_archive, USER_DATABASES
import oci_copy_progress as copy_progress
import oci_ui
from oci_ui import translate, msg_info, msg_ok, msg_warn, msg_error, msg_info2
import oci_mount_lock

TERMINAL = {'committed', 'rolled-back'}
BASIC = {'arch', 'cmode', 'console', 'tty', 'cores', 'cpulimit', 'cpuunits', 'description',
         'entrypoint', 'env', 'features', 'hostname', 'memory', 'net0', 'onboot',
         'ostype', 'rootfs', 'swap', 'tags', 'unprivileged',
         'lxc.init.cwd', 'lxc.init.uid', 'lxc.init.gid', 'lxc.init.groups',
         'lxc.signal.halt', 'lxc.environment.runtime',
         # A variable written as a plain line; the NVIDIA profile checks its own.
         'lxc.environment',
         # Creation time and identity, written and renewed by Proxmox VE.
         'meta',
         # The container's console log, set by the installer on every
         # creation; the rebuilt container gets it again the same way.
         'lxc.console.logfile',
         # The hook that marks each start in that log, set the same way.
         'lxc.hook.pre-start'}
# Their output is data (and may hold saved secrets); it is never logged.
DATA_COMMANDS = {('pct', 'config'), ('pvesh', 'get'), ('pct', 'df')}
# Host choices are independent of a Modify proposal prepared earlier.
HOST_PREFERENCES = ('watchdog', 'work_storage', 'stack_public_routes', 'updates_blocked')
LOG_DIR = Path(os.environ.get('OCI_LOG_DIR', '/var/log/proxmenux/oci'))
# The configuration files of the containers of this node, snapshots included.
CONFIG_DIR = Path('/etc/pve/lxc')
ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
SPINNER_FRAME = re.compile('^ ?[' + ''.join(oci_ui.FRAMES) + ']')
# The private log of this run, the journal that a failure leaves pending and,
# when the shared installer is what failed, its log and last lines.
_run = {'log': None, 'pending': [], 'journal': None, 'failed_log': None, 'failed_lines': None}


def non_persistent_image_volumes(template):
    """Image volumes the recipe states hold no data, which stay in the
    rootfs. One the installation left out (a 'skip' choice) may hold data:
    an update carries it into the new container."""
    return stated_image_volumes(template)


def skipped_image_volumes(template):
    """Image volumes the installation could leave out, and not stated
    without data."""
    return transient_image_volumes(template) - stated_image_volumes(template)


def screen_text(line):
    """What a terminal shows for one output line, without colours."""
    parts = [SPINNER_FRAME.sub('', ANSI.sub('', part)).rstrip() for part in line.split('\r')]
    parts = [part for part in parts if part.strip()]
    return parts[-1] if parts else ''


def log(text):
    """Private log of the operation; kept in memory until its directory exists."""
    if _run['log']:
        try:
            oci_ui.log(_run['log'], text)
        except OSError:
            pass
    else:
        _run['pending'].append(text)
        del _run['pending'][:-2000]


def log_output(stdout=None, stderr=None, limit=40):
    for content in (stdout, stderr):
        if not content:
            continue
        if isinstance(content, bytes):
            content = content.decode(errors='replace')
        lines = [text for text in (screen_text(line) for line in content.split('\n')) if text]
        if len(lines) > limit:
            log(f'  ... {len(lines) - limit} earlier lines omitted')
            lines = lines[-limit:]
        for text in lines:
            log('  ' + text[:500])


def _start_log(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as output:
        output.write(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} "
                     f"{Path(sys.argv[0]).name} {' '.join(sys.argv[1:])}\n")
        for line in _run['pending']:
            output.write(line.rstrip('\n') + '\n')
    _run.update(log=path, pending=[])
    # Helpers that follow the OCI_LOG convention (image verification) write here too.
    os.environ['OCI_LOG'] = str(path)


def open_log(directory):
    """transaction.log in the private directory of the operation."""
    if not _run['log']:
        try:
            _start_log(Path(directory) / 'transaction.log')
        except OSError:
            pass
    return _run['log']


def log_file(name):
    """The log of this run; a run that stopped before its transaction
    directory existed gets one in the OCI log directory."""
    if _run['log'] or not _run['pending']:
        return _run['log']
    safe = re.sub(r'[^A-Za-z0-9._-]', '_', name)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        _start_log(LOG_DIR / f"{safe}-{time.strftime('%Y%m%d-%H%M%S')}.log")
    except OSError:
        return None
    return _run['log']


def log_tail(path, count=12):
    with open(path, 'rb') as source:
        source.seek(0, os.SEEK_END)
        source.seek(max(0, source.tell() - 65536))
        data = source.read().decode(errors='replace')
    lines = [screen_text(line) for line in data.split('\n')]
    return [line for line in lines if line and not line.startswith('PROXMENUX_RESULT=')][-count:]


def command_name(cmd):
    if isinstance(cmd, (list, tuple)) and cmd:
        cmd = cmd[0]
    return Path(str(cmd)).name


def error_text(error):
    if isinstance(error, KeyError):
        return translate('The saved OCI record is incomplete or has an unexpected format.')
    if isinstance(error, subprocess.TimeoutExpired):
        return f"{translate('A command did not finish in time:')} {command_name(error.cmd)}"
    if isinstance(error, subprocess.CalledProcessError):
        return f"{command_name(error.cmd)} {translate('failed with exit code')} {error.returncode}"
    if isinstance(error, OSError):
        detail = error.strerror or str(error)
        return f"{translate('System error:')} {detail}" + (f' ({error.filename})' if error.filename else '')
    return str(error) or type(error).__name__


def installer_failure(path, count=10):
    """The error reported by the shared installer and the log lines before it."""
    try:
        lines = [screen_text(line).strip() for line in log_tail(path, 400)]
    except OSError:
        return None, []
    lines = [line for line in lines if line]
    errors = [i for i, line in enumerate(lines) if line.startswith('[ERROR] ')]
    if not errors:
        return None, lines[-count:]
    index = errors[-1]
    # The installer repeats its own log tail after the error; the lines before it suffice.
    first = next((i for i in errors if lines[i] == lines[index]), index)
    return lines[index][len('[ERROR] '):], lines[max(0, first - count):first]


def report_error(error, name='oci-lifecycle'):
    """Error line, the last lines of the private log and its path."""
    msg_error(error_text(error))
    path, lines = _run['failed_log'], _run['failed_lines']
    _run.update(failed_log=None, failed_lines=None)
    if path is None:
        path = log_file(name)
        try:
            lines = log_tail(path) if path else []
        except OSError:
            lines = []
    for line in lines or []:
        print(f'{oci_ui.TAB}  {line}', flush=True)
    if path:
        print(f"{oci_ui.TAB}{translate('Full log:')} {path}", flush=True)
    log(f'error: {type(error).__name__}: {error}')


def pending_journal():
    """The journal of this run when a failure left it open for recovery."""
    journal = _run['journal']
    if journal is None:
        return None
    try:
        phase = json.loads(Path(journal).read_text()).get('phase')
    except (OSError, ValueError):
        return journal
    return None if phase in TERMINAL else journal


def journal_phase():
    """The phase of the journal of this run; None when the run opened none."""
    journal = _run['journal']
    if journal is None:
        return None
    try:
        return json.loads(Path(journal).read_text()).get('phase')
    except (OSError, ValueError):
        return 'unknown'


def report_result(outcome):
    """Tell the caller that asked for it (OCI_RESULT_FILE) how the run ended:
    busy, updates-blocked, snapshots, host-sources, up-to-date, not-modified
    or restored."""
    path = os.environ.get('OCI_RESULT_FILE')
    if path:
        try:
            Path(path).write_text(outcome)
        except OSError:
            pass


def failure_result():
    """The outcome of a failed update or Modify, once its recovery ran; also
    returned."""
    phase = journal_phase()
    outcome = 'not-modified' if phase is None else 'restored' if phase == 'rolled-back' else None
    if outcome:
        report_result(outcome)
    return outcome


def report_skipped(error):
    """The reason of an operation that changed nothing because it needs a
    person, when it is one a scheduled run tells apart."""
    if isinstance(error, SnapshotsPresent):
        report_result('snapshots')
    elif isinstance(error, host_mounts.SourceChanged):
        report_result('host-sources')


def recovery_hint(after_recovery=False):
    if after_recovery:
        source = 'The recovery did not complete. Review the log and choose "{choice}" again for this container in the OCI management menu.'
        message = translate('The recovery did not complete. Review the log and choose "{choice}" again for this container in the OCI management menu.')
    else:
        source = 'The operation stopped halfway. Choose "{choice}" for this container in the OCI management menu.'
        message = translate('The operation stopped halfway. Choose "{choice}" for this container in the OCI management menu.')
    # A malformed cache entry must not leave the user without the menu choice.
    msg_warn((message if '{choice}' in message else source).replace(
        '{choice}', translate('Recover the previous installation')))


def recover_untouched(root, journal):
    """Close an operation that failed before the container was changed:
    start the container again and restore its record, so nothing is left to
    recover by hand. Returns whether it did."""
    try:
        # A short hold by the menu or the watchdog is waited for, as the
        # other engine operations do; it is not a reason to leave the
        # container stopped.
        with native_reads.session(log=log), instances.locked(root, timeout=instances.OPERATION_WAIT):
            state = json.loads(Path(journal).read_text())
            if state.get('coordinated') or state.get('phase') in TERMINAL:
                return False
            # A backup killed when it ran out of time leaves its lock.
            identity = (state.get('record') or {}).get('installation_id')
            if identity and state.get('phase') in STEP_LOCKS:
                release_stale_lock(state['vmid'], {state['phase']}, identity)
            if not as_found(state, run('pct', 'config', str(state['vmid']))):
                return False
            recover(root, Path(journal))
            return True
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        log(f'automatic recovery skipped: {error}')
        return False


def recover_failed_update(root, journal):
    """Attempt the guarded rollback after an update/Modify command fails.

    Unlike recovery of an untouched guest, replacement failures may have
    parked its volumes or removed its root disk. The existing recovery
    journal validates ownership, configuration and backup before restoring.
    Stack transactions remain the responsibility of their coordinator.
    """
    try:
        with native_reads.session(log=log), instances.locked(root, timeout=instances.OPERATION_WAIT):
            state = json.loads(Path(journal).read_text())
            if state.get('coordinated') or state.get('phase') in TERMINAL:
                return False
            recover(root, Path(journal))
            return True
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        log(f'automatic update recovery failed: {error}')
        return False


def fit(text):
    """A step line that is rewritten in place must not wrap."""
    return oci_ui.fit(text)


def run(*args):
    private_description = args[:2] == ('pct', 'set') and '--description' in args
    shown = [str(arg) for arg in args]
    if private_description:
        shown[shown.index('--description') + 1] = '[notes redacted]'
    log('$ ' + shlex.join(shown))
    fresh = native_reads.read(args)
    if fresh is not None:
        return fresh
    # OCI extraction enters an unprivileged user namespace; PVE's newly created
    # traversal directories must not inherit a caller's restrictive umask.
    pve_creation = (args[:2] in (('pct', 'create'), ('pct', 'restore'))
                    or args[0] == 'vzdump')
    umask = 0o022 if pve_creation else -1
    copies = copy_progress.copies_data(args)
    try:
        if copies and oci_ui.live():
            result = copy_progress.run(args, data_to_archive, umask)
        else:
            result = subprocess.run(args, capture_output=True, timeout=None if copies else 1800,
                                    close_fds=True, umask=umask)
    except subprocess.TimeoutExpired:
        log('  timeout')
        raise
    if result.returncode:
        log(f'  exit {result.returncode}')
    log_output(None if private_description or tuple(args[:2]) in DATA_COMMANDS else result.stdout,
               None if private_description else result.stderr)
    if result.returncode:
        locked = LOCKED.search(result.stderr or b'')
        error = RuntimeError(f"{args[0]} {translate('failed with exit code')} {result.returncode}"
                             + (f': {locked[0].decode()}' if locked else ''))
        error.stderr = None if private_description else result.stderr
        raise error
    if tuple(args[:2]) == ('pct', 'config'):
        return native_reads.pve_config_bytes(result.stdout)
    return result.stdout


def verify_recovery_archive(path, compression='zstd'):
    if zfs_recovery.is_fast(path):
        zfs_recovery.verify(path)
    else:
        run('gzip' if compression == 'gzip' else 'zstd', '-t', str(path))


def release_local_recovery(directory):
    """An already healthy guest stays recovered if optional cleanup is blocked."""
    try:
        zfs_recovery.cleanup(directory)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, StopIteration, subprocess.SubprocessError) as error:
        log(f'cleanup: {error}')
        msg_warn(f"{translate('The final cleanup did not complete:')} {error}")


def verified_backup(vmid, directory, compression, unidentified, show=False):
    """A stop-mode vzdump of vmid in directory that passes its integrity
    check. An archive that fails the check is written once more before the
    operation gives up."""
    suffix = 'zst' if compression == 'zstd' else 'gz'
    for attempt in (1, 2):
        # The application is stopped: another backup of the host is waited for
        # half an hour, not the three of Proxmox.
        run('vzdump', str(vmid), '--mode', 'stop', '--compress', compression,
            '--dumpdir', str(directory), '--tmpdir', '/var/tmp', '--lockwait', '30')
        backups = list(directory.glob(f'vzdump-lxc-*.tar.{suffix}'))
        if len(backups) != 1:
            raise ValueError(unidentified)
        try:
            run('zstd' if compression == 'zstd' else 'gzip', '-t', str(backups[0]))
            return backups[0]
        except RuntimeError:
            if attempt == 2:
                raise
        log('backup attempt 1/2 failed its integrity check')
        for damaged in directory.glob('vzdump-lxc-*'):
            damaged.unlink()
        if show:
            msg_warn(translate('The backup did not pass its integrity check; creating it again...'))


def filehash(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


_phase_clock_id = uuid.uuid4().hex


def time_phase(state, phase, prefix='phase'):
    """Accumulate active phase durations, never recovery downtime across processes."""
    now = time.monotonic()
    previous = state.get('phase')
    if (previous != phase and state.get('phase_clock_id') == _phase_clock_id
            and 'phase_started' in state):
        elapsed = max(0.0, now - state['phase_started'])
        timings = state.setdefault('phase_seconds', {})
        timings[previous] = round(timings.get(previous, 0.0) + elapsed, 3)
        log(f'{prefix} duration: {previous}: {elapsed:.3f}s')
    if previous != phase or state.get('phase_clock_id') != _phase_clock_id:
        state.update(phase_clock_id=_phase_clock_id, phase_started=now)


def checkpoint(path, state, phase):
    time_phase(state, phase)
    state['phase'] = phase
    instances.write(path, state)
    log(f'phase: {phase}')


def same_directory(first, second):
    """Two host directories as written in a record and a container: a trailing
    slash, which ProxMenux 1.2.8 saved, names the same directory."""
    return str(first).rstrip('/') == str(second).rstrip('/') and bool(str(first).strip('/'))


def mounts(config):
    result = {}
    for key, value in parse_config(config).items():
        if re.fullmatch(r'mp[0-9]+', key):
            source, *options = value.split(',')
            options = dict(item.split('=', 1) for item in options if '=' in item)
            target = options.get('mp')
            if not target or target in result:
                raise ValueError(translate('Ambiguous mount points in the container'))
            result[target] = {'key': key, 'value': value, 'volume': source, **options}
    return result


def unused_volumes(config):
    return {key: value for key, value in parse_config(config).items()
            if re.fullmatch(r'unused[0-9]+', key)}


def unbacked_paths(state):
    """Container paths of the Proxmox volumes left out of backups before the
    operation. The backup does not hold their content: a recovery gives the
    volume itself back."""
    deployment = (state.get('record') or {}).get('deployment', {})
    paths = {m['container_path'] for m in deployment.get('mounts', [])
             if m.get('type') == 'managed-volume' and m.get('backup') is False}
    paths |= {target for target, mount in mounts(state.get('before_config', '').encode()).items()
              if not mount['volume'].startswith('/') and mount.get('backup', '0') != '1'}
    return paths


def move_retained_unused(state, to_stage):
    """Unused disks are not in vzdump. Park and return them separately, using
    PVE's volume reassignment API, never --delete (which frees an unused disk).
    The journal's keys and both ownership markers also make retries safe."""
    keys = set(state.get('retained_unused', {}))
    if not keys:
        return
    vmid, stage = state['vmid'], state['stage']
    guest_marker = state['record']['installation_id']
    holder_marker = 'proxmenux-transaction=' + state['id']
    source, target = (vmid, stage) if to_stage else (stage, vmid)
    source_marker, target_marker = ((guest_marker, holder_marker) if to_stage
                                    else (holder_marker, guest_marker))
    for key in sorted(keys):
        present = unused_volumes(owned(source, source_marker))
        destination = unused_volumes(owned(target, target_marker))
        if key not in present:
            if key in destination:
                continue  # Already reassigned before an interruption.
            raise ValueError(translate('There are extra disks or bind mounts outside the journal; the rootfs is not replaced'))
        if key in destination or (to_stage and present.keys() - keys):
            raise ValueError(translate('There are extra disks or bind mounts outside the journal; the rootfs is not replaced'))
        run('pct', 'move-volume', str(source), key, '--target-vmid', str(target), '--target-volume', key)


def is_file_bind(mount, files=()):
    return mount['type'] == 'host-bind' and (mount['source'] in files or Path(mount['source']).is_file())


# The host paths the installer mounts as the recipe gives them, never asking.
SYSTEM_BIND_PREFIXES = ('/dev/', '/proc/', '/sys/', '/run/', '/var/run/')


def declared_sources(contract):
    """The host paths the recipe mounts on its own: those of a host monitor,
    and the system paths of its volumes, such as /run/dbus."""
    template = contract.get('template') or {}
    profile = template.get('proxmox', {}).get('installer_profile', {})
    declared = set()
    if contract['deployment'].get('host_monitor'):
        declared |= {item['source'] for item in profile.get('host_monitor_mounts', [])}
    system = {}
    for volume in template.get('container_contract', {}).get('volumes', []):
        source = str(volume.get('compose_source_example') or volume.get('container_path') or '')
        if 'host-bind' in volume.get('installation_choice', []) and (
                source.startswith(SYSTEM_BIND_PREFIXES)
                or str(volume.get('container_path', '')).startswith(SYSTEM_BIND_PREFIXES)):
            system[volume['container_path']] = source
    declared |= {mount['source'] for mount in contract['deployment'].get('mounts', [])
                 if mount['type'] == 'host-bind' and system.get(mount['container_path']) == mount['source']}
    return declared


def profile_keys(deployment):
    """The raw LXC settings the installer writes for what the application
    declares, and writes again on the rebuilt container."""
    keys = set()
    security = deployment.get('security', {})
    options = security.get('options') or {}
    if options.get('apparmor_profile'):
        keys.add('lxc.apparmor.profile')
    if options.get('seccomp_profile'):
        keys.add('lxc.seccomp.profile')
    if options.get('no_new_privileges'):
        keys.add('lxc.include')
    if options.get('drop_all_capabilities'):
        keys.update(('lxc.cap.drop', 'lxc.cap.keep'))
    keys.update(f"lxc.prlimit.{limit['name']}" for limit in deployment.get('resources', {}).get('rlimits') or [])
    if deployment.get('host_monitor'):
        keys.update(('lxc.include', 'lxc.net.0.type', 'lxc.hook.mount'))
    return keys


GUESSED_ENDPOINT = 'compose-first-tcp-port-fallback'
# curl exit codes for a port that accepted the connection and answered in a
# protocol other than HTTP: HTTP/0.9 refused, weird reply, empty reply, reset.
NON_HTTP_ANSWER = (1, 8, 52, 56)


def probe_http(args):
    """Run one curl probe and return its output and exit code."""
    log('$ ' + shlex.join(str(arg) for arg in args))
    try:
        result = subprocess.run(args, capture_output=True, timeout=60, close_fds=True)
    except subprocess.TimeoutExpired:
        return b'', -1
    return result.stdout, result.returncode


def setup_then_web_port(template, check):
    """AdGuard Home answers its setup wizard on 3000 and, once set up, its web UI
    on 80. A check on 3000, derived or saved with an installation, takes 80 too."""
    if (template.get('id') == 'image-adguard-home' and check.get('port') == 3000
            and not check.get('alternative_ports')):
        return dict(check, alternative_ports=[80])
    return check


# Applications whose web address can be moved or turned off with a variable.
PORT_VARIABLES = {'linuxserver-adguardhome-sync': 'API_PORT'}


# Applications whose web interface a variable turns off: JDownloader in
# headless mode is driven from my.jdownloader.org and serves nothing on 5800.
WEB_OFF_VARIABLES = {'image-jdownloader': ('JDOWNLOADER_HEADLESS', ('1', 'true', 'yes'))}


def web_turned_off(template, check, environment):
    """With its web interface turned off, the container only has to keep running."""
    name, values = WEB_OFF_VARIABLES.get(template.get('id'), (None, ()))
    value = str((environment or {}).get(name, '')).strip().lower() if name else ''
    if value in values and check.get('type') not in ('running', 'haos'):
        # Decided again at each operation, never saved: the web check comes
        # back when the variable is removed.
        return {'type': 'running', 'timeout_seconds': 90, 'stability_seconds': 20, 'web_turned_off': True}
    return check


def port_from_variable(template, check, environment):
    """A derived check follows the port the application was told to use; with
    the port turned off (0), the container only has to keep running."""
    name = PORT_VARIABLES.get(template.get('id'))
    value = str((environment or {}).get(name, '')).strip() if name else ''
    if not value.isdigit() or check.get('type') in ('running', 'haos'):
        return check
    if int(value) == 0:
        return {'type': 'running', 'timeout_seconds': 90, 'stability_seconds': 20}
    if int(value) <= 65535:
        return dict(check, port=int(value))
    return check


def plan_environment(deployment):
    return {item.get('name'): item.get('value') for item in (deployment or {}).get('environment', [])
            if isinstance(item, dict)}


def config_environment(config):
    """The variables the container runs with: Proxmox's env property, with its
    entries separated by NUL, and the runtime and plain environment lines of
    LXC. A variable set twice takes its last value, as it does in LXC."""
    values = {}
    for line in config.decode(errors='replace').splitlines():
        if line.startswith(('lxc.environment.runtime: ', 'lxc.environment: ')):
            entries = [line.split(': ', 1)[1]]
        elif line.startswith('env: '):
            entries = line.split(': ', 1)[1].split('\0')
        else:
            continue
        for entry in entries:
            name, sep, value = entry.partition('=')
            if sep and name:
                values[name] = value
    return values


# The check of an application without a web address, or whose web address
# cannot be asked: the container only has to keep running.
RUNNING_CHECK = {'type': 'running', 'timeout_seconds': 90, 'stability_seconds': 20}


def port_from_contract(template, check, environment):
    """A port variable of the recipe, whose example is the port of the check,
    moves the check to the port the container was told to use; with the port
    turned off (0), the container only has to keep running."""
    if check.get('type') in ('running', 'haos'):
        return check
    port = told_port(template, check.get('port', ''), environment)
    if port is None:
        return check
    return dict(RUNNING_CHECK) if port == 0 else dict(check, port=port)


def derived_healthcheck(template):
    """The check of the first web address of the recipe, before the variables
    of the container are applied; None without one."""
    for endpoint in template.get('first_run', {}).get('endpoints', []):
        path = str(endpoint.get('path') or '/')
        if (endpoint.get('scheme') in ('http', 'https') and str(endpoint.get('port', '')).isdigit()
                and path.startswith('/') and not any(c.isspace() for c in path)):
            check = {'scheme': endpoint['scheme'], 'port': int(endpoint['port']), 'path': path,
                     'timeout_seconds': 300, 'request_timeout_seconds': 10, 'stability_seconds': 4,
                     'verify_tls': False, 'accept_any_status': True}
            check = setup_then_web_port(template, check)
            # A port taken from the compose file because the recipe names no
            # web address may serve a database or SSH: any answer counts.
            if endpoint.get('source') == GUESSED_ENDPOINT:
                check['accept_non_http'] = True
            return check
    return None


def is_derived_healthcheck(template, check):
    """A saved check that ProxMenux derived from the web address, not the
    recipe's own: it is derived again at each operation. Records saved before
    derived checks were marked hold exactly what the derivation gives."""
    if not isinstance(check, dict):
        return False
    if check.get('derived'):
        return True
    derived = derived_healthcheck(template)
    if derived is None:
        # Without a web address both give the same check.
        return False
    if check == RUNNING_CHECK:
        # Only a port turned off with a variable made a web address "running".
        return template.get('id') in PORT_VARIABLES
    optional = ('alternative_ports', 'accept_non_http', 'port')
    same = ({k: v for k, v in check.items() if k not in optional}
            == {k: v for k, v in derived.items() if k not in optional})
    moved = check.get('port') == derived['port'] or template.get('id') in PORT_VARIABLES
    return same and moved


def effective_healthcheck(template, environment=None):
    """The template's own health check or, when it has none, one derived from
    its web address: any HTTP answer below 500 means the application is up.
    A port variable of the container moves either of them."""
    profile = template.get('proxmox', {}).get('installer_profile', {})
    check = profile.get('startup_healthcheck')
    if check and not is_derived_healthcheck(template, check):
        check = port_from_contract(template, setup_then_web_port(template, check), environment)
        return web_turned_off(template, check, environment)
    if profile.get('haos_healthcheck'):
        # Home Assistant OS has a check of its own: Supervisor, Core and the
        # services it runs inside. The installer runs it on the new container.
        return {'type': 'haos', 'timeout_seconds': int(profile['haos_healthcheck'].get('timeout_seconds', 1200))}
    check = derived_healthcheck(template)
    if check:
        check = port_from_contract(template, port_from_variable(template, check, environment), environment)
        return web_turned_off(template, check, environment)
    # Without a web address, the new image must at least keep the container running.
    return dict(RUNNING_CHECK)


def planned_healthcheck(template, deployment):
    """The check an operation gives the container of this recipe and
    deployment, a new installation included."""
    return effective_healthcheck(template, plan_environment(deployment))


# The Tailscale recipe first served its web interface on 0.0.0.0:5252. Once the
# web client of Tailscale is turned on, tailscaled takes that port on its own
# address and the container stopped at every start; subnet routes also need
# forwarding inside the container. A saved recipe with that exact command gets
# the current one. A command the user set in Proxmox is kept by the record.
TAILSCALE_PREVIOUS_ENTRYPOINT = ('/bin/sh -c "tailscaled --state=/var/lib/tailscale/tailscaled.state & sleep 10; '
                                 'tailscale web --listen 0.0.0.0:5252"')
TAILSCALE_ENTRYPOINT = ('/bin/sh -c \'sysctl -w net.ipv4.ip_forward=1 net.ipv6.conf.all.forwarding=1 >/dev/null 2>&1; tailscaled --state=/var/lib/tailscale/tailscaled.state & i=0; while [ $i -lt 60 ]; do lan=$(ip -4 addr show dev eth0 2>/dev/null | sed -n "s/.*inet \\([0-9.]*\\)\\/.*/\\1/p" | head -n 1); [ -n "$lan" ] && break; i=$((i+1)); sleep 1; done; sleep 10; exec tailscale web --listen "${lan:-0.0.0.0}:5252"\'')

# After an image change Hermes migrates its configuration and rebuilds the
# dependencies of its plugins before it answers. A saved recipe with the first
# check gets the current wait; a check the user changed is kept.
HERMES_PREVIOUS_HEALTHCHECK = {'scheme': 'http', 'port': 9119, 'path': '/', 'verify_tls': True,
                               'timeout_seconds': 180, 'request_timeout_seconds': 5, 'stability_seconds': 4}
HERMES_HEALTHCHECK_TIMEOUT = 600


def current_recipe(template):
    profile = template.get('proxmox', {}).get('installer_profile', {})
    runtime = profile.get('runtime', {})
    if (template.get('id') == 'image-tailscale'
            and runtime.get('compose_entrypoint') == TAILSCALE_PREVIOUS_ENTRYPOINT):
        runtime['compose_entrypoint'] = TAILSCALE_ENTRYPOINT
    if template.get('id') == 'image-hermes' and profile.get('startup_healthcheck') == HERMES_PREVIOUS_HEALTHCHECK:
        profile['startup_healthcheck'] = dict(HERMES_PREVIOUS_HEALTHCHECK, timeout_seconds=HERMES_HEALTHCHECK_TIMEOUT)
    follow_moved_image(template)
    follow_catalog_volume_files(template)


def without_derived_healthcheck(template):
    """A copy of the template without the check ProxMenux derived: the
    variables of each operation decide that check, not the recipe."""
    result = copy.deepcopy(template)
    profile = result.get('proxmox', {}).get('installer_profile', {})
    if (profile.get('startup_healthcheck') or {}).get('derived'):
        del profile['startup_healthcheck']
    return result


def with_default_healthcheck(contract):
    """The contract with the check ProxMenux derives from the web address,
    marked as derived so that each operation derives it again. The recipe's own
    check is kept as it is: what the variables change is decided each time."""
    template = contract['template']
    current_recipe(template)
    profile = template.get('proxmox', {}).get('installer_profile', {})
    saved = profile.get('startup_healthcheck')
    if saved and not is_derived_healthcheck(template, saved):
        return contract
    profile.pop('startup_healthcheck', None)
    check = planned_healthcheck(template, contract.get('deployment'))
    if check and check.get('type') != 'haos' and not check.get('web_turned_off'):
        template.setdefault('proxmox', {}).setdefault('installer_profile', {})['startup_healthcheck'] = dict(
            check, derived=True)
    return contract


def candidate_contract(record, operation, proposal=None):
    if record.get('status') != 'installed':
        raise ValueError(translate('The instance is not ready; review its pending operation'))
    if operation not in ('update', 'recreate'):
        raise ValueError(translate('Unsupported operation'))
    if operation == 'update':
        if proposal is not None:
            raise ValueError(translate('An update does not accept configuration changes'))
        candidate = without_engine_lxc(with_sound_nodes(with_usb_identity(with_default_healthcheck(with_own_address(copy.deepcopy(record), record)))))
        follow_catalog_volumes(candidate, record)
        return candidate
    if not isinstance(proposal, dict) or proposal.get('operation') != 'recreate':
        raise ValueError(translate('Recreating requires a confirmed proposal'))
    if (proposal.get('base_config_sha256') is not None
            and proposal['base_config_sha256'] != record['observed']['config_sha256']):
        raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
    candidate = proposal['candidate']
    if (candidate.get('vmid') != record['vmid']
            or candidate.get('installation_id') != record['installation_id']
            or candidate['template']['id'] != record['template']['id']
            or candidate['deployment'].get('vmid') != record['vmid']):
        raise ValueError(translate('The proposal changes the identity of the instance'))
    # Only desired state is editable; caller cannot forge observed evidence.
    result = copy.deepcopy(record)
    result.update(template=copy.deepcopy(candidate['template']),
                  deployment=copy.deepcopy(candidate['deployment']))
    # What ProxMenux was told about how to treat the application is not part
    # of what is being edited: it stays as the record has it now.
    for key in HOST_PREFERENCES:
        if key in record['deployment']:
            result['deployment'][key] = copy.deepcopy(record['deployment'][key])
        else:
            result['deployment'].pop(key, None)
    with_catalog_rootfs_volumes(result, record)
    return without_engine_lxc(with_sound_nodes(with_usb_identity(with_default_healthcheck(with_own_address(result, record)))))


def with_own_address(candidate, record):
    """A container given another fixed address, in Proxmox or in Modify: the
    variables built from its address take the new one."""
    instances.follow_address(candidate['deployment'], candidate.get('template'), record)
    return candidate


def without_engine_lxc(candidate):
    """A line the user wrote in Proxmox that the engine now writes itself, for
    a USB device or a tmpfs mount added since, is the engine's: the new
    container gets it once, and it is checked with the others."""
    deployment = candidate['deployment']
    if not deployment.get('custom_lxc'):
        return candidate
    written = runtime_settings.engine_lxc(deployment, candidate.get('observed', {}).get('config', '').encode())
    kept = [line for line in deployment['custom_lxc'] if line.strip() not in written]
    if kept:
        deployment['custom_lxc'] = kept
    else:
        deployment.pop('custom_lxc')
    return candidate


def with_usb_identity(candidate):
    """A container installed when USB devices were passed by their node gets
    them by their identity when it is rebuilt, so a reboot that numbers them
    again does not leave it unable to start."""
    deployment = candidate['deployment']
    if deployment.get('devices'):
        deployment['devices'] = usb_passthrough.migrated(deployment['devices'])
    return candidate


def with_sound_nodes(candidate):
    """A /dev/snd passed as a whole from Compose is rebuilt as the ALSA nodes
    the installer passed for it, one entry each, without the links under
    /dev/snd; the check of the current container makes sure they are the
    lines it has."""
    deployment = candidate['deployment']
    if deployment.get('devices'):
        deployment['devices'] = gpu_devices.sound_nodes(deployment['devices'])
    return candidate


# Proxmox settings the rebuilt container gets back exactly as they are: the
# LAN leg ProxMenux adds to a suite or stack member, the start order, the tags
# and what the user set there. ProxMenux does not decide any of them.
KEPT_AS_IS = ('net1', 'startup', 'tags', 'features', 'nameserver', 'searchdomain', 'timezone',
              'cpulimit', 'cmode', 'console', 'tty', 'hookscript', 'protection')
# Any other network device the user added in Proxmox goes back as it is too.
# The number is bounded to two digits.
EXTRA_NETWORK = re.compile(r'net(?:[2-9]|[1-9][0-9])')


def kept_as_is(key):
    """Whether a Proxmox setting goes back to the rebuilt container as it is."""
    return key in KEPT_AS_IS or bool(EXTRA_NETWORK.fullmatch(key))


ADOPTABLE = {'memory': ('resources', 'memory_mb'), 'swap': ('resources', 'swap_mb'),
             'cores': ('resources', 'cores'), 'cpulimit': ('resources', 'cores'),
             'cpuunits': ('resources', 'cpu_units'), 'onboot': (None, 'onboot'),
             'hostname': (None, 'hostname'), 'entrypoint': (None, 'custom_entrypoint'),
             'bridge': ('network', 'bridge'), 'ipv4': ('network', 'ipv4'),
             'gateway': ('network', 'gateway'), 'firewall': ('network', 'firewall'),
             'vlan_tag': ('network', 'vlan_tag')}


def take_adopted(target, name, value):
    """Store a setting adopted from Proxmox. A start command no longer set by
    the user is not kept: the container follows the image."""
    if name == 'custom_entrypoint' and value is None:
        target.pop(name, None)
    else:
        target[name] = value


def network_fields(net):
    """What a network line says that the record of an application keeps."""
    fields = dict(item.split('=', 1) for item in (net or '').split(',') if '=' in item)
    tag = fields.get('tag')
    # A line without ip= sets no IPv4 address, the same as ip=manual.
    return {'bridge': fields.get('bridge'), 'ipv4': fields.get('ip') or ('manual' if fields else None),
            'gateway': fields.get('gw'),
            'firewall': fields.get('firewall', '0') == '1', 'vlan_tag': int(tag) if tag else None}


# What the engine writes itself among the lxc.* lines of a container.
ENGINE_LXC = ('lxc.environment', 'lxc.init.', 'lxc.signal.', 'lxc.console.', 'lxc.hook.', 'lxc.include',
              'lxc.idmap', 'lxc.mount.auto')
# Of those, the ones a user can set in Proxmox in place of what the recipe
# says. The rebuilt container gets the user's value instead of the recipe's.
LXC_OVERRIDES = runtime_settings.LXC_OVERRIDES
lxc_key = runtime_settings.lxc_key


def check_lxc_overrides(deployment):
    """The values a user set in place of the recipe's, checked as the
    installer checks them, before anything is stopped. A user or group takes
    the range the installer gives the application user; the groups of an
    unprivileged container, the IDs it maps."""
    unprivileged = deployment.get('security', {}).get('unprivileged', True) is not False
    for line in deployment.get('custom_lxc', []):
        key = lxc_key(line)
        if key not in LXC_OVERRIDES:
            continue
        value = line.split(':', 1)[1].strip()
        if key in ('lxc.init.uid', 'lxc.init.gid'):
            valid = re.fullmatch(r'[0-9]{1,10}', value) and int(value) < (
                mount_idmap.CONTAINER_IDS if unprivileged else mount_idmap.LIMIT)
        elif key == 'lxc.init.groups':
            valid = re.fullmatch(r'[0-9]+(?:,[0-9]+)*', value) and not (
                unprivileged and any(int(group) >= mount_idmap.CONTAINER_IDS for group in value.split(',')))
        elif key == 'lxc.init.cwd':
            valid = value.startswith('/') and not any(c.isspace() for c in value)
        else:
            valid = re.fullmatch(r'SIG[A-Z0-9]+', value)
        if not valid:
            raise ValueError(f"{translate('A setting changed in Proxmox has a value the new container cannot use:')} {line}")


def refuse_container_idmap(keys):
    """The ID map of the whole container is the engine's: a mapping for a
    host directory is set per mount, in OCI Modify."""
    if any(key == 'lxc.idmap' for key in keys):
        raise ValueError(translate('The user ID map of the container (lxc.idmap) was changed in Proxmox. ProxMenux cannot keep that change: remove those lines and map the IDs of a host directory in OCI Modify, Mount user mapping (idmap).'))


def without_backup_snapshot(config):
    """The configuration without the mark of a snapshot a backup left behind:
    it is not a setting, and a snapshot of the user is not this one."""
    return b''.join(line for line in config.splitlines(keepends=True) if line.strip() != b'parent: vzdump')


def without_snapshot_mark(config):
    """The current settings of a configuration, without the line that names
    its latest snapshot and without the sections of its snapshots: taking or
    removing a snapshot in Proxmox changes no setting."""
    current = config.split(b'\n[', 1)[0] + (b'\n' if b'\n[' in config else b'')
    return b''.join(line for line in current.splitlines(keepends=True) if not line.startswith(b'parent: '))


def without_latest_snapshot(config):
    """The configuration without the line that names its latest snapshot:
    taking or removing a snapshot is no change of the container."""
    return b''.join(line for line in config.splitlines(keepends=True) if not line.startswith(b'parent: '))


class SnapshotsPresent(ValueError):
    """Snapshots of the user that replacing the container deletes, and that
    the user has not agreed to delete."""

    def __init__(self, vmid, snapshots):
        self.vmid, self.snapshots = vmid, snapshots
        names = ', '.join(snapshot['name'] for snapshot in snapshots)
        super().__init__(f"{translate('The container has snapshots in Proxmox, which replacing it deletes. Run the operation from the OCI menu or ProxMenux Monitor, which asks before removing them; nothing was changed. Snapshots:')} "
                         f"{names}" + (f' (CT {vmid})' if vmid is not None else ''))


def user_snapshots(vmid=None, config=b''):
    """The snapshots of the user a container has in Proxmox, newest first.
    They are read from its configuration file, which lists them all; where
    it cannot be read, the configuration Proxmox shows names the latest."""
    config = config.encode() if isinstance(config, str) else config or b''
    if vmid is not None:
        try:
            return listed_snapshots((CONFIG_DIR / f'{int(vmid)}.conf').read_bytes())
        except OSError:
            pass
    latest = parse_config(without_backup_snapshot(config).split(b'\n[', 1)[0]).get('parent')
    return [{'name': latest, 'time': None}] if latest else []


def acknowledged_snapshots(values):
    """The snapshots the user agreed to lose, by container, from the values
    of --acknowledge-snapshots: VMID:NAME, separated by commas."""
    result = {}
    for value in values or ():
        for item in str(value).split(','):
            if not item:
                continue
            match = re.fullmatch(r'([0-9]{1,9}):([A-Za-z][A-Za-z0-9_-]*)', item)
            if not match:
                raise ValueError(f"{translate('Invalid snapshot name:')} {item}")
            result.setdefault(int(match.group(1)), set()).add(match.group(2))
    return result


def refuse_snapshots(config, acknowledged=(), vmid=None):
    """A container is replaced with its disks, and Proxmox neither moves a
    disk a snapshot uses to another container nor keeps the snapshots of the
    root disk it deletes. A container with snapshots of the user is replaced
    only when the user agreed to lose every one of them. Returns them."""
    found = user_snapshots(vmid, config)
    allowed = set(acknowledged or ())
    if any(snapshot['name'] not in allowed for snapshot in found):
        raise SnapshotsPresent(vmid, found)
    return found


def detach_replication(vmid, state, show=True):
    """Remove the storage replication of the container until the new one is
    ready, once: the operation creates it again at its end, and so does its
    recovery."""
    if not state.get('replication_jobs') or state.get('replication_removed'):
        return
    if show:
        msg_info(translate('Removing the storage replication until the new container is ready...'))
    remove_replication(vmid, state['replication_jobs'])
    state['replication_removed'] = True
    if show:
        msg_ok(translate('Storage replication removed until the new container is ready'))


def remove_snapshots(vmid, identity, journal, state, show=True):
    """Remove the snapshots the user agreed to lose, once the backup of the
    operation keeps the state before it, newest first. One taken since the
    user agreed stops the operation before anything else changes. Proxmox
    keeps a snapshot its storage replication has not sent yet: the
    replication, removed before the container is replaced anyway, goes
    first."""
    found = refuse_snapshots(owned(vmid, identity), state.get('snapshots_acknowledged') or (), vmid)
    if not found:
        return []
    # Each one is recorded once it is gone.
    state['snapshots_removed'] = []
    checkpoint(journal, state, 'removing-snapshots')
    detach_replication(vmid, state, show)
    instances.write(journal, state)
    if show:
        msg_info(translate('Removing the snapshots of the container in Proxmox...'))
    try:
        for snapshot in found:
            owned(vmid, identity)
            run('pct', 'delsnapshot', str(vmid), snapshot['name'])
            state['snapshots_removed'].append(snapshot['name'])
            instances.write(journal, state)
            log(f"snapshot removed: CT {vmid} {snapshot['name']}")
    except BaseException:
        if state['snapshots_removed']:
            msg_warn(f"{translate('Snapshots removed:')} {', '.join(state['snapshots_removed'])} (CT {vmid})")
        raise
    if show:
        msg_ok(f"{translate('Snapshots removed:')} {', '.join(state['snapshots_removed'])}")
    return state['snapshots_removed']


def refuse_concurrent_change(vmid, current, expected):
    """The old container is removed only as the operation left it: its data
    volumes moved aside and every other setting as it found them. The
    snapshots the user agreed to lose are gone by then: one listed now was
    taken since, and removing the container would delete it."""
    taken = user_snapshots(vmid, current)
    if taken:
        raise ValueError(f"{translate('A snapshot was taken during the operation; the container is not removed. Snapshots:')} "
                         f"{', '.join(snapshot['name'] for snapshot in taken)}")
    if (mounts(current) or unused_volumes(current)
            or as_written(without_backup_snapshot(current)) != as_written(without_latest_snapshot(expected))):
        raise ValueError(translate('A concurrent change was detected; the container is not removed'))


def refuse_restore_over_snapshots(vmid, config, state):
    """Restoring the backup over the container deletes its snapshots. One
    taken during the operation, which nobody agreed to lose, is not deleted:
    the person removes it, or keeps it and recovers later."""
    agreed = set(state.get('snapshots_acknowledged') or ())
    taken = [snapshot['name'] for snapshot in user_snapshots(vmid, config) if snapshot['name'] not in agreed]
    if taken:
        raise ValueError(f"{translate('A snapshot was taken during the operation, and restoring the previous installation over the container would delete it. Remove it in Proxmox when it is not needed and recover again. Snapshots:')} "
                         f"{', '.join(taken)} (CT {vmid})")


def without_start_at_boot(config):
    """The configuration without the start at boot of its current settings."""
    lines, current = [], True
    for line in config.splitlines(keepends=True):
        if line.startswith(b'['):
            current = False
        if not (current and line.startswith(b'onboot: ')):
            lines.append(line)
    return b''.join(lines)


def with_recorded_start_at_boot(config, record):
    """The configuration with the start at boot of its record in its current
    settings."""
    recorded = parse_config(record['observed']['config'].encode().split(b'\n[', 1)[0]).get('onboot')
    lines = without_start_at_boot(config).splitlines(keepends=True)
    if recorded is None:
        return b''.join(lines)
    at = next((index for index, line in enumerate(lines) if line.startswith(b'[')), len(lines))
    while at and not lines[at - 1].strip():
        at -= 1
    if at and not lines[at - 1].endswith(b'\n'):
        lines[at - 1] += b'\n'
    lines.insert(at, b'onboot: ' + recorded.encode() + b'\n')
    return b''.join(lines)


def as_found(state, config):
    """Whether the container is as the operation found it, but for the start
    at boot the operation turns off while the data of the container is moved
    aside. Snapshots taken or removed meanwhile change no setting. Once the
    container is removed, the new one may have the very same settings: its
    disks can take the names of the previous ones."""
    if state.get('container_removed'):
        return False
    before = without_latest_snapshot(state['before_config'].encode())
    config = without_latest_snapshot(config)
    if config == before:
        return True
    return bool(state.get('start_at_boot_held')
                and parse_config(config.split(b'\n[', 1)[0]).get('onboot', '0') == '0'
                and without_start_at_boot(config) == without_start_at_boot(before))


def restore_start_at_boot(vmid, state):
    """Give back the start at boot the operation turned off."""
    if state.get('start_at_boot_held') and parse_config(run('pct', 'config', str(vmid))).get('onboot', '0') != '1':
        run('pct', 'set', str(vmid), '--onboot', '1')


def as_written(config):
    """The configuration as Proxmox VE writes it, to compare two readings of
    the same container: without its identity, which Proxmox renews on its
    own, and with the runtime variables together before the other lxc.* lines
    of each section, where every write of Proxmox puts them."""
    sections, section = [], []
    for line in without_guest_identity(config).splitlines(keepends=True):
        if line.startswith(b'['):
            sections.append(section)
            section = []
        section.append(line)
    sections.append(section)
    result = []
    for lines in sections:
        variables = [line for line in lines if line.startswith(b'lxc.environment.runtime: ')]
        others = [line for line in lines if not line.startswith(b'lxc.environment.runtime: ')]
        first = next((index for index, line in enumerate(others) if line.startswith(b'lxc.')), len(others))
        result += others[:first] + variables + others[first:]
    return b''.join(result)


def drop_backup_snapshot(vmid):
    """A disk with a snapshot cannot be moved. The one an interrupted backup
    left goes the way Proxmox removes it before its next backup."""
    config = run('pct', 'config', str(vmid))
    if without_backup_snapshot(config) != config and 'lock' not in parse_config(config):
        run('pct', 'delsnapshot', str(vmid), 'vzdump', '--force', '1')


def settings(config):
    """The settings of a configuration to compare with those saved: without
    its snapshots, without the lines that follow the mount points, and with the
    start command as the application has it, without the init ProxMenux may
    run it behind."""
    values = parse_config(oci_console.without_dhcp_hook(usb_passthrough.without(nested_mounts.without(
        without_guest_identity(without_snapshot_mark(config))))))
    if 'entrypoint' in values:
        values['entrypoint'] = halt_relay.unwrap(values['entrypoint'])
    return values


def custom_lxc(record, config):
    """The raw lxc.* lines the user added in Proxmox: the ones saved before that
    are still there, and the new ones. A rebuilt container gets them back.
    A user, group, working directory or stop signal set there takes the place
    of the recipe's.
    Of the lines that pass USB devices, only those the recorded devices need
    are the engine's: one the user wrote by hand is kept like any other."""
    before = record['observed']['config'].splitlines()
    saved = record['deployment'].get('custom_lxc', [])
    try:
        usb_lines = set(usb_passthrough.lines(record['deployment']))
    except ValueError:
        usb_lines = None
    lines = config.decode().splitlines()
    return [line for line in lines if line.startswith('lxc.') and ': ' in line
            and (not line.startswith(ENGINE_LXC) or lxc_key(line) in LXC_OVERRIDES)
            and not nested_mounts.own(line)
            and not (line.strip() in usb_lines if usb_lines is not None else usb_passthrough.own(line))
            and (line in saved or line not in before)]


def with_features(features, added):
    """A features line with the ones a recipe adds; each takes the place of the
    same feature already there."""
    items = [item for item in features.split(',') if item]
    for item in added:
        name = item.split('=', 1)[0]
        items = [old for old in items if old.split('=', 1)[0] != name] + [item]
    return ','.join(items)


def kept_settings(record, candidate, cfg):
    """What a rebuilt container takes from the one it replaces. The network goes
    back as it is unless Modify has just changed it. The features go back as
    the user left them, absent too; a newer recipe only adds the ones it needs.
    Protection comes back at the end: a protected container cannot be replaced."""
    kept = {key: cfg[key] for key in KEPT_AS_IS if key in cfg and key != 'protection'}
    kept.update((key, value) for key, value in cfg.items() if EXTRA_NETWORK.fullmatch(key))
    if 'cores' not in cfg:
        kept.pop('cpulimit', None)
    kept['features'] = with_features(cfg.get('features', ''), [
        item for item in candidate['deployment'].get('features') or []
        if item not in (record['deployment'].get('features') or [])])
    if 'net0' in cfg and candidate['deployment'].get('network') == record['deployment'].get('network'):
        kept['net0'] = cfg['net0']
    # Only a command the user set: the one of the image changes with the image.
    if candidate['deployment'].get('custom_entrypoint') and 'entrypoint' in cfg:
        kept['entrypoint'] = halt_relay.unwrap(cfg['entrypoint'])
    return kept



# Secrets some images generate on their first start and keep in their root
# filesystem, outside any volume. A rebuilt container would generate another
# one: sessions are lost and data encrypted with the old one cannot be read
# (Open WebUI refuses to start with MFA enabled). Keyed by image repository,
# so installations made with an older recipe are covered too.
IMAGE_ROOTFS_SECRETS = {
    'ghcr.io/open-webui/open-webui': (('WEBUI_SECRET_KEY', '/app/backend/.webui_secret_key'),),
}


def image_repository(template):
    image = template.get('container_contract', {}).get('image', {})
    repository = image.get('repository') or (image.get('reference') or '').rsplit('@', 1)[0]
    if ':' in repository.rsplit('/', 1)[-1]:
        repository = repository.rsplit(':', 1)[0]
    return repository.lower()


def configured_value(config, name):
    """The value Proxmox gives a variable in the container configuration."""
    value = None
    for line in config.splitlines():
        if line.startswith(('lxc.environment.runtime: ' + name + '=', 'lxc.environment: ' + name + '=')):
            value = line.split('=', 1)[1]
        elif line.startswith('env: '):
            for item in line[5:].split('\0'):
                if item.startswith(name + '='):
                    value = item.split('=', 1)[1]
    return value


def read_rootfs_secret(rootfs, path):
    """A one-line secret file of the container, read without following any
    link the container could have placed on the way. None on any doubt."""
    current = Path(rootfs)
    parts = [part for part in path.split('/') if part]
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return None
        if stat.S_ISLNK(info.st_mode):
            return None
        last = index == len(parts) - 1
        if (last and not stat.S_ISREG(info.st_mode)) or (not last and not stat.S_ISDIR(info.st_mode)):
            return None
    if info.st_size > 4096:
        return None
    try:
        value = current.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        return None
    if not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return None
    return value


def carry_image_secrets(vmid, candidate, config):
    """Give the rebuilt container the secret its image generated in the old
    root filesystem, as a variable of the deployment, so it is kept from then
    on. Returns the names carried; nothing when the value is already set or
    cannot be read safely."""
    entries = IMAGE_ROOTFS_SECRETS.get(image_repository(candidate['template']))
    if not entries:
        return []
    deployment = candidate['deployment']
    environment = deployment.setdefault('environment', [])
    mounts = [m.get('container_path') or '' for m in deployment.get('mounts', [])]
    pending = []
    for name, path in entries:
        if any(item.get('name') == name and item.get('value') for item in environment):
            continue
        if configured_value(config, name):
            continue
        if any(m and (path == m or path.startswith(m.rstrip('/') + '/')) for m in mounts):
            continue
        pending.append((name, path))
    if not pending:
        return []
    import oci_carried_record
    carried = []
    try:
        with oci_carried_record.container_root(vmid) as rootfs:
            if rootfs is None:
                return []
            for name, path in pending:
                value = read_rootfs_secret(rootfs, path)
                if value is None:
                    continue
                environment[:] = [item for item in environment if item.get('name') != name]
                environment.append({'name': name, 'value': value, 'sensitive': True})
                carried.append(name)
    except (OSError, subprocess.SubprocessError) as error:
        log(f'image secret not read: {error}')
        return []
    return carried


def refuse_missing_start_file(vmid, archive, candidate, command, record=None):
    """A start command changed in Proxmox survives the update, a file added
    inside the old container does not. Refuse before anything is stopped when
    the program it runs is not in the new image nor in a kept volume. The way
    out offered is the command the installer gives the image, which the next
    operation recognises as following the image again."""
    command = halt_relay.unwrap(command)
    if not command:
        return
    try:
        program = shlex.split(command)[0]
    except (ValueError, IndexError):
        return
    mounts = [m.get('container_path') or '' for m in candidate['deployment'].get('mounts', [])]
    if any(path and (program == path or program.startswith(path.rstrip('/') + '/')) for path in mounts):
        return
    try:
        missing = oci_runtime.missing_start_file(Path(archive), command)
    except (OSError, ValueError, KeyError, tarfile.TarError, oci_runtime.RuntimeResolutionError) as error:
        log(f'start command check skipped: {error}')
        return
    if not missing:
        return
    message = (f"{translate('The start command set in Proxmox runs a file that is not in the new image:')} {missing}\n"
               f"{translate('Files added inside the container are replaced on every update. Set the start command back to the one of the image, or keep that file in a data volume, and update again.')}")
    # Without a start command the container would boot /sbin/init until the
    # next update; the image's own is recognised as following the image.
    words = installer_start_command(record.get('template'), record.get('observed', {}).get('archive_path')) \
        if record else None
    if words:
        message += (f"\n{translate('To follow the start command of each new image again, set the one of the image and update again:')} "
                    f"pct set {vmid} --entrypoint {shlex.quote(shlex.join(words))}")
    log(f'start command refused: {command}')
    raise ValueError(message)


def refuse_missing_member_start_file(record, archive):
    """A member of a stack that keeps the startup of its image, as with the
    arguments the user added to it, runs the program of the image it was
    built from. Refuse before the stack is stopped when the new image does
    not have that program."""
    command = ((record.get('template') or {}).get('proxmox', {}).get('installer_profile', {})
               .get('runtime') or {}).get('compose_entrypoint')
    defaults = (record.get('observed') or {}).get('image', {}).get('defaults') or {}
    image_start = [*(defaults.get('Entrypoint') or []), *(defaults.get('Cmd') or [])]
    if (not isinstance(command, list) or not command or not all(isinstance(word, str) for word in command)
            or not image_start or command[0] != image_start[0]):
        return
    mounts = [m.get('container_path') or '' for m in record.get('deployment', {}).get('mounts', [])]
    if any(path and (command[0] == path or command[0].startswith(path.rstrip('/') + '/')) for path in mounts):
        return
    try:
        missing = oci_runtime.missing_start_file(Path(archive), shlex.join(command))
    except (OSError, ValueError, KeyError, tarfile.TarError, oci_runtime.RuntimeResolutionError) as error:
        log(f'start command check skipped: {error}')
        return
    if missing:
        log(f'member start command refused: {shlex.join(command)}')
        raise ValueError(f"{translate('The start command set in Proxmox runs a file that is not in the new image:')} {missing}\n"
                         f"{translate('Files added inside the container are replaced on every update. Set the start command back to the one of the image, or keep that file in a data volume, and update again.')}")


def installer_start_command(template, archive):
    """The start command the installer gives a new container of this image,
    as words: the one of the recipe, or the one of the image. None when it
    cannot be told."""
    runtime = (template or {}).get('proxmox', {}).get('installer_profile', {}).get('runtime') or {}
    try:
        if runtime.get('entrypoint'):
            return shlex.split(runtime['entrypoint'])
        if not archive:
            return None
        command = runtime.get('command')
        if isinstance(command, list) and not command:
            command = None
        compose_entrypoint = runtime.get('compose_entrypoint')
        if command is not None or compose_entrypoint is not None:
            return shlex.split(oci_runtime.effective_entrypoint(Path(archive), command, compose_entrypoint))
        return oci_runtime.image_start_command(Path(archive)) or None
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, oci_runtime.RuntimeResolutionError):
        return None


def follows_image(record, command):
    """Whether a start command set in Proxmox is the one the installer gives the
    image anyway: the container then follows the image again."""
    try:
        words = shlex.split(halt_relay.unwrap(command))
    except ValueError:
        return False
    return words == installer_start_command(record.get('template'),
                                            record.get('observed', {}).get('archive_path'))


def refuse_locked(vmid):
    """A lock is no setting: another operation holds the container, or its
    disks are mounted on the host. Nothing is stopped or changed."""
    lock = oci_mount_lock.lock_of(vmid) if vmid is not None else None
    if not lock or oci_mount_lock.clear_stale(vmid, instances.command):
        return
    if lock == 'mounted' and not lock_holder_alive(vmid):
        raise ValueError(translate('The disks of CT {vmid} are mounted on the host, and Proxmox keeps the container '
                                   'locked meanwhile. When nothing uses them, unmount them with this command on the '
                                   'host and try again: pct unmount {vmid}. Nothing was changed.').format(vmid=vmid))
    raise ValueError(translate('CT {vmid} is locked in Proxmox by another task ({lock}). Wait for it to finish and try '
                               'again. If no task is running, unlock it with this command on the host: '
                               'pct unlock {vmid}. Nothing was changed.').format(vmid=vmid, lock=lock))


def _shown_value(key, value):
    if value is None:
        return translate('(not set)')
    if 'environment' in key or key == 'env':
        return '***'
    return value if len(value) <= 100 else value[:97] + '...'


class UnsupportedSettings(ValueError):
    """Settings changed in Proxmox that the new container cannot keep."""


def refuse_unsupported(vmid, keys, before, current):
    """Says which settings the application cannot keep, and what each one was."""
    lines = [f'  {key}: {_shown_value(key, before.get(key))} → {_shown_value(key, current.get(key))}' for key in keys]
    raise UnsupportedSettings('\n'.join([
        translate('These settings of CT {vmid} were changed in Proxmox and the application cannot keep them '
                  '(before → now):').format(vmid=vmid), *lines,
        translate('Put them back as they were in Proxmox and try again. Nothing was changed.')]))


def external_changes(record, config, adopt=True):
    """Settings changed in Proxmox since the last operation, as deployment
    values. Any change the new container cannot keep is refused."""
    if sha(config) == record['observed']['config_sha256']:
        return {}
    before, now = settings(record['observed']['config'].encode()), settings(config)
    changed = sorted(key for key in before.keys() | now.keys() if before.get(key) != now.get(key))
    # Plain lxc.environment lines are compared one by one: the settings keep
    # only the last.
    if 'lxc.environment' not in changed and (
            gpu_devices.plain_environment_lines(record['observed']['config'], record.get('deployment'))
            != gpu_devices.plain_environment_lines(config, record.get('deployment'))):
        changed.append('lxc.environment')
    if ('description' in changed
            and instances.identity(record['observed']['config'].encode()) == record['installation_id']
            and instances.identity(config) == record['installation_id']):
        changed.remove('description')
    if 'lock' in changed:
        if 'lock' in now:
            refuse_locked(record.get('vmid'))
        changed.remove('lock')
    cores_key = 'cpulimit' if 'cpulimit' in before and 'cores' not in before else 'cores'
    values = {}
    # The network line stays as the user left it: a stack carries it over as
    # it is, and an application also takes it into its record.
    if 'net0' in changed:
        changed.remove('net0')
        if adopt:
            old_net, new_net = network_fields(before.get('net0')), network_fields(now.get('net0'))
            values.update({key: value for key, value in new_net.items() if old_net[key] != value})
    for key in changed if adopt else ():
        value = now.get(key)
        if key == 'onboot':
            values[key] = value == '1'
        elif key == 'entrypoint':
            # Deleted in Proxmox, or set back to the one of the image: the
            # container follows the image again.
            values[key] = None if not value or follows_image(record, value) else value
        elif key == 'hostname' and value:
            values[key] = value
        elif key == 'cpuunits' and value is None:
            values[key] = None
        elif key in ('memory', 'swap', 'cpuunits', cores_key) and value and re.fullmatch(r'[0-9]+', value):
            if int(value) > 0 or key == 'swap':
                values[key] = int(value)
    # A user, group, working directory or stop signal deleted in Proxmox: the
    # recipe's comes back.
    refused = [key for key in changed if key not in values and not kept_as_is(key)
               and not (key in LXC_OVERRIDES and key not in now)]
    refuse_container_idmap(refused)
    if refused:
        refuse_unsupported(record.get('vmid'), refused, before, now)
    return values


def without_public_routes(config, vmid):
    """The managed include is validated separately from sysctl includes."""
    return b'\n'.join(line for line in config.splitlines() if not public_routes.own(line, vmid)) + b'\n'


def refuse_high_availability(vmid):
    """Recreating a container that HA manages would race the HA manager, which
    restarts or relocates it in the middle of the replacement."""
    try:
        answer = run('pvesh', 'get', '/cluster/ha/resources', '--output-format', 'json')
    except FileNotFoundError:
        return  # Not a Proxmox VE node: there is no HA manager to race.
    resources = json.loads(answer)
    if any(r.get('sid') == f'ct:{vmid}' for r in resources):
        raise ValueError(translate(
            'This container is managed by high availability. Remove ct:{vmid} from HA (Datacenter → HA, '
            'or ha-manager remove ct:{vmid}), repeat the operation and add it back to HA with the same settings.'
        ).replace('{vmid}', str(vmid)))


REPLICATION_KEYS = ('id', 'target', 'schedule', 'rate', 'comment', 'disable')


def replication_jobs(vmid):
    """The storage replication jobs of the container, as Proxmox keeps them."""
    try:
        answer = run('pvesh', 'get', '/cluster/replication', '--output-format', 'json')
    except FileNotFoundError:
        return []
    return [{key: job[key] for key in REPLICATION_KEYS if key in job} | {'remove_job': job.get('remove_job')}
            for job in json.loads(answer) if isinstance(job, dict) and str(job.get('guest')) == str(vmid)]


def check_replication_targets(jobs):
    """Proxmox refuses to remove a container with storage replication, and a
    rebuilt container has new disks: the job is removed with the copies on its
    target and created again at the end. A target that is offline keeps its
    copies, and the job created again would not start."""
    if not jobs:
        return
    status = json.loads(run('pvesh', 'get', '/cluster/status', '--output-format', 'json'))
    online = {node.get('name') for node in status if node.get('type') == 'node' and node.get('online')}
    offline = sorted({job['target'] for job in jobs} - online)
    if offline:
        raise ValueError(f"{translate('The storage replication target of the container is offline; its copies could not be removed:')} "
                         f"{', '.join(offline)}")


def remove_replication(vmid, jobs):
    for job in jobs:
        run('pvesr', 'delete', job['id'])
        # Runs the removal now: the copies on the target go with the job.
        run('pvesr', 'run', '--id', job['id'])
    if replication_jobs(vmid):
        raise RuntimeError(translate('The storage replication of the container could not be removed; the container is not replaced'))


def restore_replication(state):
    """Create again the replication jobs the operation removed, as they were.
    A job still there is kept; one left half removed is replaced."""
    jobs = state.get('replication_jobs') or []
    if not jobs:
        return []
    current = {job['id']: job for job in replication_jobs(state['vmid'])}
    created = []
    for job in jobs:
        now = current.get(job['id'])
        if now and not now.get('remove_job'):
            continue
        if now:
            run('pvesr', 'delete', job['id'], '--force', '1')
        args = ['pvesr', 'create-local-job', job['id'], job['target'], '--schedule', str(job.get('schedule') or '*/15')]
        for key in ('rate', 'comment'):
            if job.get(key) not in (None, ''):
                args += [f'--{key}', str(job[key])]
        if job.get('disable'):
            args += ['--disable', '1']
        run(*args)
        log(f'storage replication created again: {job["id"]} -> {job["target"]}')
        created.append(job['id'])
    return created


def report_replication(state):
    """Create the replication again and say so; an operation that is done is
    not undone because of it."""
    try:
        created = restore_replication(state)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        log(f'storage replication not created again: {error}')
        msg_warn(f"{translate('The storage replication could not be created again; create it in Proxmox:')} "
                 f"{', '.join(job['id'] for job in state.get('replication_jobs') or [])}")
        return
    if created:
        msg_ok(f"{translate('Storage replication created again; its first sync copies the whole container:')} "
               f"{', '.join(created)}")


def check_runtime(template):
    """The installer refuses a relative entrypoint or working directory only
    after the old container is gone; refuse them before anything is touched."""
    runtime = (template or {}).get('proxmox', {}).get('installer_profile', {}).get('runtime', {}) or {}
    entrypoint = runtime.get('entrypoint')
    if entrypoint not in (None, '') and (not isinstance(entrypoint, str) or not entrypoint.startswith('/') or '\n' in entrypoint):
        raise ValueError(translate('Invalid declarative entrypoint'))
    directory = runtime.get('working_directory')
    if directory not in (None, '') and (not isinstance(directory, str) or not directory.startswith('/')
                                        or any(c.isspace() for c in directory)):
        raise ValueError(translate('Invalid declarative working directory'))


def required_paths_kept(record, candidate):
    """A path the recipe keeps persistent and the container has mounted stays
    mounted, and one a newer recipe adds is mounted. A path the installation
    never mounted is not taken away: the Arr suite mounts one shared /data in
    place of the media paths of Jellyfin, Plex or Emby."""
    def required(template):
        return {v['container_path'] for v in template['container_contract'].get('volumes', []) if v.get('required', True)}

    before = {m['container_path'] for m in record['deployment'].get('mounts', [])}
    after = {m['container_path'] for m in candidate['deployment'].get('mounts', [])}
    old, new = required(record['template']), required(candidate['template'])
    missing = sorted((((old | new) & before) - after) | ((new - old) - after))
    if missing:
        raise ValueError(f"{translate('Required persistent paths cannot be removed')}: {', '.join(missing)}")


def preflight(record, candidate, config, coordinated=None, in_place=False, baseline=True, adopting=False,
              snapshots=()):
    # `adopting`: the record takes the settings of the container, which is
    # not replaced now. `snapshots`: those the user agreed to lose, or None
    # when they are checked later, once the operation knows it replaces it.
    check_runtime(candidate.get('template'))
    deployment = record['deployment']
    desired = candidate['deployment']
    standalone = not coordinated and not any(key in record for key in ('stack', 'stack_member', 'native_stack_intent'))
    for contract in (record, candidate):
        mount_idmap.check_deployment(contract['deployment'], contract.get('template'), config,
                                    standalone=standalone, require_supported=True)
    if coordinated and (record.get('native_stack_intent') or deployment.get('rootfs_adaptation_replay_required')):
        raise ValueError(translate('The dedicated adapter still requires replaying its rootfs changes'))
    if not coordinated and (any(key in record for key in ('stack', 'stack_member', 'native_stack_intent')) or deployment.get('stack_managed')):
        raise ValueError(translate('Stack members are updated together with their stack'))
    if instances.identity(config) != record['installation_id']:
        raise ValueError(translate('The container identity changed; the container is not replaced'))
    if not in_place and not adopting and snapshots is not None:
        refuse_snapshots(config, snapshots, record['vmid'])
    if not in_place and not coordinated:
        # A stack checks its members itself; an in-place edit keeps the container.
        refuse_high_availability(record['vmid'])
    for key, value in (external_changes(record, config, adopt=not coordinated) if baseline else {}).items():
        section, name = ADOPTABLE[key]
        recorded = deployment.get(section, {}) if section else deployment
        target = desired.setdefault(section, {}) if section else desired
        if target.get(name) == recorded.get(name):
            take_adopted(target, name, value)
    if not coordinated:
        instances.follow_address(desired, candidate.get('template'), record)
        # The installer resolves the same user once the container is stopped
        # and backed up: one it cannot use is refused before.
        mount_idmap.application_ids(desired, candidate.get('template'))
    check_lxc_overrides(desired)
    # Lines the user added are carried over and are not part of what is
    # checked, nor is the name of the latest snapshot.
    config = runtime_settings.without_custom_lxc(without_latest_snapshot(config), deployment)
    cfg = parse_config(config)
    for key in ('lxc.init.uid', 'lxc.init.gid'):
        if key in cfg and not re.fullmatch(r'[0-9]+', cfg[key]):
            raise ValueError(translate('The imported OCI user or group is not numeric'))
    if 'lxc.init.groups' in cfg and not re.fullmatch(r'(?:[0-9]+(?:[ ,][0-9]+)*)?', cfg['lxc.init.groups']):
        raise ValueError(translate('The imported OCI groups are not numeric'))
    # What shows the content mounted inside a host directory follows the mount
    # points: it is checked against them and is not a setting of its own.
    nested_mounts.check(config)
    # So do the lines of the USB devices passed by their identity.
    usb_passthrough.check(config, deployment)
    keys = {line.split(': ', 1)[0] for line in oci_console.without_dhcp_hook(
        usb_passthrough.without(nested_mounts.without(config))).decode().splitlines() if ': ' in line}
    runtime_keys = {'lxc.mount.entry'} if gpu_devices.nvidia.enabled(deployment) else set()
    if gpu_devices.dynamic_mode(deployment):
        runtime_keys = {'lxc.hook.mount', 'lxc.environment'}
    if deployment.get('tmpfs_mounts'):
        runtime_keys.add('lxc.mount.entry')
    if deployment.get('security', {}).get('sysctls'):
        runtime_keys.add('lxc.include')
    runtime_keys |= profile_keys(deployment)
    files = runtime_settings.file_binds(config)
    if files:
        runtime_keys.add('lxc.mount.entry')
    public_routes.check(config, deployment, record['vmid'], record['installation_id'])
    if deployment.get('stack_public_routes'):
        runtime_keys.add('lxc.include')
    # A user set in Proxmox reaches the tmpfs owners on the rebuild.
    rendered_ids = runtime_settings.rendered_ids(config)
    runtime_settings.check(without_public_routes(config, record['vmid']), deployment, record['vmid'], *rendered_ids)
    coordinated_keys = {'hookscript', *KEPT_AS_IS} if coordinated else set(KEPT_AS_IS)
    preserved_keys = {'nameserver', 'searchdomain', 'timezone', 'protection'} if in_place else set()
    detached = unused_volumes(config)
    if baseline and detached != unused_volumes(record['observed'].get('config', '').encode()):
        raise ValueError(translate('The container disks do not match the saved record'))
    used_volumes = {value.split(',', 1)[0] for key, value in cfg.items()
                    if key == 'rootfs' or re.fullmatch(r'mp[0-9]+', key)}
    if (len(set(detached.values())) != len(detached)
            or any(not re.fullmatch(r'[A-Za-z0-9_.-]+:[^\s,]+', value) or value in used_volumes
                   for value in detached.values())):
        raise ValueError(translate('The container disks do not match the saved record'))
    if re.search(r'^\[[^]\r\n]+\]\s*$', config.decode(), re.MULTILINE) or keys - BASIC - runtime_keys - coordinated_keys - preserved_keys - {k for k in keys if re.fullmatch(r'(mp|dev|unused)[0-9]+', k) or EXTRA_NETWORK.fullmatch(k)}:
        raise ValueError(translate('The container has advanced Proxmox settings outside the supported profile'))
    unprivileged = deployment.get('security', {}).get('unprivileged', True) is not False
    if (desired.get('security', {}).get('unprivileged', True) is not False) != unprivileged \
            or desired.get('host_monitor') != deployment.get('host_monitor'):
        # The owners of the data belong to one mode, and a monitor of the
        # host has no network of its own to keep.
        raise ValueError(translate('Changing between a privileged and an unprivileged container, or the host monitor mode, requires installing the application again'))
    # A disk the container has keeps the size Proxmox gives it, which can be a
    # fraction of a GiB once resized there; a disk created new takes whole GiB.
    existing_disks = {m['container_path'] for m in deployment.get('mounts', []) if m.get('type') == 'managed-volume'}
    for template, plan in ((record['template'], deployment), (candidate['template'], desired)):
        runtime_settings.sysctl_content(plan)
        runtime_settings.tmpfs_lines(plan)
        gpu_devices.planned(plan)
        paths = []
        # What the recipe of a host monitor mounts of the host, such as /sys
        # and a folder inside it, is read only and laid out by the recipe.
        declared = declared_sources({'template': template, 'deployment': plan})
        for mount in plan.get('mounts', []):
            target = host_mounts.valid_path(mount['container_path'])
            if mount['type'] == 'host-bind' and mount['source'] in declared and mount.get('read_only'):
                continue
            other = next((p for p in paths if target == p or target.startswith(p.rstrip('/') + '/')
                          or p.startswith(target.rstrip('/') + '/')), None)
            if other:
                raise ValueError(f"{translate('Mount paths must not overlap')}: {target} - {other}")
            if mount['type'] == 'managed-volume':
                size = mount.get('size_gb')
                if not isinstance(mount.get('backup'), bool) or not (
                        existing_disk_size(size) if plan is deployment or target in existing_disks
                        else isinstance(size, int) and not isinstance(size, bool) and size >= 1):
                    raise ValueError(translate('Managed disks must have a valid backup setting and size'))
            elif mount['type'] == 'host-bind':
                if mount.get('backup') is not False:
                    raise ValueError(translate('Host directories cannot be part of the vzdump backup'))
                host_mounts.valid_path(mount['source'])
            else:
                raise ValueError(translate('Unsupported mount type'))
            paths.append(target)
    if cfg.get('unprivileged', '0') != ('1' if unprivileged else '0'):
        raise ValueError(translate('The privilege mode of the container does not match the saved record'))
    if ':' not in cfg.get('rootfs', ''):
        raise ValueError(translate('The container disks do not match the saved record'))
    if desired['rootfs'] != deployment['rootfs']:
        raise ValueError(translate('Changing the rootfs or its storage requires a separate migration'))
    actual = mounts(config)
    gpu_devices.preserve_recorded_container_gids(record, candidate, config)
    gpu_devices.check(config, deployment, *rendered_ids, rebuilt=False, recorded=record['observed'].get('config'))
    if baseline:
        gpu_devices.verify_baseline(record['observed'].get('gpu_devices', {}), deployment, config)
    recorded_files = {m['source']: bool(m.get('read_only')) for m in deployment.get('mounts', []) if is_file_bind(m, files)}
    if files != recorded_files:
        raise ValueError(translate('A container mount has a source, backup or permission different from the saved record'))
    old = {m['container_path']: m for m in deployment.get('mounts', []) if not is_file_bind(m, files)}
    new = {m['container_path']: m for m in desired.get('mounts', []) if not is_file_bind(m, files)}
    if set(actual) != set(old):
        raise ValueError(translate('The container disks do not match the saved record'))
    for target, mount in actual.items():
        host_bind = old[target]['type'] == 'host-bind'
        if ((host_bind and (not same_directory(mount['volume'], old[target]['source']) or mount.get('backup', '0') != '0'))
                or (not host_bind and (mount.get('backup', '0') != ('1' if old[target].get('backup') else '0')
                                       or not mount['volume'].startswith(old[target]['source'] + ':')))
                or mount.get('ro', '0') != ('1' if old[target].get('read_only') else '0')
                or not mount_idmap.same_mapping(mount, old[target])):
            raise ValueError(translate('A container mount has a source, backup or permission different from the saved record'))
    for target in old.keys() & new.keys():
        directory_bind = old[target]['type'] == new[target]['type'] == 'host-bind'
        fixed = ('type', 'size_gb') if directory_bind else ('type', 'source', 'size_gb')
        if any(old[target].get(k) != new[target].get(k) for k in fixed):
            raise ValueError(translate('Changing the storage or size of a disk requires a migration; empty disks are not created'))
    protected = ('/bin', '/sbin', '/etc', '/usr', '/lib', '/lib64', '/proc', '/sys', '/dev', '/run')
    for target in new.keys() - old.keys():
        if any(target == p or target.startswith(p + '/') or p.startswith(target + '/') for p in protected):
            raise ValueError(translate('The additional path hides a system directory'))
    required_paths_kept(record, candidate)
    carried_rootfs_paths(record, desired, coordinated, candidate.get('template'))
    check = effective_healthcheck(candidate['template'])
    if not check and not coordinated:
        raise ValueError(translate('Updates are not available yet for this application in this beta'))
    if deployment.get('host_monitor') and 'net0' not in cfg:
        return cfg, actual, None
    mac = next((item[7:] for item in cfg.get('net0', '').split(',') if item.startswith('hwaddr=')), None)
    if not mac:
        raise ValueError(translate('The MAC address of the container cannot be kept'))
    return cfg, actual, mac


def configured_application_ids(record):
    try:
        return list(mount_idmap.application_ids(record['deployment'], record.get('template'),
                                                record.get('observed', {}).get('config', '')))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def previous_application_ids(record):
    """The user the installer gave the application of the container being
    replaced: a reused volume it still owns follows a new one. None when it
    cannot be told."""
    saved = record.get(instances.ADOPTED_FROM_IDS)
    privileged = record.get('deployment', {}).get('security', {}).get('unprivileged', True) is False
    upper = mount_idmap.LIMIT if privileged else mount_idmap.CONTAINER_IDS
    if (isinstance(saved, list) and len(saved) == 2
            and all(type(value) is int and 0 <= value < upper for value in saved)):
        return list(saved)
    return configured_application_ids(record)


def remember_application_ids(before, adopted):
    """An adoption writes the new user into the record before the operation
    reads it: the one the volumes still have is kept beside it."""
    previous = previous_application_ids(before)
    adopted.pop(instances.ADOPTED_FROM_IDS, None)
    if previous is not None and previous != configured_application_ids(adopted):
        adopted[instances.ADOPTED_FROM_IDS] = previous


def check_host_network(template, deployment):
    """What the installer needs of the host network (the bridge, the address
    of the container, host-gateway, the host monitor), asked with its check
    mode while the container still runs: one it cannot use stops here."""
    env = {key: value for key, value in os.environ.items()
           if key not in ('OCI_LOG', 'PROXMENUX_OCI_TRANSACTION', 'PROXMENUX_INSTANCE_LOCK_FD')}
    env['OCI_SPINNER'] = '0'
    with tempfile.TemporaryDirectory(prefix='proxmenux-oci-check-') as directory:
        files = []
        for name, value in (('template.json', template), ('deployment.json', deployment)):
            path = Path(directory) / name
            path.write_text(json.dumps(value))
            files.append(str(path))
        try:
            result = subprocess.run(['bash', str(Path(__file__).with_name('install_oci.sh')), *files, 'check'],
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=120)
        except subprocess.TimeoutExpired as error:
            log(f'host network check timed out: {error}')
            raise ValueError(translate('The host network could not be checked')) from error
    if result.returncode:
        log_output(result.stdout, result.stderr)
        lines = [screen_text(line).strip() for line in (result.stdout + '\n' + result.stderr).split('\n')]
        errors = [line[len('[ERROR] '):] for line in lines if line.startswith('[ERROR] ')]
        raise ValueError(errors[-1] if errors else translate('The host network could not be checked'))


def mount_targets(deployment, config=b''):
    """The container paths something is mounted on: the mounts and tmpfs of
    the deployment, and the raw mount lines it keeps or a configuration has."""
    targets = [item.get('container_path') for key in ('mounts', 'tmpfs_mounts')
               for item in deployment.get(key) or [] if isinstance(item, dict)]
    text = config.decode(errors='replace') if isinstance(config, bytes) else str(config or '')
    for line in [*(deployment.get('custom_lxc') or []), *text.split('\n[', 1)[0].splitlines()]:
        key, _, value = str(line).partition(':')
        fields = value.split()
        if key.strip() == 'lxc.mount.entry' and len(fields) >= 2:
            targets.append('/' + fields[1].strip('/'))
        elif re.fullmatch(r'mp[0-9]+', key.strip()):
            targets += [option[3:] for option in value.strip().split(',') if option.startswith('mp=')]
    return {'/' + '/'.join(part for part in target.split('/') if part) for target in targets
            if isinstance(target, str) and target.startswith('/')}


def mount_holds(targets, path):
    """Whether one of these mount targets is at the path, above it or below it."""
    return any(isinstance(other, str) and (path == other or path.startswith(other.rstrip('/') + '/')
                                           or other.startswith(path + '/')) for other in targets)


def add_catalog_volume(template, found):
    """Add to a saved recipe a volume of `volumes_from_rootfs` the catalog
    declares now (see catalog_rootfs_volumes), with its preparations."""
    volume = found['volume']
    volumes = template.setdefault('container_contract', {}).setdefault('volumes', [])
    ids = {item.get('id') for item in volumes if isinstance(item, dict)}
    if volume.get('id') in ids:
        volume['id'] = next(f'volume-{index}' for index in range(len(ids) + 1) if f'volume-{index}' not in ids)
    volumes.append(volume)
    profile = template.setdefault('proxmox', {}).setdefault('installer_profile', {})
    for key, items in found['profile'].items():
        for item in items:
            if item not in profile.setdefault(key, []):
                profile[key].append(item)


def follow_catalog_volumes(candidate, record, config=None):
    """Give an installation of the catalog made before its recipe kept a path
    in a volume (`volumes_from_rootfs`) that volume, as a new installation
    has it, on the storage of its other volumes. What the old container kept
    there is carried into it (see rootfs_volume_paths). A path something
    already mounts, at it, above it or below it, such as a mount point the
    user added, keeps that mount. Not for a stack. Returns the paths added."""
    template, deployment = candidate['template'], candidate['deployment']
    if any(key in record for key in ('stack', 'stack_member', 'native_stack_intent')) or deployment.get('stack_managed'):
        return []
    held = mount_targets(deployment, record.get('observed', {}).get('config', '') if config is None else config)
    storage = next((m['source'] for m in deployment.get('mounts', []) if m.get('type') == 'managed-volume'
                    and isinstance(m.get('source'), str)), (deployment.get('rootfs') or {}).get('storage'))
    added = []
    for found in catalog_rootfs_volumes(template):
        volume = found['volume']
        path = volume['container_path']
        if not isinstance(storage, str) or mount_holds(held, path):
            continue
        add_catalog_volume(template, found)
        deployment.setdefault('mounts', []).append({
            'type': 'managed-volume', 'container_path': path, 'source': storage,
            'size_gb': volume['managed_volume']['default_size_gb'],
            'backup': bool(volume['managed_volume'].get('backup', True)),
            'read_only': False, 'create_if_missing': True})
        held.add(path)
        added.append(path)
    return added


def with_catalog_rootfs_volumes(candidate, record):
    """A Modify that adds a container volume, by hand, on a path of
    `volumes_from_rootfs` of the catalog that the installation does not
    mount takes the entry of the catalog for that volume, with its
    preparations, as an update does: the container is then rebuilt and what
    the old one kept there is moved into the volume. Not for a stack."""
    deployment = candidate['deployment']
    if any(key in record for key in ('stack', 'stack_member', 'native_stack_intent')) or deployment.get('stack_managed'):
        return candidate
    added = {m.get('container_path') for m in deployment.get('mounts', []) if m.get('type') == 'managed-volume'}
    found = [item for item in catalog_rootfs_volumes(candidate['template'])
             if item['volume']['container_path'] in added]
    if found:
        held = mount_targets(record['deployment'], record.get('observed', {}).get('config', ''))
        for item in found:
            if not mount_holds(held, item['volume']['container_path']):
                add_catalog_volume(candidate['template'], item)
    return candidate


def rootfs_volume_paths(record, template, desired):
    """The new container volumes that take what the old container kept at
    their path in its rootfs: those of `volumes_from_rootfs` the installation
    did not mount."""
    wanted = rootfs_volume_targets(template)
    before = {m.get('container_path') for m in record['deployment'].get('mounts', [])}
    return [m['container_path'] for m in desired.get('mounts', [])
            if m.get('type') == 'managed-volume' and m.get('container_path') in wanted
            and m['container_path'] not in before]


GIB = 1024 ** 3


def fit_rootfs_volumes(vmid, desired, paths):
    """Asked before anything is stopped: a new volume that takes what the old
    container kept at its path is made big enough to hold it and grow.
    Returns the bytes each of those paths holds."""
    import oci_carried_record
    content = {}
    with oci_carried_record.container_root(vmid) as rootfs:
        if rootfs is None:
            raise ValueError(translate('The data of the rootfs could not be kept for the new container'))
        for mount in desired.get('mounts', []):
            if mount.get('container_path') not in paths:
                continue
            try:
                used = rootfs_carry.size(rootfs, [mount['container_path']])
            except (OSError, ValueError) as error:
                log(f"rootfs content of {mount['container_path']} not readable: {error}")
                raise ValueError(f"{translate('The data of the rootfs could not be kept for the new container')}: "
                                 f"{mount['container_path']}") from error
            content[mount['container_path']] = used
            needed = -(-used * 5 // (4 * GIB)) + 1
            if needed > mount['size_gb']:
                mount['size_gb'] = needed
    return content


def check_rootfs_volume_room(desired, content):
    """Before anything is stopped: the storage of each new volume that takes
    what the old container kept at its path has room for it. A thick LVM
    takes the full size of the volume; elsewhere the content it takes is
    counted, a lower bound. A storage that cannot be read is not checked."""
    try:
        free = storages_free()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        log(f'room for the new volumes not checked: {error}')
        return
    needed = {}
    for mount in desired.get('mounts', []):
        storage = mount.get('source')
        if mount.get('container_path') not in content or storage not in free:
            continue
        amount = mount['size_gb'] * GIB if free[storage][0] == 'lvm' else content[mount['container_path']]
        needed[storage] = needed.get(storage, 0) + amount
    for storage, amount in sorted(needed.items()):
        if amount > free[storage][1]:
            raise ValueError(f"{translate('There is no room on this storage for the new volume of the application; the application was not modified:')} "
                             f"{storage}. {translate('Needed:')} {gib(amount)}. {translate('Free:')} {gib(free[storage][1])}.")


def carried_rootfs_paths(record, desired, coordinated=None, template=None):
    """The data paths the image of the container declares that no mount
    holds: their content lives in the rootfs and the new container takes it.
    A stack is rebuilt by its own steps, and a new mount on one of them would
    hide what is taken, so both keep the refusal. A path the installation
    left out is carried too; a mount added on it (see rootfs_carry_room) and
    a stack member (see skipped_paths_with_data) are refused only when it
    holds data, which is asked of the container. With the recipe of
    `desired` (`template`), a new volume of `volumes_from_rootfs` is carried
    too, into that volume (see rootfs_volume_paths)."""
    moved = rootfs_volume_paths(record, template, desired) if template is not None else []
    in_rootfs, skipped, mounted = _rootfs_volumes(record, desired, moved)
    kept = [path for path in in_rootfs if path not in skipped] + moved
    covered = sorted(mounted - skipped)
    if covered or kept and coordinated:
        raise ValueError(f"{translate('The image declares data paths that are still stored in the rootfs')}: "
                         f"{', '.join(covered or kept)}")
    if coordinated:
        return []
    carried = [path for path in in_rootfs if path not in mounted]
    return carried + [path for path in moved if path not in carried]


def _rootfs_volumes(record, desired, moved=()):
    """The data paths of the image kept in the rootfs, those of them the
    installation left out, and those a mount of `desired` would hide: not a
    new volume that takes what the rootfs keeps there (`moved`)."""
    defaults = record['observed']['image']['defaults']
    declared = set(defaults.get('Volumes') or {}) - non_persistent_image_volumes(record['template'])
    in_rootfs = unmounted_image_volumes(declared, [m['container_path'] for m in record['deployment'].get('mounts', [])],
                                        record['deployment'].get('environment'), defaults.get('Env'))
    mounted = set(in_rootfs) - set(unmounted_image_volumes(
        in_rootfs, [m['container_path'] for m in desired.get('mounts', []) if m['container_path'] not in moved]))
    return in_rootfs, skipped_image_volumes(record['template']), mounted


def rootfs_carry_room(vmid, record, desired, carried):
    """Asked before anything is stopped: the bytes the content carried from
    the rootfs takes next to the backup. A path left out that a new mount
    would hide while it holds data, and a carried path that cannot be read
    safely, stop the operation here."""
    _, skipped, mounted = _rootfs_volumes(record, desired)
    hidden = sorted((mounted - set(carried)) & skipped)
    if not carried and not hidden:
        return 0
    import oci_carried_record
    with oci_carried_record.container_root(vmid) as rootfs:
        if rootfs is None:
            raise ValueError(translate('The data of the rootfs could not be kept for the new container'))
        holding = []
        for path in hidden:
            try:
                if rootfs_carry.kept(rootfs, path):
                    holding.append(path)
            except (OSError, ValueError):
                holding.append(path)
        if holding:
            raise ValueError(f"{translate('The image declares data paths that are still stored in the rootfs')}: "
                             f"{', '.join(holding)}")
        total = 0
        for path in carried:
            try:
                total += rootfs_carry.size(rootfs, [path])
            except (OSError, ValueError) as error:
                log(f'rootfs content of {path} not readable: {error}')
                raise ValueError(f"{translate('The data of the rootfs could not be kept for the new container')}: "
                                 f"{path}") from error
        return total


def skipped_paths_with_data(vmid, record):
    """The paths the installation left out that the image declares as
    volumes and that hold data in the rootfs of the container. A stack
    rebuilds its members without carrying them, so it refuses before
    stopping anything when one holds data."""
    defaults = record['observed']['image']['defaults']
    skipped = skipped_image_volumes(record['template']) & set(defaults.get('Volumes') or {})
    paths = unmounted_image_volumes(skipped, [m['container_path'] for m in record['deployment'].get('mounts', [])])
    if not paths:
        return []
    import oci_carried_record
    with oci_carried_record.container_root(vmid) as rootfs:
        if rootfs is None:
            return []
        found = []
        for path in paths:
            try:
                if rootfs_carry.kept(rootfs, path):
                    found.append(path)
            except (OSError, ValueError):
                found.append(path)
        return found


def carried_volume_files(vmid, candidate, config):
    """The files the recipe keeps in a data volume that the old container
    still holds in its rootfs, as installations made before the recipe
    declared them do: the new container takes them, and the installer moves
    each into its volume when the volume has none yet. A file a mount of the
    live container holds, such as a line the user added in Proxmox, stays
    with that mount. Asked before anything is stopped."""
    lines = config.splitlines() if isinstance(config, str) else []
    entries = volume_files.pending(candidate['template'], candidate['deployment'], lines)
    if not entries:
        return []
    import oci_carried_record
    with oci_carried_record.container_root(vmid) as rootfs:
        if rootfs is None:
            raise ValueError(translate('The data of the rootfs could not be kept for the new container'))
        return [entry['container_path'] for entry in entries
                if volume_files.regular_file(rootfs, entry['container_path'])]


def keep_rootfs_content(vmid, paths, archive):
    """Archive what the stopped container keeps in those paths of its rootfs,
    for the installer to put it in the new one. Returns the paths archived."""
    import oci_carried_record
    with oci_carried_record.container_root(vmid) as rootfs:
        if rootfs is None:
            raise RuntimeError(translate('The data of the rootfs could not be kept for the new container'))
        return rootfs_carry.save(rootfs, paths, archive)


def freeze_host_sources(record, candidate, acknowledge_external_data, files=()):
    # A single file mounted from the host holds no data of the application:
    # the installer mounts it again, and nothing of it is pinned.
    old = {m['source'] for m in record['deployment'].get('mounts', [])
           if m['type'] == 'host-bind' and not is_file_bind(m, files)}
    wanted = {m['source']: m for m in candidate['deployment'].get('mounts', [])
              if m['type'] == 'host-bind' and not is_file_bind(m, files)}
    declared = declared_sources(record) | declared_sources(candidate)
    if (old | set(wanted)) - declared and not acknowledge_external_data:
        raise ValueError(translate('Host data is not restored by the backup; confirm it with --acknowledge-external-data'))
    baseline = record['observed'].get('host_bind_sources', {})
    original = {p: host_mounts.validate_source(p, declared=p in declared) for p in old}
    # One the change takes away is not compared: it is how to leave a share
    # that is no longer there.
    changed = None
    for source, previous in baseline.items():
        if source in original and source in wanted:
            try:
                host_mounts.refuse_changed(source, previous, original[source])
            except host_mounts.SourceChanged as error:
                changed = changed or error
    # Only once every other share is known to be mounted.
    if changed:
        raise changed
    desired = {p: original[p] if p in original else
               host_mounts.validate_source(p, allow_missing=m.get('create_if_missing') is True, declared=p in declared)
               for p, m in wanted.items()}
    if old or wanted:
        log('host directories: not included in the backup and not reverted by a recovery')
    if old - set(baseline):
        log('host directories without a recorded identity: their current identity is pinned')
    if any('filesystem' not in previous for source, previous in baseline.items() if source in original):
        log('host directories recorded without the identity of their filesystem: it is pinned now')
    return original, desired


def check_runtime_mounts(config, deployment, *ids_configs):
    # Lines the user added are carried over and are not part of what is checked.
    # A container that was not rebuilt passes the users its tmpfs mounts were
    # rendered with (ids_configs).
    config = runtime_settings.without_custom_lxc(config, deployment)
    public_routes.check(config, deployment, deployment['vmid'])
    runtime_settings.check(without_public_routes(config, deployment['vmid']), deployment, deployment['vmid'],
                           *ids_configs)
    nested_mounts.check(config)
    usb_passthrough.check(config, deployment)
    actual = mounts(config)
    files = runtime_settings.file_binds(config)
    if files != {m['source']: bool(m.get('read_only')) for m in deployment.get('mounts', []) if is_file_bind(m, files)}:
        raise ValueError(translate('The mounts of the new container do not match the proposal'))
    declared = {m['container_path']: m for m in deployment.get('mounts', []) if not is_file_bind(m, files)}
    if actual.keys() != declared.keys():
        raise ValueError(translate('The mounts of the new container do not match the proposal'))
    for target, value in actual.items():
        expected = declared[target]
        source_ok = (same_directory(value['volume'], expected['source']) if expected['type'] == 'host-bind'
                     else value['volume'].startswith(expected['source'] + ':'))
        if (not source_ok or value.get('backup', '0') != ('1' if expected['backup'] else '0')
                or value.get('ro', '0') != ('1' if expected.get('read_only') else '0')
                or not mount_idmap.same_mapping(value, expected)
                or not kept_proxmox_options(value, expected)):
            raise ValueError(translate('The mount source or options were not kept'))
    rootfs = parse_config(config).get('rootfs', '')
    if not kept_proxmox_options(dict(part.split('=', 1) for part in rootfs.split(',')[1:] if '=' in part),
                                deployment.get('rootfs') or {}):
        raise ValueError(translate('The mount source or options were not kept'))


def with_root_disk_options(contract, config):
    """A record that does not say which Proxmox options its root disk has, as
    one adopted by an earlier version, takes those of the container it
    replaces, so the new container keeps them."""
    rootfs = contract['deployment'].get('rootfs')
    if not isinstance(rootfs, dict) or 'proxmox_options' in rootfs:
        return contract
    cfg = parse_config(config)
    fields = dict(part.split('=', 1) for part in cfg.get('rootfs', '').split(',')[1:] if '=' in part)
    try:
        kept = proxmox_mount_options(fields, cfg.get('unprivileged', '0') == '1')
    except ValueError:
        # Not an option Proxmox would set again on this container.
        return contract
    if kept:
        rootfs['proxmox_options'] = kept
    return contract


def kept_proxmox_options(fields, disk):
    """Whether a disk or mount has the options its record keeps for Proxmox."""
    return all(fields.get(name) == value for name, value in (disk.get('proxmox_options') or {}).items())


def pin_host_source(root, vmid, journal, source):
    state = json.loads(journal.read_text())
    record = instances.read(root, vmid)
    if (state['vmid'] != vmid or state['phase'] != 'installing-candidate'
            or record.get('transaction_id') != state['id'] or record.get('pending_transaction') != str(journal)
            or record['installation_id'] != state['record']['installation_id'] or record['status'] != 'updating'):
        raise ValueError(translate('Mount not authorized by the operation'))
    expected = state['desired_host_sources'][source]
    current = host_mounts.validate_source(source, declared=expected.get('declared', False))
    if ((expected['exists'] and not host_mounts.same_source(expected, current))
            or current['resolved_path'] != expected['resolved_path']):
        raise ValueError(translate('The host directory changed before it was mounted'))
    path = journal.parent / 'candidate-host-sources.json'
    pinned = json.loads(path.read_text()) if path.exists() else {}
    if source in pinned and not host_mounts.same_source(pinned[source], current):
        raise ValueError(translate('A shared directory was replaced during the installation'))
    pinned[source] = current
    instances.write(path, pinned)


def candidate_host_sources(journal, state):
    expected = state.get('desired_host_sources', {})
    if not expected:
        return {}
    path = journal.parent / 'candidate-host-sources.json'
    pinned = json.loads(path.read_text())
    if pinned.keys() != expected.keys():
        raise ValueError(translate('Not all shared directories were verified'))
    for source, previous in expected.items():
        if previous['exists'] and not host_mounts.same_source(previous, pinned[source]):
            raise ValueError(translate('The mounted source differs from the configured directory'))
    host_mounts.verify_sources(pinned)
    return pinned


def apply_preserved_stack_config(vmid, preserved):
    """The settings of a stack member kept from Proxmox, set again on the new
    container. A kept start command stays behind the init the installer put
    it behind."""
    installed = halt_relay.config_value(run('pct', 'config', str(vmid)), 'entrypoint')
    for key, value in preserved.items():
        if key == 'entrypoint' and halt_relay.is_wrapped(installed):
            value = installed[:len(installed) - len(halt_relay.unwrap(installed))] + halt_relay.unwrap(value)
        if key in ('tags', 'features') and not value:
            run('pct', 'set', str(vmid), '--delete', key)
        else:
            run('pct', 'set', str(vmid), '--' + key, value)


def stop(vmid, timeout=60, found=None):
    """Stop a container. One whose PID 1 drops the halt signal, as `found`
    or a reading now says, is stopped by passing the signal to its other
    processes from the host: a shutdown would only wait for the timeout.
    Returns 'drops' when PID 1 dropped the signal: as read, or as a handler
    read before a shutdown that ran out of time and gone after it shows. Some
    programs handle the signal once by raising it again, which the kernel
    drops for PID 1; one that is only slow keeps its handler."""
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 1:
        raise ValueError(translate('The shutdown timeout must be a positive number of seconds'))
    dropped = None
    if run('pct', 'status', str(vmid)).strip() == b'status: running':
        behind = halt_relay.behind_init(vmid)
        found = None if behind else halt_relay.stop_verdict(vmid, found)
        if found == 'drops':
            log(f'container {vmid}: PID 1 does not handle its stop signal; passing it to its processes')
            halt_relay.relay_stop(vmid, timeout, runner=run)
            dropped = 'drops'
        else:
            try:
                run('pct', 'shutdown', str(vmid), '--timeout', str(timeout))
            except RuntimeError:
                if found == 'handles' and halt_relay.probe(vmid, samples=1) == 'drops':
                    log(f'container {vmid}: PID 1 dropped its stop signal after handling it')
                    dropped = 'drops'
                elif not behind:
                    log(f'container {vmid}: PID 1 did not stop within {timeout} s')
                # What `docker stop` does with a process that ignores the signal.
                run('pct', 'stop', str(vmid))
    if run('pct', 'status', str(vmid)).strip() != b'status: stopped':
        raise ValueError(translate('The container did not stop; its disks are not touched'))
    return dropped


ENDED_STATES = (b'STOPPING', b'STOPPED', b'ABORTING')


def init_ended(vmid):
    """Whether LXC is stopping the container, or has stopped it, while
    Proxmox may still list it as running: its application has ended. A check
    asks it when the application did not answer, and stops waiting at once.
    Asked twice, a second apart; a doubt is not an end."""
    for attempt in range(2):
        try:
            state = run('lxc-info', '-n', str(vmid), '-sH').strip()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return False
        if state not in ENDED_STATES:
            return False
        if not attempt:
            time.sleep(1)
    log(f'container {vmid}: LXC reports {state.decode(errors="replace")} while waiting for the application')
    return True


def own_addresses(vmid):
    """The IPv4 addresses of the interfaces Proxmox gave the container. One
    that runs Docker inside also has the addresses of its inner bridges."""
    names = re.findall(r'^net[0-9]+: (?:.*,)?name=([A-Za-z0-9_.-]+)', run('pct', 'config', str(vmid)).decode(), re.M)
    found = []
    for name in names:
        try:
            listed = run('lxc-attach', '-n', str(vmid), '-s', 'NETWORK', '--',
                         'ip', '-4', '-o', 'addr', 'show', 'dev', name, 'scope', 'global').decode()
        except RuntimeError:
            continue
        found += re.findall(r'\binet ([0-9.]+)/', listed)
    return found


def health_failures(modified):
    """What a failed check says: after a change, the container checked is the
    modified one; otherwise the one a recovery restored."""
    if modified:
        return (translate('The application stopped after the change'),
                translate('The application did not pass its health check after the change'))
    return (translate('The restored service stopped; the recovery is not confirmed'),
            translate('The restored service did not pass its health check'))


def haos_healthcheck(vmid, timeout, modified=False):
    import haos_healthcheck as haos
    haos.note = log
    stopped, failed = health_failures(modified)
    started, ip = time.monotonic(), None
    while ip is None and time.monotonic() - started < 60:
        if run('pct', 'status', str(vmid)).strip() != b'status: running':
            raise ValueError(stopped)
        ip = next(iter(own_addresses(vmid)), None)
        if ip is None:
            time.sleep(2)
    try:
        if ip is None:
            raise RuntimeError('no address')
        url = haos.wait_ready(vmid, ip, timeout)[0]['url']
    except RuntimeError as error:
        log(f'Home Assistant OS not confirmed: {error}')
        raise ValueError(failed)
    log(f'service responding: {url}')
    return url


def http_check(check):
    """The ports of a valid HTTP check; ValueError when it is not one."""
    scheme, path = check.get('scheme'), str(check.get('path', ''))
    try:
        ports = [int(check['port']), *(int(p) for p in check.get('alternative_ports') or [])]
        timeout = int(check.get('timeout_seconds', 120))
        stability = int(check.get('stability_seconds', 0))
    except (KeyError, TypeError, ValueError):
        raise ValueError(translate('Invalid health check')) from None
    if (scheme not in ('http', 'https') or not all(1 <= port <= 65535 for port in ports)
            or not path.startswith('/') or any(c.isspace() for c in path)
            or not 0 <= stability < timeout <= 3600):
        raise ValueError(translate('Invalid health check'))
    return ports


def probe_address(vmid, config):
    """The curl command and the IPv4 address to ask the application at. A
    monitor of the host answers on the network of the host itself. Inside the
    network of the container, its loopback is asked when it has no usable
    address of its own."""
    if config.get('lxc.net.0.type') == 'none':
        return ['curl'], '127.0.0.1'
    if any(re.fullmatch(r'net[0-9]+', key) for key in config):
        addresses = own_addresses(vmid)
    else:
        addresses = run('lxc-info', '-n', str(vmid), '-iH').decode().splitlines()
    ip = next((a for a in addresses if re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}', a)), None)
    curl = container_curl(vmid, run)
    if ip is None and curl[0] == 'nsenter':
        ip = '127.0.0.1'
    return curl, ip


def probe_args(check, curl):
    """The curl command a check asks an address with."""
    any_status = check.get('accept_any_status', False)
    args = [*curl, '-sS' if any_status else '-fsS', '--noproxy', '*', '-o', '/dev/null',
            '--max-time', str(check.get('request_timeout_seconds', 5))]
    if any_status:
        args += ['-w', '%{http_code}']
    if not check.get('verify_tls', False):
        args.append('-k')
    return args


def within(check, left):
    """The check with its request timeout cut to the seconds left, at least
    one: no request runs past the time the check has."""
    if left is None:
        return check
    left = max(1, int(left))
    return check if left >= int(check.get('request_timeout_seconds', 5)) else dict(check, request_timeout_seconds=left)


def probe_url(check, curl, url, answers=None):
    """One request to an address: True when it answers as the check accepts.
    answers keeps each curl result of one pass, so checks that differ only in
    what they accept ask each address once."""
    any_status = check.get('accept_any_status', False)
    args = probe_args(check, curl)
    key = (*args, url)
    if answers is not None and key in answers:
        answer, status = answers[key]
    else:
        answer, status = probe_http([*args, url])
        if answers is not None:
            answers[key] = (answer, status)
    ok = status == 0 and (not any_status or re.fullmatch(rb'[1-4][0-9][0-9]', answer.strip()) is not None)
    return ok or bool(check.get('accept_non_http') and status in NON_HTTP_ANSWER)


def probe_urls(check, curl, ip, answers=None, deadline=None):
    """One request to each port of an HTTP check: the address that answered as
    the check accepts, or None. A monotonic deadline caps each request."""
    for port in http_check(check):
        url = f"{check['scheme']}://{ip}:{port}{check['path']}"
        left = None if deadline is None else deadline - time.monotonic()
        if probe_url(within(check, left), curl, url, answers):
            return url
    return None


def probe_once(vmid, check, config, deadline=None):
    """One pass of an HTTP check on the running container: the address that
    answered, or None."""
    curl, ip = probe_address(vmid, parse_config(config))
    return probe_urls(check, curl, ip, deadline=deadline) if ip else None


# How long the running application is asked before it is stopped. An
# application that does not answer in that time only has to keep running.
LEARN_SECONDS = 30


def healthcheck_variants(check):
    """The ways an application may answer, in order: the check as it is, the
    other scheme on the same port, any HTTP status below 500, and an answer in
    another protocol."""
    other = 'http' if check['scheme'] == 'https' else 'https'
    variants = []
    for variant in (check, dict(check, scheme=other),
                    dict(check, accept_any_status=True), dict(check, scheme=other, accept_any_status=True),
                    dict(check, accept_any_status=True, accept_non_http=True),
                    dict(check, scheme=other, accept_any_status=True, accept_non_http=True)):
        if variant not in variants:
            variants.append(variant)
    return variants


def http_status_seen(answers, scheme):
    """Whether a request of this pass got an HTTP status over the scheme: an
    error status with -f, or the code written with any status."""
    return any(url.startswith(f'{scheme}://')
               and (status == 22 or (status == 0 and re.fullmatch(rb'[1-5][0-9][0-9]', answer.strip())))
               for (*_, url), (answer, status) in answers.items())


def learning_pass(check, variants, curl, ip, out_of_time):
    """One pass over the ways an application may answer: the check it passes
    and the address that answered, or None. Each address is asked once for
    each way of asking."""
    answers = {}
    for variant in variants:
        if variant['scheme'] != check['scheme'] and http_status_seen(answers, check['scheme']):
            # The scheme of the check answered with a status: asked with the
            # other scheme, the same listener would only reject it.
            continue
        args = probe_args(variant, curl)
        for port in http_check(variant):
            url = f"{variant['scheme']}://{ip}:{port}{variant['path']}"
            if (*args, url) not in answers and out_of_time():
                return None
            if probe_url(variant, curl, url, answers):
                return variant, url
    return None


def container_uptime(vmid):
    """The seconds the container has been running; None when not known."""
    try:
        status = run('pct', 'status', str(vmid), '--verbose')
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None
    match = re.search(rb'^uptime: ([0-9]+)\s*$', status, re.M)
    return int(match.group(1)) if match else None


def learn_healthcheck(vmid, check, config, budget=None, address=None):
    """How the running application answers now, asked for a short while with
    the request timeout of its check. Returns the check it passes, the address
    that answered and how it was decided: 'answered'; 'silent' when nothing
    answered (the container then only has to keep running); or 'kept' for a
    check that is not asked over HTTP, an application that could not be asked
    or one started too recently to have answered yet, which keep their own
    check. address gives the curl command and the IPv4 address to ask; by
    default, those of the container."""
    if check.get('type') in ('running', 'haos'):
        return check, None, 'kept'
    try:
        http_check(check)
    except ValueError:
        return check, None, 'kept'
    variants = healthcheck_variants(check)
    budget = LEARN_SECONDS if budget is None else budget
    started = time.monotonic()
    # The first pass asks every way once; the others stop with the budget.
    passes = 0

    def out_of_time():
        return passes > 0 and time.monotonic() - started >= budget
    without_address = False
    while True:
        try:
            curl, ip = address() if address else probe_address(vmid, parse_config(config))
            found = learning_pass(check, variants, curl, ip, out_of_time) if ip else None
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            # Asked again: only an application seen not answering is checked
            # less than its own check asks.
            log(f'application not asked: {error}')
        else:
            if found:
                return copy.deepcopy(found[0]), found[1], 'answered'
            if not ip:
                without_address = True
                break
            passes += 1
        if time.monotonic() - started >= budget:
            break
        time.sleep(3)
    if not passes and not without_address:
        log('application could not be asked; it keeps its own check')
        return check, None, 'kept'
    uptime = container_uptime(vmid)
    if uptime is None or uptime < int(check.get('timeout_seconds', 120)):
        # Started within the time its own check gives it: it may not be up yet.
        log(f"application not answering, running for {'an unknown time' if uptime is None else f'{uptime}s'}; "
            'it keeps its own check')
        return check, None, 'kept'
    return dict(RUNNING_CHECK), None, 'silent'


def answering_check(vmid, check):
    """One pass over the ways the running application may answer, as
    learn_healthcheck asks them: the check it passes and the address that
    answered, or None."""
    curl, ip = probe_address(vmid, parse_config(run('pct', 'config', str(vmid))))
    return learning_pass(check, healthcheck_variants(check), curl, ip, lambda: False) if ip else None


def learn_before_stop(vmid, template, config):
    """The check the application passes while it still runs, before anything
    is stopped: what is in the container decides how it is checked afterwards.
    Returns the check of the template and the one learned."""
    base = effective_healthcheck(template, config_environment(config))
    if base.get('type') in ('running', 'haos'):
        return base, base
    try:
        http_check(base)
    except ValueError:
        return base, base
    msg_info(translate('Checking how the application answers before stopping it...'))
    learned, url, how = learn_healthcheck(vmid, base, config)
    if how == 'answered':
        log(f'application answering before the operation: {url}')
        msg_ok(f"{translate('The application answers; it is checked the same way when it starts again:')} {url}")
    elif how == 'kept':
        msg_warn(translate('The application has not answered yet; when it starts again, it is checked with its own check'))
    else:
        log('application not answering before the operation; it only has to keep running')
        msg_warn(translate('The application does not answer now; when it starts again, the container only has to keep running'))
    return base, learned


def adapted_healthcheck(learned, base, target):
    """The target's own check, asked the way the application answered before
    the operation: the scheme on the same port, any HTTP status, an answer in
    another protocol, or only the container running. The target keeps its own
    port and path."""
    if learned is None or base is None or learned == base or target.get('type') in ('running', 'haos'):
        return target
    if learned.get('type') == 'running':
        return dict(learned)
    if base.get('type') in ('running', 'haos'):
        return target
    result = dict(target)
    if target.get('port') == base.get('port'):
        result['scheme'] = learned['scheme']
    for key in ('accept_any_status', 'accept_non_http'):
        if learned.get(key):
            result[key] = True
    return result


def operation_healthchecks(vmid, record, candidate, config, was_running):
    """The check learned from the running installation, None when it was not
    asked, and the check the new container gets. A stopped installation could
    not be asked: the new container and, after a failure, the restored one
    only have to keep running."""
    target = planned_healthcheck(candidate['template'], candidate['deployment'])
    if target.get('type') in ('running', 'haos'):
        return (None if was_running else dict(RUNNING_CHECK)), target
    if not was_running:
        log('container stopped before the operation; the new container only has to keep running')
        msg_warn(translate('The container is stopped and the application cannot be checked; when it starts again, the container only has to keep running'))
        return dict(RUNNING_CHECK), dict(RUNNING_CHECK)
    base, learned = learn_before_stop(vmid, record['template'], config)
    return learned, adapted_healthcheck(learned, base, target)


def healthcheck(vmid, template, check=None, modified=False):
    # The variables the container runs with, which may differ from the record
    # when they were changed in Proxmox after the last operation. A check
    # learned before the operation is used as it is.
    if check is None:
        check = effective_healthcheck(template, config_environment(run('pct', 'config', str(vmid))))
    if not check:
        return None
    if check.get('type') == 'haos':
        return haos_healthcheck(vmid, int(check['timeout_seconds']), modified)
    stopped, failed = health_failures(modified)
    if check.get('type') == 'running':
        stability = int(check.get('stability_seconds', 20))
        deadline = time.monotonic() + stability
        while True:
            if run('pct', 'status', str(vmid)).strip() != b'status: running' or init_ended(vmid):
                raise ValueError(stopped + space_note([vmid]))
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(2, left))
        log(f'container {vmid} kept running for {stability}s')
        return None
    http_check(check)
    timeout = int(check.get('timeout_seconds', 120))
    stability = int(check.get('stability_seconds', 0))
    started, stable_since = time.monotonic(), None
    config = run('pct', 'config', str(vmid))
    while time.monotonic() - started < timeout:
        if run('pct', 'status', str(vmid)).strip() != b'status: running':
            raise ValueError(stopped + space_note([vmid]))
        url = probe_once(vmid, check, config, deadline=started + timeout)
        if url:
            stable_since = stable_since or time.monotonic()
            if time.monotonic() - stable_since >= stability:
                log(f'service responding: {url}')
                return url
        else:
            stable_since = None
            if init_ended(vmid):
                raise ValueError(stopped + space_note([vmid]))
        log(f'waiting for the service: {int(time.monotonic() - started)}s')
        time.sleep(2)
    uncaught_log.report(vmid, log)
    raise ValueError(failed + space_note([vmid]))


def owned(vmid, marker):
    data = run('pct', 'config', str(vmid))
    description = parse_config(data).get('description', '')
    if marker not in description:
        raise ValueError(translate('The VMID was reused or its identity is unknown; the operation is blocked'))
    return data


# The Proxmox locks each step can leave on a guest when it is killed.
STEP_LOCKS = {
    # The copy of the record is written in the mounted container before.
    'backing-up': {'backup', 'mounted'},
    'removing-snapshots': {'snapshot-delete'},
    'parking-data': {'disk'},
    'data-parked': {'mounted'},
    'installing-candidate': {'create', 'disk', 'mounted'},
    'recovering': {'disk'},
    'restoring-backup': {'create', 'disk'},
    'checking-recovery': {'mounted'},
    # Not a phase: `pct df`, which measures the data in use before a
    # recovery, mounts a stopped container.
    'measuring-recovery': {'mounted'},
}
# Steps that create the container itself, and those that create its
# temporary data container: the journal holds the VMID before `pct create`.
CREATING_STEPS = {'installing-candidate', 'restoring-backup'}
STAGE_CREATING_STEPS = {'creating-stage', 'backup-ready'}
# Steps that remove the container itself. While `pct destroy` runs, the
# configuration holds only its `destroyed` lock.
DESTROYING_STEPS = {'replacing-root'}
DEAD_LOCKS = frozenset({'create', 'destroyed'})
PROC = Path('/proc')
LOCKED = re.compile(rb'\b(?:CT|VM)(?: [0-9]+)? is locked \([a-z-]+\)')


def lock_holder_alive(vmid):
    """Whether a process that can hold a Proxmox lock on the guest still
    runs: a Proxmox task naming it, `pct` with it as an argument, or any
    backup. Unknown counts as alive."""
    wanted = str(int(vmid)).encode()
    try:
        entries = [entry for entry in PROC.iterdir() if entry.name.isdigit()]
    except OSError:
        return True
    for entry in entries:
        if int(entry.name) == os.getpid():
            continue
        try:
            argv = [arg for arg in (entry / 'cmdline').read_bytes().split(b'\0') if arg]
        except OSError:
            continue
        if not argv:
            continue
        if argv[0].startswith(b'task UPID:'):
            # task UPID:node:pid:pstart:starttime:type:id:user:
            fields = argv[0].split(b':')
            if len(fields) > 7 and (fields[6] == wanted or (fields[5] == b'vzdump' and not fields[6])):
                return True
            continue
        names = {os.path.basename(arg) for arg in argv[:3]}
        if b'vzdump' in names or (names & {b'pct', b'lxc-usernsexec'} and wanted in argv[1:]):
            return True
    return False


def main_settings(config):
    return parse_config(config.split(b'\n[', 1)[0])


def dead_locks(steps):
    """The locks a killed creation or removal of the container itself, in
    these steps, can leave on a configuration without notes."""
    if steps & CREATING_STEPS:
        return DEAD_LOCKS
    return frozenset({'destroyed'}) if steps & DESTROYING_STEPS else frozenset()


def discard_dead_creation(vmid, locks=DEAD_LOCKS):
    """Remove what a killed `pct create`, `pct restore` or `pct destroy` of
    this operation left: a configuration locked `create` or `destroyed`,
    without notes, that no process is writing. Only for a step whose journal
    recorded the VMID before creating or removing it. Returns whether it
    removed it."""
    settings = main_settings(run('pct', 'config', str(vmid)))
    lock = settings.get('lock')
    if lock not in locks or 'description' in settings or lock_holder_alive(vmid):
        return False
    log(f'removing the container a killed creation or removal left: CT {vmid} ({lock})')
    run('pct', 'unlock', str(vmid))
    run('pct', 'destroy', str(vmid))
    return True


def release_stale_lock(vmid, steps, marker):
    """Free the Proxmox lock a killed step of this operation left on a guest
    of its own, when no process holds it any more. Returns the lock left on
    the guest; None when there is none or those steps leave none."""
    allowed = set().union(*(STEP_LOCKS.get(step, set()) for step in steps))
    if not allowed:
        return None
    settings = main_settings(run('pct', 'config', str(vmid)))
    lock = settings.get('lock')
    if (not lock or lock not in allowed or marker not in settings.get('description', '')
            or lock_holder_alive(vmid)):
        return lock or None
    log(f'releasing the Proxmox lock a killed step left: CT {vmid} ({lock})')
    if lock == 'mounted':
        return None if oci_mount_lock.unmount(vmid, run) else lock
    try:
        run('pct', 'unlock', str(vmid))
    except (RuntimeError, subprocess.SubprocessError):
        return lock
    return None


def config_differences(before, config):
    """The settings that differ from the configuration the operation found,
    with the lock Proxmox holds named."""
    changed = instances.changed_settings({'observed': {'config': before}}, config)
    lock = main_settings(config).get('lock')
    return [f'lock ({lock})' if name == 'lock' and lock else name for name in changed]


def authorize(root, vmid, journal, template_file, deployment_file):
    state = json.loads(journal.read_text())
    record = instances.read(root, vmid)
    if (state['vmid'] != vmid or state['phase'] != 'installing-candidate'
            or record.get('pending_transaction') != str(journal)
            or record.get('transaction_id') != state['id'] or record['status'] != 'updating'
            or record['installation_id'] != state['record']['installation_id']
            or json.loads(template_file.read_text()) != state['runtime_template']
            or json.loads(deployment_file.read_text()) != state['runtime_deployment']
            or filehash(state['archive']) != state['archive_sha256']):
        raise ValueError(translate('The new container is not authorized by the operation journal'))
    host_mounts.verify_sources(state.get('desired_host_sources', {}))
    gpu_devices.verify(state.get('desired_gpu_devices', {}))
    return record['installation_id']


def child_step(path, position):
    """The last step announced by the shared installer since position."""
    try:
        with open(path, 'rb') as source:
            source.seek(position)
            data = source.read()
    except OSError:
        return position, None
    end = data.rfind(b'\n') + 1
    step = None
    for line in data[:end].decode(errors='replace').split('\n'):
        match = re.fullmatch(r' {4}-(\S.*)', screen_text(line))
        if match:
            step = match.group(1).strip()
    return position + end, step


def install_candidate(root, journal, state, progress=None):
    lock_fd = instances.registry_lock_fd(root)
    directory = journal.parent
    template = directory / 'candidate-template.json'
    deployment = directory / 'candidate-deployment.json'
    instances.write(template, state['runtime_template'])
    instances.write(deployment, state['runtime_deployment'])
    installer_log = directory / 'installer.log'
    # The installer writes its steps and command output to its own private log.
    env = dict(os.environ, PROXMENUX_OCI_TRANSACTION=str(journal),
               PROXMENUX_OCI_INSTANCE_ROOT=str(root), OCI_LOG=str(installer_log), OCI_SPINNER='0')
    env.pop('PROXMENUX_INSTANCE_LOCK_FD', None)
    fd = os.open(installer_log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)
    log(f'$ install_oci.sh {template} {deployment} (output: {installer_log})')
    with os.fdopen(fd, 'w') as output:
        # The supervisor keeps the registry locked if the coordinator is killed.
        # The installer and any PVE daemons it starts must not inherit that FD.
        # In its own session the terminal is no longer the controlling one, and
        # pct start fails when it tries to give it to its worker.
        supervisor = 'lock_fd=$1; shift; "$@" {lock_fd}>&-; result=$?; exit "$result"'
        process = subprocess.Popen(['bash', '-c', supervisor, 'oci-candidate', str(lock_fd),
                                    'bash', str(Path(__file__).with_name('install_oci.sh')),
                                    str(template), str(deployment)],
                                   stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, env=env,
                                   pass_fds=(lock_fd,), start_new_session=True, umask=0o022)
        position, shown = 0, None
        while process.poll() is None:
            time.sleep(1)
            if progress:
                position, step = child_step(installer_log, position)
                if step and step != shown:
                    shown = step
                    msg_info(fit(f'{progress} {step}'))
        log(f'  installer exit {process.returncode}')
        if process.returncode:
            detail, lines = installer_failure(installer_log)
            _run.update(failed_log=installer_log, failed_lines=lines)
            if detail:
                log(f'  installer error: {detail}')
                raise RuntimeError(f"{translate('The new image could not be installed:')} {detail}")
            raise RuntimeError(translate('The new image could not be installed'))


def commit(root, journal, state):
    if state['phase'] not in ('health-passed', 'committing'):
        raise ValueError(translate('The new container did not pass validation'))
    current = instances.read(root, state['vmid'])
    if current.get('last_transaction') == state['id']:
        checkpoint(journal, state, 'committed')
        if not state.get('coordinated'):
            carry_record(root, state['vmid'])
        return
    if current.get('transaction_id') != state['id'] or current.get('pending_transaction') != str(journal):
        raise ValueError(translate('The record no longer belongs to this operation'))
    config = owned(state['vmid'], state['record']['installation_id'])
    if sha(config) != state.get('validated_config_sha256'):
        raise ValueError(translate('The configuration changed after the new container was validated'))
    host_mounts.verify_sources(state.get('candidate_host_sources', {}))
    gpu_devices.verify(state.get('desired_gpu_devices', {}))
    gpu_devices.check(config, state['candidate_contract']['deployment'])
    checkpoint(journal, state, 'committing')
    if state.get('protected'):
        run('pct', 'set', str(state['vmid']), '--protection', '1')
    result = copy.deepcopy(state['candidate_contract'])
    result.update(status='installed', completed_at=instances.now(),
                  last_transaction=state['id'],
                  observed=instances.observe(state['vmid'], result['installation_id'],
                                             state['archive'], state['registry_digest']))
    host_mounts.verify_sources(state.get('candidate_host_sources', {}))
    host_mounts.verify_observation(state.get('candidate_host_sources', {}), result['observed'])
    gpu_devices.verify_observation(state.get('desired_gpu_devices', {}), result['observed'])
    result.pop('pending_transaction', None)
    result.pop('transaction_id', None)
    # The installer gave the volumes the user of the new container.
    result.pop(instances.ADOPTED_FROM_IDS, None)
    instances.write(instances.location(root, state['vmid']), result)
    checkpoint(journal, state, 'committed')
    # A member is carried by its stack once the whole stack is saved.
    if not state.get('coordinated'):
        carry_record(root, state['vmid'])


def carry_record(root, vmid):
    """Leave the record just saved inside its new container and in the
    cluster folder, while the registry is still held: a backup made from now
    on carries it. A copy that cannot be written does not undo the operation;
    it is said, and written again the next time the application is managed."""
    import oci_carried_record
    try:
        outcome = oci_carried_record.carry(root, vmid, adopted=True)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        outcome = error_text(error)
    if outcome in ('carried', 'current'):
        return True
    log(f'CT {vmid}: copy of the record not written: {outcome}')
    msg_warn(f"CT {vmid}: {translate('The copy of the record inside the container could not be updated; it is updated again the next time the application is managed.')}")
    return False


def restore_firewall(vmid, state):
    """pct destroy removes the CT firewall rules; the recreated CT gets them back.
    The installer writes them as soon as it creates the container, before its
    first start; this only makes sure they are there."""
    saved = state.get('firewall_config')
    if saved is not None:
        Path(f'/etc/pve/firewall/{vmid}.fw').write_text(saved)


def original_description(state):
    """Return the user's original Notes, including text added outside ProxMenux."""
    description = state.get('original_description')
    if description is None:
        # Journals created before this safeguard only have pct's escaped config.
        description = unquote(parse_config(state['before_config'].encode()).get('description', ''))
    if not isinstance(description, str) or instances.identity(
            json.dumps({'description': description}).encode()) != state['record']['installation_id']:
        raise ValueError(translate('The container identity changed; nothing was adopted'))
    return description


def restore_description(vmid, state):
    run('pct', 'set', str(vmid), '--description', original_description(state))


def delete_removed_volumes(state, candidate):
    """The volumes of the paths a modification removes stay on the data
    holder. Once the new container is saved they are deleted, as the user
    confirmed; any other volume left there keeps the holder."""
    stage = state.get('stage')
    if not stage:
        return
    wanted = {m['container_path'] for m in candidate['deployment'].get('mounts', [])}
    recorded = {m['container_path'] for m in state['record']['deployment'].get('mounts', [])
                if m['type'] == 'managed-volume'}
    config = owned(stage, 'proxmenux-transaction=' + state['id'])
    for target, mount in mounts(config).items():
        if target in wanted or target not in recorded or mount['volume'].startswith('/'):
            continue
        run('pct', 'set', str(stage), '--delete', mount['key'])
        detached = owned(stage, 'proxmenux-transaction=' + state['id'])
        key = next((k for k, v in parse_config(detached).items()
                    if re.fullmatch(r'unused[0-9]+', k) and v == mount['volume']), None)
        if key:
            run('pct', 'set', str(stage), '--delete', key)
        log(f'removed path volume deleted: {target} {mount["volume"]}')


def release_stage(state, discard=False):
    """After a commit the holder CT only keeps its own rootfs: every parked
    volume went back to the application. After a verified recovery it holds
    the disks of the failed attempt, which the restored backup replaced:
    `discard` removes them with it, unless it still holds a volume left out of
    backups. Otherwise anything still attached keeps it.
    Returns whether the holder CT was removed."""
    stage = state.get('stage')
    if not stage:
        return False
    try:
        config = owned(stage, 'proxmenux-transaction=' + state['id'])
    except (ValueError, RuntimeError, subprocess.CalledProcessError):
        return False
    held = mounts(config) or any(re.fullmatch(r'unused[0-9]+', key) for key in parse_config(config))
    if held and not discard:
        return False
    # A volume left out of backups has no other copy: it is never discarded.
    unbacked = unbacked_paths(state)
    kept = sorted(target for target, mount in mounts(config).items()
                  if target in unbacked and not mount['volume'].startswith('/'))
    if kept:
        log(f'temporary container kept, it holds volumes left out of backups: {", ".join(kept)}')
        msg_warn(f"{translate('A volume left out of backups is still in the temporary container, which is kept:')} "
                 f"CT {stage} ({', '.join(kept)})")
        return False
    if discard:
        stop(stage)
    run('pct', 'destroy', str(stage))
    return True


def return_unbacked(state):
    """After a restore, give back the volumes left out of backups. Proxmox
    restores each one as a new empty volume: that one goes to the temporary
    container, removed with it, and the original takes its place with the
    options it had. Safe to repeat after an interruption."""
    paths = unbacked_paths(state)
    stage = state.get('stage')
    if not paths or not stage or not Path(f'/etc/pve/lxc/{stage}.conf').exists():
        return
    vmid = state['vmid']
    guest, holder = state['record']['installation_id'], 'proxmenux-transaction=' + state['id']
    before = mounts(state['before_config'].encode())
    for path in sorted(paths & before.keys()):
        original = mounts(owned(stage, holder)).get(path)
        if original is None:
            continue
        restored = mounts(owned(vmid, guest)).get(path)
        if restored is not None:
            used = {m['key'] for m in mounts(owned(stage, holder)).values()}
            key = next(f'mp{i}' for i in range(256) if f'mp{i}' not in used)
            run('pct', 'set', str(vmid), '--' + restored['key'],
                f"{restored['volume']},mp=/transaction-retained/{uuid.uuid4().hex},backup=1")
            run('pct', 'move-volume', str(vmid), restored['key'], '--target-vmid', str(stage), '--target-volume', key)
            target = restored['key']
        else:
            taken = parse_config(owned(vmid, guest))
            target = before[path]['key'] if before[path]['key'] not in taken else next(
                f'mp{i}' for i in range(256) if f'mp{i}' not in taken)
        run('pct', 'move-volume', str(stage), original['key'], '--target-vmid', str(vmid), '--target-volume', target)
        volume = parse_config(owned(vmid, guest))[target].split(',', 1)[0]
        run('pct', 'set', str(vmid), '--' + target, volume + ',' + before[path]['value'].split(',', 1)[1])
        log(f'volume left out of backups returned: {path}')


def discard_stage(state):
    """Remove the holder CT of an operation that ended in a verified recovery.
    A failure here leaves it in place and does not undo the recovery.
    Returns whether the holder CT was removed."""
    try:
        return release_stage(state, discard=True)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, StopIteration, subprocess.SubprocessError) as error:
        log(f'cleanup: {error}')
        return False


gib = work_backup.gib


def backup_size(vmid):
    """Bytes in use on the volumes that vzdump includes: the rootfs and the
    mount points with backup enabled."""
    config = run('pct', 'config', str(vmid))
    cfg = parse_config(config)
    included = {'rootfs'} | {key for key, value in cfg.items()
                             if re.fullmatch(r'mp[0-9]+', key) and 'backup=1' in value.split(',')}
    for source in host_mounts.missing_sources(config):
        # A stopped container is mounted to be measured.
        raise ValueError(f"{translate('The container is not modified because a host directory is not available:')} {source}")
    used = volumes_in_use(vmid)
    if any(used.get(key, 0) is None for key in included):
        raise ValueError(translate('The disk usage of the container could not be read'))
    return sum(used.get(key, 0) for key in included)


def volumes_in_use(vmid):
    """Bytes in use on each volume of a container as `pct df` reports them:
    {key: bytes}, None for a volume whose use cannot be read."""
    units = {'': 1, 'K': 1024, 'M': 1024**2, 'G': 1024**3, 'T': 1024**4, 'P': 1024**5}
    used = {}
    for line in run('pct', 'df', str(vmid)).decode().splitlines()[1:]:
        fields = line.split()
        if not fields:
            continue
        match = re.fullmatch(r'([0-9.]+)([KMGTP]?)', fields[3]) if len(fields) > 3 else None
        used[fields[0]] = int(float(match.group(1)) * units[match.group(2)]) if match else None
    _last_use[int(vmid)] = used
    return used


# The last measure of each container: every operation takes one before the stop.
_last_use = {}


def data_to_archive(vmid):
    """The data a backup of a container is about to read, to show how far it
    is; 0 when it was not measured. Nothing is mounted to know it."""
    used, total = _last_use.get(int(vmid)) or {}, 0
    try:
        cfg = parse_config(run('pct', 'config', str(vmid)))
        for key, size in used.items():
            volume, *options = cfg.get(key, '').split(',')
            if not size or key != 'rootfs' and 'backup=1' not in options:
                continue
            if re.fullmatch(r'[^:/]+:(?:basevol-[^/]+/)?subvol-[^/]+', volume):
                # ZFS reports the compressed size, and the backup reads it whole.
                path = run('pvesm', 'path', volume).decode().strip()
                size = max(size, int(run('zfs', 'get', '-Hp', '-o', 'value', 'logicalreferenced', path)))
            total += size
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        log(f'size of the backup not known: {error}')
        return 0
    return total


def storages_free():
    """Free bytes and type of each active storage of this node, from `pvesm status`."""
    free = {}
    for line in run('pvesm', 'status').decode().splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 6 and fields[2] == 'active' and fields[5].isdigit():
            free[fields[0]] = (fields[1], int(fields[5]) * 1024)
    return free


def check_restore_room(vmid, config):
    """Before anything is stopped: each storage has room for what a restore of
    the backup writes there, should the operation fail. Proxmox frees the disks
    it replaces only after it has written the restored ones, so the restored
    data needs room of its own. A thick LVM takes the full size of each disk,
    the root disk included; elsewhere the data in use of each backed-up mount
    point is counted, a lower bound. A storage that cannot be read is not
    checked."""
    check_restore_rooms({vmid: config})


def check_restore_rooms(configs, written=None, message=None):
    """The same for several containers restored together, such as the
    members of a stack: what each writes on a storage is added up, with what
    the operation itself writes there (`written`, bytes by storage)."""
    try:
        free = storages_free()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        log(f'room to restore the backup not checked: {error}')
        return
    # A thick LVM volume already has all its room.
    needed = {storage: amount for storage, amount in (written or {}).items()
              if storage in free and free[storage][0] != 'lvm'}
    for vmid, config in configs.items():
        try:
            cfg = parse_config(config)
            used = volumes_in_use(vmid)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            log(f'room to restore the backup of {vmid} not checked: {error}')
            continue
        restore_needs(cfg, used, free, needed)
    refuse_without_room(needed, free, message)


def refuse_without_room(needed, free, message=None):
    for storage, amount in sorted(needed.items()):
        if amount > free[storage][1]:
            message = message or translate('There is no room on this storage to restore the backup if the operation fails; the application was not modified:')
            raise ValueError(f"{message} {storage}. {translate('Needed:')} {gib(amount)}. {translate('Free:')} {gib(free[storage][1])}.")


def restore_needs(cfg, used, free, needed):
    """Add to `needed` what a restore of one container writes on each storage."""
    for key, value in cfg.items():
        if key != 'rootfs' and not re.fullmatch(r'mp[0-9]+', key):
            continue
        volume, *options = value.split(',')
        fields = dict(option.split('=', 1) for option in options if '=' in option)
        storage = volume.split(':', 1)[0] if ':' in volume and not volume.startswith('/') else None
        if storage not in free:
            continue
        if free[storage][0] == 'lvm':
            size = restore_size(fields.get('size'))
            amount = int(decimal.Decimal(size) * 1024**3) if size else 0
        elif key != 'rootfs' and fields.get('backup') == '1':
            amount = used.get(key) or 0
        else:
            amount = 0
        needed[storage] = needed.get(storage, 0) + amount


def check_recovery_room(vmid, state, current, storage, restore_args):
    """Before a recovery changes the container: each storage has room for the
    disks the restore of the backup writes, counted as check_restore_room
    counts them. The data in use is that of the container now, path by path,
    unless the operation noted it before writing more in its volumes. A
    storage that cannot be read is not checked."""
    before = (state.get('before_config') or '').split('\n[', 1)[0].encode()
    cfg = parse_config(before)
    if not restore_args:
        # Without disks of its own, every disk goes to the storage of the restore.
        cfg = {key: (f"{storage}:{value.split(':', 1)[1]}"
                     if (key == 'rootfs' or re.fullmatch(r'mp[0-9]+', key))
                     and ':' in value.split(',', 1)[0] and not value.startswith('/') else value)
               for key, value in cfg.items()}
    try:
        free = storages_free()
        used = state.get('volumes_in_use')
        if not used:
            in_use = volumes_in_use(vmid) if current is not None else {}
            now = {target: in_use.get(mount['key']) for target, mount in mounts(current or b'').items()}
            used = {mount['key']: now.get(target) for target, mount in mounts(before).items()}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        log(f'room to restore the backup not checked: {error}')
        return
    needed = {}
    restore_needs(cfg, used, free, needed)
    refuse_without_room(needed, free, translate('There is no room on this storage to restore the backup; nothing was changed:'))


def restore_storages(storage, restore_args):
    """The storages a `pct restore` with these arguments writes on."""
    wanted = {storage}
    for flag, value in zip(restore_args[::2], restore_args[1::2]):
        volume = str(value).split(',', 1)[0]
        if re.fullmatch(r'--(rootfs|mp[0-9]+)', str(flag)) and ':' in volume and not volume.startswith('/'):
            wanted.add(volume.split(':', 1)[0])
    return wanted


def check_restore_storages(wanted):
    """Before a recovery changes the container: no storage the restore writes
    on is disabled or offline on this node. One that `pvesm status` does not
    list is left to Proxmox."""
    try:
        listed = {fields[0]: fields[2] for fields in (line.split() for line in
                  run('pvesm', 'status').decode().splitlines()[1:]) if len(fields) >= 3}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        log(f'storages of the restore not checked: {error}')
        return
    down = sorted(name for name in wanted if listed.get(name, 'active') != 'active')
    if down:
        raise ValueError(f"{translate('A storage the backup is restored to is not available on this node; nothing was changed:')} "
                         f"{', '.join(down)}")


# A volume this full is named before an update, and when a start fails.
NEARLY_FULL_PERCENT = 90
FULL_PERCENT = 95
_DF_LINE = re.compile(r'^(\S+)\s+.*?\s+[0-9.]+[KMGTPE]?\s+[0-9.]+[KMGTPE]?\s+[0-9.]+[KMGTPE]?\s+([0-9.]+)%?\s+(/.*)$')


def volume_usage(vmid):
    """The use of each volume of a container as `pct df` reports it: its key
    (rootfs, mp0...), its path in the container and the percentage used."""
    usage = []
    for line in run('pct', 'df', str(vmid)).decode().splitlines()[1:]:
        # A host directory may have spaces in its name; the sizes may not.
        match = _DF_LINE.match(line.strip())
        if match:
            usage.append((match.group(1), match.group(3), float(match.group(2))))
    return usage


def full_volumes(vmids, percent=FULL_PERCENT, describe=None):
    """The volumes of these containers used at `percent` or more, as text such
    as "/var/lib/postgresql of CT 311 (98%)"; a container that cannot be
    measured is left out."""
    found = []
    for vmid in vmids:
        try:
            usage = volume_usage(vmid)
        except Exception:  # noqa: BLE001 - a diagnosis never hides the failure it explains.
            continue
        name = describe(vmid) if describe else f'CT {vmid}'
        for _, path, used in usage:
            if used >= percent:
                found.append(f"{path} {translate('of')} {name} ({used:.0f}%)")
    return found


def space_note(vmids, describe=None):
    """What to add to a failed start when a volume is full: a full disk stops
    databases and applications that write while they start."""
    full = full_volumes(vmids, FULL_PERCENT, describe)
    if not full:
        return ''
    return f" {translate('A volume is full, which may be the cause:')} {', '.join(full)}."


def warn_nearly_full(vmids, describe=None):
    """Before an update: names the volumes that are nearly full. The update
    goes on; an application that grows its data while it starts, such as a
    database that migrates or rebuilds its indexes, may run out of space."""
    full = full_volumes(vmids, NEARLY_FULL_PERCENT, describe)
    if full:
        msg_warn(f"{translate('Nearly full volumes; the application may run out of space when it starts:')} {', '.join(full)}")
    return full


def prune_backups(root, vmid):
    """The backups of closed operations are removed once the container works
    with its new image; their journal and log stay."""
    base = instances.location(root, vmid).parent / 'transactions'
    for directory in base.iterdir():
        if directory.is_symlink() or not directory.is_dir():
            continue
        try:
            phase = json.loads((directory / 'transaction.json').read_text()).get('phase')
        except (OSError, ValueError):
            continue
        if phase not in ('committed', 'rolled-back'):
            continue
        work_backup.clear(directory)


def check_archive(archive):
    """Full integrity check of the image; its per-blob report goes to the log."""
    report = io.StringIO()
    try:
        with contextlib.redirect_stdout(report), contextlib.redirect_stderr(report):
            verify_archive(archive)
    except RuntimeError as exc:
        log(f'integrity check: {exc}')
        raise RuntimeError(translate('The image did not pass the integrity check')) from exc
    finally:
        log_output(report.getvalue())


def create_data_holder(vmid, storage, identity, directory, architecture='amd64'):
    """A stopped, networkless volume parking CT needs no application rootfs.

    Use a tiny plain rootfs archive, not the candidate OCI image. The holder is
    never started; its own disk is discarded only after parked volumes return.
    Keep the same identity marker and recovery journal protocol as before.
    """
    archive = Path(directory) / ('data-holder-%s.tar' % uuid.uuid4().hex)
    with archive.open('xb') as output:
        with tarfile.open(fileobj=output, mode='w', format=tarfile.USTAR_FORMAT) as tar:
            for name in ('etc', 'dev', 'proc', 'sys', 'tmp'):
                entry = tarfile.TarInfo(name)
                entry.type = tarfile.DIRTYPE
                entry.mode = 0o1777 if name == 'tmp' else 0o755
                tar.addfile(entry)
            # Match current PVE's user lookup requirements without unpacking
            # the application image into this stopped volume holder.
            for name, body in USER_DATABASES.items():
                entry = tarfile.TarInfo(name)
                entry.mode = 0o644
                entry.size = len(body)
                tar.addfile(entry, io.BytesIO(body))
    try:
        run('pct', 'create', str(vmid), str(archive), '--rootfs', f'{storage}:1',
            '--hostname', 'oci-data-holder', '--ostype', 'unmanaged', '--unprivileged', '1',
            '--arch', architecture, '--memory', '128', '--cores', '1', '--onboot', '0',
            '--description', 'proxmenux-transaction=' + identity)
    finally:
        archive.unlink(missing_ok=True)


def translated_differences(expected, current, keys=('vmid', 'installation_id', 'template', 'deployment')):
    """Where the translation of a member made for the plan and the one made
    just before replacing it differ: field paths only, never their values,
    which can hold passwords."""
    changed = []

    def walk(a, b, path):
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b), key=str):
                if key not in a or key not in b:
                    changed.append(f'{path}.{key}')
                else:
                    walk(a[key], b[key], f'{path}.{key}')
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for index, (x, y) in enumerate(zip(a, b)):
                walk(x, y, f'{path}[{index}]')
        elif a != b:
            changed.append(path)

    for key in keys:
        walk(expected.get(key), current.get(key), key)
    return changed


def apply(root, vmid, archive, operation, proposal=None, registry_digest=None, interrupt_after=None,
          backup_compression='zstd', acknowledge_external_data=False, coordinated=None, progress=None,
          keep_backup=None, force_archive=False, reference=None, acknowledge_snapshots=()):
    # A coordinated member is shown by its stack; progress prefixes the installer steps.
    # `reference` is the next release of an image that follows its versions.
    # `acknowledge_snapshots`: the snapshots of the container the user agreed to lose.
    show = not coordinated
    update = operation == 'update'
    if backup_compression not in ('zstd', 'gzip'):
        raise ValueError(translate('Unsupported backup compression'))
    if coordinated and backup_compression != 'zstd':
        raise ValueError(translate('Coordinated backups require zstd'))
    if show:
        msg_info(translate('Preparing the update...') if update else translate('Preparing the changes...'))
    record = instances.read(root, vmid)
    if update and not coordinated:
        # A coordinated update was checked once, before stopping the stack.
        instances.require_updates_allowed(root, record)
    import oci_stack_adapters
    adapter = oci_stack_adapters.flagged(coordinated) if coordinated else None
    if adapter:
        record = adapter['record'](record)
        expected = coordinated['effective_record']
        changed = translated_differences(expected, record)
        if changed:
            log('translated recipe changed: ' + ', '.join(changed))
            raise ValueError(f"{translate('The translated recipe changed during the preparation')} "
                             f"(CT {vmid}: {', '.join(changed[:6])}{', ...' if len(changed) > 6 else ''})")
        if 'stack' in expected:
            record['stack'] = copy.deepcopy(expected['stack'])
    candidate = candidate_contract(record, operation, proposal)
    if reference is not None:
        if operation != 'update':
            raise ValueError(translate('Unsupported operation'))
        with_image_reference(candidate['template'], reference)
    drop_backup_snapshot(vmid)
    before = run('pct', 'config', str(vmid))
    for contract in (record, candidate):
        with_root_disk_options(contract, before)
    if not coordinated:
        # A recreation follows the recipe of the catalog the way an update does.
        follow_catalog_volumes(candidate, record, before)
    # Its stack turned off the start at boot of the member while the members
    # are replaced: the checks compare the one of the record.
    held_by_stack = bool(coordinated and coordinated.get('start_at_boot_held'))
    cfg, actual, mac = preflight(record, candidate, with_recorded_start_at_boot(before, record) if held_by_stack
                                 else before, coordinated, snapshots=acknowledge_snapshots)
    description = original_description({'record': record, 'before_config': before.decode()})
    original_sources, desired_sources = freeze_host_sources(record, candidate, acknowledge_external_data,
                                                            runtime_settings.file_binds(before))
    original_gpu = gpu_devices.planned(record['deployment'])
    desired_gpu = gpu_devices.planned(candidate['deployment'])
    if coordinated:
        refuse_high_availability(vmid)
    archive = archive.resolve(strict=True)
    check_archive(archive)
    image = image_from_archive(str(archive))
    previous = record['observed']['image']
    if (operation == 'recreate' and not coordinated and instances.updates_blocked(record)
            and not same_image(image, previous)):
        raise ValueError(translate('Image updates are blocked for this application.'))
    if image['architecture'] != previous['architecture'] or image['os'] != 'linux':
        raise ValueError(translate('Incompatible image platform'))
    if not coordinated and operation == 'update' and image['manifest_digest'] == previous['manifest_digest']:
        msg_ok(translate('The image is already up to date; nothing was changed.'))
        return None
    carried = [] if coordinated else carried_rootfs_paths(record, candidate['deployment'],
                                                          template=candidate['template'])
    moved = [] if coordinated else rootfs_volume_paths(record, candidate['template'], candidate['deployment'])
    if moved:
        check_rootfs_volume_room(candidate['deployment'], fit_rootfs_volumes(vmid, candidate['deployment'], moved))
    required = {m['container_path'] for m in candidate['deployment'].get('mounts', [])}
    if unmounted_image_volumes(set(image['defaults'].get('Volumes') or {})
                               - transient_image_volumes(candidate['template']) - set(carried),
                               required, candidate['deployment'].get('environment'), image['defaults'].get('Env')):
        raise ValueError(translate('The new image requires additional persistent paths; use Modify'))
    was_running = run('pct', 'status', str(vmid)).strip() == b'status: running'
    # Whether the application stops when Proxmox asks it to, read while it
    # runs: the new container starts behind the init from its first second
    # when it needs it. A member is read by its stack before it is stopped.
    halt_found = halt_relay.probe(vmid) if was_running and not coordinated else None
    if coordinated and coordinated.get('halt_relay') is not None:
        halt_hint = coordinated['halt_relay']
    else:
        halt_hint = halt_relay.hint(before, halt_found, was_running and not coordinated)
    # The installer checks the new container with a copy of the template: what
    # was learned from the running installation is never saved in the record.
    runtime_template = copy.deepcopy(candidate['template'])
    probed = None
    if not coordinated:
        refuse_missing_start_file(vmid, archive, candidate, kept_settings(record, candidate, cfg).get('entrypoint'), record)
        for name in carry_image_secrets(vmid, candidate, before.decode()):
            log(f'image secret carried into the deployment: {name}')
            if show:
                msg_ok(f"{translate('Secret of the application kept for the new container:')} {name}")
        probed, runtime_check = operation_healthchecks(vmid, record, candidate, before, was_running)
        if runtime_check.get('type') != 'haos':
            runtime_template.setdefault('proxmox', {}).setdefault('installer_profile', {})[
                'startup_healthcheck'] = copy.deepcopy(runtime_check)
        msg_info(translate('Preparing the update...') if update else translate('Preparing the changes...'))
    checked = copy.deepcopy(candidate['deployment'])
    checked.setdefault('network', {})['mac_address'] = mac
    check_host_network(runtime_template, checked)
    # A member of a stack is backed up by its stack before it gets here. A fast
    # ZFS recovery restores clones, which take no room of their own.
    if not coordinated and not (not keep_backup and not force_archive and backup_compression == 'zstd'
                                and zfs_recovery.plan({vmid: record})):
        check_restore_room(vmid, before)
    directory = instances.location(root, vmid).parent / 'transactions' / uuid.uuid4().hex
    # Where the backup goes is settled, and checked for room, before anything
    # is stopped.
    # The content carried from the rootfs is written next to the backup.
    if not coordinated:
        carried = carried + [path for path in carried_volume_files(vmid, candidate, before.decode())
                             if path not in carried]
    carry_room = 0 if coordinated else rootfs_carry_room(vmid, record, candidate['deployment'], carried)
    work = directory if coordinated else work_backup.locate(directory, [vmid], record, vmid, carry_room)
    private_directory(directory)
    open_log(directory)
    if work != directory:
        work_backup.prepare(work)
        work_backup.remember(directory, work)
        if show:
            msg_info2(f"{translate('This backup does not fit on the system disk of the host; it is made on the storage:')} "
                      f"{record['deployment'].get(work_backup.KEY)}")
    journal = directory / 'transaction.json'
    runtime_deployment = copy.deepcopy(candidate['deployment'])
    runtime_deployment['network']['mac_address'] = mac
    runtime_deployment.update(onboot=False, start_after_create=not bool(coordinated),
                              transaction_reuse_mounts=[dict(m, container_path=p)
                                  for p, m in actual.items() if p in required and not m['volume'].startswith('/')])
    if halt_hint is not None:
        runtime_deployment['halt_relay'] = halt_hint
    previous_ids = previous_application_ids(record)
    if previous_ids is not None:
        runtime_deployment['transaction_application_ids'] = previous_ids
    state = {'schema_version': 1, 'id': directory.name, 'vmid': vmid, 'operation': operation,
             'record': record, 'candidate_contract': candidate, 'before_config': before.decode(),
             'retained_unused': unused_volumes(before),
             'original_description': description,
             'archive': str(archive), 'archive_sha256': filehash(archive),
             'registry_digest': registry_digest or image['manifest_digest'],
             'runtime_template': runtime_template, 'runtime_deployment': runtime_deployment,
             'backup_compression': backup_compression,
             'original_host_sources': original_sources, 'desired_host_sources': desired_sources,
             'external_data_acknowledged': acknowledge_external_data,
             'snapshots_acknowledged': sorted(acknowledge_snapshots or ()),
             'original_gpu_devices': original_gpu, 'desired_gpu_devices': desired_gpu,
             'was_running': was_running}
    if probed is not None:
        # The recovery checks the restored installation the way it answered.
        state['probed_healthcheck'] = probed
    state['kept_config'] = kept_settings(record, candidate, cfg)
    state['protected'] = cfg.get('protection') == '1'
    # Read before anything is stopped: a target that is offline stops it here.
    state['replication_jobs'] = [{key: value for key, value in job.items() if key != 'remove_job'}
                                 for job in replication_jobs(vmid) if not job.get('remove_job')]
    check_replication_targets(state['replication_jobs'])
    # The installer adds default tags. Preserve an explicit absence too, so
    # deleting all tags in Proxmox does not bring them back on the next update.
    state['kept_config']['tags'] = cfg.get('tags', '')
    if not coordinated and state['kept_config']:
        # Applied by the installer before the new container starts, so the
        # application has its LAN leg from the first second.
        state['runtime_deployment']['kept_proxmox_settings'] = state['kept_config']
    if coordinated:
        state['coordinated'] = coordinated
        state['preserved_stack_config'] = dict(state['kept_config'])
        if operation == 'update' and 'cpuunits' in cfg:
            state['preserved_stack_config']['cpuunits'] = cfg['cpuunits']
    if coordinated and 'import_image' in coordinated:
        state['import_image'] = coordinated['import_image']
        layer_paths.validate(archive, state['import_image'])
    else:
        # Build any import-only path adaptation while the old app still runs.
        state['import_image'] = layer_paths.prepare(archive, directory / 'pve-import-image.tar')
    checkpoint(journal, state, 'prepared')
    pending = copy.deepcopy(record)
    pending.update(status='updating', pending_transaction=str(journal), transaction_id=state['id'])
    instances.write(instances.location(root, vmid), pending)
    log(f'journal: {journal}')
    if show:
        _run['journal'] = journal
    host_mounts.verify_sources(original_sources)
    host_mounts.verify_sources(desired_sources)
    gpu_devices.verify(original_gpu)
    gpu_devices.verify(desired_gpu)
    if show:
        msg_ok(translate('Update prepared') if update else translate('Changes prepared'))
        msg_info(translate('Stopping the container...'))
    if stop(vmid, record['deployment'].get('shutdown_timeout_seconds', 60), halt_found) == 'drops' and not coordinated:
        state['runtime_deployment']['halt_relay'] = True
    if show:
        msg_ok(translate('Container stopped'))
        msg_info(translate('Creating a backup of the container...'))
    checkpoint(journal, state, 'backing-up')
    if coordinated:
        backup = coordinated['backup']
        if filehash(backup['archive']) != backup['sha256']:
            raise ValueError(translate('The coordinated backup was modified'))
        verify_recovery_archive(backup['archive'])
        state.update(backup=backup['archive'], backup_sha256=backup['sha256'])
    else:
        backup_dir = work / 'backup'
        private_directory(backup_dir)
        prepared_zfs = zfs_recovery.plan({vmid: record}) if not keep_backup and not force_archive and backup_compression == 'zstd' else None
        if prepared_zfs:
            import oci_carried_record
            oci_carried_record.carry_backup(root, vmid, record, before.decode())
            backup = zfs_recovery.create({vmid: record}, directory, prepared_zfs)[vmid]
        else:
            backup = verified_backup(vmid, backup_dir, backup_compression,
                                     translate('The backup could not be identified; the image is not replaced'), show)
        state.update(backup=str(backup), backup_sha256=filehash(backup))
    checkpoint(journal, state, 'backup-ready')
    if show:
        msg_ok(translate('Backup created'))
    remove_snapshots(vmid, record['installation_id'], journal, state, show)
    if show:
        msg_info(translate('Moving the data volumes aside...'))
    stage = instances.next_free(root, run)
    state['stage'] = stage
    state['runtime_deployment']['transaction_source_vmid'] = stage
    checkpoint(journal, state, 'creating-stage')
    create_data_holder(stage, record['deployment']['rootfs']['storage'], state['id'],
                       directory, previous['architecture'])
    if cfg.get('onboot') == '1' and not held_by_stack:
        # A host that restarts while the data is moved aside must not start
        # the container without it. The recovery gives the setting back, and
        # the new container takes the one of its record.
        state['start_at_boot_held'] = True
        instances.write(journal, state)
        owned(vmid, record['installation_id'])
        run('pct', 'set', str(vmid), '--onboot', '0')
    checkpoint(journal, state, 'parking-data')
    for mount in actual.values():
        owned(vmid, record['installation_id'])
        host_mounts.verify_sources(original_sources)
        if mount['volume'].startswith('/'):
            run('pct', 'set', str(vmid), '--delete', mount['key'])
        else:
            owned(stage, 'proxmenux-transaction=' + state['id'])
            run('pct', 'move-volume', str(vmid), mount['key'], '--target-vmid', str(stage), '--target-volume', mount['key'])
    move_retained_unused(state, to_stage=True)
    checkpoint(journal, state, 'data-parked')
    if show:
        msg_ok(translate('Data volumes protected'))
    if interrupt_after == 'data-parked':
        raise RuntimeError(translate('Lab interruption after protecting the data'))
    if carried:
        kept_paths = keep_rootfs_content(vmid, carried, work / 'rootfs-carry.tar')
        if kept_paths:
            state['runtime_deployment']['transaction_rootfs_carry'] = {
                'archive': str(work / 'rootfs-carry.tar'), 'paths': kept_paths}
            instances.write(journal, state)
            log(f'rootfs content kept for the new container: {", ".join(kept_paths)}')
            in_rootfs = [path for path in kept_paths if path not in moved]
            into_volume = [path for path in kept_paths if path in moved]
            if show and in_rootfs:
                msg_ok(f"{translate('Data of the rootfs kept for the new container:')} {', '.join(in_rootfs)}")
            if show and into_volume:
                msg_ok(f"{translate('Data of the rootfs moved into a new volume of the container:')} "
                       f"{', '.join(into_volume)}")
    if show:
        msg_info(translate('Installing the new image...') if update else translate('Recreating the container...'))
    current = owned(vmid, record['installation_id'])
    expected = b''.join(line for line in before.splitlines(keepends=True)
                        if not re.match(rb'(mp|unused)[0-9]+: ', line))
    if state.get('start_at_boot_held'):
        current, expected = without_start_at_boot(current), without_start_at_boot(expected)
    refuse_concurrent_change(vmid, current, expected)
    host_mounts.verify_sources(original_sources)
    gpu_devices.verify(original_gpu)
    gpu_devices.verify(desired_gpu)
    firewall = Path(f'/etc/pve/firewall/{vmid}.fw')
    state['firewall_config'] = firewall.read_text() if firewall.exists() else None
    detach_replication(vmid, state, show)
    checkpoint(journal, state, 'replacing-root')
    if state.get('protected'):
        run('pct', 'set', str(vmid), '--delete', 'protection')
    run('pct', 'destroy', str(vmid))
    state['container_removed'] = True
    checkpoint(journal, state, 'installing-candidate')
    if show:
        progress = translate('Installing the new image:') if update else translate('Recreating the container:')
    install_candidate(root, journal, state, progress)
    restore_description(vmid, state)
    restore_firewall(vmid, state)
    move_retained_unused(state, to_stage=False)
    if coordinated:
        apply_preserved_stack_config(vmid, state['preserved_stack_config'])
        check_runtime_mounts(run('pct', 'config', str(vmid)), candidate['deployment'])
        gpu_devices.check(run('pct', 'config', str(vmid)), candidate['deployment'])
        state['staged_config_sha256'] = sha(owned(vmid, record['installation_id']))
        checkpoint(journal, state, 'candidate-installed')
        return journal
    gpu_devices.validate_runtime(vmid, candidate['deployment'])
    state['candidate_host_sources'] = candidate_host_sources(journal, state)
    checkpoint(journal, state, 'candidate-installed')
    msg_ok(translate('New image installed') if update else translate('Container recreated'))
    if interrupt_after == 'candidate-installed':
        raise RuntimeError(translate('Lab interruption after installing the new container'))
    msg_info(translate('Saving the new configuration...'))
    check_runtime_mounts(run('pct', 'config', str(vmid)), candidate['deployment'])
    gpu_devices.check(run('pct', 'config', str(vmid)), candidate['deployment'])
    if not state['was_running']:
        stop(vmid, candidate['deployment'].get('shutdown_timeout_seconds', 60))
    run('pct', 'set', str(vmid), '--onboot', '1' if candidate['deployment']['onboot'] else '0')
    state['validated_config_sha256'] = sha(owned(vmid, record['installation_id']))
    checkpoint(journal, state, 'health-passed')
    commit(root, journal, state)
    report_replication(state)
    cleanup_error = None
    freed = 0
    try:
        delete_removed_volumes(state, candidate)
        release_stage(state)
        if keep_backup and state.get('backup'):
            import oci_keep_backup
            kept = oci_keep_backup.keep(state['backup'], keep_backup)
            if kept:
                msg_ok(f"{translate('Backup kept in')} {keep_backup}: {Path(kept).name}")
        prune_backups(root, vmid)
        for path, size in image_cache.prune(root, lock=False):
            log(f'removed unused image archive: {path}')
            freed += size
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        cleanup_error = exc
        log(f'cleanup: {exc}')
    msg_ok(translate('Update completed. Data kept.') if update
           else translate('Changes applied. Data kept.'))
    if freed:
        msg_ok(f"{translate('Unused images removed from the cache:')} {gib(freed)}")
    if cleanup_error is not None:
        msg_warn(f"{translate('The final cleanup did not complete:')} {cleanup_error}")
    return journal


def remove_empty_format_directories(rootfs, deployment):
    """Keep the recovery entrypoint, sharing the guarded format-dir cleanup."""
    from oci_managed_volumes import remove_empty_format_directories as clean
    return clean(rootfs, deployment)

def archived_volume_owners(archive, compression, deployment):
    """The owner and mode the backup kept for the root of each managed volume.

    vzdump stores those roots as directories of the container, with the IDs
    seen inside it; a restore formats each volume again and gives its root to
    the root of the container, so the archive is what still holds them."""
    wanted = {m['container_path'].strip('/'): m['container_path'] for m in deployment.get('mounts', [])
              if m.get('type') == 'managed-volume' and not m.get('idmap') and m.get('container_path')}
    if not archive or not wanted or zfs_recovery.is_fast(archive):
        return {}
    found = {}
    process = subprocess.Popen(['gzip' if compression == 'gzip' else 'zstd', '-dc', str(archive)],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        with process.stdout, tarfile.open(fileobj=process.stdout, mode='r|') as content:
            for member in content:
                target = wanted.get(member.name.removeprefix('./').strip('/'))
                if target and member.isdir() and target not in found:
                    found[target] = (member.uid, member.gid, stat.S_IMODE(member.mode))
                    if len(found) == len(wanted):
                        break
    except (tarfile.TarError, OSError) as error:
        log(f'volume owners not read from the backup: {error}')
        return {}
    finally:
        process.kill()
        process.wait()
    return found


def restore_volume_owners(rootfs, deployment, template, config, archived=None):
    """A restore formats the managed volumes again: Proxmox gives the root of
    each one to the root of the container and keeps the owner of everything
    inside. The roots the recipe prepares get back the owner and mode the
    installation gave them, and every root the backup recorded gets back the
    owner and mode it had then, so an application that does not run as root
    can still write there. Host directories, read-only volumes and volumes
    with their own ID mapping are left as they are."""
    preparations = ((template or {}).get('proxmox', {}).get('installer_profile', {})
                    .get('volume_preparations') or [])
    mounts = deployment.get('mounts', [])
    offset = 100000 if deployment.get('security', {}).get('unprivileged', True) is not False else 0
    root = Path(rootfs).resolve()
    application = None
    for item in preparations:
        target = item.get('container_path')
        strategy = item.get('owner_strategy')
        if not isinstance(target, str) or not target.startswith('/') \
                or strategy not in ('mapped-root', 'mapped-application-user'):
            continue
        volume = next((m for m in mounts if m.get('container_path') == target), None)
        if volume is None or volume.get('type') != 'managed-volume' or volume.get('idmap') \
                or volume.get('read_only'):
            continue
        if item.get('only_when_mount_type') not in (None, volume['type']):
            continue
        if strategy == 'mapped-root':
            uid, gid = 0, 0
        else:
            if application is None:
                application = mount_idmap.application_ids(deployment, template, config)
            uid, gid = application
        path = root / target.lstrip('/')
        if path.is_symlink() or not path.is_dir() or not path.resolve().is_relative_to(root):
            continue
        os.chown(path, uid + offset, gid + offset, follow_symlinks=False)
        mode = str(item.get('mode') or '')
        if re.fullmatch(r'[0-7]{3,4}', mode):
            os.chmod(path, int(mode, 8))
    # What the backup recorded is how the volume was before the operation.
    for target, (uid, gid, mode) in (archived or {}).items():
        volume = next((m for m in mounts if m.get('container_path') == target), None)
        if volume is None or volume.get('type') != 'managed-volume' or volume.get('idmap') \
                or volume.get('read_only') or (offset and not (0 <= uid < 65536 and 0 <= gid < 65536)):
            continue
        path = root / target.lstrip('/')
        if path.is_symlink() or not path.is_dir() or not path.resolve().is_relative_to(root):
            continue
        os.chown(path, uid + offset, gid + offset, follow_symlinks=False)
        os.chmod(path, mode)


def cleanup_restored_format_dirs(vmid, deployment, installation_id, template=None, archive=None,
                                 compression='zstd'):
    config = owned(vmid, installation_id)
    # A volume left out of backups is the original one again: its root keeps its owner.
    deployment = dict(deployment, mounts=[m for m in deployment.get('mounts', [])
                                          if m.get('type') != 'managed-volume' or m.get('backup') is not False])
    archived = archived_volume_owners(archive, compression, deployment)
    # The clones of a fast ZFS recovery are the volumes as they were, owners
    # included: the recipe is not applied over them.
    cloned = bool(archive) and zfs_recovery.is_fast(archive)
    run('pct', 'mount', str(vmid))
    try:
        rootfs = Path('/var/lib/lxc') / str(vmid) / 'rootfs'
        remove_empty_format_directories(rootfs, deployment)
        if not cloned and (template is not None or archived):
            restore_volume_owners(rootfs, deployment, template, config, archived)
    finally:
        oci_mount_lock.release(vmid, run)


def restored_record(state, config):
    """The record of the restored installation as the container is now. Changed
    in Proxmox after the restore (disks moved, variables rewritten by an
    upgrade), it takes what OCI Manage would adopt; what Manage would refuse
    still stops the recovery, and says why."""
    record = restored_storages(state['record'], config, state.get('before_config'))
    if sha(config) == state['restore_config_sha256']:
        return record
    import oci_instance_reconcile as reconcile
    refused = translate('The configuration changed after the backup was restored; the recovery is not confirmed')
    if state.get('coordinated'):
        raise ValueError(refused)
    try:
        proposal = reconcile.propose(record, config)
    except ValueError as error:
        raise ValueError(f'{refused}: {error}') from None
    if proposal is None:
        return record
    msg_ok(translate('Changes made in Proxmox kept in the application record'))
    for line in proposal['details']:
        msg_info2(line)
        log(f'adopted from Proxmox: {line}')
    return proposal['candidate']


def start_failure(error):
    """A failed start, with the last message Proxmox gave about it."""
    output = getattr(error, 'stderr', None) or b''
    lines = [screen_text(line).strip() for line in output.decode(errors='replace').split('\n')]
    lines = [line for line in lines if line]
    return f'{error}: {lines[-1][:300]}' if lines else str(error)


def start_restored(vmid):
    """Start a container restored as it was. One whose verified configuration
    still does not start is reported, as an application that does not answer
    is: nothing is left to restore, and an operation left pending would only
    block it. False when it did not start."""
    try:
        run('pct', 'start', str(vmid))
    except RuntimeError as error:
        reason = start_failure(error)
        log(f'restored container does not start: {reason}')
        msg_warn(f"{translate('The previous installation was restored as it was, but the container does not start:')} "
                 f"{reason}")
        return False
    return True


def complete_recovery(root, journal, state):
    vmid = state['vmid']
    show = not state.get('coordinated')
    if show:
        msg_info(translate('Checking the restored installation...'))
    host_mounts.verify_sources(host_mounts.original_sources(state))
    gpu_devices.verify(state.get('original_gpu_devices', {}), state['record'])
    config = owned(vmid, state['record']['installation_id'])
    record = restored_record(state, config)
    cleanup_restored_format_dirs(vmid, record['deployment'], record['installation_id'],
                                 record.get('template'), state.get('backup'),
                                 state.get('backup_compression', 'zstd'))
    runtime_settings.restore(record['deployment'], vmid)
    runtime_settings.restore_seccomp(config, record['deployment'], vmid)
    public_routes.restore(record['deployment'], vmid, record['installation_id'])
    # The udev rule lives on the host: it goes back to the USB devices of the
    # restored installation, whatever the failed one had written.
    usb_passthrough.write_rules(vmid, record['deployment'], record['installation_id'])
    restored_ids = runtime_settings.recovery_ids(state)
    check_runtime_mounts(config, record['deployment'], *restored_ids)
    gpu_devices.check(config, record['deployment'], *restored_ids, rebuilt=False,
                      recorded=record['observed'].get('config'))
    if show:
        msg_ok(translate('Restored installation checked'))
    started = True
    if not state.get('coordinated') and run('pct', 'status', str(vmid)).strip() == b'status: stopped':
        msg_info(translate('Starting the container...'))
        started = start_restored(vmid)
        if started:
            msg_ok(translate('Container started'))
    if not state.get('coordinated') and started:
        msg_info(translate('Waiting for the application to respond...'))
        try:
            # The way the installation answered before the operation, when it
            # was asked then.
            url = healthcheck(vmid, record['template'], check=state.get('probed_healthcheck'))
        except ValueError as error:
            # The verified backup brought the installation back as it was
            # before the operation, with its disks in place: nothing is left
            # to restore, and a recovery left pending would only block it.
            log(f'restored application not responding: {error}')
            msg_warn(f"{translate('The previous installation was restored as it was, but the application does not respond:')} "
                     f"{error}")
        else:
            gpu_devices.validate_runtime(vmid, record['deployment'], rebuilt=False)
            msg_ok(f"{translate('Application responding:')} {url}" if url
                   else translate('Container running steadily'))
    if not state['was_running']:
        stop(vmid, record['deployment'].get('shutdown_timeout_seconds', 60))
    restored = copy.deepcopy(record)
    restored['observed'] = instances.observe(vmid, restored['installation_id'],
        restored['observed']['archive_path'], restored['observed']['resolved_registry_digest'],
        restored['observed']['image'])
    host_mounts.verify_sources(host_mounts.original_sources(state))
    host_mounts.verify_observation(host_mounts.original_sources(state), restored['observed'])
    host_mounts.keep_recorded(record['observed'], restored['observed'])
    gpu_devices.verify_observation(state.get('original_gpu_devices', {}), restored['observed'], record)
    restored['recovered_transaction'] = state['id']
    instances.write(instances.location(root, vmid), restored)
    checkpoint(journal, state, 'rolled-back')
    report_replication(state)
    if show:
        # A member of a stack is released when the whole stack is back.
        if discard_stage(state):
            message = translate('Recovery completed. The disks of the failed attempt were removed; the backup is kept.')
            if zfs_recovery.is_fast(state.get('backup', '')):
                message = translate('Previous installation restored')
            release_local_recovery(journal.parent)
            msg_ok(message)
        else:
            msg_ok(translate('Recovery completed; the backup is kept.'))
            if state.get('stage'):
                msg_warn(f"{translate('The disks of the failed attempt could not be removed and stay in the temporary container:')} "
                         f"CT {state['stage']}")
        if state.get('original_host_sources') or state.get('desired_host_sources'):
            msg_info2(translate('Shared host files are kept as they are; the backup does not restore their content.'))
        if unbacked_paths(state):
            msg_info2(translate('Volumes left out of backups keep their current content; the backup does not restore them.'))


def check_recovery_runtime(config, state):
    """Validate owned route assets before excluding their include from GPU/sysctl checks."""
    error = None
    for key in ('record', 'candidate_contract'):
        saved = state.get(key) or {}
        try:
            public_routes.check(config, saved.get('deployment', {}), state['vmid'],
                                state['record']['installation_id'])
            break
        except public_routes.RouteError as failure:
            error = failure
    else:
        raise error
    gpu_devices.check_recovery_entries(without_public_routes(config, state['vmid']), state)


def release_stale_marker(root, vmid, journal):
    """Free a record whose pending operation can no longer be recovered: its
    journal is missing, unreadable or already finished. Only when the
    container is exactly as the record describes it; otherwise the normal
    recovery runs and explains what is wrong. Returns whether it released."""
    record = instances.read(root, vmid)
    if record.get('pending_transaction') != str(journal):
        return False
    try:
        state = json.loads(Path(journal).read_text())
    except (OSError, ValueError):
        state = None
    if isinstance(state, dict):
        if state.get('coordinated') or state.get('kind') == 'native-modify':
            return False
        if state.get('phase') not in TERMINAL and record.get('last_transaction') != state.get('id'):
            return False
    config = run('pct', 'config', str(vmid))
    if not instances.same_config_except_notes(record, config):
        return False
    released = copy.deepcopy(record)
    released.pop('pending_transaction', None)
    released.pop('transaction_id', None)
    released['status'] = 'installed'
    instances.write(instances.location(root, vmid), released)
    log(f'released the stale marker of {journal}')
    msg_ok(translate('The interrupted operation had already ended; the container was not changed and can be updated again.'))
    return True


def restore_size(value):
    """A size of a Proxmox volume line (8G, 1536M...) in GiB as `pct restore`
    takes it: whole MiB, as a fraction of a GiB when needed. None without one."""
    size = disk_size_gb(value)
    return None if size is None else format(decimal.Decimal(size), 'f')


def restore_volumes(before_config):
    """The disks of a restore from vzdump, each on the storage it had before
    the operation, with its size and options. Given only a storage, Proxmox
    creates every disk on that one. Empty when the configuration does not say
    where each disk was: the restore then takes the storage of the root disk."""
    args = []
    cfg = parse_config((before_config or '').split('\n[', 1)[0].encode())
    for key, value in cfg.items():
        if key != 'rootfs' and not re.fullmatch(r'mp[0-9]+', key):
            continue
        volume, *options = value.split(',')
        if volume.startswith('/') and key != 'rootfs':
            args += ['--' + key, value]
            continue
        fields = dict(option.split('=', 1) for option in options if '=' in option)
        size = restore_size(fields.get('size'))
        if not re.fullmatch(r'[A-Za-z0-9_.-]+:\S+', volume) or size is None:
            return []
        args += ['--' + key, ','.join([f"{volume.split(':', 1)[0]}:{size}",
                                       *(option for option in options if not option.startswith('size='))])]
    return args if '--rootfs' in args else []


def restored_storages(record, config, before_config):
    """The record with the storages its disks have after a restore, when they
    are those the container had before the operation and the record names
    others."""
    def storage(volume):
        return volume.split(':', 1)[0] if ':' in volume and not volume.startswith('/') else None
    previous = (before_config or '').encode()
    result = copy.deepcopy(record)
    deployment = result['deployment']
    current = storage(parse_config(config).get('rootfs', '').split(',', 1)[0])
    if ('rootfs' in deployment and current and current != deployment['rootfs'].get('storage')
            and current == storage(parse_config(previous).get('rootfs', '').split(',', 1)[0])):
        deployment['rootfs']['storage'] = current
    restored, before = mounts(config), mounts(previous)
    for mount in deployment.get('mounts', []):
        now, then = restored.get(mount['container_path']), before.get(mount['container_path'])
        if mount.get('type') == 'managed-volume' and now and then:
            current = storage(now['volume'])
            if current and current == storage(then['volume']) and current != mount.get('source'):
                mount['source'] = current
    if result == record:
        return record
    log('storages of the restored disks kept as they were before the operation')
    return result


def check_rollback_mounts(current, state, held):
    check_recovery_runtime(current, state)
    retained = unused_volumes(current)
    if retained.keys() - state.get('retained_unused', {}).keys():
        raise ValueError(translate('There are extra disks or bind mounts outside the journal; the rootfs is not replaced'))
    known_binds = {(m['source'], m['container_path'])
                   for plan in (state['record']['deployment'], state['candidate_contract']['deployment'])
                   for m in plan.get('mounts', []) if m['type'] == 'host-bind'}
    attached = mounts(current)
    if any(m['volume'].startswith('/') and (m['volume'], target) not in known_binds
           for target, m in attached.items()):
        raise ValueError(translate('A host mount is not part of the journal; recovery blocked'))
    if held is None and any(not m['volume'].startswith('/') for m in attached.values()):
        raise ValueError(translate('There is no temporary container of this operation to keep the current disks'))


def recovery_restore(state, vmid, current):
    """The archive and the arguments of the `pct restore` of a recovery,
    worked out and, when there is a container to move its disks from, checked
    before it is changed: a refusal that can be foreseen stops the recovery
    with nothing moved."""
    backup = state['backup']
    storage = state['record']['deployment']['rootfs']['storage']
    if current is not None and main_settings(current).get('protection') == '1':
        raise ValueError(translate('The container is protected in Proxmox and the backup cannot be restored over it; '
                                   'nothing was changed. Remove its protection and recover again.'))
    if zfs_recovery.is_fast(backup):
        # The clones of a fast ZFS recovery take no room of their own, and
        # are made only once the storages they go to are checked.
        if current is not None:
            data = zfs_recovery.verify(backup)
            listed = [arg for key, value in parse_config(data['config'].encode()).items()
                      if re.fullmatch(r'mp[0-9]+', key) for arg in ('--' + key, value)]
            listed += [arg for volume in data['volumes'] for arg in ('--' + volume['key'], volume['storage'] + ':')]
            check_restore_storages(restore_storages(storage, listed))
        return zfs_recovery.restore(backup, vmid)
    # Each disk goes back to the storage it had.
    args = restore_volumes(state.get('before_config'))
    if current is not None:
        check_restore_storages(restore_storages(storage, args))
        check_recovery_room(vmid, state, current, storage, args)
    return backup, args


def restore_settings(config):
    """What a `pct restore` always replaces when it writes the container:
    its root disk and the disks attached to it. Other settings the user or
    Proxmox change meanwhile do not count."""
    settings = {key: value for key, value in main_settings(config).items()
                if key == 'rootfs' or re.fullmatch(r'(mp|unused)[0-9]+', key)}
    return sha(json.dumps(settings, sort_keys=True).encode())


def note_recovery_move(journal, state, move):
    """Saved before the step it describes, so that a restore that fails can
    give the container back what the recovery moved away."""
    state.setdefault('recovery_moves', {'moves': []})['moves'].append(move)
    instances.write(journal, state)


def forget_replaced_moves(journal, state, current_path):
    """The moves of an earlier run of this recovery that it did not give
    back. Once a restore replaced the container, or it is gone, they no
    longer describe it: the disks stay in the temporary container."""
    pending = state.get('recovery_moves')
    if not pending:
        return
    if current_path.exists():
        config = owned(state['vmid'], state['record']['installation_id'])
        if (pending.get('giving_back') or pending.get('stripped') is None
                or pending['stripped'] == restore_settings(config)):
            return
    log('the moves of an earlier recovery no longer describe the container; its disks stay in the temporary container')
    state.pop('recovery_moves')
    instances.write(journal, state)


def mount_target(value):
    return dict(option.split('=', 1) for option in value.split(',')[1:] if '=' in option).get('mp')


def give_back_move(vmid, stage, guest, holder, move):
    """Undo one step of a recovery. Where the disk is now decides what is
    left to do, so a run that was interrupted is repeated safely."""
    key = move['key']
    lost = ValueError(f"{translate('A disk or mount point moved aside by the recovery is not where it was left; it is not moved:')} "
                      f"{key}")
    present = parse_config(owned(vmid, guest))
    if move['kind'] == 'unused':
        if key not in unused_volumes(owned(vmid, guest)):
            if key not in unused_volumes(owned(stage, holder)):
                raise lost
            run('pct', 'move-volume', str(stage), key, '--target-vmid', str(vmid), '--target-volume', key)
        return
    if move['kind'] == 'bind':
        if key not in present:
            run('pct', 'set', str(vmid), '--' + key, move['value'])
        elif present[key] != move['value']:
            raise lost
        return
    if key not in present:
        parked = parse_config(owned(stage, holder)).get(move['stage_key'])
        if parked is None or mount_target(parked) != move['parked_at']:
            raise lost
        run('pct', 'move-volume', str(stage), move['stage_key'], '--target-vmid', str(vmid), '--target-volume', key)
        present = parse_config(owned(vmid, guest))
    if mount_target(present[key]) not in (move['parked_at'], mount_target(move['value'])):
        raise lost
    volume, _, options = present[key].partition(',')
    original = move['value'].split(',', 1)[1]
    if options != original:
        run('pct', 'set', str(vmid), '--' + key, f'{volume},{original}')


def container_stopped(vmid):
    try:
        return run('pct', 'status', str(vmid)).strip() == b'status: stopped'
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False


def give_back_recovery_moves(journal, state):
    """After a restore that failed without writing the container: give it
    back, in reverse order, the disks and host mounts the recovery moved away,
    with their keys and options, so that it is again as the recovery found
    it. The journal stays pending and the recovery can run again. Returns
    whether it gave them back."""
    pending = state.get('recovery_moves')
    if not pending or not pending.get('moves'):
        return False
    vmid = state['vmid']
    guest, holder = state['record']['installation_id'], 'proxmenux-transaction=' + state['id']
    if not Path(f'/etc/pve/lxc/{vmid}.conf').exists():
        return False
    config = owned(vmid, guest)
    if not (pending.get('giving_back') or pending.get('stripped') is None
            or pending['stripped'] == restore_settings(config)):
        log('the restore changed the container; its disks stay in the temporary container')
        return False
    # A refused restore can leave its lock on the container it did not write.
    lock = main_settings(config).get('lock') and release_stale_lock(vmid, {'recovering', 'restoring-backup'}, guest)
    if lock:
        log(f'the container is locked ({lock}); its disks stay in the temporary container')
        return False
    pending['giving_back'] = True
    instances.write(journal, state)
    for move in reversed(pending['moves']):
        give_back_move(vmid, state.get('stage'), guest, holder, move)
    state.pop('recovery_moves')
    instances.write(journal, state)
    log('the disks and mounts moved aside by the recovery were given back to the container')
    return True


def recover(root, journal):
    state = json.loads(journal.read_text())
    if state.get('kind') == 'native-modify':
        import oci_native_modify
        return oci_native_modify.recover(root, journal)
    vmid = state['vmid']
    show = not state.get('coordinated')
    if show:
        msg_info(translate('Checking the interrupted operation...'))
    record = instances.read(root, vmid)
    if state['phase'] in TERMINAL or record.get('last_transaction') == state['id']:
        raise ValueError(translate('The operation already finished; it is not restored automatically'))
    if (record.get('transaction_id') != state['id'] or record.get('pending_transaction') != str(journal)
            or record['installation_id'] != state['record']['installation_id']):
        raise ValueError(translate('The record does not belong to this operation'))
    host_mounts.verify_sources(host_mounts.original_sources(state))
    gpu_devices.verify(state.get('original_gpu_devices', {}), state['record'])
    current_path = Path(f'/etc/pve/lxc/{vmid}.conf')
    resources = json.loads(run('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))
    if not isinstance(resources, list):
        raise ValueError(translate('Incomplete Proxmox inventory; recovery blocked'))
    for resource in resources:
        if not isinstance(resource, dict) or resource.get('type') not in ('lxc', 'qemu') or not isinstance(resource.get('vmid'), int):
            raise ValueError(translate('Unexpected Proxmox inventory; recovery blocked'))
        if resource['vmid'] == vmid and (resource['type'] != 'lxc' or not current_path.exists()
                or resource.get('node') != socket.gethostname().split('.', 1)[0]):
            raise ValueError(translate('The VMID was reused or the container is on another node; it is not overwritten'))
    # A step killed with a power loss leaves its Proxmox lock, or the
    # container it was creating, behind.
    steps = {state['phase'], *state.get('interrupted_phases', [])}
    if current_path.exists() and dead_locks(steps):
        discard_dead_creation(vmid, dead_locks(steps))
    if current_path.exists():
        owned(vmid, record['installation_id'])
        # A room check killed while `pct df` held the container leaves its lock.
        measured = {'measuring-recovery'} if state.get('measuring_recovery') else set()
        release_stale_lock(vmid, steps | measured, record['installation_id'])
    stage = state.get('stage')
    if stage and Path(f'/etc/pve/lxc/{stage}.conf').exists():
        if not (steps & STAGE_CREATING_STEPS and discard_dead_creation(stage)):
            release_stale_lock(stage, steps, 'proxmenux-transaction=' + state['id'])
    backup = state.get('backup')
    # A failure before the container was changed (while backing it up or
    # creating the temporary container) leaves it exactly as it was.
    # Coordinated recovery also restores unchanged members: an application
    # migration may have changed their data without changing their config.
    current = run('pct', 'config', str(vmid)) if not state.get('coordinated') and current_path.exists() else None
    untouched = current is not None and as_found(state, current)
    if not backup or untouched:
        if not untouched:
            message = translate('There is no verified backup; a modified container is not touched')
            changed = config_differences(state['before_config'], current) if current is not None else []
            raise ValueError(message + (f" ({', '.join(changed)})" if changed else ''))
        release_stage(state)
        if not state.get('coordinated'):
            release_local_recovery(journal.parent)
        restore_start_at_boot(vmid, state)
        if state['was_running'] and run('pct', 'status', str(vmid)).strip() == b'status: stopped':
            start_restored(vmid)
        instances.write(instances.location(root, vmid), state['record'])
        checkpoint(journal, state, 'rolled-back')
        report_replication(state)
        if show:
            msg_ok(translate('Recovery completed. The container had not been modified yet.'))
            if state.get('snapshots_removed'):
                msg_warn(f"{translate('These snapshots were removed in Proxmox, as agreed, before the operation stopped:')} "
                         f"{', '.join(state['snapshots_removed'])}")
        return
    if not Path(backup).is_file():
        raise ValueError(f"{translate('The backup of this operation cannot be read. If it is on another storage, make it available and recover the operation again:')} {backup}")
    if filehash(backup) != state['backup_sha256']:
        raise ValueError(translate('The backup was altered; recovery blocked'))
    verify_recovery_archive(backup, state.get('backup_compression', 'zstd'))
    if show:
        msg_ok(translate('Backup of the previous installation verified'))
    if state['phase'] == 'checking-recovery' and state.get('restore_config_sha256'):
        complete_recovery(root, journal, state)
        return
    stage = state.get('stage')
    held = owned(stage, 'proxmenux-transaction=' + state['id']) if (
        stage and Path(f'/etc/pve/lxc/{stage}.conf').exists()) else None
    # Detached disks are not in the backup, even if the candidate is absent.
    if held is None and state.get('retained_unused'):
        raise ValueError(translate('There is no temporary container of this operation to keep the current disks'))
    forget_replaced_moves(journal, state, current_path)
    try:
        current = None
        if current_path.exists():
            current = owned(vmid, record['installation_id'])
            if not state.get('coordinated'):
                refuse_restore_over_snapshots(vmid, current, state)
            check_rollback_mounts(current, state, held)
            if show:
                # A stack member is never refused halfway through its stack.
                refuse_high_availability(vmid)
        if current is not None:
            state['measuring_recovery'] = True
            instances.write(journal, state)
        # Only a run that ends, refused or not, clears it: a killed one keeps it.
        try:
            restore_archive, restore_args = recovery_restore(state, vmid, current)
        except Exception:
            if state.pop('measuring_recovery', None):
                instances.write(journal, state)
            raise
        if state.pop('measuring_recovery', None):
            instances.write(journal, state)
        if show:
            msg_info(translate('Restoring the previous backup...'))
        if held is not None:
            stop(stage)
        if state.get('recovery_moves'):
            # Moves an earlier run left: they and the new ones describe the container from here on.
            state['recovery_moves'].update(giving_back=False, stripped=None)
        checkpoint(journal, state, 'recovering')
        if current_path.exists():
            deployment = state.get('candidate_contract', {}).get('deployment', state['record']['deployment'])
            stop(vmid, deployment.get('shutdown_timeout_seconds', 60))
            current = owned(vmid, record['installation_id'])
            if held is not None:
                held = owned(stage, 'proxmenux-transaction=' + state['id'])
            check_rollback_mounts(current, state, held)
            for key in sorted(set(state.get('retained_unused', {})) & unused_volumes(current).keys()):
                note_recovery_move(journal, state, {'kind': 'unused', 'key': key})
            move_retained_unused(state, to_stage=True)
            used = {m['key'] for m in mounts(held or b'').values()}
            unbacked = unbacked_paths(state) - set(mounts(held or b''))
            for target, mount in mounts(current).items():
                if mount['volume'].startswith('/'):
                    note_recovery_move(journal, state, {'kind': 'bind', 'key': mount['key'], 'value': mount['value']})
                    run('pct', 'set', str(vmid), '--delete', mount['key'])
                    continue
                index = next(i for i in range(256) if f'mp{i}' not in used)
                key = f'mp{index}'
                owned(stage, 'proxmenux-transaction=' + state['id'])
                if target in unbacked:
                    # Left out of the backup: the temporary container keeps this
                    # volume at its path until the restored container takes it back.
                    note_recovery_move(journal, state, {'kind': 'volume', 'key': mount['key'], 'value': mount['value'],
                                                        'stage_key': key, 'parked_at': target})
                    run('pct', 'move-volume', str(vmid), mount['key'], '--target-vmid', str(stage), '--target-volume', key)
                    unbacked.discard(target)
                    used.add(key)
                    continue
                # Unique inert targets make repeated recovery safe even when both the
                # failed candidate and a restored backup contain the same app paths.
                retained_target = '/transaction-retained/' + uuid.uuid4().hex
                note_recovery_move(journal, state, {'kind': 'volume', 'key': mount['key'], 'value': mount['value'],
                                                    'stage_key': key, 'parked_at': retained_target})
                run('pct', 'set', str(vmid), '--' + mount['key'],
                    f"{mount['volume']},mp={retained_target},backup=1")
                run('pct', 'move-volume', str(vmid), mount['key'], '--target-vmid', str(stage), '--target-volume', key)
                used.add(key)
        checkpoint(journal, state, 'restoring-backup')
        host_mounts.verify_sources(host_mounts.original_sources(state))
        if current_path.exists():
            # The journal and the backup were verified above, and the container
            # still belongs to the installation being recovered.
            stripped = owned(vmid, record['installation_id'])
            restore_args = [*restore_args, *guest_identity_override(stripped)]
            if state.get('recovery_moves'):
                state['recovery_moves']['stripped'] = restore_settings(stripped)
                instances.write(journal, state)
        run('pct', 'restore', str(vmid), str(restore_archive), '--force', '1', '--storage',
            state['record']['deployment']['rootfs']['storage'], *restore_args)
    except Exception:
        given_back, failure = False, None
        try:
            given_back = give_back_recovery_moves(journal, state)
        except (OSError, ValueError, KeyError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
            log(f'the moves of the recovery were not given back: {error}')
            failure = f' ({error})'
        if show and given_back:
            msg_warn(translate('The backup could not be restored. The container got back its disks and mounts as '
                               'they were before the recovery; the recovery can be run again.'))
            if container_stopped(vmid):
                msg_warn(translate('The container is stopped; start it from Proxmox or recover again.'))
        elif show and (state.get('recovery_moves') or {}).get('moves'):
            msg_warn(f"{translate('The disks could not be given back to the container and stay in the temporary container:')} "
                     f"CT {stage}{failure or ''}")
        raise
    state.pop('recovery_moves', None)
    instances.write(journal, state)
    move_retained_unused(state, to_stage=False)
    return_unbacked(state)
    state['restore_config_sha256'] = sha(owned(vmid, state['record']['installation_id']))
    checkpoint(journal, state, 'checking-recovery')
    if show:
        msg_ok(translate('Previous installation restored'))
    complete_recovery(root, journal, state)


def phase_label(phase):
    labels = {
        'prepared': translate('Prepared; the container was not modified yet'),
        'backing-up': translate('Creating the backup'),
        'backup-ready': translate('Backup created'),
        'removing-snapshots': translate('Removing the snapshots the user agreed to lose'),
        'creating-stage': translate('Creating the temporary data container'),
        'parking-data': translate('Moving the data volumes aside'),
        'data-parked': translate('Data volumes protected'),
        'replacing-root': translate('Removing the previous container'),
        'installing-candidate': translate('Installing the new image'),
        'candidate-installed': translate('New image installed, not verified yet'),
        'health-passed': translate('New image verified, not saved yet'),
        'committing': translate('Saving the new configuration'),
        'committed': translate('Completed'),
        'recovering': translate('Recovering the previous installation'),
        'restoring-backup': translate('Restoring the backup'),
        'checking-recovery': translate('Checking the restored installation'),
        'rolled-back': translate('Previous installation restored'),
    }
    return f'{labels[phase]} ({phase})' if phase in labels else str(phase)


def show_status(path, state):
    operations = {'update': translate('Update'), 'recreate': translate('Modify')}
    msg_info2(f"{translate('Interrupted operation:')} {operations.get(state.get('operation'), state.get('operation'))} (CT {state['vmid']})")
    msg_info2(f"{translate('Stopped at:')} {phase_label(state.get('phase'))}")
    if state.get('stage'):
        msg_info2(f"{translate('Temporary data container:')} CT {state['stage']}")
    if state.get('backup'):
        msg_info2(f"{translate('Backup:')} {state['backup']}")
    log_path = path.parent / 'transaction.log'
    msg_info2(f"{translate('Transaction log:')} {log_path if log_path.exists() else path.parent}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=instances.ROOT)
    parser.add_argument('action', choices=['apply', 'status', 'recover', 'commit', 'authorize-candidate', 'pin-host-source'])
    parser.add_argument('vmid', type=int)
    parser.add_argument('--operation', choices=['update', 'recreate'], default='update')
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--proposal', type=Path)
    parser.add_argument('--registry-digest')
    parser.add_argument('--journal', type=Path)
    parser.add_argument('--template', type=Path)
    parser.add_argument('--deployment', type=Path)
    parser.add_argument('--source')
    parser.add_argument('--acknowledge-external-data', action='store_true')
    parser.add_argument('--acknowledge-snapshots', action='append', default=[], metavar='VMID:NAME,...')
    parser.add_argument('--interrupt-after', choices=['data-parked', 'candidate-installed'])
    parser.add_argument('--backup-compression', choices=['zstd', 'gzip'], default='zstd')
    parser.add_argument('--recovery-backend', choices=['backup', 'auto'])
    args = parser.parse_args()
    if args.recovery_backend:
        os.environ['PROXMENUX_OCI_RECOVERY'] = args.recovery_backend
    if os.geteuid() != 0:
        parser.error(translate('Root privileges are required'))
    # The shared installer reads the output of these two actions: their messages go to stderr.
    output = sys.stderr if args.action in ('authorize-candidate', 'pin-host-source') else sys.stdout
    try:
        if args.action == 'authorize-candidate':
            print(authorize(args.root, args.vmid, args.journal, args.template, args.deployment))
            return 0
        if args.action == 'pin-host-source':
            pin_host_source(args.root, args.vmid, args.journal, args.source)
            return 0
        with native_reads.session(log=log), instances.locked(args.root, timeout=instances.OPERATION_WAIT):
            if args.action == 'apply':
                if args.archive is None:
                    raise ValueError(translate('apply requires the OCI archive of the resolved image'))
                proposal = json.loads(args.proposal.read_text()) if args.proposal else None
                apply(args.root, args.vmid, args.archive, args.operation, proposal,
                      args.registry_digest, args.interrupt_after, args.backup_compression,
                      args.acknowledge_external_data,
                      acknowledge_snapshots=acknowledged_snapshots(args.acknowledge_snapshots).get(args.vmid, ()))
            else:
                import oci_operation_notice
                with (contextlib.nullcontext() if args.action == 'status'
                      else oci_operation_notice.resumed([args.vmid])):
                    path = args.journal or Path(instances.read(args.root, args.vmid)['pending_transaction'])
                    if args.action == 'recover' and release_stale_marker(args.root, args.vmid, path):
                        return 0
                    state = json.loads(path.read_text())
                    if state['vmid'] != args.vmid:
                        raise ValueError(translate('The journal belongs to another VMID'))
                    if args.action == 'status':
                        show_status(path, state)
                    elif args.action == 'recover':
                        if state.get('coordinated'):
                            raise ValueError(translate('This container belongs to a stack; recover the whole stack'))
                        open_log(path.parent)
                        _run['journal'] = path
                        recover(args.root, path)
                    else:
                        if state.get('coordinated'):
                            raise ValueError(translate('This container belongs to a stack; publish the whole stack'))
                        commit(args.root, path, state)
        return 0
    except BlockingIOError:
        with contextlib.redirect_stdout(output):
            msg_error(translate('Another OCI operation is using the registry. This operation was not started.'))
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        with contextlib.redirect_stdout(output):
            report_error(error, f'oci-{args.action}-{args.vmid}')
            journal = pending_journal()
            if journal and (args.action == 'recover' or not recover_untouched(args.root, journal)):
                recovery_hint(after_recovery=args.action == 'recover')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
