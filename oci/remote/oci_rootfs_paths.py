#!/usr/bin/env python3
"""Paths inside the root filesystem of a container, as the host writes them.

The installer writes files of the image from the host, as root. A link the
image ships, such as /etc/hosts -> /etc/shadow or /config -> /etc, would make
that write land on a file of the host. Each path is resolved here the way the
container sees it: a link is followed inside the root filesystem, never out
of it, and the result names no link at all.
"""
from __future__ import annotations

import argparse
import os
import stat
import sys

MAX_LINKS = 40


def resolve(rootfs, path, follow_last=True):
    """The host path of `path` inside `rootfs`, with every link on the way
    followed inside it. With `follow_last` false a link in the last place is
    left as it is, for the caller to refuse. Components that do not exist yet
    are kept as they are. Raises ValueError for a path that goes through a
    file or through too many links."""
    if not isinstance(path, str) or not path.startswith('/') or '\0' in path:
        raise ValueError(f'Invalid container path: {path!r}')
    pending = [part for part in path.split('/') if part not in ('', '.')]
    resolved = []
    links = 0
    while pending:
        name = pending.pop(0)
        if name == '..':
            if resolved:
                resolved.pop()
            continue
        candidate = os.path.join(rootfs, *resolved, name)
        last = not pending
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            resolved.append(name)
            continue
        if stat.S_ISLNK(info.st_mode) and (follow_last or not last):
            links += 1
            if links > MAX_LINKS:
                raise ValueError(f'Too many links in the container path: {path}')
            target = os.readlink(candidate)
            if target.startswith('/'):
                resolved = []
            pending = [part for part in target.split('/') if part not in ('', '.')] + pending
            continue
        if not last and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f'The container path goes through a file: {path}')
        resolved.append(name)
    return os.path.join(rootfs, *resolved) if resolved else rootfs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    command = sub.add_parser('resolve')
    command.add_argument('rootfs')
    command.add_argument('path')
    command.add_argument('--no-follow-last', action='store_true')
    args = parser.parse_args(argv)
    try:
        print(resolve(args.rootfs, args.path, not args.no_follow_last))
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
