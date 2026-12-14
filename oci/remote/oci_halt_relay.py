#!/usr/bin/env python3
"""A minimal init for applications whose first process ignores the stop signal.

Proxmox stops a container by sending `lxc.signal.halt` to its PID 1. Inside a
PID namespace the kernel drops a signal sent to init unless init handles it,
so an image whose first process is a shell script that runs the application
in the background, or a program with no handler, never stops on Shutdown, on
a stop-mode backup or on a reboot. Docker hides this by killing the container
after ten seconds.

Such an application is started behind a small POSIX sh init, written in the
`entrypoint:` line itself: it handles the halt signal, passes it on to every
process of the container, reaps them, and exits with the status of the
application. The line is the only record of it; everything that reads the
start command reads it through `unwrap`.

Whether PID 1 handles the signal is read from /proc on the host, never
guessed from the image.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import time

# As PID 1 of its own namespace it relays a stop signal to every process and,
# once the application has exited, waits for the processes it left behind
# (those whose parent is now the init); sessions attached from the host are
# not waited for. Anywhere else it relays to the application only. The halt
# signal it was written with, TERM and PWR stop the container, whatever the
# configuration names now; HUP, USR1, USR2 and WINCH go to the application only.
SCRIPT = (
    's=$1; shift; t=0; i=0; c=; q=; '
    'k() { if [ $$ = 1 ]; then kill -$1 -1; elif [ -n "$c" ]; then kill -$1 $c; fi 2>/dev/null; }; '
    'f() { [ -z "$c" ] || kill -$1 $c 2>/dev/null; }; '
    'o() { [ -r /proc/$$/status ] || { kill -0 -1 2>/dev/null; return; }; for p in /proc/[0-9]*; do '
    '[ $p = /proc/$$ ] && continue; [ "$(while read -r a b x; do case $a in (State:) [ "$b" = Z ] && break;; '
    '(PPid:) echo "$b"; break;; esac; done 2>/dev/null <$p/status)" = 1 ] && return 0; done; return 1; }; '
    'for g in 1 10 12 28 15 30 $s; do case $g in ($s|15|30) trap "t=1; i=1; q=$g; k $g" $g;; '
    '(*) trap "i=1; f $g" $g;; esac; done; exec 9<&0; '
    '"$@" <&9 9<&- & c=$!; exec 9<&-; [ $t = 0 ] || k $q; '
    'while :; do i=0; wait $c; r=$?; [ $i = 1 ] && kill -0 $c 2>/dev/null || break; done; '
    'if [ $t = 1 ] && [ $$ = 1 ]; then n=0; while [ $n -lt 60 ] && o; do sleep 1 & wait $!; '
    'n=$((n+1)); done; fi; exit $r'
)
NAME = 'proxmenux-init'
# Every version of the init ever written, newest first: unwrap removes any.
SCRIPTS = (SCRIPT,)
PREFIXES = tuple(f"/bin/sh -c '{script}' {NAME}" for script in SCRIPTS)

# Linux numbering, the same on amd64 and arm64.
SIGNALS = {'HUP': 1, 'INT': 2, 'QUIT': 3, 'ILL': 4, 'TRAP': 5, 'ABRT': 6, 'IOT': 6, 'BUS': 7, 'FPE': 8,
           'KILL': 9, 'USR1': 10, 'SEGV': 11, 'USR2': 12, 'PIPE': 13, 'ALRM': 14, 'TERM': 15,
           'STKFLT': 16, 'CHLD': 17, 'CONT': 18, 'STOP': 19, 'TSTP': 20, 'TTIN': 21, 'TTOU': 22,
           'URG': 23, 'XCPU': 24, 'XFSZ': 25, 'VTALRM': 26, 'PROF': 27, 'WINCH': 28, 'IO': 29,
           'POLL': 29, 'PWR': 30, 'SYS': 31}
# LXC's default when the configuration names none.
DEFAULT_SIGNAL = SIGNALS['PWR']
# What the init passes on besides the signal it was written with.
PASSED_ON = {SIGNALS['HUP'], SIGNALS['USR1'], SIGNALS['USR2'], SIGNALS['WINCH'], SIGNALS['TERM'], SIGNALS['PWR']}
# Signals sh cannot relay: KILL and STOP cannot be handled, and an
# asynchronous command starts with INT and QUIT ignored.
NOT_RELAYED = {SIGNALS['INT'], SIGNALS['QUIT'], SIGNALS['KILL'], SIGNALS['STOP']}
SIGTIMEDWAIT = {'x86_64': 128, 'aarch64': 137}
SYSTEM_INIT = ('/sbin/init', '/usr/sbin/init', '/lib/systemd/systemd', '/usr/lib/systemd/systemd')
CONFIG_DIR = Path('/etc/pve/lxc')
CGROUP_ROOT = Path('/sys/fs/cgroup')
PROC = Path('/proc')
SHELL_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def wrap(text, number):
    return f'{PREFIXES[0]} {int(number)} {text}'


def unwrap(text):
    """The start command without any init of this module around it."""
    if not isinstance(text, str):
        return text
    while True:
        for prefix in PREFIXES:
            match = re.match(re.escape(prefix) + r' ([0-9]+) (.*)\Z', text, re.S)
            if match:
                text = match.group(2)
                break
        else:
            return text


def is_wrapped(text):
    return isinstance(text, str) and unwrap(text) != text


def main_section(config):
    if isinstance(config, bytes):
        config = config.decode(errors='replace')
    lines = []
    for line in config.splitlines():
        if line.startswith('['):
            break
        lines.append(line)
    return lines


def config_value(config, key):
    value = None
    for line in main_section(config):
        name, separator, rest = line.partition(': ')
        if separator and name == key:
            value = rest
    return value


def signal_number(config):
    """The halt signal of a configuration, as a number; None when it names
    one this module does not know."""
    value = config_value(config, 'lxc.signal.halt')
    if value is None:
        return DEFAULT_SIGNAL
    value = value.strip().upper()
    if value.isdigit():
        number = int(value)
        return number if 0 < number < 32 else None
    return SIGNALS.get(value[3:] if value.startswith('SIG') else value)


def config_values(config, key):
    values = []
    for line in main_section(config):
        name, separator, rest = line.partition(': ')
        if separator and name == key:
            values.append(rest)
    return values


def environment_names(config):
    names = []
    entries = config_values(config, 'lxc.environment') + config_values(config, 'lxc.environment.runtime')
    for value in config_values(config, 'env'):
        # Separated by NUL, written as is or escaped.
        entries += re.split(r'\x00|\\0', value)
    for entry in entries:
        names.append(entry.partition('=')[0])
    return names


def shares_host_pids(config):
    """Whether a configuration runs the container in the PID namespace of the
    host, directly or through an include."""
    texts = ['\n'.join(f'{line.partition(": ")[0]} = {line.partition(": ")[2]}' for line in main_section(config))]
    for path in config_values(config, 'lxc.include'):
        try:
            texts.append(Path(path.strip()).read_text(errors='replace'))
        except OSError:
            continue
    return any(re.search(r'^\s*lxc\.namespace\.share\.pid\s*=', text, re.M) for text in texts)


def first_word(text):
    match = re.match(r"""\s*(?:'([^']*)'|"([^"]*)"|(\S+))""", text or '')
    return next((group for group in match.groups() if group is not None), '') if match else ''


