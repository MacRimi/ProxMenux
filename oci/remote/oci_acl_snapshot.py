#!/usr/bin/env python3
"""Save the access rules of a host directory before an installation grants
its container access, and put them back on rollback.

The container may have replaced anything inside the directory by then. Each
saved entry is reached one component at a time without following a symbolic
link, and its rules are put back only on the same file it was saved from:
same type, device, inode, owner and group. setfacl gets the opened file as
/proc/self/fd/N, so nothing is resolved by path once it has been checked.

  getfacl -R -P -p -n -- SOURCE | oci_acl_snapshot.py save SOURCE SNAPSHOT
  oci_acl_snapshot.py restore SOURCE SNAPSHOT
"""
import errno
import gzip
import os
import re
import stat
import subprocess
import sys

FILE = b"# file: "
IDENTITY = b"# identity: "
DROPPED = (b"# owner: ", b"# group: ")
OPEN_FLAGS = getattr(os, "O_PATH", os.O_RDONLY | os.O_NONBLOCK) | os.O_NOFOLLOW | os.O_CLOEXEC
FD_PATH = "/proc/self/fd/{}" if os.path.isdir("/proc/self/fd") else "/dev/fd/{}"
# Files opened at once for one setfacl run.
BATCH = 256


def unquote(value):
    return re.sub(rb"\\([0-7]{3})", lambda match: bytes([int(match.group(1), 8) & 0xFF]), value)


def entries(lines):
    """The entries of a getfacl listing: its path and its lines."""
    current = None
    for line in lines:
        line = line.rstrip(b"\n")
        if line.startswith(FILE):
            if current:
                yield current
            current = [unquote(line[len(FILE):]), [line]]
        elif not line:
            if current:
                yield current
            current = None
        elif current is not None:
            current[1].append(line)
    if current:
        yield current


def components(source, path):
    """The names below SOURCE that lead to PATH, or None outside it."""
    if path == source:
        return []
    if not path.startswith(source + b"/"):
        return None
    names = [name for name in path[len(source) + 1:].split(b"/") if name]
    if any(name in (b".", b"..") for name in names):
        return None
    return names


def identity(info):
    return b"%o %d %d %d %d" % (stat.S_IFMT(info.st_mode), info.st_dev, info.st_ino, info.st_uid, info.st_gid)


def normalized(source):
    source = os.fsencode(source)
    return source.rstrip(b"/") or b"/"


def save(source, snapshot, listing):
    source = normalized(source)
    written = 0
    with gzip.open(snapshot, "wb") as out:
        for path, lines in entries(listing):
            if components(source, path) is None:
                continue
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode):
                continue
            kept = [lines[0], IDENTITY + identity(info)]
            kept += [line for line in lines[1:] if not line.startswith(DROPPED + (IDENTITY,))]
            out.write(b"\n".join(kept) + b"\n\n")
            written += 1
    return 0 if written else 1


def open_entry(root, names, cache):
    """The entry reached from ROOT through NAMES, no link followed."""
    parent = root
    for depth, name in enumerate(names):
        last = depth == len(names) - 1
        key = tuple(names[:depth + 1])
        if not last and key in cache:
            parent = cache[key]
            continue
        flags = OPEN_FLAGS if last else OPEN_FLAGS | os.O_DIRECTORY
        descriptor = os.open(name, flags, dir_fd=parent)
        if last:
            return descriptor
        cache[key] = descriptor
        parent = descriptor
    return os.dup(root)


def apply(batch, setfacl):
    listing = b"".join(text for _, text in batch)
    result = subprocess.run([setfacl, "--restore=-"], input=listing,
                            pass_fds=[descriptor for descriptor, _ in batch],
                            stdout=subprocess.DEVNULL, check=False)
    return result.returncode == 0


def restore(source, snapshot, setfacl="setfacl"):
    source = normalized(source)
    try:
        root = os.open(source, OPEN_FLAGS | os.O_DIRECTORY)
    except OSError as error:
        print(f"{os.fsdecode(source)}: {error.strerror}", file=sys.stderr)
        return 1
    status, skipped = 0, 0
    batch, cache = [], {}

    def flush():
        nonlocal status
        if batch and not apply(batch, setfacl):
            status = 1
        for descriptor in [descriptor for descriptor, _ in batch] + list(cache.values()):
            os.close(descriptor)
        batch.clear()
        cache.clear()

    try:
        with gzip.open(snapshot, "rb") as listing:
            for path, lines in entries(listing):
                names = components(source, path)
                saved = next((line[len(IDENTITY):] for line in lines if line.startswith(IDENTITY)), None)
                if names is None or saved is None:
                    skipped += 1
                    continue
                try:
                    descriptor = open_entry(root, names, cache)
                except OSError as error:
                    if error.errno != errno.ENOENT:
                        print(f"{os.fsdecode(path)}: {error.strerror}, left as it is", file=sys.stderr)
                    skipped += 1
                    continue
                if identity(os.fstat(descriptor)) != saved:
                    os.close(descriptor)
                    print(f"{os.fsdecode(path)}: replaced since its rules were saved, left as it is",
                          file=sys.stderr)
                    skipped += 1
                    continue
                text = [FILE + FD_PATH.format(descriptor).encode()]
                text += [line for line in lines[1:] if not line.startswith(IDENTITY)]
                batch.append((descriptor, b"\n".join(text) + b"\n\n"))
                if len(batch) + len(cache) >= BATCH:
                    flush()
            flush()
    except (OSError, EOFError) as error:
        print(f"{snapshot}: {error}", file=sys.stderr)
        status = 1
    finally:
        flush()
        os.close(root)
    if skipped:
        print(f"{skipped} saved entries of {os.fsdecode(source)} were not put back", file=sys.stderr)
    return status


def main(argv):
    if len(argv) == 4 and argv[1] == "save":
        return save(argv[2], argv[3], sys.stdin.buffer)
    if len(argv) == 4 and argv[1] == "restore":
        return restore(argv[2], argv[3])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
