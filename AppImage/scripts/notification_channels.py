"""
ProxMenux Notification Channels
Provides transport adapters for Telegram, Gotify, Discord, Email, Pushover,
and Apprise.

Each channel implements send() and test() with:
- Retry with exponential backoff (3 attempts)
- Request timeout of 10s
- Rate limiting (max 30 msg/min per channel)

Author: MacRimi
"""

import json
import logging
import os
import re
import time
import urllib.request
import urllib.error
import urllib.parse
from abc import ABC, abstractmethod
from collections import deque
from typing import Tuple, Optional, Dict, Any, List

logger = logging.getLogger(__name__)


# Server-side defense-in-depth for user-supplied URLs in channel configs.
# `notification_manager.validate_external_url` rejects RFC1918 / loopback,
# but Gotify is commonly self-hosted on a LAN so we relax that — and only
# reject well-known SSRF targets (cloud metadata + the local PVE API).
# Audit Tier 6 — sin validación SSRF en URLs de webhooks/canales.
_KNOWN_SSRF_TARGETS = {
    '169.254.169.254',  # AWS/GCE/Azure metadata
    'metadata.google.internal',
    'metadata.aws.internal',
}
_BLOCKED_LOOPBACK_PORTS = {'8006', '8007'}  # PVE API HTTPS / HTTPS-alt


def _runtime_notification_text(key: str, data: Optional[Dict] = None,
                               **values: Any) -> str:
    """Resolve runtime text lazily to avoid the manager/channel import cycle."""
    from notification_templates import runtime_message
    language = str((data or {}).get('_notification_language', 'en'))
    return runtime_message(key, language, **values)


def _runtime_text(key: str, data: Optional[Dict] = None, **values: Any) -> str:
    return _runtime_notification_text(f'channels.{key}', data, **values)


def _validate_user_webhook_url(url: str) -> Tuple[bool, str]:
    """Lightweight SSRF guard for Gotify-style channels.

    Allows RFC1918 / loopback hosts (legit self-hosting), but rejects:
      - schemes other than http(s)
      - cloud-metadata IPs and well-known internal hostnames
      - loopback paired with the PVE API ports — typical pivot target
    """
    if not isinstance(url, str) or not url:
        return False, "URL is required"
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False, "URL is malformed"
    if parsed.scheme not in ('http', 'https'):
        return False, "Only http:// and https:// are accepted"
    host = (parsed.hostname or '').lower()
    if not host:
        return False, "URL is missing a hostname"
    if host in _KNOWN_SSRF_TARGETS:
        return False, f"Host {host} is a known cloud-metadata endpoint"
    port = parsed.port
    if (host in ('localhost', '127.0.0.1', '::1')
            and str(port or '') in _BLOCKED_LOOPBACK_PORTS):
        return False, f"Cannot point at the local PVE API ({host}:{port})"
    return True, ""


# ─── Rate Limiter ────────────────────────────────────────────────

class RateLimiter:
    """Token-bucket rate limiter: max N messages per window.

    Thread-safe: `allow()` and `wait_time()` are called from the dispatch
    thread plus channel test paths concurrently. Without the lock the deque
    could throw IndexError on concurrent popleft / append, and the count
    could go inconsistent. Audit Tier 6 (Notification stack — `RateLimiter.allow()`
    no thread-safe).
    """

    def __init__(self, max_calls: int = 30, window_seconds: int = 60):
        import threading as _threading
        self.max_calls = max_calls
        self.window = window_seconds
        self._timestamps: deque = deque()
        self._lock = _threading.Lock()
        # Counter of events dropped while over the rate limit. Surfaced via
        # `consume_drop_count()` so the dispatch loop can periodically log
        # "X events suppressed by rate-limit" instead of letting them
        # disappear silently.
        self._dropped: int = 0

    def allow(self) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._timestamps and now - self._timestamps[0] > self.window:
                self._timestamps.popleft()
            if len(self._timestamps) >= self.max_calls:
                self._dropped += 1
                return False
            self._timestamps.append(now)
            return True

    def consume_drop_count(self) -> int:
        """Return the number of drops since the last call and reset to 0."""
        with self._lock:
            n = self._dropped
            self._dropped = 0
            return n

    def wait_time(self) -> float:
        with self._lock:
            if not self._timestamps:
                return 0.0
            return max(0.0, self.window - (time.monotonic() - self._timestamps[0]))


# ─── Base Channel ────────────────────────────────────────────────

class NotificationChannel(ABC):
    """Abstract base for all notification channels."""
    
    MAX_RETRIES = 3
    RETRY_DELAYS = [2, 4, 8]  # exponential backoff seconds
    REQUEST_TIMEOUT = 10
    
    def __init__(self):
        self._rate_limiter = RateLimiter(max_calls=30, window_seconds=60)
    
    @abstractmethod
    def send(self, title: str, message: str, severity: str = 'INFO',
             data: Optional[Dict] = None) -> Dict[str, Any]:
        """Send a notification. Returns {success, error, channel}."""
        pass
    
    @abstractmethod
    def test(self) -> Tuple[bool, str]:
        """Send a test message. Returns (success, error_message)."""
        pass
    
    @abstractmethod
    def validate_config(self) -> Tuple[bool, str]:
        """Check if config is valid without sending. Returns (valid, error)."""
        pass
    
    def _http_request(self, url: str, data: bytes, headers: Dict[str, str],
                      method: str = 'POST') -> Tuple[int, str]:
        """Execute HTTP request with timeout. Returns (status_code, body)."""
        # Ensure User-Agent is set to avoid Cloudflare 1010 errors
        if 'User-Agent' not in headers:
            headers['User-Agent'] = 'ProxMenux-Monitor/1.1'
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.REQUEST_TIMEOUT) as resp:
                body = resp.read().decode('utf-8', errors='replace')
                return resp.status, body
        except urllib.error.HTTPError as e:
            body = e.read().decode('utf-8', errors='replace') if e.fp else str(e)
            return e.code, body
        except urllib.error.URLError as e:
            return 0, str(e.reason)
        except Exception as e:
            return 0, str(e)
    
    def _send_with_retry(self, send_fn, data: Optional[Dict] = None) -> Dict[str, Any]:
        """Wrap a send function with rate limiting and retry logic.

        The events of UNTHROTTLED_EVENTS (`data['_event_type']`) skip the
        rate limit."""
        from notification_events import UNTHROTTLED_EVENTS
        unthrottled = (data or {}).get('_event_type') in UNTHROTTLED_EVENTS
        if not unthrottled and not self._rate_limiter.allow():
            wait = self._rate_limiter.wait_time()
            # Surface the cumulative drop count every ~10 events so the
            # operator notices that they're losing notifications. Calling
            # consume_drop_count() resets the counter so the next bucket
            # of drops gets its own summary.
            try:
                dropped = self._rate_limiter.consume_drop_count()
                if dropped >= 10:
                    print(f"[{self.__class__.__name__}] Rate-limit suppressed {dropped} events in the last window")
            except Exception:
                pass
            return {
                'success': False,
                'error': f'Rate limited. Retry in {wait:.0f}s',
                'rate_limited': True
            }
        
        last_error = ''
        for attempt in range(self.MAX_RETRIES):
            try:
                status, body = send_fn()
                if 200 <= status < 300:
                    return {'success': True, 'error': None}
                last_error = f'HTTP {status}: {body[:200]}'
            except Exception as e:
                last_error = str(e)
            
            if attempt < self.MAX_RETRIES - 1:
                time.sleep(self.RETRY_DELAYS[attempt])
        
        return {'success': False, 'error': last_error}


# ─── Telegram ────────────────────────────────────────────────────

def _format_progress_bar(pct: float, width: int = 10) -> str:
    filled = int(round(width * (pct / 100.0)))
    filled = max(0, min(width, filled))
    return f"[{'█' * filled}{'░' * (width - filled)}] {pct:.1f}%"

_UNSET = object()