def wrappable(config):
    """Why the start command of a configuration cannot run behind the init,
    or None when it can."""
    entrypoint = unwrap(config_value(config, 'entrypoint') or '').strip()
    if not entrypoint:
        return 'no start command'
    if first_word(entrypoint) in SYSTEM_INIT:
        return 'system init'
    if shares_host_pids(config):
        return 'PID namespace of the host'
    # dash, the /bin/sh of Debian and Ubuntu, does not pass on a variable whose
    # name is not a shell name.
    if any(not SHELL_NAME.fullmatch(name) for name in environment_names(config)):
        return 'variable names a shell does not pass on'
    number = signal_number(config)
    if number is None:
        return 'unknown halt signal'
    if number in NOT_RELAYED:
        return 'halt signal cannot be relayed'
    return None


def own_pid_namespace(pid):
    """False for a process in the PID namespace of the host: a signal reaches
    it as any process, it is no namespace init."""
    for line in read_text(PROC / str(pid) / 'status').splitlines():
        if line.startswith('NSpid:') and len(line.split()) == 2:
            return False
    try:
        return os.readlink(PROC / str(pid) / 'ns' / 'pid') != os.readlink(PROC / '1' / 'ns' / 'pid')
    except OSError:
        return True


def read_config(vmid):
    return (CONFIG_DIR / f'{int(vmid)}.conf').read_text(errors='replace')


