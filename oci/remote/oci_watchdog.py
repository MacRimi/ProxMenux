#!/usr/bin/env python3
"""Start again an OCI application that stopped on its own.

Proxmox has no restart policy: when the process of an application container
ends, the container stays stopped. This service watches the containers whose
record asks for it and starts again the one that stopped without anybody
asking: a stop, a shutdown, a backup that stops it, a snapshot rollback, a
migration or a ProxMenux operation is never undone, and neither is a
container that was already stopped when the service first saw it.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

import oci_instances as instances
import oci_operation_notice
from oci_ui import translate

UNIT = 'proxmenux-oci-watchdog.service'
UNIT_FILE = Path('/etc/systemd/system') / UNIT
JOURNAL = Path('/usr/local/share/proxmenux/scripts/global/pmx_journal.sh')
CGROUPS = Path('/sys/fs/cgroup/lxc')
CONFIGS = Path('/etc/pve/lxc')
STACK_CONTRACTS = Path('/etc/pve/priv')
HA_RESOURCES = Path('/etc/pve/ha/resources.cfg')
TASK_LOGS = Path('/var/log/pve/tasks')
TASKS = (TASK_LOGS / 'active', TASK_LOGS / 'index')
INTERVAL = 10
# The clock of a task has one second of resolution.
TOLERANCE = 2
# An application that ran this long before stopping is not in a crash loop:
# its restart, such as the one it asks for after saving its settings, is
# immediate however often it happens.
STABLE = 20
# One notice of a restart per application in this time, however often it restarts.
NOTICE_EVERY = 3600
# Wait before each new attempt; after the last one the application is left stopped.
DELAYS = (0, 30, 60, 120, 300)
# The marks of an operation are kept for the notices that arrive after it ends.
OPERATION_GRACE = 120
# How long the start of a container may take, and the start of each container
# the hook of a multi-container application starts first, on top of its check.
START_LIMIT = 300
# How long a start stopped at its limit has to end.
STOP_WAIT = 30
STOP_TASKS = {'vzstop', 'vzshutdown', 'vzsuspend', 'vzreboot', 'vzdestroy', 'vzmigrate', 'vzrestore', 'vzdump',
              'vzrollback'}
HOST_TASKS = {'stopall', 'migrateall'}


def new_state(installation_id=None):
    return {'installation_id': installation_id, 'seen': None, 'since': None,
            'attempts': 0, 'retry_at': 0.0, 'settled': False, 'noticed': None, 'starting': None}


def notice_due(state, now):
    """Whether to tell that the application was restarted: the first time,
    and then at most once in a while."""
    if state['noticed'] is not None and now - state['noticed'] < NOTICE_EVERY:
        return False
    state['noticed'] = now
    return True


def parse_tasks(text, active):
    """The tasks of a Proxmox task list as (type, id, end, upid); `end` is
    None while the task runs. The list of active tasks carries one more column."""
    tasks = []
    for line in text.splitlines():
        fields = line.split()
        if not fields or not fields[0].startswith('UPID:'):
            continue
        parts = fields[0].split(':')
        if len(parts) < 8:
            continue
        stamp = fields[2:3] if active else fields[1:2]
        try:
            end = int(stamp[0], 16) if stamp else None
        except ValueError:
            continue
        tasks.append((parts[5], parts[6], end, fields[0]))
    return tasks


def backup_stops(upid):
    """Whether a backup accounts for the stop of its container: it ran in
    stop mode, or the container was already stopped. A snapshot or suspend
    backup leaves the container running, so a stop during one is a crash.
    A log that cannot be read counts as a stop."""
    try:
        start = upid.split(':')[4]
        with (TASK_LOGS / start[-1].upper() / upid).open('rb') as handle:
            text = handle.read(65536).decode(errors='replace')
    except (OSError, IndexError, ValueError):
        return True
    mode = re.search(r'backup mode: (\w+)', text)
    status = re.search(r'status = (\w+)', text)
    return not (mode and mode.group(1) in ('snapshot', 'suspend') and status and status.group(1) == 'running')


def stop_requested(tasks, vmid, seen):
    """The task by which somebody asked for the container, or for every guest
    of the host, to stop: the request is still running or ended after the
    container was last seen running. None when nobody asked."""
    for kind, target, end, upid in tasks:
        if not (kind in HOST_TASKS or (kind in STOP_TASKS and target == str(vmid))):
            continue
        if end is not None and end < seen - TOLERANCE:
            continue
        if kind == 'vzdump' and not backup_stops(upid):
            continue
        return kind
    return None


def decide(state, running, now, busy, requested):
    """One look at one container. Returns 'start' when it has to be started
    again, 'give-up' when it keeps stopping, or None. `busy` and `requested`
    are only called for a container that was running and no longer is."""
    if running:
        if state['since'] is None:
            state['since'] = now
        if now - state['since'] >= STABLE:
            state['attempts'] = 0
        state.update(seen=now, settled=False)
        return None
    state['since'] = None
    if state['seen'] is None or state['settled']:
        return None
    if busy():
        return None
    if requested(state['seen']):
        state['settled'] = True
        return None
    if now < state['retry_at']:
        return None
    if state['attempts'] >= len(DELAYS):
        state['settled'] = True
        return 'give-up'
    state['attempts'] += 1
    state['retry_at'] = now + (DELAYS[state['attempts']] if state['attempts'] < len(DELAYS) else DELAYS[-1])
    return 'start'


def _title(template):
    title = ((template or {}).get('catalog_ui') or {}).get('title')
    if isinstance(title, dict):
        title = title.get('en_US') or next(iter(title.values()), '')
    return title.strip() if isinstance(title, str) else ''


def application_name(root, record):
    """The name of the application: the template of a stack names its own
    services, so its containers take the name of the stack."""
    primary = instances.stack_primary(root, record) or {}
    for source in (primary.get('stack'), primary.get('native_stack_intent')):
        title = _title(source.get('template')) if isinstance(source, dict) else ''
        if title:
            role = (record.get('deployment', {}).get('role')
                    or (record.get('stack_member') or {}).get('name'))
            return f'{title} · {role}' if role and primary is not record else title
    return _title(record.get('template'))


def watched(root):
    """The installed applications that asked for it: {vmid: (name, identity)}."""
    found = {}
    for path in sorted(root.glob('*/oci-compose.json')):
        try:
            vmid = int(path.parent.name)
            record = instances.read(root, vmid)
            if (record.get('status') != 'installed' or record.get('deployment', {}).get('watchdog') is not True
                    or record.get('deployment', {}).get('execution_mode') == 'one-shot'):
                continue
            if record.get('pending_stack_transaction') or record.get('pending_transaction'):
                continue
            name = application_name(root, record) or f'CT {vmid}'
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        found[vmid] = (name, record['installation_id'])
    return found


def same_installation(vmid, installation_id):
    """Match the live identity; None means it could not be read this time."""
    if not (CONFIGS / f'{vmid}.conf').is_file():
        return False
    try:
        config = subprocess.run(['pct', 'config', str(vmid)], capture_output=True, check=False, timeout=30)
        if config.returncode == 0:
            return instances.identity(config.stdout) == installation_id
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def is_running(vmid):
    return (CGROUPS / str(vmid)).is_dir()


def is_locked(vmid, missing=True):
    try:
        config = (CONFIGS / f'{vmid}.conf').read_text(errors='replace')
    except OSError:
        return missing
    return any(line.startswith('lock:') for line in config.split('\n[', 1)[0].splitlines())


def dependencies(vmid):
    """The containers the hook of a multi-container application starts first."""
    try:
        contract = json.loads((STACK_CONTRACTS / f'proxmenux-stack-{vmid}.json').read_text())
        return [int(item['vmid']) for item in contract.get('dependencies', [])]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return []


def start_limit(vmid):
    """How long the start of the container may run: the hook of a
    multi-container application starts each dependency first and waits for
    its health check."""
    try:
        contract = json.loads((STACK_CONTRACTS / f'proxmenux-stack-{vmid}.json').read_text())
        return START_LIMIT + sum(START_LIMIT + int(item['healthcheck']['timeout_seconds'])
                                 for item in contract.get('dependencies', []))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return START_LIMIT


def is_busy(vmid, now):
    """Something is working on the container, on a container it depends on,
    such as a backup, or on the host: look again later."""
    if is_locked(vmid) or any(is_locked(dependency, missing=False) for dependency in dependencies(vmid)):
        return True
    if oci_operation_notice.active(vmid, OPERATION_GRACE, now):
        return True
    try:
        if any(line.split(':', 1)[0].strip() == 'ct' and line.split(':', 1)[1].strip() == str(vmid)
               for line in HA_RESOURCES.read_text().splitlines() if ':' in line):
            return True
    except OSError:
        pass
    state = subprocess.run(['systemctl', 'is-system-running'], capture_output=True, text=True, check=False)
    return state.stdout.strip() == 'stopping'


def read_tasks():
    tasks = []
    for path in TASKS:
        try:
            with path.open('rb') as handle:
                handle.seek(0, 2)
                handle.seek(max(0, handle.tell() - 65536))
                tasks += parse_tasks(handle.read().decode(errors='replace'), path.name == 'active')
        except OSError:
            continue
    return tasks


def launch(vmid):
    # In a scope of its own: what Proxmox leaves running for the container,
    # such as its DHCP client, must not end when this service is restarted.
    return subprocess.Popen(['systemd-run', '--scope', '--quiet', '--collect', 'pct', 'start', str(vmid)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def started(state, now, vmid):
    """How the last start of the watchdog went: None when there is none,
    'running' while it runs, else 'started' or 'failed'. A start that runs
    past its limit is stopped and failed. The wait before the next attempt
    counts from the end of the start."""
    starting = state.get('starting')
    if starting is None:
        return None
    process, began, limit = starting
    code = process.poll()
    if code is None:
        if now - began < limit:
            return 'running'
        process.terminate()
        try:
            process.wait(timeout=STOP_WAIT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        code = -1
    state['starting'] = None
    instances.clear_start(vmid)
    state['retry_at'] += max(0, now - began)
    return 'started' if code == 0 else 'failed'


def installing_elsewhere(root, vmid):
    """Whether the registry is held by the installation of another, new
    container: an installer holds it while it runs and works only on its own
    container."""
    for path in root.glob('*/oci-compose.json'):
        try:
            record = json.loads(path.read_text())
            if (record.get('status') == 'installing' and int(record.get('vmid')) != vmid
                    and not record.get('pending_transaction') and not record.get('pending_stack_transaction')
                    and oci_operation_notice.alive(record.get('installer'))):
                return True
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return False


def registry(vmid):
    """The registry lock for a look at the container. A new installation
    holds it for its whole run and never touches the container, so its run
    does not hold up the look. BlockingIOError while another operation
    holds it."""
    held = contextlib.ExitStack()
    held.bypassed = False
    try:
        held.enter_context(instances.locked(instances.ROOT))
    except BlockingIOError:
        if not installing_elsewhere(instances.ROOT, vmid):
            raise
        held.bypassed = True
    return held


def mark_before_start(vmid, limit, now, bypassed):
    """Mark the start before it is launched, so an operation that takes the
    registry lock waits for it. Without the lock, the start goes on only while
    the new installation still holds the lock."""
    try:
        instances.mark_start(vmid, [vmid, *dependencies(vmid)], os.getpid(), now + limit + INTERVAL + STOP_WAIT)
    except (OSError, ValueError):
        return not bypassed
    if bypassed and not installing_elsewhere(instances.ROOT, vmid):
        instances.clear_start(vmid)
        return False
    return True


def look(states, now):
    apps = watched(instances.ROOT)
    for vmid in set(states) - set(apps):
        del states[vmid]
    for vmid, (name, installation_id) in apps.items():
        state = states.get(vmid)
        if state is None or state.get('installation_id') != installation_id:
            state = states[vmid] = new_state(installation_id)
        outcome = started(state, now, vmid)
        if outcome == 'running':
            # No decision, and no attempt charged, while its start runs.
            continue
        if outcome == 'started' and notice_due(state, now):
            oci_operation_notice.notify('oci_watchdog_restarted',
                                        {'app_name': name, 'vmid': vmid, 'containers': f'CT {vmid}'})
        running = is_running(vmid)
        if running or state['seen'] is None or state['settled']:
            decide(state, running, now, lambda: is_busy(vmid, now),
                   lambda seen: stop_requested(read_tasks(), vmid, seen))
            continue
        notice = None
        request = []

        def requested(seen):
            request.append(stop_requested(read_tasks(), vmid, seen))
            return request[-1] is not None

        try:
            # Updates/removals hold this lock too. Recheck the record and the
            # live identity before deciding, without charging busy operations a retry.
            # The start begins under the lock and runs without it.
            with registry(vmid) as held:
                current = watched(instances.ROOT).get(vmid)
                if current is None or current[1] != installation_id:
                    states.pop(vmid, None)
                    continue
                matches = same_installation(vmid, installation_id)
                if matches is None:
                    continue
                if not matches:
                    states.pop(vmid, None)
                    continue
                name = current[0]
                charged = (state['attempts'], state['retry_at'])
                action = decide(state, is_running(vmid), now, lambda: is_busy(vmid, now), requested)
                limit = start_limit(vmid) if action == 'start' else None
                if action == 'start' and not mark_before_start(vmid, limit, now, held.bypassed):
                    # Started on a later look, without charging an attempt.
                    state['attempts'], state['retry_at'] = charged
                    action = None
                if request and request[-1] == 'vzdump':
                    print(translate('CT {vmid} ({name}) stopped during its backup; it is not started again').format(
                        vmid=vmid, name=name), flush=True)
                if action == 'start':
                    print(translate('CT {vmid} ({name}) stopped on its own; starting it again (attempt {attempt})').format(
                        vmid=vmid, name=name, attempt=state['attempts']), flush=True)
                    try:
                        process = launch(vmid)
                    except (OSError, subprocess.SubprocessError):
                        process = None
                    if process is None:
                        instances.clear_start(vmid)
                    else:
                        state['starting'] = (process, now, limit)
                        try:
                            # Operations wait for the start through its mark.
                            instances.mark_start(vmid, [vmid, *dependencies(vmid)], process.pid,
                                                 now + limit + INTERVAL + STOP_WAIT)
                        except (OSError, ValueError):
                            # Without a mark the start runs under the lock.
                            with contextlib.suppress(subprocess.TimeoutExpired):
                                process.wait(timeout=limit)
                elif action == 'give-up':
                    print(translate('CT {vmid} ({name}) could not be kept running; it is left stopped').format(
                        vmid=vmid, name=name), flush=True)
                    notice = 'oci_watchdog_failed'
        except BlockingIOError:
            continue
        if notice:
            oci_operation_notice.notify(notice, {'app_name': name, 'vmid': vmid, 'containers': f'CT {vmid}'})


def run():
    states = {}
    while True:
        try:
            look(states, time.time())
        except (OSError, ValueError) as error:
            print(f'watchdog: {error}', file=sys.stderr, flush=True)
        time.sleep(INTERVAL)


def _journaled(unit):
    """Write and enable the unit through the change journal of ProxMenux, so
    the Changes tab of the Monitor shows it. False when the journal is not
    installed on this host."""
    if not JOURNAL.is_file():
        return False
    script = ('source "$1" && pmx_journal_context "oci_watchdog" "1.0" "oci_watchdog.py" '
              '&& pmx_write_file "$2" && systemctl daemon-reload && pmx_enable_service "$3"')
    result = subprocess.run(['bash', '-c', script, 'bash', str(JOURNAL), str(UNIT_FILE), UNIT],
                            input=unit, text=True, capture_output=True, check=False)
    return result.returncode == 0


def ensure_service():
    """Install the service and leave it running. A running one is only
    restarted when its unit changed; the ProxMenux installer restarts it when
    it replaces this program."""
    unit = ('[Unit]\n'
            'Description=ProxMenux OCI watchdog\n'
            'After=pve-guests.service\n\n'
            '[Service]\n'
            'Type=simple\n'
            f'ExecStart=/usr/bin/python3 {Path(__file__).resolve()} run\n'
            'Restart=on-failure\n'
            'RestartSec=30\n\n'
            '[Install]\n'
            'WantedBy=multi-user.target\n')
    changed = not UNIT_FILE.is_file() or UNIT_FILE.read_text() != unit
    if not _journaled(unit):
        if changed:
            UNIT_FILE.write_text(unit)
            subprocess.run(['systemctl', 'daemon-reload'], check=False)
        subprocess.run(['systemctl', 'enable', UNIT], check=False, capture_output=True)
    subprocess.run(['systemctl', 'restart' if changed else 'start', UNIT], check=False, capture_output=True)


def application(root, vmid):
    """The containers of the application `vmid` belongs to: itself, or every
    member of its stack."""
    record = instances.read(root, vmid)
    primary = instances.stack_primary(root, record) or record
    members = [int(member['vmid']) for member in (primary.get('stack') or {}).get('members') or []]
    return members or [vmid]


def set_watchdog(root, vmid, enabled):
    """Turn the watchdog of an application on or off. The choice is kept in
    the record of each of its containers, so updates and backups carry it."""
    import oci_carried_record
    with instances.locked(root):
        vmids = application(root, vmid)
        for member in vmids:
            record = instances.read(root, member)
            deployment = record.setdefault('deployment', {})
            deployment['watchdog'] = bool(enabled) and deployment.get('execution_mode') != 'one-shot'
            instances.write(instances.location(root, member), record)
            oci_carried_record.carry(root, member, mount_stopped=False)
    if enabled:
        ensure_service()
    return vmids


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('run')
    install = commands.add_parser('install')
    # Only when an installed application has the watchdog on.
    install.add_argument('--if-watched', action='store_true')
    change = commands.add_parser('set')
    change.add_argument('vmid', type=int)
    change.add_argument('state', choices=['on', 'off'])
    args = parser.parse_args()
    if args.command == 'install':
        if not args.if_watched or watched(instances.ROOT):
            ensure_service()
    elif args.command == 'set':
        try:
            vmids = set_watchdog(instances.ROOT, args.vmid, args.state == 'on')
        except BlockingIOError:
            print(translate('Another OCI operation is using the instance registry.'), file=sys.stderr)
            return 3
        except (OSError, ValueError, KeyError) as error:
            print(str(error) or type(error).__name__, file=sys.stderr)
            return 1
        print(json.dumps({'vmids': vmids, 'watchdog': args.state == 'on'}))
    else:
        run()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
