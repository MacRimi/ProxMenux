"""
ProxMenux Notification Event Watchers
Detects Proxmox events from journald, PVE task log, and health monitor.

Architecture:
- JournalWatcher: Real-time stream of journald for critical events
- TaskWatcher: Real-time tail of /var/log/pve/tasks/index for VM/CT/backup events
- PollingCollector: Periodic poll of health_persistence pending notifications

All watchers put events into a shared Queue consumed by NotificationManager.

Author: MacRimi
"""

import os
import re
import json
import time
import hashlib
import socket
import sqlite3
import subprocess
import threading
from queue import Queue
from typing import Optional, Dict, Any, Tuple, Callable
from pathlib import Path

import native_app_discovery as native
from proxmox_known_errors import (OOM_GROUP_RE, OOM_KILLED_RE, OOM_NO_KILL_RE, OOM_REPORT_RE, OOM_START_RE,
                                  analyze_oom_event, format_oom_diagnosis, oom_event_id, oom_victim)
from hardware_monitor import SUPPLY_VOLTAGE_ERROR_KEY


# ─── Shared State for Cross-Watcher Coordination ──────────────────

# ─── Startup Grace Period ────────────────────────────────────────────────────
# Import centralized startup grace management
# This provides a single source of truth for all grace period logic
import startup_grace
import journal_search

# Serializes JournalWatcher emits: held cluster events fire from a timer.
_JOURNAL_EMIT_LOCK = threading.RLock()


class _SharedState:
    """Wrapper around centralized startup_grace module for backwards compatibility.
    
    All grace period logic is now in startup_grace.py for consistency across:
    - notification_events.py (this file)
    - health_monitor.py
    - flask_server.py
    """
    
    def mark_shutdown(self):
        """Called when system_shutdown or system_reboot is detected."""
        startup_grace.mark_shutdown()
    
    def is_host_shutting_down(self) -> bool:
        """Check if we're within the shutdown grace period."""
        return startup_grace.is_host_shutting_down()
    
    def is_startup_period(self) -> bool:
        """Check if we're within the startup VM aggregation period (3 min)."""
        return startup_grace.is_startup_vm_period()
    
    def is_startup_health_grace(self) -> bool:
        """Check if we're within the startup health grace period (5 min)."""
        return startup_grace.is_startup_health_grace()
    
    def add_startup_vm(self, vmid: str, vmname: str, vm_type: str):
        """Record a VM/CT start during startup period for later aggregation."""
        startup_grace.add_startup_vm(vmid, vmname, vm_type)
    
    def get_and_clear_startup_vms(self) -> list:
        """Get all recorded startup VMs and clear the list."""
        return startup_grace.get_and_clear_startup_vms()
    
    def has_startup_vms(self) -> bool:
        """Check if there are any startup VMs recorded."""
        return startup_grace.has_startup_vms()
    
    def was_startup_aggregated(self) -> bool:
        """Check if startup aggregation already happened."""
        return startup_grace.was_startup_aggregated()


# Global shared state instance
_shared_state = _SharedState()


# ─── Event Object ─────────────────────────────────────────────────

# Every occurrence of these event types is its own notification, sent at once:
# no dedup window, cooldown, burst grouping or group rate limit holds it back.
UNTHROTTLED_EVENTS = frozenset({'auth_fail'})


class NotificationEvent:
    """Represents a detected event ready for notification dispatch.
    
    Fields:
        event_type:   Taxonomy key (e.g. 'vm_fail', 'auth_fail', 'split_brain')
        severity:     INFO | WARNING | CRITICAL
        data:         Payload dict with context (hostname, vmid, reason, etc.)
        source:       Origin: journal | tasks | health | proxmox_hook | cli | api | polling
        entity:       What is affected: node | vm | ct | storage | disk | network | cluster | user
        entity_id:    Specific identifier (vmid, IP, device, pool, interface, etc.)
        raw:          Original payload (webhook JSON or log line), optional
        fingerprint:  Stable dedup key: hostname:entity:entity_id:event_type
        event_id:     Short hash of fingerprint for correlation
        ts_epoch:     time.time() at creation
        ts_monotonic: time.monotonic() at creation (drift-safe for cooldown)
    """
    
    __slots__ = (
        'event_type', 'severity', 'data', 'timestamp', 'source',
        'entity', 'entity_id', 'raw',
        'fingerprint', 'event_id', 'ts_epoch', 'ts_monotonic',
    )
    
    def __init__(self, event_type: str, severity: str = 'INFO',
                 data: Optional[Dict[str, Any]] = None,
                 source: str = 'watcher',
                 entity: str = 'node', entity_id: str = '',
                 raw: Any = None):
        self.event_type = event_type
        self.severity = severity
        self.data = data or {}
        self.source = source
        self.entity = entity
        self.entity_id = entity_id
        self.raw = raw
        self.ts_epoch = time.time()
        self.ts_monotonic = time.monotonic()
        self.timestamp = self.ts_epoch  # backward compat
        
        # Build fingerprint for dedup/cooldown
        hostname = self.data.get('hostname', _hostname())
        if entity_id:
            fp_base = f"{hostname}:{entity}:{entity_id}:{event_type}"
        else:
            # When entity_id is empty, include a hash of title/body for uniqueness
            reason = self.data.get('reason', self.data.get('title', ''))
            stable_extra = hashlib.md5(reason.encode(errors='replace')).hexdigest()[:8] if reason else ''
            fp_base = f"{hostname}:{entity}:{event_type}:{stable_extra}"
        self.fingerprint = fp_base
        self.event_id = hashlib.md5(fp_base.encode()).hexdigest()[:12]
    
    def __repr__(self):
        return f"NotificationEvent({self.event_type}, {self.severity}, fp={self.fingerprint[:40]})"


class SnapshotBatch(NotificationEvent):
    """One bounded, deterministic inventory per poll, with a delivery receipt."""

    def __init__(self, hostname, rows):
        # Leave additional snapshots for the next poll rather than truncating
        # the inventory or consuming all the Storage notification slots.
        self.keys = tuple(sorted(rows)[:12])
        self.delivered = None  # Only the dispatcher sets this, after its DB commit.
        batch_id = hashlib.sha256('\n'.join(self.keys).encode()).hexdigest()
        data = {'hostname': hostname, 'snapshots': [rows[key] for key in self.keys]}
        super().__init__('guest_snapshot_old', 'WARNING', data, source='health',
                         entity='storage', entity_id=batch_id)


_HOSTNAME_CACHE: Dict[str, Any] = {'value': None, 'ts': 0.0}
_HOSTNAME_CACHE_TTL = 5.0  # seconds


def _hostname() -> str:
    """Get display hostname for notifications.

    Returns the custom display name from notification settings if configured,
    otherwise falls back to the system FQDN (NOT truncated at the first dot —
    a host called ``px.seeindustry.com`` is rendered in full so multi-host
    deployments stay distinguishable).

    Reads are cached for ~5 s so a burst of events (~tens per cycle) doesn't
    hit the SQLite settings table on every call. The TTL is short enough that
    a freshly-saved alias takes effect within seconds without restarting the
    service — fixes the original behaviour where `self._hostname = _hostname()`
    was cached in `__init__` and never refreshed.
    """
    now = time.time()
    cached = _HOSTNAME_CACHE.get('value')
    if cached is not None and (now - _HOSTNAME_CACHE['ts']) < _HOSTNAME_CACHE_TTL:
        return cached

    resolved = ''
    # Try to read custom display name from notification settings
    try:
        db_path = Path('/usr/local/share/proxmenux/health_monitor.db')
        if db_path.exists():
            conn = sqlite3.connect(str(db_path), timeout=5)
            conn.execute('PRAGMA busy_timeout=3000')
            cursor = conn.cursor()
            cursor.execute(
                "SELECT setting_value FROM user_settings WHERE setting_key = ?",
                ('notification.hostname',)
            )
            row = cursor.fetchone()
            conn.close()
            if row and row[0] and row[0].strip():
                resolved = row[0].strip()
    except Exception:
        pass  # Fall back to system hostname

    if not resolved:
        # Use FULL FQDN — never truncate at the first dot. The previous
        # `.split('.')[0]` produced misleading bare labels like "px" when the
        # alias was missing or unreadable, with no way for the operator to
        # tell which of their `px.*.example.com` nodes the notification came
        # from. The Display Name (alias) remains the recommended override.
        try:
            resolved = socket.gethostname()
        except Exception:
            resolved = 'proxmox'

    _HOSTNAME_CACHE['value'] = resolved
    _HOSTNAME_CACHE['ts'] = now
    return resolved


def _new_post_install_update_versions(
    updates: list[dict[str, Any]],
    notified_versions: dict[str, set[str]],
) -> dict[str, str]:
    """Return only optimization versions that have never been announced."""
    available: dict[str, str] = {}
    for update in updates:
        key = str(update.get('key', '') or '').strip()
        version = str(update.get('available_version', '') or '').strip()
        if key and version and version not in notified_versions.get(key, set()):
            available[key] = version
    return available


_DEVICE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,63}')
_SMART_ATTRIBUTE_CHANGE = re.compile(r'SMART (Usage|Prefailure) Attribute: .* changed from')


def capture_journal_context(keywords: list, lines: int = 30,
                            since: str = "5 minutes ago") -> str:
    """Capture relevant journal lines for AI context enrichment.
    
    Searches recent journald entries for lines matching any of the
    provided keywords and returns them for AI analysis.
    
    Args:
        keywords: List of terms to filter (e.g., ['sdh', 'ata8', 'I/O error'])
        lines: Maximum number of lines to return (default: 30)
        since: Time window for journalctl (default: "5 minutes ago")
        
    Returns:
        Filtered journal output as string, or empty string if none found
        
    Example:
        context = capture_journal_context(
            keywords=['sdh', 'ata8', 'exception'],
            lines=30
        )
    """
    # smartd logs every change of a normalized attribute value ("SMART
    # Usage Attribute: 194 Temperature_Celsius changed from 61 to 62"):
    # routine readings, not evidence of a fault.
    return journal_search.matching_lines(keywords, since, lines, exclude=_SMART_ATTRIBUTE_CHANGE)


# Errors fstrim reports for a filesystem whose device cannot discard.
_FSTRIM_UNSUPPORTED = ('remote i/o error', 'operation not supported', 'inappropriate ioctl for device')