class TelegramChannel(NotificationChannel):
    """Telegram Bot API channel using HTML and native Rich Message support."""
    
    API_BASE = 'https://api.telegram.org/bot{token}/sendMessage'
    API_PHOTO = 'https://api.telegram.org/bot{token}/sendPhoto'
    API_RICH = 'https://api.telegram.org/bot{token}/sendRichMessage'
    LOGO_PATH = '/usr/local/share/proxmenux/monitor-app/proxmenux-monitor.png'
    MAX_LENGTH = 4096
    
    SEVERITY_ICONS = {
        'CRITICAL': '\U0001F534',  # red circle
        'WARNING':  '\U0001F7E1',  # yellow circle
        'INFO':     '\U0001F535',  # blue circle
        'OK':       '\U0001F7E2',  # green circle
        'UNKNOWN':  '\u26AA',      # white circle
    }
    
    def __init__(self, bot_token: str, chat_id: str, topic_id: str = '',
                 rich_format: bool = True, rich_cards: bool = False,
                 category_topics: Optional[Dict[str, str]] = None,
                 silent_noncritical: bool = False):
        super().__init__()
        token = bot_token.strip()
        if token.lower().startswith('bot') and ':' in token[3:]:
            token = token[3:]
        self.bot_token = token
        self.chat_id = chat_id.strip()
        self.topic_id = topic_id.strip() if topic_id else ''
        self.rich_format = str(rich_format).lower() in ('true', '1', 'yes') if isinstance(rich_format, str) else bool(rich_format)
        self.rich_cards = str(rich_cards).lower() in ('true', '1', 'yes') if isinstance(rich_cards, str) else bool(rich_cards)
        self.silent_noncritical = str(silent_noncritical).lower() == 'true'
        self.category_topics: Dict[str, str] = {}
        if category_topics:
            for group_key, raw_topic in category_topics.items():
                cleaned = str(raw_topic).strip() if raw_topic is not None else ''
                if group_key and cleaned:
                    self.category_topics[str(group_key).strip()] = cleaned

    def _silent(self, severity: str) -> bool:
        # Leave critical and unrecognised severities on Telegram's normal delivery.
        return self.silent_noncritical and severity in ('INFO', 'WARNING', 'OK')

    def _resolve_topic_id(self, data: Optional[Dict] = None) -> str:
        """Resolve Telegram message_thread_id for an outgoing notification.

        Priority:
          1. Explicit `_topic_id` override in `data` (if non-empty)
          2. Per-category topic configured for `_topic_group` / `_group` / `group`
          3. Channel default `self.topic_id` (may be empty -> main chat)
        """
        if data:
            explicit = data.get('_topic_id')
            if explicit is not None and str(explicit).strip():
                return str(explicit).strip()
            group = str(
                data.get('_topic_group') or data.get('_group') or data.get('group') or ''
            ).strip()
            if group and group in self.category_topics:
                cat_topic = self.category_topics[group]
                if cat_topic:
                    return cat_topic
        return self.topic_id
    
    def validate_config(self) -> Tuple[bool, str]:
        if not self.bot_token:
            return False, 'Bot token is required'
        if not self.chat_id:
            return False, 'Chat ID is required'
        if ':' not in self.bot_token:
            return False, 'Invalid bot token format (expected BOT_ID:TOKEN)'
        return True, ''
    
    def send(self, title: str, message: str, severity: str = 'INFO',
             data: Optional[Dict] = None) -> Dict[str, Any]:
        data = data or {}
        topic_id = self._resolve_topic_id(data)
        # Keep delivery options per message across retries, chunks and the text fallback.
        delivery = {}
        if topic_id != self.topic_id:
            delivery['topic_id'] = topic_id
        if self._silent(severity):
            delivery['silent'] = True
        
        # 1. Attempt to send native Rich Cards first if rich_cards is enabled
        use_rich_cards = data.get('_use_rich_cards', self.rich_cards)
        if use_rich_cards:
            try:
                rich_html, keyboard = self._build_rich_content(title, message, severity, data)
                res = self._post_rich_message(rich_html, keyboard, **delivery)
                if res.get('success'):
                    return {'success': True, 'error': None, 'channel': 'telegram'}
                logger.warning("[Telegram] Rich card delivery failed (%s), falling back to standard message", res.get('error'))
            except Exception as e:
                logger.warning("[Telegram] Rich card generation/send failed (%s), falling back to standard message", e)
        
        # 2. Standard sendMessage fallback:
        # If rich_format is on, include bold header and emojis. If off, clean text.
        use_rich_format = data.get('_use_rich_format', self.rich_format)
        if use_rich_format:
            icon = self.SEVERITY_ICONS.get(severity, self.SEVERITY_ICONS['INFO'])
            html_msg = f"<b>{icon} {self._escape_html(title)}</b>\n\n{self._escape_html(message)}"
        else:
            html_msg = f"<b>{self._escape_html(title)}</b>\n\n{self._escape_html(message)}"
        
        chunks = self._split_message(html_msg)
        result = {'success': True, 'error': None, 'channel': 'telegram'}
        
        for chunk in chunks:
            res = self._send_with_retry(lambda c=chunk: self._post_message(c, **delivery), data)
            if not res['success']:
                result = {**res, 'channel': 'telegram'}
                break
        
        return result

    def _build_rich_content(self, title: str, message: str, severity: str,
                            data: Optional[Dict[str, Any]] = None) -> Tuple[str, Optional[List[List[Dict[str, str]]]]]:
        import html as _html
        import re as _re
        from datetime import datetime
        
        if not isinstance(data, dict):
            data = {}
        title = str(title or '')
        message = str(message or '')
        severity = str(severity or 'INFO')
        
        event_type = str(data.get('_event_type') or data.get('event_type') or data.get('type') or '').strip().lower()
        group = str(data.get('_group') or data.get('group') or '').strip().lower()
        hostname = _html.escape(str(data.get('hostname') or 'proxmox'))
        rendered_fields = data.get('_rendered_fields') or []
        
        clean_title = _re.sub(r'^[🔴🟢🟡🔵⚪ℹ️⚠️💾📊⚙️🛡️📦🌐\s]+', '', title).strip()
        clean_title = clean_title.split(': ', 1)[-1] if ': ' in clean_title else clean_title

        # Localized standard labels via runtime_message
        host_lbl = _runtime_notification_text('channels.email.host', data) or 'Host'
        sev_lbl = _runtime_notification_text('channels.email.fields.severity', data) or 'Severity'
        sev_val = _runtime_notification_text(f'channels.email.severity.{severity.lower()}', data) or severity
        cat_lbl = _runtime_notification_text('channels.email.fields.category', data) or 'Category'
        details_lbl = _runtime_notification_text('channels.email.details', data) or 'Details'
        status_lbl = _runtime_notification_text('channels.email.fields.status', data) or 'Status'
        vmid = data.get('vmid')
        vmname = data.get('vmname') or data.get('name') or ''

        # ── 0. Test Notification ──
        if event_type == 'test':
            test_welcome = _runtime_notification_text('test.welcome', data) or 'Welcome to ProxMenux Monitor!'
            test_alerts = _runtime_notification_text('test.alerts', data) or 'You will receive alerts about system events, health status changes, and security incidents.'
            icon_status = _runtime_notification_text('test.iconsEnabled', data) if data.get('icons_enabled', True) else _runtime_notification_text('test.iconsDisabled', data)
            ai_status = _runtime_notification_text('test.aiEnabled', data) if data.get('ai_enabled') else _runtime_notification_text('test.aiDisabled', data)
            
            channel_lbl = _runtime_notification_text('channels.email.fields.channel', data) or 'Channel'
            rows = [
                f"  <tr><td><b>📡 {_html.escape(channel_lbl)}</b></td><td>Telegram</td></tr>",
                f"  <tr><td><b>⚡ {status_lbl}</b></td><td><b>🟢 OK</b></td></tr>",
            ]
            if icon_status:
                rows.append(f"  <tr><td><b>🎨</b></td><td>{_html.escape(icon_status)}</td></tr>")
            if ai_status:
                rows.append(f"  <tr><td><b>🤖</b></td><td>{_html.escape(ai_status)}</td></tr>")
                
            table_str = "\n".join(rows)
            details_body = f"{_html.escape(test_welcome)}<br><br>{_html.escape(test_alerts)}"
            html_out = f"""<b>🚀 {_html.escape(clean_title or 'ProxMenux Test')}</b><br>
🖥️ {host_lbl}: {hostname}<br>

<table bordered striped compact>
{table_str}
</table>

<details open>
  <summary>📋 {details_lbl}</summary>
  {details_body}
</details>"""
            return html_out, None

        # ── A. Digest / 24h & Quiet Hours Summary ──
        if data.get('_digest') or data.get('_quiet_hours_summary') or event_type in ('digest', 'quiet_hours_summary'):
            raw_rows = data.get('_rows') or []
            # Digest tables contain only titles. Snapshot names and creation
            # dates live in the localized quiet-hours message.
            if not raw_rows or any(row[1] in ('guest_snapshot_old', 'guest_audit_weekly') for row in raw_rows):
                html_out = f"""<b>📊 {_html.escape(clean_title or 'Digest')}</b><br>
🖥️ {host_lbl}: {hostname}<br>

<details open>
  <summary>📋 {details_lbl}</summary>
  {self._format_html_text(message)}
</details>"""
                return html_out, None

            from collections import OrderedDict
            cat_dict = OrderedDict()
            for _id, ev_t, grp, ts, t_item, b_item in raw_rows:
                grp_key = grp or 'other'
                cat_dict.setdefault(grp_key, []).append((ts, ev_t, t_item, b_item))
            
            categories = []
            for g_name, g_items in cat_dict.items():
                localized_g = _runtime_notification_text(f'channels.email.groups.{g_name}', data) or g_name.title()
                categories.append({'name': localized_g, 'items': g_items})

            table_cats = []
            details_blocks = []
            for c in categories:
                c_name = c['name']
                g_items = c.get('items', [])
                total_cnt = len(g_items)
                table_cats.append(f"  <tr><td><b>{_html.escape(c_name)}</b></td><td>{total_cnt}</td></tr>\n")
                
                tag = "<details>" if total_cnt > 8 else "<details open>"
                rows_html = []
                for ts, ev_t, t_item, b_item in g_items:
                    hhmm = datetime.fromtimestamp(ts).strftime('%H:%M')
                    short_t = t_item.split(': ', 1)[-1] if ': ' in t_item else t_item
                    rows_html.append(f"    <tr><td align=\"center\">{hhmm}</td><td align=\"left\">{_html.escape(short_t)}</td></tr>\n")
                
                tbl = f"  <table bordered striped compact>\n{''.join(rows_html)}  </table>\n"
                details_blocks.append(f"{tag}\n  <summary>📋 {_html.escape(c_name)} ({total_cnt})</summary>\n{tbl}</details>")
                
            tbl_c_str = "".join(table_cats) or f"  <tr><td><b>📋 Total</b></td><td>{len(raw_rows)}</td></tr>\n"
            det_c_str = "\n\n".join(details_blocks)
            
            html_out = f"""<b>📊 {_html.escape(clean_title or 'Digest')}</b><br>
🖥️ {host_lbl}: {hostname}<br>

<table bordered striped compact>
{tbl_c_str}</table>

{det_c_str}"""
            return html_out, None

        # ── B. Backups ──
        if group == 'backup' or event_type.startswith(('backup_', 'vzdump', 'pve_backup')) or event_type in ('system_backup_completed', 'system_backup_failed'):
            storage_name = str(data.get('storage') or data.get('storage_name') or data.get('target') or '')
            if not storage_name and ' — ' in title:
                storage_name = title.split(' — ')[-1].strip()
            storage_lbl = _runtime_notification_text('channels.email.fields.storage', data) or 'Storage'
            
            failed_ids = set()
            if data.get('failed_vms'):
                failed_ids.update(str(x) for x in data['failed_vms'])
            if data.get('failed_cts'):
                failed_ids.update(str(x) for x in data['failed_cts'])

            guest_rows = []
            try:
                from notification_templates import _parse_vzdump_message
                raw_msg = str(data.get('pve_message') or message or '')
                parsed_backup = _parse_vzdump_message(raw_msg)
                if parsed_backup:
                    for vm in parsed_backup.get('vms') or []:
                        gid = str(vm.get('vmid') or '-')
                        name = str(vm.get('name') or '-')
                        sz = str(vm.get('size') or '-')
                        dur = str(vm.get('time') or '-')
                        status = str(vm.get('status') or '').lower()
                        if status in ('err', 'error') or gid in failed_ids:
                            st_icon = '❌'
                        elif status == 'ok':
                            st_icon = '✅'
                        else:
                            st_icon = '-'
                        guest_rows.append((st_icon, gid, name, sz, dur))
                    if not storage_name and parsed_backup.get('storage_name'):
                        storage_name = str(parsed_backup.get('storage_name'))
                    elif not storage_name and parsed_backup.get('storage'):
                        storage_name = str(parsed_backup.get('storage'))
            except Exception:
                guest_rows = []

            total_guests = len(guest_rows)
            tag_bk = "<details>" if total_guests > 8 else "<details open>"

            if guest_rows:
                th_st = _runtime_notification_text('channels.email.fields.status', data) or 'Status'
                th_id = _runtime_notification_text('channels.email.fields.id', data) or 'ID'
                th_name = _runtime_notification_text('channels.email.fields.name', data) or 'Name'
                th_sz = _runtime_notification_text('channels.email.fields.size', data) or 'Size'
                th_time = _runtime_notification_text('channels.email.fields.duration', data) or 'Time'
                table_guests = (
                    "  <table bordered striped compact>\n"
                    f"    <tr><th align=\"center\">{_html.escape(th_st)}</th><th align=\"center\">{_html.escape(th_id)}</th><th align=\"left\">{_html.escape(th_name)}</th><th align=\"center\">{_html.escape(th_sz)}</th><th align=\"center\">{_html.escape(th_time)}</th></tr>\n"
                    + "".join(f"    <tr><td align=\"center\">{st}</td><td align=\"center\">{_html.escape(gid)}</td><td align=\"left\">{_html.escape(name)}</td><td align=\"center\">{_html.escape(sz)}</td><td align=\"center\">{_html.escape(dur)}</td></tr>\n"
                              for st, gid, name, sz, dur in guest_rows)
                    + "  </table>\n"
                )
                details_sec = f"""{tag_bk}
  <summary>📋 {_html.escape(details_lbl)} ({total_guests})</summary>
{table_guests}</details>"""
            else:
                details_sec = f"""<details open>
  <summary>📋 {details_lbl}</summary>
  {self._format_html_text(message)}
</details>"""

            node_lbl = _runtime_notification_text('channels.email.fields.node', data) or host_lbl or 'Node'
            backups_lbl = _runtime_notification_text('digest.groups.backup', data) or 'Backup'
            
            summary_rows = [
                f"  <tr><td><b>🖥️ {_html.escape(node_lbl)}</b></td><td>{hostname}</td></tr>\n",
            ]
            if total_guests:
                summary_rows.append(f"  <tr><td><b>📦 {_html.escape(backups_lbl)}</b></td><td>{total_guests}</td></tr>\n")
            summary_rows.append(f"  <tr><td><b>⏱️ {sev_lbl}</b></td><td>{sev_val}</td></tr>\n")

            if rendered_fields:
                for k, v in rendered_fields:
                    summary_rows.append(f"  <tr><td><b>{_html.escape(k)}</b></td><td>{_html.escape(str(v))}</td></tr>\n")
            elif data.get('size'):
                size_lbl = _runtime_notification_text('channels.email.fields.size', data) or 'Size'
                summary_rows.append(f"  <tr><td><b>📊 {size_lbl}</b></td><td>{_html.escape(str(data['size']))}</td></tr>\n")

            sub_dest = f"🗄️ {_html.escape(storage_lbl)}: {_html.escape(storage_name)}<br>\n" if storage_name else f"🖥️ {host_lbl}: {hostname}<br>\n"

            html_out = f"""<b>💾 {_html.escape(clean_title or 'Backup')}</b><br>
{sub_dest}
<table bordered striped compact>
{''.join(summary_rows)}</table>

{details_sec}"""
            return html_out, None

        # ── C. Storage & Disk Health ──
        if group == 'storage' or event_type.startswith(('disk_', 'smart_', 'zfs_')) or event_type in ('storage_full', 'disk_full', 'smart_test_failed', 'smart_error', 'zfs_pool_degraded', 'zfs_pool_error', 'io_error'):
            dev_str = str(data.get('device') or '').strip()
            dev_lbl = _runtime_notification_text('channels.email.fields.device', data) or 'Device'
            
            table_rows = [
                f"  <tr><td><b>⏱️ {sev_lbl}</b></td><td>{sev_val}</td></tr>\n",
            ]
            if dev_str:
                table_rows.append(f"  <tr><td><b>💾 {dev_lbl}</b></td><td><code>{_html.escape(dev_str)}</code></td></tr>\n")
            if rendered_fields:
                for k, v in rendered_fields:
                    table_rows.append(f"  <tr><td><b>{_html.escape(k)}</b></td><td>{_html.escape(str(v))}</td></tr>\n")
            elif data.get('result'):
                table_rows.append(f"  <tr><td><b>⚠️ {status_lbl}</b></td><td>{_html.escape(str(data['result']))}</td></tr>\n")
                
            icon_storage = '🔴' if severity in ('CRITICAL', 'ERROR') else ('🟢' if severity in ('OK', 'INFO') else '🟡')
            html_out = f"""<b>{icon_storage} {_html.escape(clean_title or 'Storage Alert')}</b><br>
🖥️ {host_lbl}: {hostname}<br>

<table bordered striped compact>
{''.join(table_rows)}</table>

<details open>
  <summary>📋 {details_lbl}</summary>
  {self._format_html_text(message)}
</details>"""
            return html_out, None

        # ── D. System Resources ──
        if group == 'resources' or event_type in ('cpu_high', 'ram_high', 'memory_high', 'load_high', 'swap_high', 'temperature_high'):
            metric_lbl = _runtime_notification_text('channels.email.fields.metric', data) or 'Metric'
            metric_val = ''
            if data.get('metric'):
                metric_val = str(data['metric'])
            elif 'temp' in event_type:
                metric_val = _runtime_notification_text('channels.email.fields.temperature', data) or 'Temperature'
            elif 'cpu' in event_type:
                metric_val = 'CPU'
            elif 'ram' in event_type or 'memory' in event_type:
                metric_val = _runtime_notification_text('channels.email.fields.memory', data) or 'Memory'
                
            val_str = str(data.get('value') or data.get('usage') or data.get('percent') or '').strip()
            pct_m = _re.search(r'(\d+(?:\.\d+)?)\s*%', val_str)
            
            table_rows = [
                f"  <tr><td><b>⏱️ {sev_lbl}</b></td><td>{sev_val}</td></tr>\n",
            ]
            if metric_val:
                table_rows.append(f"  <tr><td><b>📊 {metric_lbl}</b></td><td>{_html.escape(metric_val)}</td></tr>\n")
                
            # Only render progress bar if an ACTUAL percentage exists in event data
            if pct_m:
                pct_val = float(pct_m.group(1))
                bar = self._format_progress_bar(pct_val)
                table_rows.append(f"  <tr><td><b>⚡</b></td><td>{bar}</td></tr>\n")
            elif data.get('value'):
                curr_lbl = _runtime_notification_text('channels.email.fields.currentValue', data) or 'Value'
                table_rows.append(f"  <tr><td><b>⚡ {curr_lbl}</b></td><td>{_html.escape(str(data['value']))}</td></tr>\n")
                
            if rendered_fields:
                for k, v in rendered_fields:
                    table_rows.append(f"  <tr><td><b>{_html.escape(k)}</b></td><td>{_html.escape(str(v))}</td></tr>\n")
                    
            icon_res = '🔴' if severity == 'CRITICAL' else ('🟢' if severity == 'OK' else '🟡')
            html_out = f"""<b>{icon_res} {_html.escape(clean_title or metric_val or 'System Resources')}</b><br>
🖥️ {host_lbl}: {hostname}<br>

<table bordered striped compact>
{''.join(table_rows)}</table>

<details open>
  <summary>📋 {details_lbl}</summary>
  {self._format_html_text(message)}
</details>"""
            return html_out, None

        # ── E. Security ──
        if group == 'security' or event_type.startswith(('fail2ban_', 'ip_', 'pve_firewall_')) or event_type in ('auth_failed', 'ip_blocked', 'security_alert'):
            ip_val = str(data.get('ip') or '').strip()
            jail_val = str(data.get('jail') or '')
            ip_lbl = _runtime_notification_text('channels.email.fields.sourceIp', data) or 'IP'
            jail_lbl = _runtime_notification_text('channels.email.fields.jail', data) or 'Jail'
            
            table_rows = [
                f"  <tr><td><b>⏱️ {sev_lbl}</b></td><td>{sev_val}</td></tr>\n",
            ]
            if ip_val:
                table_rows.append(f"  <tr><td><b>🌐 {ip_lbl}</b></td><td><code>{_html.escape(ip_val)}</code></td></tr>\n")
            if jail_val:
                table_rows.append(f"  <tr><td><b>🔒 {jail_lbl}</b></td><td>{_html.escape(jail_val)}</td></tr>\n")
            if rendered_fields:
                for k, v in rendered_fields:
                    table_rows.append(f"  <tr><td><b>{_html.escape(k)}</b></td><td>{_html.escape(str(v))}</td></tr>\n")
                    
            html_out = f"""<b>🛡️ {_html.escape(clean_title or 'Security Alert')}</b><br>
🖥️ {host_lbl}: {hostname}<br>

<table bordered striped compact>
{''.join(table_rows)}</table>

<details open>
  <summary>📋 {details_lbl}</summary>
  {self._format_html_text(message)}
</details>"""
            return html_out, None

        # ── F. VM & Container Lifecycle ──
        if group == 'vm_ct' or event_type.startswith(('ct_', 'vm_')):
            is_fail = severity in ('CRITICAL', 'ERROR') or 'fail' in event_type or 'crash' in event_type
            is_start = 'start' in event_type or event_type.endswith('_started') or event_type.endswith('_running')
            icon_ct = '🔴' if is_fail else ('🟢' if is_start else '🔵')
            
            vmid_str = f"({vmid})" if vmid else ""
            resource_label = f"{vmname} {vmid_str}".strip()
            vmct_lbl = _runtime_notification_text('channels.email.fields.vmCtId', data) or 'Resource'
            
            # A grouped event, such as updates in several containers, has no guest of its own.
            table_rows = [
                f"  <tr><td><b>🏷️ {vmct_lbl}</b></td><td><code>{_html.escape(resource_label)}</code></td></tr>\n",
            ] if resource_label else []
            table_rows.append(f"  <tr><td><b>⏱️ {sev_lbl}</b></td><td>{sev_val}</td></tr>\n")
            if rendered_fields:
                for k, v in rendered_fields:
                    table_rows.append(f"  <tr><td><b>{_html.escape(k)}</b></td><td>{_html.escape(str(v))}</td></tr>\n")
                    
            html_out = f"""<b>{icon_ct} {_html.escape(clean_title or 'Guest Event')}</b><br>
🖥️ {host_lbl}: {hostname}<br>

<table bordered striped compact>
{''.join(table_rows)}</table>

<details open>
  <summary>📋 {details_lbl}</summary>
  {self._format_html_text(message)}
</details>"""
            return html_out, None

        # ── G. Fallback General ──
        icon_gen = '🔴' if severity == 'CRITICAL' else ('🟡' if severity == 'WARNING' else 'ℹ️')
        cat_val = _runtime_notification_text(f'channels.email.groups.{group}', data) or str(data.get('_group') or data.get('group') or event_type or 'System').title()
        
        table_rows = [
            f"  <tr><td><b>⏱️ {sev_lbl}</b></td><td>{sev_val}</td></tr>\n",
            f"  <tr><td><b>🏷️ {cat_lbl}</b></td><td>{_html.escape(cat_val)}</td></tr>\n",
        ]
        if rendered_fields:
            for k, v in rendered_fields:
                table_rows.append(f"  <tr><td><b>{_html.escape(k)}</b></td><td>{_html.escape(str(v))}</td></tr>\n")
                
        items = data.get('items') or data.get('_items') or []
        if isinstance(items, list) and items:
            tag_items = "<details>" if len(items) > 8 else "<details open>"
            rows = []
            for it in items:
                if isinstance(it, dict):
                    k = list(it.keys())
                    v1 = _html.escape(str(it.get(k[0], ''))) if len(k) > 0 else ''
                    v2 = _html.escape(str(it.get(k[1], ''))) if len(k) > 1 else ''
                    rows.append(f"    <tr><td align=\"left\">{v1}</td><td align=\"center\">{v2}</td></tr>\n")
                else:
                    rows.append(f"    <tr><td colspan=\"2\" align=\"left\">{_html.escape(str(it))}</td></tr>\n")
            details_sec = f"""{tag_items}
  <summary>📋 {details_lbl} ({len(items)})</summary>
  <table bordered striped compact>
{"".join(rows)}  </table>
</details>"""
        else:
            details_sec = f"""<details open>
  <summary>📋 {details_lbl}</summary>
  {self._format_html_text(message)}
</details>"""

        html_out = f"""<b>{icon_gen} {_html.escape(clean_title or 'ProxMenux Notification')}</b><br>
🖥️ {host_lbl}: {hostname}<br>

<table bordered striped compact>
{''.join(table_rows)}</table>

{details_sec}"""
        return html_out, None


    def _post_rich_message(self, html_content: str, keyboard: Optional[List] = None,
                           topic_id: Any = _UNSET, silent: bool = False) -> Dict[str, Any]:
        url = self.API_RICH.format(token=self.bot_token)
        rich_obj = {'html': html_content}
        
        img_bytes = None
        if os.path.exists(self.LOGO_PATH):
            try:
                with open(self.LOGO_PATH, 'rb') as f:
                    img_bytes = f.read()
                rich_obj['media'] = [{
                    'id': 'header',
                    'media': {
                        'type': 'photo',
                        'media': 'attach://header'
                    }
                }]
            except Exception:
                img_bytes = None
                
        boundary = '----WebKitFormBoundary7MA4YWxkTrZu0gW'
        body = bytearray()
        
        def add_field(name, val):
            body.extend(f'--{boundary}\r\n'.encode('utf-8'))
            body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode('utf-8'))
            body.extend(str(val).encode('utf-8'))
            body.extend(b'\r\n')
            
        add_field('chat_id', self.chat_id)
        if silent:
            add_field('disable_notification', 'true')
        resolved_topic = self.topic_id if topic_id is _UNSET else (topic_id or '')
        if resolved_topic:
            try:
                add_field('message_thread_id', int(resolved_topic))
            except ValueError:
                pass
                
        add_field('rich_message', json.dumps(rich_obj))
        if keyboard:
            add_field('reply_markup', json.dumps({'inline_keyboard': keyboard}))
            
        if img_bytes:
            body.extend(f'--{boundary}\r\n'.encode('utf-8'))
            body.extend(b'Content-Disposition: form-data; name="header"; filename="header.png"\r\n')
            body.extend(b'Content-Type: image/png\r\n\r\n')
            body.extend(img_bytes)
            body.extend(b'\r\n')
            
        body.extend(f'--{boundary}--\r\n'.encode('utf-8'))
        
        headers = {
            'Content-Type': f'multipart/form-data; boundary={boundary}',
            'User-Agent': 'ProxMenux-Monitor/1.1'
        }
        
        status_code, resp_text = self._http_request(url, bytes(body), headers)
        if 200 <= status_code < 300:
            return {'success': True, 'error': None}
        return {'success': False, 'error': f'HTTP {status_code}: {resp_text}'}
    
    def send_photo(self, photo_url: str, caption: str = '', topic_id: Any = _UNSET,
                   severity: str = 'INFO') -> Dict[str, Any]:
        """Send a photo to Telegram chat."""
        url = self.API_PHOTO.format(token=self.bot_token)
        payload = {
            'chat_id': self.chat_id,
            'photo': photo_url,
        }
        if self._silent(severity):
            payload['disable_notification'] = True
        resolved_topic = self.topic_id if topic_id is _UNSET else (topic_id or '')
        if resolved_topic:
            try:
                payload['message_thread_id'] = int(resolved_topic)
            except ValueError:
                pass
        if caption:
            payload['caption'] = caption[:1024]
            payload['parse_mode'] = 'HTML'
        
        body = json.dumps(payload).encode()
        headers = {'Content-Type': 'application/json'}
        
        result = self._send_with_retry(
            lambda: self._http_request(url, body, headers)
        )
        result['channel'] = 'telegram'
        return result
    
    def test(self) -> Tuple[bool, str]:
        valid, err = self.validate_config()
        if not valid:
            return False, err
        
        test_title = _runtime_notification_text('test.title') or 'ProxMenux Test'
        test_msg = _runtime_notification_text('test.verify') or 'Notification service is working correctly.\nThis is a test message from ProxMenux Monitor.'
        result = self.send(
            test_title,
            test_msg,
            'INFO',
            data={'_event_type': 'test', '_group': 'other', 'hostname': 'proxmox'}
        )
        return result['success'], result.get('error', '')
    
    def _post_message(self, text: str, topic_id: Any = _UNSET, silent: bool = False) -> Tuple[int, str]:
        url = self.API_BASE.format(token=self.bot_token)
        payload_dict = {
            'chat_id': self.chat_id,
            'text': text,
            'parse_mode': 'HTML',
            'disable_web_page_preview': True,
        }
        if silent:
            payload_dict['disable_notification'] = True
        resolved_topic = self.topic_id if topic_id is _UNSET else (topic_id or '')
        if resolved_topic:
            try:
                payload_dict['message_thread_id'] = int(resolved_topic)
            except ValueError:
                pass
        
        payload = json.dumps(payload_dict).encode('utf-8')
        return self._http_request(url, payload, {'Content-Type': 'application/json'})
    
    def _split_message(self, text: str) -> list:
        """Split Telegram HTML without cutting entities or formatting tags.

        Open formatting tags are closed at the end of a chunk and reopened in
        the next one, so every API request is valid HTML on its own.
        """
        if len(text) <= self.MAX_LENGTH:
            return [text]

        token_re = re.compile(
            r'&(?:#[0-9]+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);|<[^<>]+>|.',
            re.DOTALL,
        )
        entity_re = re.compile(r'&(?:#[0-9]+|#x[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);')
        tag_re = re.compile(r'<\s*(/?)\s*([A-Za-z0-9-]+)(?:\s[^<>]*)?>')
        void_tags = {'br'}

        def _advance(stack, token):
            match = tag_re.fullmatch(token)
            if not match:
                return list(stack)
            closing, name = match.groups()
            name = name.lower()
            next_stack = list(stack)
            if closing:
                if next_stack and next_stack[-1][0] == name:
                    next_stack.pop()
            elif not token.rstrip().endswith('/>') and name not in void_tags:
                next_stack.append((name, token))
            return next_stack

        def _closers(stack):
            return ''.join(f'</{name}>' for name, _ in reversed(stack))

        def _openers(stack):
            return ''.join(opener for _, opener in stack)

        def _plain_chunks(tokens):
            """Drop unsafe formatting while preserving safe visible HTML text."""
            safe_tokens = []
            for token in tokens:
                if tag_re.fullmatch(token):
                    continue
                if entity_re.fullmatch(token) and len(token) <= self.MAX_LENGTH:
                    safe_tokens.append(token)
                    continue
                if entity_re.fullmatch(token) or token in {'&', '<', '>'}:
                    safe_tokens.extend(token_re.findall(self._escape_html(token)))
                else:
                    safe_tokens.append(token)

            plain_chunks = []
            current = ''
            for token in safe_tokens:
                if current and len(current) + len(token) > self.MAX_LENGTH:
                    plain_chunks.append(current)
                    current = ''
                current += token
            if current:
                plain_chunks.append(current)
            return plain_chunks

        tokens = token_re.findall(text)
        probe_tags = []
        unsafe_html = False
        for token in tokens:
            match = tag_re.fullmatch(token)
            if match and match.group(1):
                name = match.group(2).lower()
                if not probe_tags or probe_tags[-1][0] != name:
                    unsafe_html = True
                    break
            next_tags = _advance(probe_tags, token)
            minimum_chunk = len(_openers(probe_tags)) + len(token) + len(_closers(next_tags))
            if len(token) > self.MAX_LENGTH or minimum_chunk > self.MAX_LENGTH:
                unsafe_html = True
                break
            probe_tags = next_tags

        if unsafe_html:
            return _plain_chunks(tokens)

        chunks = []
        current = ''
        open_tags = []
        for token in tokens:
            next_tags = _advance(open_tags, token)
            if current and len(current) + len(token) + len(_closers(next_tags)) > self.MAX_LENGTH:
                chunks.append(current + _closers(open_tags))
                current = _openers(open_tags)
            current += token
            open_tags = _advance(open_tags, token)

        if current:
            chunks.append(current + _closers(open_tags))
        if any(len(chunk) > self.MAX_LENGTH for chunk in chunks):
            return _plain_chunks(tokens)
        return chunks
    
    @staticmethod
    def _format_progress_bar(pct: float, width: int = 10) -> str:
        return _format_progress_bar(pct, width)

    @staticmethod
    def _format_html_text(text: str) -> str:
        import html as _html
        if not text:
            return ''
        escaped = _html.escape(str(text).strip())
        return escaped.replace('\r\n', '\n').replace('\n\n', '<br><br>').replace('\n', '<br>')

    @staticmethod
    def _escape_html(text: str) -> str:
        return (str(text)
                .replace('&', '&amp;')
                .replace('<', '&lt;')
                .replace('>', '&gt;'))


