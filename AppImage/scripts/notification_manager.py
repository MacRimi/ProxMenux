"""
ProxMenux Notification Manager
Central orchestrator for the notification service.

Connects:
- notification_channels.py  (transport: Telegram, Gotify, Discord, Email,
                              Pushover, Apprise)
- notification_templates.py (message formatting + optional AI)
- notification_events.py    (event detection: Journal, Task, Polling watchers)
- health_persistence.py     (DB: config storage, notification_history)

Two interfaces consume this module:
1. Server mode: Flask imports and calls start()/stop()/send_notification()
2. CLI mode:    `python3 notification_manager.py --action send --type vm_fail ...`
                Scripts .sh in /usr/local/share/proxmenux/scripts call this directly.

Author: MacRimi
"""

import concurrent.futures
import ipaddress
import json
import os
import re
import sys
import time
import socket
import sqlite3
import threading
import base64
from queue import Queue, Empty
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional
from pathlib import Path
from urllib.parse import urlparse

# Ensure local imports work
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from notification_channels import create_channel, CHANNEL_TYPES
from notification_templates import (
    render_template, format_with_ai, format_with_ai_full, enrich_with_emojis, TEMPLATES,
    EVENT_GROUPS, CATEGORY_EMOJI, EVENT_EMOJI, get_event_types_by_group,
    get_default_enabled_events, runtime_message, format_backup_diagnostics_with_ai,
    health_linked_event,
)
from notification_events import (
    JournalWatcher, TaskWatcher, PollingCollector, NotificationEvent, SnapshotBatch,
    ProxmoxHookWatcher, UNTHROTTLED_EVENTS,
)

# AI context enrichment (uptime, frequency, SMART data, known errors)
try:
    from ai_context_enrichment import enrich_context_for_ai
except ImportError:
    def enrich_context_for_ai(title, body, event_type, data, journal_context='', detail_level='standard'):
        return journal_context


# ─── Constants ────────────────────────────────────────────────────

DB_PATH = Path('/usr/local/share/proxmenux/health_monitor.db')
SETTINGS_PREFIX = 'notification.'
ENCRYPTION_KEY_FILE = Path('/usr/local/share/proxmenux/.notification_key')
RUNTIME_NOTIFICATION_LANGUAGES = ('en', 'de', 'es', 'fr', 'it', 'pt', 'sk', 'sv', 'ru')
ALLOWED_AI_LANGUAGES = (
    'en', 'sk', 'es', 'fr', 'de', 'it', 'pt', 'ru', 'sv', 'no',
    'ja', 'zh', 'ko', 'pl', 'nl', 'tr', 'ar',
)
# A burst summary lists every event it groups: a rewrite dropped lines from it.
_AI_BYPASS_EVENTS = frozenset({'guest_snapshot_old', 'guest_audit_weekly', 'backup_complete', 'backup_fail', 'burst_auth_fail', 'burst_ip_block',
                               'burst_disk_io', 'burst_cluster', 'burst_service_fail', 'burst_system',
                               'burst_generic'})
_AI_NO_SUGGESTION_EVENTS = frozenset({
    'update_available', 'update_summary', 'pve_update',
    'proxmenux_update', 'post_install_update', 'apt_listchanges',
    'lxc_updates_available', 'vm_updates_available', 'secure_gateway_update_available',
    'nvidia_driver_update_available', 'coral_driver_update_available',
    'app_update_available', 'docker_stack_update_available',
})


def _should_bypass_ai(event_type: str) -> bool:
    """Keep complete backup inventories deterministic on every send path."""
    return event_type in _AI_BYPASS_EVENTS

# Keys that contain sensitive data and should be encrypted
SENSITIVE_KEYS = {
    # Optional GitHub API token used by the LXC app version tracker.
    # It lives in the shared settings store so it benefits from the same
    # ENC2 encryption and never needs a second secrets file.
    'github_pat',
    'ai_api_key',  # Legacy - kept for migration
    'ai_api_key_groq',
    'ai_api_key_gemini',
    'ai_api_key_anthropic',
    'ai_api_key_openai',
    'ai_api_key_openrouter',
    'ai_api_key_ollama',
    # `telegram.bot_token` — was previously listed as `telegram.token`,
    # which never matched the real config_key (`bot_token` in
    # CHANNEL_TYPES). The mismatch silently sent Telegram bot tokens
    # in cleartext on every GET /api/notifications/settings since the
    # masking layer was introduced. Fixed alongside the eye-reveal
    # endpoint so the operator can still inspect the value on demand.
    'telegram.bot_token',
    'gotify.token',
    'discord.webhook_url',
    'email.password',
    'pushover.user_key',
    'pushover.api_token',
    'apprise.url',
    'webhook_secret',
}

# Sentinel string sent to the UI in place of any populated sensitive value.
# When the UI POSTs settings back, fields whose value equals the placeholder
# are treated as "unchanged" and skipped — avoiding the bug where the user
# loaded the page (got placeholders), saved an unrelated field, and we wrote
# the placeholder over the real key. See audit Tier 2 #17c.
SENSITIVE_PLACEHOLDER = '************'

# The address each saved AI key is bound to, with its default: Ollama and a
# custom OpenAI endpoint are the providers whose server the user chooses.
AI_KEY_ADDRESSES = (
    ('ai_ollama_url', 'http://localhost:11434', 'ai_api_key_ollama'),
    ('ai_openai_base_url', '', 'ai_api_key_openai'),
)


class KeyAddressChanged(ValueError):
    """A saved key would go to an address it was not saved with."""


def _mask_if_set(value):
    """Return the placeholder when `value` looks populated, else empty string."""
    if value is None:
        return ''
    s = str(value)
    if not s:
        return ''
    return SENSITIVE_PLACEHOLDER


# ─── SSRF guard for user-supplied URLs (audit Tier 3 #19) ───────────────
#
# Used by both the REST routes (test-ai, provider-models) and `save_settings`
# below — so that storing a malicious `ai_ollama_url` or `ai_openai_base_url`
# is rejected at the boundary, not just when the user clicks "Test". The
# AI providers themselves consume these URLs in the dispatch path; if we
# only validated at test time, an attacker could persist `file://...` and
# it would fire every notification later.
_SSRF_BLOCKED_HOSTS = frozenset({
    'metadata.google.internal',
    'metadata.azure.com',
    'metadata.aws.amazon.com',
    'instance-data',
})


def validate_external_url(url, *, allow_loopback=False, max_len=512):
    """Return (ok: bool, error_msg: str). Refuses obviously-dangerous URLs.

    `allow_loopback=True` is appropriate for local services like Ollama where
    the documented default is `http://localhost:11434`. For any URL pointing
    at a third-party API (OpenAI, Anthropic, ...) keep `allow_loopback=False`.
    """
    if not url or not isinstance(url, str):
        return False, "URL is required"
    if len(url) > max_len:
        return False, f"URL exceeds {max_len} characters"
    try:
        parsed = urlparse(url)
    except ValueError:
        return False, "URL is malformed"
    if parsed.scheme not in ('http', 'https'):
        return False, "Only http:// and https:// are accepted"
    host = (parsed.hostname or '').lower()
    if not host:
        return False, "URL is missing a hostname"
    if host in _SSRF_BLOCKED_HOSTS:
        return False, "Hostname is blocked (cloud metadata service)"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_link_local:
            return False, "Link-local addresses are not allowed"
        if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False, "Reserved IP address class is not allowed"
        if not allow_loopback and ip.is_loopback:
            return False, "Loopback addresses are not allowed"
        if not allow_loopback and ip.is_private:
            return False, "Private (RFC1918) addresses are not allowed"
    elif not allow_loopback and host in ('localhost', 'localhost.localdomain', 'ip6-localhost'):
        return False, "Loopback hostnames are not allowed"
    return True, ""


# ─── Hostname Resolution ─────────────────────────────────────────

def _resolve_display_hostname(config: Optional[Dict[str, str]] = None) -> str:
    """Resolve the hostname to use in notification titles/data.

    Order of precedence:
      1. The user-configured "Display Name" in notification settings (`hostname` key).
      2. The system FQDN from `socket.gethostname()` — kept whole, NOT truncated at the
         first dot. Multi-node deployments need the full FQDN to disambiguate hosts.

    If `config` is None, the value is read from the SQLite settings table directly so
    callers without a NotificationManager instance (e.g. EmailChannel.test) can use it.
    """
    configured = ''
    if config is not None:
        configured = (config.get('hostname') or '').strip()
    else:
        try:
            if DB_PATH.exists():
                conn = sqlite3.connect(str(DB_PATH), timeout=5)
                conn.execute('PRAGMA busy_timeout=2000')
                row = conn.execute(
                    'SELECT setting_value FROM user_settings WHERE setting_key = ?',
                    (f'{SETTINGS_PREFIX}hostname',),
                ).fetchone()
                conn.close()
                if row and row[0]:
                    configured = str(row[0]).strip()
        except Exception:
            # If the DB is locked / missing / corrupt, silently fall through to FQDN.
            configured = ''
    if configured:
        return configured
    return socket.gethostname()


def resolve_notification_hostname(value: Any = None,
                                  config: Optional[Dict[str, str]] = None) -> str:
    """Return the configured display name for a hostname of this local node.

    Some event producers pass ``socket.gethostname()`` explicitly while
    others let the notification layer resolve it.  A configured display name
    must have the same result in both cases.  Keep a hostname that is not an
    alias of this machine intact: it can identify a remote node forwarded to
    this monitor.
    """
    configured_name = (config or {}).get('hostname', '')
    configured_name = str(configured_name or '').strip()
    candidate = str(value or '').strip()

    if not configured_name:
        return candidate or _resolve_display_hostname(config)
    if not candidate:
        return configured_name

    local_aliases = set()
    for resolver in (socket.gethostname, socket.getfqdn):
        try:
            hostname = str(resolver() or '').strip()
        except Exception:
            hostname = ''
        if hostname:
            local_aliases.add(hostname.casefold())
            local_aliases.add(hostname.split('.', 1)[0].casefold())

    if candidate.casefold() in local_aliases:
        return configured_name
    return candidate


# ─── Encryption for Sensitive Data ───────────────────────────────
#
# Audit Tier 4 #24 flagged the previous implementation as trivially reversible:
# fixed-key XOR with a single global key, no authentication, no salting. Any
# attacker who got the DB plus `.notification_key` could decrypt every secret
# in seconds — and worse, two values encrypted under the same key let an
# attacker XOR their ciphertexts to recover (plaintext_a XOR plaintext_b),
# which often discloses both.
#
# We replace that with a stdlib-only authenticated-encryption scheme based on
# encrypt-then-MAC primitives we DO have (`hashlib.pbkdf2_hmac`, `hmac.new`):
#
#   1. Per-value 16-byte random salt.
#   2. Derive 64 bytes from the master key via PBKDF2-HMAC-SHA256 (50k iters).
#      First 32B = stream key, last 32B = MAC key.
#   3. Build a keystream by HMAC-SHA256 in counter mode over the stream key
#      and XOR it against the plaintext.
#   4. MAC := HMAC-SHA256(mac_key, salt || ciphertext).
#   5. Persist as `ENC2:<salt_b64>:<ciphertext_b64>:<mac_b64>`.
#
# Decryption verifies the MAC FIRST in constant time (hmac.compare_digest)
# and bails on mismatch, so tampered ciphertexts never produce output.
#
# Cross-value security: each value uses a fresh salt → different stream key,
# so XOR-pair recovery is closed. `cryptography` (Fernet/AES-GCM) is not
# bundled in the AppImage build today (see build_appimage.sh comment about
# PyO3 issues); when it is added, this scheme should be replaced — but the
# current implementation is light-years better than what it replaces.

# Old format prefix kept for read compatibility (lazy migration on save).
_LEGACY_ENC_PREFIX = "ENC:"
_NEW_ENC_PREFIX = "ENC2:"
_ENC_KDF_ITERS = 50000  # 50k is plenty given the master key is already random
_ENC_SALT_BYTES = 16


