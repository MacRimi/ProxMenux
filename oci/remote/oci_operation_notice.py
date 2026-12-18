#!/usr/bin/env python3
"""What the Monitor is told about an update or a recreation.

While the operation runs, every container it touches is stopped, backed up
and started again. Those steps belong to the operation, so the containers are
marked for the Monitor to keep their stop, start and backup notices to itself,
and one notification with the result is sent when it ends.

`active` is the only reader of the marks: the Monitor loads it from here.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import socket
import ssl
import time
import urllib.request

MARKERS = Path('/run/proxmenux/oci-operations')
INSTANCES = Path('/usr/local/share/proxmenux/oci/instances')
PROC = Path('/proc')
# A mark is never trusted for longer, whatever its process.
LIMIT = 6 * 3600
ENDPOINTS = ('http://127.0.0.1:8008/api/internal/oci-event', 'https://127.0.0.1:8008/api/internal/oci-event')
# Written by the Monitor, readable only by root: it proves the event comes
# from this host and not through a proxy.
TOKEN = Path('/run/proxmenux/monitor-internal.token')
TOKEN_HEADER = 'X-ProxMenux-Internal-Token'


def _token():
    try:
        return TOKEN.read_text().strip()
    except OSError:
        return ''


def _write(vmid, data):
    try:
        MARKERS.mkdir(parents=True, exist_ok=True)
        path = MARKERS / str(int(vmid))
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data))
        temporary.replace(path)
    except OSError:
        pass


def _start_time(pid):
    """When the process started, in clock ticks since boot: a PID that
    another process took again, or a process that died and waits to be
    reaped, does not keep the mark alive."""
    try:
        fields = (PROC / str(int(pid)) / 'stat').read_text().rsplit(')', 1)[1].split()
        return None if fields[0] in ('Z', 'X') else int(fields[19])
    except (OSError, ValueError, IndexError, TypeError):
        return None


def _record(instances, vmid):
    try:
        value = json.loads((instances / str(int(vmid)) / 'oci-compose.json').read_text())
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _pending(instances, vmid):
    """The record of the container, or of the main container of its
    application, holds a transaction that waits for its recovery."""
    vmid = int(vmid)
    record = _record(instances, vmid)
    if record.get('pending_transaction') or record.get('pending_stack_transaction'):
        return True
    member = record.get('stack_member')
    primary = member.get('primary_vmid') if isinstance(member, dict) else None
    return primary not in (None, vmid) and bool(_record(instances, primary).get('pending_stack_transaction'))


def active(vmid, grace=0, now=None, markers=None, instances=None):
    """Whether an operation works on the container: the process that marked
    it still runs, or its recovery is pending, also after an operation or a
    recovery that ended without completing it. A mark that ended counts
    `grace` seconds more."""
    markers = MARKERS if markers is None else Path(markers)
    instances = INSTANCES if instances is None else Path(instances)
    now = time.time() if now is None else now
    try:
        mark = json.loads((markers / str(int(vmid))).read_text())
        if mark.get('ended') is not None and 0 <= now - float(mark['ended']) < grace:
            return True
        if not 0 <= now - float(mark.get('started') or 0) < LIMIT:
            return False
        process = (mark.get('process') or {}) if mark.get('ended') is None else {}
        start = process.get('start')
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    if start is not None and _start_time(process.get('pid')) == start:
        return True
    return _pending(instances, vmid)


def running(vmid, markers=None):
    """Whether an operation that has not ended marked the container and its
    process still runs."""
    markers = MARKERS if markers is None else Path(markers)
    try:
        mark = json.loads((markers / str(int(vmid))).read_text())
        if mark.get('ended') is not None or not 0 <= time.time() - float(mark.get('started') or 0) < LIMIT:
            return False
        process = mark.get('process') or {}
        start = process.get('start')
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return start is not None and _start_time(process.get('pid')) == start


def process(pid=None):
    """A process as it can be recognised later: its PID and when it started."""
    pid = os.getpid() if pid is None else int(pid)
    return {'pid': pid, 'start': _start_time(pid)}


def alive(owner):
    """Whether the process `process()` described still runs."""
    try:
        return owner['start'] is not None and _start_time(owner['pid']) == owner['start']
    except (KeyError, TypeError):
        return False


def begin(vmids):
    started = time.time()
    owner = process()
    for vmid in vmids:
        _write(vmid, {'started': started, 'ended': None, 'process': owner})


def end(vmids):
    # The notices of the last start can arrive after the operation returned;
    # the Monitor keeps the mark for a short while after `ended`.
    ended = time.time()
    for vmid in vmids:
        _write(vmid, {'started': ended, 'ended': ended})


def notify(event, data):
    """Best effort: the operation never depends on the Monitor answering."""
    payload = json.dumps({'event': event, 'hostname': socket.gethostname(), **data}).encode()
    headers = {'Content-Type': 'application/json', TOKEN_HEADER: _token()}
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    for url in ENDPOINTS:
        request = urllib.request.Request(url, data=payload, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5, context=context if url.startswith('https') else None):
                return True
        except (OSError, ValueError):
            continue
    return False


@contextlib.contextmanager
def resumed(vmids):
    """Mark the containers for the length of a recovery: it takes over the
    marks of the operation it resumes and ends them however it goes."""
    vmids = [int(vmid) for vmid in vmids]
    begin(vmids)
    try:
        yield
    finally:
        end(vmids)


@contextlib.contextmanager
def operation(vmids, kind, application, primary=None):
    """Mark the containers for the length of an operation and report how it
    ended. `kind` is 'update', 'modify' or 'recreate'."""
    vmids = [int(vmid) for vmid in vmids]
    data = {'app_name': str(application), 'vmid': int(primary if primary is not None else vmids[0]),
            'containers': ', '.join(f'CT {vmid}' for vmid in vmids)}
    begin(vmids)
    try:
        yield
    except BaseException as error:
        end(vmids)
        notify(f'oci_{kind}_failed', {**data, 'reason': str(error) or type(error).__name__})
        raise
    end(vmids)
    notify(f'oci_{kind}_completed', data)
