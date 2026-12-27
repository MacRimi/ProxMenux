"""Read-only guest-agent OS reports for the Monitor's local VM inventory."""

import json
import subprocess
import threading
import time
from typing import NamedTuple

import pve_mirror


class _Report(NamedTuple):
    identity: tuple
    started: float
    name: str | None
    ttl: int


# The existing VM disk worker also owns the OS sweep. A global update
# check can wake it without forcing another round of filesystem queries.
refresh_requested = threading.Event()
_lock = threading.Lock()
_reports = {}
_pending = {}
_started = {}
_refresh_at = 0.0


def request_refresh():
    # Remember requests even when the wakeup coincides with a regular sweep.
    global _refresh_at
    with _lock:
        _refresh_at = time.monotonic()
    refresh_requested.set()


def retain(local_vmids):
    """Prune removed and migrated VMs but keep stopped ones."""
    with _lock:
        for vmid in _reports.keys() - local_vmids:
            _reports.pop(vmid)


def invalidate(vmid, *, keep=False):
    """Supersede a pending read. `keep` retains the report across a stop or
    restart: `cached()` still rejects it if the VM was replaced."""
    with _lock:
        if not keep:
            _reports.pop(vmid, None)
        _pending.pop(vmid, None)


def _identity(vmid, node):
    """Match the local VM, including its restore generation, not just its VMID."""
    try:
        text = pve_mirror.read_guest_config(node, 'qemu', vmid)
    except (OSError, ValueError):
        return None
    props = pve_mirror.config_properties(text or '', ('agent', 'meta', 'vmgenid', 'smbios1'))
    if not pve_mirror.agent_enabled(props.get('agent')):
        return None
    # PVE 9.3 adds uid= to older guests on their next config write.
    ctime = pve_mirror.meta_value(props.get('meta'), 'ctime') or None
    identity = (ctime, props.get('vmgenid'), props.get('smbios1'))
    return (node, identity) if any(identity) else None


def cached(vmid, node):
    """No guest calls, including for a stopped VM with a previous report."""
    with _lock:
        report = _reports.get(vmid)
    if report and report.name and report.identity == _identity(vmid, node):
        return report.name
    return None


def _read_os(vmid):
    try:
        result = subprocess.run(
            ['qm', 'guest', 'cmd', str(vmid), 'get-osinfo'],
            capture_output=True, text=True, timeout=3,
        )
        if result.returncode:
            return None
        info = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if not isinstance(info, dict):
        return None

    def field(key):
        value = info.get(key)
        if isinstance(value, str) and value.isprintable() and len(value) <= 256:
            return value.strip()
        return ''

    name = field('name')
    pretty = field('pretty-name')
    if pretty:
        return pretty
    return f"{name} {field('version-id')}".strip() if name else None


def refresh(vmid, node, *, force=False):
    """Only called off the request path. Do not query an unavailable agent every cycle.

    Returns True after a successful read, False when a later attempt can
    succeed, and None when the VM cannot be queried.
    """
    started = time.monotonic()
    identity = _identity(vmid, node)
    if not identity:
        invalidate(vmid)
        return None
    if not pve_mirror.qemu_running(vmid):
        return None
    with _lock:
        old = _reports.get(vmid)
        if (not force and old and old.identity == identity
                and old.started >= _refresh_at and started - old.started < old.ttl):
            return True
        token = _pending[vmid] = object()

    name = _read_os(vmid)
    current = _identity(vmid, node)
    with _lock:
        # A lifecycle event or a newer refresh supersedes a slow response.
        if _pending.get(vmid) is not token:
            return False
        _pending.pop(vmid)
        if identity != current:
            _reports.pop(vmid, None)
            return False
        if name:
            _reports[vmid] = _Report(identity, started, name, 86400)
            return True
        # At VM start the agent may not be ready. Retry on the next regular
        # sweep, then back off for an hour on sustained failure. A transient
        # failure keeps the last name read from this same VM.
        old = _reports.get(vmid)
        kept = old.name if old and old.identity == identity else None
        _reports[vmid] = _Report(identity, started, kept, 0 if force else 3600)
        return False


def refresh_started(vmid, node, *, attempts=8, delay=10):
    """After a start the agent answers some seconds later. Bounded retries;
    a later start of the same VM replaces this loop."""
    token = object()
    with _lock:
        _started[vmid] = token
    try:
        for attempt in range(attempts):
            if attempt:
                time.sleep(delay)
            with _lock:
                if _started.get(vmid) is not token:
                    return
            if refresh(vmid, node, force=True) is not False:
                return
    finally:
        with _lock:
            if _started.get(vmid) is token:
                del _started[vmid]