def _get_or_create_encryption_key() -> bytes:
    """Get or create the master encryption key for sensitive notification data."""
    if ENCRYPTION_KEY_FILE.exists():
        with open(ENCRYPTION_KEY_FILE, 'rb') as f:
            return f.read()

    # Create new random key. Use os.open with O_CREAT|O_EXCL|0o600 so the
    # file is created with restrictive perms atomically — the previous
    # `open(..., 'wb')` then `os.chmod` left a TOCTOU window where any
    # other UID on the host could read the master key during the few
    # milliseconds between create and chmod (umask defaults to 0o022,
    # so the file briefly held mode 0o644). Audit Tier 6.
    import secrets as _secrets
    key = _secrets.token_bytes(32)
    ENCRYPTION_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(
            str(ENCRYPTION_KEY_FILE),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        try:
            os.write(fd, key)
        finally:
            os.close(fd)
        return key
    except FileExistsError:
        # Another worker raced us — read what they wrote.
        with open(ENCRYPTION_KEY_FILE, 'rb') as f:
            return f.read()


def _derive_subkeys(master: bytes, salt: bytes) -> tuple:
    """Derive (stream_key, mac_key) from master+salt via PBKDF2-HMAC-SHA256."""
    import hashlib as _hashlib
    derived = _hashlib.pbkdf2_hmac('sha256', master, salt, _ENC_KDF_ITERS, dklen=64)
    return derived[:32], derived[32:]


def _hmac_keystream(stream_key: bytes, length: int) -> bytes:
    """Produce `length` bytes of keystream via HMAC-SHA256 in counter mode."""
    import hmac as _hmac
    import hashlib as _hashlib
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = _hmac.new(stream_key, counter.to_bytes(8, 'big'), _hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_sensitive_value(value: str) -> str:
    """Encrypt a sensitive value with authenticated encryption.

    Returns `ENC2:<salt_b64>:<ciphertext_b64>:<mac_b64>`. Idempotent: passing
    an already-encrypted string in either ENC: or ENC2: form returns it as-is.
    """
    if not value:
        return value
    if value.startswith(_NEW_ENC_PREFIX) or value.startswith(_LEGACY_ENC_PREFIX):
        return value

    import hmac as _hmac
    import hashlib as _hashlib
    import secrets as _secrets

    master = _get_or_create_encryption_key()
    salt = _secrets.token_bytes(_ENC_SALT_BYTES)
    stream_key, mac_key = _derive_subkeys(master, salt)

    plaintext = value.encode('utf-8')
    keystream = _hmac_keystream(stream_key, len(plaintext))
    ciphertext = bytes(p ^ k for p, k in zip(plaintext, keystream))

    mac = _hmac.new(mac_key, salt + ciphertext, _hashlib.sha256).digest()

    return (
        f"{_NEW_ENC_PREFIX}"
        f"{base64.b64encode(salt).decode('ascii')}:"
        f"{base64.b64encode(ciphertext).decode('ascii')}:"
        f"{base64.b64encode(mac).decode('ascii')}"
    )


def _decrypt_legacy_xor(encrypted_b64: str) -> str:
    """Decrypt the old fixed-key XOR format. Used for one-time read on migration."""
    key = _get_or_create_encryption_key()
    encrypted_bytes = base64.b64decode(encrypted_b64)
    decrypted = bytes(v ^ key[i % len(key)] for i, v in enumerate(encrypted_bytes))
    return decrypted.decode('utf-8')


def decrypt_sensitive_value(encrypted: str) -> str:
    """Decrypt a sensitive value. Recognizes both ENC2 (new) and ENC (legacy)."""
    if not encrypted:
        return encrypted

    import hmac as _hmac
    import hashlib as _hashlib

    # New authenticated format.
    if encrypted.startswith(_NEW_ENC_PREFIX):
        try:
            body = encrypted[len(_NEW_ENC_PREFIX):]
            salt_b64, ct_b64, mac_b64 = body.split(':', 2)
            salt = base64.b64decode(salt_b64)
            ciphertext = base64.b64decode(ct_b64)
            received_mac = base64.b64decode(mac_b64)
        except Exception as e:
            print(f"[NotificationManager] Malformed ENC2 value: {e}")
            return ''

        master = _get_or_create_encryption_key()
        stream_key, mac_key = _derive_subkeys(master, salt)
        expected_mac = _hmac.new(mac_key, salt + ciphertext, _hashlib.sha256).digest()
        if not _hmac.compare_digest(expected_mac, received_mac):
            print("[NotificationManager] MAC verification failed — refusing to decrypt")
            return ''

        keystream = _hmac_keystream(stream_key, len(ciphertext))
        try:
            return bytes(c ^ k for c, k in zip(ciphertext, keystream)).decode('utf-8')
        except Exception as e:
            print(f"[NotificationManager] ENC2 decode error: {e}")
            return ''

    # Legacy XOR — kept for one-shot read so values stored under the old scheme
    # can still be loaded. They get re-encrypted into ENC2 on the next save_settings.
    if encrypted.startswith(_LEGACY_ENC_PREFIX):
        try:
            return _decrypt_legacy_xor(encrypted[len(_LEGACY_ENC_PREFIX):])
        except Exception as e:
            print(f"[NotificationManager] Failed to decrypt legacy ENC: {e}")
            return ''

    # No recognized prefix — caller stored the value cleartext (legacy data
    # from before encryption was introduced). Return as-is.
    return encrypted


# Cooldown defaults (seconds). Project-wide rule: an event with the same
# fingerprint never fires twice within 24h. If the underlying issue
# clears, no further pings; if it persists past the window, the next
# occurrence surfaces normally — exactly once per 24h. The narrow
# overrides further down in `_passes_cooldown` keep events that the user
# wants to see every time (backups completed, VM start/stop, shutdown)
# at their short cooldowns. UNTHROTTLED_EVENTS have no cooldown at all.
DEFAULT_COOLDOWNS = {
    'CRITICAL': 86400,
    'WARNING':  86400,
    'INFO':     86400,
    'resources': 86400,
    'updates':  86400,
}

_DELIVERY_CLAIM_TTL = 900


# ─── Storm Protection ────────────────────────────────────────────

GROUP_RATE_LIMITS = {
    'security':  {'max_per_minute': 5,  'max_per_hour': 30},
    'storage':   {'max_per_minute': 3,  'max_per_hour': 20},
    'cluster':   {'max_per_minute': 5,  'max_per_hour': 20},
    'network':   {'max_per_minute': 3,  'max_per_hour': 15},
    'resources': {'max_per_minute': 3,  'max_per_hour': 20},
    'vm_ct':     {'max_per_minute': 10, 'max_per_hour': 60},
    'backup':    {'max_per_minute': 5,  'max_per_hour': 30},
    'services':  {'max_per_minute': 5,  'max_per_hour': 30},
    'health':    {'max_per_minute': 3,  'max_per_hour': 20},
    # Bumped from 3/min-15/hour: startup reset re-fires every update
    # event (app_update x N + nvidia + secure_gateway + post_install
    # + summary…) in a single burst; a 3/min ceiling silently dropped
    # everything past the third. Steady-state update noise is very
    # low (one event per upstream release), so a wider window costs
    # nothing.
    'updates':   {'max_per_minute': 15, 'max_per_hour': 60},
    'other':     {'max_per_minute': 5,  'max_per_hour': 30},
}

# Default fallback for unknown groups
_DEFAULT_RATE_LIMIT = {'max_per_minute': 5, 'max_per_hour': 30}


class GroupRateLimiter:
    """Rate limiter per event group. Prevents notification storms.

    Thread-safe: allow() can be called concurrently from the dispatch thread,
    journal watcher, polling collector, and webhook handler. Without the lock
    the deques produced IndexError under storm conditions and the counts went
    inconsistent (event A's prune saw event B's append mid-flight). Audit
    Tier 6 (Notification stack #5).
    """

    def __init__(self):
        from collections import deque
        self._deque = deque
        self._minute_counts: Dict[str, Any] = {}  # group -> deque[timestamp]
        self._hour_counts: Dict[str, Any] = {}    # group -> deque[timestamp]
        self._lock = threading.Lock()

    def allow(self, group: str) -> bool:
        """Check if group rate limit allows this event."""
        limits = GROUP_RATE_LIMITS.get(group, _DEFAULT_RATE_LIMIT)
        now = time.time()

        with self._lock:
            # Initialize if needed
            if group not in self._minute_counts:
                self._minute_counts[group] = self._deque()
                self._hour_counts[group] = self._deque()

            # Prune old entries
            minute_q = self._minute_counts[group]
            hour_q = self._hour_counts[group]
            while minute_q and now - minute_q[0] > 60:
                minute_q.popleft()
            while hour_q and now - hour_q[0] > 3600:
                hour_q.popleft()

            # Check limits
            if len(minute_q) >= limits['max_per_minute']:
                return False
            if len(hour_q) >= limits['max_per_hour']:
                return False

            # Record
            minute_q.append(now)
            hour_q.append(now)
            return True
    
    def get_stats(self) -> Dict[str, Dict[str, int]]:
        """Return current rate stats per group."""
        now = time.time()
        stats = {}
        with self._lock:
            # Snapshot under the lock so allow() concurrent mutations don't
            # corrupt the iteration.
            groups = list(self._minute_counts.keys())
            snapshots = {
                g: (list(self._minute_counts.get(g, [])), list(self._hour_counts.get(g, [])))
                for g in groups
            }
        for group, (minute_q, hour_q) in snapshots.items():
            stats[group] = {
                'last_minute': sum(1 for t in minute_q if now - t <= 60),
                'last_hour': sum(1 for t in hour_q if now - t <= 3600),
            }
        return stats


AGGREGATION_RULES = {
    'ip_block':        {'window': 120, 'min_count': 3,  'burst_type': 'burst_ip_block'},
    'disk_io_error':   {'window': 60,  'min_count': 3,  'burst_type': 'burst_disk_io'},
    'split_brain':     {'window': 300, 'min_count': 2,  'burst_type': 'burst_cluster'},
    'node_disconnect': {'window': 300, 'min_count': 2,  'burst_type': 'burst_cluster'},
    'service_fail':    {'window': 90,  'min_count': 2,  'burst_type': 'burst_service_fail'},
    'service_fail_batch': {'window': 90, 'min_count': 2, 'burst_type': 'burst_service_fail'},
    'system_problem':  {'window': 90,  'min_count': 2,  'burst_type': 'burst_system'},
    'kernel_warning':  {'window': 90,  'min_count': 2,  'burst_type': 'burst_system'},
    'firewall_issue':  {'window': 60,  'min_count': 2,  'burst_type': 'burst_generic'},
}

# Default catch-all rule for any event type NOT listed above.
# This ensures that even unlisted event types get grouped when they
# burst, avoiding notification floods from any source.
_DEFAULT_AGGREGATION = {'window': 60, 'min_count': 2, 'burst_type': 'burst_generic'}

# Event types the burst aggregator must never group. The default
# catch-all (`_DEFAULT_AGGREGATION`) treats anything unlisted as
# group-able, which is the right default for *negative* signals
# (failures, errors, intrusion attempts) but produces noise when
# applied to positive / informational events the user wants to see
# individually.
#
# Concrete failure mode that motivated this list: on 2026-05-21 a
# post-restart resolved-detection batch emitted two `error_resolved`
# events for two stale keys at the same time. The aggregator paired
# them and the user received a useless "+1 error_resolved en 0s
# (2 en total) — Eventos adicionales: Condición resuelta" burst on
# top of the original recovery message. The signal value of a
# recovery is per-event; collapsing them adds zero information.
# Keep each UPS and transition distinct even when several share a host.
_UPS_EVENTS = frozenset({'ups_onbatt', 'ups_online', 'ups_lowbatt',
                         'ups_commbad', 'ups_replbatt', 'ups_fsd',
                         'battery_discharging', 'battery_restored', 'battery_low'})
# Each UPS event has its own budget: a connection that comes and goes must
# not use up the one of the battery and shutdown notices. So has an
# out-of-memory kill, which names its own process and guest.
GROUP_RATE_LIMITS.update({
    name: {'max_per_minute': 10, 'max_per_hour': 30} for name in _UPS_EVENTS | {'oom_kill'}
})
_AGGREGATION_EXEMPT_EVENTS = frozenset({
    'error_resolved',
    'oom_kill',
    # Registered-app updates are grouped deliberately by their producer during
    # automatic/startup sweeps, preserving each app, CT and version pair.
    # Manual checks still emit one complete per-app event. Sending either form
    # through the generic burst formatter would discard those details.
    'app_update_available',
    'docker_stack_update_available',
    'lxc_update_applied',
    # The queue runs one app at a time and a retry is a new attempt.
    'oci_queue_started', 'oci_queue_completed', 'oci_queue_failed',
}) | UNTHROTTLED_EVENTS | _UPS_EVENTS


class BurstAggregator:
    """Accumulates similar events in a time window, then sends a single summary.

    Examples:
    - "Fail2Ban banned 17 IPs in 2 minutes"
    - "Disk I/O errors: 34 events on /dev/sdb in 60s"

    Memory caps (audit Tier 6 — `BurstAggregator` sin cap de memoria):
      - At most `_MAX_EVENTS_PER_BUCKET` events kept per bucket. Beyond that
        we increment a counter but drop the event payload, so a runaway
        cascade can't OOM the dispatch process.
      - At most `_MAX_BUCKETS` open buckets at any time. Beyond that, the
        oldest bucket is force-flushed.
    """

    _MAX_EVENTS_PER_BUCKET = 500    # Plenty for any reasonable burst window
    _MAX_BUCKETS = 200              # Different (event_type, host) combinations

    def __init__(self):
        self._buckets: Dict[str, List] = {}         # bucket_key -> [events]
        self._deadlines: Dict[str, float] = {}      # bucket_key -> flush_deadline
        self._dropped: Dict[str, int] = {}          # bucket_key -> count of events dropped past cap
        self._lock = threading.Lock()

    def ingest(self, event: NotificationEvent) -> Optional[NotificationEvent]:
        """Add event to aggregation. Returns:
        - None if event is being buffered (wait for window)
        - Original event if first in its bucket (sent immediately)

        ALL event types are aggregated: specific rules from AGGREGATION_RULES
        take priority, otherwise the _DEFAULT_AGGREGATION catch-all applies.
        This prevents notification floods from any source.

        Exception: event types listed in `_AGGREGATION_EXEMPT_EVENTS`
        bypass aggregation entirely and are returned to the dispatcher
        as-is. Used for positive/informational events (recoveries,
        scheduled-task completions) where collapsing into a burst
        summary destroys signal value.
        """
        if event.event_type in _AGGREGATION_EXEMPT_EVENTS:
            return event

        rule = AGGREGATION_RULES.get(event.event_type, _DEFAULT_AGGREGATION)

        bucket_key = f"{event.event_type}:{event.data.get('hostname', '')}"

        with self._lock:
            if bucket_key not in self._buckets:
                # Cap on number of distinct buckets — drop the oldest if we
                # would exceed it. Without this, a worm-style attacker emitting
                # events with random hostnames could create unbounded buckets.
                if len(self._buckets) >= self._MAX_BUCKETS:
                    oldest_key = min(self._deadlines, key=self._deadlines.get)
                    self._buckets.pop(oldest_key, None)
                    self._deadlines.pop(oldest_key, None)
                    self._dropped.pop(oldest_key, None)
                self._buckets[bucket_key] = []
                self._deadlines[bucket_key] = time.time() + rule['window']

            # Cap events-per-bucket. If we hit the limit, increment a drop
            # counter so the eventual summary can say "+N more dropped".
            if len(self._buckets[bucket_key]) >= self._MAX_EVENTS_PER_BUCKET:
                self._dropped[bucket_key] = self._dropped.get(bucket_key, 0) + 1
                return None

            # The same event again (same subject, same kind) is not one more:
            # the first one was already delivered.
            if any(seen.fingerprint == event.fingerprint for seen in self._buckets[bucket_key]):
                return None

            self._buckets[bucket_key].append(event)
            
            # First event in bucket: pass through immediately so user gets fast alert
            if len(self._buckets[bucket_key]) == 1:
                return event
            
            # Subsequent events: buffer (will be flushed as summary)
            return None
    
    def flush_expired(self) -> List[NotificationEvent]:
        """Flush all buckets past their deadline. Returns summary events."""
        now = time.time()
        summaries = []
        
        with self._lock:
            expired_keys = [k for k, d in self._deadlines.items() if now >= d]
            
            for key in expired_keys:
                events = self._buckets.pop(key, [])
                del self._deadlines[key]
                
                if len(events) < 2:
                    continue  # Single event already sent on ingest, no summary needed
                
                rule_type = key.split(':')[0]
                rule = AGGREGATION_RULES.get(rule_type, {})
                min_count = rule.get('min_count', 2)
                
                # One more event, or fewer than make a burst of this kind, is
                # sent as itself: its own message says more than a summary.
                if len(events) == 2 or len(events) < min_count:
                    summaries.extend(events[1:])
                    continue
                
                summary = self._create_summary(events, rule)
                if summary:
                    summaries.append(summary)
        
        return summaries
    
    def _create_summary(self, events: List[NotificationEvent],
                        rule: dict) -> Optional[NotificationEvent]:
        """Create a single summary event from multiple events.
        
        Includes individual detail lines so the grouped message is
        self-contained and the user can see exactly what happened.
        """
        if not events:
            return None
        
        first = events[0]
        # Determine highest severity
        sev_order = {'INFO': 0, 'WARNING': 1, 'CRITICAL': 2}
        max_severity = max(events, key=lambda e: sev_order.get(e.severity, 0)).severity
        
        # Collect unique entity_ids
        entity_ids = list(set(e.entity_id for e in events if e.entity_id))
        entity_list = ', '.join(entity_ids[:10]) if entity_ids else 'multiple sources'
        if len(entity_ids) > 10:
            entity_list += f' (+{len(entity_ids) - 10} more)'
        
        # Calculate window
        window_secs = events[-1].ts_epoch - events[0].ts_epoch
        if window_secs < 120:
            window_str = f'{int(window_secs)}s'
        else:
            window_str = f'{int(window_secs / 60)}m'
        
        burst_type = rule.get('burst_type', 'burst_generic')
        
        # Build detail lines from individual events.
        # For each event we extract the most informative field to show
        # a concise one-line summary (e.g. "- service_fail: pvestatd").
        detail_lines = []
        for ev in events[1:]:  # Skip first (already sent individually)
            line = self._summarize_event(ev)
            if line:
                detail_lines.append(f"  - {line}")
        
        # Cap detail lines to avoid extremely long messages
        details = ''
        if detail_lines:
            if len(detail_lines) > 15:
                shown = detail_lines[:15]
                shown.append(f"  ... +{len(detail_lines) - 15} more")
                details = '\n'.join(shown)
            else:
                details = '\n'.join(detail_lines)
        
        # The first event in the bucket was already sent individually on
        # ingest (see line 547 — "fast alert" path). The burst summary
        # must therefore describe the *additional* events that arrived
        # after that initial alert, otherwise the user receives both a
        # "1 system problem" individual notification AND a "2 system
        # problems" burst summary that double-counts the first event.
        # `count` reports the additional count; `total_count` is exposed
        # for templates that want to show "N more (X total in window)".
        additional_count = max(len(events) - 1, 1)
        data = {
            'hostname': first.data.get('hostname') or _resolve_display_hostname(self._config),
            'count': str(additional_count),
            'total_count': str(len(events)),
            'window': window_str,
            'entity_list': entity_list,
            'event_type': first.event_type,
            'details': details,
        }
        
        return NotificationEvent(
            event_type=burst_type,
            severity=max_severity,
            data=data,
            source='aggregator',
            entity=first.entity,
            entity_id='burst',
        )
    
    @staticmethod
    def _summarize_event(event: NotificationEvent) -> str:
        """Extract a concise one-line summary from an event's data.

        The summary names what the event is about. The burst title already
        names the kind of event, so the line never repeats its internal type.
        """
        d = event.data
        etype = event.event_type

        # Service failures: show service name
        if etype in ('service_fail', 'service_fail_batch'):
            name = d.get('service_name', d.get('display_name', etype))
            output = str(d.get('output') or '').strip()
            return f"{name}: {output}"[:160] if output else name

        # OCI operations: the application and its container
        app_name = str(d.get('app_name') or '').strip()
        vmid = str(d.get('vmid') or '').strip()
        if app_name:
            return f"{app_name} (CT {vmid})" if vmid and app_name != f'CT {vmid}' else app_name

        # System problems and jobs: the meaningful lines of the reason,
        # without headings such as "VM/CT:" whose values follow on the
        # next lines. An empty reason falls through to the fields below.
        lines = [line.strip() for line in str(d.get('reason') or '').splitlines()]
        lines = [line for line in lines if line and not line.endswith(':')]
        if lines:
            return ' · '.join(lines[:3])[:120]

        # Auth / IP: show username or IP
        if d.get('username'):
            return str(d['username'])
        if d.get('ip'):
            return str(d['ip'])

        # VM/CT events: show vmid + name
        if vmid:
            name = d.get('vmname', '')
            return f"{name} ({vmid})" if name else vmid

        # Fallback: entity_id
        return event.entity_id or ''


# ─── AI rewrite timeout ────────────────────────────────────────────
# Hard cap on how long the AI rewrite can stall the dispatch thread.
# Ollama on slow CPUs can take 90-120 s per request; leaving the dispatch
# loop blocked that long delays every other event in the queue. We give up
# on the rewrite at AI_REWRITE_TIMEOUT_SECONDS and ship the non-AI version.
# Audit Tier 3.2 #2.
AI_REWRITE_TIMEOUT_SECONDS = 25
# A model on the user's own hardware (Ollama, or an OpenAI-compatible server
# at their own address) is much slower than a cloud API. A notification that
# arrives a little later but translated is worth more than one in English.
LOCAL_AI_REWRITE_TIMEOUT_SECONDS = 60


def _ai_rewrite_timeout(ai_config):
    provider = str((ai_config or {}).get('ai_provider') or '')
    base_url = str((ai_config or {}).get('ai_openai_base_url') or '').strip()
    if provider == 'ollama' or (provider == 'openai' and base_url and 'api.openai.com' not in base_url):
        return LOCAL_AI_REWRITE_TIMEOUT_SECONDS
    return AI_REWRITE_TIMEOUT_SECONDS

# A small dedicated pool so an in-flight AI call never starves the dispatch
# thread itself. One worker is enough — events serialize through the dispatch
# loop already.
_ai_rewrite_pool = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix='ai-rewrite'
)


def _format_with_ai_bounded(format_fn, *args, timeout=None, **kwargs):
    """Run an AI rewrite with a hard wall-clock timeout.

    Returns the rewriter's result on success, or `None` on timeout / exception.
    The caller then keeps the original (non-AI) title/body. The future itself
    is not cancelled — Python can't cancel an in-flight HTTP call cleanly —
    but its result is discarded and the dispatch thread proceeds.
    """
    if timeout is None:
        # Both rewriters take the AI configuration as their fourth argument.
        ai_config = args[3] if len(args) > 3 and isinstance(args[3], dict) else {}
        timeout = _ai_rewrite_timeout(ai_config)
    future = _ai_rewrite_pool.submit(format_fn, *args, **kwargs)
    try:
        return future.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        print(f"[NotificationManager] AI rewrite exceeded {timeout}s — falling back to template")
        return None
    except Exception as e:
        print(f"[NotificationManager] AI rewrite raised {type(e).__name__}: {e}")
        return None


# ─── Notification Manager ─────────────────────────────────────────

def _format_backup_with_ai_bounded(*args, **kwargs):
    result = _format_with_ai_bounded(format_backup_diagnostics_with_ai, *args, **kwargs)
    if result is not None:
        return result
    return format_backup_diagnostics_with_ai(*args, **kwargs, fallback_only=True)


def _process_cpu_sample(proc: Path, deadline: float) -> dict:
    """Read CPU ticks per process, never command lines, users or environment."""
    snapshot = {}
    for entry in proc.iterdir():
        if time.monotonic() > deadline:
            return {}  # Discard partial samples on very busy hosts.
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / 'stat').read_bytes()
            label, _, rest = raw.rpartition(b') ')
            name = label.split(b'(', 1)[1].decode('ascii')
            # Kernel threads use slashes (kworker/u48:1), Perl workers spaces (pvedaemon worke).
            if not re.fullmatch(r'[A-Za-z0-9 ._+:/-]{1,15}', name):
                continue
            fields = rest.split()
            # Fields 14 and 15 are user/system ticks, 22 identifies PID reuse.
            ticks = int(fields[11]) + int(fields[12])
            snapshot[(entry.name, int(fields[19]), name)] = ticks
        except (OSError, ValueError, IndexError):
            continue  # Exited, unreadable or malformed process.
    return snapshot


def _top_cpu_processes(proc: Path = Path('/proc')) -> str:
    """Sample once per alert, normalized to the whole host like the CPU panel."""
    try:
        deadline = time.monotonic() + 0.75
        before = _process_cpu_sample(proc, deadline)
        if not before:
            return ''
        start = time.monotonic()
        time.sleep(0.25)
        after = _process_cpu_sample(proc, deadline)
        elapsed = time.monotonic() - start
        capacity = elapsed * os.sysconf('SC_CLK_TCK') * (os.cpu_count() or 1)
        if capacity <= 0:
            return ''
        busy = [(ticks - before[key], key) for key, ticks in after.items()
                if key in before and ticks > before[key]]
        rows = []
        for delta, (pid, _, name) in sorted(busy, reverse=True)[:3]:
            share = min(100.0, 100 * delta / capacity)
            rows.append(f'{name} (PID {pid}) · {share:.1f}%')
        return '\n'.join(rows)
    except (OSError, ValueError):
        return ''  # Missing procfs must not prevent a high CPU warning.