# ─── Gotify ──────────────────────────────────────────────────────

class GotifyChannel(NotificationChannel):
    """Gotify push notification channel with priority mapping."""
    
    PRIORITY_MAP = {
        'OK':       1,
        'INFO':     2,
        'UNKNOWN':  3,
        'WARNING':  5,
        'CRITICAL': 10,
    }
    
    def __init__(self, server_url: str, app_token: str):
        super().__init__()
        self.server_url = server_url.rstrip('/').strip()
        self.app_token = app_token.strip()
    
    def validate_config(self) -> Tuple[bool, str]:
        if not self.server_url:
            return False, 'Server URL is required'
        if not self.app_token:
            return False, 'Application token is required'
        ok, err = _validate_user_webhook_url(self.server_url)
        if not ok:
            return False, f'Invalid Gotify URL: {err}'
        return True, ''
    
    def send(self, title: str, message: str, severity: str = 'INFO',
             data: Optional[Dict] = None) -> Dict[str, Any]:
        priority = self.PRIORITY_MAP.get(severity, 2)
        
        result = self._send_with_retry(
            lambda: self._post_message(title, message, priority), data
        )
        result['channel'] = 'gotify'
        return result
    
    def test(self) -> Tuple[bool, str]:
        valid, err = self.validate_config()
        if not valid:
            return False, err
        
        result = self.send(
            'ProxMenux Test',
            'Notification service is working correctly.\nThis is a test message from ProxMenux Monitor.',
            'INFO'
        )
        return result['success'], result.get('error', '')
    
    def _post_message(self, title: str, message: str, priority: int) -> Tuple[int, str]:
        url = f"{self.server_url}/message?token={self.app_token}"
        payload = json.dumps({
            'title': title,
            'message': message,
            'priority': priority,
            'extras': {
                'client::display': {'contentType': 'text/markdown'}
            }
        }).encode('utf-8')
        
        return self._http_request(url, payload, {'Content-Type': 'application/json'})