def init_pid(vmid):
    result = subprocess.run(['lxc-info', '-n', str(int(vmid)), '-pH'], capture_output=True, text=True,
                            check=False, timeout=15)
    value = result.stdout.strip()
    return int(value) if result.returncode == 0 and value.isdigit() else None


def start_time(pid):
    try:
        stat = (PROC / str(pid) / 'stat').read_text()
    except OSError:
        return None
    fields = stat[stat.rfind(')') + 2:].split()
    return int(fields[19]) if len(fields) > 19 else None


def executable(pid):
    try:
        return os.readlink(PROC / str(pid) / 'exe')
    except OSError:
        return None


def cmdline(pid):
    try:
        return (PROC / str(pid) / 'cmdline').read_bytes().split(b'\0')
    except OSError:
        return []


def runs_init(pid):
    words = cmdline(pid)
    return (len(words) > 3 and words[1] == b'-c' and words[3] == NAME.encode()
            and words[2].decode(errors='replace') in SCRIPTS)


def children(pid):
    found = []
    try:
        tasks = list((PROC / str(pid) / 'task').iterdir())
    except OSError:
        return found
    for task in tasks:
        try:
            found += [int(item) for item in (task / 'children').read_text().split()]
        except (OSError, ValueError):
            continue
    return found


def main_child(pid):
    """The application the init started: its earliest child."""
    timed = [(start_time(child), child) for child in children(pid)]
    timed = [item for item in timed if item[0] is not None]
    return min(timed)[1] if timed else None


def masks(status):
    values = {}
    for line in status.splitlines():
        name, _, value = line.partition(':')
        if name in ('SigIgn', 'SigCgt', 'SigBlk'):
            values[name] = int(value.strip(), 16)
    return values


def verdict(status, wchan, syscall, number, machine=None):
    """'handles' or 'drops' for one reading of a process, None when it
    cannot be told. A process waiting in rt_sigtimedwait, as tini does,
    shows no handler and no blocked signal, yet receives it."""
    values = masks(status)
    if len(values) != 3:
        return None
    bit = 1 << (number - 1)
    if values['SigIgn'] & bit:
        return 'drops'
    if values['SigCgt'] & bit or values['SigBlk'] & bit:
        return 'handles'
    if (wchan or '').startswith('do_sigtimedwait'):
        return 'handles'
    call = (syscall or '').split()
    expected = SIGTIMEDWAIT.get(machine or platform.machine())
    if call and expected is not None and call[0] == str(expected):
        return 'handles'
    return 'drops'


def read_text(path):
    try:
        return path.read_text(errors='replace')
    except OSError:
        return ''


def reading(pid, number):
    base = PROC / str(pid)
    status = read_text(base / 'status')
    if not status:
        return None
    return verdict(status, read_text(base / 'wchan'), read_text(base / 'syscall'), number)


