#!/usr/bin/env python3
"""The content an image keeps in a path it declares as a volume, when the
installation left that path in the root filesystem: taken from the old
container and put in the same place of the new one before its first start,
as Docker keeps the anonymous volumes of a container it recreates."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

TAR = ('tar', '--numeric-owner', '--xattrs', '--xattrs-include=*', '--acls')


def components(path):
    parts = [part for part in str(path).split('/') if part]
    if not parts or any(part in ('.', '..') for part in parts):
        raise ValueError(f'Invalid path: {path}')
    return parts


def kept(rootfs, path):
    """Whether the old root filesystem holds something at the path: a regular
    file or a directory with content, reached without following any link the
    container could have placed on the way."""
    parts = components(path)
    current = Path(rootfs)
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            return False
        last = index == len(parts) - 1
        if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or last and stat.S_ISREG(info.st_mode)):
            raise ValueError(f'The content of {path} cannot be read safely')
    # An empty directory holds nothing: the new image keeps what it ships there.
    if stat.S_ISREG(info.st_mode):
        return True
    with os.scandir(current) as entries:
        return any(entries)


def size(rootfs, paths):
    """About the bytes archiving the paths writes: a header for each entry and
    each regular file rounded up to the blocks of the archive. Links are not
    followed."""
    block = 512
    total = 0
    for path in paths:
        if not kept(rootfs, path):
            continue
        top = Path(rootfs, *components(path))
        for directory, folders, files in os.walk(top):
            for entry in (directory, *(os.path.join(directory, name) for name in files)):
                try:
                    info = os.lstat(entry)
                except FileNotFoundError:
                    continue
                total += block
                if stat.S_ISREG(info.st_mode):
                    total += -(-info.st_size // block) * block
            # A link to a folder is listed with the folders and not entered.
            total += block * sum(1 for name in folders if os.path.islink(os.path.join(directory, name)))
        if top.is_file():
            total += block + -(-top.stat().st_size // block) * block
    return total


def save(rootfs, paths, archive):
    """Archive the content of the paths with their owners, permissions,
    extended attributes and ACLs. Returns the paths archived."""
    present = [path for path in paths if kept(rootfs, path)]
    if not present:
        return []
    os.close(os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    subprocess.run([*TAR, '-C', str(rootfs), '-cpf', str(archive), '--',
                    *('./' + '/'.join(components(path)) for path in present)],
                   check=True, stdin=subprocess.DEVNULL, capture_output=True)
    return present


def restore(rootfs, archive, paths, volumes=()):
    """Replace what the new image ships at each path with the archived
    content. Missing parents are created for root of the container. A path
    a new volume of the container is mounted on (`volumes`) is not removed:
    the content goes into that volume, which must hold nothing yet but the
    folder its filesystem makes."""
    root = Path(rootfs)
    owner = os.lstat(root)
    volumes = {'/' + '/'.join(components(volume)) for volume in volumes}
    for path in paths:
        parts = components(path)
        current = root
        for part in parts[:-1]:
            current = current / part
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                os.mkdir(current, 0o755)
                os.lchown(current, owner.st_uid, owner.st_gid)
                continue
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError(f'The new image has a link or a file on the way to {path}')
        target = current / parts[-1]
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            continue
        if '/' + '/'.join(parts) in volumes:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError(f'The volume of {path} is not mounted on a folder')
            with os.scandir(target) as entries:
                if any(entry.name != 'lost+found' for entry in entries):
                    raise ValueError(f'The new volume of {path} already holds data')
            continue
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(target)
        else:
            target.unlink()
    subprocess.run([*TAR, '-C', str(root), '-xpf', str(archive)],
                   check=True, stdin=subprocess.DEVNULL, capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    put = sub.add_parser('restore')
    put.add_argument('rootfs', type=Path)
    put.add_argument('deployment', type=Path)
    args = parser.parse_args()
    try:
        deployment = json.loads(args.deployment.read_text())
        carry = deployment.get('transaction_rootfs_carry')
        if carry:
            restore(args.rootfs, carry['archive'], carry['paths'],
                    [mount['container_path'] for mount in deployment.get('mounts') or []])
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        print(f'rootfs carry: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