# ─── Pushover ────────────────────────────────────────────────────

class PushoverChannel(NotificationChannel):
    """Pushover Messages API channel."""

    API_URL = 'https://api.pushover.net/1/messages.json'
    MAX_TITLE_LENGTH = 250
    MAX_MESSAGE_LENGTH = 1024
    _CREDENTIAL_RE = re.compile(r'^[A-Za-z0-9]{30}$')
    _OPTION_RE = re.compile(r'^[A-Za-z0-9_-]{1,25}$')

    def __init__(self, user_key: str, api_token: str, device: str = '',
                 sound: str = '', critical_priority: str = 'true'):
        super().__init__()
        self.user_key = (user_key or '').strip()
        self.api_token = (api_token or '').strip()
        self.device = (device or '').strip()
        self.sound = (sound or '').strip()
        self.critical_priority = str(critical_priority).lower() == 'true'

    def validate_config(self) -> Tuple[bool, str]:
        if not self.user_key:
            return False, 'Pushover user or group key is required'
        if not self.api_token:
            return False, 'Pushover application API token is required'
        if not self._CREDENTIAL_RE.fullmatch(self.user_key):
            return False, 'Invalid Pushover user or group key format'
        if not self._CREDENTIAL_RE.fullmatch(self.api_token):
            return False, 'Invalid Pushover application API token format'
        if self.device and not self._OPTION_RE.fullmatch(self.device):
            return False, 'Invalid Pushover device name format'
        if self.sound and not self._OPTION_RE.fullmatch(self.sound):
            return False, 'Invalid Pushover sound name format'
        return True, ''

    @staticmethod
    def _truncate(value: str, limit: int) -> str:
        value = value or ''
        if len(value) <= limit:
            return value
        return value[:limit - 1].rstrip() + '…'

    @staticmethod
    def _response_error(body: str) -> str:
        try:
            payload = json.loads(body or '{}')
            errors = payload.get('errors')
            if isinstance(errors, list):
                clean = [str(item)[:160] for item in errors if item]
                if clean:
                    return '; '.join(clean)
            if isinstance(errors, str) and errors:
                return errors[:200]
        except (TypeError, ValueError):
            pass
        return 'Pushover API rejected the request'

    def _post_message(self, title: str, message: str,
                      priority: int) -> Tuple[int, str]:
        payload = {
            'token': self.api_token,
            'user': self.user_key,
            'title': self._truncate(title, self.MAX_TITLE_LENGTH),
            'message': self._truncate(message, self.MAX_MESSAGE_LENGTH),
            'priority': str(priority),
        }
        if self.device:
            payload['device'] = self.device
        if self.sound:
            payload['sound'] = self.sound

        body = urllib.parse.urlencode(payload).encode('utf-8')
        status, response_body = self._http_request(
            self.API_URL,
            body,
            {'Content-Type': 'application/x-www-form-urlencoded'},
        )
        if 200 <= status < 300:
            try:
                response = json.loads(response_body or '{}')
                if response.get('status') == 1:
                    return status, ''
            except (TypeError, ValueError):
                pass
            return 400, self._response_error(response_body)
        return status, self._response_error(response_body)

    def send(self, title: str, message: str, severity: str = 'INFO',
             data: Optional[Dict] = None) -> Dict[str, Any]:
        valid, error = self.validate_config()
        if not valid:
            return {'success': False, 'error': error, 'channel': 'pushover'}

        priority = (
            1
            if self.critical_priority and str(severity or '').upper() == 'CRITICAL'
            else 0
        )
        result = self._send_with_retry(
            lambda: self._post_message(title, message, priority), data
        )
        result['channel'] = 'pushover'
        return result

    def test(self) -> Tuple[bool, str]:
        result = self.send(
            'ProxMenux Test',
            'Pushover is configured correctly. This is a test message from ProxMenux Monitor.',
            'INFO',
        )
        return result['success'], result.get('error', '')


# ─── Discord ─────────────────────────────────────────────────────