def examine(vmid, samples=3, interval=1.0):
    """What probe reads, with the process and program it read for 'drops'
    (None otherwise)."""
    try:
        number = signal_number(read_config(vmid))
    except OSError:
        return 'unknown', None
    if number is None:
        return 'unknown', None
    identity = None
    for sample in range(samples):
        try:
            pid = init_pid(vmid)
        except (OSError, subprocess.SubprocessError):
            return 'unknown', None
        if pid is None:
            return 'unknown', None
        if not own_pid_namespace(pid):
            return 'handles', None
        target = main_child(pid) if runs_init(pid) else pid
        if target is None:
            return 'unknown', None
        # An exec keeps the process and changes the program.
        current = (target, start_time(target), tuple(cmdline(target)), executable(target))
        if identity is not None and current != identity:
            return 'unknown', None
        identity = current
        result = reading(target, number)
        if result is None:
            return 'unknown', None
        if result == 'handles':
            return 'handles', None
        if sample + 1 < samples:
            time.sleep(interval)
    return 'drops', identity


def probe(vmid, samples=3, interval=1.0):
    """Whether the program that is, or would be without the init, PID 1 of
    the container handles its halt signal: 'handles', 'drops' or 'unknown'.
    Read several times over a couple of seconds; any reading that it handles
    it wins, a process that changed is a doubt."""
    return examine(vmid, samples, interval)[0]


def identity_token(identity):
    """A short text that differs when the process or its program differ."""
    pid, started, words, exe = identity
    text = json.dumps([pid, started, [word.decode(errors='replace') for word in words], exe])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def hint(config, found=None, running=False):
    """Whether the rebuilt container is to start behind the init: True or
    False from a reading of the running one, otherwise what its current
    start command does (True when it has the init), or None when nothing
    is known."""
    if running and found == 'drops':
        return True
    if running and found == 'handles':
        return False
    return True if is_wrapped(config_value(config, 'entrypoint')) else None


def running_hint(vmid, found):
    try:
        return hint(read_config(vmid), found, True)
    except OSError:
        return None


def passes_on(pid, number):
    """Whether the init running as `pid` passes on the signal `number`."""
    words = cmdline(pid)
    return number in PASSED_ON or (len(words) > 4 and words[4] == str(number).encode())


def behind_init(vmid):
    """Whether the running PID 1 of a container is the init and passes on the
    halt signal its configuration names now: its start command may have it
    only from the next start, and the halt signal may have been changed."""
    try:
        pid = init_pid(vmid)
    except (OSError, subprocess.SubprocessError):
        return False
    if pid is None or not runs_init(pid):
        return False
    try:
        number = signal_number(read_config(vmid))
    except OSError:
        return True
    return number is not None and passes_on(pid, number)


def stop_verdict(vmid, found=None):
    """What a stop of a running container can expect from its PID 1, from
    `found` or a reading now. A container running behind the init answers,
    whatever its application would do as PID 1."""
    if behind_init(vmid):
        return 'handles'
    return found or probe(vmid)


def container_pids(vmid):
    """The host PIDs of every process of a running container."""
    pids = set()
    base = CGROUP_ROOT / 'lxc' / str(int(vmid))
    if base.is_dir():
        for path in base.rglob('cgroup.procs'):
            try:
                pids.update(int(item) for item in path.read_text().split())
            except (OSError, ValueError):
                continue
        return pids
    marker = f'/lxc/{int(vmid)}/'
    for entry in PROC.iterdir():
        if entry.name.isdigit() and marker in read_text(entry / 'cgroup'):
            pids.add(int(entry.name))
    return pids


def command(*argv):
    subprocess.run(argv, check=True, capture_output=True, timeout=600)


def is_running(vmid):
    result = subprocess.run(['pct', 'status', str(int(vmid))], capture_output=True, text=True,
                            check=False, timeout=60)
    return result.stdout.strip() == 'status: running'


def alive(pid):
    for line in read_text(PROC / str(pid) / 'status').splitlines():
        if line.startswith('State:'):
            return line.split()[1:2] not in (['Z'], ['X'])
    return False


