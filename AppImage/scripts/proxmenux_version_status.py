"""Shared release checks and host-wide Monitor preferences."""
import http.client
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import re
import threading
import time
import urllib.request

ROOT = Path('/usr/local/share/proxmenux')
URLS = {
    'stable': 'https://raw.githubusercontent.com/MacRimi/ProxMenux/main/version.txt',
    'beta': 'https://raw.githubusercontent.com/MacRimi/ProxMenux/develop/beta_version.txt',
}
TTL = 1800
RETRY = 60
_lock = threading.Lock()
_cache = {}


def _version(text):
    if not isinstance(text, str) or not re.fullmatch(r'\d{1,8}(?:\.\d{1,8}){1,5}', text):
        raise ValueError('Invalid version')
    parts = tuple(map(int, text.split('.')))
    return parts + (0,) * (6-len(parts))


def active_channel():
    return 'beta' if (ROOT / 'beta_version.txt').exists() else 'stable'


def preferences():
    channel = active_channel()
    default = channel == 'beta'
    try:
        data = json.loads((ROOT / 'monitor-releases.json').read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict) or data.get('channel') != channel:
        data = {}
    return dict(channel=channel, show_all_channels=default or data.get('show_all_channels') is True,
                notify_beta=data.get('notify_beta') if type(data.get('notify_beta')) is bool else default)


def _write_json(path, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
        try:
            json.dump(data, out, indent=2)
            out.flush()
            if path.exists():
                stat = path.stat()
                os.fchmod(out.fileno(), stat.st_mode & 0o777)
                os.fchown(out.fileno(), stat.st_uid, stat.st_gid)
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


class StalePreferences(Exception):
    pass


def save_preferences(data):
    with _lock:
        current = preferences()
        keys = ('show_all_channels', 'notify_beta')
        if not isinstance(data, dict):
            raise ValueError('Invalid preferences')
        data = data.copy()
        expected = data.pop('expected', None)
        if (data.keys() != current.keys() or not isinstance(expected, dict)
                or expected.keys() != set(keys)
                or any(type(expected[k]) is not bool for k in keys)
                or any(type(data[k]) is not bool for k in keys)):
            raise ValueError('Invalid preferences')
        if data['channel'] != current['channel'] or any(expected[k] != current[k] for k in keys):
            raise StalePreferences
        if current['channel'] == 'beta' and not data['show_all_channels']:
            raise ValueError('Invalid or stale preferences')
        if data != current:
            _write_json(ROOT / 'monitor-releases.json', data)
        return data


def _read_version(channel):
    name = 'beta_version.txt' if channel == 'beta' else 'version.txt'
    try:
        installed = (ROOT / name).read_text().strip()
        _version(installed)
        return installed
    except (OSError, ValueError):
        return None


def _probe(channel, installed, force):
    cache = _cache.get(channel, {})
    age = time.monotonic() - cache.get('attempt', -float('inf'))
    if force or not 0 <= age < (RETRY if cache.get('failed') else TTL):
        try:
            req = urllib.request.Request(URLS[channel], headers={'User-Agent': 'ProxMenux-Monitor'})
            with urllib.request.urlopen(req, timeout=3) as response:
                latest = response.read(129).decode('utf-8').strip()
            _version(latest)
            cache = dict(attempt=time.monotonic(), version=latest, failed=False,
                         checked_at=datetime.now(timezone.utc).isoformat())
        except (OSError, ValueError, http.client.HTTPException):
            cache = dict(cache, attempt=time.monotonic(), failed=True)
        _cache[channel] = cache
    state = 'unknown'
    if installed and cache.get('version') and not cache.get('failed'):
        state = 'available' if _version(cache['version']) > _version(installed) else 'current'
    return dict(state=state, installed=installed, available=cache.get('version'),
                checked_at=cache.get('checked_at'))


def version_status(*, force=False):
    with _lock:
        settings = preferences()
        channel = settings['channel']
        installed = _read_version(channel)
        if not installed:
            return dict(settings, state='unknown', installed=None, available=None,
                        checked_at=None, channels={})
        # A beta install also has a stable base version. Compare like with like.
        channels = {name: _probe(name, _read_version(name) or installed, force)
                    for name in URLS}
        return dict(settings, channels=channels, **channels[channel])


def update_flags(status):
    flags = {}
    for channel in URLS:
        info = status['channels'].get(channel, {})
        shown = status['show_all_channels'] or channel == status['channel']
        flags[channel] = shown and info.get('state') == 'available'
        flags[channel + '_version'] = info['available'] if flags[channel] else ''
    return flags


def record_updates(status):
    path = ROOT / 'config.json'
    with _lock:
        if status['channel'] != active_channel():
            return
        config = json.loads(path.read_text()) if path.exists() else {}
        flags = update_flags(status)
        if not isinstance(config, dict) or config.get('update_available') == flags:
            return
        config['update_available'] = flags
        _write_json(path, config)