def _fstrim_failed_only_unsupported() -> bool:
    """True when every filesystem the last fstrim run failed on cannot discard."""
    try:
        output = subprocess.run(
            ['journalctl', '-u', 'fstrim.service', '--since', '-15min', '-o', 'cat', '--no-pager'],
            capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    failures = [line.lower() for line in output.splitlines() if 'fitrim ioctl failed' in line.lower()]
    return bool(failures) and all(any(text in line for text in _FSTRIM_UNSUPPORTED) for line in failures)


def _service_output(unit: str, invocation: str = '') -> list:
    """The last lines a failed service wrote itself, which usually say why it
    stopped. systemd's own lines about the unit are left out."""
    if invocation and re.fullmatch(r'[0-9a-f]{32}', invocation):
        selector = [f'_SYSTEMD_INVOCATION_ID={invocation}']
    else:
        selector = ['-u', unit, '--since', '-5min']
    try:
        output = subprocess.run(
            ['journalctl', *selector, '-o', 'json', '-n', '20', '--no-pager'],
            capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    lines = []
    for raw in output.splitlines():
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        message = entry.get('MESSAGE')
        if entry.get('_SYSTEMD_UNIT') == unit and isinstance(message, str) and message.strip():
            lines.append(message.strip()[:200])
    return lines[-3:]


# ─── smartd observation helper (shared by JournalWatcher & ProxmoxHookWatcher) ──
#
# Both watchers receive smartd messages — JournalWatcher via local journal,
# ProxmoxHookWatcher via the PVE notification webhook. Previously the method
# only existed on JournalWatcher and ProxmoxHookWatcher called `self._record_smartd_observation`,
# raising AttributeError on every PVE webhook with a smartd payload (silently
# turning into a 500). Audit Tier 6 (Notification stack #2).
def _record_smartd_observation_impl(title: str, message: str):
    """Extract device info from a smartd system-mail and record as disk observation."""
    try:
        import re as _re
        from health_persistence import health_persistence

        # Extract device path: "Device: /dev/sdh [SAT]" or "Device: /dev/sda"
        dev_match = _re.search(r'Device:\s*/dev/(\S+?)[\s\[\],]', message)
        device = dev_match.group(1) if dev_match else ''
        if not device:
            return
        # Strip partition suffix and SAT prefix
        base_dev = _re.sub(r'\d+$', '', device)

        # Extract serial: "S/N:WD-WX72A30AA72R"
        # The \S+ capture also matches a trailing comma/semicolon when the
        # SMART message lists S/N as part of a comma-separated field
        # (e.g. "Device: /dev/sdh (WDC WD20EFAX-68FB5N0) S/N:WD-WX72A30AA72R,").
        # Strip trailing punctuation so the disk_registry never gets
        # duplicate rows for the same physical drive — one with a clean
        # serial from smartctl and another with a comma-suffixed serial
        # parsed out of this raw_message. See bug observed on .1.10
        # where /dev/sdh ended up with two registry IDs and the "obs."
        # badge on the storage card disagreed with the modal count.
        sn_match = _re.search(r'S/N:\s*(\S+)', message)
        serial = sn_match.group(1).rstrip(',.;') if sn_match else ''

        # Extract model: appears before S/N on the "Device info:" line
        model = ''
        model_match = _re.search(r'Device info:\s*\n?\s*(.+?)(?:,\s*S/N:)', message)
        if model_match:
            model = model_match.group(1).strip()

        # Extract error signature from title: "SMART error (FailedReadSmartSelfTestLog)"
        sig_match = _re.search(r'SMART error\s*\((\w+)\)', title)
        if sig_match:
            error_signature = sig_match.group(1)
            error_type = 'smart_error'
        else:
            # Fallback: extract the "warning/error logged" line
            warn_match = _re.search(
                r'warning/error was logged.*?:\s*\n?\s*(.+)', message, _re.IGNORECASE)
            if warn_match:
                error_signature = _re.sub(r'[^a-zA-Z0-9_]', '_',
                                          warn_match.group(1).strip())[:80]
            else:
                error_signature = _re.sub(r'[^a-zA-Z0-9_]', '_', title)[:80]
            error_type = 'smart_error'

        # Build a clean raw_message for display
        raw_msg = f"Device: /dev/{base_dev}"
        if model:
            raw_msg += f" ({model})"
        if serial:
            raw_msg += f" S/N:{serial}"
        warn_line_m = _re.search(
            r'The following warning/error.*?:\s*\n?\s*(.+)', message, _re.IGNORECASE)
        if warn_line_m:
            raw_msg += f"\n{warn_line_m.group(1).strip()}"

        health_persistence.record_disk_observation(
            device_name=base_dev,
            serial=serial,
            error_type=error_type,
            error_signature=error_signature,
            raw_message=raw_msg,
            severity='warning',
        )
    except Exception as e:
        print(f"[smartd_observation] Error recording smartd observation: {e}")


# ─── Vzdump activity detector (shared, restart-tolerant) ─────────
#
# A single source of truth for "is a vzdump backup job running on this
# host RIGHT NOW", consultable from any watcher and surviving Monitor
# restarts. Reads `/var/log/pve/tasks/active` directly — PVE writes the
# active UPID there at backup start and removes it on completion, so
# it persists across our process restarts.
#
# Without this, JournalWatcher's in-memory `_last_backup_job_ts` got
# reset by every Monitor restart, and any `Starting Backup of VM X`
# log lines arriving after that point were treated as standalone
# backups — emitting one `backup_start` per guest with `storage=local`
# (the fallback path that doesn't see the parent job's --storage flag).
# Reported by JC Miñarro 18/05 after a Monitor redeploy mid-job.
_VZDUMP_ACTIVE_FILE = '/var/log/pve/tasks/active'
_vzdump_active_cache_ts: float = 0
_vzdump_active_cache_value: bool = False
_VZDUMP_ACTIVE_CACHE_TTL = 5  # seconds


def is_vzdump_active_on_host() -> bool:
    """Return True if `/var/log/pve/tasks/active` contains an active
    vzdump UPID (i.e. backup currently running). Cached 5s to avoid
    hammering the file on every notification.

    Caller-safe: returns False on any I/O / parse error.
    """
    global _vzdump_active_cache_ts, _vzdump_active_cache_value
    now = time.time()
    if now - _vzdump_active_cache_ts < _VZDUMP_ACTIVE_CACHE_TTL:
        return _vzdump_active_cache_value
    found = False
    try:
        with open(_VZDUMP_ACTIVE_FILE, 'r') as f:
            for line in f:
                # tasks/active row layout (whitespace separated):
                #   "<UPID> 1"                                ← running
                #   "<UPID> 1 <endtime_hex> <STATUS>"         ← finished
                # PVE leaves finished rows lingering for hours
                # sometimes — without the field-count check below the
                # PID-recycling case fires a false positive (an
                # unrelated process inherited the old vzdump's PID
                # and `os.kill(pid, 0)` succeeds).
                if ':vzdump:' not in line:
                    continue
                fields = line.split()
                if not fields:
                    continue
                # >2 fields means endtime + status are written → terminated.
                if len(fields) > 2:
                    continue
                upid_parts = fields[0].split(':')
                if len(upid_parts) < 3:
                    continue
                try:
                    pid = int(upid_parts[2], 16)  # PID in UPID is hex
                    os.kill(pid, 0)
                    found = True
                    break
                except (ValueError, ProcessLookupError, PermissionError):
                    continue
    except (OSError, IOError):
        pass
    _vzdump_active_cache_ts = now
    _vzdump_active_cache_value = found
    return found


# ─── APT / dpkg activity gate ────────────────────────────────────
# PVE services (pve-cluster, pveproxy, pvedaemon, corosync…) are
# routinely killed and restarted as part of a package upgrade, so
# every full-upgrade produces a burst of `service_fail` events that
# are entirely expected. We gate `_check_service_failure` on this
# helper so those events are silently dropped while apt is running
# (plus a short grace window after it exits).

_APT_ACTIVE_MARKER = '/var/run/proxmenux-update-in-progress'
_APT_FINISHED_MARKER = '/var/run/proxmenux-update-just-finished'
_APT_GRACE_SECONDS = 60
_DPKG_LOCK_FILE = '/var/lib/dpkg/lock-frontend'
_APT_ACTIVE_CACHE_TTL = 3.0
_apt_active_cache_ts = 0.0
_apt_active_cache_value = False


def is_apt_active_on_host() -> bool:
    """Return True while apt/dpkg is running on this host.

    Sources checked, in order:
      1. `/var/run/proxmenux-update-in-progress` — created by
         `scripts/utilities/proxmox_update.sh` around its full-upgrade
         call, and by `scripts/post_install/update_post_install_function.sh`
         around the per-tool re-run wrapper (log2ram, chrony…), so any
         ProxMenux-driven maintenance is covered.
      2. `fuser` on `/var/lib/dpkg/lock-frontend` — covers a manual
         `apt`/`dpkg`/`apt-get` invocation by the operator, or any
         other tool holding the lock.
      3. Grace window (60 s) after `/var/run/proxmenux-update-just-finished`
         was touched — catches the tail of service_fail events that
         only reach the journal shortly after apt itself exits.

    Cached 3 s so a burst of journal events doesn't spawn a fuser
    subprocess per line. Caller-safe: returns False on any error.
    """
    global _apt_active_cache_ts, _apt_active_cache_value
    now = time.time()
    if now - _apt_active_cache_ts < _APT_ACTIVE_CACHE_TTL:
        return _apt_active_cache_value

    active = False
    try:
        if os.path.exists(_APT_ACTIVE_MARKER):
            active = True
        elif os.path.exists(_APT_FINISHED_MARKER):
            try:
                if now - os.path.getmtime(_APT_FINISHED_MARKER) < _APT_GRACE_SECONDS:
                    active = True
            except OSError:
                pass

        if not active:
            try:
                result = subprocess.run(
                    ['fuser', _DPKG_LOCK_FILE],
                    capture_output=True, timeout=2,
                )
                if result.returncode == 0 and result.stdout.strip():
                    active = True
            except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
                pass
    except Exception:
        active = False

    _apt_active_cache_ts = now
    _apt_active_cache_value = active
    return active


# ─── Journal Watcher (Real-time) ─────────────────────────────────

class JournalWatcher:
    """Watches journald in real-time for critical system events.
    
    Uses 'journalctl -f -o json' subprocess to stream entries.
    Detects: auth failures, kernel panics, OOM, service crashes,
    disk I/O errors, split-brain, node disconnect, system shutdown,
    fail2ban bans, firewall blocks, permission changes.
    """
    
    def __init__(self, event_queue: Queue):
        self._queue = event_queue
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._process: Optional[subprocess.Popen] = None
        # `_hostname` is exposed as a @property below so every read returns
        # the *current* alias from the settings DB (TTL-cached for 5 s in
        # _hostname()). The old `__init__`-time cache made a fresh Display
        # Name require a service restart to take effect.
        
        # Dedup: track recent events to avoid duplicates
        self._recent_events: Dict[str, float] = {}
        self._dedup_window = 30  # seconds
        self._recent_service_failures: Dict[str, float] = {}

        # Linux emits an OOM diagnosis as a multi-line kernel block. Buffer it
        # until the authoritative `Killed process` line arrives so the alert
        # can distinguish a host OOM from a memory-cgroup/LXC limit.
        self._oom_lines = []
        self._oom_started_at = 0.0
        self._oom_group_at = 0.0

        # Keep the small amount of journal history that precedes a kernel
        # diagnostic. `Call Trace:` is only a structural marker inside that
        # diagnostic, never the cause itself. The old detector promoted the
        # marker to an event and therefore sent an unactionable "Kernel call
        # trace" every 24 h, sometimes followed by a second burst message for
        # another line from the same incident.
        from collections import deque as _deque
        self._kernel_context = _deque(maxlen=40)
        self._KERNEL_CONTEXT_WINDOW_SECS = 15

        # 24h anti-cascade for disk I/O + filesystem errors. The dict
        # key includes a tier suffix (`sdh:warning`, `sdh:critical`)
        # so a disk in WARNING cooldown can still escalate to CRITICAL
        # within the same 24h if the rate accelerates.
        self._disk_io_notified: Dict[str, float] = {}
        self._DISK_IO_COOLDOWN = 86400  # 24 hours

        # Sliding 24h window of ATA error timestamps per disk, used to
        # decide notification severity tier. Don't blindly trust the
        # SMART firmware self-report — the Google "Failure Trends"
        # paper showed ~36% of failed drives gave no SMART warning.
        # Rate-based escalation catches the dying drives that SMART
        # would never flag until they were already bricked.
        self._disk_error_window: Dict[str, "_deque[float]"] = {}
        self._DISK_ERROR_WINDOW_SECS = 86400  # 24h
        # Tiers calibrated for homelab/SMB Proxmox usage:
        #  * 0-10/24h  → transient noise (cable rattle, sleep/wake,
        #    PHY retrain). Silent observation only.
        #  * 11-100/24h → WARNING. Notify once per 24h.
        #  * 100+/24h   → CRITICAL. Active failure.
        # Hard errors (Buffer I/O, UNC, medium error, unrecovered read)
        # are CRITICAL on the FIRST occurrence regardless of count —
        # those are uncorrectable data losses, not transient noise.
        self._DISK_TIER_WARNING = 10
        self._DISK_TIER_CRITICAL = 100
        # Hard-error pattern: matches any of the kernel-reported
        # signals that mean data was lost or could not be recovered.
        self._DISK_HARD_ERR_RE = re.compile(
            r'(Buffer I/O error|UNC\b|Medium Error|medium error'
            r'|Unrecovered read error|unrecovered read error'
            r'|Sense Key.*Hardware Error)',
            re.IGNORECASE,
        )
        
        # Track when the last full backup job notification was sent
        # so we can suppress per-guest "Starting Backup of VM ..." noise
        self._last_backup_job_ts: float = 0
        self._BACKUP_JOB_SUPPRESS_WINDOW = 7200  # 2h: suppress per-guest during active job

        # NOTE: Service failure batching is handled universally by
        # BurstAggregator in NotificationManager (AGGREGATION_RULES).

    @property
    def _hostname(self) -> str:
        return _hostname()

    def start(self):
        """Start the journal watcher thread."""
        if self._running:
            return
        self._running = True
        self._load_disk_io_notified()  # Restore 24h dedup timestamps from DB
        self._thread = threading.Thread(target=self._watch_loop, daemon=True,
                                        name='journal-watcher')
        self._thread.start()
    
    def _load_disk_io_notified(self):
        """Load disk I/O notification timestamps from DB to survive restarts."""
        try:
            db_path = Path('/usr/local/share/proxmenux/health_monitor.db')
            if not db_path.exists():
                return
            conn = sqlite3.connect(str(db_path), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            cursor = conn.cursor()
            # Ensure table exists. The schema must match the canonical version
            # in health_persistence.py — 3 cols, INTEGER timestamp + count.
            # Previously this CREATE used `REAL NOT NULL` and 2 cols, racing
            # against notification_manager queries that did `count + 1`.
            # Audit Tier 6 (Notification stack #3 — schema race).
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS notification_last_sent (
                    fingerprint TEXT PRIMARY KEY,
                    last_sent_ts INTEGER NOT NULL,
                    count INTEGER DEFAULT 1
                )
            ''')
            conn.commit()
            cursor.execute(
                "SELECT fingerprint, last_sent_ts FROM notification_last_sent "
                "WHERE fingerprint LIKE 'diskio_%' OR fingerprint LIKE 'fs_%'"
            )
            now = time.time()
            for fp, ts in cursor.fetchall():
                # Only load if within the 24h window (don't load stale entries)
                if now - ts < self._DISK_IO_COOLDOWN:
                    self._disk_io_notified[fp] = ts
            conn.close()
        except Exception as e:
            print(f"[JournalWatcher] Failed to load disk_io_notified: {e}")
    
    def _save_disk_io_notified(self, key: str, ts: float):
        """Persist a disk I/O notification timestamp to DB."""
        try:
            db_path = Path('/usr/local/share/proxmenux/health_monitor.db')
            db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_path), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            cursor = conn.cursor()
            # Same canonical schema as health_persistence.py / notification_manager.py.
            # Audit Tier 6 (Notification stack #3 — schema race).
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS notification_last_sent (
                    fingerprint TEXT PRIMARY KEY,
                    last_sent_ts INTEGER NOT NULL,
                    count INTEGER DEFAULT 1
                )
            ''')
            cursor.execute(
                "INSERT OR REPLACE INTO notification_last_sent (fingerprint, last_sent_ts) VALUES (?, ?)",
                (key, int(ts))
            )
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[JournalWatcher] Failed to save disk_io_notified: {e}")
    
    def _get_disk_io_cooldown_from_db(self, device: str) -> Optional[float]:
        """
        Get disk I/O cooldown timestamp from DB for a device.
        
        Used to re-check DB when user might have dismissed the error,
        which clears the DB entry via health_persistence._clear_disk_io_cooldown().
        
        Returns the timestamp if found and within 24h window, None otherwise.
        """
        try:
            db_path = Path('/usr/local/share/proxmenux/health_monitor.db')
            if not db_path.exists():
                return None
            conn = sqlite3.connect(str(db_path), timeout=5)
            conn.execute('PRAGMA busy_timeout=3000')
            cursor = conn.cursor()
            
            # Check for the device with various prefixes
            # JournalWatcher uses direct device names as keys
            cursor.execute(
                "SELECT last_sent_ts FROM notification_last_sent WHERE fingerprint = ?",
                (device,)
            )
            row = cursor.fetchone()
            conn.close()
            
            if row:
                ts = float(row[0])
                # Only return if within 24h window
                if time.time() - ts < self._DISK_IO_COOLDOWN:
                    return ts
            return None
        except Exception:
            return None
    
    def stop(self):
        """Stop the journal watcher."""
        self._running = False
        if self._process:
            try:
                self._process.terminate()
                self._process.wait(timeout=5)
            except Exception:
                try:
                    self._process.kill()
                except Exception:
                    pass
    
    def _watch_loop(self):
        """Main watch loop with auto-restart on failure."""
        while self._running:
            try:
                self._run_journalctl()
            except Exception as e:
                print(f"[JournalWatcher] Error: {e}")
            if self._running:
                time.sleep(5)  # Wait before restart
    
    # Discard a saved cursor older than this many seconds — resuming
    # from a stale cursor replays every event journald has produced
    # since the file was last touched, which surfaces as duplicate
    # notifications. 15 min comfortably covers graceful shutdowns,
    # cron-restart loops and brief outages while keeping a multi-day
    # downtime from spamming the operator. Reported on RimegraVE
    # (.1.10): the service was last stopped 11 days before a restart;
    # on respawn the JournalWatcher fired 16 backup_start notifs in
    # 40 min for vzdump runs that PVE had logged hours-to-days
    # earlier. source=journal in notification_history proved the
    # event chain came from this replay path.
    _CURSOR_STALE_AFTER_SEC = 15 * 60

    def _run_journalctl(self):
        """Run journalctl -f and process output line by line.

        The cursor file lets us pick up after a short watcher crash
        without dropping events, but we drop it before invoking
        journalctl if it's older than _CURSOR_STALE_AFTER_SEC.
        That forces journalctl back to `-n 0` (start from now)
        instead of replaying days of history as if it were live.
        """
        cursor_file = '/usr/local/share/proxmenux/journal_cursor.txt'
        try:
            Path(cursor_file).parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        cursor_path = Path(cursor_file)
        if cursor_path.exists():
            try:
                age = time.time() - cursor_path.stat().st_mtime
                if age > self._CURSOR_STALE_AFTER_SEC:
                    cursor_path.unlink(missing_ok=True)
                    print(
                        f"[JournalWatcher] Cursor stale "
                        f"({int(age)}s old) — restarting from now to "
                        f"avoid replaying historical events"
                    )
            except OSError:
                pass
        cmd = ['journalctl', '-f', '-o', 'json', '--no-pager',
               f'--cursor-file={cursor_file}']
        if not cursor_path.exists():
            cmd.extend(['-n', '0'])  # First run (or stale): don't replay history

        self._process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1
        )
        
        for line in self._process.stdout:
            if not self._running:
                break
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                self._process_entry(entry)
            except (json.JSONDecodeError, KeyError):
                # Try plain text matching as fallback
                self._process_plain(line)
        
        if self._process:
            self._process.wait()
    
    def _process_entry(self, entry: Dict):
        """Process a parsed journald JSON entry."""
        if not isinstance(entry, dict):
            return
        msg = entry.get('MESSAGE', '')
        if not msg or not isinstance(msg, str):
            return
        
        # journalctl emits arrays for repeated/binary fields and null for
        # oversized ones. Only the journal's kernel transport can establish
        # a kernel source when the identifier is ambiguous.
        unit = entry.get('_SYSTEMD_UNIT', '')
        syslog_id = entry.get('SYSLOG_IDENTIFIER', '')
        if not isinstance(syslog_id, str):
            syslog_id = 'kernel' if entry.get('_TRANSPORT') == 'kernel' else 'unknown'
        raw = entry.get('PRIORITY')
        priority = int(raw) if isinstance(raw, (str, int)) and re.fullmatch('[0-7]', str(raw)) else 6
        
        self._check_auth_failure(msg, syslog_id, entry)
        self._check_fail2ban(msg, syslog_id)
        self._check_kernel_critical(msg, syslog_id, priority, entry)
        # systemd names the unit its messages are about in UNIT.
        target = entry.get('UNIT', '')
        invocation = entry.get('INVOCATION_ID', '')
        if isinstance(target, str) and isinstance(target or unit, str):
            self._check_service_failure(msg, target or unit, invocation if isinstance(invocation, str) else '')
        self._check_disk_io(msg, syslog_id, priority, entry)
        self._check_cluster_events(msg, syslog_id)
        if unit == 'nut-monitor.service' and entry.get('_COMM') == 'upsmon':
            self._check_ups(msg)
        self._check_system_shutdown(msg, syslog_id)
        self._check_permission_change(msg, syslog_id)
        self._check_firewall(msg, syslog_id)
        self._check_backup_start(msg, syslog_id)
    
    def _process_plain(self, line: str):
        """Fallback: process a plain text log line."""
        self._check_auth_failure(line, '', {})
        self._check_fail2ban(line, '')
        self._check_kernel_critical(line, '', 6)
        self._check_cluster_events(line, '')
        self._check_system_shutdown(line, '')
    
    # ── Detection methods ──
    
    # PAM services whose failed attempt the service logs again on its own line
    # (pvedaemon / proxmox-backup with user@realm, sshd 'Failed password').
    _PAM_SERVICES_REPORTED_ELSEWHERE = ('proxmox-ve-auth', 'proxmox-backup-auth', 'sshd')

    @classmethod
    def parse_auth_failure(cls, msg: str, syslog_id: str = '') -> Optional[Tuple[str, str, str]]:
        """Recognize a failed login without consuming live sign-in state.

        One attempt is one event, also when it is logged on two lines.
        """
        match = re.search(r'Failed (?:password|keyboard-interactive/pam) for '
                          r'(?:invalid user )?(\S+) from (\S+)', msg)
        if match:
            username, rhost, service = match.group(1), match.group(2), 'ssh'
        else:
            match = re.search(r'authentication failure.*?\brhost=(\S*)', msg, re.IGNORECASE)
            # 'PAM N more authentication failures' sums up attempts already
            # reported one by one; the Monitor's stderr log repeats the login
            # failure it also sends to syslog. Only the text before the match
            # is read: the user name after it is whatever the client typed.
            prefix = msg[:match.start()] if match else ''
            if (not match or re.search(r'PAM \d+ more $', prefix)
                    or re.search(r'\[[A-Z]+\] proxmenux-auth: $', prefix)):
                return
            pam = re.search(r'pam_\w+\(([^:)]+):auth\)', prefix)
            if pam and pam.group(1) in cls._PAM_SERVICES_REPORTED_ELSEWHERE:
                return
            user = re.search(r'\buser=(\S+)', msg[match.end():])
            if not user and not pam:
                return
            rhost, username = match.group(1), user.group(1) if user else 'unknown'
            origin = f'{syslog_id} {prefix}'
            if pam:
                service = pam.group(1)
            elif 'proxmenux-auth' in origin:
                service = 'proxmenux'
            elif 'proxmox-backup' in origin:
                service = 'pbs'
            else:
                service = 'pve'
        # '[::ffff:192.0.2.1]:8007' and '::ffff:192.0.2.1' are 192.0.2.1.
        source_ip = rhost[1:].split(']', 1)[0] if rhost.startswith('[') else rhost
        if source_ip.lower().startswith('::ffff:') and '.' in source_ip:
            source_ip = source_ip[7:]
        if not source_ip:
            # su, sudo or a console login: the terminal it was typed on.
            tty = re.search(r'\btty=(\S+)', msg)
            source_ip = f'local ({tty.group(1)})' if tty else 'local'
        return source_ip, username, service

    def _check_auth_failure(self, msg: str, syslog_id: str, entry: Dict):
        failure = self.parse_auth_failure(msg, syslog_id)
        if failure is None:
            return
        source_ip, username, service = failure
        if service in ('pve', 'pbs') and source_ip in ('127.0.0.1', '::1'):
            # A Proxmox sign-in on the Monitor goes through the local API;
            # the Monitor's own line reports it with the browser's address.
            import pve_auth
            if pve_auth.take_sign_in_attempt(username):
                return
        self._emit('auth_fail', 'WARNING', {
            'source_ip': source_ip,
            'username': username,
            'service': service,
            'hostname': self._hostname,
        }, entity='user', entity_id=source_ip)
    
    def _check_fail2ban(self, msg: str, syslog_id: str):
        """Detect Fail2Ban IP bans."""
        # Only process actual fail2ban action messages, not systemd service events
        if syslog_id not in ('fail2ban-server', 'fail2ban.actions', 'fail2ban'):
            if 'fail2ban' not in msg.lower():
                return
            # Skip systemd service lifecycle messages (start/stop/restart/reload)
            msg_lower = msg.lower()
            if any(x in msg_lower for x in ['service', 'started', 'stopped', 'starting', 
                                             'stopping', 'reloading', 'reloaded', 'unit',
                                             'deactivated', 'activated']):
                return
        
        # Ban detected - match only valid IPv4 or IPv6 addresses
        # IPv4: 192.168.1.100, IPv6: 2001:db8::1 or ::ffff:192.168.1.1
        ban_match = re.search(r'Ban\s+((?:\d{1,3}\.){3}\d{1,3}|[0-9a-fA-F:]{2,})', msg)
        if ban_match:
            ip = ban_match.group(1)
            # Validate it's a real IP address format
            # IPv4: must have 4 octets separated by dots
            # IPv6: must contain at least one colon
            is_ipv4 = re.match(r'^(\d{1,3}\.){3}\d{1,3}$', ip)
            is_ipv6 = ':' in ip and re.match(r'^[0-9a-fA-F:]+$', ip)
            if not is_ipv4 and not is_ipv6:
                return  # Not a valid IP (e.g., "Service.", "Ban", etc.)
            
            jail_match = re.search(r'\[(\w+)\]', msg)
            jail = jail_match.group(1) if jail_match else 'unknown'
            
            self._emit('ip_block', 'INFO', {
                'source_ip': ip,
                'jail': jail,
                'failures': '',
                'hostname': self._hostname,
            }, entity='user', entity_id=ip)
    
    def _remember_kernel_context(self, msg: str, now: float) -> str:
        """Record and return the recent journal excerpt for a kernel event."""
        self._kernel_context.append((now, msg))
        cutoff = now - self._KERNEL_CONTEXT_WINDOW_SECS
        while self._kernel_context and self._kernel_context[0][0] < cutoff:
            self._kernel_context.popleft()
        return '\n'.join(line for _, line in self._kernel_context)[-4000:]

    @staticmethod
    def _kernel_diagnostic(msg: str) -> Optional[Tuple[str, str, str]]:
        """Return (kind, process, component) for an attributable kernel event.

        A bare ``Call Trace:`` intentionally has no match. It is analogous to
        a heading in a diagnostic block and cannot establish that a new fault
        occurred. The patterns below identify the line that explains why the
        kernel printed the trace.
        """
        patterns = (
            (r'\bWARNING:\s+CPU:', 'Kernel warning'),
            (r'\bINFO:\s+task\s+.+?\s+blocked for more than\s+\d+', 'Blocked kernel task'),
            (r'\btask\s+.+?\s+blocked for more than\s+\d+', 'Blocked kernel task'),
            (r'\brcu(?:_preempt|_sched|):.*detected stalls?', 'RCU stall'),
            (r'\bsoft lockup\b', 'CPU soft lockup'),
            (r'\bhard LOCKUP\b', 'CPU hard lockup'),
            (r'\bgeneral protection fault\b', 'General protection fault'),
            (r'\bunable to handle kernel (?:NULL pointer dereference|paging request)', 'Kernel memory access fault'),
            (r'\bOops:', 'Kernel oops'),
            (r'\bUBSAN:', 'Undefined behaviour detected'),
            (r'\bKASAN:', 'Kernel memory safety violation'),
        )
        kind = ''
        for pattern, label in patterns:
            if re.search(pattern, msg, re.IGNORECASE):
                kind = label
                break
        if not kind:
            return None

        process = ''
        process_match = re.search(r'\bPID:\s*(\d+)\s+Comm:\s*([^\s]+)', msg)
        if process_match:
            process = f'{process_match.group(2)} (PID {process_match.group(1)})'
        else:
            blocked_match = re.search(r'\btask\s+([^:\s]+)(?::\d+)?\s+blocked for more than', msg, re.IGNORECASE)
            if blocked_match:
                process = blocked_match.group(1)

        component = ''
        component_match = re.search(r'\bat\s+([^\s+]+)(?:\+0x[0-9a-f]+/0x[0-9a-f]+)?', msg, re.IGNORECASE)
        if component_match:
            component = component_match.group(1)

        return kind, process, component

    def _check_kernel_critical(self, msg: str, syslog_id: str, priority: int,
                               entry: Optional[Dict] = None):
        """Detect kernel panics, OOM, segfaults, hardware errors."""
        # Only process messages from kernel or systemd (not app-level logs)
        if syslog_id and syslog_id not in ('kernel', 'systemd', 'systemd-coredump', ''):
            return

        # A forwarded copy can keep the kernel identifier. Check the transport
        # before adding anything to the context or an in-progress OOM report.
        is_kernel_source = entry is None or entry.get('_TRANSPORT') == 'kernel'
        if not is_kernel_source and (not syslog_id or syslog_id == 'kernel'):
            return

        now = time.time()
        journal_context = self._remember_kernel_context(msg, now)
        if self._oom_lines and now - self._oom_started_at > 15:
            self._oom_lines = []
            self._oom_started_at = 0.0

        if OOM_GROUP_RE.search(msg):
            self._oom_group_at = now
            return

        if OOM_START_RE.search(msg) and (not self._oom_lines or OOM_REPORT_RE.search(msg)):
            self._oom_lines = [msg]
            self._oom_started_at = now
            self._oom_group_at = 0.0
            return

        if OOM_NO_KILL_RE.search(msg):
            self._oom_lines = []
            self._oom_started_at = 0.0
            return

        killed = bool(OOM_KILLED_RE.search(msg))
        if killed and not self._oom_lines and now - self._oom_group_at <= 5:
            return  # another process of the cgroup already reported
        if self._oom_lines or killed:
            if re.match(r'\[\s*\d+\]', msg):
                return  # a row of the process table
            self._oom_lines.append(msg)
            if len(self._oom_lines) > 500:
                self._oom_lines = self._oom_lines[-500:]

            if killed:
                analysis = analyze_oom_event('\n'.join(self._oom_lines)) or {}
                self._emit(
                    'oom_kill',
                    'CRITICAL',
                    {
                        'process': oom_victim(analysis),
                        'reason': format_oom_diagnosis(analysis) or msg[:300],
                        'hostname': self._hostname,
                        'oom_analysis': analysis,
                    },
                    entity='node',
                    entity_id=oom_event_id(analysis),
                )
                self._oom_lines = []
                self._oom_started_at = 0.0
                return

            # `Call Trace:` is part of the buffered OOM evidence, not a second
            # independent kernel fault requiring another notification.
            if re.search(r'^Call Trace:', msg, re.IGNORECASE):
                return
        
        # Filter out normal kernel messages that are NOT problems
        _KERNEL_NOISE = [
            r'vfio-pci\s+\S+:\s*reset',       # PCI passthrough resets (normal during VM start/stop)
            r'vfio-pci\s+\S+:\s*resetting',
            r'entered\s+(?:promiscuous|allmulticast)\s+mode',  # Network bridge ops
            r'entered\s+(?:blocking|forwarding|disabled)\s+state',  # Bridge STP
            r'tap\d+i\d+:',                     # TAP interface events
            r'vmbr\d+:.*port\s+\d+',            # Bridge port events
        ]
        for noise in _KERNEL_NOISE:
            if re.search(noise, msg, re.IGNORECASE):
                return

        diagnostic = self._kernel_diagnostic(msg) if is_kernel_source and not self._oom_lines else None
        if diagnostic:
            kind, process, component = diagnostic
            observed_us = str((entry or {}).get('__REALTIME_TIMESTAMP', '') or '')
            try:
                observed_ts = int(observed_us) / 1_000_000 if observed_us else now
            except (TypeError, ValueError):
                observed_ts = now
            observed_at = time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(observed_ts))
            details = [f'Type: {kind}']
            if process:
                details.append(f'Process: {process}')
            if component:
                details.append(f'Component: {component}')
            details.extend((f'Message: {msg[:500]}', f'Recorded: {observed_at}'))
            identity = f'{kind}\x1f{component}\x1f{process}\x1f{msg[:300]}'
            entity_id = f'kernel_{hashlib.sha256(identity.encode(errors="replace")).hexdigest()[:16]}'
            self._emit(
                'kernel_warning',
                'WARNING',
                {
                    'hostname': self._hostname,
                    'reason': f'{kind}\n{msg[:500]}',
                    'kernel_details': '\n'.join(details),
                    '_journal_context': journal_context,
                },
                entity='node',
                entity_id=entity_id,
            )
            return
        
        # NOTE: Disk I/O errors (ATA, SCSI, blk_update_request) are NOT handled
        # here. They are detected exclusively by HealthMonitor._check_disks_optimized
        # which records to health_persistence -> PollingCollector -> notification.
        # This avoids duplicate notifications and ensures the health dashboard
        # stays in sync with notifications.
        # Filesystem errors (EXT4/BTRFS/XFS/ZFS) ARE handled here because they
        # indicate corruption, not just hardware I/O problems.
        
        critical_patterns = {
            r'kernel panic':       ('system_problem', 'CRITICAL', 'Kernel panic'),
            r'Out of memory':      ('system_problem', 'CRITICAL', 'Out of memory killer activated'),
            r'segfault':           ('system_problem', 'WARNING',  'Segmentation fault detected'),
            r'BUG:':               ('system_problem', 'CRITICAL', 'Kernel BUG detected'),
            r'EXT4-fs error':      ('system_problem', 'CRITICAL', 'Filesystem error'),
            r'BTRFS error':        ('system_problem', 'CRITICAL', 'Filesystem error'),
            r'XFS.*error':         ('system_problem', 'CRITICAL', 'Filesystem error'),
            r'ZFS.*error':         ('system_problem', 'CRITICAL', 'ZFS pool error'),
            r'mce:.*Hardware Error': ('system_problem', 'CRITICAL', 'Hardware error (MCE)'),
        }
        
        for pattern, (event_type, severity, reason) in critical_patterns.items():
            if re.search(pattern, msg, re.IGNORECASE):
                entity = 'node'
                entity_id = ''

                # Build a context-rich reason from the journal message.
                enriched = reason
                
                if 'segfault' in pattern:
                    m = re.search(r'(\S+)\[(\d+)\].*segfault', msg)
                    proc_name = m.group(1) if m else ''
                    proc_pid = m.group(2) if m else ''
                    lib_match = re.search(r'\bin\s+(\S+)', msg)
                    lib_name = lib_match.group(1) if lib_match else ''

                    # Dedup by library + offset (deterministic across processes)
                    # rather than by process name. The same root cause crashes
                    # different binaries that load the affected shared lib
                    # (apt-get, pveversion, dpkg, ...) — keying on proc_name
                    # produced 1 cooldown per process and the BurstAggregator
                    # only suppressed within its 90s window, so each new
                    # process fired a fresh single. Falls back to proc_name if
                    # the library/offset can't be parsed.
                    lib_offset_m = re.search(r'\sin\s+([^\s\[]+)\[([0-9a-f]+),', msg)
                    if lib_offset_m:
                        lib_basename = lib_offset_m.group(1)
                        lib_offset = lib_offset_m.group(2)
                        entity_id = f'segfault_{lib_basename}_{lib_offset}'
                    elif proc_name:
                        entity_id = f'segfault_{proc_name}'

                    parts = [reason]
                    if proc_name:
                        parts.append(f"Process: {proc_name}" + (f" (PID {proc_pid})" if proc_pid else ''))
                    if lib_name:
                        parts.append(f"Module: {lib_name}")
                    enriched = '\n'.join(parts)
                
                elif 'Out of memory' in pattern:
                    enriched = f"{reason}\n{msg[:300]}"
                
                elif re.search(r'EXT4-fs error|BTRFS error|XFS.*error|ZFS.*error', msg, re.IGNORECASE):
                    # Filesystem errors: extract device, function and human-readable explanation
                    fs_type = 'EXT4'
                    for fs in ['EXT4', 'BTRFS', 'XFS', 'ZFS']:
                        if fs.lower() in msg.lower():
                            fs_type = fs
                            break
                    
                    dev_match = re.search(r'device\s+(\S+?)\)?:', msg)
                    device = dev_match.group(1).rstrip(')') if dev_match else 'unknown'
                    
                    # Dedup by device: all FS errors on sdb1 share ONE notification
                    entity = 'disk'
                    entity_id = f'fs_{device}'
                    
                    # ── Get disk serial for USB-aware cooldown ──
                    # USB disks can change device names (sda->sdb) on reconnect.
                    # Using serial as cooldown key ensures same physical disk
                    # shares one 24h cooldown regardless of device letter.
                    import os as _os
                    base_dev = re.sub(r'\d+$', '', device) if device != 'unknown' else ''
                    disk_serial = ''
                    is_usb_disk = False
                    if base_dev:
                        try:
                            # Check if USB via sysfs
                            sysfs_link = subprocess.run(
                                ['readlink', '-f', f'/sys/block/{base_dev}'],
                                capture_output=True, text=True, timeout=2
                            )
                            is_usb_disk = 'usb' in sysfs_link.stdout.lower()
                            
                            # Get serial from smartctl
                            smart_result = subprocess.run(
                                ['smartctl', '-i', '-j', f'/dev/{base_dev}'],
                                capture_output=True, text=True, timeout=5
                            )
                            if smart_result.returncode in (0, 4):
                                import json
                                smart_data = json.loads(smart_result.stdout)
                                disk_serial = smart_data.get('serial_number', '')
                        except Exception:
                            pass
                    
                    # ── 24h dedup for filesystem errors ──
                    # Use serial for USB disks, device name for others
                    now_fs = time.time()
                    if is_usb_disk and disk_serial:
                        fs_dedup_key = f'fs_serial_{disk_serial}'
                    else:
                        fs_dedup_key = f'fs_{device}'
                    last_fs_notified = self._disk_io_notified.get(fs_dedup_key, 0)
                    if now_fs - last_fs_notified < self._DISK_IO_COOLDOWN:
                        # In-memory says cooldown active. Re-check DB in case
                        # user dismissed the error (which clears DB cooldowns).
                        db_ts = self._get_disk_io_cooldown_from_db(fs_dedup_key)
                        if db_ts is not None and now_fs - db_ts < self._DISK_IO_COOLDOWN:
                            return  # DB confirms cooldown is still active
                        # DB says cooldown was cleared - proceed
                        if fs_dedup_key in self._disk_io_notified:
                            del self._disk_io_notified[fs_dedup_key]
                    
                    # ── Device existence gating ──
                    device_exists = base_dev and _os.path.exists(f'/dev/{base_dev}')
                    
                    if not device_exists and device != 'unknown':
                        # Device not present -- silently ignore (disconnected USB, etc.)
                        return
                    
                    # Cross-reference SMART before deciding severity
                    smart_health = self._quick_smart_health(base_dev) if base_dev else 'UNKNOWN'
                    
                    if smart_health == 'PASSED':
                        # SMART healthy -- transient FS error, don't alarm
                        severity = 'INFO'
                    elif smart_health == 'FAILED':
                        severity = 'CRITICAL'
                    else:
                        # UNKNOWN -- can't verify, be conservative
                        severity = 'WARNING'
                    
                    # Mark dedup timestamp now that we'll send (persist to DB)
                    self._disk_io_notified[fs_dedup_key] = now_fs
                    self._save_disk_io_notified(fs_dedup_key, now_fs)
                    
                    # Identify what this device is (model, type, mountpoint)
                    device_info = self._identify_block_device(device)
                    
                    func_match = re.search(r':\s+(\w+:\d+):', msg)
                    func_info = func_match.group(1) if func_match else ''
                    
                    inode_match = re.search(r'inode\s+#?(\d+)', msg)
                    inode = inode_match.group(1) if inode_match else ''
                    
                    parts = [f'{fs_type} filesystem error on /dev/{device}']
                    if device_info:
                        parts.append(f'Device: {device_info}')
                    else:
                        parts.append(f'Device: /dev/{device}')
                    parts.append(f'SMART status: {smart_health}')
                    if func_info:
                        parts.append(f'Error: {self._translate_fs_function(func_info)}')
                    if inode:
                        inode_hint = 'root directory' if inode == '2' else f'inode #{inode}'
                        parts.append(f'Affected: {inode_hint}')
                    # Note: Specific recommendations are provided by AI when AI Suggestions is enabled
                    # Only include SMART status note (not an action)
                    if smart_health == 'PASSED':
                        parts.append(f'Note: SMART reports disk is healthy. This may be a transient error.')
                    enriched = '\n'.join(parts)
                
                else:
                    # Generic: include the raw journal message for context
                    enriched = f"{reason}\n{msg[:300]}"
                
                data = {'reason': enriched, 'hostname': self._hostname}

                self._emit(event_type, severity, data, entity=entity, entity_id=entity_id)
                return
    
    def _identify_block_device(self, device: str) -> str:
        """
        Identify a block device by querying lsblk.
        Returns a human-readable string like:
          "KINGSTON SA400S37960G (SSD, 894.3G) mounted at /mnt/data"
          "ST8000VN004-3CP101 (HDD, 7.3T) -- not mounted"
        Returns empty string if the device is not found.
        """
        if not device or device == 'unknown':
            return ''
        try:
            # Try the device as-is first, then the base disk (sdb1 -> sdb)
            candidates = [device]
            base = re.sub(r'\d+$', '', device) if not ('nvme' in device or 'mmcblk' in device) else device
            if base != device:
                candidates.append(base)
            
            for dev in candidates:
                dev_path = f'/dev/{dev}' if not dev.startswith('/') else dev
                result = subprocess.run(
                    ['lsblk', '-ndo', 'NAME,MODEL,SIZE,TRAN,MOUNTPOINT,ROTA', dev_path],
                    capture_output=True, text=True, timeout=3
                )
                if result.returncode == 0 and result.stdout.strip():
                    fields = result.stdout.strip().split(None, 5)
                    name = fields[0] if len(fields) > 0 else dev
                    model = fields[1] if len(fields) > 1 and fields[1] else 'Unknown model'
                    size = fields[2] if len(fields) > 2 else '?'
                    tran = (fields[3] if len(fields) > 3 else '').upper()  # sata, usb, nvme
                    mountpoint = fields[4] if len(fields) > 4 and fields[4] else ''
                    rota = fields[5].strip() if len(fields) > 5 else '1'
                    
                    # Determine disk type
                    if tran == 'USB':
                        disk_type = 'USB'
                    elif tran == 'NVME' or 'nvme' in name:
                        disk_type = 'NVMe'
                    elif rota == '0':
                        disk_type = 'SSD'
                    else:
                        disk_type = 'HDD'
                    
                    info = f'{model} ({disk_type}, {size})'
                    if mountpoint:
                        info += f' mounted at {mountpoint}'
                    elif dev != device:
                        # Check partition mountpoint
                        part_result = subprocess.run(
                            ['lsblk', '-ndo', 'MOUNTPOINT', f'/dev/{device}'],
                            capture_output=True, text=True, timeout=2
                        )
                        part_mount = part_result.stdout.strip() if part_result.returncode == 0 else ''
                        if part_mount:
                            info += f' partition {device} mounted at {part_mount}'
                        else:
                            info += ' -- not mounted'
                    else:
                        info += ' -- not mounted'
                    
                    return info
            
            return ''
        except Exception:
            return ''
    
    @staticmethod
    def _translate_fs_function(func_info: str) -> str:
        """Translate EXT4/filesystem function names to plain language."""
        func_name = func_info.split(':')[0] if ':' in func_info else func_info
        translations = {
            'ext4_find_entry': 'directory lookup failed (possible directory corruption)',
            'ext4_lookup': 'file lookup failed (possible metadata corruption)',
            'ext4_journal_start': 'journal transaction failed (journal corruption)',
            'ext4_readdir': 'directory read failed (directory data corrupted)',
            'ext4_get_inode_loc': 'inode location failed (inode table corruption)',
            '__ext4_get_inode_loc': 'inode location failed (inode table corruption)',
            'ext4_xattr_get': 'extended attributes read failed',
            'ext4_iget': 'inode read failed (possible inode corruption)',
            'ext4_mb_generate_buddy': 'block allocator error',
            'ext4_validate_block_bitmap': 'block bitmap corrupted',
            'ext4_validate_inode_bitmap': 'inode bitmap corrupted',
            'htree_dirblock_to_tree': 'directory index tree corrupted',
        }
        desc = translations.get(func_name, func_name)
        return desc
    
    def _check_service_failure(self, msg: str, unit: str, invocation: str = ''):
        """Detect critical service failures with enriched context.

        One failure writes several lines ("Main process exited", "Failed with
        result", "Failed to start"). All of them name the same unit, so they
        are one event: the first line carries the exit status, and the last
        lines the service itself wrote say why it stopped."""
        # Skip while apt/dpkg is running. PVE services (pve-cluster,
        # pveproxy, pvedaemon, corosync…) get killed and restarted as a
        # normal part of every package upgrade, so their `service_fail`
        # events during that window are expected noise, not real
        # failures. See `is_apt_active_on_host()` for detection details.
        if is_apt_active_on_host():
            return

        # Filter out noise -- these are normal systemd transient units,
        # not real service failures worth alerting about.
        _NOISE_PATTERNS = [
            r'session-\d+\.scope',          # SSH/login sessions
            r'user@\d+\.service',           # Per-user service managers
            r'user-runtime-dir@\d+',        # User runtime dirs
            r'systemd-coredump@',           # Coredump handlers (transient)
            r'run-.*\.mount',               # Transient mounts
            r'proxmenux-monitor',           # Self-referential: monitor can't alert about itself
        ]
        for noise in _NOISE_PATTERNS:
            if re.search(noise, msg) or re.search(noise, unit):
                return

        # fstrim exits non-zero when a mounted disk does not support discard,
        # as a USB bridge or a remote share does, every time the timer runs.
        # That is what the disk can do, not a failure to act on.
        if ('fstrim.service' in msg or unit == 'fstrim.service') and _fstrim_failed_only_unsupported():
            return
        
        service_patterns = [
            r'Failed to start (.+)',
            r'Unit (\S+) (?:entered failed state|failed)',
            r'(\S+)\.service: (?:Main process exited|Failed with result)',
        ]
        
        for pattern in service_patterns:
            match = re.search(pattern, msg)
            if match:
                if unit.endswith('.service') and unit != 'init.scope':
                    service_name = unit[:-len('.service')]
                else:
                    # "Failed to start <unit> - <description>."
                    service_name = match.group(1).split(' - ', 1)[0].rstrip('.')
                    if service_name.endswith('.service'):
                        service_name = service_name[:-len('.service')]
                display_name = service_name
                
                # Enrich PVE VM/CT services with guest name and context
                pve_match = re.match(
                    r'(pve-container|qemu-server)@(\d+)', service_name)
                if pve_match:
                    svc_type = pve_match.group(1)
                    vmid = pve_match.group(2)
                    vm_name = self._resolve_vm_name(vmid)
                    guest_type = 'CT' if svc_type == 'pve-container' else 'VM'
                    display_name = f"{guest_type} {vm_name} ({vmid})" if vm_name else f"{guest_type} {vmid}"
                
                # Emit directly -- the BurstAggregator in NotificationManager
                # will automatically batch multiple service failures that
                # arrive within the aggregation window (90s).
                now = time.time()
                if now - self._recent_service_failures.get(service_name, 0) < self._dedup_window:
                    return
                self._recent_service_failures = {
                    name: seen for name, seen in self._recent_service_failures.items()
                    if now - seen < self._dedup_window}
                self._recent_service_failures[service_name] = now
                output = _service_output(f'{service_name}.service', invocation)
                self._emit('service_fail', 'WARNING', {
                    'service_name': display_name,
                    'reason': '\n'.join([msg[:300]] + output),
                    'output': output[-1] if output else '',
                    'hostname': self._hostname,
                }, entity='node', entity_id=service_name)
                return
    
    def _resolve_vm_name(self, vmid: str) -> str:
        """Try to resolve VMID to a guest name from PVE config files."""
        if not vmid:
            return ''
        # Check QEMU configs
        for base in ['/etc/pve/qemu-server', '/etc/pve/lxc']:
            conf = os.path.join(base, f'{vmid}.conf')
            try:
                with open(conf) as f:
                    for line in f:
                        if line.startswith('hostname:') or line.startswith('name:'):
                            return line.split(':', 1)[1].strip()
            except (OSError, IOError):
                continue
        return ''
    
    def _check_disk_io(self, msg: str, syslog_id: str, priority: int, entry: Optional[Dict] = None):
        """
        Detect disk I/O errors from kernel messages.
        
        ONLY notifies if ALL conditions are met:
        1. SMART reports FAILED for the affected disk.
        2. The same disk was NOT already notified in the last 24 h.
        
        If SMART is PASSED or UNKNOWN (cannot verify), the error is
        silently ignored -- transient ATA/SCSI bus noise is extremely
        common and does not indicate disk failure.
        """
        # Any user can write to the journal with any identifier and priority;
        # only journald sets the transport. A journal entry must come from
        # the kernel itself.
        if entry is not None:
            if str(entry.get('_TRANSPORT', '') or '') != 'kernel':
                return
        elif syslog_id != 'kernel' and priority > 3:
            return
        
        # The kernel writes "dev sdf1, logical block ...": the name stops
        # at the comma, and a partition is recorded on its disk.
        io_patterns = [
            r'blk_update_request: I/O error.*dev ([^\s,]+)',
            r'Buffer I/O error on dev(?:ice)? ([^\s,]+)',
            r'SCSI error.*sd(\w)',
            r'(ata\d+)[\.\d]*:.*error',
        ]
        
        for pattern in io_patterns:
            match = re.search(pattern, msg)
            if not match:
                continue
            
            raw_device = match.group(1) if match.lastindex else 'unknown'
            
            # Resolve ATA port to physical disk name
            if raw_device.startswith('ata'):
                resolved = self._resolve_ata_to_disk(raw_device)
            else:
                resolved = re.sub(r'\d+$', '', raw_device) if raw_device.startswith('sd') else raw_device
            # A block device or ATA port name; anything else is not one.
            if not (_DEVICE_NAME.fullmatch(raw_device) and _DEVICE_NAME.fullmatch(resolved or '')):
                continue
            
            # ── ALWAYS persist the observation, regardless of severity ──
            # The disk_observation_contract is explicit (memory note
            # disk-observation-contract): every kernel-surfaced disk
            # error must be recorded in disk_observations. The modal
            # histogram is the per-disk audit trail; it must reflect
            # everything the kernel saw, even noise.
            self._record_disk_io_observation(resolved, msg)

            # ── Update sliding 24h rate window for this disk ──
            now = time.time()
            from collections import deque as _deque
            window = self._disk_error_window.setdefault(resolved, _deque())
            window.append(now)
            cutoff = now - self._DISK_ERROR_WINDOW_SECS
            while window and window[0] < cutoff:
                window.popleft()
            rate_24h = len(window)

            # ── Decide severity tier ──
            #   * hard error (UNC, Buffer I/O, medium, unrecovered read)
            #       → CRITICAL on first occurrence, no count threshold.
            #       These are uncorrectable: data is gone.
            #   * SMART self-report FAILED → CRITICAL (firmware admits it).
            #   * rate_24h > _DISK_TIER_CRITICAL → CRITICAL (active failure
            #       even if SMART still says PASSED).
            #   * rate_24h > _DISK_TIER_WARNING → WARNING (suspicious,
            #       worth a heads-up).
            #   * Otherwise → silent observation only (transient noise).
            is_hard_error = bool(self._DISK_HARD_ERR_RE.search(msg))
            smart_health = self._quick_smart_health(resolved)
            if is_hard_error or smart_health == 'FAILED' or rate_24h > self._DISK_TIER_CRITICAL:
                tier = 'critical'
            elif rate_24h > self._DISK_TIER_WARNING:
                tier = 'warning'
            else:
                # Silent — observation already saved, that's enough.
                return

            # ── 24h anti-cascade per (device, tier) ──
            # Independent cooldown per tier so a disk that fires WARNING
            # at noon can still escalate to CRITICAL the same day when
            # the rate jumps past _DISK_TIER_CRITICAL — they're
            # different keys.
            cooldown_key = f'{resolved}:{tier}'
            last_notified = self._disk_io_notified.get(cooldown_key, 0)
            if now - last_notified < self._DISK_IO_COOLDOWN:
                # In-memory says cooldown active. Re-verify in DB in
                # case the user dismissed (which clears the DB entry).
                db_ts = self._get_disk_io_cooldown_from_db(cooldown_key)
                if db_ts is not None and now - db_ts < self._DISK_IO_COOLDOWN:
                    return
                # Dismissed → DB cleared → proceed to notify and refresh state.
                del self._disk_io_notified[cooldown_key]

            self._disk_io_notified[cooldown_key] = now
            self._save_disk_io_notified(cooldown_key, now)

            # ── Build enriched notification ──
            device_info = self._identify_block_device(resolved)

            parts = []
            if tier == 'critical':
                if is_hard_error:
                    parts.append(f'Disk /dev/{resolved}: UNRECOVERABLE error detected')
                elif smart_health == 'FAILED':
                    parts.append(f'Disk /dev/{resolved}: SMART reports FAILED')
                else:
                    parts.append(
                        f'Disk /dev/{resolved}: high I/O error rate '
                        f'({rate_24h} errors in last 24h)'
                    )
            else:  # warning
                parts.append(
                    f'Disk /dev/{resolved}: elevated I/O error rate '
                    f'({rate_24h} errors in last 24h)'
                )

            parts.append(f'SMART status: {smart_health}')

            if device_info:
                parts.append(f'Device: {device_info}')
            else:
                parts.append(f'Device: /dev/{resolved}')

            # Translate the raw kernel error code
            detail = self._translate_ata_error(msg)
            if detail:
                parts.append(f'Error detail: {detail}')

            if tier == 'critical':
                parts.append(f'Action: Replace disk /dev/{resolved} as soon as possible.')
            else:
                parts.append(
                    f'Action: Monitor /dev/{resolved} closely. '
                    f'Plan a backup verification and replacement if rate grows.'
                )
            parts.append(f'  Check details: smartctl -a /dev/{resolved}')

            enriched = '\n'.join(parts)
            dev_display = f'/dev/{resolved}'

            # Capture journal context for AI enrichment.
            # `raw_device` is the original ATA-port literal extracted by the regex
            # (e.g. "ata8"). The previous code used a name `ata_port` that was
            # never defined in this scope — every disk I/O event hit a NameError
            # that the JournalWatcher silently swallowed, suppressing critical
            # disk failure alerts. Audit Tier 6 (Notification stack #1).
            journal_ctx = capture_journal_context(
                keywords=[resolved, raw_device, 'I/O error', 'exception', 'SMART'],
                lines=30
            )

            severity = 'CRITICAL' if tier == 'critical' else 'WARNING'
            self._emit('disk_io_error', severity, {
                'device': dev_display,
                'reason': enriched,
                'hostname': self._hostname,
                'smart_status': smart_health,
                'rate_24h': rate_24h,
                'tier': tier,
                '_journal_context': journal_ctx,
            }, entity='disk', entity_id=resolved)
            return
    
    def _resolve_ata_to_disk(self, ata_port: str) -> str:
        """Resolve an ATA port name (ata8) to a physical disk name (sda)."""
        try:
            port_num = re.search(r'ata(\d+)', ata_port)
            if not port_num:
                return ata_port
            num = port_num.group(1)
            # Check /sys/class/ata_port for the mapping
            import glob as _glob
            for path in _glob.glob(f'/sys/class/ata_port/ata{num}/../../host*/target*/*/block/*'):
                disk_name = os.path.basename(path)
                if disk_name.startswith('sd') or disk_name.startswith('nvme'):
                    return disk_name
            # Fallback: try scsi_host mapping
            for path in _glob.glob(f'/sys/class/ata_port/ata{num}/../../host*/scsi_host/host*/../../target*/*/block/*'):
                disk_name = os.path.basename(path)
                if disk_name.startswith('sd'):
                    return disk_name
            return ata_port
        except Exception:
            return ata_port
    
    def _quick_smart_health(self, disk_name: str) -> str:
        """Quick SMART health check. Returns 'PASSED', 'FAILED', or 'UNKNOWN'."""
        if not disk_name or disk_name.startswith('ata') or disk_name.startswith('zram'):
            return 'UNKNOWN'
        try:
            dev_path = f'/dev/{disk_name}' if not disk_name.startswith('/') else disk_name
            result = subprocess.run(
                ['smartctl', '--health', '-j', dev_path],
                capture_output=True, text=True, timeout=5
            )
            import json as _json
            data = _json.loads(result.stdout)
            passed = data.get('smart_status', {}).get('passed', None)
            if passed is True:
                return 'PASSED'
            elif passed is False:
                return 'FAILED'
            return 'UNKNOWN'
        except Exception:
            return 'UNKNOWN'
    
    def _record_disk_io_observation(self, resolved: str, msg: str):
        """Persist a kernel-journal I/O error as a disk observation.

        Signature classification mirrors HealthMonitor._make_io_obs_signature
        so observations from the real-time journal watcher and the periodic
        dmesg scan dedup into the same row (via the UPSERT on
        disk_registry_id + error_type + error_signature).
        """
        try:
            from health_persistence import health_persistence

            m = msg.lower()
            if re.search(r'exception\s+emask|emask\s+0x|revalidation failed|'
                         r'hard resetting link|serror.*badcrc|comreset|'
                         r'link is slow|status.*drdy', m):
                family = 'ata_connection_error'
            elif re.search(r'i/o error|blk_update_request|medium error|sense key', m):
                family = 'block_io_error'
            elif re.search(r'failed command|fpdma queued', m):
                family = 'ata_failed_command'
            else:
                family = 'generic'

            # Best-effort serial lookup so the observation survives device
            # renames (ata8 -> sdh, USB reconnects, etc.).
            serial = None
            try:
                sm = subprocess.run(
                    ['smartctl', '-i', f'/dev/{resolved}'],
                    capture_output=True, text=True, timeout=3)
                if sm.returncode in (0, 4):
                    for line in sm.stdout.split('\n'):
                        if 'Serial Number' in line or 'Serial number' in line:
                            serial = line.split(':')[-1].strip()
                            break
            except Exception:
                pass

            health_persistence.record_disk_observation(
                device_name=resolved,
                serial=serial,
                error_type='io_error',
                error_signature=f'io_{resolved}_{family}',
                raw_message=f'/dev/{resolved}: {msg.strip()[:200]}',
                severity='critical',
            )
        except Exception as e:
            print(f"[JournalWatcher] Error recording disk io observation: {e}")

    def _record_smartd_observation(self, title: str, message: str):
        """Instance wrapper around the module-level helper.

        See `_record_smartd_observation_impl` below — kept on the class for
        backward compatibility with `JournalWatcher` callers; `ProxmoxHookWatcher`
        also holds its own thin wrapper for the same reason. Audit Tier 6
        (Notification stack #2).
        """
        _record_smartd_observation_impl(title, message)

    @staticmethod
    def _translate_ata_error(msg: str) -> str:
        """Translate common ATA/SCSI error codes to human-readable descriptions."""
        error_codes = {
            'IDNF': 'sector address not found (possible bad sector or cable issue)',
            'UNC': 'uncorrectable read error (bad sector)',
            'ABRT': 'command aborted by drive',
            'AMNF': 'address mark not found (surface damage)',
            'TK0NF': 'track 0 not found (drive hardware failure)',
            'BBK': 'bad block detected',
            'ICRC': 'interface CRC error (cable or connector issue)',
            'MC': 'media changed',
            'MCR': 'media change requested',
            'WP': 'write protected',
        }
        
        parts = []
        for code, description in error_codes.items():
            if code in msg:
                parts.append(description)
        
        if parts:
            return '; '.join(parts)
        
        # Try to extract the Emask/SErr/action codes
        emask = re.search(r'Emask\s+(0x[0-9a-f]+)', msg)
        serr = re.search(r'SErr\s+(0x[0-9a-f]+)', msg)
        action = re.search(r'action\s+(0x[0-9a-f]+)', msg)
        
        if emask or serr:
            info = []
            if emask:
                info.append(f'Error mask: {emask.group(1)}')
            if serr:
                info.append(f'SATA error: {serr.group(1)}')
            if action and action.group(1) == '0x0':
                info.append('auto-recovered')
            return ', '.join(info)
        
        return ''
    
    def _check_backup_start(self, msg: str, syslog_id: str):
        """Detect backup job start from journal messages.
        
        The message "starting new backup job: vzdump ..." is unique and
        definitive -- only a real vzdump invocation produces it.  We match
        purely on message content, regardless of which service emitted it,
        because PVE uses different syslog identifiers depending on how the
        backup was triggered:
          - pvescheduler  (scheduled backups via /etc/pve/jobs.cfg)
          - pvedaemon     (GUI-triggered backups)
          - pvesh         (CLI / API-triggered backups)
          - vzdump        (per-guest "Starting Backup of VM ..." lines)
        
        Trying to maintain a whitelist of syslog_ids is fragile -- new PVE
        versions or plugins may introduce more.  The message pattern itself
        is the reliable indicator.
        """
        
        # Primary pattern: full vzdump command with all arguments
        # Matches both "INFO: starting new backup job: vzdump ..." and
        #               "starting new backup job: vzdump ..."
        match = re.match(r'(?:INFO:\s*)?starting new backup job:\s*vzdump\s+(.*)', msg, re.IGNORECASE)
        
        # Fallback: vzdump also emits per-guest messages like:
        #   "INFO: Starting Backup of VM 104 (lxc)"
        # These fire for EACH guest when a multi-guest vzdump job runs.
        # We SUPPRESS these when a full backup job was recently notified
        # (within 2h window) to avoid spamming one notification per guest.
        # Only use fallback for standalone single-VM backups (manual, no job).
        fallback_guest = None
        if not match:
            fb = re.match(r'(?:INFO:\s*)?Starting Backup of VM (\d+)\s+\((lxc|qemu)\)', msg)
            if fb:
                # If a full job notification was sent recently, suppress per-guest noise
                now = time.time()
                if now - self._last_backup_job_ts < self._BACKUP_JOB_SUPPRESS_WINDOW:
                    return  # Part of an active job -- already notified
                # Restart-tolerant fallback: if the in-memory timestamp was
                # cleared (Monitor restarted mid-job) but PVE still has an
                # active vzdump UPID, this per-guest line is part of that
                # job — drop it instead of emitting a wrong "Backup started
                # on local" with storage default. Reported by JC Miñarro 18/05
                # after a Monitor redeploy during an active PBS backup.
                if is_vzdump_active_on_host():
                    return
                fallback_guest = fb.group(1)
            else:
                return
        
        guests = []
        storage = ''
        mode = ''
        compress = ''
        
        if match:
            raw_args = match.group(1)
            args = raw_args.split()
            i = 0
            while i < len(args):
                arg = args[i]
                if arg.isdigit():
                    guests.append(arg)
                elif arg == '--storage' and i + 1 < len(args):
                    storage = args[i + 1]
                    i += 1
                elif arg == '--mode' and i + 1 < len(args):
                    mode = args[i + 1]
                    i += 1
                elif arg == '--compress' and i + 1 < len(args):
                    compress = args[i + 1]
                    i += 1
                elif arg == '--all' and i + 1 < len(args):
                    if args[i + 1] == '1':
                        guests = ['all']
                    i += 1
                i += 1
        elif fallback_guest:
            guests = [fallback_guest]
        
        # Build the notification body
        reason_parts = []
        
        if guests:
            if guests == ['all']:
                reason_parts.append('VM/CT: All')
            else:
                guest_lines = []
                for gid in guests:
                    # Skip non-guest IDs (0, 1 are not real guests)
                    if gid in ('0', '1'):
                        continue
                    info = self._resolve_vm_info(gid)
                    if info:
                        gname, gtype = info
                        guest_lines.append(f'  {gtype} {gname} ({gid})')
                    else:
                        guest_lines.append(f'  ID {gid}')
                if guest_lines:
                    reason_parts.append('VM/CT:\n' + '\n'.join(guest_lines))
        
        details = []
        if storage:
            details.append(f'\U0001F5C4\uFE0F Storage: {storage}')
        if mode:
            details.append(f'\u2699\uFE0F Mode: {mode}')
        if details:
            reason_parts.append('  |  '.join(details))
        
        reason = '\n'.join(reason_parts) if reason_parts else 'Backup job started'
        
        # Use a stable entity_id that includes the guest list so that
        # different backup jobs produce distinct fingerprints and don't
        # dedup each other, while the SAME job doesn't fire twice.
        guest_key = '_'.join(sorted(guests)) if guests else 'unknown'
        
        # If this was a full job (primary pattern), record timestamp to
        # suppress subsequent per-guest "Starting Backup of VM" messages
        if match:
            self._last_backup_job_ts = time.time()
        
        self._emit('backup_start', 'INFO', {
            'vmid': ', '.join(guests),
            'vmname': '',
            'hostname': self._hostname,
            'user': '',
            'reason': reason,
            'storage': storage or 'local',
        }, entity='backup', entity_id=f'vzdump_{guest_key}')
    
    def _resolve_vm_name(self, vmid: str) -> str:
        """Try to resolve a VMID to its name from PVE config files."""
        info = self._resolve_vm_info(vmid)
        return info[0] if info else ''

    def _resolve_vm_info(self, vmid: str):
        """Resolve a VMID to (name, type) from PVE config files.
        
        Returns tuple (name, 'VM'|'CT') or None if not found.
        type is determined by which config directory the ID was found in:
          /etc/pve/qemu-server -> VM
          /etc/pve/lxc         -> CT
        """
        if not vmid or not vmid.isdigit():
            return None
        type_map = [
            ('/etc/pve/qemu-server', 'VM'),
            ('/etc/pve/lxc', 'CT'),
        ]
        for base, gtype in type_map:
            conf = f'{base}/{vmid}.conf'
            try:
                with open(conf, 'r') as f:
                    for line in f:
                        if line.startswith('name:') or line.startswith('hostname:'):
                            return (line.split(':', 1)[1].strip(), gtype)
            except (OSError, IOError):
                pass
        return None
    
    def _check_cluster_events(self, msg: str, syslog_id: str):
        """Detect cluster split-brain and node disconnect."""
        msg_lower = msg.lower()
        
        # Split-brain
        if any(p in msg_lower for p in ['split-brain', 'split brain',
                                          'fencing required', 'cluster partition']):
            quorum = 'unknown'
            if 'quorum' in msg_lower:
                quorum = 'lost' if 'lost' in msg_lower else 'valid'
            
            self._emit('split_brain', 'CRITICAL', {
                'quorum': quorum,
                'reason': msg[:200],
                'hostname': self._hostname,
            }, entity='cluster', entity_id=self._hostname)
            return
        
        # A peer whose Corosync is stopped cleanly says so before it leaves:
        #   [CFG   ] Node 2 was shut down by sysadmin
        stopped = re.search(r'\bNode (\d+) was shut down by sysadmin', msg)
        if stopped:
            node_name = self._corosync_node_names().get(stopped.group(1))
            if node_name:
                with _JOURNAL_EMIT_LOCK:
                    self._cluster_clean_stops()[node_name] = time.time()
            return

        # This node's own quorum, as corosync logs it:
        #   [QUORUM] This node is within the non-primary component and will NOT provide any services.
        #   [QUORUM] This node is within the primary component and will provide service.
        # A peer that leaves while this node is outside the quorum may have
        # been lost because of this node or its network.
        if 'this node is within the non-primary component' in msg_lower:
            with _JOURNAL_EMIT_LOCK:
                if getattr(self, '_cluster_isolated_at', None) is None:
                    self._cluster_isolated_at = time.time()
            return
        if 'this node is within the primary component' in msg_lower:
            with _JOURNAL_EMIT_LOCK:
                if getattr(self, '_cluster_isolated_at', None) is not None:
                    self._cluster_isolated_at = None
                    self._cluster_quorum_back_at = time.time()
            return

        # Corosync membership change. This is what corosync really logs on
        # the surviving nodes when a peer leaves or comes back:
        #   [TOTEM ] A new membership (1.55) was formed. Members left: 2
        #   [TOTEM ] A new membership (1.5a) was formed. Members joined: 2
        # Only these lines identify a node. pmxcfs' "node lost quorum" is this
        # host losing quorum while a peer is away, never a node of that name.
        if 'a new membership' in msg_lower and 'was formed' in msg_lower:
            names = self._corosync_node_names()
            local_name = socket.gethostname().split('.')[0]
            local_ids = {node_id for node_id, name in names.items() if name == local_name}
            joined = re.search(r'\bjoined:((?:\s+\d+)+)', msg)
            if joined and local_ids & set(joined.group(1).split()):
                # Our own corosync (re)started: the peers it now sees never
                # left the cluster, so they are not reconnections.
                self._cluster_own_join_at = time.time()
            for keyword, event_type in (('left', 'node_disconnect'), ('joined', 'node_reconnect')):
                id_match = re.search(r'\b%s:((?:\s+\d+)+)' % keyword, msg)
                if not id_match:
                    continue
                for node_id in id_match.group(1).split():
                    node_name = names.get(node_id, node_id)
                    if node_name == local_name:
                        continue  # our own corosync (re)starting
                    if event_type == 'node_disconnect':
                        self._hold_node_disconnect(node_name)
                    else:
                        self._node_rejoined(node_name)
            return

    # A corosync restart (package update, maintenance) takes a node out of the
    # membership for a few seconds. Report a departure only when the node is
    # still away after this grace; a quick return is reported as one rejoin.
    CLUSTER_LEAVE_GRACE_SECONDS = 60
    CLUSTER_OWN_JOIN_WINDOW_SECONDS = 30
    CLUSTER_CLEAN_STOP_WINDOW_SECONDS = 30

    def _cluster_pending(self) -> Dict[str, Any]:
        if not hasattr(self, '_cluster_pending_nodes'):
            self._cluster_pending_nodes = {}
        return self._cluster_pending_nodes

    def _cluster_clean_stops(self) -> Dict[str, float]:
        if not hasattr(self, '_cluster_clean_stop_at'):
            self._cluster_clean_stop_at = {}
        return self._cluster_clean_stop_at

    def _hold_node_disconnect(self, node_name: str):
        pending = self._cluster_pending()
        with _JOURNAL_EMIT_LOCK:
            if node_name in pending:
                return
            timer = threading.Timer(self.CLUSTER_LEAVE_GRACE_SECONDS,
                                    self._report_node_disconnect, args=(node_name,))
            timer.daemon = True
            pending[node_name] = (time.time(), timer)
        timer.start()

    def _report_node_disconnect(self, node_name: str):
        with _JOURNAL_EMIT_LOCK:
            if self._cluster_pending().pop(node_name, None) is None:
                return  # it came back in time
            data = {
                'node_name': node_name,
                'hostname': self._hostname,
            }
            if getattr(self, '_cluster_isolated_at', None) is not None:
                data['local_quorum_lost'] = True
            self._emit_unlocked('node_disconnect', 'CRITICAL', data,
                                entity='cluster', entity_id=node_name)

    def _local_quorum_lost_since(self, since: float) -> bool:
        """This node was outside the quorum at some point after `since`."""
        if getattr(self, '_cluster_isolated_at', None) is not None:
            return True
        return getattr(self, '_cluster_quorum_back_at', 0) >= since

    def _node_rejoined(self, node_name: str):
        with _JOURNAL_EMIT_LOCK:
            held = self._cluster_pending().pop(node_name, None)
            stopped_at = self._cluster_clean_stops().pop(node_name, None)
        if held is not None:
            left_at, timer = held
            timer.cancel()
            data = {
                'node_name': node_name,
                'downtime_seconds': max(1, int(round(time.time() - left_at))),
                'hostname': self._hostname,
            }
            # The clean stop is logged just before the node leaves.
            if stopped_at is not None and 0 <= left_at - stopped_at <= self.CLUSTER_CLEAN_STOP_WINDOW_SECONDS:
                data['clean_stop'] = True
            elif self._local_quorum_lost_since(left_at):
                data['local_quorum_lost'] = True
            self._emit('node_reconnect', 'INFO', data, entity='cluster', entity_id=node_name)
            return
        if time.time() - getattr(self, '_cluster_own_join_at', 0) < self.CLUSTER_OWN_JOIN_WINDOW_SECONDS:
            return  # we joined them, they did not come back
        if startup_grace.is_real_system_boot() and _shared_state.is_startup_health_grace():
            return  # this host just booted: it is us joining them
        data = {
            'node_name': node_name,
            'hostname': self._hostname,
        }
        if self._local_quorum_lost_since(time.time() - self.CLUSTER_CLEAN_STOP_WINDOW_SECONDS):
            data['local_quorum_lost'] = True
        self._emit('node_reconnect', 'INFO', data, entity='cluster', entity_id=node_name)

    def _corosync_node_names(self) -> Dict[str, str]:
        """Map corosync node IDs to node names from corosync.conf."""
        for path in ('/etc/pve/corosync.conf', '/etc/corosync/corosync.conf'):
            try:
                with open(path) as f:
                    conf = f.read()
            except OSError:
                continue
            names = {}
            for block in re.findall(r'\bnode\s*\{([^}]*)\}', conf):
                name = re.search(r'^\s*name:\s*(\S+)', block, re.M)
                node_id = re.search(r'^\s*nodeid:\s*(\d+)', block, re.M)
                if name and node_id:
                    names[node_id.group(1)] = name.group(1)
            if names:
                return names
        return {}

    @staticmethod
    def _ups_battery(device: str) -> Dict[str, int]:
        # Never pass journal hostnames, ports or options to upsc. Only sample
        # default-port local devices and share a short budget across both reads.
        local = re.fullmatch(r'([A-Za-z0-9_][A-Za-z0-9_.-]{0,63})(?:@(?:localhost|127\.0\.0\.1)(?::3493)?)?', device)
        if not local:
            return {}
        deadline = time.monotonic() + 0.35
        readings = {}
        for field, limit in (('battery.charge', 100), ('battery.runtime', 9999999)):
            try:
                value = native.bounded_run(
                    ['/usr/bin/upsc', local[1] + '@127.0.0.1:3493', field], deadline, output_bytes=1024)
            except (OSError, native.ProbeError):
                continue
            if re.fullmatch(r'[0-9]{1,7}\n?', value) and int(value) <= limit:
                readings[field.replace('.', '_')] = int(value)
        return readings

    def _check_ups(self, msg: str):
        """Recognize only the standard NUT upsmon notices, never custom commands."""
        if len(msg) > 400:
            return
        target = (r'(?P<device>(?P<name>[A-Za-z0-9_.-]{1,64})'
                  r'(?:@(?:[A-Za-z0-9_.-]{1,253}|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?)?)')
        for pattern, kind, severity in (
            ('UPS %s on battery', 'ups_onbatt', 'WARNING'),
            ('UPS %s on line power', 'ups_online', 'INFO'),
            ('UPS %s battery is low', 'ups_lowbatt', 'CRITICAL'),
            ('Communications with UPS %s lost', 'ups_commbad', 'WARNING'),
            ('UPS %s battery needs to be replaced', 'ups_replbatt', 'WARNING'),
            ('UPS %s: forced shutdown in progress', 'ups_fsd', 'CRITICAL'),
        ):
            match = re.fullmatch(pattern % target, msg)
            if match:
                # Distinguish identically named devices on different NUT servers
                # without forwarding the server address or raw journal record.
                key = hashlib.sha256(match['device'].encode()).hexdigest()[:16]
                battery = {} if kind == 'ups_commbad' else self._ups_battery(match['device'])
                self._emit(kind, severity, {'hostname': self._hostname, 'ups_event': kind,
                                            'ups': match['name'], **battery},
                           entity='ups', entity_id=key)
                return

    def _check_system_shutdown(self, msg: str, syslog_id: str):
        """Detect full-node shutdown or reboot.
        
        ONLY matches definitive signals from PID 1 (systemd) that prove
        the entire node is going down -- NOT individual service restarts.
        
        Severity is INFO, not CRITICAL, because:
        - A planned shutdown/reboot is an administrative action, not an emergency.
        - If the node truly crashes, the monitor dies before it can send anything.
        - Proxmox itself treats these as informational notifications.
        """
        # Strict syslog_id filter: only systemd PID 1 and systemd-logind
        # emit authoritative node-level shutdown messages.
        if syslog_id not in ('systemd', 'systemd-logind'):
            return
        
        msg_lower = msg.lower()
        
        is_reboot = False
        is_shutdown = False
        
        # Reboot signals -- only definitive whole-system messages
        reboot_signals = [
            'system is rebooting',
            'the system will reboot now',
        ]
        for sig in reboot_signals:
            if sig in msg_lower:
                is_reboot = True
                break
        
        # Shutdown/poweroff signals -- only definitive whole-system messages.
        # "shutting down" is deliberately EXCLUDED because many services emit
        # it during normal restarts (e.g. "Shutting down proxy server...").
        # "journal stopped" is EXCLUDED because journald can restart independently.
        if not is_reboot:
            shutdown_signals = [
                'system is powering off',
                'system is halting',
                'the system will power off now',
            ]
            for sig in shutdown_signals:
                if sig in msg_lower:
                    is_shutdown = True
                    break
        
        if is_reboot:
            # Mark shutdown state to suppress VM/CT stop events
            _shared_state.mark_shutdown()
            self._emit('system_reboot', 'INFO', {
                'reason': 'The system is rebooting.',
                'hostname': self._hostname,
            }, entity='node', entity_id='')
        elif is_shutdown:
            # Mark shutdown state to suppress VM/CT stop events
            _shared_state.mark_shutdown()
            self._emit('system_shutdown', 'INFO', {
                'reason': 'The system is shutting down.',
                'hostname': self._hostname,
            }, entity='node', entity_id='')
    
    def _check_permission_change(self, msg: str, syslog_id: str):
        """Detect user permission changes in PVE."""
        permission_patterns = [
            (r'set permissions.*user\s+(\S+)', 'Permission changed'),
            (r'user added to group.*?(\S+)', 'Added to group'),
            (r'user removed from group.*?(\S+)', 'Removed from group'),
            (r'ACL updated.*?(\S+)', 'ACL updated'),
            (r'Role assigned.*?(\S+)', 'Role assigned'),
        ]
        
        for pattern, action in permission_patterns:
            match = re.search(pattern, msg, re.IGNORECASE)
            if match:
                username = match.group(1)
                self._emit('user_permission_change', 'INFO', {
                    'username': username,
                    'change_details': action,
                    'hostname': self._hostname,
                }, entity='user', entity_id=username)
                return
    
    def _check_firewall(self, msg: str, syslog_id: str):
        """Detect firewall issues (not individual drops, but rule errors)."""
        if re.search(r'pve-firewall.*(?:error|failed|unable)', msg, re.IGNORECASE):
            self._emit('firewall_issue', 'WARNING', {
                'reason': msg[:200],
                'hostname': self._hostname,
            }, entity='network', entity_id='')
    
    # ── Emit helper ──
    
    def _emit(self, event_type: str, severity: str, data: Dict,
              entity: str = 'node', entity_id: str = ''):
        """Emit event to queue with short-term deduplication (30s window),
        except for UNTHROTTLED_EVENTS."""
        # A held cluster event is emitted from its timer thread.
        with _JOURNAL_EMIT_LOCK:
            self._emit_unlocked(event_type, severity, data, entity, entity_id)

    def _emit_unlocked(self, event_type: str, severity: str, data: Dict,
                       entity: str = 'node', entity_id: str = ''):
        event = NotificationEvent(
            event_type, severity, data, source='journal',
            entity=entity, entity_id=entity_id,
        )
        
        if event_type in UNTHROTTLED_EVENTS:
            self._queue.put(event)
            return

        now = time.time()
        last = self._recent_events.get(event.fingerprint, 0)
        if now - last < self._dedup_window:
            return  # Skip duplicate within 30s window

        # A second outage immediately after recovery is a new transition.
        if event_type in ('ups_online', 'ups_onbatt'):
            opposite = 'ups_online' if event_type == 'ups_onbatt' else 'ups_onbatt'
            self._recent_events.pop(event.fingerprint.rsplit(':', 1)[0] + ':' + opposite, None)
        self._recent_events[event.fingerprint] = now

        # Cleanup old dedup entries periodically
        if len(self._recent_events) > 200:
            cutoff = now - self._dedup_window * 2
            self._recent_events = {
                k: v for k, v in self._recent_events.items() if v > cutoff
            }

        self._queue.put(event)