def parent(pid):
    for line in read_text(PROC / str(pid) / 'status').splitlines():
        if line.startswith('PPid:'):
            value = line.split()[1:2]
            return int(value[0]) if value and value[0].isdigit() else None
    return None


def others(vmid, init, pids=None):
    """The processes of a container besides its PID 1 that have not exited."""
    pids = container_pids(vmid) if pids is None else pids
    return {pid for pid in pids - {init} if alive(pid)}


def owned_by_init(vmid, init):
    """The processes of a container left to wait for at a stop: those that
    descend from its PID 1. A session attached from the host, and what runs
    in it, has its parent outside the container."""
    pids = container_pids(vmid)
    found = set()
    for pid in others(vmid, init, pids):
        current, seen = pid, set()
        while current in pids and current != init and current not in seen:
            seen.add(current)
            current = parent(current)
        if current == init:
            found.add(pid)
    return found


def relay_stop(vmid, timeout=60, number=None, runner=None):
    """Stop a container whose PID 1 drops the halt signal: PID 1 is frozen,
    since its exit would kill the rest at once, every other process gets the
    signal from the host and closes as under a proper init, and the container
    is stopped once they are gone, or at the timeout. Without a handler, the
    signal would have ended PID 1 without running any code either."""
    runner = runner or command
    if number is None:
        number = signal_number(read_config(vmid)) or SIGNALS['TERM']
    init = init_pid(vmid)
    identity = start_time(init) if init is not None else None
    frozen = False
    try:
        if init is not None:
            try:
                os.kill(init, signal.SIGSTOP)
                frozen = True
            except (ProcessLookupError, PermissionError):
                pass
            for pid in others(vmid, init):
                try:
                    os.kill(pid, number)
                except (ProcessLookupError, PermissionError):
                    continue
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and start_time(init) == identity and owned_by_init(vmid, init):
                time.sleep(0.5)
        if is_running(vmid):
            try:
                runner('pct', 'stop', str(int(vmid)))
            except (RuntimeError, subprocess.CalledProcessError):
                if is_running(vmid):
                    raise
    except BaseException:
        if frozen and start_time(init) == identity:
            try:
                os.kill(init, signal.SIGCONT)
            except (ProcessLookupError, PermissionError):
                pass
        raise


def graceful_stop(vmid, timeout):
    if not is_running(vmid):
        return
    try:
        command('pct', 'shutdown', str(int(vmid)), '--timeout', str(int(timeout)))
    except subprocess.CalledProcessError:
        command('pct', 'stop', str(int(vmid)))


def stop(vmid, timeout):
    """Stop a running container within an operation: one whose PID 1 drops its
    halt signal by passing the signal to its other processes, any other with
    the shutdown of Proxmox and, past the timeout, a stop."""
    if not is_running(vmid):
        return
    if stop_verdict(vmid) == 'drops':
        relay_stop(vmid, timeout)
    else:
        graceful_stop(vmid, timeout)
    if is_running(vmid):
        raise ValueError('the container did not stop')


def choose(config, wanted, shell):
    """The start command a container is created with, and the state of the
    init for it: 'wrapped', 'unwrapped' (could have it), 'no-shell' or
    'not-applicable'."""
    current = config_value(config, 'entrypoint')
    if current is None:
        return None, 'not-applicable'
    plain = unwrap(current)
    if wrappable(config):
        return plain, 'not-applicable'
    if not shell:
        return plain, 'no-shell'
    if wanted:
        return wrap(plain, signal_number(config)), 'wrapped'
    return plain, 'unwrapped'


def prepare(vmid, deployment, shell):
    """Before the first start of a new container: behind the init when the
    operation found that the application needs it, otherwise as it is."""
    config = subprocess.run(['pct', 'config', str(int(vmid))], capture_output=True, text=True,
                            check=True, timeout=60).stdout
    wanted, state = choose(config, deployment.get('halt_relay') is True, shell)
    if deployment.get('host_monitor') and wanted is not None:
        # In the PID namespace of the host, even before its include is read.
        wanted, state = unwrap(wanted), 'not-applicable'
    if wanted is not None and wanted != config_value(config, 'entrypoint'):
        command('pct', 'set', str(int(vmid)), '--entrypoint', wanted)
    return state