class DiscordChannel(NotificationChannel):
    """Discord webhook channel with color-coded embeds."""

    # Discord webhook hard limits (https://discord.com/developers/docs/resources/channel#embed-object-embed-limits)
    MAX_EMBED_DESC = 4096       # per embed description
    MAX_EMBED_TITLE = 256       # per embed title
    MAX_FIELD_VALUE = 1024      # per field value
    MAX_FIELDS = 25             # per embed
    MAX_EMBED_TOTAL = 6000      # title + desc + every field name+value, per embed
    MAX_EMBEDS_PER_MSG = 10     # per webhook POST

    SEVERITY_COLORS = {
        'CRITICAL': 0xED4245,   # red
        'WARNING':  0xFEE75C,   # yellow
        'INFO':     0x5865F2,   # blurple
        'OK':       0x57F287,   # green
        'UNKNOWN':  0x99AAB5,   # grey
    }

    def __init__(self, webhook_url: str):
        super().__init__()
        self.webhook_url = webhook_url.strip()
    
    _DISCORD_HOSTS = {
        'discord.com', 'discordapp.com',
        'ptb.discord.com', 'canary.discord.com',
    }

    def validate_config(self) -> Tuple[bool, str]:
        if not self.webhook_url:
            return False, 'Webhook URL is required'
        # Substring match (`'discord.com/api/webhooks/' in url`) accepted
        # crafted URLs like `http://attacker.example/proxy?u=https://discord.com/api/webhooks/...`.
        # Parse properly: require https + exact discord hostname + the
        # /api/webhooks/<id>/<token> path.
        try:
            from urllib.parse import urlparse as _urlparse
            parsed = _urlparse(self.webhook_url)
        except Exception:
            return False, 'Invalid Discord webhook URL'
        if parsed.scheme != 'https':
            return False, 'Discord webhook must use https://'
        if (parsed.hostname or '').lower() not in self._DISCORD_HOSTS:
            return False, 'Invalid Discord webhook URL (host must be discord.com)'
        if not parsed.path.startswith('/api/webhooks/'):
            return False, 'Invalid Discord webhook URL (path must be /api/webhooks/...)'
        return True, ''
    
    @classmethod
    def _split_description(cls, text: str) -> List[str]:
        """Split `text` into chunks ≤ MAX_EMBED_DESC, preferring line breaks.

        Mass-backup digests issued by /api/notifications used to be capped
        with `message[:2048]`, which silently dropped everything past the
        cut and lost backup results for the trailing VMs/CTs (#220). The
        new flow builds one embed per chunk so Discord renders the whole
        digest. Splitting at "\n" keeps each entry intact; if a single
        line still exceeds the limit (rare — only if a log line is
        pathologically long) we fall back to a hard slice.
        """
        if len(text) <= cls.MAX_EMBED_DESC:
            return [text]
        chunks: List[str] = []
        current = ''
        for line in text.splitlines(keepends=True):
            if len(line) > cls.MAX_EMBED_DESC:
                if current:
                    chunks.append(current)
                    current = ''
                # hard-slice the oversized line
                for i in range(0, len(line), cls.MAX_EMBED_DESC):
                    chunks.append(line[i:i + cls.MAX_EMBED_DESC])
                continue
            if len(current) + len(line) > cls.MAX_EMBED_DESC:
                chunks.append(current)
                current = line
            else:
                current += line
        if current:
            chunks.append(current)
        return chunks

    def send(self, title: str, message: str, severity: str = 'INFO',
             data: Optional[Dict] = None) -> Dict[str, Any]:
        color = self.SEVERITY_COLORS.get(severity, 0x5865F2)

        title = (title or '')[:self.MAX_EMBED_TITLE]
        chunks = self._split_description(message or '')
        timestamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())

        # Build fields once; they only attach to the FIRST embed because
        # Discord's 6000-char-per-embed budget makes repeating them on
        # every chunk wasteful, and visually the metadata only needs to
        # appear once at the head of the message.
        fields: List[Dict[str, Any]] = []
        rendered_fields = (data or {}).get('_rendered_fields', [])
        if rendered_fields:
            fields = [
                {'name': name, 'value': val[:self.MAX_FIELD_VALUE], 'inline': True}
                for name, val in rendered_fields[:self.MAX_FIELDS]
            ]
        elif data:
            if data.get('category'):
                fields.append({'name': _runtime_text('discord.category', data), 'value': data['category'], 'inline': True})
            if data.get('hostname'):
                fields.append({'name': _runtime_text('discord.host', data), 'value': data['hostname'], 'inline': True})
            if data.get('severity'):
                fields.append({'name': _runtime_text('discord.severity', data), 'value': data['severity'], 'inline': True})

        embeds: List[Dict[str, Any]] = []
        for idx, chunk in enumerate(chunks):
            embed: Dict[str, Any] = {
                'description': chunk,
                'color': color,
            }
            if idx == 0:
                # Lead embed carries identity (title + fields).
                embed['title'] = title
                if fields:
                    embed['fields'] = fields
            if idx == len(chunks) - 1:
                # Footer/timestamp on the trailing embed so the reader
                # sees them at the bottom of the whole digest.
                embed['footer'] = {'text': 'ProxMenux Monitor'}
                embed['timestamp'] = timestamp
            embeds.append(embed)

        # Drop any embed whose lead-section (title + fields) plus
        # description would exceed Discord's 6000-char-per-embed cap.
        # This only kicks in when many large fields combine with a
        # chunk that is already near the 4096 description limit.
        embeds = [self._trim_embed_to_budget(e) for e in embeds]

        # POST one or more webhook messages, batching up to
        # MAX_EMBEDS_PER_MSG embeds per request.
        last_result: Dict[str, Any] = {'success': True, 'status': 0, 'response': ''}
        for batch_start in range(0, len(embeds), self.MAX_EMBEDS_PER_MSG):
            batch = embeds[batch_start:batch_start + self.MAX_EMBEDS_PER_MSG]
            last_result = self._send_with_retry(
                lambda b=batch: self._post_webhook_batch(b), data
            )
            if not last_result.get('success'):
                last_result['channel'] = 'discord'
                return last_result
            # Polite gap between sequential messages so a burst of
            # batches doesn't trip Discord's webhook rate limit (5/2s).
            if batch_start + self.MAX_EMBEDS_PER_MSG < len(embeds):
                time.sleep(0.4)

        last_result['channel'] = 'discord'
        return last_result

    @classmethod
    def _trim_embed_to_budget(cls, embed: Dict[str, Any]) -> Dict[str, Any]:
        """Ensure title + description + fields fit MAX_EMBED_TOTAL."""
        used = len(embed.get('title', '')) + len(embed.get('description', ''))
        for f in embed.get('fields', []):
            used += len(f.get('name', '')) + len(f.get('value', ''))
        if used <= cls.MAX_EMBED_TOTAL:
            return embed
        # Easiest correct shrink: clip the description. Fields are
        # individually already capped at 1024 and there are at most 25;
        # the description is where the bulk lives.
        overflow = used - cls.MAX_EMBED_TOTAL
        desc = embed.get('description', '')
        embed['description'] = desc[:max(0, len(desc) - overflow - 1)] + '…'
        return embed
    
    def test(self) -> Tuple[bool, str]:
        valid, err = self.validate_config()
        if not valid:
            return False, err
        
        result = self.send(
            'ProxMenux Test',
            'Notification service is working correctly.\nThis is a test message from ProxMenux Monitor.',
            'INFO'
        )
        return result['success'], result.get('error', '')
    
    def _post_webhook(self, embed: Dict) -> Tuple[int, str]:
        return self._post_webhook_batch([embed])

    def _post_webhook_batch(self, embeds: List[Dict]) -> Tuple[int, str]:
        payload = json.dumps({
            'username': 'ProxMenux',
            'embeds': embeds,
        }).encode('utf-8')

        return self._http_request(
            self.webhook_url, payload, {'Content-Type': 'application/json'}
        )


# ─── Email Channel ──────────────────────────────────────────────

