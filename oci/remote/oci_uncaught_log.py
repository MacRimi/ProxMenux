#!/usr/bin/env python3
"""The last lines of the s6-overlay log of a running container.

An image started by s6-overlay, as LinuxServer images are, writes what its
services print to /run/uncaught-logs/current when its console is a terminal,
and nothing to the console. A first start that does not come up is explained
there, and the file goes with the container once a recovery destroys it.

It is read from the host through the init process of the container. s6-overlay
creates the file and its directory itself, so each part of the path is opened
as it is, and a link at any part, or a file on another filesystem than its
directory, gives nothing: host root never reads what the container points to.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys

PATH = '/run/uncaught-logs/current'
LINES = 60
LIMIT = 256 * 1024
LINE_LIMIT = 500
HEADER = f'Last messages of the s6-overlay log ({PATH}):'
CONTROL = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]|[\x00-\x08\x0b-\x1f\x7f]')


def running_pid(vmid):
    try:
        result = subprocess.run(['lxc-info', '-n', str(int(vmid)), '-pH'], capture_output=True,
                                text=True, timeout=15, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    pid = result.stdout.strip()
    return int(pid) if result.returncode == 0 and pid.isdigit() and int(pid) > 1 else None


def _open_inside(root, path):
    """A descriptor of the regular file at `path` inside `root`, or None.
    No part of the path may be a link, and below its first directory, which
    may be a mount such as /run, every part must be on the filesystem of its
    parent."""
    parts = [part for part in path.split('/') if part]
    if not parts or any(part in ('.', '..') for part in parts):
        return None
    current = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    device = None
    try:
        for part in parts[:-1]:
            following = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                dir_fd=current)
            os.close(current)
            current = following
            found = os.fstat(current).st_dev
            if device is not None and found != device:
                return None
            device = found
        # A device or a pipe is not even opened.
        if not stat.S_ISREG(os.stat(parts[-1], dir_fd=current, follow_symlinks=False).st_mode):
            return None
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=current)
    finally:
        os.close(current)
    found = os.fstat(fd)
    if (not stat.S_ISREG(found.st_mode) or found.st_size <= 0
            or (device is not None and found.st_dev != device)):
        os.close(fd)
        return None
    return fd


def read_tail(root, count=LINES, path=PATH):
    """The last `count` lines of the file at `path` inside `root`; nothing
    when it is not there or cannot be read safely."""
    try:
        fd = _open_inside(root, path)
    except (OSError, ValueError):
        return []
    if fd is None:
        return []
    with os.fdopen(fd, 'rb') as source:
        try:
            size = os.fstat(source.fileno()).st_size
            start = max(0, size - LIMIT)
            source.seek(start)
            data = source.read(LIMIT)
        except OSError:
            return []
    text = data.decode('utf-8', errors='replace')
    lines = text.split('\n')
    if start:
        lines = lines[1:]
    cleaned = [CONTROL.sub('', line.replace('\t', ' ')).rstrip()[:LINE_LIMIT] for line in lines]
    return [line for line in cleaned if line.strip()][-count:]


def tail(vmid, count=LINES):
    """The last lines of the s6-overlay log of a running container; nothing
    when it is stopped or its image does not use s6-overlay."""
    pid = running_pid(vmid)
    return read_tail(f'/proc/{pid}/root', count) if pid else []


def report(vmid, write, count=LINES):
    """Write the last lines, under a header, one call of `write` per line."""
    lines = tail(vmid, count)
    if lines:
        write(HEADER)
        for line in lines:
            write('  ' + line)
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int)
    parser.add_argument('--lines', type=int, default=LINES)
    args = parser.parse_args(argv)
    report(args.vmid, print, max(1, min(args.lines, 1000)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