# ─── Task Watcher (Real-time) ────────────────────────────────────

class TaskWatcher:
    """Watches /var/log/pve/tasks/index for VM/CT and backup events.
    
    The PVE task index file is appended when tasks start/finish.
    Format: UPID:node:pid:pstart:starttime:type:id:user:
    Final status is recorded when task completes.
    """
    
    TASK_LOG = '/var/log/pve/tasks/index'
    TASK_DIR = '/var/log/pve/tasks'
    
    def _get_task_log_reason(self, upid: str, status: str) -> str:
        """Read the task log file to extract the actual error/warning reason.
        
        Returns a human-readable reason extracted from the task log,
        or falls back to the status code if log cannot be read.
        """
        try:
            # Parse UPID to find log file
            # UPID format: UPID:node:pid:pstart:starttime:type:id:user:
            # Example: UPID:pve:0000F234:0000B890:67890ABC:qmstart:100:root@pam:
            parts = upid.split(':')
            if len(parts) < 5:
                return status
            
            # Task logs are stored in /var/log/pve/tasks/X/UPID
            # where X is the LAST character of starttime hex (uppercase)
            # Example: starttime=69CE20CF -> subdirectory is "F"
            # The starttime field (parts[4]) is a hex timestamp
            starttime_hex = parts[4]
            if starttime_hex:
                # LAST character of hex starttime determines subdirectory
                subdir = starttime_hex[-1].upper()
                # The log filename is the full UPID INCLUDING the trailing colon
                # Proxmox names the file exactly as the UPID (with colon at end)
                log_path = os.path.join(self.TASK_DIR, subdir, upid)
                
                if os.path.exists(log_path):
                    with open(log_path, 'r', errors='replace') as f:
                        lines = f.readlines()
                    
                    # Look for error/warning messages in the log
                    # Proxmox uses various patterns: "WARN:", "warning:", "error:", etc.
                    error_lines = []
                    for line in lines:
                        line_strip = line.strip()
                        line_lower = line_strip.lower()
                        
                        # Skip empty lines and status lines at the end
                        if not line_strip or line_strip.startswith('TASK '):
                            continue
                        
                        # Capture warning/error lines with various patterns
                        # Proxmox uses: "WARN: ...", "warning: ...", "error: ...", "ERROR: ..."
                        is_warning_error = any(kw in line_lower for kw in [
                            'warn:', 'warning:', 'error:', 'failed', 'failure',
                            'unable to', 'cannot', 'exception', 'critical',
                            'certificate', 'expired', 'expires'  # EFI cert warnings
                        ])
                        
                        # Also check for lines starting with common prefixes
                        starts_with_prefix = any(line_strip.upper().startswith(p) for p in [
                            'WARN:', 'WARNING:', 'ERROR:', 'CRITICAL:', 'FATAL:'
                        ])
                        
                        if is_warning_error or starts_with_prefix:
                            if len(line_strip) < 300:  # Reasonable length
                                error_lines.append(line_strip)
                    
                    if error_lines:
                        # Return the most relevant lines (up to 5 for better context)
                        return '; '.join(error_lines[:5])
            
            return status
        except Exception as e:
            # Log error for debugging but return status as fallback
            return status

    def _get_task_context(self, upid: str, task_type: str) -> dict:
        """Extract task-type-specific fields from a task log.

        For snapshots and migrations the interesting metadata (snapshot
        name, target node) lives inside the task log body — not in the
        UPID itself. Without it, `snapshot_complete` bodies render as
        `Snapshot "" created` and `migration_complete` as `... migrated
        to node .` — both real rendering bugs.
        """
        wanted = None
        if task_type in ('qmsnapshot', 'vzsnapshot'):
            wanted = 'snapshot'
        elif task_type in ('qmigrate', 'vzmigrate'):
            wanted = 'migration'
        if wanted is None:
            return {}
        try:
            parts = upid.split(':')
            if len(parts) < 5:
                return {}
            starttime_hex = parts[4]
            if not starttime_hex:
                return {}
            subdir = starttime_hex[-1].upper()
            log_path = os.path.join(self.TASK_DIR, subdir, upid)
            if not os.path.exists(log_path):
                return {}
            with open(log_path, 'r', errors='replace') as f:
                head = ''.join(f.readline() for _ in range(30))
            ctx: dict = {}
            if wanted == 'snapshot':
                m = (re.search(r"snapshot\s+['\"]([^'\"\n]{1,80})['\"]", head, re.IGNORECASE)
                     or re.search(r"snapshot(?:\s+name)?\s+([A-Za-z0-9._\-]{1,80})", head, re.IGNORECASE))
                if m:
                    ctx['snapshot_name'] = m.group(1).strip()
            elif wanted == 'migration':
                m = (re.search(r"to\s+node\s+([A-Za-z0-9._\-]{1,60})", head, re.IGNORECASE)
                     or re.search(r"migration to\s+(?:node\s+)?([A-Za-z0-9._\-]{1,60})", head, re.IGNORECASE))
                if m:
                    ctx['target_node'] = m.group(1).strip()
            return ctx
        except Exception:
            return {}

    # Map PVE task types to our event types
    TASK_MAP = {
        'qmstart':    ('vm_start',    'INFO'),
        'qmstop':     ('vm_stop',     'INFO'),
        'qmshutdown': ('vm_shutdown', 'INFO'),
        'qmreboot':   ('vm_restart',  'INFO'),
        'qmreset':    ('vm_restart',  'INFO'),
        'vzstart':    ('ct_start',    'INFO'),
        'vzstop':     ('ct_stop',     'INFO'),
        'vzshutdown': ('ct_shutdown', 'INFO'),
        'vzreboot':   ('ct_restart',  'INFO'),
        'vzdump':     ('backup_start', 'INFO'),
        'qmsnapshot': ('snapshot_complete', 'INFO'),
        'vzsnapshot': ('snapshot_complete', 'INFO'),
        'qmigrate':   ('migration_start', 'INFO'),
        'vzmigrate':  ('migration_start', 'INFO'),
    }
    
    def __init__(
        self,
        event_queue: Queue,
        guest_lifecycle_callback: Optional[Callable[[str, str, str], None]] = None,
    ):
        self._queue = event_queue
        # Reuse the exact PVE task transition already responsible for
        # VM/CT lifecycle notifications. Consumers such as the modal cache
        # can subscribe without introducing a second status poller.
        self._guest_lifecycle_callback = guest_lifecycle_callback
        self._running = False
        self._thread: Optional[threading.Thread] = None
        # `_hostname` is exposed as a @property below so every read returns
        # the *current* alias from the settings DB (TTL-cached for 5 s in
        # _hostname()). The old `__init__`-time cache made a fresh Display
        # Name require a service restart to take effect.
        self._last_position = 0
        # Cache for active vzdump detection
        self._vzdump_active_cache: float = 0  # timestamp of last positive check
        self._vzdump_cache_ttl = 5  # cache result for 5s
        # Internal tracking: when we see a vzdump task without an end status,
        # we mark the timestamp. When we see it complete (status=OK/ERROR),
        # we clear it. This supplements the /var/log/pve/tasks/active check
        # to avoid timing gaps.
        self._vzdump_running_since: float = 0  # 0 = no vzdump tracked
        self._vzdump_grace_period = 120  # seconds after vzdump ends to still suppress
        # Track active-file UPIDs we've already seen, to avoid duplicate backup_start
        self._seen_active_upids: set = set()

    @property
    def _hostname(self) -> str:
        return _hostname()

    def start(self):
        if self._running:
            return
        self._running = True

        # Start at end of file
        if os.path.exists(self.TASK_LOG):
            try:
                self._last_position = os.path.getsize(self.TASK_LOG)
            except OSError:
                self._last_position = 0
        
        # Pre-load active UPIDs so we don't fire backup_start for already-running jobs
        if os.path.exists(self.TASK_ACTIVE):
            try:
                with open(self.TASK_ACTIVE, 'r') as f:
                    for line in f:
                        upid = line.strip().split()[0] if line.strip() else ''
                        if upid:
                            self._seen_active_upids.add(upid)
            except Exception:
                pass
        
        self._thread = threading.Thread(target=self._watch_loop, daemon=True,
                                        name='task-watcher')
        self._thread.start()
    
    def stop(self):
        self._running = False
    
    def _is_vzdump_active(self) -> bool:
        """Check if a vzdump (backup) job is currently running or recently finished.
        
        Two-layer detection:
        1. Internal tracking: TaskWatcher marks vzdump start/end with a grace period
           (covers the case where the VM restart arrives milliseconds after vzdump ends)
        2. /var/log/pve/tasks/active: reads the active task file and verifies PID
        
        This combination eliminates timing gaps that caused false VM notifications.
        """
        now = time.time()
        
        # Layer 1: Internal tracking (most reliable, no file I/O)
        if self._vzdump_running_since > 0:
            elapsed = now - self._vzdump_running_since
            if elapsed < self._vzdump_grace_period:
                return True
            else:
                # Grace period expired -- clear the tracking
                self._vzdump_running_since = 0
        
        # Layer 2: /var/log/pve/tasks/active (catches vzdump started by other nodes or cron)
        # Negative cache: if we recently confirmed NO vzdump, skip the check
        if hasattr(self, '_vzdump_negative_cache') and \
           now - self._vzdump_negative_cache < self._vzdump_cache_ttl:
            return False
        # Positive cache
        if now - self._vzdump_active_cache < self._vzdump_cache_ttl:
            return True
        
        active_file = '/var/log/pve/tasks/active'
        try:
            with open(active_file, 'r') as f:
                for line in f:
                    # UPID format: UPID:node:pid:pstart:starttime:type:id:user:
                    if ':vzdump:' in line:
                        # Verify the PID is still alive
                        parts = line.strip().split(':')
                        if len(parts) >= 3:
                            try:
                                # PID in UPID is HEXADECIMAL
                                pid = int(parts[2], 16)
                                os.kill(pid, 0)  # Signal 0 = just check existence
                                self._vzdump_active_cache = now
                                return True
                            except (ValueError, ProcessLookupError, PermissionError):
                                pass  # PID not found or not a number -- stale entry
        except (OSError, IOError):
            pass
        
        self._vzdump_negative_cache = now
        return False
    
    TASK_ACTIVE = '/var/log/pve/tasks/active'
    
    def _watch_loop(self):
        """Poll task index for completions AND active file for new starts."""
        while self._running:
            try:
                # 1. Check index for completed tasks
                if os.path.exists(self.TASK_LOG):
                    current_size = os.path.getsize(self.TASK_LOG)
                    
                    if current_size < self._last_position:
                        # File was truncated/rotated
                        self._last_position = 0
                    
                    if current_size > self._last_position:
                        with open(self.TASK_LOG, 'r') as f:
                            f.seek(self._last_position)
                            new_lines = f.readlines()
                            self._last_position = f.tell()
                        
                        for line in new_lines:
                            self._process_task_line(line.strip())
                
                # 2. Check active file for newly started tasks (backup start)
                self._check_active_tasks()
                
            except Exception as e:
                print(f"[TaskWatcher] Error reading task log: {e}")
            
            time.sleep(5)  # Check every 5 seconds (reduced from 2s for efficiency)
    
    def _check_active_tasks(self):
        """Scan /var/log/pve/tasks/active to track vzdump for VM suppression.
        
        This does NOT emit backup_start notifications (the JournalWatcher
        handles that via the 'starting new backup job' log message, which
        contains the full guest list and parameters).
        
        This only keeps _vzdump_running_since updated so that
        _is_vzdump_active() can suppress VM start/stop notifications
        during backup operations.
        """
        if not os.path.exists(self.TASK_ACTIVE):
            return
        
        try:
            current_upids = set()
            found_vzdump = False
            with open(self.TASK_ACTIVE, 'r') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split()
                    if not parts:
                        continue
                    upid = parts[0]
                    current_upids.add(upid)

                    if ':vzdump:' not in upid:
                        continue

                    # PVE writes each line in tasks/active as:
                    #   "<UPID> 1"                                    ← task still running
                    #   "<UPID> 1 <endtime_hex> <STATUS>"             ← task already finished
                    # PVE doesn't always prune finished rows from this
                    # file (observed on RimegraVE 19/05: 25 OK/error
                    # entries lingering for hours after job end). Just
                    # matching ':vzdump:' kept `_vzdump_running_since`
                    # permanently fresh, which then made
                    # `_is_vzdump_active()` return True forever and
                    # silenced every vm_start / vm_stop / vm_shutdown
                    # via the _BACKUP_NOISE filter. Only treat the row
                    # as a live vzdump when no end-time / status has
                    # been written yet (≤ 2 fields: UPID + version).
                    if len(parts) <= 2:
                        found_vzdump = True

            # Keep _vzdump_running_since fresh as long as vzdump is in active
            if found_vzdump:
                self._vzdump_running_since = time.time()
            
            # Cleanup stale UPIDs
            stale = self._seen_active_upids - current_upids
            self._seen_active_upids -= stale
            # Track new ones
            self._seen_active_upids |= current_upids
            
        except Exception as e:
            print(f"[TaskWatcher] Error reading active tasks: {e}")
    
    def _process_task_line(self, line: str):
        """Process a single task index line.
        
        PVE task index format (space-separated):
        UPID endtime status
        Where UPID = UPID:node:pid:pstart:starttime:type:id:user:
        """
        if not line:
            return
        
        parts = line.split()
        if not parts:
            return
        
        upid = parts[0]
        # Status can be multi-word like "WARNINGS: 1" or "OK"
        # Format: UPID TIMESTAMP STATUS [...]
        # Join everything after timestamp as status
        status = ' '.join(parts[2:]) if len(parts) >= 3 else ''
        
        # Parse UPID
        upid_parts = upid.split(':')
        if len(upid_parts) < 8:
            return
        
        task_type = upid_parts[5]
        vmid = upid_parts[6]
        user = upid_parts[7]
        
        # Get VM/CT name
        vmname = self._get_vm_name(vmid) if vmid else ''
        
        # A destroyed guest frees its VMID. It has no notification of its
        # own, but the cache listener must forget what belonged to it.
        if task_type in ('vzdestroy', 'qmdestroy'):
            if status == 'OK' and self._guest_lifecycle_callback:
                guest_type = 'lxc' if task_type == 'vzdestroy' else 'qemu'
                try:
                    self._guest_lifecycle_callback(vmid, guest_type, 'destroy')
                except Exception as exc:
                    print(f'[TaskWatcher] guest lifecycle callback failed for '
                          f'{guest_type} {vmid}: {exc}', flush=True)
            return

        # Map to event type
        event_info = self.TASK_MAP.get(task_type)
        if not event_info:
            return
        
        event_type, default_severity = event_info
        
        # Track vzdump (backup) tasks internally for VM suppression.
        # When a vzdump starts (no status yet), mark it.  When it completes
        # (status = OK or ERROR), keep a grace period for the post-backup
        # VM restart that follows shortly after.
        if task_type == 'vzdump':
            if not status:
                # Backup just started -- track it
                self._vzdump_running_since = time.time()
            else:
                # Backup just finished -- start grace period for VM restarts
                self._vzdump_running_since = time.time()  # will expire via grace_period
        
        # Check if task failed or completed with warnings
        # WARNINGS means the task completed but with non-fatal issues (e.g., EFI cert warnings)
        # The VM/CT DID start successfully, just with caveats
        # Status format can be "WARNINGS: N" where N is the count, so use startswith
        is_warning = status and status.upper().startswith('WARNINGS')
        is_error = status and status != 'OK' and not is_warning and status != ''
        
        if is_error:
            # Override to failure event - task actually failed
            if 'start' in event_type:
                event_type = event_type.replace('_start', '_fail')
            elif 'complete' in event_type:
                event_type = event_type.replace('_complete', '_fail')
            severity = 'CRITICAL'
        elif is_warning:
            # Task completed with warnings - VM/CT started but has issues
            # Use specific warning event types for better messaging
            if event_type == 'vm_start':
                event_type = 'vm_start_warning'
            elif event_type == 'ct_start':
                event_type = 'ct_start_warning'
            elif event_type == 'backup_start':
                event_type = 'backup_warning'  # Backup finished with warnings
            elif event_type == 'migration_start':
                event_type = 'migration_warning'  # Migration finished with warnings
            severity = 'WARNING'
        elif status == 'OK':
            # Task completed successfully
            if event_type == 'backup_start':
                event_type = 'backup_complete'
            elif event_type == 'migration_start':
                event_type = 'migration_complete'
            severity = 'INFO'
        else:
            # Task just started (no status yet)
            severity = default_severity
        
        # Get the actual reason from task log if error or warning
        if is_error or is_warning:
            reason = self._get_task_log_reason(upid, status)
        else:
            reason = ''

        # Populate task-type-specific fields (target_node for migrations,
        # snapshot_name for snapshots) so the corresponding template bodies
        # don't render "to node ." or `Snapshot ""`.
        ctx = self._get_task_context(upid, task_type)

        data = {
            'vmid': vmid,
            'vmname': vmname or f'ID {vmid}',
            'hostname': self._hostname,
            'user': user,
            'reason': reason,
            'target_node': ctx.get('target_node', ''),
            'size': '',
            'snapshot_name': ctx.get('snapshot_name', ''),
        }
        
        # Determine entity type from task type
        entity = 'ct' if task_type.startswith('vz') else 'vm'

        # A completed PVE lifecycle task is the existing source of truth for
        # start/stop/restart notifications. Publish the same transition to
        # the optional cache listener before notification-only suppression
        # (backup/startup aggregation, disabled channels, cooldowns) so cache
        # correctness never depends on whether a message is delivered.
        lifecycle_actions = {
            'qmstart': ('qemu', 'start'),
            'qmstop': ('qemu', 'stop'),
            'qmshutdown': ('qemu', 'stop'),
            'qmreboot': ('qemu', 'reboot'),
            'qmreset': ('qemu', 'reboot'),
            'vzstart': ('lxc', 'start'),
            'vzstop': ('lxc', 'stop'),
            'vzshutdown': ('lxc', 'stop'),
            'vzreboot': ('lxc', 'reboot'),
        }
        lifecycle = lifecycle_actions.get(task_type)
        if (lifecycle and self._guest_lifecycle_callback
                and not is_error and (status == 'OK' or is_warning)):
            try:
                self._guest_lifecycle_callback(vmid, lifecycle[0], lifecycle[1])
            except Exception as exc:
                print(f'[TaskWatcher] guest lifecycle callback failed for '
                      f'{lifecycle[0]} {vmid}: {exc}', flush=True)
        
        # Backup completion/failure and replication events are handled
        # EXCLUSIVELY by the PVE webhook, which delivers richer data (full
        # logs, sizes, durations, filenames).  TaskWatcher skips these to
        # avoid duplicates.
        # NOTE: backup_start and backup_warning are NOT in this set --
        # PVE's webhook only fires when backup FINISHES with OK or ERROR,
        # but WARNINGS come through TaskWatcher with richer context.
        _WEBHOOK_EXCLUSIVE = {'backup_complete', 'backup_fail',
                              'replication_complete', 'replication_fail'}
        if event_type in _WEBHOOK_EXCLUSIVE:
            return
        
        # Suppress VM/CT start/stop/shutdown while a vzdump is active.
        # These are backup-induced operations (mode=stop), not user actions.
        # Exception: if a VM/CT FAILS or has WARNINGS, that IS important.
        # We check BOTH our in-memory tracking (`_is_vzdump_active`) AND
        # `tasks/active` on disk (`is_vzdump_active_on_host`). The disk
        # check survives Monitor restarts mid-backup, which otherwise
        # cleared `_vzdump_running_since` and exposed the post-restart
        # shutdown notifications to the user (JC Miñarro 18/05).
        _BACKUP_NOISE = {'vm_start', 'vm_stop', 'vm_shutdown', 'vm_restart',
                         'ct_start', 'ct_stop', 'ct_shutdown', 'ct_restart'}
        if event_type in _BACKUP_NOISE and not is_error and not is_warning:
            if self._is_vzdump_active() or is_vzdump_active_on_host():
                return
        
        # Suppress VM/CT stop/shutdown during host shutdown/reboot.
        # When the host shuts down, all VMs/CTs stop - that's expected behavior,
        # not something that needs individual notifications.
        # Exception: errors and warnings should still be notified.
        _SHUTDOWN_NOISE = {'vm_stop', 'vm_shutdown', 'ct_stop', 'ct_shutdown'}
        if event_type in _SHUTDOWN_NOISE and not is_error and not is_warning:
            if _shared_state.is_host_shutting_down():
                return
        
        # During startup period, aggregate VM/CT starts into a single message.
        # Instead of N individual "VM X started" messages, collect them and
        # let PollingCollector emit one "System startup: X VMs, Y CTs started".
        # Exception: errors and warnings should NOT be aggregated - notify immediately.
        # Manual starts (onboot=0) within the grace period also bypass the
        # aggregator: a user manually starting a VM right after boot wants
        # the individual confirmation, not their action silently rolled into
        # the autostart summary.
        _STARTUP_EVENTS = {'vm_start', 'ct_start'}
        if event_type in _STARTUP_EVENTS and not is_error and not is_warning:
            if _shared_state.is_startup_period():
                vm_type = 'ct' if event_type == 'ct_start' else 'vm'
                if self._is_autostart_vm(vmid, vm_type):
                    _shared_state.add_startup_vm(vmid, vmname or f'ID {vmid}', vm_type)
                    return
                # else: manual start — fall through to immediate notification
        
        self._queue.put(NotificationEvent(
            event_type, severity, data, source='tasks',
            entity=entity, entity_id=vmid,
        ))
    
    def _get_vm_name(self, vmid: str) -> str:
        """Try to resolve VMID to name via config files."""
        if not vmid:
            return ''

        # Try QEMU
        conf_path = f'/etc/pve/qemu-server/{vmid}.conf'
        name = self._read_name_from_conf(conf_path)
        if name:
            return name

        # Try LXC
        conf_path = f'/etc/pve/lxc/{vmid}.conf'
        name = self._read_name_from_conf(conf_path)
        if name:
            return name

        return ''

    @staticmethod
    def _is_autostart_vm(vmid: str, vm_type: str) -> bool:
        """Return True iff the VM/CT has `onboot: 1` in its PVE config.

        Used to decide whether a start during the boot grace period is part
        of the autostart sweep (aggregate into the summary) or a manual
        action by the user (deliver individually). When in doubt — the
        config can't be read or the line is missing — assume autostart so
        we err on the quiet side.
        """
        if not vmid:
            return True
        conf_path = (
            f'/etc/pve/qemu-server/{vmid}.conf'
            if vm_type == 'vm'
            else f'/etc/pve/lxc/{vmid}.conf'
        )
        try:
            if not os.path.exists(conf_path):
                return True
            with open(conf_path, 'r') as f:
                for line in f:
                    if line.startswith('onboot:'):
                        val = line.split(':', 1)[1].strip()
                        return val == '1'
            # No `onboot` key => default is 0 (not autostart).
            return False
        except (IOError, PermissionError):
            return True
    
    @staticmethod
    def _read_name_from_conf(path: str) -> str:
        """Read 'name:' or 'hostname:' from PVE config file."""
        try:
            if not os.path.exists(path):
                return ''
            with open(path, 'r') as f:
                for line in f:
                    if line.startswith('name:'):
                        return line.split(':', 1)[1].strip()
                    if line.startswith('hostname:'):
                        return line.split(':', 1)[1].strip()
        except (IOError, PermissionError):
            pass
        return ''