class EmailChannel(NotificationChannel):
    """Email notification channel using SMTP (smtplib) or sendmail fallback.
    
    Config keys:
      host, port, username, password, tls_mode (none|starttls|ssl),
      from_address, to_addresses (comma-separated), subject_prefix, timeout
    """
    
    def __init__(self, config: Dict[str, str]):
        super().__init__()
        self.host = (config.get('host', '') or '').strip()
        self.port = int(config.get('port', 587) or 587)
        self.username = config.get('username', '') or ''
        self.password = config.get('password', '') or ''
        # `dict.get(k, default)` only returns default when the key is MISSING;
        # if the user previously saved an empty string or null, we'd end up
        # with `tls_mode=''` and silently skip STARTTLS — which causes
        # `SMTPNotSupportedError: SMTP AUTH extension not supported by server`
        # on Gmail/Outlook because they only advertise AUTH post-STARTTLS.
        tls_raw = (config.get('tls_mode') or 'starttls').strip().lower()
        if tls_raw not in ('none', 'starttls', 'ssl'):
            tls_raw = 'starttls'
        self.tls_mode = tls_raw
        self.from_address = config.get('from_address', '') or ''
        self.to_addresses = self._parse_recipients(config.get('to_addresses', ''))
        self.subject_prefix = config.get('subject_prefix', '[ProxMenux]') or '[ProxMenux]'
        self.timeout = int(config.get('timeout', 10) or 10)
    
    @staticmethod
    def _parse_recipients(raw) -> list:
        if isinstance(raw, list):
            return [a.strip() for a in raw if a.strip()]
        return [addr.strip() for addr in str(raw).split(',') if addr.strip()]
    
    def validate_config(self) -> Tuple[bool, str]:
        if not self.to_addresses:
            return False, 'No recipients configured'
        if not self.from_address:
            return False, 'No from address configured'
        # Credentials without an explicit SMTP host would silently fall back to
        # `/usr/sbin/sendmail`, which ignores username/password entirely — the
        # test returns OK because Postfix queued the message, but the relay is
        # never authenticated and the mail rots in the local mailq. Reported by
        # Ignacio Seijo: "dejando host/puerto en blanco el test pasa pero el
        # correo nunca llega".
        if (self.username or self.password) and not self.host:
            return False, ('SMTP credentials provided but no host configured. '
                           'Set host (e.g. smtp.gmail.com) and port (587) — '
                           'without a host the message goes to the local MTA '
                           'and your username/password are ignored.')
        # Must have SMTP host OR local sendmail available
        if not self.host:
            import os
            if not os.path.exists('/usr/sbin/sendmail'):
                return False, 'No SMTP host configured and /usr/sbin/sendmail not found'
        # Reject configurations that would send credentials in cleartext over
        # the network. Loopback (`localhost` / `127.0.0.1`) and the local-only
        # sendmail path are exempt — those don't traverse a wire that an
        # attacker could sniff. Audit Tier 6 (Notification stack — SMTP TLS).
        host_lower = (self.host or '').lower()
        is_local = host_lower in ('', 'localhost', 'localhost.localdomain', '127.0.0.1', '::1')
        if (self.tls_mode == 'none' and self.username and self.password and not is_local):
            return False, ('SMTP TLS is disabled but credentials would travel over plain '
                           'text. Use STARTTLS or SSL/TLS, or remove the username/password.')
        return True, ''
    
    def send(self, title: str, message: str, severity: str = 'INFO',
             data: Optional[Dict] = None) -> Dict[str, Any]:
        subject = f"{self.subject_prefix} [{severity}] {title}"
        
        def _do_send():
            if self.host:
                return self._send_smtp(subject, message, severity, data)
            else:
                return self._send_sendmail(subject, message, severity, data)
        
        return self._send_with_retry(_do_send, data)
    
    def _send_smtp(self, subject: str, body: str, severity: str,
                   data: Optional[Dict] = None) -> Tuple[int, str]:
        import smtplib
        from email.message import EmailMessage
        
        msg = EmailMessage()
        msg['Subject'] = subject
        msg['From'] = self.from_address
        msg['To'] = ', '.join(self.to_addresses)
        msg.set_content(body)
        
        # Add HTML alternative
        html_body = self._format_html(subject, body, severity, data)
        if html_body:
            msg.add_alternative(html_body, subtype='html')
        
        server = None
        try:
            import ssl as _ssl
            
            if self.tls_mode == 'ssl':
                ctx = _ssl.create_default_context()
                server = smtplib.SMTP_SSL(self.host, self.port,
                                          timeout=self.timeout, context=ctx)
                server.ehlo()
            else:
                server = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
                server.ehlo()
                if self.tls_mode == 'starttls':
                    ctx = _ssl.create_default_context()
                    server.starttls(context=ctx)
                    server.ehlo()  # Re-identify after TLS -- server re-announces AUTH
            
            if self.username and self.password:
                # If the server doesn't advertise AUTH after our EHLO sequence,
                # smtplib's `login()` raises `SMTPNotSupportedError` with the
                # opaque message "SMTP AUTH extension not supported by server".
                # That fired for users who left tls_mode blank or pointed at
                # port 587 without STARTTLS — Gmail only advertises AUTH after
                # the TLS handshake. Surface the real reason here.
                if not server.has_extn('auth'):
                    hint = (
                        f"server={self.host}:{self.port} tls_mode={self.tls_mode}"
                    )
                    if self.tls_mode == 'none':
                        return 0, (
                            'SMTP server did not advertise AUTH after EHLO. '
                            'TLS is disabled — most providers (Gmail, Outlook, '
                            'Office365) only allow login after STARTTLS or SSL. '
                            f'Switch TLS Mode to STARTTLS (port 587) or SSL/TLS '
                            f'(port 465). [{hint}]'
                        )
                    return 0, (
                        'SMTP server did not advertise AUTH after EHLO. '
                        'Verify the host/port/TLS combination. For Gmail use '
                        'smtp.gmail.com:587 with STARTTLS and an App Password '
                        '(https://myaccount.google.com/apppasswords); for '
                        f'Outlook use smtp.office365.com:587 with STARTTLS. [{hint}]'
                    )
                server.login(self.username, self.password)

            server.send_message(msg)
            server.quit()
            server = None
            return 200, 'OK'
        except smtplib.SMTPAuthenticationError as e:
            return 0, f'SMTP authentication failed (check username/password or app-specific password): {e}'
        except smtplib.SMTPNotSupportedError as e:
            return 0, (f'SMTP AUTH not supported by server. '
                       f'TLS mode: {self.tls_mode}, port: {self.port}. '
                       f'Gmail/Outlook require STARTTLS on 587 or SSL/TLS on 465. '
                       f'For Gmail, generate an App Password at '
                       f'https://myaccount.google.com/apppasswords. Detail: {e}')
        except smtplib.SMTPConnectError as e:
            return 0, f'SMTP connection failed: {e}'
        except smtplib.SMTPException as e:
            return 0, f'SMTP error: {e}'
        except _ssl.SSLError as e:
            return 0, f'TLS/SSL error (check TLS mode and port): {e}'
        except (OSError, TimeoutError) as e:
            return 0, f'Connection error: {e}'
        finally:
            if server:
                try:
                    server.quit()
                except Exception:
                    pass
    
    def _send_sendmail(self, subject: str, body: str, severity: str,
                       data: Optional[Dict] = None) -> Tuple[int, str]:
        import os
        import subprocess
        from email.message import EmailMessage
        
        sendmail = '/usr/sbin/sendmail'
        if not os.path.exists(sendmail):
            return 0, 'sendmail not found at /usr/sbin/sendmail'
        
        msg = EmailMessage()
        msg['Subject'] = subject
        msg['From'] = self.from_address or 'proxmenux@localhost'
        msg['To'] = ', '.join(self.to_addresses)
        msg.set_content(body)
        
        # Add HTML alternative
        html_body = self._format_html(subject, body, severity, data)
        if html_body:
            msg.add_alternative(html_body, subtype='html')
        
        try:
            proc = subprocess.run(
                [sendmail, '-t', '-oi'],
                input=msg.as_string(), capture_output=True, text=True, timeout=30
            )
            if proc.returncode == 0:
                return 200, 'OK'
            return 0, f'sendmail failed (rc={proc.returncode}): {proc.stderr[:200]}'
        except subprocess.TimeoutExpired:
            return 0, 'sendmail timed out after 30s'
        except Exception as e:
            return 0, f'sendmail error: {e}'
    
    # Severity -> accent colour + label
    _SEV_STYLE = {
        'CRITICAL': {'color': '#dc2626', 'bg': '#fef2f2', 'border': '#fecaca', 'label': 'Critical'},
        'WARNING':  {'color': '#d97706', 'bg': '#fffbeb', 'border': '#fde68a', 'label': 'Warning'},
        'INFO':     {'color': '#2563eb', 'bg': '#eff6ff', 'border': '#bfdbfe', 'label': 'Information'},
        'OK':       {'color': '#16a34a', 'bg': '#f0fdf4', 'border': '#bbf7d0', 'label': 'Resolved'},
    }
    _SEV_DEFAULT = {'color': '#6b7280', 'bg': '#f9fafb', 'border': '#e5e7eb', 'label': 'Notice'}

    # Group -> human-readable section header for the email
    _GROUP_LABELS = {
        'vm_ct':     'Virtual Machine / Container',
        'backup':    'Backup & Snapshot',
        'resources': 'System Resources',
        'storage':   'Storage',
        'network':   'Network',
        'security':  'Security',
        'cluster':   'Cluster',
        'services':  'System Services',
        'health':    'Health Monitor',
        'updates':   'System Updates',
        'other':     'System Notification',
    }

    def _format_html(self, subject: str, body: str, severity: str,
                     data: Optional[Dict] = None) -> str:
        """Build a professional HTML email with structured data sections."""
        import html as html_mod
        import time as _time

        data = data or {}
        sev = dict(self._SEV_STYLE.get(severity, self._SEV_DEFAULT))
        severity_key = severity.lower() if severity in self._SEV_STYLE else 'default'
        sev['label'] = _runtime_text(f'email.severity.{severity_key}', data)

        # Determine group for section header
        event_type = data.get('_event_type', '')
        if event_type in {'oom_kill', 'health_degraded'}:
            # The body is the same reason in the language of the reader.
            data = {**data, 'reason': body}
        if event_type == 'backup_complete':
            outcome = data.get('backup_outcome')
            if outcome == 'confirmed':
                sev.update(self._SEV_STYLE['OK'])
                status = 'completed'
            elif outcome == 'completed_with_warnings':
                sev.update(self._SEV_STYLE['WARNING'])
                status = 'completed_with_warnings'
            elif outcome == 'failed':
                sev.update(self._SEV_STYLE['CRITICAL'])
                status = 'failed'
            else:
                sev.update(self._SEV_DEFAULT)
                status = 'unconfirmed'
            sev['label'] = _runtime_text(f'email.status.{status}', data)
        group = data.get('_group', 'other')
        # Scoped inline mail-compatible wrapping for authoritative raw-context
        # bodies, including restore bodies released from quiet hours.
        backup_email = event_type in {'backup_complete', 'backup_fail'}
        wrap_body = (event_type in {'temp_high', 'system_restore_completed'}
                     or backup_email or data.get('_restore_summary') or data.get('_backup_summary'))
        temp_cell_wrap = 'word-wrap:break-word;overflow-wrap:break-word;word-break:break-word;' if wrap_body else ''
        temp_table_layout = 'table-layout:fixed;' if wrap_body else ''
        # Keep wrapping event-scoped; unrelated mail remains byte-identical.
        context_email = backup_email
        backup_title_wrap = temp_cell_wrap if context_email else ''
        backup_metadata_layout = 'table-layout:fixed;' if context_email else ''
        section_label = _runtime_text(f'email.groups.{group}', data)
        report_label = _runtime_text('email.report', data, group=section_label)
        host_label = _runtime_text('email.host', data)
        footer_label = _runtime_text('email.footer', data)

        # Timestamp
        ts = data.get('timestamp', '') or _time.strftime('%Y-%m-%d %H:%M:%S UTC', _time.gmtime())

        # ── Build structured detail rows from known data fields ──
        detail_rows = self._build_detail_rows(data, event_type, group, html_mod)

        # The temperature renderer has already validated whether both
        # measurements exist and localized its sampled-span detail. Its body
        # is authoritative: raw fields can otherwise print a misleading °C
        # value for an incomplete manual/persisted payload and hide the body.
        if event_type == 'temp_high':
            detail_rows = []

        # Structured email skips the plain body. Keep its process sample
        # once, alongside the CPU value, threshold and core count.
        sample = data.get('_cpu_sample')
        if event_type == 'cpu_high' and detail_rows and isinstance(sample, str) and body.endswith(sample):
            detail_rows.extend(('', html_mod.escape(line)) for line in sample.splitlines() if line)

        # Vzdump bodies are authoritative multi-item inventories. Keep their
        # lines exactly once, but retain the localized structured status row;
        # the remaining structured backup metadata only duplicates the report.
        if event_type in {'backup_complete', 'backup_fail'}:
            status_label = html_mod.escape(
                _runtime_text('email.fields.status', data)
            )
            detail_rows = [row for row in detail_rows if row[0] == status_label]
            detail_rows.extend(
                ('', html_mod.escape(line.strip()))
                for line in body.split('\n') if line.strip()
            )
            # A metadata-only/manual body may be generic. Keep actionable raw
            # context once, without restoring duplicated inventory metadata.
            reason = data.get('reason', '')
            if backup_email and reason and len(reason) <= 80 and reason not in body:
                detail_rows.append((html_mod.escape(_runtime_text('email.fields.reason', data)),
                                    html_mod.escape(reason)))

        if event_type == 'system_restore_completed' or data.get('_restore_summary'):
            # The endpoint's warnings_block and task counts live in the
            # localized body, not the generic services Event row.
            detail_rows = [('', html_mod.escape(line if data.get('_quiet_hours_summary') else line.strip()))
                           for line in body.split('\n') if line.strip()]

        # ── Fallback: if no structured rows, render body text lines ──
        if not detail_rows:
            for line in body.split('\n'):
                stripped = line.strip()
                if not stripped:
                    continue
                # Try to split "Label: value" patterns. A bullet line of a
                # digest ("• 14:47  title"), a clock time and a URL are not one.
                if ':' in stripped and not stripped.startswith('•'):
                    lbl, _, val = stripped.partition(':')
                    clock = lbl[-1:].isdigit() and val[:2].isdigit()
                    if val.strip() and len(lbl) < 40 and not clock and not val.startswith('//'):
                        detail_rows.append((html_mod.escape(lbl.strip()), html_mod.escape(val.strip())))
                        continue
                detail_rows.append(('', html_mod.escape(stripped)))

        # ── Render detail rows as HTML table ──
        rows_html = ''
        summary_whitespace = 'white-space:pre-wrap;' if data.get('_quiet_hours_summary') and data.get('_restore_summary') else ''
        for label, value in detail_rows:
            if label:
                rows_html += f'''<tr>
  <td style="padding:8px 12px;font-size:13px;color:#374151;font-weight:500;white-space:nowrap;vertical-align:top;border-bottom:1px solid #e5e7eb;">{label}</td>
  <td style="padding:8px 12px;font-size:13px;color:#111827;border-bottom:1px solid #e5e7eb;{temp_cell_wrap}">{value}</td>
</tr>'''
            else:
                # Full-width row (no label, just description text)
                rows_html += f'''<tr>
  <td colspan="2" style="padding:8px 12px;font-size:13px;color:#1f2937;border-bottom:1px solid #e5e7eb;{temp_cell_wrap}{summary_whitespace}">{value}</td>
</tr>'''

        # ── Reason / details block (long text, displayed separately) ──
        reason = data.get('reason', '')
        reason_html = ''
        if reason and len(reason) > 80 and not (
                (event_type == 'temp_high' or backup_email) and reason in body):
            reason_html = f'''
<div style="margin:16px 0 0;padding:12px 16px;border:1px solid #d1d5db;border-radius:6px;">
  <p style="margin:0 0 4px;font-size:11px;font-weight:600;color:#374151;text-transform:uppercase;letter-spacing:0.05em;">{_runtime_text('email.details', data)}</p>
  <p style="margin:0;font-size:13px;color:#1f2937;line-height:1.6;white-space:pre-wrap;{temp_cell_wrap}">{html_mod.escape(reason)}</p>
</div>'''

        # ── Clean subject for display (remove prefix if present) ──
        display_title = subject
        for prefix in [self.subject_prefix, '[CRITICAL]', '[WARNING]', '[INFO]', '[OK]']:
            display_title = display_title.replace(prefix, '').strip()

        return f'''<!DOCTYPE html>
<html lang="{html_mod.escape(str(data.get('_notification_language', 'en')))}">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background-color:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;">
<div style="max-width:640px;margin:24px auto;background:#ffffff;border-radius:8px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,0.1);border:1px solid #d1d5db;">

  <!-- Header -->
  <div style="padding:20px 28px;background:#f8f9fa;border-bottom:1px solid {sev['border']};">
    <table width="100%" cellpadding="0" cellspacing="0" border="0">
      <tr>
        <td>
          <h1 style="margin:0;font-size:18px;font-weight:700;color:#111827;letter-spacing:-0.02em;">ProxMenux Monitor</h1>
          <p style="margin:4px 0 0;font-size:12px;color:#4b5563;">{html_mod.escape(report_label)}</p>
        </td>
        <td style="text-align:right;vertical-align:top;">
          <span style="display:inline-block;padding:4px 12px;border-radius:4px;font-size:11px;font-weight:600;letter-spacing:0.05em;color:{sev['color']};background:{sev['bg']};border:1px solid {sev['border']};">{sev['label'].upper()}</span>
        </td>
      </tr>
    </table>
  </div>

  <!-- Title bar -->
  <div style="padding:16px 28px;background:{sev['bg']};border-bottom:1px solid {sev['border']};">
    <h2 style="margin:0;font-size:15px;font-weight:600;color:{sev['color']};{backup_title_wrap}">{html_mod.escape(display_title)}</h2>
  </div>

  <!-- Body -->
  <div style="padding:24px 28px;">
    <!-- Metadata -->
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom:16px;{backup_metadata_layout}">
      <tr>
        <td style="font-size:12px;color:#4b5563;{backup_title_wrap}">
          {html_mod.escape(host_label)}: <strong style="color:#111827;">{html_mod.escape(data.get('hostname', ''))}</strong>
        </td>
        <td style="font-size:12px;color:#4b5563;text-align:right;">
          {html_mod.escape(ts)}
        </td>
      </tr>
    </table>

    <!-- Detail table -->
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #d1d5db;border-radius:6px;overflow:hidden;{temp_table_layout}">
      {rows_html}
    </table>

    {reason_html}
  </div>

  <!-- Footer -->
  <div style="padding:14px 28px;border-top:1px solid #d1d5db;">
    <table width="100%" cellpadding="0" cellspacing="0" border="0">
      <tr>
        <td style="font-size:11px;color:#4b5563;">{html_mod.escape(footer_label)}</td>
        <td style="font-size:11px;color:#4b5563;text-align:right;">proxmenux.com</td>
      </tr>
    </table>
  </div>

</div>
</body>
</html>'''

    @staticmethod
    def _build_detail_rows(data: Dict, event_type: str, group: str,
                           html_mod) -> list:
        """Build structured (label, value) rows from event data.
        
        Returns list of (label_html, value_html) tuples.
        An empty label means a full-width descriptive row.
        """
        esc = html_mod.escape
        rows = []
        field_keys = {
            'VM/CT ID': 'vmCtId', 'Name': 'name', 'Action': 'action',
            'Target Node': 'targetNode', 'Reason': 'reason', 'Storage': 'storage',
            'Status': 'status', 'Size': 'size', 'Duration': 'duration',
            'Snapshot': 'snapshot', 'Metric': 'metric', 'Current Value': 'currentValue',
            'Threshold': 'threshold', 'CPU Cores': 'cpuCores', 'Memory': 'memory',
            'Temperature': 'temperature', 'Mount Point': 'mountPoint', 'Usage': 'usage',
            'Available': 'available', 'Device': 'device', 'Severity': 'severity',
            'Storage Name': 'storageName', 'Type': 'type', 'Interface': 'interface',
            'Latency': 'latency', 'Event': 'event', 'Source IP': 'sourceIp',
            'Username': 'username', 'Service': 'service', 'Jail': 'jail',
            'Failures': 'failures', 'Change': 'change', 'Node': 'node',
            'Quorum': 'quorum', 'Nodes Affected': 'nodesAffected', 'Process': 'process',
            'Details': 'reason', 'Category': 'category',
            'Previous Severity': 'previousSeverity', 'Active Issues': 'activeIssues',
            'Total Updates': 'totalUpdates', 'Security Updates': 'securityUpdates',
            'Proxmox Updates': 'proxmoxUpdates', 'Kernel Updates': 'kernelUpdates',
            'Important Packages': 'importantPackages', 'Current Version': 'currentVersion',
            'New Version': 'newVersion',
        }
        language_data = data

        def _event_label() -> str:
            return _runtime_notification_text(f'templates.{event_type}.label', language_data)
        
        def _add(label: str, value, fmt: str = ''):
            """Add a localized row if value is truthy."""
            original_label = label
            label = _runtime_text(f"email.fields.{field_keys[label]}", language_data)
            v = str(value).strip() if value else ''
            if not v or v == '0' and original_label not in ('Failures',):
                return
            if fmt == 'backup_error':
                rows.append((esc(label), f'<span style="color:#dc2626;font-weight:600;">{esc(v)}</span>'))
            elif fmt == 'severity':
                sev_colors = {
                    'CRITICAL': '#dc2626', 'WARNING': '#d97706',
                    'INFO': '#2563eb', 'OK': '#16a34a',
                }
                c = sev_colors.get(v, '#6b7280')
                rows.append((esc(label), f'<span style="color:{c};font-weight:600;">{esc(v)}</span>'))
            elif fmt == 'code':
                rows.append((esc(label), f'<code style="padding:2px 6px;background:#f3f4f6;border-radius:3px;font-family:monospace;font-size:12px;">{esc(v)}</code>'))
            elif fmt == 'bold':
                rows.append((esc(label), f'<strong>{esc(v)}</strong>'))
            else:
                rows.append((esc(label), esc(v)))

        # ── Common fields present in most events ──
        
        # ── VM / CT events ──
        if group == 'vm_ct':
            _add('VM/CT ID', data.get('vmid'), 'code')
            _add('Name', data.get('vmname'), 'bold')
            action = _runtime_notification_text(f'templates.{event_type}.label', data)
            _add('Action', action)
            _add('Target Node', data.get('target_node'))
            _add('Reason', data.get('reason'))

        # ── Backup events ──
        elif group == 'backup':
            _add('VM/CT ID', data.get('vmid'), 'code')
            _add('Name', data.get('vmname'), 'bold')
            # Storage / destination — the piece a multi-PBS operator needs to
            # tell which target the backup ran against. Reported gap: emails
            # showed no way to distinguish which PBS failed with 2+ configured.
            _add('Storage', data.get('storage') or data.get('storage_name'), 'code')
            if event_type == 'backup_complete' and data.get('backup_outcome') != 'confirmed':
                status_key = ('failed' if data.get('backup_outcome') == 'failed'
                              else 'completed_with_warnings' if data.get('backup_outcome') == 'completed_with_warnings'
                              else 'unconfirmed')
            else:
                status_key = 'failed' if 'fail' in event_type else 'completed' if 'complete' in event_type else 'started'
            _add('Status', _runtime_text(f'email.status.{status_key}', language_data),
                 'backup_error' if status_key == 'failed' else '')
            _add('Size', data.get('size'))
            _add('Duration', data.get('duration'))
            _add('Snapshot', data.get('snapshot_name'), 'code')
            # For backup_complete/fail with parsed body, add short reason only
            reason = data.get('reason', '')
            if reason and len(reason) <= 80:
                _add('Details', reason)

        # ── Resources ──
        elif group == 'resources':
            _add('Metric', _event_label())
            _add('Current Value', data.get('value'), 'bold')
            _add('Threshold', data.get('threshold'))
            _add('CPU Cores', data.get('cores'))
            _add('Memory', f"{data.get('used', '')} / {data.get('total', '')}" if data.get('used') else '')
            _add('Temperature', f"{data.get('value')}C" if 'temp' in event_type else '')

        # ── Storage ──
        elif group == 'storage':
            if 'disk_space' in event_type:
                _add('Mount Point', data.get('mount'), 'code')
                _add('Usage', f"{data.get('used')}%", 'bold')
                _add('Available', data.get('available'))
            elif 'io_error' in event_type:
                _add('Device', data.get('device'), 'code')
                _add('Severity', data.get('severity', ''), 'severity')
            elif 'unavailable' in event_type:
                _add('Storage Name', data.get('storage_name'), 'bold')
                _add('Type', data.get('storage_type'), 'code')
                reason = data.get('reason', '')
                if reason and len(reason) <= 80:
                    _add('Details', reason)

        # ── Network ──
        elif group == 'network':
            _add('Interface', data.get('interface'), 'code')
            _add('Latency', f"{data.get('value')}ms" if data.get('value') else '')
            _add('Threshold', f"{data.get('threshold')}ms" if data.get('threshold') else '')
            reason = data.get('reason', '')
            if reason and len(reason) <= 80:
                _add('Details', reason)

        # ── Security ──
        elif group == 'security':
            _add('Event', _event_label())
            _add('Source IP', data.get('source_ip'), 'code')
            _add('Username', data.get('username'), 'code')
            _add('Service', data.get('service'))
            _add('Jail', data.get('jail'), 'code')
            _add('Failures', data.get('failures'))
            _add('Change', data.get('change_details'))

        # ── Cluster ──
        elif group == 'cluster':
            _add('Event', _event_label())
            _add('Node', data.get('node_name'), 'bold')
            _add('Quorum', data.get('quorum'))
            _add('Nodes Affected', data.get('entity_list'))

        # ── Services ──
        elif group == 'services':
            _add('Service', data.get('service_name'), 'code')
            _add('Process', data.get('process'), 'code')
            _add('Event', _event_label())
            reason = data.get('reason', '')
            if reason and len(reason) <= 80:
                _add('Details', reason)

        # ── Health monitor ──
        elif group == 'health':
            _add('Category', data.get('category'), 'bold')
            _add('Severity', data.get('severity', ''), 'severity')
            if data.get('original_severity'):
                _add('Previous Severity', data.get('original_severity'), 'severity')
            _add('Duration', data.get('duration'))
            _add('Active Issues', data.get('count'))
            reason = data.get('reason', '')
            if reason and len(reason) <= 80:
                _add('Details', reason)

        # ── Updates ──
        elif group == 'updates':
            _add('Total Updates', data.get('total_count'), 'bold')
            _add('Security Updates', data.get('security_count'))
            _add('Proxmox Updates', data.get('pve_count'))
            _add('Kernel Updates', data.get('kernel_count'))
            imp = data.get('important_list', '')
            if imp and imp != 'none':
                # Render each package on its own line inside a single cell
                pkg_lines = [l.strip() for l in imp.split('\n') if l.strip()]
                if pkg_lines:
                    pkg_html = '<br>'.join(
                        f'<code style="padding:1px 5px;background:#f3f4f6;border-radius:3px;font-family:monospace;font-size:12px;">{esc(p)}</code>'
                        for p in pkg_lines
                    )
                    rows.append((esc(_runtime_text('email.fields.importantPackages', language_data)), pkg_html))
            _add('Current Version', data.get('current_version'), 'code')
            # `new_version` is the field used by generic package-update events;
            # driver-update templates (nvidia, coral) populate `latest_version`.
            # Read both so the tabular row is never empty when the template's
            # title/body already printed the new version.
            _add('New Version', data.get('new_version') or data.get('latest_version'), 'code')

        # ── Generic system events ──
        elif group == 'system':
            _add('Event', _event_label())
            reason = data.get('reason', '')
            if reason and len(reason) <= 80:
                _add('Details', reason)

        # ── Other / unknown ──
        else:
            reason = data.get('reason', '')
            if reason and len(reason) <= 80:
                _add('Details', reason)

        return rows
    
    def test(self) -> Tuple[bool, str]:
        # Lazy import to avoid a circular dependency with notification_manager,
        # which already imports from this module at load time.
        from notification_manager import _resolve_display_hostname
        hostname = _resolve_display_hostname()
        result = self.send(
            'ProxMenux Test Notification',
            'This is a test notification from ProxMenux Monitor.\n'
            'If you received this, your email channel is working correctly.',
            'INFO',
            data={
                'hostname': hostname,
                '_event_type': 'webhook_test',
                '_group': 'other',
                'reason': 'Email notification channel connectivity verified successfully. '
                          'You will receive alerts from ProxMenux Monitor at this address.',
            }
        )
        return result.get('success', False), result.get('error', '')


