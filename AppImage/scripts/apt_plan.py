"""The plan of an update of the host, the same for every part of the Monitor.

It is what `apt-get dist-upgrade` would do, which is what the Proxmox update
runs: the packages it upgrades and the new ones it installs, such as a new
kernel. The overview and the health monitor read this one plan, so they count
the same packages.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time

# `Inst name [installed] (new origin [arch])`; a new package has no [installed].
_INST = re.compile(r'^Inst\s+(\S+)\s+(?:\[([^\]]*)\]\s+)?\((\S+)\s+([^\[)]*)')
# What decides the plan: what is installed and what the repositories offer.
_STATE = ('/var/lib/dpkg/status', '/var/lib/apt/lists', '/var/cache/apt/pkgcache.bin', '/var/log/apt/history.log')
# The plan only changes with that state; a long age only bounds a missed change.
MAX_AGE = 6 * 3600
# dpkg rewrites its status file once per package during an upgrade; the plan
# is not taken again more often than this while it moves.
MIN_INTERVAL = 60

_lock = threading.Lock()
_cache: dict = {'stamp': None, 'time': 0.0, 'result': None}


def _stamp():
    values = []
    for path in _STATE:
        try:
            values.append(os.stat(path).st_mtime_ns)
        except OSError:
            values.append(None)
    return tuple(values)


def dry_run() -> subprocess.CompletedProcess:
    """The output of `apt-get dist-upgrade --dry-run`, taken again when apt's
    state changes or after MAX_AGE seconds. A timeout is raised to the caller."""
    with _lock:
        now = time.time()
        stamp = _stamp()
        cached = _cache['result']
        if cached is not None:
            age = now - _cache['time']
            if age < MIN_INTERVAL or (stamp == _cache['stamp'] and age < MAX_AGE):
                return cached
        result = subprocess.run(['apt-get', 'dist-upgrade', '--dry-run'],
                                capture_output=True, text=True, timeout=30)
        _cache.update(stamp=stamp, time=now, result=result)
        return result


def invalidate() -> None:
    """Forget the cached plan, so the next reading takes it again at once."""
    with _lock:
        _cache.update(stamp=None, time=0.0, result=None)


def parse(output: str) -> list[dict]:
    """The packages of a plan: name, the version installed (empty for a new
    package), the new version and the repository it comes from."""
    packages = []
    for line in output.splitlines():
        match = _INST.match(line)
        if match:
            name, installed, version, origin = match.groups()
            packages.append({'name': name, 'installed': (installed or '').strip(), 'version': version,
                             'origin': origin.strip()})
    return sorted(packages, key=lambda item: item['name'])


def packages() -> list[dict]:
    """The packages of the current plan; empty when apt cannot tell."""
    try:
        result = dry_run()
    except (OSError, subprocess.SubprocessError):
        return []
    return parse(result.stdout) if result.returncode == 0 else []