class NotificationManager:
    """Central notification orchestrator.
    
    Manages channels, event watchers, deduplication, and dispatch.
    Can run in server mode (background threads) or CLI mode (one-shot).
    """
    
    def __init__(self):
        self._channels: Dict[str, Any] = {}  # channel_name -> channel_instance
        self._event_queue: Queue = Queue()
        self._running = False
        self._config: Dict[str, str] = {}
        self._enabled = False
        self._lock = threading.Lock()
        
        # Watchers
        self._journal_watcher: Optional[JournalWatcher] = None
        self._task_watcher: Optional[TaskWatcher] = None
        self._polling_collector: Optional[PollingCollector] = None
        self._dispatch_thread: Optional[threading.Thread] = None
        self._guest_lifecycle_callback = None
        
        # Webhook receiver (no thread, passive)
        self._hook_watcher: Optional[ProxmoxHookWatcher] = None
        
        # Cooldown tracking: {fingerprint: last_sent_timestamp}
        self._cooldowns: Dict[str, float] = {}
        self._delivery_claims: Dict[str, str] = {}
        self._delivery_claim_lock = threading.Lock()
        
        # Storm protection
        self._group_limiter = GroupRateLimiter()
        self._aggregator = BurstAggregator()
        self._aggregation_thread: Optional[threading.Thread] = None
        
        # Stats
        self._stats = {
            'started_at': None,
            'total_sent': 0,
            'total_errors': 0,
            'last_sent_at': None,
        }
    
    # ─── Configuration ──────────────────────────────────────────
    
    def _load_config(self):
        """Load notification settings from the shared SQLite database."""
        self._config = {}
        # Pairs of (full_key, plaintext) that were stored under the legacy ENC:
        # XOR scheme. We re-encrypt them in ENC2 and persist atomically below.
        # Audit Tier 4 #24.
        legacy_migrations = []
        try:
            if not DB_PATH.exists():
                return

            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            cursor = conn.cursor()
            cursor.execute(
                'SELECT setting_key, setting_value FROM user_settings WHERE setting_key LIKE ?',
                (f'{SETTINGS_PREFIX}%',)
            )
            for key, value in cursor.fetchall():
                # Strip prefix for internal use
                short_key = key[len(SETTINGS_PREFIX):]
                if short_key in SENSITIVE_KEYS and value:
                    if value.startswith(_LEGACY_ENC_PREFIX):
                        # Decrypt the legacy XOR value, queue a re-encrypt to ENC2
                        plaintext = decrypt_sensitive_value(value)
                        legacy_migrations.append((key, plaintext))
                        value = plaintext
                    elif value.startswith(_NEW_ENC_PREFIX):
                        value = decrypt_sensitive_value(value)
                self._config[short_key] = value

            # Persist any legacy → ENC2 upgrades from this load. Done in the
            # same connection so a partial migration can't leave half ENC, half
            # ENC2 — either all writes commit or we fall through to the next
            # load attempt.
            if legacy_migrations:
                now_iso = datetime.now().isoformat()
                migrated = 0
                for full_key, plaintext in legacy_migrations:
                    try:
                        new_value = encrypt_sensitive_value(plaintext)
                        cursor.execute(
                            'INSERT OR REPLACE INTO user_settings (setting_key, setting_value, updated_at) VALUES (?, ?, ?)',
                            (full_key, new_value, now_iso),
                        )
                        migrated += 1
                    except Exception as e:
                        print(f"[NotificationManager] Failed to migrate {full_key} to ENC2: {e}")
                conn.commit()
                if migrated:
                    print(f"[NotificationManager] Migrated {migrated} legacy ENC values to ENC2")
            conn.close()
        except Exception as e:
            print(f"[NotificationManager] Failed to load config: {e}")
        
        # Reconcile per-event toggles with current template defaults.
        # If a template's default_enabled was changed (e.g. state_change False),
        # but the DB has a stale 'true' from a previous default, fix it now.
        # Only override if the user hasn't explicitly set it (we track this with
        # a sentinel: if the value came from auto-save of defaults, it may be stale).
        for event_type, tmpl in TEMPLATES.items():
            key = f'event.{event_type}'
            if key in self._config:
                db_val = self._config[key] == 'true'
                tmpl_default = tmpl.get('default_enabled', True)
                # If template says disabled but DB says enabled, AND there's no
                # explicit user marker, enforce the template default.
                if not tmpl_default and db_val:
                    # Check if user explicitly enabled it (look for a marker)
                    marker = f'event_explicit.{event_type}'
                    if marker not in self._config:
                        self._config[key] = 'false'
        
        self._enabled = self._config.get('enabled', 'false') == 'true'
        self._rebuild_channels()
    
    def _save_setting(self, key: str, value: str):
        """Save a single notification setting to the database."""
        full_key = f'{SETTINGS_PREFIX}{key}'
        now = datetime.now().isoformat()
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            cursor = conn.cursor()
            cursor.execute('''
                INSERT OR REPLACE INTO user_settings (setting_key, setting_value, updated_at)
                VALUES (?, ?, ?)
            ''', (full_key, value, now))
            conn.commit()
            conn.close()
            self._config[key] = value
        except Exception as e:
            print(f"[NotificationManager] Failed to save setting {key}: {e}")

    def _active_ai_model(self, provider_name: str) -> str:
        """Return the model selected for the active provider.

        `ai_model` is the legacy global key. Newer settings persist
        provider-specific models as `ai_model_<provider>`, and those must win
        whenever present so custom endpoints keep their opaque aliases.
        """
        return (
            self._config.get(f'ai_model_{provider_name}', '')
            or self._config.get('ai_model', '')
        )

    def _notification_language(self) -> str:
        """Return a bundled runtime locale, with a safe English fallback.

        Older installations used the AI language for every notification.  Keep
        that value as a migration fallback only; notification text is now
        independent of whether AI enhancement is enabled.
        """
        selected = str(self._config.get('notification_language', '')).strip().lower()
        if selected in RUNTIME_NOTIFICATION_LANGUAGES:
            return selected
        legacy = str(self._config.get('ai_language', '')).strip().lower()
        if legacy in RUNTIME_NOTIFICATION_LANGUAGES:
            return legacy
        return 'en'

    def _build_ai_config(self) -> Dict[str, Any]:
        """Build the shared AI config passed to notification rewriters."""
        ai_provider = self._config.get('ai_provider', 'groq')
        ai_api_key = self._config.get(f'ai_api_key_{ai_provider}', '') or self._config.get('ai_api_key', '')
        return {
            'ai_enabled': self._config.get('ai_enabled', 'false'),
            'ai_provider': ai_provider,
            'ai_api_key': ai_api_key,
            'ai_model': self._active_ai_model(ai_provider),
            'ai_language': self._config.get('ai_language', 'en'),
            'ai_ollama_url': self._config.get('ai_ollama_url', ''),
            'ai_ollama_thinking_mode': self._config.get('ai_ollama_thinking_mode', 'auto'),
            # `ai_openai_base_url` was previously dropped from this dict and
            # the downstream `notification_templates.AIRewriter` read it from
            # the dict — meaning a user who configured LiteLLM / Azure as a
            # custom base_url passed the "Test AI" check (which DOES pass it)
            # but every real notification silently went to api.openai.com.
            # Privacy + UX deception bug. Audit Tier 3.2 #1.
            'ai_openai_base_url': self._config.get('ai_openai_base_url', ''),
            'ai_prompt_mode': self._config.get('ai_prompt_mode', 'default'),
            'ai_custom_prompt': self._config.get('ai_custom_prompt', ''),
            'ai_allow_suggestions': self._config.get('ai_allow_suggestions', 'false'),
        }
    
    def _telegram_category_topics(self) -> Dict[str, str]:
        """Return configured per-category Telegram topic IDs ({group: topic_id})."""
        topics: Dict[str, str] = {}
        for group_key in EVENT_GROUPS:
            if group_key == 'other':
                continue
            val = str(self._config.get(f'telegram.topic_id.{group_key}', '') or '').strip()
            if val:
                topics[group_key] = val
        return topics

    def _rebuild_channels(self):
        """Rebuild channel instances from current config.

        Builds the new dict in a local variable first, then atomically swaps
        `self._channels` under the lock. Without this, a dispatch thread that
        iterated `self._channels.items()` mid-rebuild could see a half-empty
        dict and silently drop notifications. Audit Tier 6 (Notification
        stack #6 — `_config`/`_channels` accedidos sin lock).
        """
        new_channels: Dict[str, Any] = {}

        for ch_type in CHANNEL_TYPES:
            enabled_key = f'{ch_type}.enabled'
            if self._config.get(enabled_key) != 'true':
                continue

            # Gather config keys for this channel
            ch_config: Dict[str, Any] = {}
            for config_key in CHANNEL_TYPES[ch_type]['config_keys']:
                full_key = f'{ch_type}.{config_key}'
                ch_config[config_key] = self._config.get(full_key, '')
            ch_config['rich_format'] = self._config.get(f'{ch_type}.rich_format', 'true')
            ch_config['rich_cards'] = self._config.get(f'{ch_type}.rich_cards', 'false')
            if ch_type == 'telegram':
                ch_config['category_topics'] = self._telegram_category_topics()

            channel = create_channel(ch_type, ch_config)
            if channel:
                valid, err = channel.validate_config()
                if valid:
                    new_channels[ch_type] = channel
                else:
                    print(f"[NotificationManager] Channel {ch_type} invalid: {err}")

        with self._lock:
            self._channels = new_channels
    
    def reload_config(self):
        """Reload config from DB without restarting."""
        with self._lock:
            self._load_config()
        return {'success': True, 'channels': list(self._channels.keys())}

    def set_guest_lifecycle_callback(self, callback) -> None:
        """Attach a consumer to the existing PVE task lifecycle watcher.

        Detection stays in TaskWatcher—the same source that emits VM/CT
        start/stop notifications. This setter only lets Flask invalidate and
        rebuild its guest caches when that already-detected event completes.
        """
        self._guest_lifecycle_callback = callback
        if self._task_watcher is not None:
            self._task_watcher._guest_lifecycle_callback = callback
    
    # ─── Server Mode (Background) ──────────────────────────────
    
    def start(self):
        """Start the notification service in server mode.

        Detection (the polling collector + watchers) ALWAYS runs because
        the managed_installs registry — NVIDIA, ProxMenux, Coral, OCI
        updates — drives the dashboard's "update available" UI even when
        notifications are off. Caught on .89 in June 2026: the user had
        disabled notifications back in May and the NVIDIA card was stuck
        on a stale "v580.159.03 available" because the polling collector
        was gated behind `self._enabled` here and never ran again.

        Notification *delivery* (channel setup, cooldown reset, PVE
        webhook, dispatch loop emitting events) stays conditional on
        `self._enabled` — the dispatch loop itself bails early when
        disabled, so events from the watchers queue up briefly and get
        dropped without ever being sent.

        Called by flask_server.py on startup.
        """
        if self._running:
            return

        self._load_config()
        self._load_cooldowns_from_db()

        self._running = True
        self._stats['started_at'] = datetime.now().isoformat()

        # ── Detection (always on) ────────────────────────────────
        # Even when notifications are disabled, these watchers and the
        # polling collector keep the managed_installs registry, the
        # error history, and the task state up to date.
        self._journal_watcher = JournalWatcher(self._event_queue)
        self._task_watcher = TaskWatcher(
            self._event_queue,
            guest_lifecycle_callback=self._guest_lifecycle_callback,
        )
        self._polling_collector = PollingCollector(self._event_queue)

        self._journal_watcher.start()
        self._task_watcher.start()
        self._polling_collector.start()

        # Dispatch loop runs unconditionally too; its internal
        # `if not self._enabled` guards drop events when disabled.
        # Without it the event queue would grow forever.
        self._dispatch_thread = threading.Thread(
            target=self._dispatch_loop, daemon=True, name='notification-dispatch'
        )
        self._dispatch_thread.start()

        if not self._enabled:
            print("[NotificationManager] Notifications disabled — detection on, delivery off.")
            return

        # ── Delivery setup (only when enabled) ────────────────────
        # Reset cooldowns for the curated event-type set so the user gets
        # a fresh status report (update_summary, …) after every Monitor
        # deploy/restart. The 24h anti-spam cooldown serves the steady-state
        # use case; the
        # explicit service restart is the signal that "I want to see the
        # current state, not yesterday's silence". High-frequency
        # sources (log_critical_*, disk errors, smart_*) keep their
        # cooldown across restarts to prevent inbox floods.
        self._reset_cooldowns_on_start()

        # Ensure PVE webhook is configured (repairs priv config if missing)
        try:
            from flask_notification_routes import setup_pve_webhook_core
            wh_result = setup_pve_webhook_core()
            if wh_result.get('configured'):
                print("[NotificationManager] PVE webhook configured OK.")
            elif wh_result.get('waiting'):
                # /etc/pve is not mounted yet: nothing is written until it is.
                print("[NotificationManager] PVE webhook: waiting for /etc/pve to be mounted.")
                threading.Thread(target=self._configure_pve_webhook_when_mounted, daemon=True,
                                 name='pve-webhook-setup').start()
            elif wh_result.get('error'):
                print(f"[NotificationManager] PVE webhook warning: {wh_result['error']}")
        except ImportError:
            pass  # flask_notification_routes not loaded yet (early startup)
        except Exception as e:
            print(f"[NotificationManager] PVE webhook setup error: {e}")

        print(f"[NotificationManager] Started with channels: {list(self._channels.keys())}")
    
    def stop(self):
        """Stop the notification service cleanly."""
        self._running = False
        
        if self._journal_watcher:
            self._journal_watcher.stop()
        if self._task_watcher:
            self._task_watcher.stop()
        if self._polling_collector:
            self._polling_collector.stop()
        
        print("[NotificationManager] Stopped.")
    
    def _dispatch_loop(self):
        """Main dispatch loop: reads queue -> filters -> formats -> sends -> records."""
        last_cleanup = time.monotonic()
        last_flush = time.monotonic()
        last_digest_check = time.monotonic()
        cleanup_interval = 3600  # Cleanup cooldowns every hour
        flush_interval = 5       # Flush aggregation buckets every 5s
        digest_check_interval = 60  # Re-evaluate digest schedule every minute
        last_quiet_check = 0.0
        quiet_check_interval = 60   # Re-evaluate per-channel quiet window every minute

        while self._running:
            try:
                event = self._event_queue.get(timeout=2)
            except Empty:
                # Periodic maintenance during idle
                now_mono = time.monotonic()
                if now_mono - last_cleanup > cleanup_interval:
                    self._cleanup_old_cooldowns()
                    last_cleanup = now_mono
                # Flush expired aggregation buckets
                if now_mono - last_flush > flush_interval:
                    self._flush_aggregation()
                    last_flush = now_mono
                if now_mono - last_digest_check > digest_check_interval:
                    self._maybe_flush_digests()
                    last_digest_check = now_mono
                # Quiet Hours close → flush buffered sub-CRITICAL events
                # as a single grouped summary. Has to run even when the
                # queue is idle, otherwise users who don't generate any
                # events post-window would never see their summary.
                if now_mono - last_quiet_check > quiet_check_interval:
                    self._maybe_flush_quiet_hours()
                    last_quiet_check = now_mono
                continue
            
            try:
                self._process_event(event)
            except Exception as e:
                print(f"[NotificationManager] Dispatch error: {e}")

            # Also flush aggregation after each event
            now_mono = time.monotonic()
            if now_mono - last_flush > flush_interval:
                self._flush_aggregation()
                last_flush = now_mono
            # Re-check digest schedule after each event too. The idle-only
            # check above misses the daily flush window when the queue stays
            # busy through the digest_time minute (rare but real: a burst of
            # journal events arriving at the same minute as the target). The
            # 23h guard inside _maybe_flush_digests keeps it idempotent.
            if now_mono - last_digest_check > digest_check_interval:
                self._maybe_flush_digests()
                last_digest_check = now_mono
            if now_mono - last_quiet_check > quiet_check_interval:
                self._maybe_flush_quiet_hours()
                last_quiet_check = now_mono
    
    def _flush_aggregation(self):
        """Flush expired aggregation buckets and dispatch summaries."""
        try:
            summaries = self._aggregator.flush_expired()
            for summary_event in summaries:
                # Burst summaries bypass aggregator but still pass cooldown + rate limit
                self._process_event_direct(summary_event)
        except Exception as e:
            print(f"[NotificationManager] Aggregation flush error: {e}")
    
    def _process_event(self, event: NotificationEvent):
        """Process a single event: aggregate -> cooldown -> rate limit -> dispatch.
        
        Per-channel category/event filters are applied in _dispatch_to_channels().
        No global category/event filter exists -- each channel decides independently.
        """
        if isinstance(event, SnapshotBatch):
            # Already grouped by the collector. Keep the actual identities
            # through cooldown and the per-channel storage / event switches.
            delivered = False
            try:
                if self._enabled and self.is_event_enabled(event.event_type):
                    delivered = bool(self._dispatch_event(event, snapshot_keys=event.keys))
            finally:
                event.delivered = delivered
            return
        if not self._enabled:
            return
        
        # Try aggregation (may buffer the event)
        result = self._aggregator.ingest(event)
        if result is None:
            return  # Buffered, will be flushed as summary later
        event = result  # Use original event (first in burst passes through)
        
        # From here, proceed with dispatch (shared with _process_event_direct)
        self._dispatch_event(event)
    
    def _process_event_direct(self, event: NotificationEvent):
        """Process a burst summary event. Bypasses aggregator but applies cooldown + rate limit."""
        if not self._enabled:
            return
        
        self._dispatch_event(event)
    
    def _dispatch_event(self, event: NotificationEvent, *, snapshot_keys=()):
        """Shared dispatch pipeline: cooldown -> rate limit -> render -> send."""
        # Every route, including the direct shutdown/reboot notice, stops here
        # when the user has turned notifications off.
        if not self._enabled:
            return
        # Event sources may supply the local kernel hostname themselves.
        # Normalize it here so every delivery path honours the configured
        # notification display name, including newly added event producers.
        event.data['hostname'] = resolve_notification_hostname(
            event.data.get('hostname'), self._config,
        )

        # Suppress VM/CT start/stop during active backups (second layer of defense).
        # The primary filter is in TaskWatcher, but timing gaps can let events
        # slip through. This catch-all filter checks at dispatch time.
        # Exception: CRITICAL and WARNING events should always be notified.
        _BACKUP_NOISE_TYPES = {'vm_start', 'vm_stop', 'vm_shutdown', 'vm_restart',
                                'ct_start', 'ct_stop', 'ct_shutdown', 'ct_restart'}
        if event.event_type in _BACKUP_NOISE_TYPES and event.severity not in ('CRITICAL', 'WARNING'):
            if self._is_backup_running():
                return
        
        # The stop, the backup and the start of a container the OCI manager is
        # updating or recreating are steps of that operation, which reports
        # its own result when it ends.
        try:
            import oci_operations
            if oci_operations.quiet(event):
                return
        except Exception:
            pass

        # Check storage exclusions for storage-related events.
        # If the storage is excluded from notifications, suppress the event entirely.
        # A remote mount of an excluded storage is silenced the same way, and
        # so is the recovery of any of these alerts.
        _STORAGE_EVENTS = {'storage_unavailable', 'storage_low_space', 'storage_warning', 'storage_error',
                           'pve_storage_full', 'mount_stale', 'mount_readonly'}
        alert_type = (event.data.get('alert_event_type') if event.event_type == 'error_resolved'
                      else event.event_type)
        if alert_type in _STORAGE_EVENTS:
            storage_name = event.data.get('storage_name') or event.data.get('name')
            if not storage_name and event.data.get('mount_target'):
                try:
                    import mount_monitor
                    storage_name = mount_monitor.storage_for_mount(
                        event.data.get('mount_target', ''), event.data.get('mount_source', ''))
                except Exception:
                    storage_name = None
            if storage_name:
                try:
                    from health_persistence import health_persistence
                    if health_persistence.is_storage_excluded(storage_name, 'notifications'):
                        return  # Storage is excluded from notifications, skip silently
                except Exception:
                    pass  # Continue if check fails
        
        unthrottled = event.event_type in UNTHROTTLED_EVENTS
        claim_token = None if unthrottled else self._claim_delivery(event)
        if claim_token is None and not unthrottled:
            return
        delivered = False
        try:
            template = TEMPLATES.get(event.event_type, {})
            group = template.get('group', 'other')
            # A UPS event must not consume the budget of another one, nor the
            # services budget needed for the node shutdown notice.
            own_budget = event.event_type in _UPS_EVENTS or event.event_type == 'oom_kill'
            rate_group = event.event_type if own_budget else group
            if not unthrottled and not self._group_limiter.allow(rate_group):
                return

            severity = event.severity
            event.data['severity'] = severity
            notification_language = self._notification_language()
            rendered = render_template(
                event.event_type, event.data, language=notification_language,
            )

            enriched_data = dict(event.data)
            enriched_data['_notification_language'] = notification_language
            enriched_data['_rendered_fields'] = rendered.get('fields', [])
            enriched_data['_body_html'] = rendered.get('body_html', '')
            enriched_data['_event_type'] = event.event_type
            enriched_data['_group'] = TEMPLATES.get(event.event_type, {}).get('group', 'other')
            if rendered.get('backup_analysis'):
                enriched_data['_backup_analysis'] = rendered['backup_analysis']

            if '_journal_context' in event.data:
                enriched_data['_journal_context'] = event.data['_journal_context']

            delivered = self._dispatch_to_channels(
                rendered['title'], rendered['body'], severity,
                event.event_type, enriched_data, event.source
            )
        finally:
            if claim_token is not None:
                self._finish_delivery_claim(
                    event.fingerprint, claim_token, delivered=delivered,
                    snapshot_keys=snapshot_keys,
                )
        return delivered
    
    def _filter_event(self, event_type: str, data: Optional[Dict] = None) -> tuple:
        """The event type and category whose switches decide a delivery.

        A hidden burst summary stands for its originating event. A type with
        no template (scripts, API) uses the visible ``custom`` switch.
        """
        template = TEMPLATES.get(event_type)
        if template is None or event_type == 'other':
            return 'custom', TEMPLATES['custom']['group']
        if template.get('hidden', False):
            source_event_type = str((data or {}).get('event_type', '') or '')
            if source_event_type in TEMPLATES:
                return source_event_type, TEMPLATES[source_event_type].get('group', 'other')
        return event_type, template.get('group', 'other')

    def _channel_allows(self, ch_name: str, event_type: str,
                        data: Optional[Dict] = None, group: Optional[str] = None) -> bool:
        """Whether this channel's category and event switches accept the event.

        A recovery reaches only the channels that accept the original alert.
        """
        filter_event_type, event_group = self._filter_event(event_type, data)
        for category in {event_group, group or event_group}:
            if self._config.get(f'{ch_name}.events.{category}', 'true') == 'false':
                return False
        default = 'true' if TEMPLATES.get(filter_event_type, {}).get('default_enabled', True) else 'false'
        enabled = self._config.get(f'{ch_name}.event.{filter_event_type}', default)
        if enabled == 'false' or (filter_event_type == 'guest_audit_weekly' and enabled != 'true'):
            return False
        alert_event_type = str((data or {}).get('alert_event_type', '') or '')
        if event_type == 'error_resolved' and alert_event_type in TEMPLATES and alert_event_type != event_type:
            return self._channel_allows(ch_name, alert_event_type)
        return True

    def _health_degraded_for_channel(self, ch_name: str, data: Dict):
        """The categories of a health degradation that this channel accepts.

        Returns False when none remain, None when all of them do, and the
        rendered title, body, severity and their filtered data otherwise.
        """
        payload = data.get('health_degraded')
        categories = payload.get('categories') if isinstance(payload, dict) else None
        if not isinstance(categories, list) or not categories:
            return None
        kept = []
        for item in categories:
            if not isinstance(item, dict):
                continue
            linked = health_linked_event(str(item.get('cat_key') or item.get('key') or ''),
                                         str(item.get('reason') or ''))
            if not linked or self._channel_allows(ch_name, linked):
                kept.append(item)
        if not kept:
            return False
        if len(kept) == len(categories):
            return None
        rank = {'INFO': 0, 'WARNING': 1, 'CRITICAL': 2}
        severity = max((str(item.get('status') or 'WARNING') for item in kept),
                       key=lambda value: rank.get(value, 1))
        narrowed = dict(data, health_degraded=dict(payload, categories=kept), severity=severity)
        narrowed.pop('title', None)
        rendered = render_template('health_degraded', narrowed,
                                   language=data.get('_notification_language') or self._notification_language())
        return rendered['title'], rendered['body'], severity, narrowed

    def _dispatch_to_channels(self, title: str, body: str, severity: str,
                               event_type: str, data: Dict, source: str) -> bool:
        """Send notification through configured channels, respecting per-channel filters.

        Each channel owns its own category/event preferences:
          - {channel}.events.{group}  = "true"/"false"  (category toggle, default "true")
          - {channel}.event.{type}    = "true"/"false"  (per-event toggle, default from template)
        No global fallback -- each channel decides independently what it receives.

        AI enhancement is applied per-channel with configurable detail level:
          - {channel}.ai_detail_level = "brief" | "standard" | "detailed"

        Returns True iff at least one channel actually delivered (success). The
        caller uses this to decide whether to stamp the cooldown — see audit
        Tier 6 (cooldown order interacts with per-channel toggles).
        """
        delivered = False
        with self._lock:
            channels = dict(self._channels)

        # Only the current dispatch can supply this email-only detail.
        if '_cpu_sample' in data:
            data = dict(data)
            data.pop('_cpu_sample')

        _, event_group = self._filter_event(event_type, data)

        # Build AI config once (shared across channels, detail_level varies)
        ai_config = self._build_ai_config()
        
        # Get journal context if available (will be enriched per-channel based on detail_level)
        raw_journal_context = data.get('_journal_context', '')
        # Persist a presentation token in the existing title column: buffers
        # otherwise discard outcome metadata before composition. Old rows
        # without a token remain neutral; routing and schema are unchanged.
        buffer_title = title
        if event_type in ('backup_complete', 'backup_fail'):
            buffer_title, _ = enrich_with_emojis(event_type, title, '', data)
        
        base_title, base_body, base_severity = title, body, severity
        cpu_processes = None
        for ch_name, channel in channels.items():
            title, body, severity = base_title, base_body, base_severity
            if not self._channel_allows(ch_name, event_type, data):
                continue
            context_data = data
            if event_type == 'health_degraded':
                narrowed = self._health_degraded_for_channel(ch_name, data)
                if narrowed is False:
                    continue
                if narrowed:
                    title, body, severity, context_data = narrowed
            channel_buffer_title = buffer_title if title == base_title else title

            # ── Per-channel quiet hours ──
            # The user marks a window (e.g. 22:00 → 06:00) during which only
            # CRITICAL events reach this channel. Sub-CRITICAL events are
            # **buffered** to `quiet_pending` and flushed as a SINGLE grouped
            # summary when the window closes — so the user doesn't get
            # paged at 3 AM but also doesn't lose 8h of activity overnight.
            # CRITICAL always wins. The window is configured per-channel.
            # See _in_quiet_hours() for boundary semantics.
            # `_dispatch_to_channels` does NOT receive the NotificationEvent
            # object — only the rendered primitives. Using `event.X` here
            # raised `NameError` for every event passing through, silenced
            # by the dispatch loop's broad except → no notifications EVER
            # delivered after Quiet Hours + Daily Digest were merged.
            if severity != 'CRITICAL' and self._in_quiet_hours(ch_name):
                buffered = self._buffer_quiet_event(ch_name, event_type, event_group,
                                                    severity, channel_buffer_title, body)
                if buffered and event_type in ('guest_snapshot_old', 'guest_audit_weekly'):
                    # Durable handoff. Do not enqueue it again every quiet minute.
                    delivered = True
                continue

            # ── Per-channel daily digest ──
            # If the user has digest mode on for this channel, generic INFO
            # events (backup_complete, update_summary, …) are buffered to a
            # SQLite table instead of firing immediately. A single grouped
            # summary is sent once a day at the configured time. CRITICAL
            # and WARNING never wait — they always pass through. Events
            # the user explicitly wants to see live (vm_start, etc.) are
            # excluded from the digest by `_DIGEST_EXEMPT_EVENTS`.
            if self._should_buffer_for_digest(ch_name, severity, event_type):
                self._buffer_digest_event(ch_name, event_type, event_group,
                                          severity, channel_buffer_title, body)
                continue

            # Only sample alerts that will be sent, once across all channels.
            if cpu_processes is None and source == 'health' and event_type == 'cpu_high':
                cpu_processes = _top_cpu_processes()
            
            try:
                ch_title, ch_body = title, body
                
                # ── Per-channel settings ──
                # Email defaults to 'detailed' (technical report), others to 'standard'
                detail_level_key = f'{ch_name}.ai_detail_level'
                default_detail = 'detailed' if ch_name == 'email' else 'standard'
                detail_level = self._config.get(detail_level_key, default_detail)
                
                # Rich format (emojis) is a user preference per channel
                rich_key = f'{ch_name}.rich_format'
                use_rich_format = self._config.get(rich_key, 'false') == 'true'
                rich_cards_key = f'{ch_name}.rich_cards'
                use_rich_cards = self._config.get(rich_cards_key, 'false') == 'true'
                
                # ── Per-channel AI enhancement ──
                # Apply AI with channel-specific detail level and emoji setting
                # If AI is enabled AND rich_format is on, AI will include emojis directly
                # Pass channel_type so AI knows whether to append original (email only)
                channel_ai_config = {**ai_config, 'channel_type': ch_name}
                # Availability notices are factual inventories, not advice.
                # Even when the user enables experimental AI suggestions for
                # diagnostic alerts, update announcements must only translate
                # and format the versions/actions already supplied by the
                # deterministic template.
                if event_type in _AI_NO_SUGGESTION_EVENTS:
                    channel_ai_config['ai_allow_suggestions'] = False

                # Isolate the AI/enrich block in its own try so a failure
                # here (raised from enrich_context_for_ai or any other
                # helper not protected by _format_with_ai_bounded) does NOT
                # abort the channel.send() below — the user still gets the
                # raw template-formatted notification. Audit Tier 6 —
                # `_dispatch_to_channels`: AI failure dropped the notification.
                try:
                    # Keep backup inventories deterministic. Suggestions may
                    # explain their diagnostic section without rewriting rows.
                    ai_result = None
                    if _should_bypass_ai(event_type):
                        ai_result = _format_backup_with_ai_bounded(
                            ch_title, ch_body, severity, channel_ai_config,
                            event_type=event_type, data=data,
                            detail_level=detail_level, use_emojis=use_rich_format,
                        )
                    else:
                        enriched_context = enrich_context_for_ai(
                            title=ch_title,
                            body=ch_body,
                            event_type=event_type,
                            data=context_data,
                            journal_context=raw_journal_context,
                            detail_level=detail_level
                        )

                        # Wrap the AI rewrite with a hard timeout so a slow Ollama
                        # call (90-120 s on slow CPUs) doesn't stall the dispatch
                        # thread and delay every other queued event. On timeout we
                        # ship the non-AI title/body — the user still gets the
                        # notification, just without LLM polish. Audit Tier 3.2 #2.
                        ai_result = _format_with_ai_bounded(
                            format_with_ai_full,
                            ch_title, ch_body, severity, channel_ai_config,
                            detail_level=detail_level,
                            journal_context=enriched_context,
                            use_emojis=use_rich_format,
                        )
                    if ai_result is not None:
                        ch_title = ai_result.get('title', ch_title)
                        ch_body = ai_result.get('body', ch_body)
                except Exception as ai_err:
                    print(f"[NotificationManager] AI enrich/rewrite failed for {ch_name}: "
                          f"{type(ai_err).__name__}: {ai_err} — sending template")
                
                # Fallback emoji enrichment only if AI is disabled but rich_format is on
                # (If AI processed the message with emojis, this is skipped)
                ai_enabled_str = ai_config.get('ai_enabled', 'false')
                ai_enabled = ai_enabled_str == 'true' if isinstance(ai_enabled_str, str) else bool(ai_enabled_str)
                
                if use_rich_format and not ai_enabled:
                    ch_title, ch_body = enrich_with_emojis(
                        event_type, ch_title, ch_body, data
                    )
                
                ch_data = dict(data) if data else {}
                # Append after enrichment to keep process names out of AI requests.
                if cpu_processes:
                    label = runtime_message('topProcessesCpu', self._notification_language()) or 'CPU'
                    sample = f'{label}\n{cpu_processes}'
                    ch_body += f'\n\n{sample}'
                    if ch_name == 'email':
                        ch_data['_cpu_sample'] = sample

                ch_data['_topic_group'] = event_group
                ch_data['_use_rich_format'] = use_rich_format
                ch_data['_use_rich_cards'] = use_rich_cards
                result = channel.send(ch_title, ch_body, severity, ch_data)
                self._record_history(
                    event_type, ch_name, ch_title, ch_body, severity,
                    result.get('success', False),
                    result.get('error', ''),
                    source
                )
                
                if result.get('success'):
                    self._stats['total_sent'] += 1
                    self._stats['last_sent_at'] = datetime.now().isoformat()
                    delivered = True
                else:
                    self._stats['total_errors'] += 1
                    print(f"[NotificationManager] Send failed ({ch_name}): {result.get('error')}")

            except Exception as e:
                self._stats['total_errors'] += 1
                self._record_history(
                    event_type, ch_name, title, body, severity,
                    False, str(e), source
                )

        return delivered

    # ─── Cooldown / Dedup ───────────────────────────────────────
    
    def _is_backup_running(self) -> bool:
        """Quick check if any vzdump process is currently active.
        
        Reads /var/log/pve/tasks/active and also checks for vzdump processes.
        """
        import os
        # Method 1: Check active tasks file
        try:
            with open('/var/log/pve/tasks/active', 'r') as f:
                for line in f:
                    if ':vzdump:' in line:
                        parts = line.strip().split(':')
                        if len(parts) >= 3:
                            try:
                                # PID in UPID is HEXADECIMAL
                                pid = int(parts[2], 16)
                                os.kill(pid, 0)
                                return True
                            except (ValueError, ProcessLookupError, PermissionError):
                                pass
        except (OSError, IOError):
            pass
        
        # Method 2: Check for running vzdump processes directly
        import subprocess
        try:
            result = subprocess.run(
                ['pgrep', '-x', 'vzdump'],
                capture_output=True, timeout=2
            )
            if result.returncode == 0:
                return True
        except Exception:
            pass
        
        return False
    
    def _in_quiet_hours(self, ch_name: str) -> bool:
        """True if the channel's quiet-hours window is active right now.

        Settings keys (per channel, all strings in user_settings):
            <ch>.quiet_enabled  — "true" / "false"  (default: "false")
            <ch>.quiet_start    — "HH:MM"           (default: "22:00")
            <ch>.quiet_end      — "HH:MM"           (default: "06:00")

        The window is half-open [start, end) and may cross midnight
        (start > end means "from tonight to tomorrow morning"). If start
        equals end the window is treated as disabled — that's the only
        way to express "no quiet hours" without a separate boolean. The
        wall-clock comparison uses the host's local time (datetime.now())
        so a user setting "22:00–06:00" gets exactly that in their own
        timezone, regardless of the Monitor's container TZ.
        """
        if self._config.get(f'{ch_name}.quiet_enabled', 'false') != 'true':
            return False
        try:
            start_s = self._config.get(f'{ch_name}.quiet_start', '22:00')
            end_s = self._config.get(f'{ch_name}.quiet_end', '06:00')
            sh, sm = (int(x) for x in start_s.split(':', 1))
            eh, em = (int(x) for x in end_s.split(':', 1))
        except (ValueError, AttributeError):
            return False
        if (sh, sm) == (eh, em):
            return False
        now = datetime.now()
        cur = now.hour * 60 + now.minute
        start = sh * 60 + sm
        end = eh * 60 + em
        if start < end:
            return start <= cur < end
        return cur >= start or cur < end

    # Events that should NEVER be buffered into a digest — they are
    # short-cooldown action / state events the user explicitly opted in
    # to see live. Folding them into a daily digest would defeat that
    # opt-in. Mirrors the same lists from _passes_cooldown.
    _DIGEST_EXEMPT_EVENTS = frozenset({
        'guest_audit_weekly',
        'backup_complete', 'backup_fail', 'backup_start',
        'host_backup_complete', 'host_backup_fail', 'host_backup_start',
        'replication_complete', 'replication_fail',
        'vm_start', 'vm_stop', 'vm_shutdown', 'vm_restart',
        'ct_start', 'ct_stop', 'ct_shutdown', 'ct_restart',
        'vm_fail', 'ct_fail',
        'system_shutdown', 'system_reboot', 'ups_online', 'battery_restored',
    })
    # A task completion can be observed twice through adjacent collectors.
    # Keep the daily digest useful by coalescing only byte-for-byte identical
    # buffered INFO entries that arrive close together.
    _DIGEST_DUPLICATE_WINDOW = 300  # seconds

    def _should_buffer_for_digest(self, ch_name: str, severity: str,
                                  event_type: str) -> bool:
        """Decide if this event should go to the channel's digest buffer
        instead of firing immediately. Only applies to generic INFO
        events; CRITICAL and WARNING always pass through.

        Takes primitives (severity, event_type) rather than a
        NotificationEvent — the caller in `_dispatch_to_channels` only
        has the rendered fields, not the event object.
        """
        if severity != 'INFO':
            return False
        if event_type in self._DIGEST_EXEMPT_EVENTS:
            return False
        if self._config.get(f'{ch_name}.digest_enabled', 'false') != 'true':
            return False
        return True

    def _buffer_digest_event(self, ch_name: str, event_type: str,
                             event_group: str, severity: str,
                             title: str, body: str) -> None:
        """Append an event to the channel's digest buffer in SQLite.

        Primitives only — same reason as `_should_buffer_for_digest`.
        """
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            # Adjacent collectors can observe one completed LXC update with
            # different transport details (for example source or duration).
            # The rendered title already identifies its LXC and result, so
            # coalesce that narrowly. Other event types retain the stricter
            # title-and-body comparison so distinct updates stay visible.
            now = int(time.time())
            if event_type == 'lxc_update_applied':
                duplicate = conn.execute(
                    'SELECT 1 FROM digest_pending '
                    'WHERE channel = ? AND event_type = ? AND event_group = ? '
                    'AND severity = ? AND title = ? AND ts >= ? LIMIT 1',
                    (
                        ch_name, event_type, event_group, severity, title,
                        now - self._DIGEST_DUPLICATE_WINDOW,
                    ),
                ).fetchone()
            else:
                duplicate = conn.execute(
                    'SELECT 1 FROM digest_pending '
                    'WHERE channel = ? AND event_type = ? AND event_group = ? '
                    'AND severity = ? AND title = ? AND body = ? AND ts >= ? '
                    'LIMIT 1',
                    (
                        ch_name, event_type, event_group, severity, title, body,
                        now - self._DIGEST_DUPLICATE_WINDOW,
                    ),
                ).fetchone()
            if duplicate:
                conn.close()
                return
            conn.execute(
                'INSERT INTO digest_pending '
                '(channel, event_type, event_group, severity, ts, title, body) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                (ch_name, event_type, event_group, severity,
                 now, title, body),
            )
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[NotificationManager] digest buffer write failed: {e}")

    def _maybe_weekly_guest_audit(self, now: datetime) -> None:
        """Monday 09:00 local, with the same short grace window as daily digests."""
        key = 'guest_audit_weekly'
        if not self._enabled or now.weekday() != 0 or now.hour != 9 or now.minute >= 5:
            return
        if not any(self._channel_allows(ch, key) for ch in list(self._channels)):
            return
        # The week identifies the delivery even if Monitor restarts mid-window.
        end = now.replace(hour=0, minute=0, second=0, microsecond=0)
        event = NotificationEvent(key, source='polling', entity_id=end.date().isoformat())
        if not self._passes_cooldown(event):
            return
        from audit_checks import weekly_guest_changes
        # Calendar boundaries, including weeks with a daylight-saving transition.
        counts = weekly_guest_changes(*(int((end - timedelta(days=d)).timestamp()) for d in (14, 7, 0)))
        if counts:
            event.data.update(counts)
            self._dispatch_event(event)

    def _maybe_flush_digests(self) -> None:
        """Per-channel: if the local clock has reached the configured
        digest_time and we haven't flushed in the last 23h, send a
        grouped summary of the buffered INFO events and clear the rows.
        Idempotent — safe to call every minute from the dispatch loop.
        """
        now = datetime.now()
        try:
            self._maybe_weekly_guest_audit(now)
        except Exception as exc:
            # Do not expose report contents or block the daily flush.
            print(f"[NotificationManager] Weekly guest audit unavailable ({type(exc).__name__})")
        cur_minute = now.hour * 60 + now.minute
        for ch_name, channel in list(self._channels.items()):
            if self._config.get(f'{ch_name}.digest_enabled', 'false') != 'true':
                continue
            time_str = self._config.get(f'{ch_name}.digest_time', '09:00')
            try:
                dh, dm = (int(x) for x in time_str.split(':', 1))
            except (ValueError, AttributeError):
                continue
            target = dh * 60 + dm
            # Fire when we're at the target minute *or* up to 5 min after,
            # so a brief skip in the loop (busy dispatch) doesn't lose the
            # day's digest. The last_at guard makes this idempotent.
            if not (target <= cur_minute < target + 5):
                continue
            last_iso = self._config.get(f'{ch_name}.digest_last_at', '')
            if last_iso:
                try:
                    last_dt = datetime.fromisoformat(last_iso)
                    if (now - last_dt).total_seconds() < 23 * 3600:
                        continue  # Already sent today
                except ValueError:
                    pass
            try:
                self._flush_digest_for_channel(ch_name, channel, now)
            except Exception as e:
                print(f"[NotificationManager] digest flush failed for "
                      f"{ch_name}: {e}")

    def _flush_digest_for_channel(self, ch_name: str, channel: Any,
                                  now: datetime) -> None:
        """Read pending rows for the channel, render a grouped summary,
        send it, and delete the buffer entries on success.

        Every path through here records a `digest` entry in the
        notification history (success or fail, empty buffer or not) and
        bumps `_stats['total_sent']` / `total_errors` accordingly — the
        rest of the notification system does this in
        `_dispatch_to_channels`, and skipping it here was the reason the
        operator's `/api/notifications/history` and `total_sent` counter
        showed zero digest entries even when the schedule was firing
        (issue #233).
        """
        host = _resolve_display_hostname(self._config)
        language = self._notification_language()
        summary_title = runtime_message(
            'digest.title', language, hostname=host,
            timestamp=now.strftime('%Y-%m-%d %H:%M'),
        )
        rich_format = self._config.get(f'{ch_name}.rich_format', 'false') == 'true'
        if rich_format:
            summary_title = f'📋 {summary_title}'

        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            cursor = conn.cursor()
            cursor.execute(
                'SELECT id, event_type, event_group, ts, title, body '
                'FROM digest_pending WHERE channel = ? ORDER BY ts ASC',
                (ch_name,),
            )
            rows = cursor.fetchall()
            conn.close()
        except Exception as e:
            print(f"[NotificationManager] digest read failed for {ch_name}: {e}")
            self._record_history(
                'digest', ch_name, summary_title,
                runtime_message('digest.readFailed', language, error=e), 'INFO',
                False, str(e), 'digest_scheduler',
            )
            self._stats['total_errors'] += 1
            return

        rows = self._drop_unwanted_rows('digest_pending', ch_name, rows)

        # Mark `last_at` even if there's nothing to send — otherwise an
        # empty buffer keeps re-triggering the 5-minute window for hours.
        self._save_setting(f'{ch_name}.digest_last_at', now.isoformat())

        if not rows:
            # Empty digest: don't ping the channel (no point in sending
            # "nothing to report"), but DO log the run in history so the
            # operator can see the schedule fired. Without this the digest
            # looked dead silent when in fact it was working — there was
            # just nothing INFO non-exempt to summarize.
            self._record_history(
                'digest', ch_name, summary_title,
                runtime_message('digest.empty', language),
                'INFO', True, '', 'digest_scheduler',
            )
            return

        summary_body = self._compose_digest_body(rows, use_icons=rich_format)

        rich_cards_key = f'{ch_name}.rich_cards'
        use_rich_cards = self._config.get(rich_cards_key, 'false') == 'true'

        result: dict = {'success': False, 'error': ''}
        try:
            result = channel.send(summary_title, summary_body, severity='INFO',
                                  data={'_digest': True, '_count': len(rows), '_rows': rows,
                                        '_notification_language': language,
                                        '_use_rich_format': rich_format,
                                        '_use_rich_cards': use_rich_cards}) or result
        except Exception as e:
            print(f"[NotificationManager] digest send failed for "
                  f"{ch_name}: {e}")
            result = {'success': False, 'error': str(e)}

        if result.get('success'):
            self._stats['total_sent'] += 1
            self._stats['last_sent_at'] = datetime.now().isoformat()
        else:
            self._stats['total_errors'] += 1
        self._record_history(
            'digest', ch_name, summary_title, summary_body, 'INFO',
            result.get('success', False), result.get('error', '') or '',
            'digest_scheduler',
        )

        # Delete only after a successful send so a transient failure
        # doesn't lose the day's data. The pre-fix version deleted
        # unconditionally as long as `channel.send` didn't raise — a
        # silent `{'success': False}` would still wipe the buffer.
        if not result.get('success'):
            return
        try:
            ids = [r[0] for r in rows]
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            placeholders = ','.join('?' * len(ids))
            conn.execute(
                f'DELETE FROM digest_pending WHERE id IN ({placeholders})',
                ids,
            )
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[NotificationManager] digest cleanup failed for "
                  f"{ch_name}: {e}")

    def _drop_unwanted_rows(self, table: str, ch_name: str, rows: list) -> list:
        """Buffered rows whose category or event this channel has turned off
        since they were stored are deleted instead of sent."""
        kept = [row for row in rows if self._channel_allows(ch_name, row[1], group=row[2])]
        dropped = [row[0] for row in rows if row not in kept]
        if dropped:
            try:
                conn = sqlite3.connect(str(DB_PATH), timeout=10)
                conn.execute('PRAGMA journal_mode=WAL')
                conn.execute(
                    f'DELETE FROM {table} WHERE id IN ({",".join("?" * len(dropped))})',
                    dropped,
                )
                conn.commit()
                conn.close()
            except Exception as e:
                print(f"[NotificationManager] {table} cleanup failed for {ch_name}: {e}")
        return kept

    def _compose_digest_body(self, rows: list, use_icons: bool = False,
                             quiet_release: bool = False) -> str:
        """Render a grouped summary body. rows is a list of
        (id, event_type, event_group, ts, title, body) tuples ordered
        by timestamp ASC.
        """
        from collections import OrderedDict
        groups: OrderedDict[str, list] = OrderedDict()
        for _id, ev_type, group, ts, title, body in rows:
            label = group or 'other'
            groups.setdefault(label, []).append((ts, ev_type, title, body))

        language = self._notification_language()
        # The quiet summary title already carries the total; the daily lead
        # incorrectly calls every buffered WARNING an INFO event.
        lines = [] if quiet_release else [runtime_message('digest.lead', language, count=len(rows))]
        for group, items in groups.items():
            group_label = runtime_message(f'digest.groups.{group}', language) or group.title()
            group_icon = CATEGORY_EMOJI.get(group, '') if use_icons else ''
            group_prefix = f'{group_icon} ' if group_icon else ''
            lines.append(f"{group_prefix}{group_label}: {len(items)}")
            # Keep restore warnings and snapshot inventories intact even
            # beyond the title preview limit of the daily INFO digest.
            inventories = ('system_restore_completed', 'guest_snapshot_old', 'guest_audit_weekly')
            visible_items = [item for index, item in enumerate(items)
                             if index < 8 or (quiet_release and item[1] in inventories)]
            for ts, ev_type, title, body in visible_items:
                hhmm = datetime.fromtimestamp(ts).strftime('%H:%M')
                backup_icon = ''
                if ev_type in ('backup_complete', 'backup_fail'):
                    for token in ('💾✅', '💾⚠️', '💾❌', '💾❔', '💾'):
                        if title.startswith(token + ' '):
                            backup_icon = token
                            title = title[len(token) + 1:]
                            break
                    backup_icon = backup_icon or ('💾❌' if ev_type == 'backup_fail' else '💾❔')
                short_title = title.split(': ', 1)[-1] if ': ' in title else title
                event_icon = (
                    backup_icon or EVENT_EMOJI.get(ev_type) or CATEGORY_EMOJI.get(group, '')
                ) if use_icons else ''
                event_prefix = f'{event_icon} ' if event_icon else ''
                lines.append(f"  • {event_prefix}{hhmm}  {short_title}")
                if quiet_release and ev_type in inventories and body:
                    lines.extend('    ' + line.strip() for line in body.splitlines() if line.strip())
            if len(items) > len(visible_items):
                lines.append(runtime_message('digest.more', language, count=len(items) - len(visible_items)))
            lines.append('')
        # The daily footer describes live warning delivery, which is not true
        # for warnings buffered during quiet hours. Do not repeat that claim.
        if not quiet_release:
            lines.append(runtime_message('digest.footer', language))
        return '\n'.join(lines).rstrip() + '\n'

    # ─── Quiet Hours buffer + flush ────────────────────────────
    # Reused infrastructure: `quiet_pending` table (created in
    # health_persistence) has the same shape as `digest_pending`, so
    # `_compose_digest_body` renders the summary unchanged. What
    # differs is the lifecycle — quiet_pending flushes when each
    # channel's window CLOSES, not at a fixed daily time. We track
    # that transition via `self._was_in_quiet_hours[ch_name]`.

    def _buffer_quiet_event(self, ch_name: str, event_type: str,
                            event_group: str, severity: str,
                            title: str, body: str) -> bool:
        """Append a sub-CRITICAL event to the channel's quiet-hours
        buffer in SQLite. Mirrors `_buffer_digest_event` — same shape,
        different table.
        """
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            conn.execute(
                'INSERT INTO quiet_pending '
                '(channel, event_type, event_group, severity, ts, title, body) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                (ch_name, event_type, event_group, severity,
                 int(time.time()), title, body),
            )
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            print(f"[NotificationManager] quiet_pending write failed: {e}")
            return False

    def _maybe_flush_quiet_hours(self) -> None:
        """Detect per-channel quiet-hours close (in→out transition) and
        emit one summary notification with everything buffered during
        the window. Called every ~60s from the dispatch loop.

        State held in-memory: `self._was_in_quiet_hours[ch_name]`. On
        first run after restart all channels start as "unknown" — we
        seed with the current window status WITHOUT firing a summary
        when the channel is currently IN its quiet window (a Monitor
        restart mid-window must not look like a "close" transition).

        Recovery seed: if the channel is currently OUT of the quiet
        window AND there are leftover rows in `quiet_pending`, those
        rows belong to a window that closed during a restart — they
        would otherwise stay buffered forever because the seed marks
        the channel as "out" without ever seeing the in→out edge.
        Flush them now so the user gets their overnight summary even
        when an update lands right as the window closes.
        """
        if not hasattr(self, '_was_in_quiet_hours'):
            self._was_in_quiet_hours = {}

        for ch_name, channel in list(self._channels.items()):
            currently_in = self._in_quiet_hours(ch_name)
            previously_in = self._was_in_quiet_hours.get(ch_name)
            self._was_in_quiet_hours[ch_name] = currently_in

            # Seed run (no prior state).
            if previously_in is None:
                # Recovery: leftover buffer from a window that closed
                # during a restart must still reach the user.
                if not currently_in and self._has_pending_quiet_rows(ch_name):
                    try:
                        self._flush_quiet_for_channel(ch_name, channel)
                    except Exception as e:
                        print(f"[NotificationManager] quiet recovery flush "
                              f"failed for {ch_name}: {e}")
                continue
            # Still in the window → just buffer.
            if currently_in:
                continue
            # Was in window, now out → close transition → flush.
            if previously_in and not currently_in:
                try:
                    self._flush_quiet_for_channel(ch_name, channel)
                except Exception as e:
                    print(f"[NotificationManager] quiet flush failed for "
                          f"{ch_name}: {e}")

    def _has_pending_quiet_rows(self, ch_name: str) -> bool:
        """Cheap existence check used by the recovery branch of
        `_maybe_flush_quiet_hours`. We don't reuse `_flush_*` for this
        because a no-op flush call would still open a connection and
        do the SELECT — a single COUNT keeps the seed pass O(1) per
        channel when nothing is pending."""
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            cursor = conn.cursor()
            cursor.execute(
                'SELECT 1 FROM quiet_pending WHERE channel = ? LIMIT 1',
                (ch_name,),
            )
            row = cursor.fetchone()
            conn.close()
            return row is not None
        except Exception as e:
            print(f"[NotificationManager] quiet pending probe failed for "
                  f"{ch_name}: {e}")
            return False

    def _flush_quiet_for_channel(self, ch_name: str, channel: Any) -> None:
        """Send a single grouped summary of everything buffered for
        `ch_name` during the just-closed quiet window, then drop the
        buffer rows. Reuses `_compose_digest_body` for rendering since
        the row shape is identical.
        """
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            cursor = conn.cursor()
            cursor.execute(
                'SELECT id, event_type, event_group, ts, title, body '
                'FROM quiet_pending WHERE channel = ? ORDER BY ts ASC',
                (ch_name,),
            )
            rows = cursor.fetchall()
            conn.close()
        except Exception as e:
            print(f"[NotificationManager] quiet read failed for {ch_name}: {e}")
            return

        rows = self._drop_unwanted_rows('quiet_pending', ch_name, rows)
        if not rows:
            return

        host = _resolve_display_hostname(self._config)
        language = self._notification_language()
        summary_title = runtime_message(
            'digest.quietTitle', language, hostname=host, count=len(rows),
        )
        use_icons = self._config.get(f'{ch_name}.rich_format', 'false') == 'true'
        quiet_details = any(row[1] in ('backup_complete', 'backup_fail', 'system_restore_completed',
                                      'guest_snapshot_old', 'guest_audit_weekly')
                            for row in rows)
        summary_body = self._compose_digest_body(rows, use_icons=use_icons, quiet_release=quiet_details)

        rich_cards_key = f'{ch_name}.rich_cards'
        use_rich_cards = self._config.get(rich_cards_key, 'false') == 'true'

        result: dict = {'success': False, 'error': ''}
        try:
            result = channel.send(
                summary_title, summary_body, severity='INFO',
                data={'_quiet_hours_summary': True, '_count': len(rows), '_rows': rows,
                      '_restore_summary': any(row[1] == 'system_restore_completed' for row in rows),
                      '_backup_summary': any(row[1] in ('backup_complete', 'backup_fail') for row in rows),
                      '_notification_language': language,
                      '_use_rich_format': use_icons,
                      '_use_rich_cards': use_rich_cards},
            ) or result
        except Exception as e:
            print(f"[NotificationManager] quiet send failed for "
                  f"{ch_name}: {e}")
            result = {'success': False, 'error': str(e)}

        if result.get('success'):
            self._stats['total_sent'] += 1
            self._stats['last_sent_at'] = datetime.now().isoformat()
        else:
            self._stats['total_errors'] += 1
        # Mirrors the digest path: the release is a real delivery, so it
        # belongs in the history and the counters the operator reads.
        self._record_history(
            'quiet_hours', ch_name, summary_title, summary_body, 'INFO',
            result.get('success', False), result.get('error', '') or '',
            'quiet_scheduler',
        )

        # Only drop the rows after a successful send so a transient
        # transport failure (Telegram timeout, SMTP outage) doesn't
        # lose the user's overnight context. A channel reporting failure
        # without raising counts as a failure here too — otherwise the
        # buffer is wiped for a summary the operator never received.
        if not result.get('success'):
            return

        try:
            ids = [r[0] for r in rows]
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            placeholders = ','.join('?' * len(ids))
            conn.execute(
                f'DELETE FROM quiet_pending WHERE id IN ({placeholders})',
                ids,
            )
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[NotificationManager] quiet cleanup failed for "
                  f"{ch_name}: {e}")

    def _cooldown_seconds(self, event: NotificationEvent) -> int:
        if event.event_type == 'guest_audit_weekly':
            return 86400  # one delivery per week-specific fingerprint, even with zero group cooldown
        # Determine cooldown period
        template = TEMPLATES.get(event.event_type, {})
        group = template.get('group', 'system')
        
        # Priority: per-type config > per-severity > default
        cooldown_key = f'cooldown.{event.event_type}'
        cooldown_str = self._config.get(cooldown_key)
        
        if cooldown_str is None:
            cooldown_key_group = f'cooldown.{group}'
            cooldown_str = self._config.get(cooldown_key_group)
        
        if cooldown_str is not None:
            cooldown = int(cooldown_str)
        else:
            cooldown = DEFAULT_COOLDOWNS.get(event.severity, 86400)

        # Health state-change events (CPU at 95%, memory full, temperature
        # critical, disk near capacity, ...) describe a SUSTAINED state, not
        # a one-shot bug. Sitting at 24h means the user gets one ping when
        # the threshold trips and then silence even if the condition lasts
        # for days; the 30min/1h cadence here keeps them reminded while the
        # condition persists, but coarse enough to not flood the channel.
        # The 24h default takes over for unique bug/error events
        # (system_problem, ...) that get nothing from being repeated.
        _HEALTH_CATEGORY_COOLDOWNS = {
            'disks': 86400, 'smart': 86400, 'zfs': 86400, 'updates': 86400,
            'storage': 3600, 'temperature': 3600, 'logs': 3600,
            'security': 3600, 'disk': 3600,
            'network': 1800, 'pve_services': 1800,
            'vms': 1800, 'cpu': 1800, 'memory': 1800,
        }
        if event.event_type == 'state_change' and event.source == 'health':
            cat = (event.data or {}).get('category', '')
            cat_cd = _HEALTH_CATEGORY_COOLDOWNS.get(cat)
            if cat_cd is not None and cooldown_str is None:
                cooldown = cat_cd

        # Backup, replication and OCI queue events: each execution is unique
        # and should always be delivered. A 10s cooldown prevents exact duplicates
        # (webhook + tasks) but allows repeated backup jobs to report.
        _ALWAYS_DELIVER = {'backup_complete', 'backup_fail', 'backup_start',
                           'host_backup_complete', 'host_backup_fail', 'host_backup_start',
                           'replication_complete', 'replication_fail',
                           'oci_queue_started', 'oci_queue_completed', 'oci_queue_failed'}
        if event.event_type in _ALWAYS_DELIVER and cooldown_str is None:
            cooldown = 10
        
        # VM/CT state changes are real user actions that should always be
        # delivered. Each start/stop/shutdown is a distinct event.  A 5s
        # cooldown prevents exact duplicates from concurrent watchers.
        _STATE_EVENTS = {
            'vm_start', 'vm_stop', 'vm_shutdown', 'vm_restart',
            'ct_start', 'ct_stop', 'ct_shutdown', 'ct_restart',
            'vm_fail', 'ct_fail',
        }
        if event.event_type in _STATE_EVENTS and cooldown_str is None:
            cooldown = 5
        
        # JournalWatcher already suppresses duplicate NUT notices. Let a
        # power transition through even if another just occurred. A lost
        # connection or a worn battery is a lasting state, not a transition.
        if event.event_type in _UPS_EVENTS and cooldown_str is None:
            cooldown = {'ups_commbad': 3600, 'ups_replbatt': 86400}.get(event.event_type, 0)

        # System shutdown/reboot must be delivered immediately -- the node
        # is going down and there may be only seconds to send the message.
        _URGENT_EVENTS = {'system_shutdown', 'system_reboot'}
        if event.event_type in _URGENT_EVENTS and cooldown_str is None:
            cooldown = 5

        return cooldown

    def _passes_cooldown(self, event: NotificationEvent) -> bool:
        """Check the in-memory cooldown without reserving a delivery."""
        now = time.time()
        cooldown = self._cooldown_seconds(event)
        last_sent = self._cooldowns.get(event.fingerprint, 0)
        if now - last_sent < cooldown:
            return False
        return True

    def _claim_delivery(self, event: NotificationEvent) -> Optional[str]:
        """Reserve an event fingerprint before any slow channel work begins."""
        fingerprint = event.fingerprint
        now = time.time()
        token = f'{os.getpid()}:{threading.get_ident()}:{time.time_ns()}'

        with self._delivery_claim_lock:
            if fingerprint in self._delivery_claims:
                return None
            if not self._passes_cooldown(event):
                return None
            self._delivery_claims[fingerprint] = token

        allowed = True
        conn = None
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS notification_delivery_claims (
                    fingerprint TEXT PRIMARY KEY,
                    claim_token TEXT NOT NULL,
                    claimed_at INTEGER NOT NULL
                )
            ''')
            conn.execute(
                'DELETE FROM notification_delivery_claims WHERE claimed_at < ?',
                (int(now - _DELIVERY_CLAIM_TTL),),
            )
            row = conn.execute(
                'SELECT last_sent_ts FROM notification_last_sent WHERE fingerprint = ?',
                (fingerprint,),
            ).fetchone()
            if row and now - float(row[0]) < self._cooldown_seconds(event):
                self._cooldowns[fingerprint] = float(row[0])
                allowed = False
            else:
                cursor = conn.execute('''
                    INSERT OR IGNORE INTO notification_delivery_claims
                    (fingerprint, claim_token, claimed_at) VALUES (?, ?, ?)
                ''', (fingerprint, token, int(now)))
                allowed = cursor.rowcount == 1
            conn.commit()
        except Exception as exc:
            print(f'[NotificationManager] Delivery claim fallback: {exc}')
        finally:
            if conn is not None:
                conn.close()

        if not allowed:
            with self._delivery_claim_lock:
                if self._delivery_claims.get(fingerprint) == token:
                    self._delivery_claims.pop(fingerprint, None)
            return None
        return token

    def _finish_delivery_claim(self, fingerprint: str, token: str,
                               *, delivered: bool, snapshot_keys=()) -> None:
        """Commit a delivered cooldown or release an unsuccessful claim."""
        now = time.time()
        conn = None
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            conn.execute('BEGIN IMMEDIATE')
            if delivered:
                conn.execute('''
                    INSERT OR REPLACE INTO notification_last_sent
                    (fingerprint, last_sent_ts, count)
                    VALUES (?, ?, COALESCE(
                        (SELECT count + 1 FROM notification_last_sent WHERE fingerprint = ?), 1
                    ))
                ''', (fingerprint, int(now), fingerprint))
                if snapshot_keys:
                    # Persist the per-snapshot receipts with the batch claim.
                    # Throttled or failed batches stay eligible on the next poll.
                    conn.executemany('''
                        INSERT OR REPLACE INTO notification_last_sent
                            (fingerprint, last_sent_ts, count) VALUES (?, ?, 1)
                    ''', [(f'health_{key}', int(now)) for key in snapshot_keys])
            conn.execute('''
                DELETE FROM notification_delivery_claims
                WHERE fingerprint = ? AND claim_token = ?
            ''', (fingerprint, token))
            conn.commit()
        except Exception as exc:
            print(f'[NotificationManager] Delivery claim completion fallback: {exc}')
            if delivered:
                self._persist_cooldown(fingerprint, now)
        finally:
            if conn is not None:
                conn.close()
            with self._delivery_claim_lock:
                if delivered:
                    self._cooldowns[fingerprint] = now
                if self._delivery_claims.get(fingerprint) == token:
                    self._delivery_claims.pop(fingerprint, None)

    def _record_cooldown(self, fingerprint: str):
        """Stamp the cooldown for a fingerprint that was actually delivered."""
        now = time.time()
        self._cooldowns[fingerprint] = now
        self._persist_cooldown(fingerprint, now)
    
    # Event types whose cooldown should be cleared at every service start:
    # "status report" events — user expects a fresh report after a
    # deploy/restart even if 24h hasn't passed. update_summary & friends.
    # Anything NOT on this list keeps its 24h cooldown across restarts
    # (log_critical_*, disk errors, smart_*, …) — preserves the
    # anti-flood guarantee for sources that can burst.
    _EVENT_TYPES_RESET_ON_START = (
        # Update-status reports — re-fire on Monitor restart so the
        # user gets a fresh "here's what's pending" as a health check
        # that the notification pipeline is alive. Steady-state 24 h
        # cooldown resumes after that first post-restart send.
        'update_summary',
        'proxmenux_update',
        'pve_update',
        'update_available',
        'nvidia_driver_update_available',
        'coral_driver_update_available',
        'secure_gateway_update_available',
        'app_update_available',
        'docker_stack_update_available',
        'post_install_update',
    )

    def _configure_pve_webhook_when_mounted(self):
        """Configure the PVE webhook once the cluster filesystem is back."""
        try:
            from flask_notification_routes import setup_pve_webhook_when_mounted
            result = setup_pve_webhook_when_mounted()
            if result.get('configured'):
                print("[NotificationManager] PVE webhook configured OK.")
            elif result.get('error'):
                print(f"[NotificationManager] PVE webhook warning: {result['error']}")
        except Exception as e:
            print(f"[NotificationManager] PVE webhook setup error: {e}")

    def _reset_cooldowns_on_start(self):
        """Clear DB rows in notification_last_sent for the curated set of
        event types listed in `_EVENT_TYPES_RESET_ON_START`.

        Fingerprint format used by `_passes_cooldown` is
        `<host>:<entity>:<event_type>[:<entity_id>]`. We match by the
        event_type segment with LIKE patterns covering both the
        trailing-colon case (`…:update_summary:`) and the no-suffix case
        (`…:nvidia_driver_update_available`) for managed-install events.
        Also clear the in-memory cache so the running dispatcher
        immediately sees the reset, without waiting for the next
        `_load_cooldowns_from_db()`.
        """
        try:
            if not DB_PATH.exists():
                return
            patterns = []
            for et in self._EVENT_TYPES_RESET_ON_START:
                patterns.append(f'%:{et}:%')  # entity_id non-empty form
                patterns.append(f'%:{et}')    # entity_id empty / managed-install form
            where = ' OR '.join('fingerprint LIKE ?' for _ in patterns)
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            cursor = conn.cursor()
            cursor.execute(f'DELETE FROM notification_last_sent WHERE {where}', patterns)
            deleted = cursor.rowcount
            conn.commit()
            conn.close()
            # Mirror the DB delete in the in-memory cache so the
            # dispatch thread doesn't keep ghost cooldowns until the
            # next reload.
            for fp in list(self._cooldowns.keys()):
                for et in self._EVENT_TYPES_RESET_ON_START:
                    if f':{et}:' in fp or fp.endswith(f':{et}'):
                        self._cooldowns.pop(fp, None)
                        break
            if deleted > 0:
                print(f"[NotificationManager] Reset {deleted} cooldowns on startup")
        except Exception as e:
            print(f"[NotificationManager] Failed to reset cooldowns on start: {e}")

    def _load_cooldowns_from_db(self):
        """Load persistent cooldown state from SQLite (up to 48h).

        The `notification_last_sent` table is shared with PollingCollector
        (`health_*` prefix) and JournalWatcher (`diskio_*`, `fs_*`,
        `fs_serial_*`, plain device names). The manager's own fingerprints
        always look like `<host>:<entity>:<...>:<event_type>` (contain `:`).
        Loading the OTHER modules' fingerprints into `self._cooldowns` made
        the manager's own dispatch see ghost cooldowns from rows it never
        wrote — which then failed `_passes_cooldown` and dropped events
        that should have gone through. Audit Tier 6 (Notification stack —
        `_load_cooldowns_from_db` carga TODOS los fingerprints).
        """
        try:
            if not DB_PATH.exists():
                return
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            cursor = conn.cursor()
            cursor.execute('SELECT fingerprint, last_sent_ts FROM notification_last_sent')
            now = time.time()
            _OTHER_PREFIXES = ('health_', 'diskio_', 'fs_', 'fs_serial_')
            loaded = 0
            for fp, ts in cursor.fetchall():
                if not fp:
                    continue
                # Skip rows owned by other producers; they manage their own state.
                if fp.startswith(_OTHER_PREFIXES):
                    continue
                # The manager's fingerprint format always contains `:`.
                if ':' not in fp:
                    continue
                if now - ts < 172800:  # 48h window
                    self._cooldowns[fp] = ts
                    loaded += 1
            conn.close()
            if loaded:
                print(f"[NotificationManager] Loaded {loaded} cooldowns from DB")
        except Exception as e:
            print(f"[NotificationManager] Failed to load cooldowns: {e}")
    
    def _persist_cooldown(self, fingerprint: str, ts: float):
        """Save cooldown timestamp to SQLite for restart persistence."""
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            conn.execute('''
                INSERT OR REPLACE INTO notification_last_sent (fingerprint, last_sent_ts, count)
                VALUES (?, ?, COALESCE(
                    (SELECT count + 1 FROM notification_last_sent WHERE fingerprint = ?), 1
                ))
            ''', (fingerprint, int(ts), fingerprint))
            conn.commit()
            conn.close()
        except Exception:
            pass  # Non-critical, in-memory cooldown still works
    
    def _cleanup_old_cooldowns(self):
        """Expire 48h cooldowns, but keep the markers for active snapshot alerts."""
        cutoff = time.time() - 172800  # 48h
        self._cooldowns = {k: v for k, v in self._cooldowns.items() if v > cutoff}
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            # PollingCollector shares this table. Dropping an active snapshot's
            # marker would send the same warning after the Monitor restarts.
            sql = 'DELETE FROM notification_last_sent WHERE last_sent_ts < ?'
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='errors'").fetchone():
                sql += """
                    AND fingerprint NOT IN (
                        SELECT 'health_' || error_key FROM errors
                        WHERE error_key GLOB 'guest_snapshot_*'
                          AND resolved_at IS NULL AND acknowledged = 0
                    )
                """
            conn.execute(sql, (int(cutoff),))
            conn.commit()
            conn.close()
        except Exception:
            pass
    
    # ─── History Recording ──────────────────────────────────────
    
    def _record_history(self, event_type: str, channel: str, title: str,
                        message: str, severity: str, success: bool,
                        error_message: str, source: str):
        """Record a notification attempt in the history table."""
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO notification_history
                (event_type, channel, title, message, severity, sent_at, success, error_message, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                event_type, channel, title, message[:500], severity,
                datetime.now().isoformat(), 1 if success else 0,
                error_message[:500] if error_message else None, source
            ))
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[NotificationManager] History record error: {e}")
    
    # ─── Public API (used by Flask routes and CLI) ──────────────
    
    def emit_event(self, event_type: str, severity: str, data: Dict,
                   source: str = 'api', entity: str = 'node', entity_id: str = '') -> Dict[str, Any]:
        """Emit an event through the notification system.
        
        This creates a NotificationEvent and processes it through the normal pipeline,
        including toggle checks, template rendering, and cooldown.
        
        Used by internal endpoints like the shutdown notification hook.
        
        Args:
            event_type: Type of event (must match TEMPLATES key)
            severity: INFO, WARNING, CRITICAL
            data: Event data for template rendering
            source: Origin of event
            entity: Entity type (node, vm, ct, storage, etc.)
            entity_id: Entity identifier
        """
        from notification_events import NotificationEvent

        if not self._enabled:
            return {'success': False, 'event_type': event_type, 'skipped': True,
                    'error': 'Notifications are disabled'}

        event = NotificationEvent(
            event_type=event_type,
            severity=severity,
            data=data,
            source=source,
            entity=entity,
            entity_id=entity_id,
        )
        
        # For urgent events (shutdown/reboot), dispatch directly to ensure
        # immediate delivery before the system goes down.
        # For other events, use the normal pipeline with aggregation.
        _URGENT_EVENTS = {'system_shutdown', 'system_reboot'}
        if event_type in _URGENT_EVENTS:
            self._dispatch_event(event)
            return {'success': True, 'event_type': event_type, 'dispatched': 'direct'}
        else:
            self._process_event(event)
            return {'success': True, 'event_type': event_type, 'dispatched': 'queued'}
    
    def send_notification(self, event_type: str, severity: str,
                          title: str, message: str,
                          data: Optional[Dict] = None,
                          source: str = 'api',
                          skip_toggle_check: bool = False) -> Dict[str, Any]:
        """Send a notification directly (bypasses queue and cooldown).
        
        Used by CLI and API for explicit sends.
        
        Args:
            event_type: Type of event (must match TEMPLATES key)
            severity: INFO, WARNING, CRITICAL
            title: Notification title
            message: Notification body
            data: Extra data for template rendering
            source: Origin of notification (api, cli, health_monitor, etc.)
            skip_toggle_check: If True, send even if event toggle is disabled.
                               Use for 'custom' or 'other' events that should always send.
        """
        if not self._channels:
            self._load_config()
        
        if not self._channels:
            return {
                'success': False,
                'error': 'No channels configured or enabled',
                'channels_sent': [],
            }
        
        if not self._enabled:
            return {
                'success': False,
                'error': 'Notifications are disabled',
                'channels_sent': [],
                'skipped': True,
            }

        # Scripts and the API obey the same per-channel switches as events;
        # a type without a template uses the "Script and API notifications" one.
        if not skip_toggle_check:
            if not self.is_event_enabled(event_type):
                return {
                    'success': False,
                    'error': f'Event type "{event_type}" is disabled in notification settings',
                    'channels_sent': [],
                    'skipped': True,
                }
        
        runtime_data = dict(data or {})
        runtime_data['hostname'] = resolve_notification_hostname(
            runtime_data.get('hostname'), self._config,
        )
        runtime_data.setdefault('_notification_language', self._notification_language())
        # Match queued dispatch's presentation context for these outcome
        # notices; this does not alter event/severity or direct-send policy.
        if event_type in ('backup_complete', 'backup_fail', 'system_restore_completed'):
            runtime_data['_event_type'] = event_type
            runtime_data['_group'] = TEMPLATES[event_type].get('group', 'other')

        # Render template if available
        if event_type in TEMPLATES and not message:
            rendered = render_template(
                event_type, runtime_data,
                language=runtime_data['_notification_language'],
            )
            title = title or rendered['title']
            message = rendered['body']
            severity = severity or rendered['severity']
            if rendered.get('backup_analysis'):
                runtime_data['_backup_analysis'] = rendered['backup_analysis']

        data = runtime_data
        _, event_group = self._filter_event(event_type, data)
        
        # AI config for enhancement
        ai_config = self._build_ai_config()
        
        results = {}
        channels_sent = []
        errors = []
        
        with self._lock:
            channels = dict(self._channels)
        
        for ch_name, channel in channels.items():
            if not skip_toggle_check and not self._channel_allows(ch_name, event_type, data):
                continue
            try:
                # Apply AI enhancement per channel with its detail level and emoji setting
                detail_level_key = f'{ch_name}.ai_detail_level'
                detail_level = self._config.get(detail_level_key, 'standard')
                
                rich_key = f'{ch_name}.rich_format'
                use_rich_format = self._config.get(rich_key, 'false') == 'true'
                
                # Pass channel_type so AI knows whether to append original (email only)
                channel_ai_config = {**ai_config, 'channel_type': ch_name}
                if event_type in _AI_NO_SUGGESTION_EVENTS:
                    channel_ai_config['ai_allow_suggestions'] = False
                if _should_bypass_ai(event_type):
                    ai_result = _format_backup_with_ai_bounded(
                        title, message, severity, channel_ai_config,
                        event_type=event_type, data=data,
                        detail_level=detail_level, use_emojis=use_rich_format,
                    )
                    ch_title = title
                    ch_message = ai_result.get('body', message) if ai_result else message
                else:
                    ai_result = format_with_ai_full(
                        title, message, severity, channel_ai_config,
                        detail_level=detail_level,
                        use_emojis=use_rich_format
                    )
                    ch_title = ai_result.get('title', title)
                    ch_message = ai_result.get('body', message)
                
                rich_cards_key = f'{ch_name}.rich_cards'
                use_rich_cards = self._config.get(rich_cards_key, 'false') == 'true'
                ch_data = dict(data) if data else {}
                ch_data['_topic_group'] = event_group
                ch_data['_use_rich_format'] = use_rich_format
                ch_data['_use_rich_cards'] = use_rich_cards
                result = channel.send(ch_title, ch_message, severity, ch_data)
                results[ch_name] = result
                
                self._record_history(
                    event_type, ch_name, ch_title, ch_message, severity,
                    result.get('success', False),
                    result.get('error', ''),
                    source
                )
                
                if result.get('success'):
                    channels_sent.append(ch_name)
                else:
                    errors.append(f"{ch_name}: {result.get('error')}")
            except Exception as e:
                errors.append(f"{ch_name}: {str(e)}")
        
        return {
            'success': len(channels_sent) > 0,
            'channels_sent': channels_sent,
            'errors': errors,
            'total_channels': len(channels),
        }
    
    def send_raw(self, title: str, message: str,
                 severity: str = 'INFO',
                 source: str = 'api') -> Dict[str, Any]:
        """Send a raw message without template (for custom scripts)."""
        return self.send_notification(
            'custom', severity, title, message, source=source
        )

    def _build_test_message(self, use_rich_format: bool, ai_enabled: bool,
                            ai_info: str) -> tuple:
        """Build the channel test payload in the selected notification language."""
        language = self._notification_language()
        icon_key = 'test.iconsEnabled' if use_rich_format else 'test.iconsDisabled'
        ai_key = 'test.aiEnabled' if ai_enabled else 'test.aiDisabled'
        icon_status = runtime_message(icon_key, language)
        ai_status = runtime_message(ai_key, language, info=ai_info)
        if use_rich_format:
            icon_status = f'✅ {icon_status}'
            ai_status = f'✅ {ai_status}' if ai_enabled else f'❌ {ai_status}'
        body = '\n\n'.join([
            runtime_message('test.welcome', language),
            runtime_message('test.verify', language),
            '\n'.join([
                runtime_message('test.configuration', language),
                icon_status,
                ai_status,
            ]),
            runtime_message('test.alerts', language),
        ])
        return (
            runtime_message('test.title', language), body,
            runtime_message('test.photoCaption', language),
        )
    
    def test_channel(self, channel_name: str = 'all') -> Dict[str, Any]:
        """Test one or all configured channels with AI enhancement."""
        if not self._channels:
            self._load_config()
        
        if not self._channels:
            return {'success': False, 'error': 'No channels configured'}
        
        results = {}
        
        if channel_name == 'all':
            targets = dict(self._channels)
        elif channel_name in self._channels:
            targets = {channel_name: self._channels[channel_name]}
        else:
            # Try to create channel from config even if not enabled
            ch_config: Dict[str, Any] = {}
            for config_key in CHANNEL_TYPES.get(channel_name, {}).get('config_keys', []):
                ch_config[config_key] = self._config.get(f'{channel_name}.{config_key}', '')
            ch_config['rich_format'] = self._config.get(f'{channel_name}.rich_format', 'true')
            ch_config['rich_cards'] = self._config.get(f'{channel_name}.rich_cards', 'false')
            if channel_name == 'telegram':
                ch_config['category_topics'] = self._telegram_category_topics()
            
            channel = create_channel(channel_name, ch_config)
            if channel:
                targets = {channel_name: channel}
            else:
                return {'success': False, 'error': f'Channel {channel_name} not configured'}
        
        # AI config for enhancement
        ai_config = self._build_ai_config()
        ai_provider = ai_config.get('ai_provider', 'groq')
        
        ai_enabled = self._config.get('ai_enabled', 'false')
        if isinstance(ai_enabled, str):
            ai_enabled = ai_enabled.lower() == 'true'
        ai_language = self._config.get('ai_language', 'en')
        ai_prompt_mode = self._config.get('ai_prompt_mode', 'default')
        
        # Determine AI info string based on prompt mode
        if ai_prompt_mode == 'custom':
            ai_info = f'{ai_provider} / custom prompt'
        else:
            ai_info = f'{ai_provider} / {ai_language}'
        
        # ProxMenux logo for welcome message
        logo_url = 'https://proxmenux.com/telegram.png'
        
        for ch_name, channel in targets.items():
            try:
                # Get per-channel settings
                detail_level_key = f'{ch_name}.ai_detail_level'
                detail_level = self._config.get(detail_level_key, 'standard')
                
                rich_key = f'{ch_name}.rich_format'
                use_rich_format = self._config.get(rich_key, 'false') == 'true'
                
                base_title, base_message, logo_caption = self._build_test_message(
                    use_rich_format, ai_enabled, ai_info,
                )
                
                # Apply AI enhancement (translates to configured language)
                # Pass channel_type so AI knows whether to append original (email only)
                channel_ai_config = {**ai_config, 'channel_type': ch_name}
                ai_result = format_with_ai_full(
                    base_title, base_message, 'INFO', channel_ai_config,
                    detail_level=detail_level,
                    use_emojis=use_rich_format
                )
                enhanced_title = ai_result.get('title', base_title)
                enhanced_message = ai_result.get('body', base_message)
                
                rich_cards_key = f'{ch_name}.rich_cards'
                use_rich_cards = self._config.get(rich_cards_key, 'false') == 'true'
                
                # Send message
                send_result = channel.send(
                    enhanced_title, enhanced_message, 'INFO',
                    data={'_notification_language': self._notification_language(),
                          '_event_type': 'test', '_group': 'other',
                          '_use_rich_format': use_rich_format,
                          '_use_rich_cards': use_rich_cards},
                )
                success = send_result.get('success', False)
                error = send_result.get('error', '')
                
                # For Telegram: send logo with caption suggesting it as bot profile photo
                if success and ch_name == 'telegram' and hasattr(channel, 'send_photo'):
                    # Translate caption if AI is active
                    if ai_enabled:
                        caption_result = format_with_ai_full(
                            '', logo_caption, 'INFO', channel_ai_config,
                            detail_level='brief', use_emojis=use_rich_format
                        )
                        caption = caption_result.get('body', logo_caption)
                    else:
                        caption = logo_caption
                    try:
                        channel.send_photo(logo_url, caption=caption)
                    except TypeError:
                        # Fallback if send_photo doesn't support caption parameter
                        channel.send_photo(logo_url)
                
                results[ch_name] = {'success': success, 'error': error}
                
                self._record_history(
                    'test', ch_name, enhanced_title,
                    enhanced_message[:500], 'INFO',
                    success, error, 'api'
                )
                
            except Exception as e:
                results[ch_name] = {'success': False, 'error': str(e)}
        
        overall_success = any(r['success'] for r in results.values())
        return {
            'success': overall_success,
            'results': results,
        }
    
    # ─── Proxmox Webhook ──────────────────────────────────────────
    
    def process_webhook(self, payload: dict) -> dict:
        """Process incoming Proxmox webhook. Delegates to ProxmoxHookWatcher."""
        if not self._hook_watcher:
            self._hook_watcher = ProxmoxHookWatcher(self._event_queue)
        return self._hook_watcher.process_webhook(payload)
    
    def get_webhook_secret(self) -> str:
        """Get configured webhook secret, or empty string if none."""
        if not self._config:
            self._load_config()
        return self._config.get('webhook_secret', '')
    
    def get_webhook_allowed_ips(self) -> list:
        """Get list of allowed IPs for webhook, or empty list (allow all)."""
        if not self._config:
            self._load_config()
        raw = self._config.get('webhook_allowed_ips', '')
        if not raw:
            return []
        return [ip.strip() for ip in str(raw).split(',') if ip.strip()]
    
    # ─── Status & Settings ──────────────────────────────────────
    
    def get_status(self) -> Dict[str, Any]:
        """Get current service status."""
        if not self._config:
            self._load_config()
        
        return {
            'enabled': self._enabled,
            'running': self._running,
            'channels': {
                name: {
                    'type': name,
                    'connected': True,
                }
                for name in self._channels
            },
            'stats': self._stats,
            'watchers': {
                'journal': self._journal_watcher is not None and self._running,
                'task': self._task_watcher is not None and self._running,
                'polling': self._polling_collector is not None and self._running,
            },
        }
    
    def set_enabled(self, enabled: bool) -> Dict[str, Any]:
        """Enable or disable the notification service."""
        self._save_setting('enabled', 'true' if enabled else 'false')
        self._enabled = enabled
        
        if enabled and not self._running:
            self.start()
        elif not enabled and self._running:
            self.stop()
        
        return {'success': True, 'enabled': enabled}
    
    def is_event_enabled(self, event_type: str) -> bool:
        """Check if a specific event type is enabled for notifications.
        
        Returns True if ANY active channel has this event enabled.
        Returns False only if ALL channels have explicitly disabled this event.
        Used by callers like health_polling_thread to skip notifications
        for disabled events.
        
        The UI stores toggles per-channel as '{channel}.event.{event_type}'.
        We check all configured channels - if any has it enabled, return True.
        """
        if not self._config:
            self._load_config()
        
        
        # Check each configured channel. The list MUST come from CHANNEL_TYPES
        # (the canonical registry of channel implementations) — a hardcoded
        # list with `ntfy`/`pushover`/`slack` referenced channels that don't
        # exist as implementations, leaving events checked against `.enabled`
        # toggles that nobody could toggle. Audit Tier 6 (Notification stack #7).
        channel_types = list(CHANNEL_TYPES.keys())
        active_channels = []
        
        for ch_name in channel_types:
            if self._config.get(f'{ch_name}.enabled', 'false') == 'true':
                active_channels.append(ch_name)
        
        # If no channels are configured, consider events as "disabled"
        # (no point generating notifications with no destination)
        if not active_channels:
            return False
        
        return any(self._channel_allows(ch_name, event_type) for ch_name in active_channels)
    
    def list_channels(self) -> Dict[str, Any]:
        """List all channel types with their configuration status."""
        if not self._config:
            self._load_config()
        
        channels_info = {}
        for ch_type, info in CHANNEL_TYPES.items():
            enabled = self._config.get(f'{ch_type}.enabled', 'false') == 'true'
            required_keys = info.get('required_keys', info['config_keys'])
            configured = all(
                bool(self._config.get(f'{ch_type}.{k}', ''))
                for k in required_keys
            )
            channels_info[ch_type] = {
                'name': info['name'],
                'enabled': enabled,
                'configured': configured,
                'active': ch_type in self._channels,
            }
        
        return {'channels': channels_info}
    
    def get_history(self, limit: int = 50, offset: int = 0,
                    severity: str = '', channel: str = '') -> Dict[str, Any]:
        """Get notification history with optional filters."""
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            
            query = 'SELECT * FROM notification_history WHERE 1=1'
            params: list = []
            
            if severity:
                query += ' AND severity = ?'
                params.append(severity)
            if channel:
                query += ' AND channel = ?'
                params.append(channel)
            
            query += ' ORDER BY sent_at DESC LIMIT ? OFFSET ?'
            params.extend([limit, offset])
            
            cursor.execute(query, params)
            rows = [dict(row) for row in cursor.fetchall()]
            
            # Get total count
            count_query = 'SELECT COUNT(*) FROM notification_history WHERE 1=1'
            count_params: list = []
            if severity:
                count_query += ' AND severity = ?'
                count_params.append(severity)
            if channel:
                count_query += ' AND channel = ?'
                count_params.append(channel)
            
            cursor.execute(count_query, count_params)
            total = cursor.fetchone()[0]
            
            conn.close()
            
            return {
                'history': rows,
                'total': total,
                'limit': limit,
                'offset': offset,
            }
        except Exception as e:
            return {'history': [], 'total': 0, 'error': str(e)}
    
    def clear_history(self) -> Dict[str, Any]:
        """Clear all notification history."""
        try:
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            conn.execute('DELETE FROM notification_history')
            conn.commit()
            conn.close()
            return {'success': True}
        except Exception as e:
            return {'success': False, 'error': str(e)}
    
    def get_settings(self) -> Dict[str, Any]:
        """Get all notification settings for the UI.
        
        Returns a structure matching the frontend's NotificationConfig shape
        so the round-trip (GET -> edit -> POST) is seamless.
        """
        if not self._config:
            self._load_config()
        
        # Build nested channels object matching frontend ChannelConfig.
        # Any per-channel key that is also in SENSITIVE_KEYS (e.g. telegram.token,
        # email.password, discord.webhook_url) is masked with SENSITIVE_PLACEHOLDER
        # when populated — so the secret never leaves the server in cleartext just
        # because the UI loaded the settings page. The frontend treats the
        # placeholder as "unchanged" on save.
        channels = {}
        for ch_type, info in CHANNEL_TYPES.items():
            ch_cfg: Dict[str, Any] = {
                'enabled': self._config.get(f'{ch_type}.enabled', 'false') == 'true',
                'rich_format': self._config.get(f'{ch_type}.rich_format', 'false') == 'true',
                'rich_cards': self._config.get(f'{ch_type}.rich_cards', 'false') == 'true',
                # Quiet Hours + Daily Digest live in the same per-channel
                # namespace but weren't being projected back to the UI —
                # the toggles round-tripped through POST but the GET only
                # returned `enabled`/`rich_format` plus channel-specific
                # config_keys, so after a reload the user saw the toggle
                # off even though the DB had it on. Reported on .1.10
                # along with the post-window delivery bug.
                'quiet_enabled': self._config.get(f'{ch_type}.quiet_enabled', 'false') == 'true',
                'quiet_start': self._config.get(f'{ch_type}.quiet_start', '22:00'),
                'quiet_end': self._config.get(f'{ch_type}.quiet_end', '06:00'),
                'digest_enabled': self._config.get(f'{ch_type}.digest_enabled', 'false') == 'true',
                'digest_time': self._config.get(f'{ch_type}.digest_time', '09:00'),
            }
            for config_key in info['config_keys']:
                full_key = f'{ch_type}.{config_key}'
                raw = self._config.get(full_key, '')
                if full_key in SENSITIVE_KEYS:
                    ch_cfg[config_key] = _mask_if_set(raw)
                elif full_key == 'telegram.silent_noncritical':
                    ch_cfg[config_key] = str(raw).lower() == 'true'
                else:
                    ch_cfg[config_key] = raw
            channels[ch_type] = ch_cfg
        
        # Build event_types_by_group for UI rendering
        event_types_by_group = get_event_types_by_group()
        
        # Build per-channel overrides
        # Each channel independently owns its category and event toggles.
        # Keys: {channel}.events.{group} and {channel}.event.{event_type}
        # Defaults: categories default to true, events default to template default_enabled.
        channel_overrides = {}
        for ch_type in CHANNEL_TYPES:
            ch_overrides: Dict[str, Any] = {'categories': {}, 'events': {}}
            for group_key in EVENT_GROUPS:
                saved = self._config.get(f'{ch_type}.events.{group_key}')
                ch_overrides['categories'][group_key] = (saved or 'true') == 'true'
            for event_type_key, tmpl in TEMPLATES.items():
                default = 'true' if tmpl.get('default_enabled', True) else 'false'
                saved = self._config.get(f'{ch_type}.event.{event_type_key}')
                ch_overrides['events'][event_type_key] = (saved or default) == 'true'
            if ch_type == 'telegram':
                ch_overrides['topics'] = {
                    group_key: self._config.get(f'telegram.topic_id.{group_key}', '')
                    for group_key in EVENT_GROUPS
                    if group_key != 'other'
                }
            channel_overrides[ch_type] = ch_overrides
        
        # Build AI detail levels per channel
        ai_detail_levels = {}
        for ch_type in CHANNEL_TYPES:
            ai_detail_levels[ch_type] = self._config.get(f'ai_detail_level_{ch_type}', 'standard')
        
        # Note: Model migration for deprecated models is handled by the periodic
        # verify_and_update_ai_model() check. Users now load models dynamically
        # from providers using the "Load" button in the UI.
        
        # Capture raw API key state before masking — needed for the legacy
        # migration check below, otherwise the mask placeholder would make
        # `not ai_api_keys[current_provider]` look populated and skip migration.
        current_provider = self._config.get('ai_provider', 'groq')
        _raw_keys = {
            'groq': self._config.get('ai_api_key_groq', ''),
            'ollama': self._config.get('ai_api_key_ollama', ''),
            'gemini': self._config.get('ai_api_key_gemini', ''),
            'anthropic': self._config.get('ai_api_key_anthropic', ''),
            'openai': self._config.get('ai_api_key_openai', ''),
            'openrouter': self._config.get('ai_api_key_openrouter', ''),
        }
        ai_api_keys = {
            'groq': _mask_if_set(_raw_keys['groq']),
            'ollama': _mask_if_set(_raw_keys['ollama']),
            'gemini': _mask_if_set(_raw_keys['gemini']),
            'anthropic': _mask_if_set(_raw_keys['anthropic']),
            'openai': _mask_if_set(_raw_keys['openai']),
            'openrouter': _mask_if_set(_raw_keys['openrouter']),
        }

        # Get per-provider selected models
        ai_models = {
            'groq': self._config.get('ai_model_groq', ''),
            'ollama': self._config.get('ai_model_ollama', ''),
            'gemini': self._config.get('ai_model_gemini', ''),
            'anthropic': self._config.get('ai_model_anthropic', ''),
            'openai': self._config.get('ai_model_openai', ''),
            'openrouter': self._config.get('ai_model_openrouter', ''),
        }

        # Migrate legacy ai_api_key to per-provider key if exists. Use the raw
        # (unmasked) key state so the check is accurate.
        legacy_api_key = self._config.get('ai_api_key', '')
        if legacy_api_key and not _raw_keys.get(current_provider, ''):
            # Migrate legacy key to current provider — but report it masked.
            ai_api_keys[current_provider] = SENSITIVE_PLACEHOLDER
            try:
                conn = sqlite3.connect(str(DB_PATH), timeout=10)
                cursor = conn.cursor()
                # Save migrated key
                migrated_key = encrypt_sensitive_value(legacy_api_key) if legacy_api_key else ''
                cursor.execute('''
                    INSERT OR REPLACE INTO user_settings (setting_key, setting_value, updated_at)
                    VALUES (?, ?, ?)
                ''', (f'{SETTINGS_PREFIX}ai_api_key_{current_provider}', migrated_key, datetime.now().isoformat()))
                # Clear legacy key
                cursor.execute('''
                    DELETE FROM user_settings WHERE setting_key = ?
                ''', (f'{SETTINGS_PREFIX}ai_api_key',))
                conn.commit()
                conn.close()
                self._config[f'ai_api_key_{current_provider}'] = legacy_api_key
                del self._config['ai_api_key']
                print(f"[NotificationManager] Migrated legacy API key to {current_provider}")
            except Exception as e:
                print(f"[NotificationManager] Failed to migrate legacy API key: {e}")
        
        config = {
            'enabled': self._enabled,
            'channels': channels,
            'event_categories': {},
            'event_toggles': {},
            'event_types_by_group': event_types_by_group,
            'channel_overrides': channel_overrides,
            'ai_enabled': self._config.get('ai_enabled', 'false') == 'true',
            'ai_provider': current_provider,
            'ai_api_keys': ai_api_keys,
            'ai_models': ai_models,
            'ai_model': self._active_ai_model(current_provider),
            'notification_language': self._notification_language(),
            'ai_language': self._config.get('ai_language', 'en'),
            'ai_ollama_url': self._config.get('ai_ollama_url', 'http://localhost:11434'),
            'ai_ollama_thinking_mode': self._config.get('ai_ollama_thinking_mode', 'auto'),
            'ai_openai_base_url': self._config.get('ai_openai_base_url', ''),
            'ai_prompt_mode': self._config.get('ai_prompt_mode', 'default'),
            'ai_custom_prompt': self._config.get('ai_custom_prompt', ''),
            'ai_allow_suggestions': self._config.get('ai_allow_suggestions', 'false') == 'true',
            'ai_detail_levels': ai_detail_levels,
            'hostname': self._config.get('hostname', ''),
            'webhook_secret': _mask_if_set(self._config.get('webhook_secret', '')),
            'webhook_allowed_ips': self._config.get('webhook_allowed_ips', ''),
            'pbs_host': self._config.get('pbs_host', ''),
            'pve_host': self._config.get('pve_host', ''),
            'pbs_trusted_sources': self._config.get('pbs_trusted_sources', ''),
        }
        
        return {
            'success': True,
            'config': config,
        }
    
    def save_settings(self, settings: Dict[str, str]) -> Dict[str, Any]:
        """Save multiple notification settings at once."""
        previous_config = dict(self._config)
        conn = None
        try:
            # A saved AI key goes only to the address it was saved with: a new
            # address needs the key written again, or the masked key would
            # take the saved one to a server of the caller's choosing.
            short = {(key[len(SETTINGS_PREFIX):] if key.startswith(SETTINGS_PREFIX) else key): value
                     for key, value in settings.items()}
            for address, default, key_name in AI_KEY_ADDRESSES:
                if address not in short or not self._config.get(key_name):
                    continue
                before = str(self._config.get(address) or default).strip().rstrip('/')
                after = str(short[address] or default).strip().rstrip('/')
                if before != after and str(short.get(key_name, SENSITIVE_PLACEHOLDER)) == SENSITIVE_PLACEHOLDER:
                    raise KeyAddressChanged('Enter the API key again to use it with the new address')
            conn = sqlite3.connect(str(DB_PATH), timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=5000')
            cursor = conn.cursor()
            now = datetime.now().isoformat()
            
            for key, value in settings.items():
                # Accept both prefixed and unprefixed keys
                full_key = key if key.startswith(SETTINGS_PREFIX) else f'{SETTINGS_PREFIX}{key}'
                short_key = full_key[len(SETTINGS_PREFIX):]

                # Skip placeholder writes for sensitive fields. The UI receives a
                # masked placeholder for any populated secret on GET; if it sends
                # the placeholder back unchanged we must not overwrite the real
                # stored value. See audit Tier 2 #17c.
                if short_key in SENSITIVE_KEYS and str(value) == SENSITIVE_PLACEHOLDER:
                    continue

                # SSRF guard at the storage boundary. Without this an
                # attacker who reaches save_settings could persist a malicious
                # `ai_ollama_url` (e.g. file:///etc/shadow or http://127.0.0.1:8006)
                # and have it consumed silently in the dispatch path on every
                # subsequent notification — even without ever calling test-ai.
                # Audit Tier 3 #19.
                if short_key == 'ai_ollama_url' and str(value):
                    ok, err = validate_external_url(str(value), allow_loopback=True)
                    if not ok:
                        raise ValueError(f"Invalid ai_ollama_url: {err}")
                if short_key == 'ai_ollama_thinking_mode':
                    from ai_providers.ollama_provider import validate_thinking_mode
                    validate_thinking_mode(value)
                if short_key == 'ai_openai_base_url' and str(value):
                    # Custom OpenAI-compatible servers can run on the LAN or
                    # localhost, just like Ollama. Match test-ai/provider-models;
                    # unsafe schemes, metadata hosts and link-local stay blocked.
                    ok, err = validate_external_url(str(value), allow_loopback=True)
                    if not ok:
                        raise ValueError(f"Invalid ai_openai_base_url: {err}")

                # Cap ai_custom_prompt to a sane size. Without this, a caller
                # who reaches save_settings can store a 10 MB prompt that gets
                # injected into every AI call: cost amplification, latency
                # blow-up, and easier prompt-injection by sheer volume. 8 KB
                # is plenty for any reasonable system prompt. Audit Tier 3.2 #3.
                if short_key == 'ai_custom_prompt' and isinstance(value, str) and len(value) > 8192:
                    raise ValueError("ai_custom_prompt exceeds 8 KB cap")

                # Whitelist enums that flow into AI prompt template variables
                # (detail_level controls instruction phrasing, ai_language picks
                # the response language). Without validation a soft prompt
                # injection lands in the system prompt verbatim. Audit Tier 3.2 #4.
                _ALLOWED_DETAIL_LEVELS = ('brief', 'standard', 'detailed')
                _ALLOWED_AI_LANGUAGES = (
                    'en', 'sk', 'es', 'fr', 'de', 'it', 'pt', 'ru',
                    'ja', 'zh', 'ko', 'pl', 'nl', 'tr', 'ar',
                )
                if short_key.endswith('.ai_detail_level') or short_key == 'ai_detail_level':
                    if str(value) not in _ALLOWED_DETAIL_LEVELS:
                        raise ValueError(f"Invalid ai_detail_level: must be one of {_ALLOWED_DETAIL_LEVELS}")
                if short_key == 'ai_language':
                    if str(value) not in _ALLOWED_AI_LANGUAGES:
                        raise ValueError(f"Invalid ai_language: must be one of {_ALLOWED_AI_LANGUAGES}")
                if short_key == 'notification_language':
                    if str(value) not in RUNTIME_NOTIFICATION_LANGUAGES:
                        raise ValueError(
                            f"Invalid notification_language: must be one of {RUNTIME_NOTIFICATION_LANGUAGES}"
                        )

                # Validate Telegram topic IDs (default and per-category):
                # empty string clears the topic; otherwise require a positive integer.
                if short_key == 'telegram.topic_id' or short_key.startswith('telegram.topic_id.'):
                    if short_key.startswith('telegram.topic_id.'):
                        topic_group = short_key[len('telegram.topic_id.'):]
                        if topic_group not in EVENT_GROUPS or topic_group == 'other':
                            raise ValueError(f"Invalid Telegram topic category: {topic_group}")
                    raw_topic = str(value).strip() if value is not None else ''
                    if raw_topic and (not raw_topic.isdigit() or int(raw_topic) <= 0):
                        raise ValueError("Invalid Telegram topic ID: must be a positive integer")
                    value = raw_topic

                # Encrypt sensitive values before storing. Skip if the value is
                # already in either encrypted form — `encrypt_sensitive_value`
                # is idempotent on its own input but the explicit check avoids
                # a wasted PBKDF2 derivation when round-tripping unchanged values.
                store_value = str(value)
                if (short_key in SENSITIVE_KEYS and store_value
                        and not store_value.startswith(_NEW_ENC_PREFIX)
                        and not store_value.startswith(_LEGACY_ENC_PREFIX)):
                    store_value = encrypt_sensitive_value(store_value)
                
                cursor.execute('''
                    INSERT OR REPLACE INTO user_settings (setting_key, setting_value, updated_at)
                    VALUES (?, ?, ?)
                ''', (full_key, store_value, now))
                
                # Keep decrypted value in memory for runtime use
                self._config[short_key] = str(value)
                
                # If user is explicitly enabling an event that defaults to disabled,
                # mark it so _load_config reconciliation won't override it later.
                if short_key.startswith('event.') and str(value) == 'true':
                    event_type = short_key[6:]  # strip 'event.'
                    tmpl = TEMPLATES.get(event_type, {})
                    if not tmpl.get('default_enabled', True):
                        marker_key = f'{SETTINGS_PREFIX}event_explicit.{event_type}'
                        cursor.execute('''
                            INSERT OR REPLACE INTO user_settings (setting_key, setting_value, updated_at)
                            VALUES (?, ?, ?)
                        ''', (marker_key, 'true', now))
                        self._config[f'event_explicit.{event_type}'] = 'true'

            # A digest time can be changed after today's digest has already
            # been sent.  Retaining digest_last_at in that case silently
            # makes the newly selected, still-future time wait until tomorrow.
            # Reset the guard only for a genuine enable/time change to a later
            # time today; ordinary saves and past times remain rate-limited.
            now = datetime.now()
            current_minute = now.hour * 60 + now.minute
            for ch_type in CHANNEL_TYPES:
                enabled_key = f'{ch_type}.digest_enabled'
                time_key = f'{ch_type}.digest_time'
                last_key = f'{ch_type}.digest_last_at'
                if self._config.get(enabled_key, 'false') != 'true':
                    continue
                changed = (
                    previous_config.get(enabled_key, 'false') != 'true'
                    or previous_config.get(time_key, '09:00') != self._config.get(time_key, '09:00')
                )
                if not changed:
                    continue
                try:
                    hour, minute = (int(part) for part in self._config.get(time_key, '09:00').split(':', 1))
                    target_minute = hour * 60 + minute
                except (ValueError, AttributeError):
                    continue
                if not (current_minute < target_minute < 24 * 60):
                    continue
                cursor.execute('''
                    INSERT OR REPLACE INTO user_settings (setting_key, setting_value, updated_at)
                    VALUES (?, ?, ?)
                ''', (f'{SETTINGS_PREFIX}{last_key}', '', now.isoformat()))
                self._config[last_key] = ''
            
            conn.commit()
            conn.close()
            
            # Rebuild channels with new config
            was_enabled = self._enabled
            self._enabled = self._config.get('enabled', 'false') == 'true'
            self._rebuild_channels()
            
            # Start/stop service and auto-configure PVE webhook
            pve_webhook_result = None
            if self._enabled and not was_enabled:
                # Notifications just got ENABLED -> start service + setup PVE webhook
                if not self._running:
                    self.start()
                try:
                    from flask_notification_routes import setup_pve_webhook_core
                    pve_webhook_result = setup_pve_webhook_core()
                except ImportError:
                    pass  # flask_notification_routes not available (CLI mode)
                except Exception as e:
                    pve_webhook_result = {'configured': False, 'error': str(e)}
            elif not self._enabled and was_enabled:
                # Notifications just got DISABLED -> stop service + cleanup PVE webhook
                if self._running:
                    self.stop()
                try:
                    from flask_notification_routes import cleanup_pve_webhook_core
                    cleanup_pve_webhook_core()
                except ImportError:
                    pass
                except Exception:
                    pass
            
            result = {'success': True, 'channels_active': list(self._channels.keys())}
            if pve_webhook_result:
                result['pve_webhook'] = pve_webhook_result
            return result
        except Exception as e:
            self._config = previous_config
            if conn is not None:
                try:
                    conn.rollback()
                    conn.close()
                except Exception:
                    pass
            result = {'success': False, 'error': str(e)}
            if isinstance(e, KeyAddressChanged):
                result['key_address_changed'] = True
            return result


    def verify_and_update_ai_model(self) -> Dict[str, Any]:
        """Verify current AI model is available, update if deprecated.
        
        This method checks if the configured AI model is still available
        from the provider. If not, it automatically migrates to the best
        available fallback model and notifies the administrator.
        
        Should be called periodically (e.g., every 24 hours) to catch
        model deprecations before they cause notification failures.
        
        Returns:
            Dict with:
                - checked: bool - whether check was performed
                - migrated: bool - whether model was changed
                - old_model: str - previous model (if migrated)
                - new_model: str - current/new model
                - message: str - status message
        """
        if self._config.get('ai_enabled', 'false') != 'true':
            return {'checked': False, 'migrated': False, 'message': 'AI not enabled'}
        
        provider_name = self._config.get('ai_provider', 'groq')
        current_model = self._active_ai_model(provider_name)
        
        # Skip Ollama - user manages their own models
        if provider_name == 'ollama':
            return {'checked': False, 'migrated': False, 'message': 'Ollama models managed locally'}
        
        # Get the API key for this provider
        api_key = self._config.get(f'ai_api_key_{provider_name}', '') or self._config.get('ai_api_key', '')
        if not api_key:
            return {'checked': False, 'migrated': False, 'message': 'No API key configured'}
        
        try:
            # Load verified models from config
            verified_models = []
            recommended_model = ''
            try:
                # Try AppImage path first (scripts and config both in /usr/bin/)
                script_dir = Path(__file__).parent
                config_path = script_dir / 'config' / 'verified_ai_models.json'
                
                if not config_path.exists():
                    # Try development path (AppImage/scripts/ -> AppImage/config/)
                    config_path = script_dir.parent / 'config' / 'verified_ai_models.json'
                
                if config_path.exists():
                    with open(config_path, 'r') as f:
                        verified_config = json.load(f)
                        provider_config = verified_config.get(provider_name, {})
                        verified_models = provider_config.get('models', [])
                        recommended_model = provider_config.get('recommended', '')
            except Exception as e:
                print(f"[NotificationManager] Failed to load verified models: {e}")
            
            from ai_providers import get_provider
            provider_kwargs = {
                'api_key': api_key,
                'model': current_model,
            }
            if provider_name == 'openai':
                provider_kwargs['base_url'] = self._config.get('ai_openai_base_url', '')
            provider = get_provider(provider_name, **provider_kwargs)
            
            if not provider:
                return {'checked': False, 'migrated': False, 'message': f'Unknown provider: {provider_name}'}
            
            # Get available models from API
            api_models = provider.list_models()
            
            # Combine: official providers intersect the API list with the
            # verified catalogue. Custom OpenAI-compatible endpoints are
            # authoritative for their own opaque aliases, so do not intersect
            # them with ProxMenux's bundled official OpenAI IDs.
            openai_custom_endpoint = (
                provider_name == 'openai'
                and bool(self._config.get('ai_openai_base_url', '').strip())
            )
            if openai_custom_endpoint:
                if not api_models:
                    return {
                        'checked': True,
                        'migrated': False,
                        'new_model': current_model,
                        'message': 'Could not retrieve custom endpoint model list'
                    }
                available_models = api_models
            elif api_models and verified_models:
                available_models = [m for m in verified_models if m in api_models]
            elif verified_models:
                available_models = verified_models
            elif api_models:
                available_models = api_models
            else:
                return {'checked': True, 'migrated': False, 'message': 'Could not retrieve model list'}
            
            # Check if current model is available
            if current_model in available_models:
                return {
                    'checked': True,
                    'migrated': False,
                    'new_model': current_model,
                    'message': f'Model {current_model} is available'
                }
            
            # Model not available - use recommended or first available
            recommended = recommended_model if recommended_model in available_models else (available_models[0] if available_models else '')
            
            if not recommended or recommended == current_model:
                return {
                    'checked': True,
                    'migrated': False,
                    'new_model': current_model,
                    'message': f'Model {current_model} not in list but no alternative found'
                }
            
            # Migrate to new model
            old_model = current_model
            try:
                conn = sqlite3.connect(str(DB_PATH), timeout=10)
                cursor = conn.cursor()
                now_iso = datetime.now().isoformat()
                for model_key in ('ai_model', f'ai_model_{provider_name}'):
                    cursor.execute('''
                        INSERT OR REPLACE INTO user_settings (setting_key, setting_value, updated_at)
                        VALUES (?, ?, ?)
                    ''', (f'{SETTINGS_PREFIX}{model_key}', recommended, now_iso))
                conn.commit()
                conn.close()
                self._config['ai_model'] = recommended
                self._config[f'ai_model_{provider_name}'] = recommended
                
                print(f"[NotificationManager] AI model migrated: {old_model} -> {recommended}")
                
                return {
                    'checked': True,
                    'migrated': True,
                    'old_model': old_model,
                    'new_model': recommended,
                    'message': f'Model migrated from {old_model} to {recommended}'
                }
            except Exception as e:
                return {
                    'checked': True,
                    'migrated': False,
                    'message': f'Failed to save new model: {e}'
                }
                
        except Exception as e:
            print(f"[NotificationManager] Model verification failed: {e}")
            return {'checked': False, 'migrated': False, 'message': str(e)}


# ─── Singleton (for server mode) ─────────────────────────────────

notification_manager = NotificationManager()


# ─── CLI Interface ────────────────────────────────────────────────

def _print_result(result: Dict, as_json: bool):
    """Print CLI result in human-readable or JSON format."""
    if as_json:
        print(json.dumps(result, indent=2, default=str))
        return
    
    if result.get('success'):
        print(f"OK: ", end='')
    elif 'success' in result and not result['success']:
        print(f"ERROR: ", end='')
    
    # Format based on content
    if 'channels_sent' in result:
        sent = result.get('channels_sent', [])
        print(f"Sent via: {', '.join(sent) if sent else 'none'}")
        if result.get('errors'):
            for err in result['errors']:
                print(f"  Error: {err}")
    elif 'results' in result:
        for ch, r in result['results'].items():
            status = 'OK' if r['success'] else f"FAILED: {r['error']}"
            print(f"  {ch}: {status}")
    elif 'channels' in result:
        for ch, info in result['channels'].items():
            status = 'active' if info.get('active') else ('configured' if info.get('configured') else 'not configured')
            enabled = 'enabled' if info.get('enabled') else 'disabled'
            print(f"  {info['name']}: {enabled}, {status}")
    elif 'enabled' in result and 'running' in result:
        print(f"Enabled: {result['enabled']}, Running: {result['running']}")
        if result.get('stats'):
            stats = result['stats']
            print(f"  Total sent: {stats.get('total_sent', 0)}")
            print(f"  Total errors: {stats.get('total_errors', 0)}")
            if stats.get('last_sent_at'):
                print(f"  Last sent: {stats['last_sent_at']}")
    elif 'enabled' in result:
        print(f"Service {'enabled' if result['enabled'] else 'disabled'}")
    else:
        print(json.dumps(result, indent=2, default=str))


if __name__ == '__main__':
    import argparse
    
    parser = argparse.ArgumentParser(
        description='ProxMenux Notification Manager CLI',
        epilog='Example: python3 notification_manager.py --action send --type vm_fail --severity CRITICAL --title "VM 100 failed" --message "QEMU process crashed"'
    )
    parser.add_argument('--action', required=True,
                        choices=['send', 'send-raw', 'test', 'status',
                                 'enable', 'disable', 'list-channels'],
                        help='Action to perform')
    parser.add_argument('--type', help='Event type for send action (e.g. vm_fail, backup_complete)')
    parser.add_argument('--severity', default='INFO',
                        choices=['INFO', 'WARNING', 'CRITICAL'],
                        help='Notification severity (default: INFO)')
    parser.add_argument('--title', help='Notification title')
    parser.add_argument('--message', help='Notification message body')
    parser.add_argument('--channel', default='all',
                        help='Specific channel for test (default: all)')
    parser.add_argument('--json', action='store_true',
                        help='Output result as JSON')
    
    args = parser.parse_args()
    
    mgr = NotificationManager()
    mgr._load_config()
    
    if args.action == 'send':
        if not args.type:
            parser.error('--type is required for send action')
        result = mgr.send_notification(
            args.type, args.severity,
            args.title or '', args.message or '',
            data={
                'hostname': _resolve_display_hostname(mgr._config),
                'reason': args.message or '',
            },
            source='cli'
        )
    
    elif args.action == 'send-raw':
        if not args.title or not args.message:
            parser.error('--title and --message are required for send-raw')
        result = mgr.send_raw(args.title, args.message, args.severity, source='cli')
    
    elif args.action == 'test':
        result = mgr.test_channel(args.channel)
    
    elif args.action == 'status':
        result = mgr.get_status()
    
    elif args.action == 'enable':
        result = mgr.set_enabled(True)
    
    elif args.action == 'disable':
        result = mgr.set_enabled(False)
    
    elif args.action == 'list-channels':
        result = mgr.list_channels()
    
    else:
        result = {'error': f'Unknown action: {args.action}'}
    
    _print_result(result, args.json)
    
    # Exit with appropriate code
    sys.exit(0 if result.get('success', True) else 1)