# ─── Apprise ─────────────────────────────────────────────────────

class _AppriseLogCapture(logging.Handler):
    """Buffers records emitted by the `apprise` logger during a single
    notify() call so the surrounding channel can surface the real
    failure reason — e.g. "error=400" plus the destination's response
    body — instead of the opaque "transport failure" string
    apprise.notify() leaves behind on a False return.

    Captures everything at DEBUG so the response body (which apprise's
    custom_json plugin logs only at DEBUG) is available; `summary()`
    keeps the output bounded for UI display."""

    def __init__(self) -> None:
        super().__init__()
        self.records: List[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.records.append(record)
        except Exception:
            pass

    def summary(self) -> str:
        """Concise digest of the captured records — WARNING+ messages
        first (the failure reason), then a single "Response Details"
        DEBUG line if present (the destination's reply body, useful for
        decoding 400s like `{"error": "field X missing"}`). Capped per
        line so a noisy plugin can't blow past the 200-char truncation
        `_send_with_retry` applies on the way out."""
        warn_msgs: List[str] = []
        response_body: str = ''
        for r in self.records:
            try:
                msg = r.getMessage()
            except Exception:
                continue
            if not msg:
                continue
            if r.levelno >= logging.WARNING:
                if msg not in warn_msgs:
                    warn_msgs.append(msg[:160])
            elif 'Response Details' in msg and not response_body:
                # Plugin logs the body as `Response Details:\r\n%r` — the
                # %r already wraps the bytes in repr(b'…'), strip it for
                # readability.
                body = msg.split('Response Details:', 1)[1].strip()
                if body.startswith(("b'", 'b"')):
                    body = body[2:]
                if body.endswith(("'", '"')):
                    body = body[:-1]
                body = body.replace('\\r\\n', ' ').replace('\\n', ' ').strip()
                if body:
                    response_body = body[:300]
        parts: List[str] = []
        if warn_msgs:
            parts.extend(warn_msgs)
        if response_body:
            parts.append(f'response: {response_body}')
        return ' | '.join(parts)


class AppriseChannel(NotificationChannel):
    """Apprise meta-channel — a single URL talks to ~80 services.

    Apprise (https://github.com/caronc/apprise) is a Python library that
    normalises a wide catalogue of notification destinations behind a
    single URL scheme: `tgram://`, `discord://`, `slack://`, `gotify://`,
    `ntfy://`, `matrix://`, `mailto://`, `pover://`, `signal://`, etc.
    The operator pastes one URL and ProxMenux delegates the transport.

    Requested in issue #207 by @0berkampf. Implemented as a *separate
    channel type* (not a replacement for the native Telegram / Gotify /
    Discord / Email channels), so installs that already have a working
    native channel don't need to migrate — Apprise is opt-in for users
    who want to reach a service we don't support natively.

    The library is loaded lazily on first send. Older deployments that
    haven't installed it yet surface a clean validation error instead
    of crashing the notification manager at import time.
    """

    def __init__(self, url: str):
        super().__init__()
        self.url = (url or '').strip()

    # Lazy import so installs that haven't picked up the new dep yet
    # don't crash on module load. Each call re-imports cheaply — Python
    # caches the module reference after the first hit.
    def _load_apprise(self):
        try:
            import apprise  # type: ignore
            return apprise
        except ImportError:
            return None

    def validate_config(self) -> Tuple[bool, str]:
        if not self.url:
            return False, 'Apprise URL is required'
        apprise = self._load_apprise()
        if apprise is None:
            return False, (
                'apprise library not installed in this deployment. '
                'Reinstall ProxMenux Monitor or run `pip install apprise` '
                'inside the AppImage environment.'
            )
        # `add(url)` returns True only if Apprise recognised the scheme
        # — useful as a syntactic validation without sending anything.
        try:
            apobj = apprise.Apprise()
            ok = apobj.add(self.url)
            if not ok:
                return False, 'Apprise rejected the URL (unrecognised scheme or bad format)'
        except Exception as e:
            return False, f'Apprise rejected the URL: {e}'
        return True, ''

    def _severity_to_notify_type(self, apprise_mod, severity: str):
        """Map ProxMenux severities to Apprise NotifyType constants so
        services that render severity (e.g. Pushover priority, ntfy
        priority headers) get the right indicator."""
        sev = (severity or '').upper()
        if sev == 'CRITICAL':
            return apprise_mod.NotifyType.FAILURE
        if sev == 'WARNING':
            return apprise_mod.NotifyType.WARNING
        if sev in ('SUCCESS', 'OK'):
            return apprise_mod.NotifyType.SUCCESS
        return apprise_mod.NotifyType.INFO

    def send(self, title: str, message: str, severity: str = 'INFO',
             data: Optional[Dict] = None) -> Dict[str, Any]:
        ok, err = self.validate_config()
        if not ok:
            return {'success': False, 'error': err, 'channel': 'apprise'}

        # Rate limit (shared with the other channels) before dispatch.
        def _send_via_apprise() -> Tuple[int, str]:
            apprise = self._load_apprise()
            if apprise is None:
                # Shouldn't happen — validate_config caught it above —
                # but defend in depth so the retry loop reports cleanly.
                return 0, 'apprise library not available'

            # Capture Apprise's internal logger during notify(). When the
            # plugin (jsons://, ntfy://, slack://, ...) gets a non-2xx
            # from the destination it logs at WARNING with the HTTP
            # status code — e.g. "Failed to send JSON POST notification:
            # error=400.". Without this capture, `notify()` just returns
            # False and we'd surface a useless "transport failure" with
            # no clue why. Reported by a beta user on 2026-05-30: jsons://
            # → HTTP 400 from their webhook, no way to see the 400 in
            # the Monitor UI.
            apprise_logger = logging.getLogger('apprise')
            handler = _AppriseLogCapture()
            handler.setLevel(logging.DEBUG)
            prev_level = apprise_logger.level
            apprise_logger.addHandler(handler)
            # Drop the logger to DEBUG only while notify() runs so we
            # also capture the destination's response body (apprise
            # plugins emit that line at DEBUG). _AppriseLogCapture.summary
            # caps the included output, so this doesn't flood the UI.
            apprise_logger.setLevel(logging.DEBUG)
            try:
                apobj = apprise.Apprise()
                apobj.add(self.url)
                sent = apobj.notify(
                    body=message or '',
                    title=title or '',
                    notify_type=self._severity_to_notify_type(apprise, severity),
                )
            except Exception as e:
                apprise_logger.removeHandler(handler)
                apprise_logger.setLevel(prev_level)
                return 0, str(e)
            apprise_logger.removeHandler(handler)
            apprise_logger.setLevel(prev_level)

            if sent:
                return 200, ''

            # `notify` returns False iff every URL endpoint rejected.
            # Surface the warnings the apprise plugin emitted so the
            # operator can see the actual HTTP status / reason.
            detail = handler.summary()
            if not detail:
                detail = 'destination rejected the notification (no detail from apprise)'
            return 500, detail

        result = self._send_with_retry(_send_via_apprise, data)
        result['channel'] = 'apprise'
        return result

    def test(self) -> Tuple[bool, str]:
        result = self.send(
            title='ProxMenux Monitor — Test',
            message='Apprise channel is configured correctly. If you can read this, the URL is valid and the service accepted the notification.',
            severity='INFO',
        )
        return bool(result.get('success')), result.get('error') or ''


# ─── Channel Factory ─────────────────────────────────────────────

CHANNEL_TYPES = {
    'telegram': {
        'name': 'Telegram',
        'config_keys': ['bot_token', 'chat_id', 'topic_id', 'silent_noncritical'],
        # The topic is only for groups with topics.
        'required_keys': ['bot_token', 'chat_id'],
        'class': TelegramChannel,
    },
    'gotify': {
        'name': 'Gotify',
        'config_keys': ['url', 'token'],
        'class': GotifyChannel,
    },
    'discord': {
        'name': 'Discord',
        'config_keys': ['webhook_url'],
        'class': DiscordChannel,
    },
    'email': {
        'name': 'Email (SMTP)',
        'config_keys': ['host', 'port', 'username', 'password', 'tls_mode',
                        'from_address', 'to_addresses', 'subject_prefix'],
        # Without a host the local sendmail delivers; without a user, no login.
        'required_keys': ['from_address', 'to_addresses'],
        'class': EmailChannel,
    },
    'pushover': {
        'name': 'Pushover',
        'config_keys': ['user_key', 'api_token', 'device', 'sound',
                        'critical_priority'],
        'required_keys': ['user_key', 'api_token'],
        'class': PushoverChannel,
    },
    'apprise': {
        'name': 'Apprise',
        'config_keys': ['url'],
        'class': AppriseChannel,
    },
}


def create_channel(channel_type: str, config: Dict[str, str]) -> Optional[NotificationChannel]:
    """Create a channel instance from type name and config dict.

    Args:
        channel_type: 'telegram', 'gotify', 'discord', 'email', 'pushover',
                      or 'apprise'
        config: Dict with channel-specific keys (see CHANNEL_TYPES)

    Returns:
        Channel instance or None if creation fails
    """
    try:
        if channel_type == 'telegram':
            rf_val = config.get('rich_format', True)
            is_rf = str(rf_val).lower() in ('true', '1', 'yes') if isinstance(rf_val, str) else bool(rf_val)
            rc_val = config.get('rich_cards', False)
            is_rc = str(rc_val).lower() in ('true', '1', 'yes') if isinstance(rc_val, str) else bool(rc_val)
            return TelegramChannel(
                bot_token=config.get('bot_token', ''),
                chat_id=config.get('chat_id', ''),
                topic_id=config.get('topic_id', ''),
                rich_format=is_rf,
                rich_cards=is_rc,
                category_topics=config.get('category_topics'),
                silent_noncritical=config.get('silent_noncritical', False),
            )
        elif channel_type == 'gotify':
            return GotifyChannel(
                server_url=config.get('url', ''),
                app_token=config.get('token', '')
            )
        elif channel_type == 'discord':
            return DiscordChannel(
                webhook_url=config.get('webhook_url', '')
            )
        elif channel_type == 'email':
            return EmailChannel(config)
        elif channel_type == 'pushover':
            return PushoverChannel(
                user_key=config.get('user_key', ''),
                api_token=config.get('api_token', ''),
                device=config.get('device', ''),
                sound=config.get('sound', ''),
                critical_priority=config.get('critical_priority', 'true'),
            )
        elif channel_type == 'apprise':
            return AppriseChannel(url=config.get('url', ''))
    except Exception as e:
        print(f"[NotificationChannels] Failed to create {channel_type}: {e}")
    return None
