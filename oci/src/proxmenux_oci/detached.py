"""Lifecycle programs out of reach of the terminal that shows them.

An update, a modification or a removal changes containers in several steps.
It runs in a session and a systemd scope of its own and writes to a log that
this front end relays: a closed terminal, a dropped connection or a restarted
Monitor only stop the relay, never the operation. Ctrl-C asks the operation
to stop, and it ends its own way."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

LOGS = Path('/var/log/proxmenux/oci/operations')
KEEP = 20
POLL_SECONDS = 0.1
_scope_checked: list[bool] = []


def scope_prefix() -> list[str]:
    """systemd-run --scope, when this host can create one."""
    if not _scope_checked:
        usable = False
        if os.geteuid() == 0 and shutil.which('systemd-run') and Path('/run/systemd/system').is_dir():
            try:
                usable = subprocess.run(['systemd-run', '--scope', '--quiet', '--collect', 'true'],
                                        stdin=subprocess.DEVNULL, capture_output=True,
                                        timeout=30, check=False).returncode == 0
            except (OSError, subprocess.SubprocessError):
                usable = False
        _scope_checked.append(usable)
    return ['systemd-run', '--scope', '--quiet', '--collect'] if _scope_checked[0] else []


def _open_log(directory: Path) -> int:
    """A new private log; the oldest ones beyond KEEP are removed."""
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise OSError('unsafe log directory')
    os.chmod(directory, 0o700)
    logs = sorted((p for p in directory.glob('*.log') if p.is_file() and not p.is_symlink()),
                  key=lambda p: p.stat().st_mtime)
    for old in logs[:max(0, len(logs) - KEEP + 1)]:
        old.unlink(missing_ok=True)
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.log"
    return os.open(directory / name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_APPEND | os.O_NOFOLLOW, 0o600)


def _silence() -> None:
    """The terminal is gone: what this front end still prints goes nowhere."""
    try:
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        os.close(null)
    except OSError:
        pass


def _log(logs: Path | None) -> int:
    try:
        return _open_log(LOGS if logs is None else logs)
    except OSError:
        import tempfile
        handle = tempfile.TemporaryFile()
        fd = os.dup(handle.fileno())
        handle.close()
        return fd


def _shown_on(environment):
    """The program writes to the log: it is told which terminal shows it, so
    that a line it rewrites in place never takes two rows."""
    try:
        return {**environment, 'OCI_TERMINAL': os.ttyname(sys.stdout.fileno())}
    except (OSError, ValueError, AttributeError):
        return environment


def _start(command, environment, fd):
    return subprocess.Popen(scope_prefix() + list(command), stdin=subprocess.DEVNULL,
                            stdout=fd, stderr=fd, env=environment, start_new_session=True)


def start(command, environment, logs: Path | None = None) -> subprocess.Popen:
    """Start the program with its output in a log only. Waiting for it may
    end early; the program still runs to its end."""
    fd = _log(logs)
    try:
        return _start(command, environment, fd)
    finally:
        os.close(fd)


def run(command, environment, logs: Path | None = None, interruptions: list | None = None) -> int:
    """Run the program to its end and return its exit code. The signals that
    asked to stop or that ended the relay are added to `interruptions`."""
    fd = _log(logs)
    try:
        return _follow(lambda: _start(command, _shown_on(environment), fd), fd, interruptions)
    finally:
        os.close(fd)


def _follow(start, fd, interruptions=None) -> int:
    relaying = [True]
    interruptions = [] if interruptions is None else interruptions
    child, early = [], []

    def detach(number, _frame):
        interruptions.append(number)
        if relaying[0]:
            relaying[0] = False
            _silence()

    def cancel(number, _frame):
        interruptions.append(number)
        if child:
            stop()
        else:
            early.append(number)

    def stop():
        try:
            os.killpg(child[0].pid, signal.SIGINT)
        except OSError:
            pass

    previous = {}
    if threading.current_thread() is threading.main_thread():
        previous[signal.SIGINT] = signal.signal(signal.SIGINT, cancel)
        for number in (signal.SIGHUP, signal.SIGTERM):
            previous[number] = signal.signal(number, detach)
    output = getattr(sys.stdout, 'buffer', None)
    offset = 0
    try:
        # The handlers are in place before the program starts: a Ctrl-C at
        # any moment reaches it.
        process = start()
        child.append(process)
        if early:
            stop()
        while True:
            finished = process.poll() is not None
            while True:
                chunk = os.pread(fd, 65536, offset)
                if not chunk:
                    break
                offset += len(chunk)
                if relaying[0]:
                    try:
                        if output is not None:
                            output.write(chunk)
                            output.flush()
                        else:
                            sys.stdout.write(chunk.decode('utf-8', errors='replace'))
                            sys.stdout.flush()
                    except (OSError, ValueError):
                        # The terminal is gone, as after a hang-up.
                        detach(signal.SIGHUP, None)
            if finished:
                return process.returncode
            time.sleep(POLL_SECONDS)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