# ─── Polling Collector ────────────────────────────────────────────

class PollingCollector:
    """Periodic collector that polls health state independently.
    
    Architecture:
    - Completely independent from Health Monitor's suppression system.
      Suppression Duration only affects the UI health badge; it NEVER blocks
      notifications.
    - Reads ``get_active_errors()`` (ALL active errors, even suppressed ones)
      and decides when to notify based on its own 24-hour cycle.
    - For *new* errors (first_seen within the last poll interval), notifies
      immediately.
    - For *persistent* errors (already known), re-notifies once every 24 h.
    - Update checks run on their own 24-h timer and include security counts.
    
    Tracking is stored in ``notification_last_sent`` (same DB).
    """
    
    DIGEST_INTERVAL = 86400       # 24 h default between re-notifications
    UPDATE_CHECK_INTERVAL = 86400 # 24 h between update scans
    NEW_ERROR_WINDOW = 120        # seconds – errors younger than this are "new"
    
    # Per-category anti-oscillation cooldowns (seconds).
    # When an error resolves briefly and reappears, we still respect this
    # interval before notifying again.  This prevents "semi-cascades" where
    # the same root cause generates many slightly different notifications.
    #
    # Key = health_persistence category name
    # Value = minimum seconds between notifications for the same error_key
    _CATEGORY_COOLDOWNS = {
        # Category cooldown: minimum time between DIFFERENT errors of the same category
        # This prevents notification storms when multiple issues arise together
        'disks':        86400,   # 24h - I/O errors are persistent hardware issues
        'smart':        86400,   # 24h - SMART errors same as I/O
        'zfs':          86400,   # 24h - ZFS pool issues are persistent
        'storage':      3600,    # 1h  - storage availability can oscillate
        'network':      1800,    # 30m - network can flap
        'pve_services': 1800,    # 30m - services can restart/oscillate
        'temperature':  3600,    # 1h  - temp can fluctuate near thresholds
        'logs':         3600,    # 1h  - repeated log patterns
        'vms':          1800,    # 30m - VM state oscillation
        'vmct':         1800,    # 30m - VM/CT state oscillation
        'security':     3600,    # 1h  - auth failures tend to be bursty
        'cpu':          1800,    # 30m - CPU spikes can be transient
        'memory':       1800,    # 30m - memory pressure oscillation
        'disk':         3600,    # 1h  - disk space can fluctuate near threshold
        'updates':      86400,   # 24h - update info doesn't change fast
    }
    
    # Global cooldown: minimum time before the SAME error can be re-notified
    # This is independent of category - same error_key cannot repeat before this time
    SAME_ERROR_COOLDOWN = 86400  # 24 hours
    
    _ENTITY_MAP = {
        'cpu': ('node', ''), 'memory': ('node', ''), 'temperature': ('node', ''),
        'load': ('node', ''),
        'disk': ('storage', ''), 'disks': ('storage', ''), 'smart': ('storage', ''),
        'zfs': ('storage', ''), 'storage': ('storage', ''),
        'network': ('network', ''),
        'pve_services': ('node', ''), 'security': ('user', ''),
        'updates': ('node', ''), 'logs': ('node', ''), 'vms': ('vm', ''),
    }
    
    # Map health-persistence category names to our TEMPLATES event types.
    # These must match keys in notification_templates.TEMPLATES exactly.
    _CATEGORY_TO_EVENT_TYPE = {
        'cpu': 'cpu_high',
        'memory': 'ram_high',
        'load': 'load_high',
        'temperature': 'temp_high',
        'disk': 'disk_space_low',
        'disks': 'disk_io_error',         # I/O errors from health monitor
        'smart': 'disk_io_error',         # SMART errors from health monitor
        'zfs': 'disk_io_error',           # ZFS pool/disk errors
        'storage': 'storage_unavailable',
        'network': 'network_down',
        'pve_services': 'service_fail',
        # Certificates, uptime, failed logins in 24h and Fail2Ban bans: none
        # of them is a single failed login, which auth_fail describes.
        'security': 'health_issue_new',
        'updates': 'update_summary',
        'logs': 'system_problem',
        'vms': 'system_problem',
    }
    
    AI_MODEL_CHECK_INTERVAL = 86400  # 24h between AI model availability checks
    
    def __init__(self, event_queue: Queue, poll_interval: int = 60):
        self._queue = event_queue
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._poll_interval = poll_interval
        # `_hostname` is exposed as a @property below so every read returns
        # the *current* alias from the settings DB (TTL-cached for 5 s in
        # _hostname()). The old `__init__`-time cache made a fresh Display
        # Name require a service restart to take effect.
        self._battery_names = ()
        self._battery_power = None
        self._battery_lows = set()
        self._last_update_check = 0
        self._last_proxmenux_check = 0
        self._last_ai_model_check = 0
        # Sprint 12D: post-install function updates check, on the same
        # 24h cooldown as the Proxmox/ProxMenux update checks. Notify
        # once for each genuinely new available version. The persistent
        # history is stored in updates_available.json beside the scan.
        self._last_post_install_check = 0
        # Re-open that announcement once per service start, so a host
        # carrying optimizations it never applied surfaces them again
        # after a ProxMenux update or a node reboot instead of staying
        # silent forever. Consumed by the first check cycle.
        self._post_install_startup_reset_pending = True
        # Sprint 14.7: fingerprint (item_id → latest_version) of the
        # last managed-installs update notification, across all types
        # in the registry. A new notification fires when the
        # fingerprint changes — covers both "different latest version
        # of same item" and "new item appeared in the registry that
        # has an update".
        self._last_managed_check = 0
        self._last_change_probe = 0
        self._notified_managed_updates: dict[str, str] = {}
        # LXC notifications are grouped — one event per polling cycle
        # covering every running Debian/Ubuntu CT with pending apt
        # updates. The fingerprint encodes the per-CT state so a stable
        # batch doesn't re-notify while a meaningful change does.
        self._notified_lxc_batch: str | None = None
        self._notified_vm_updates: dict[str, str] = {}
        # Track notified ProxMenux versions to avoid duplicates
        self._notified_proxmenux_version: str | None = None
        self._notified_proxmenux_beta_version: str | None = None
        # In-memory cache: error_key -> last notification timestamp
        self._last_notified: Dict[str, float] = {}
        self._snapshot_batch: Optional[SnapshotBatch] = None
        # In-memory cache: error_key -> severity actually sent in the last
        # notification. Decoupled from `_known_errors[k].severity` (which
        # always reflects the most-recent DB row) so a recovery message
        # quotes the same severity the user saw. Without this, an error
        # that fired WARNING, silently escalated to CRITICAL during its
        # 24h same-key cooldown, then resolved, would be reported as
        # "previous severity: CRITICAL" — confusing the operator who only
        # ever saw the WARNING. Not persisted across restarts: the
        # post-restart first-poll guard (`_first_poll_done`) already
        # suppresses spurious recoveries.
        self._notified_severity: Dict[str, str] = {}
        # Track known error keys + metadata so we can detect new ones AND emit recovery
        # Dict[error_key, dict(category, severity, reason, first_seen, error_key)]
        self._known_errors: Dict[str, dict] = {}
        self._first_poll_done = False
        # Cache of "is this device on USB?" lookups. Disks don't change bus
        # in runtime, so we can avoid one `readlink -f /sys/block/<dev>`
        # subprocess per disk-with-error per poll cycle. Key: bare device
        # name (no /dev/). Value: bool (True = USB).
        self._is_usb_cache: Dict[str, bool] = {}

    @property
    def _hostname(self) -> str:
        return _hostname()

    @staticmethod
    def _guest_storage_error_is_now_foreign(error_key: str, old_meta: dict) -> bool:
        """Return True when a disappearing guest-capacity error moved nodes.

        Older versions recorded `lxc_disk_<vmid>` and `vm_disk_<vmid>` on
        every cluster member because the health check consumed the unfiltered
        cluster resource list. A normal `resolved_keys` transition would make
        those foreign records produce one final, false recovery after the
        ownership filter is installed. The same distinction matters during a
        real migration: leaving the old node is not recovery.

        Prefer the current cluster owner over the historical details, because
        a legitimate local alert can subsequently migrate. The stored node is
        only a fallback for a guest no longer present in the resource list.
        """
        match = re.fullmatch(r'(?:lxc|vm)_disk_(\d+)', str(error_key or ''))
        if not match:
            return False

        try:
            import flask_server  # deferred: flask_server imports this module
            local_node = str(flask_server.get_proxmox_node_name() or '')
            resources = flask_server.get_cached_pvesh_cluster_resources_vm() or []
            vmid = match.group(1)
            for resource in resources:
                if str(resource.get('vmid', '')) != vmid:
                    continue
                if resource.get('type') not in ('lxc', 'qemu', 'vm'):
                    continue
                owner = str(resource.get('node') or '')
                if owner and local_node:
                    return owner != local_node
        except Exception:
            local_node = ''

        details = old_meta.get('details') if isinstance(old_meta, dict) else None
        if isinstance(details, str):
            try:
                details = json.loads(details)
            except (json.JSONDecodeError, TypeError):
                details = None
        if isinstance(details, dict):
            owner = str(details.get('node') or '')
            if owner and local_node:
                return owner != local_node
        return False

    def start(self):
        if self._running:
            return
        self._running = True
        self._load_last_notified()
        # Load the previous-poll metadata snapshot so the FIRST poll after a
        # service restart can both (a) treat errors that were already known
        # as known (not new), and (b) emit recovery notifications for errors
        # that resolved during downtime. Without this the watermark resets
        # on every restart and a 7-min restart window is a recovery blind
        # spot. Audit Tier 6 — `PollingCollector` watermark no persiste +
        # primera ejecución no emite recovery.
        self._load_known_errors_meta()
        if self._known_errors:
            # We have a persisted snapshot — first poll is no longer "first"
            # for the purposes of new-error / recovery decisions.
            self._first_poll_done = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True,
                                        name='polling-collector')
        self._thread.start()
    
    def stop(self):
        self._running = False
    
    def _sleep_until_offset(self, cycle_start: float, offset: float):
        """Sleep until the specified offset within the current cycle."""
        target = cycle_start + offset
        now = time.time()
        if now < target:
            time.sleep(target - now)
    
    # ── Main loop ──────────────────────────────────────────────
    
    # Categories where transient errors are suppressed during startup grace period.
    # Now using centralized startup_grace module for consistency.
    
    def _poll_loop(self):
        """Main polling loop."""
        # Initial delay to let health monitor and external services warm up.
        # PBS storage, NFS mounts, VMs with guest agent all need time after boot.
        for _ in range(60):
            if not self._running:
                return
            time.sleep(1)
        
        # Staggered execution: spread checks across the polling interval
        # to avoid CPU spikes when multiple checks run simultaneously.
        # Schedule: health=10s, updates=30s, proxmenux=45s, post_install=47s, ai_model=50s, change_probe=55s
        STAGGER_HEALTH = 10
        STAGGER_UPDATES = 30
        STAGGER_PROXMENUX = 45
        STAGGER_POST_INSTALL = 47   # Sprint 12D: post-install function updates
        STAGGER_OCI_UPDATES = 48    # Sprint 14.6: Secure Gateway / OCI app updates
        STAGGER_AI_MODEL = 50
        STAGGER_CHANGE_PROBE = 55   # updates applied outside ProxMenux

        while self._running:
            cycle_start = time.time()

            try:
                # Health check at offset 10s
                self._sleep_until_offset(cycle_start, STAGGER_HEALTH)
                if not self._running:
                    return
                self._check_persistent_health()
                try:
                    self._check_batteries()
                except Exception as exc:
                    # Battery telemetry must not interrupt the remaining polls.
                    print(f"[PollingCollector] Battery check unavailable ({type(exc).__name__})")

                # Updates check at offset 30s
                self._sleep_until_offset(cycle_start, STAGGER_UPDATES)
                if not self._running:
                    return
                self._check_updates()

                # ProxMenux check at offset 45s
                self._sleep_until_offset(cycle_start, STAGGER_PROXMENUX)
                if not self._running:
                    return
                self._check_proxmenux_updates()

                # Sprint 12D: post-install function updates at offset 47s.
                # Runs on the same 24h cooldown as the other update
                # checks; notifies once per changed set of update keys.
                self._sleep_until_offset(cycle_start, STAGGER_POST_INSTALL)
                if not self._running:
                    return
                self._check_post_install_updates()

                # Sprint 14.7: ProxMenux-managed installs (NVIDIA, OCI
                # apps, future Coral / Frigate / etc.) all flow through
                # one generic check. Refresh the registry from the host
                # (auto-detect new manual installs) then run every
                # type-specific checker. The polling loop only emits
                # notifications when the (id, latest) pair hasn't been
                # notified yet — same dedup pattern as the other update
                # channels.
                self._sleep_until_offset(cycle_start, STAGGER_OCI_UPDATES)
                if not self._running:
                    return
                # VM reads have their own deadline. A manual LXC refresh
                # must neither trigger them nor postpone their next cycle.
                try:
                    from pbs_manager import is_pbs_host
                    if not is_pbs_host():
                        import vm_updates
                        vm_updates.start_if_due(time.time(), self._notify_vm_updates)
                except Exception as exc:
                    print(f"[PollingCollector] VM update scheduling failed: {exc}")
                self._check_managed_installs_updates()

                # AI model check at offset 50s
                self._sleep_until_offset(cycle_start, STAGGER_AI_MODEL)
                if not self._running:
                    return
                self._check_ai_model_availability()
                
                # Check if startup period ended and we have aggregated VMs to report
                self._check_startup_aggregation()

                self._sleep_until_offset(cycle_start, STAGGER_CHANGE_PROBE)
                if not self._running:
                    return
                self._check_lxc_changes()
                
            except Exception as e:
                print(f"[PollingCollector] Error: {e}")
            
            # Sleep remaining time until next cycle
            elapsed = time.time() - cycle_start
            remaining = max(self._poll_interval - elapsed, 1)
            for _ in range(int(remaining)):
                if not self._running:
                    return
                time.sleep(1)
    
    # ── Health errors (independent of suppression) ─────────────
    
    _STORAGE_EVENT_PREFIXES = (
        ('lxc_disk_', 'lxc_disk_low'),
        ('vm_disk_', 'vm_disk_low'),
        ('guest_snapshot_', 'guest_snapshot_old'),
        ('lxc_mount_', 'lxc_mount_low'),
        ('pve_storage_full_', 'pve_storage_full'),
        ('zfs_pool_full_', 'zfs_pool_full'),
        ('disk_space_', 'disk_space_low'),
        ('storage_unavailable_', 'storage_unavailable'),
        ('mount_stale_', 'mount_stale'),
        ('mount_readonly_', 'mount_readonly'),
    )

    def _check_batteries(self):
        """One external-power transition per host and one low notice per pack.

        Use only the kernel's own low indication. A new monitor or a new set
        of batteries starts with a baseline, never a synthetic power failure.
        """
        from hardware_sysfs import system_batteries
        batteries = system_batteries()
        names = tuple(b["name"] for b in batteries)
        if names != self._battery_names:
            self._battery_names = names
            self._battery_power = None
            self._battery_lows.clear()
        if not batteries:
            return

        external = batteries[0]["external"]
        draining = [b for b in batteries if b["status"] == "discharging"]
        # A weak adapter can be connected while the battery still drains.
        if external is None or (not external and not draining):
            return  # No adapter reading, or no pack confirms the loss of power.

        def notice(kind, severity, pack):
            label = re.sub(r"[^a-zA-Z0-9._+-]", "_", pack["name"])[:64]
            data = {"hostname": self._hostname, "ups_event": kind, "ups": label}
            if pack["capacity"] is not None:
                data["battery_charge"] = pack["capacity"]
            if pack["runtime"] is not None:
                data["battery_runtime"] = pack["runtime"]
            self._queue.put(NotificationEvent(kind, severity, data, source="polling",
                                              entity="battery", entity_id=label))

        if self._battery_power is not None and external != self._battery_power:
            if external:
                notice("battery_restored", "INFO", batteries[0])
            else:
                notice("battery_discharging", "WARNING", draining[0])

        for pack in batteries:
            name = pack["name"]
            if external:
                self._battery_lows.discard(name)
            elif pack in draining and pack["low"] is not None:
                if not pack["low"]:
                    self._battery_lows.discard(name)
                elif name not in self._battery_lows:
                    self._battery_lows.add(name)
                    if self._battery_power is not None:
                        notice("battery_low", "CRITICAL", pack)
        self._battery_power = external

    @staticmethod
    def _oom_analysis(error_key: str, details: Any) -> Optional[Dict]:
        """The out-of-memory kill a critical log error describes."""
        if not error_key.startswith('log_critical_'):
            return None
        if isinstance(details, str):
            try:
                details = json.loads(details)
            except (json.JSONDecodeError, TypeError):
                return None
        return (details.get('oom_analysis') or None) if isinstance(details, dict) else None

    @staticmethod
    def _seen_within(stamp: Any, now: float, seconds: int) -> bool:
        from datetime import datetime
        try:
            return now - datetime.fromisoformat(stamp).timestamp() <= seconds
        except (TypeError, ValueError):
            return False

    def _alert_event_type(self, category: str, error_key: str) -> str:
        """The event an active health error is reported as. Storage errors
        use the specific template their key prefix names."""
        if error_key == SUPPLY_VOLTAGE_ERROR_KEY:
            # A sensor alarm kept with temperature; its event is not a temperature.
            return 'system_problem'
        if category == 'storage':
            for prefix, event_type in self._STORAGE_EVENT_PREFIXES:
                if error_key.startswith(prefix):
                    return event_type
        return self._CATEGORY_TO_EVENT_TYPE.get(category, 'system_problem')

    def _check_persistent_health(self):
        """Read ALL active errors from health_persistence and decide
        whether each one warrants a notification right now.
        
        Rules:
        - A *new* error (not in _known_errors) -> notify immediately
        - A *persistent* error already notified -> re-notify after 24 h
        - Uses its own tracking, NOT the health monitor's needs_notification flag
        """
        try:
            from health_persistence import health_persistence
            errors = health_persistence.get_active_errors()
        except ImportError:
            return
        except Exception as e:
            print(f"[PollingCollector] get_active_errors failed: {e}")
            return
        
        now = time.time()
        current_keys: Dict[str, dict] = {}
        snapshots = {}
        pending = self._snapshot_batch
        if pending is not None and pending.delivered is not None:
            if pending.delivered:
                self._last_notified.update(dict.fromkeys(pending.keys, now))
            self._snapshot_batch = None
        
        for error in errors:
            error_key = error.get('error_key', '')
            if not error_key:
                continue
            
            # Keep the raw `details` blob in the tracker so recovery
            # notifications later can name the same entity ("Storage
            # 'Tuxis'") that the original alert did — without this, the
            # resolved notification defaults to the bare category.
            current_keys[error_key] = {
                'category': error.get('category', ''),
                'severity': error.get('severity', 'WARNING'),
                'reason': error.get('reason', ''),
                'first_seen': error.get('first_seen', ''),
                'error_key': error_key,
                'details': error.get('details'),
            }
            category = error.get('category', '')
            severity = error.get('severity', 'WARNING')
            reason = error.get('reason', '')
            
            # Never notify for INFO/OK severity -- these are informational only
            if severity in ('INFO', 'OK'):
                continue
            
            # Skip dismissed/acknowledged errors -- the user already handled these
            if error.get('acknowledged') == 1:
                continue

            # Its errors are recorded, and sent, one by one.
            if error_key == 'log_critical_errors':
                continue
            oom = self._oom_analysis(error_key, error.get('details'))
            
            # Startup grace period: ignore transient errors from categories that
            # typically need time to stabilize after boot (storage, VMs, network).
            # PBS storage, NFS mounts, VMs with qemu-guest-agent need time to connect.
            # Uses centralized startup_grace module for consistency.
            if startup_grace.should_suppress_category(category):
                continue
            
            # Snapshot keys include the creation timestamp. Notify once per
            # snapshot, even across a restart, without a daily reminder.
            is_snapshot = error_key.startswith('guest_snapshot_')
            if is_snapshot:
                import guest_snapshots
                if self._snapshot_batch is not None or error_key in self._last_notified:
                    continue
                days = guest_snapshots.age_limit()
                stamp = error_key.rsplit('_', 1)[-1]
                if not days or not stamp.isdecimal() or now - int(stamp) <= days * 86400:
                    continue

            # On first poll, seed _last_notified for all existing errors so we
            # don't re-notify old persistent errors that were already sent before
            # a service restart.  Only genuinely NEW errors (appearing after the
            # first poll) will trigger immediate notifications. An out-of-memory
            # kill may be what restarted the service: a recent one is sent, and
            # the cooldown drops it when it already was.
            if not self._first_poll_done and not is_snapshot and not (
                    oom and self._seen_within(error.get('first_seen'), now, 900)):
                if error_key not in self._last_notified:
                    self._last_notified[error_key] = now
                continue
            
            # ── Freshness check for re-notifications ──
            # Don't re-notify errors whose last_seen is stale (>2h old).
            # If the health monitor stopped detecting the error, last_seen
            # freezes.  Re-notifying with dated info is confusing.
            _FRESHNESS_WINDOW = 7200  # 2 hours
            last_seen_str = error.get('last_seen', '')
            error_is_stale = False
            if last_seen_str:
                try:
                    from datetime import datetime as _dt
                    ls_epoch = _dt.fromisoformat(last_seen_str).timestamp()
                    if now - ls_epoch > _FRESHNESS_WINDOW:
                        error_is_stale = True
                except (ValueError, TypeError):
                    pass
            
            # Determine if we should notify
            is_new = error_key not in self._known_errors
            last_sent = self._last_notified.get(error_key, 0)
            time_since_last = now - last_sent
            
            # ── SAME ERROR COOLDOWN (24h) ──
            # The SAME error_key cannot be re-notified before 24 hours.
            # This is the PRIMARY deduplication mechanism.
            # EXCEPTION: If user dismissed the error, the cooldown is cleared in DB
            # and we should re-check DB to see if cooldown still applies.
            if time_since_last < self.SAME_ERROR_COOLDOWN:
                # Check if user dismissed this - clears DB cooldown
                db_ts = self._get_cooldown_from_db(error_key)
                if db_ts is not None and now - db_ts < self.SAME_ERROR_COOLDOWN:
                    continue  # DB confirms cooldown still active
                # DB says cooldown was cleared (user dismissed) - remove from memory
                self._last_notified.pop(error_key, None)
                # Continue to the next checks (category cooldown etc.)
            
            # ── CATEGORY COOLDOWN (varies) ──
            # DIFFERENT errors within the same category respect category cooldown.
            # This prevents notification storms when multiple issues arise together.
            cat_cooldown = self._CATEGORY_COOLDOWNS.get(category, self.DIGEST_INTERVAL)
            is_due = time_since_last >= cat_cooldown
            
            if not is_due:
                continue
            
            # For re-notifications (not new): also skip if stale
            if not is_new:
                if error_is_stale:
                    continue
            
            event_type = self._alert_event_type(category, error_key)
            entity, eid = self._ENTITY_MAP.get(category, ('node', ''))
            
            # ── Disk I/O notification policy ──
            # Disk I/O errors are ALWAYS notified (even when SMART says Passed)
            # because recurring I/O errors are real issues that should not be hidden.
            # The 24h cooldown is enforced per-device by NotificationManager
            # (event_type 'disk_io_error' gets 86400s cooldown).
            # For transient/INFO-level disk events (SMART OK, low error count),
            # the health monitor already resolves them, so they won't appear here.
            if category in ('disks', 'smart', 'zfs'):
                details_raw = error.get('details', {})
                if isinstance(details_raw, str):
                    try:
                        details_raw = json.loads(details_raw)
                    except (json.JSONDecodeError, TypeError):
                        details_raw = {}
                if isinstance(details_raw, dict):
                    # Extract device name for a stable entity_id (24h cooldown key)
                    dev = details_raw.get('device', details_raw.get('disk', ''))
                    serial = details_raw.get('serial', '')
                    
                    # For USB disks, use serial as entity_id for stable cooldown
                    # USB disks can change device names (sda->sdb) on reconnect
                    # Using serial ensures same physical disk shares cooldown
                    if serial and dev:
                        bare_dev = dev.replace('/dev/', '')
                        is_usb = self._is_usb_cache.get(bare_dev)
                        if is_usb is None:
                            try:
                                sysfs_result = subprocess.run(
                                    ['readlink', '-f', f'/sys/block/{bare_dev}'],
                                    capture_output=True, text=True, timeout=2
                                )
                                is_usb = 'usb' in sysfs_result.stdout.lower()
                            except Exception:
                                is_usb = False
                            self._is_usb_cache[bare_dev] = is_usb
                        eid = f'disk_serial_{serial}' if is_usb else f'disk_{dev}'
                    elif dev:
                        eid = f'disk_{dev}'  # No serial: use device name
            
            if oom:
                # Same event and identity as the journal watcher, so the
                # cooldown leaves one alert for each kill.
                event_type, eid = 'oom_kill', oom_event_id(oom)

            # Updates are always informational notifications except
            # system_age which can be WARNING (365+ days) or CRITICAL (548+ days).
            emit_severity = severity
            if category == 'updates' and error_key != 'system_age':
                emit_severity = 'INFO'
            
            data = {
                'hostname': self._hostname,
                'category': category,
                'reason': reason,
                'error_key': error_key,
                'severity': emit_severity,
                'first_seen': error.get('first_seen', ''),
                'last_seen': error.get('last_seen', ''),
                'is_persistent': not is_new,
            }
            
            # Include extra details if present
            details = error.get('details')
            if isinstance(details, dict):
                data.update(details)
            elif isinstance(details, str):
                try:
                    data.update(json.loads(details))
                except (json.JSONDecodeError, TypeError):
                    pass
            
            if oom:
                data['process'] = oom_victim(oom)

            if is_snapshot:
                # Only expose public snapshot metadata, not arbitrary fields
                # from health history or a stale threshold from a previous scan.
                if data.get('guest') and data.get('snapshot') and data.get('created'):
                    snapshots[error_key] = dict(guest=data['guest'], snapshot=data['snapshot'],
                                                created=data['created'], days=days)
                continue

            self._queue.put(NotificationEvent(
                event_type, emit_severity, data, source='health',
                entity=entity, entity_id=eid or error_key,
            ))
            
            # Track that we notified
            self._last_notified[error_key] = now
            self._persist_last_notified(error_key, now)
            # Snapshot the severity we actually delivered, so a future
            # recovery message quotes the same value the user saw — not
            # whatever silently-escalated severity ended up in the DB
            # during the same-key 24h cooldown window.
            self._notified_severity[error_key] = emit_severity
        
        if snapshots:
            self._snapshot_batch = SnapshotBatch(self._hostname, snapshots)
            self._queue.put(self._snapshot_batch)

        # ── Emit recovery notifications for errors that resolved ──
        resolved_keys = set(self._known_errors.keys()) - set(current_keys.keys())
        for key in resolved_keys:
            old_meta = self._known_errors.get(key, {})
            category = old_meta.get('category', '')
            reason = old_meta.get('reason', '')
            first_seen = old_meta.get('first_seen', '')

            # Removing a snapshot, migrating the guest or disabling the rule
            # should not cause a second "recovered" message.
            if key.startswith('guest_snapshot_'):
                self._last_notified.pop(key, None)
                self._notified_severity.pop(key, None)
                continue

            # The summary sends no alert, and a killed process does not recover.
            if key == 'log_critical_errors' or self._oom_analysis(key, old_meta.get('details')):
                self._last_notified.pop(key, None)
                self._notified_severity.pop(key, None)
                continue

            # A guest moving to another cluster node — or a legacy foreign
            # record created by the old cluster-wide capacity scan — has not
            # recovered. Drop only this node's tracking state and let the
            # current owner report the condition if it is still present.
            if self._guest_storage_error_is_now_foreign(key, old_meta):
                self._last_notified.pop(key, None)
                self._notified_severity.pop(key, None)
                continue

            # Skip recovery for INFO/OK - they never triggered an alert
            if old_meta.get('severity', '') in ('INFO', 'OK'):
                self._last_notified.pop(key, None)
                continue

            # Skip recovery on first poll (we don't know what was before)
            if not self._first_poll_done:
                self._last_notified.pop(key, None)
                continue

            # Skip recovery when the persisted snapshot lost the context
            # for this error (reason / category both empty). Emitting a
            # blank "Resuelto -" message with "Condition resolved" body
            # adds no value — the user can't tell which error went away.
            # Happens after a long Monitor downtime when the snapshot was
            # serialized between polls without reason/category populated,
            # or when a future code path slips a key into _known_errors
            # without the full metadata. Drop the tracking entry silently
            # so we never re-fire on the same incomplete record.
            if not reason and not category:
                self._last_notified.pop(key, None)
                self._notified_severity.pop(key, None)
                continue
            
            # Skip recovery if the error was manually acknowledged (dismissed)
            # by the user. Acknowledged != resolved -- the problem may still
            # exist, the user just chose to suppress notifications for it.
            try:
                if health_persistence.is_error_acknowledged(key):
                    self._last_notified.pop(key, None)
                    continue
            except Exception:
                pass
            
            # Skip recovery notifications for PERMANENT disk events.
            # These indicate physical disk degradation that doesn't truly "recover":
            # - SMART pending/reallocated sectors indicate physical damage
            # - Disk may show 0 pending sectors later but damage history persists
            # - Sending "Resolved" gives false sense of security
            # The worst_health in disk_registry tracks this permanently.
            if category == 'disks':
                reason_lower = (reason or '').lower()
                permanent_indicators = [
                    'pending',           # pending sectors
                    'reallocated',       # reallocated sectors  
                    'unreadable',        # unreadable sectors
                    'smart',             # SMART errors
                    'surface error',     # disk surface errors
                    'bad sector',        # bad sectors
                    'i/o error',         # I/O errors (repeated)
                    'medium error',      # SCSI medium errors
                ]
                if any(indicator in reason_lower for indicator in permanent_indicators):
                    # Don't send recovery - just clean up tracking
                    self._last_notified.pop(key, None)
                    continue
            
            # Calculate duration
            duration = ''
            if first_seen:
                try:
                    from datetime import datetime
                    fs_dt = datetime.fromisoformat(first_seen)
                    delta = datetime.now() - fs_dt
                    total_sec = int(delta.total_seconds())
                    if total_sec < 60:
                        duration = f'{total_sec}s'
                    elif total_sec < 3600:
                        duration = f'{total_sec // 60}m'
                    elif total_sec < 86400:
                        h = total_sec // 3600
                        m = (total_sec % 3600) // 60
                        duration = f'{h}h {m}m'
                    else:
                        d = total_sec // 86400
                        h = (total_sec % 86400) // 3600
                        duration = f'{d}d {h}h'
                except Exception:
                    duration = 'unknown'
            
            entity, eid = self._ENTITY_MAP.get(category, ('node', ''))
            
            # For resolved notifications, use only the first line of reason
            # (the title/summary) to avoid repeating verbose details.
            # Also extract a clean device identifier if present.
            reason_lines = (reason or '').split('\n')
            reason_summary = reason_lines[0] if reason_lines else ''
            
            # Try to extract device info for a clean "Device: xxx (recovered)" line
            device_line = ''
            for line in reason_lines:
                if 'Device:' in line or 'Device not currently' in line or '/dev/' in line:
                    # Extract the most useful device description
                    if 'not currently detected' in line.lower():
                        device_line = 'Device not currently detected -- may be a disconnected USB or temporary device'
                        break
                    elif 'Device:' in line:
                        device_line = line.strip()
                        break
            
            if key.startswith('storage_unavailable_'):
                # What is known now, not the status it had while it was down.
                clean_reason = f"Storage '{key[len('storage_unavailable_'):]}' is available again"
            elif reason_summary and device_line:
                clean_reason = f'{reason_summary}\n{device_line} (recovered)'
            elif reason_summary:
                clean_reason = f'{reason_summary} (recovered)'
            else:
                clean_reason = 'Condition resolved'
            
            # `original_severity` must match what the user actually saw
            # in the most-recent notification for this error, not the
            # latest DB severity. See `_notified_severity` docstring at
            # __init__ for the failure mode this avoids.
            original_severity = self._notified_severity.get(
                key, old_meta.get('severity', 'WARNING'),
            )
            # Defensive defaults — the template uses `{category}` and
            # `{duration}` in both the title and the body; an empty
            # `category` produced the cosmetic "Resolved - " with a
            # trailing dash (and "The  issue has been resolved" with
            # a double space) on 2026-05-21. The Fix A filter above
            # already drops the worst case (reason AND category empty);
            # this layer fills the remaining edge cases when only one
            # of the two is missing.
            category_label = category or 'health'
            if key == SUPPLY_VOLTAGE_ERROR_KEY:
                # Kept with temperature; named after the Health block that shows it.
                category_label = 'cpu'
            duration_label = duration or 'unknown'
            data = {
                'hostname': self._hostname,
                'category': category_label,
                'reason': clean_reason,
                'error_key': key,
                'severity': 'OK',
                'original_severity': original_severity,
                'first_seen': first_seen,
                'duration': duration_label,
                'is_recovery': True,
                # A channel only hears of a recovery whose alert it accepts.
                'alert_event_type': self._alert_event_type(category, key),
            }
            # Spread the original details blob so the resolved notification
            # can use the same {storage_name}/{vm_name}/{device} placeholders
            # the alert did. Mirrors what the alert path does on line ~2718.
            resolved_details = old_meta.get('details')
            if isinstance(resolved_details, str):
                try:
                    resolved_details = json.loads(resolved_details)
                except (json.JSONDecodeError, TypeError):
                    resolved_details = None
            if isinstance(resolved_details, dict):
                for _k, _v in resolved_details.items():
                    data.setdefault(_k, _v)

            self._queue.put(NotificationEvent(
                'error_resolved', 'OK', data, source='health',
                entity=entity, entity_id=eid or key,
            ))

            self._last_notified.pop(key, None)
            self._notified_severity.pop(key, None)
        
        self._known_errors = current_keys
        self._first_poll_done = True
        # Persist metadata for the next restart's first-poll comparison.
        self._save_known_errors_meta()

    def _check_startup_aggregation(self):
        """Check if startup period ended and emit comprehensive startup report.
        
        At the end of the health grace period, collects:
        - VMs/CTs that started successfully
        - VMs/CTs that failed to start
        - Service status
        - Storage status
        - Journal errors (for AI enrichment)
        
        Emits a single "system_startup" notification with full report data.
        
        IMPORTANT: Only emits if this is a REAL system boot, not a service restart.
        Checks system uptime to distinguish between the two cases.
        """
        # Wait until health grace period is over (5 min) for complete picture
        if startup_grace.is_startup_health_grace():
            return
        
        # Only emit once
        if startup_grace.was_startup_aggregated():
            return
        
        # CRITICAL: Check if this is a real system boot
        # If the system was already running for > 10 min when service started,
        # this is just a service restart, not a system boot - skip notification
        if not startup_grace.is_real_system_boot():
            # Mark as aggregated to prevent future checks, but don't send notification
            startup_grace.mark_startup_aggregated()
            return
        
        # Collect comprehensive startup report
        report = startup_grace.collect_startup_report()
        
        # Generate human-readable summary
        summary = startup_grace.format_startup_summary(report)
        
        # Count totals
        vms_ok = len(report.get('vms_started', []))
        cts_ok = len(report.get('cts_started', []))
        vms_fail = len(report.get('vms_failed', []))
        cts_fail = len(report.get('cts_failed', []))
        total_ok = vms_ok + cts_ok
        total_fail = vms_fail + cts_fail
        
        # Build entity list for backwards compatibility
        entity_names = []
        for vm in report.get('vms_started', [])[:5]:
            entity_names.append(f"{vm['name']} ({vm['vmid']})")
        for ct in report.get('cts_started', [])[:5]:
            entity_names.append(f"{ct['name']} ({ct['vmid']})")
        if total_ok > 10:
            entity_names.append(f"...and {total_ok - 10} more")
        
        # Determine severity based on issues
        has_issues = (
            total_fail > 0 or
            not report.get('services_ok', True) or
            not report.get('storage_ok', True) or
            report.get('health_status') in ['CRITICAL', 'WARNING']
        )
        severity = 'WARNING' if has_issues else 'INFO'
        
        # Build notification data
        data = {
            'hostname': self._hostname,
            'summary': summary,
            
            # VM/CT counts (backwards compatible)
            'vm_count': vms_ok,
            'ct_count': cts_ok,
            'total_count': total_ok,
            'entity_list': ', '.join(entity_names),
            
            # New: failure counts
            'vms_failed_count': vms_fail,
            'cts_failed_count': cts_fail,
            'total_failed': total_fail,
            
            # New: detailed lists
            'vms_started': report.get('vms_started', []),
            'cts_started': report.get('cts_started', []),
            'vms_failed': report.get('vms_failed', []),
            'cts_failed': report.get('cts_failed', []),
            
            # New: system status
            'services_ok': report.get('services_ok', True),
            'services_failed': report.get('services_failed', []),
            'storage_ok': report.get('storage_ok', True),
            'storage_unavailable': report.get('storage_unavailable', []),
            'health_status': report.get('health_status', 'UNKNOWN'),
            'health_issues': report.get('health_issues', []),
            
            # For AI enrichment
            '_journal_context': report.get('_journal_context', ''),
            
            # Metadata
            'startup_duration_seconds': report.get('startup_duration_seconds', 0),
            'has_issues': has_issues,
            'reason': summary.split('\n')[0],  # First line as reason
        }
        
        self._queue.put(NotificationEvent(
            'system_startup', severity, data, source='polling',
            entity='node', entity_id='',
        ))
        startup_grace.mark_startup_aggregated()

    # ── Update check (enriched) ────────────────────────────────
    
    # Proxmox-related package prefixes used for categorisation
    _PVE_PREFIXES = (
        'pve-', 'proxmox-', 'qemu-server', 'lxc-pve', 'ceph',
        'corosync', 'libpve', 'pbs-', 'pmg-',
    )
    _KERNEL_PREFIXES = ('linux-image', 'pve-kernel', 'pve-firmware')
    _IMPORTANT_PKGS = {
        'pve-manager', 'proxmox-ve', 'qemu-server', 'pve-container',
        'pve-ha-manager', 'pve-firewall', 'pve-storage-iscsi-direct',
        'ceph-common', 'proxmox-backup-client',
    }
    
    # Regex to parse Inst lines from apt-get -s upgrade
    # Inst <pkg> [<cur_ver>] (<new_ver> <repo> [<arch>])
    _RE_INST = re.compile(
        r'^Inst\s+(\S+)\s+\[([^\]]+)\]\s+\((\S+)\s+'
    )
    # Fallback for new installs (no current version):
    # Inst <pkg> (<new_ver> <repo> [<arch>])
    _RE_INST_NEW = re.compile(
        r'^Inst\s+(\S+)\s+\((\S+)\s+'
    )
    
    def _check_updates(self):
        """Check for available system updates every 24 h.
        
        Emits a structured ``update_summary`` notification with categorised
        counts (security, Proxmox-related, kernel, other) and important
        package versions.  If pve-manager has an upgrade, also emits a
        separate ``pve_update`` notification.
        """
        now = time.time()
        if now - self._last_update_check < self.UPDATE_CHECK_INTERVAL:
            return
        
        self._last_update_check = now
        
        try:
            result = subprocess.run(
                ['apt-get', '-s', 'upgrade'],
                capture_output=True, text=True, timeout=60,
            )
            if result.returncode != 0:
                return
            
            inst_lines = [l for l in result.stdout.split('\n') if l.startswith('Inst ')]
            total = len(inst_lines)
            if total == 0:
                return
            
            # ── Parse every Inst line ──────────────────────────────
            all_pkgs: list[dict] = []   # {name, cur, new}
            security_pkgs: list[dict] = []
            pve_pkgs: list[dict] = []
            kernel_pkgs: list[dict] = []
            pve_manager_info: dict | None = None
            
            for line in inst_lines:
                m = self._RE_INST.match(line)
                if m:
                    info = {'name': m.group(1), 'cur': m.group(2), 'new': m.group(3)}
                else:
                    m2 = self._RE_INST_NEW.match(line)
                    if m2:
                        info = {'name': m2.group(1), 'cur': '', 'new': m2.group(2)}
                    else:
                        pkg_name = line.split()[1] if len(line.split()) > 1 else 'unknown'
                        info = {'name': pkg_name, 'cur': '', 'new': ''}
                
                all_pkgs.append(info)
                name_lower = info['name'].lower()
                line_lower = line.lower()
                
                # Categorise
                if 'security' in line_lower or 'debian-security' in line_lower:
                    security_pkgs.append(info)
                
                if any(name_lower.startswith(p) for p in self._KERNEL_PREFIXES):
                    kernel_pkgs.append(info)
                elif any(name_lower.startswith(p) for p in self._PVE_PREFIXES):
                    pve_pkgs.append(info)
                
                # Detect pve-manager upgrade specifically
                if info['name'] == 'pve-manager':
                    pve_manager_info = info
            
            # ── Build important packages list ──────────────────────
            important_lines = []
            for pkg in all_pkgs:
                if pkg['name'] in self._IMPORTANT_PKGS and pkg['cur']:
                    important_lines.append(
                        f"{pkg['name']} ({pkg['cur']} → {pkg['new']})"
                    )
            
            # ── Emit structured update_summary ─────────────────────
            data = {
                'hostname': self._hostname,
                'total_count': str(total),
                'security_count': str(len(security_pkgs)),
                'pve_count': str(len(pve_pkgs)),
                'kernel_count': str(len(kernel_pkgs)),
                # An empty value is intentionally rendered later by the
                # notification template as the selected locale's “none”.
                'important_list': '\n'.join(f'  \u2022 {l}' for l in important_lines),
                'package_list': ', '.join(important_lines[:6]) if important_lines else '',
            }
            
            self._queue.put(NotificationEvent(
                'update_summary', 'INFO', data,
                source='polling', entity='node', entity_id='',
            ))
            
            # ── Emit pve_update if pve-manager has an upgrade ──────
            if pve_manager_info and pve_manager_info['cur'] and pve_manager_info['new']:
                pve_data = {
                    'hostname': self._hostname,
                    'current_version': pve_manager_info['cur'],
                    'new_version': pve_manager_info['new'],
                    'version': pve_manager_info['new'],
                    'details': f"pve-manager {pve_manager_info['cur']} → {pve_manager_info['new']}",
                }
                self._queue.put(NotificationEvent(
                    'pve_update', 'INFO', pve_data,
                    source='polling', entity='node', entity_id='',
                ))
        except Exception:
            pass
    
    # ── ProxMenux update check ────────────────────────────────
    
    def _check_proxmenux_updates(self):
        from proxmenux_version_status import record_updates, version_status

        now = time.time()
        if now - self._last_proxmenux_check < self.UPDATE_CHECK_INTERVAL:
            return
        self._last_proxmenux_check = now
        status = version_status()
        try:
            record_updates(status)
        except (OSError, ValueError):
            print("[PollingCollector] Cannot save ProxMenux update flags")
        for channel, attr in (('stable', '_notified_proxmenux_version'),
                              ('beta', '_notified_proxmenux_beta_version')):
            info = status['channels'].get(channel, {})
            enabled = channel == 'stable' or status['notify_beta']
            if not enabled or info.get('state') == 'current' or not info:
                setattr(self, attr, None)
                continue
            if info['state'] != 'available' or getattr(self, attr) == info['available']:
                continue
            data = {
                'hostname': self._hostname,
                'current_version': info['installed'],
                'new_version': f"{info['available']} ({channel.title()})",
            }
            self._queue.put(NotificationEvent(
                'proxmenux_update', 'INFO', data, source='polling', entity='node', entity_id=channel,
            ))
            setattr(self, attr, info['available'])

    # ── Post-install function updates check (Sprint 12D) ────────────

    def _reset_post_install_announcements(self):
        """Re-open the optimization announcement after a service start.

        ``post_install_update`` sits behind a second gate the other
        update events don't have: a per-version history that keeps a
        pending optimization from being announced twice. The manager's
        ``_EVENT_TYPES_RESET_ON_START`` already clears the delivery
        cooldown, so only that history has to be dropped here for the
        first cycle to report whatever is still pending.
        """
        try:
            import post_install_versions
            post_install_versions.reset_notified_versions()
        except Exception as e:
            print(f"[PollingCollector] post-install history reset failed: {e}")

    def _check_post_install_updates(self):
        """Notify the operator when post-install functions have new versions.

        Sprint 12A's detector runs at AppImage startup and writes
        ``updates_available.json``. This check refreshes the snapshot
        every 24h (matching the other update channels), and emits a
        single ``post_install_update`` event when a tool exposes an available
        version that has never been announced. Applying one item merely
        shrinks the pending set and must not produce a second notification.
        """
        now = time.time()
        if self._post_install_startup_reset_pending:
            self._post_install_startup_reset_pending = False
            self._reset_post_install_announcements()
        if now - self._last_post_install_check < self.UPDATE_CHECK_INTERVAL:
            return
        self._last_post_install_check = now

        try:
            import post_install_versions
            snapshot = post_install_versions.scan(persist=True)
            updates = snapshot.get('updates', []) or []
        except Exception as e:
            print(f"[PollingCollector] post-install update scan failed: {e}")
            return

        if not updates:
            return

        notified_versions = post_install_versions.load_notified_versions()
        new_versions = _new_post_install_update_versions(updates, notified_versions)
        if not new_versions:
            return

        # Pre-format the bullet list here so the template can drop it
        # straight in with `{tool_list}` (the renderer is plain
        # `str.format_map`, no Jinja). Format mirrors the Proxmox
        # update notification: just `key (vX → vY)` per bullet, no
        # description — the description was descriptive but redundant
        # with the tool name itself, and the user wanted parity with
        # the Proxmox-update list which only shows the package name.
        tool_list_lines = [
            f"  • {u.get('key', '')} (v{u.get('current_version', '')} → v{u.get('available_version', '')})"
            for u in updates
        ]
        tool_list_str = '\n'.join(tool_list_lines)

        data = {
            'hostname': self._hostname,
            'count': len(updates),
            'tool_list': tool_list_str,
            'tools': [
                {
                    'key': u.get('key', ''),
                    'current_version': u.get('current_version', ''),
                    'available_version': u.get('available_version', ''),
                    'description': u.get('description', ''),
                    'source': u.get('source', ''),
                    'function': u.get('function', ''),
                }
                for u in updates
            ],
        }
        self._queue.put(NotificationEvent(
            'post_install_update', 'INFO', data,
            source='polling', entity='node', entity_id='',
        ))
        for key, version in new_versions.items():
            notified_versions.setdefault(key, set()).add(version)
        post_install_versions.save_notified_versions(notified_versions)

    # ── Managed-installs update check (Sprint 14.7) ─────────────────

    def _check_managed_installs_updates(self):
        """Generic update-notification emitter on top of the
        ``managed_installs`` registry.

        Refreshes the registry (auto-detects new installs that
        appeared since last cycle), then runs every type-specific
        checker, then emits one event per item whose ``(id,
        latest_version)`` pair hasn't been notified yet. The event_type
        is mapped per item type so each integration gets its own
        template (Tailscale → ``secure_gateway_update_available``,
        NVIDIA driver → ``nvidia_driver_update_available``, etc.).
        Runs on the schedule set in Settings → LXC Update Detection.
        """
        now = time.time()
        try:
            import lxc_update_schedule
            due = lxc_update_schedule.due(now, self._last_managed_check)
            on_demand = due and lxc_update_schedule.requested(self._last_managed_check)
        except Exception:
            lxc_update_schedule = None
            due = now - self._last_managed_check >= self.UPDATE_CHECK_INTERVAL
            on_demand = False
        if not due:
            return
        self._last_managed_check = now
        if lxc_update_schedule is None:
            self._run_managed_installs_check()
            return
        lxc_update_schedule.mark_started(now)
        try:
            # "Check now" also refreshes every package index, whatever its age.
            self._run_managed_installs_check(force_package_cache=on_demand)
        finally:
            lxc_update_schedule.mark_finished(time.time())

    def _check_lxc_changes(self):
        """Every 15 minutes, re-read the local update state of CTs whose
        packages or registered app files changed outside ProxMenux."""
        now = time.time()
        try:
            import lxc_change_probe
            if now - self._last_change_probe < lxc_change_probe.PROBE_INTERVAL_SEC:
                return
            self._last_change_probe = now
            lxc_change_probe.run()
        except Exception as e:
            print(f"[PollingCollector] LXC change probe failed: {e}")

    def _run_managed_installs_check(self, force_package_cache=False):
        try:
            from pbs_manager import is_pbs_host
            if is_pbs_host():
                return  # a Proxmox Backup Server has no guests or integrations to track
        except Exception:
            pass

        try:
            import managed_installs
        except Exception:
            return  # registry module unavailable

        try:
            managed_installs.detect_and_register()
            updates = managed_installs.check_for_updates(
                force=False, force_package_cache=force_package_cache) or []
        except Exception as e:
            print(f"[PollingCollector] managed_installs update run failed: {e}")
            return

        # Piggy-back on the same 24 h cycle to refresh every
        # user-registered app watch. Keeps the header badge accurate
        # in the VMs list without needing a dedicated timer. Errors
        # are absorbed inside refresh_all_apps — one broken CT never
        # blocks the others.
        try:
            import lxc_apps
            # The automatic sweep builds one detailed summary after every app
            # has been refreshed. Suppress the per-app emit here so the user
            # does not receive the individual messages before that summary.
            # Explicit UI checks keep the default notify=True behaviour.
            # Results younger than a cycle are checked again too, so an app
            # checked a little less than a cycle ago does not wait for the
            # next one; a restart of the Monitor reuses fresher results. The
            # cycle is the automatic check interval chosen in Settings.
            # "Check now" asks every app again, whatever the age of its result.
            try:
                import lxc_update_schedule
                sweep_max_age = lxc_update_schedule.interval_hours() * 3600 * 5 // 6
            except Exception:
                sweep_max_age = lxc_apps.SWEEP_MAX_AGE_SEC
            lxc_apps.refresh_all_apps(force=force_package_cache, notify=False, max_age=sweep_max_age)
            # Docker images have an independent lifecycle from both the OS
            # packages and the Docker engine.  Refresh their read-only
            # registry digest inventory on the same daily cadence; this never
            # pulls or recreates containers.
            # This is the single automatic Docker registry comparison. Force
            # the rolling pass itself so a user-triggered check shortly after
            # yesterday's cycle cannot postpone the next automatic scan by an
            # additional day. Normal UI reads remain cache-only for 24 hours.
            lxc_apps.refresh_docker_inventories(force=True)
            # Emit one detailed registered-app summary for this sweep. A
            # single pending app retains the existing individual wording;
            # several apps are grouped by CT with every version pair intact.
            lxc_apps.emit_all_pending_docker_stacks()
            lxc_apps.emit_all_pending_updates()
        except Exception as e:
            print(f"[PollingCollector] lxc_apps refresh failed: {e}")

        # Split LXC updates out of the per-item event stream — they get
        # one grouped notification per cycle instead of one per CT, to
        # avoid spamming the user when 15 CTs have pending updates the
        # same day. Non-LXC types keep their existing per-item flow.
        lxc_updates = [u for u in updates if u.get('type') == 'lxc']
        other_updates = [u for u in updates if u.get('type') != 'lxc']

        seen_ids: set[str] = set()
        for item in other_updates:
            item_id = item.get('id', '')
            if not item_id:
                continue
            seen_ids.add(item_id)

            update = item.get('update_check', {}) or {}
            latest = update.get('latest') or ''
            previously = self._notified_managed_updates.get(item_id)
            if previously == latest:
                continue  # already told the user about this exact version

            self._notified_managed_updates[item_id] = latest

            event_type, data = self._build_managed_install_event(item)
            if not event_type:
                continue

            self._queue.put(NotificationEvent(
                event_type, 'INFO', data,
                source='polling',
                entity='node',
                entity_id=f'managed_{item_id}',
            ))

        # LXC: emit one grouped event with all CTs that have pending
        # updates. The batch fingerprint is recomputed every cycle and
        # compared with the last notified one — if the set of CTs or
        # their per-CT fingerprints changed, we notify again.
        #
        # Detection itself runs unconditionally so the dashboard always
        # shows pending updates; the `lxc_updates_available` toggle only
        # controls whether a notification is *emitted*. If it's off we
        # skip the emit (and the dedup stamp) so re-enabling the toggle
        # later fires the next pending batch immediately.
        try:
            import managed_installs as _mi
            lxc_notif_enabled = _mi._lxc_updates_notification_enabled()
        except Exception:
            lxc_notif_enabled = False

        if lxc_updates and lxc_notif_enabled:
            self._emit_lxc_updates_batch(lxc_updates)
        elif not lxc_updates:
            # Empty batch — clear the dedup so a fresh batch later fires
            # a new notification even with the same CTs/versions.
            self._notified_lxc_batch = None

        # Forget items that no longer have an update available. If
        # the user installs the update and then a later release lands,
        # the dedup state is already cleared so the next notification
        # fires fresh.
        try:
            active = managed_installs.get_active_items()
        except Exception:
            active = []
        active_with_update = {
            it.get('id') for it in active
            if it.get('update_check', {}).get('available')
        }
        for stale_id in list(self._notified_managed_updates.keys()):
            if stale_id not in active_with_update:
                self._notified_managed_updates.pop(stale_id, None)

    def _notify_vm_updates(self, completed: dict[str, str]) -> None:
        """Run on the sweep worker. Never send package names or guest output."""
        import managed_installs
        import vm_updates
        from notification_manager import notification_manager

        if not (notification_manager.get_status()["enabled"]
                and notification_manager.is_event_enabled("vm_updates_available")):
            self._notified_vm_updates.clear()
            return

        # A guest may have stopped or been opted out while others were running.
        # Check the current enrollment and instance again, without querying QGA.
        entries = managed_installs.vm_update_entries()
        previous = self._notified_vm_updates
        pending = {key: stamp for key, stamp in previous.items() if key in entries}
        lines = []
        total = security = stale = 0
        for key in sorted(completed, key=int):
            # Sweeps are serialized, but a manual check can replace an early
            # result while the worker is still checking other guests.
            row = entries.get(key) or {}
            if row.get("generation") != completed[key] or not row.get("scheduled"):
                continue
            check = vm_updates.status(int(key), entries=entries)["update_check"]
            if not check or check["available"] is None:
                continue  # An inconclusive read cannot resolve a previous alert.
            if not check["available"]:
                pending.pop(key, None)
                continue

            # Order, observation time and advancing list age do not make a new update.
            packages = sorted((p["name"], p["latest"], p["security"]) for p in check["packages"])
            stamp = hashlib.sha256(json.dumps([completed[key], packages]).encode()).hexdigest()
            if previous.get(key) == stamp:
                continue
            pending[key] = stamp
            total += check["count"]
            security += check["security_count"]
            stale += int(check["package_lists_stale"])
            lines.append(f"VM {key} · 📦 {check['count']} · 🔒 {check['security_count']}"
                         + (" ⚠️" if check["package_lists_stale"] else ""))

        if lines:
            # Bound the message for small channels. Totals always cover the full batch.
            details = lines[:25]
            if len(lines) > len(details):
                details.append(f"… +{len(lines) - len(details)}")
            batch = hashlib.sha256(json.dumps(pending, sort_keys=True).encode()).hexdigest()
            self._queue.put(NotificationEvent(
                "vm_updates_available", "INFO",
                {"hostname": self._hostname, "count": len(lines), "total_packages": total,
                 "security_count": security, "stale_count": stale, "vm_list": "\n".join(details)},
                source="polling", entity="node", entity_id=f"vm_batch_{batch[:16]}",
            ))
        self._notified_vm_updates = pending

    def _emit_lxc_updates_batch(self, items: list[dict]) -> None:
        """Build and queue a single ``lxc_updates_available`` event for
        every running CT that currently has pending apt updates.

        The batch fingerprint combines every CT's per-CT fingerprint
        (count + security_count + top package names). A new CT entering
        the set OR an existing CT changing its per-CT fingerprint
        produces a new batch fingerprint, so the cooldown is broken and
        the event fires. A truly stable batch is silenced via the
        equality check below.
        """
        # Stable order so the fingerprint is deterministic
        items_sorted = sorted(items, key=lambda x: x.get('id', ''))

        ct_lines: list[str] = []
        per_ct_fps: list[str] = []
        total_packages = 0
        total_security = 0

        for idx, it in enumerate(items_sorted):
            update = it.get('update_check', {}) or {}
            count = int(update.get('_count') or 0)
            sec_count = int(update.get('_security_count') or 0)
            total_packages += count
            total_security += sec_count

            vmid = it.get('_vmid') or it.get('id', '').removeprefix('lxc:') or '?'
            name = it.get('name') or f'CT {vmid}'
            # Each CT renders across two/three lines so the count and the
            # security count don't compete with the CT label on the same
            # row — much easier to read in Telegram/Discord at a glance.
            # A blank line before every CT except the first separates
            # entries cleanly without a trailing blank at the end.
            if idx > 0:
                ct_lines.append("")
            ct_lines.append(f"🏷️ CT {vmid} ({name}):")
            ct_lines.append(f"    📦 {count} update(s)")
            if sec_count:
                ct_lines.append(f"    🔒 {sec_count} security")
            per_ct_fps.append(f"{it.get('id', '')}={update.get('latest', '')}")

        batch_fingerprint = '|'.join(per_ct_fps)
        if self._notified_lxc_batch == batch_fingerprint:
            return  # same batch as last time — silent
        self._notified_lxc_batch = batch_fingerprint

        data = {
            'hostname': self._hostname,
            'count': len(items_sorted),
            'total_packages': total_packages,
            'security_count': total_security,
            'ct_list': '\n'.join(ct_lines),
        }
        self._queue.put(NotificationEvent(
            'lxc_updates_available', 'INFO', data,
            source='polling',
            entity='node',
            # Hash so different batches get distinct cooldown keys
            entity_id=f'lxc_batch_{abs(hash(batch_fingerprint)) % 10**10}',
        ))

    def _build_managed_install_event(self, item: dict) -> tuple[str, dict]:
        """Translate a registry item into a (event_type, template_data)
        pair. Per-type bodies live here so the registry stays
        type-agnostic and notification_templates only needs to know
        about the final shape."""
        item_type = item.get('type', '')
        update = item.get('update_check', {}) or {}
        # Version fallbacks: if `latest` is missing (checker couldn't
        # determine an upstream — network hiccup, or the app itself
        # isn't in the update list because only sidecar packages need
        # updating), anchor to the current version so template
        # placeholders never render as "v" with nothing after.
        _cur = item.get('current_version') or ''
        _lat = update.get('latest') or _cur or 'unknown'
        common = {
            'hostname': self._hostname,
            'name': item.get('name') or item.get('id'),
            'menu_label': item.get('menu_label') or '',
            'menu_script': item.get('menu_script') or '',
            'current_version': _cur or 'unknown',
            'latest_version': _lat,
        }

        if item_type == 'oci_app':
            packages = update.get('_packages') or []
            pkg_lines = [
                f"  • {p.get('name', '')}: {p.get('current', '?')}"
                f" → {p.get('latest', '?')}"
                for p in packages
            ]
            # Decide the wording based on whether Tailscale itself moved.
            # When current == latest, showing "v1.90 → v1.90" reads as a
            # bug ("update to same version?"); switch to a neutral line
            # that makes it clear only sidecar packages are updating.
            if _cur and _lat and _cur == _lat:
                update_title_suffix = f' — v{_cur} (packages only)'
                version_line = f'🔹 Tailscale: v{_cur} (unchanged — only sidecar packages need updating)'
            else:
                update_title_suffix = f' — v{_lat}'
                version_line = f'🔹 Current Tailscale: v{_cur or "unknown"}  →  🟢 Latest: v{_lat}'
            data = {
                **common,
                'app_id': item.get('id', '').removeprefix('oci:'),
                'app_name': common['name'],
                'package_count': len(packages),
                'package_list': '\n'.join(pkg_lines) or '  (no detail)',
                'update_title_suffix': update_title_suffix,
                'version_line': version_line,
            }
            return 'secure_gateway_update_available', data

        if item_type == 'nvidia_xfree86':
            upgrade_reason = (
                "Same-branch maintenance update with bug/security fixes. "
                "The installer validates the selected release by rebuilding "
                "its DKMS module against the running kernel."
            )
            data = {
                **common,
                'upgrade_reason': upgrade_reason,
            }
            return 'nvidia_driver_update_available', data

        if item_type == 'coral_host':
            variant = update.get('_coral_variant') or item.get('_coral_variant') or ''
            if variant == 'pcie':
                variant_label = 'gasket-dkms (PCIe / M.2) driver'
                upgrade_reason = (
                    'feranick/gasket-driver has published a newer release. '
                    'The installer rebuilds the gasket + apex kernel modules '
                    'via DKMS against the running kernel.'
                )
                reboot_note = (
                    'Reinstalling rebuilds the DKMS module and requires a '
                    'reboot to load the new driver.'
                )
            elif variant == 'usb':
                pkg = update.get('_coral_pkg') or item.get('_coral_pkg') or 'libedgetpu1'
                variant_label = f'{pkg} runtime (USB Accelerator)'
                upgrade_reason = (
                    'A newer Edge TPU runtime is available from the Google '
                    'Coral apt repository.'
                )
                reboot_note = (
                    'The USB runtime upgrade does not require a reboot.'
                )
            else:
                variant_label = 'Coral TPU driver'
                upgrade_reason = 'A newer Coral driver is available.'
                reboot_note = ''
            data = {
                **common,
                'variant_label': variant_label,
                'upgrade_reason': upgrade_reason,
                'reboot_note': reboot_note,
            }
            return 'coral_driver_update_available', data

        # Unknown type — don't notify (keeps the queue clean if a
        # future detector lands without a corresponding event mapping).
        return '', {}

    # ── AI Model availability check ────────────────────────────

    def _check_ai_model_availability(self):
        """Check if configured AI model is still available (every 24h).
        
        If the model has been deprecated by the provider, automatically
        migrates to the best available fallback and notifies the admin.
        """
        now = time.time()
        if now - self._last_ai_model_check < self.AI_MODEL_CHECK_INTERVAL:
            return
        
        self._last_ai_model_check = now
        
        try:
            from notification_manager import notification_manager
            result = notification_manager.verify_and_update_ai_model()
            
            if result.get('migrated'):
                # Model was deprecated and migrated - notify admin
                old_model = result.get('old_model', 'unknown')
                new_model = result.get('new_model', 'unknown')
                
                event_data = {
                    'old_model': old_model,
                    'new_model': new_model,
                    'provider': notification_manager._config.get('ai_provider', 'unknown'),
                    'message': f"AI model '{old_model}' is no longer available. Automatically migrated to '{new_model}'.",
                }
                
                self._queue.put(NotificationEvent(
                    'ai_model_migrated', 'WARNING', event_data,
                    source='polling', entity='ai', entity_id='model',
                ))
                
                print(f"[PollingCollector] AI model migrated: {old_model} -> {new_model}")
                
        except ImportError:
            pass
        except Exception as e:
            print(f"[PollingCollector] AI model check failed: {e}")
    
    # ── Persistence helpers ────────────────────────────────────
    
    # Hard cap so the JSON serialised in `user_settings` stays bounded
    # even on hosts with many short-lived recurring errors.
    _KNOWN_ERRORS_MAX = 200
    _KNOWN_ERRORS_SETTING_KEY = 'pollingcollector_known_errors_v1'

    def _load_known_errors_meta(self):
        """Restore `_known_errors` from the persisted JSON snapshot.

        Pairs with `_save_known_errors_meta` — together they keep the
        before/after comparison accurate across service restarts so we
        don't lose recoveries that happened during downtime.
        """
        try:
            from health_persistence import health_persistence
            raw = health_persistence.get_setting(self._KNOWN_ERRORS_SETTING_KEY)
            if not raw:
                return
            data = json.loads(raw)
            if not isinstance(data, dict):
                return
            for ek, meta in data.items():
                if isinstance(meta, dict) and ek:
                    self._known_errors[ek] = meta
        except Exception as e:
            print(f"[PollingCollector] Failed to load known_errors meta: {e}")

    def _save_known_errors_meta(self):
        """Persist a JSON snapshot of `_known_errors` for next-restart use."""
        try:
            from health_persistence import health_persistence
            data = self._known_errors
            if len(data) > self._KNOWN_ERRORS_MAX:
                # Keep the most-recent entries by first_seen (best signal we
                # have of "which errors matter most right now").
                sorted_items = sorted(
                    data.items(),
                    key=lambda kv: kv[1].get('first_seen', '') or '',
                    reverse=True,
                )
                data = dict(sorted_items[: self._KNOWN_ERRORS_MAX])
            health_persistence.set_setting(
                self._KNOWN_ERRORS_SETTING_KEY,
                json.dumps(data, default=str),
            )
        except Exception as e:
            print(f"[PollingCollector] Failed to save known_errors meta: {e}")

    def _load_last_notified(self):
        """Load per-error notification timestamps from DB on startup.

        Reads only the per-key cooldown timestamps so the same-key
        24h gate survives a restart. **Does NOT touch `_known_errors`**
        — that snapshot is rebuilt exclusively by `_load_known_errors_meta`
        (which carries the full reason / category / severity payload
        needed to emit a meaningful recovery later).

        The original implementation also injected synthetic rows into
        `_known_errors` from this table, with `{'error_key': ek,
        'first_seen': <epoch int>}` and nothing else. That made the
        startup path believe the host had a populated baseline of
        active errors, so the first post-restart poll computed
        `resolved_keys = synthetic_dummies − current_keys` and emitted
        recovery notifications with empty `reason` / `category` /
        `severity` fields — the &ldquo;Resuelto -&rdquo; / &ldquo;Condición
        resuelta&rdquo; ghosts the user saw on 2026-05-21. Stale rows
        in this table never expire on their own (the bug was eternal:
        every restart re-triggered the ghost), so the fix is to never
        treat this table as a source of `_known_errors` content.
        """
        try:
            db_path = Path('/usr/local/share/proxmenux/health_monitor.db')
            if not db_path.exists():
                return
            conn = sqlite3.connect(str(db_path), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            cursor = conn.cursor()
            cursor.execute(
                "SELECT fingerprint, last_sent_ts FROM notification_last_sent "
                "WHERE fingerprint LIKE 'health_%'"
            )
            for fp, ts in cursor.fetchall():
                error_key = fp.replace('health_', '', 1)
                self._last_notified[error_key] = ts
            conn.close()
        except Exception as e:
            print(f"[PollingCollector] Failed to load last_notified: {e}")
    
    def _persist_last_notified(self, error_key: str, ts: float):
        """Save per-error notification timestamp to DB."""
        try:
            db_path = Path('/usr/local/share/proxmenux/health_monitor.db')
            conn = sqlite3.connect(str(db_path), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            fp = f'health_{error_key}'
            conn.execute('''
                INSERT OR REPLACE INTO notification_last_sent (fingerprint, last_sent_ts, count)
                VALUES (?, ?, COALESCE(
                    (SELECT count + 1 FROM notification_last_sent WHERE fingerprint = ?), 1
                ))
            ''', (fp, int(ts), fp))
            conn.commit()
            conn.close()
        except Exception:
            pass
    
    def _get_cooldown_from_db(self, error_key: str) -> Optional[float]:
        """
        Get cooldown timestamp from DB for an error_key.
        
        Used to re-check DB when user might have dismissed the error,
        which clears the DB entry via health_persistence._clear_disk_io_cooldown().
        
        Returns the timestamp if found and within 24h window, None otherwise.
        """
        try:
            db_path = Path('/usr/local/share/proxmenux/health_monitor.db')
            if not db_path.exists():
                return None
            conn = sqlite3.connect(str(db_path), timeout=5)
            conn.execute('PRAGMA busy_timeout=3000')
            cursor = conn.cursor()
            
            # PollingCollector uses 'health_' prefix for its fingerprints
            fp = f'health_{error_key}'
            cursor.execute(
                "SELECT last_sent_ts FROM notification_last_sent WHERE fingerprint = ?",
                (fp,)
            )
            row = cursor.fetchone()
            conn.close()
            
            if row:
                ts = float(row[0])
                # Only return if within 24h window
                if time.time() - ts < self.SAME_ERROR_COOLDOWN:
                    return ts
            return None
        except Exception:
            return None


# ─── Proxmox Webhook Receiver ───────────────────────────────────

class ProxmoxHookWatcher:
    """Receives native Proxmox VE notifications via local webhook endpoint.
    
    Configured automatically via /etc/pve/notifications.cfg (endpoint +
    matcher blocks). The setup-webhook API writes these blocks on first
    enable. See flask_notification_routes.py for details.
    
    Payload varies by source (storage, replication, cluster, PBS, apt).
    This class normalizes them into NotificationEvent objects.
    """
    
    def __init__(self, event_queue: Queue):
        self._queue = event_queue
        # `_hostname` is exposed as a @property below so every read returns
        # the *current* alias from the settings DB (TTL-cached for 5 s in
        # _hostname()). The old `__init__`-time cache made a fresh Display
        # Name require a service restart to take effect.

    @property
    def _hostname(self) -> str:
        return _hostname()

    @staticmethod
    def _backup_outcome(severity: str, message: str) -> str:
        """Distinguish explicit failure, complete guest logs and unknown results."""
        text = str(message or '')
        if severity in ('error', 'err', 'critical') or re.search(
                r'(?im)^\s*(?:\d+:\s*)?(?:\d{4}-\d{2}-\d{2}\s+\S+\s+)?(?:ERROR:|TASK ERROR:|.*\bStatus\s+ERROR\b)', text):
            return 'failed'
        starts = re.findall(r'(?im)\bStarting Backup of VM (\d+)\s*\(', text)
        finished = re.findall(r'(?im)\bFinished Backup of VM (\d+)\s*\(', text)
        from notification_templates import _parse_vzdump_table
        table = _parse_vzdump_table(text)
        if table is not None and any(guest['status'].lower() == 'error' for guest in table['vms']):
            return 'failed'
        warnings = severity in ('warning', 'warn') or bool(re.search(
                r'(?im)(?:^\s*(?:\d+:\s*)?(?:\d{4}-\d{2}-\d{2}\s+\S+\s+)?WARN(?:ING)?:|\bWARNINGS\s*:\s*[1-9]\d*)', text))
        if severity not in ('info', 'ok', 'success', 'warning', 'warn'):
            return 'unconfirmed'
        completed = 'completed_with_warnings' if warnings else 'confirmed'
        # A present table is authoritative: do not certify an incomplete table
        # from a finished guest log, or reject a complete OK table merely
        # because the extra diagnostic log was truncated before its finishes.
        if table is not None:
            return (completed if table['complete'] and
                    all(guest['status'].lower() == 'ok' for guest in table['vms'])
                    else 'unconfirmed')
        if starts:
            pending = {}
            for match in re.finditer(r'(?im)\b(Starting|Finished) Backup of VM (\d+)\s*\(', text):
                action, vmid = match.groups()
                if action.lower() == 'starting':
                    pending[vmid] = pending.get(vmid, 0) + 1
                elif not pending.get(vmid):
                    return 'unconfirmed'  # A finish before its start is not evidence.
                else:
                    pending[vmid] -= 1
            return completed if not any(pending.values()) else 'unconfirmed'
        if re.search(
                r'(?im)^\s*(?:INFO:\s*)?TASK OK\s*$', text):
            return completed
        return 'unconfirmed'

    def process_webhook(self, payload: dict) -> dict:
        """Process an incoming Proxmox webhook payload.
        
        The PVE webhook is the PRIMARY source for vzdump, replication,
        fencing, package-updates and system-mail events.  PVE sends rich
        detail (full logs, sizes, durations) that TaskWatcher cannot match.
        
        Body template delivers:
          {title, message, severity, timestamp, fields: {type, hostname, job-id}}
        
        Returns: {'accepted': bool, 'event_type': str, 'event_id': str}
        """
        if not payload:
            return {'accepted': False, 'error': 'Empty payload'}
        
        # ── Extract structured PVE fields ──
        fields = payload.get('fields') or {}
        if isinstance(fields, str):
            # Edge case: {{ json fields }} rendered as string instead of dict
            try:
                import json
                fields = json.loads(fields)
            except (json.JSONDecodeError, ValueError):
                fields = {}
        
        pve_type = fields.get('type', '').lower().strip()
        pve_hostname = fields.get('hostname', self._hostname)
        pve_job_id = fields.get('job-id', '')
        
        title = payload.get('title', '')
        message = payload.get('message', payload.get('body', ''))
        severity_raw = payload.get('severity', 'info').lower().strip()
        timestamp = payload.get('timestamp', '')
        
        # ── Classify by PVE type (direct, no heuristics needed) ──
        import re
        event_type, entity, entity_id = self._classify_pve(
            pve_type, severity_raw, title, message
        )
        
        # Discard meta-events
        if event_type == '_skip':
            return {'accepted': False, 'skipped': True, 'reason': 'Meta-event filtered'}
        
        severity = self._map_severity(severity_raw)
        
        # ── Build rich data dict ──
        # For webhook events, PVE's `message` IS the notification body.
        # It contains full vzdump logs, package lists, error details, etc.
        # We pass it as 'pve_message' so templates can use it directly.
        data = {
            'hostname': pve_hostname,
            'pve_type': pve_type,
            'pve_message': message,
            'pve_title': title or event_type,
            'title': title or event_type,
            'job_id': pve_job_id,
        }
        if event_type in ('backup_complete', 'backup_fail'):
            # This is presentation metadata, not a new event/toggle/delivery path.
            outcome = self._backup_outcome(severity_raw, message)
            data['backup_outcome'] = (
                'failed' if event_type == 'backup_fail' or outcome == 'failed' else
                outcome if pve_type == 'vzdump' else 'unconfirmed'
            )

        if pve_type == 'replication':
            replication = self._extract_replication_context(
                fields, title, message
            )
            data.update(replication)
            entity_id = (
                replication.get('job_id')
                or replication.get('vmid')
                or entity_id
            )

        # `system_problem` is the generic fallback of `_classify_pve` for
        # unknown/empty pve_type. Without a populated `reason`, the template
        # renders "Reason: " (empty) and `_summarize_event` falls back to
        # printing the raw event_type ("problema_del_sistema") in every
        # `burst_system` aggregate, producing the useless
        # "🔵 constructor: Problema del sistema detectado" / "+1 problema
        # más del sistema (Problemas adicionales: - problema_del_sistema)"
        # messages the operator sees on Telegram. Preserve the PVE payload
        # as `reason` so both surfaces have concrete text to render. A cluster
        # event (fencing) renders it too: the message is what happened.
        if event_type in ('system_problem', 'split_brain'):
            reason_text = (message or title or '').strip()
            if reason_text:
                data['reason'] = reason_text[:500]

        # ProxMenux Host Backup: pull the extra fields that the runner
        # packs into payload.fields so the host_backup_* templates can
        # render backend, destination, sizes, etc. without falling back
        # to '{field}' literals or empty placeholders.
        if pve_type.startswith('proxmenux-host-backup-'):
            backend = (fields.get('backend') or '').strip().lower()
            backend_label_map = {
                'pbs':   'Proxmox Backup Server',
                'local': 'Local archive',
                'borg':  'Borg repository',
            }
            data['backend']       = backend
            data['backend_label'] = backend_label_map.get(backend, backend or 'unknown')
            data['destination']   = fields.get('destination', '') or ''
            data['profile_mode']  = fields.get('profile_mode', 'default') or 'default'
            data['data_size']     = fields.get('data_size', '') or '-'
            data['archive_size']  = fields.get('archive_size', '') or '-'
            data['duration']      = fields.get('duration', '') or '-'
            data['log_file']      = fields.get('log_file', '') or ''
            # `reason` is what the body template substitutes for the
            # failure case; fall back to the human message the runner
            # sent so the operator never sees an empty Reason line.
            data['reason']        = fields.get('reason', message) or message
        
        # ── Extract clean reason for system-mail events ──
        # smartd and other system mail contains verbose boilerplate.
        # Extract just the actionable warning/error lines.
        if pve_type == 'system-mail' and message:
            # apt-listchanges is package-maintainer NEWS, not diagnostic
            # boilerplate. Preserve it verbatim (including paragraphs and
            # signatures) so ProxMenux only attributes the source and never
            # silently edits or truncates the upstream notice.
            if event_type == 'apt_listchanges':
                data['reason'] = message.strip()
            else:
                clean_lines = []
                for line in message.split('\n'):
                    stripped = line.strip()
                    # Skip boilerplate lines
                    if not stripped:
                        continue
                    if stripped.startswith('This message was generated'):
                        continue
                    if stripped.startswith('For details see'):
                        continue
                    if stripped.startswith('You can also use'):
                        continue
                    if stripped.startswith('The original message'):
                        continue
                    if stripped.startswith('Another message will'):
                        continue
                    if stripped.startswith('host name:') or stripped.startswith('DNS domain:'):
                        continue
                    clean_lines.append(stripped)
                data['reason'] = '\n'.join(clean_lines).strip() if clean_lines else message.strip()[:500]
        
        # Extract VMID and VM name from message for vzdump events
        if pve_type == 'vzdump' and message:
            # PVE vzdump messages contain lines like:
            #   "INFO: Starting Backup of VM 100 (qemu)"
            #   "VMID       Name   Status   Time   Size   Filename"
            #   "100   arch-linux    OK    00:05:30   1.2G   /path/to/file"
            vmids = re.findall(r'(?:VM|CT)\s+(\d+)', message, re.IGNORECASE)
            if vmids:
                data['vmid'] = vmids[0]
                entity_id = vmids[0]
            from notification_templates import _parse_vzdump_message
            parsed = _parse_vzdump_message(message) or {}
            guests = parsed.get('vms', [])
            if data.get('backup_outcome') == 'failed':
                guests = [guest for guest in guests if guest.get('status', '').lower() == 'error']
            if len(guests) == 1:
                data['vmid'] = guests[0]['vmid']
                data['vmname'] = guests[0]['name']
            else:
                # Do not make one successful guest the subject of a batch failure.
                data.pop('vmid', None)
            # A sum of guest times is not the measured job duration.
            if parsed.get('total_size'):
                data['size'] = parsed['total_size']
            if parsed.get('reported_time'):
                data['duration'] = parsed['reported_time']
            # Extract storage / destination from the "starting new backup job" line
            # so the notification (email HTML, Telegram title) can show which
            # PBS / storage the backup landed on. Operators with multiple PBS
            # targets need this to diagnose which destination failed.
            storage_m = re.search(r'--storage\s+(\S+)', message)
            if storage_m:
                data['storage'] = storage_m.group(1).strip()

        # Capture journal context for critical/warning events (helps AI provide better context)
        if severity in ('CRITICAL', 'WARNING') and event_type not in ('backup_complete', 'update_available'):
            # Build keywords from available data for journal search
            keywords = ['error', 'fail', 'warning']
            if 'smartd' in message.lower() or 'smart' in title.lower():
                keywords.extend(['smartd', 'SMART', 'ata'])
            if pve_type == 'system-mail':
                keywords.append('smartd')
            if entity_id:
                keywords.append(entity_id)
            
            journal_ctx = capture_journal_context(keywords=keywords, lines=20)
            if journal_ctx:
                data['_journal_context'] = journal_ctx
        
        event = NotificationEvent(
            event_type=event_type,
            severity=severity,
            data=data,
            source='proxmox_hook',
            entity=entity,
            entity_id=entity_id,
            raw=payload,
        )
        
        self._queue.put(event)
        return {'accepted': True, 'event_type': event_type, 'event_id': event.event_id}

    def _extract_replication_context(self, fields: dict, title: str,
                                     message: str) -> dict:
        """Map a native PVE replication notice to template fields."""
        raw_job_id = fields.get('job-id') or fields.get('job_id') or ''
        job_id = str(raw_job_id).strip()
        if not re.fullmatch(r'\d+(?:-\d+)?', job_id):
            combined = f'{title or ""}\n{message or ""}'
            match = re.search(
                r'\breplication(?:\s+job)?(?:\s*:\s*|\s+)'
                r'[\'\"]?(\d+(?:-\d+)?)\b',
                combined,
                re.IGNORECASE,
            )
            if not match:
                match = re.search(r'\b(\d+-\d+)\b', combined)
            job_id = match.group(1) if match else ''

        vmid_match = re.fullmatch(r'(\d+)(?:-\d+)?', job_id)
        vmid = vmid_match.group(1) if vmid_match else ''
        vmname = self._resolve_replication_guest_name(vmid)
        if not vmname and vmid:
            vmname = 'VM/CT'

        target = str(
            fields.get('job-target') or fields.get('target') or ''
        ).strip()
        if not target:
            target_match = re.search(
                r'\bwith\s+target\s+[\'\"]([^\'\"\n]+)[\'\"]',
                message or '',
                re.IGNORECASE,
            )
            if target_match:
                target = target_match.group(1).strip()

        reason_match = re.search(
            r'^\s*Error:\s*(.*?)\s*\Z',
            message or '',
            re.IGNORECASE | re.MULTILINE | re.DOTALL,
        )
        reason = reason_match.group(1).strip() if reason_match else ''
        if not reason:
            reason = (message or title or '').strip()

        return {
            'job_id': job_id,
            'vmid': vmid,
            'vmname': vmname,
            'target_node': target,
            'reason': reason,
        }

    @staticmethod
    def _resolve_replication_guest_name(vmid: str) -> str:
        """Resolve the replicated guest name from the cluster config."""
        if not vmid or not vmid.isdigit():
            return ''
        for base in ('/etc/pve/qemu-server', '/etc/pve/lxc'):
            try:
                with open(f'{base}/{vmid}.conf', encoding='utf-8') as config:
                    for line in config:
                        if line.startswith(('name:', 'hostname:')):
                            return line.split(':', 1)[1].strip()
            except OSError:
                continue
        return ''
    
    def _classify_pve(self, pve_type: str, severity: str,
                      title: str, message: str) -> tuple:
        """Classify using PVE's structured fields.type.
        
        Returns (event_type, entity, entity_id).
        """
        title_lower = (title or '').lower()
        
        # Skip overall/updates status change meta-events
        if 'overall' in title_lower and ('changed' in title_lower or 'status' in title_lower):
            return '_skip', '', ''
        if 'updates' in title_lower and ('changed' in title_lower or 'status' in title_lower):
            return '_skip', '', ''
        
        # ── Direct classification by PVE type ──
        if pve_type == 'vzdump':
            if severity in ('error', 'err'):
                return 'backup_fail', 'vm', ''
            return 'backup_complete', 'vm', ''

        # ProxMenux Host Backups run as a standalone systemd timer +
        # `run_scheduled_backup.sh` (or manually via `backup_host.sh`),
        # NOT as PVE vzdump tasks. Routed to dedicated event types
        # (`host_backup_*`) so the operator can toggle them separately
        # from VM/CT backup events and the body can show host-backup
        # specifics (backend, destination, data/archive size). Without
        # this branch the Host Backup ran fine but never produced a
        # notification — operator-reported.
        if pve_type == 'proxmenux-host-backup-start':
            return 'host_backup_start', 'node', ''
        if pve_type == 'proxmenux-host-backup-complete':
            return 'host_backup_complete', 'node', ''
        if pve_type == 'proxmenux-host-backup-fail':
            return 'host_backup_fail', 'node', ''
        
        if pve_type == 'fencing':
            return 'split_brain', 'node', ''
        
        if pve_type == 'replication':
            return 'replication_fail', 'vm', ''
        
        if pve_type == 'package-updates':
            return 'update_available', 'node', ''
        
        if pve_type == 'system-mail':
            # PVE forwards every local mail to root over its notification
            # framework. That bucket is genuinely heterogeneous: smartd
            # alerts (useful, want them), mail bouncebacks (sometimes),
            # AND routine output from operator-defined cron jobs (almost
            # always noise — reported by user Heriberto whose periodic
            # historical-data agent printed one line of stdout every 5 min
            # and produced 288 Telegram messages a day).
            #
            # Split the firehose into two distinct event types so each can
            # have its own default and toggle:
            #   - cron_output : `Cron <user@host> <cmd>` subject → OFF by default.
            #   - system_mail : everything else (smartd, mail bounces) → ON.
            # The operator can independently enable/disable each in
            # Settings → Notifications.
            msg_lower = (message or '').lower()
            title_lower_sm = (title or '').lower()

            # apt-listchanges forwards legitimate upstream package NEWS through
            # PVE's generic system-mail bucket. Keep it, but classify it as an
            # update notice of its own so the template can identify the source
            # clearly instead of making package-maintainer prose look like a
            # recommendation written by ProxMenux.
            if 'apt-listchanges' in title_lower_sm or 'apt-listchanges' in msg_lower[:500]:
                return 'apt_listchanges', 'node', ''

            # ── Record disk observation regardless of noise filter ──
            # Even "noise" events are recorded as observations so the user
            # can see them in the Storage UI.  We just don't send notifications.
            # Use the module-level helper because this method only exists on
            # JournalWatcher; calling it via `self` here raised AttributeError
            # on every PVE webhook with a smartd payload. See audit Tier 6 #2.
            _record_smartd_observation_impl(title or '', message or '')

            # ── Filter smartd noise (suppress notification, not observation) ──
            smartd_noise = [
                'failedreadsmarterrorlog',
                'failedreadsmartdata',
                'failedopendevice',  # drive was temporarily unavailable
            ]
            for noise in smartd_noise:
                if noise in title_lower_sm or noise in msg_lower:
                    return '_skip', '', ''

            # ── Detect cron-generated mail by the canonical subject ──
            # cron(8) prefixes every mail it sends with "Cron <user@host>
            # <command>". This is the format every Unix cron has used for
            # ~30 years, regardless of distro, so matching the literal
            # prefix is robust and won't accidentally catch smartd or
            # other system mail.
            if title_lower_sm.startswith('cron <'):
                return 'cron_output', 'node', ''

            return 'system_mail', 'node', ''
        
        # ── Fallback for unknown/empty pve_type ──
        # (e.g. test notifications, future PVE event types)
        msg_lower = (message or '').lower()
        text = f"{title_lower} {msg_lower}"
        
        if 'vzdump' in text or 'backup' in text:
            import re
            m = re.search(r'(?:vm|ct)\s+(\d+)', text, re.IGNORECASE)
            vmid = m.group(1) if m else ''
            if any(w in text for w in ('fail', 'error')):
                return 'backup_fail', 'vm', vmid
            return 'backup_complete', 'vm', vmid
        
        if 'replication' in text:
            return 'replication_fail', 'vm', ''
        
        # Generic fallback
        return 'system_problem', 'node', ''
    
    # Old _classify removed -- replaced by _classify_pve above.
    
    @staticmethod
    def _map_severity(raw: str) -> str:
        raw_l = str(raw).lower()
        if raw_l in ('critical', 'emergency', 'alert', 'crit', 'err', 'error'):
            return 'CRITICAL'
        if raw_l in ('warning', 'warn', 'notice'):
            return 'WARNING'
        return 'INFO'
