#!/usr/bin/env python3
"""How much of a backup is written, checked or restored, while it runs.

These steps last as long as the data they copy, so they have no time limit
and the line of the step shows their percentage. vzdump and pct say nothing
until they end: what they have done is read from their own processes."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import time

import oci_ui

PROC = Path('/proc')
# A step that ends before this shows nothing.
FROM_SECONDS = 2
STOP_SECONDS = 5


def copies_data(args):
    return bool(args) and (args[0] == 'vzdump' or tuple(args[:2]) == ('pct', 'restore')
                           or args[0] in ('zstd', 'gzip') and '-t' in args[1:])


def family(pid):
    """A process and everything it started: [(pid, name)]."""
    children, names = {}, {}
    for entry in PROC.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            # The name is in parentheses and may hold any character.
            name, _, rest = (entry / 'stat').read_text(errors='replace').partition('(')[2].rpartition(')')
            children.setdefault(int(rest.split()[1]), []).append(int(entry.name))
        except (OSError, ValueError, IndexError):
            continue
        names[int(entry.name)] = name
    found, pending = [], [pid]
    while pending:
        current = pending.pop()
        if current in names:
            found.append((current, names[current]))
        pending += children.get(current, [])
    return found


def archived(pid):
    """The bytes the tar of a backup has written, before they are compressed."""
    done = 0
    for process, name in family(pid):
        if name != 'tar':
            continue
        try:
            for line in (PROC / str(process) / 'io').read_text().splitlines():
                if line.startswith('wchar:'):
                    done = max(done, int(line.split()[1]))
        except (OSError, ValueError):
            continue
    return done


def position(pid, path):
    """How far a file is read by the process that has it open."""
    path, done = os.path.realpath(path), 0
    for process, _ in family(pid):
        try:
            for descriptor in (PROC / str(process) / 'fd').iterdir():
                if os.readlink(descriptor) == path:
                    info = (PROC / str(process) / 'fdinfo' / descriptor.name).read_text()
                    done = max(done, int(info.split('pos:', 1)[1].split()[0]))
        except (OSError, ValueError, IndexError):
            continue
    return done


def line(step, done, total):
    # The data in use is an estimate of what the archive takes.
    return oci_ui.fit(step, f' {min(done * 100 // total, 99)}%')


def run(args, in_use, umask=-1):
    """Like subprocess.run capturing the output, showing the percentage
    of the step on screen. `in_use(vmid)` tells the data a backup holds."""
    step = oci_ui.current_step()
    label = step
    if args[0] == 'vzdump':
        total, read = in_use(args[1]), archived
    else:
        archive = str(args[3] if args[0] == 'pct' else args[-1])
        total, read = os.path.getsize(archive), lambda pid: position(pid, archive)
        if args[0] != 'pct':
            label = oci_ui.translate('Verifying the backups...')
    shown, started = False, time.monotonic()
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True,
                          umask=umask) as process:
        try:
            while True:
                try:
                    output, errors = process.communicate(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    waited = time.monotonic() - started >= FROM_SECONDS
                    done = read(process.pid) if step and total and waited else 0
                    if done:
                        oci_ui.msg_step(line(label, done, total))
                        shown = True
        except BaseException:
            # A Ctrl-C reaches vzdump and pct too: they need a moment to stop
            # the work they gave to another session.
            try:
                process.wait(timeout=STOP_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            finally:
                process.kill()
            raise
    if shown:
        oci_ui.msg_step(step)
    return subprocess.CompletedProcess(args, process.returncode, output, errors)
