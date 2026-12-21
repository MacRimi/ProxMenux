"""Containers an OCI manager operation is working on.

An update or a recreation stops, backs up and starts its containers. The OCI
engine marks them while it works and reports the result itself, so their
stop, start and backup notices are part of the operation, not news.
"""
import importlib.util
import os
import re

MARKERS = '/run/proxmenux/oci-operations'
INSTANCES = '/usr/local/share/proxmenux/oci/instances'
# The engine that writes the marks is the one that reads them.
ENGINE = '/usr/local/share/proxmenux/oci/engine/remote/oci_operation_notice.py'
# The last start of an operation is noticed a little after it returned.
GRACE_SECONDS = 180
QUIET_EVENTS = frozenset({
    'vm_start', 'vm_stop', 'vm_shutdown', 'vm_restart',
    'ct_start', 'ct_stop', 'ct_shutdown', 'ct_restart',
    'backup_start', 'backup_complete',
})
_OCI_BACKUP_PATH = '/proxmenux/oci/instances/'


_engine_cache = {}


def _engine():
    stamp = os.stat(ENGINE).st_mtime_ns
    cached = _engine_cache.get(ENGINE)
    if cached is None or cached[0] != stamp:
        spec = importlib.util.spec_from_file_location('proxmenux_oci_operation_notice', ENGINE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cached = _engine_cache[ENGINE] = (stamp, module)
    return cached[1]


def active(vmid, now=None, root=None, grace=GRACE_SECONDS) -> bool:
    """Whether an OCI operation works on the container, waits for its
    recovery, or ended less than `grace` seconds ago."""
    try:
        reader = _engine().active
    except Exception:
        # Without the engine nothing writes marks.
        return False
    return bool(reader(vmid, grace, now, MARKERS if root is None else root, INSTANCES))


def _vmids(event) -> set:
    data = event.data or {}
    found = set()
    for value in (data.get('vmid'), getattr(event, 'entity_id', '')):
        if str(value or '').isdigit():
            found.add(int(value))
    if event.event_type.startswith('backup_'):
        text = ' '.join(str(data.get(key) or '') for key in ('reason', 'pve_message', 'vmname', 'guests'))
        found.update(int(value) for value in re.findall(r'\((\d{3,})\)|vzdump-(?:lxc|qemu)-(\d+)-', text)
                     for value in value if value)
    return found


def quiet(event, root=None) -> bool:
    """Whether the event is a step of a running OCI operation."""
    if event.event_type not in QUIET_EVENTS or event.severity in ('CRITICAL', 'WARNING'):
        return False
    data = event.data or {}
    if event.event_type.startswith('backup_') and any(
            _OCI_BACKUP_PATH in str(data.get(key) or '') for key in ('reason', 'pve_message', 'filename')):
        # The working copy of an update lives in the OCI registry of the host.
        return True
    vmids = _vmids(event)
    return bool(vmids) and all(active(vmid, root=root) for vmid in vmids)
