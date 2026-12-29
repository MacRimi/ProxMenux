"""Small, local task index sample for read-only guest views."""
from bisect import bisect_left
import os
from pathlib import Path
import re

INDEX = Path("/var/log/pve/tasks/index")
_TASK = re.compile(
    rb"UPID:[^: ]+:[0-9A-F]+:[0-9A-F]+:([0-9A-F]{8}):([a-z]+):([0-9]+):[^: ]+: "
    rb"([0-9A-F]{8}) [^\r\n]+\n")
_LXC = {b"vzstart", b"vzstop", b"vzshutdown", b"vzreboot", b"vzrestore", b"vzrollback", b"vzmigrate",
        b"vzsnapshot"}
_BOUNDARIES = {b"vzcreate", b"vzdestroy", b"vzrestore", b"qmcreate", b"qmdestroy", b"qmrestore"}
_VM = {b"qmstart", b"qmstop", b"qmshutdown", b"qmreboot", b"qmreset", b"qmrestore", b"qmrollback", b"qmigrate",
       b"qmsnapshot"}


def tail(path):
    # Read one look-behind byte to discard a truncated first record. Only
    # consume complete lines. Do not query pvesh or open individual task logs.
    with path.open("rb") as source:
        offset = max(0, source.seek(0, os.SEEK_END) - 65536)
        source.seek(max(0, offset - 1))
        data = source.read(65537 if offset else 65536)
    return (data.partition(b"\n")[2] if offset else data).splitlines(keepends=True)


def nearby(vmid, vm, timestamps):
    """Match only completed tasks with an explicit VMID near a real journal timestamp."""
    times = sorted(stamp for stamp in timestamps if stamp is not None)
    if not times:
        return []
    try:
        lines = tail(INDEX)
    except OSError:
        return []
    kinds = _VM if vm else _LXC
    matches = []
    for line in reversed(lines):
        match = _TASK.fullmatch(line)
        if not match or match[3] != str(vmid).encode():
            continue
        kind = match[2]
        start, end = int(match[1], 16), int(match[4], 16)
        # Task records are appended at completion. An older operation may
        # finish after the VMID has been reused, so check its start as well.
        if kind in _BOUNDARIES:
            matches = [task for task in matches if task["start"] >= end]
        if kind == b"vzdump" or kind in kinds:
            index = bisect_left(times, start - 300)
            if start <= end and index < len(times) and times[index] <= end + 300:
                matches.append({"type": kind.decode(), "start": start, "end": end})
        # The same VMID may have been used by another LXC or VM. Never walk
        # past a creation, restore or destruction, even if it ended in error.
        if kind in _BOUNDARIES:
            break
    return matches[:16]