def operation_marked(vmid):
    import oci_operation_notice
    try:
        mark = json.loads((oci_operation_notice.MARKERS / str(int(vmid))).read_text())
    except (OSError, ValueError):
        return False
    return isinstance(mark, dict) and mark.get('ended') is None


def switch(vmid, wanted, timeout):
    """Restart a running container with or without the init. The stop and
    start belong to the operation that asked for it."""
    import oci_operation_notice
    own_mark = not operation_marked(vmid)
    if own_mark:
        oci_operation_notice.begin([vmid])
    try:
        config = read_config(vmid)
        current = config_value(config, 'entrypoint')
        if current is None:
            raise ValueError('the container has no start command')
        if wanted and wrappable(config):
            raise ValueError(f'the start command cannot run behind the init: {wrappable(config)}')
        if is_running(vmid):
            if behind_init(vmid):
                graceful_stop(vmid, timeout)
            else:
                relay_stop(vmid, timeout, signal_number(config))
        plain = unwrap(current)
        target = wrap(plain, signal_number(config)) if wanted else plain
        if target != current:
            command('pct', 'set', str(int(vmid)), '--entrypoint', target)
        command('pct', 'start', str(int(vmid)))
    finally:
        if own_mark:
            oci_operation_notice.end([vmid])


def readiness(template, deployment):
    """What tells that a new application is ready before it is restarted
    behind the init: the check an update gives it."""
    import oci_instance_transaction
    return oci_instance_transaction.planned_healthcheck(template, deployment)


def answer(vmid, check):
    """The check a running new application passes, asked every way its update
    learns how an application answers; None while it does not answer."""
    import oci_instance_transaction
    try:
        found = oci_instance_transaction.answering_check(vmid, check)
    except RuntimeError as error:
        raise OSError(str(error)) from None
    return found[0] if found else None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    action = sub.add_parser('probe')
    action.add_argument('vmid', type=int)
    action.add_argument('--identity', action='store_true')
    action = sub.add_parser('prepare')
    action.add_argument('vmid', type=int)
    action.add_argument('--deployment', required=True)
    action.add_argument('--shell', choices=('yes', 'no'), required=True)
    action = sub.add_parser('stop')
    action.add_argument('vmid', type=int)
    action.add_argument('--timeout', type=int, default=60)
    action = sub.add_parser('switch')
    action.add_argument('vmid', type=int)
    group = action.add_mutually_exclusive_group(required=True)
    group.add_argument('--wrap', action='store_true')
    group.add_argument('--unwrap', action='store_true')
    action.add_argument('--timeout', type=int, default=60)
    action = sub.add_parser('readiness')
    action.add_argument('--template', required=True)
    action.add_argument('--deployment', required=True)
    action = sub.add_parser('answer')
    action.add_argument('vmid', type=int)
    action.add_argument('--check', required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == 'probe' and args.identity:
            found, identity = examine(args.vmid)
            print(f'{found} {identity_token(identity)}' if identity else found)
        elif args.action == 'probe':
            print(probe(args.vmid))
        elif args.action == 'stop':
            stop(args.vmid, max(1, args.timeout))
        elif args.action == 'readiness':
            print(json.dumps(readiness(json.loads(Path(args.template).read_text()),
                                       json.loads(Path(args.deployment).read_text()))))
        elif args.action == 'answer':
            found = answer(args.vmid, json.loads(args.check))
            if found:
                print(json.dumps(found))
        elif args.action == 'prepare':
            deployment = json.loads(Path(args.deployment).read_text())
            print(prepare(args.vmid, deployment, args.shell == 'yes'))
        else:
            switch(args.vmid, args.wrap, max(1, args.timeout))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
