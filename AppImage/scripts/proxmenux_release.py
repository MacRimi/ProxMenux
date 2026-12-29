"""Run a confirmed Monitor release change independently of the web service."""
import http.client
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import time

from host_update_controls import LOCK
from proxmenux_version_status import ROOT, _read_version, _write_json, active_channel, version_status

INSTALLERS = {
    'stable': 'https://raw.githubusercontent.com/MacRimi/ProxMenux/main/install_proxmenux.sh',
    'beta': 'https://raw.githubusercontent.com/MacRimi/ProxMenux/develop/install_proxmenux_beta.sh',
}
UNIT = 'proxmenux-action-self-update'
_launch = threading.Lock()


def start(data, run, state, *, can_switch=False):
    """`can_switch`: whether who asks may move the host to the other channel."""
    if not isinstance(data, dict) or data.get('confirm') is not True:
        return {'error': 'Confirmation required'}, 400
    target = data.get('channel')
    if target not in ('stable', 'beta'):
        return {'error': 'Unknown release channel'}, 400
    if not _launch.acquire(blocking=False):
        return {'error': 'Update already in progress'}, 409
    try:
        previous = state(UNIT)['state']
        if previous not in ('idle', 'success', 'failed', 'cancelled'):
            return {'error': 'Update in progress or state unavailable'}, 409
        source = active_channel()
        if data.get('expected_channel') != source:
            return {'error': 'Installed channel changed'}, 409
        if target != source and not can_switch:
            return {'error': 'Only an administrator can change the release channel'}, 403
        if target != source and data.get('confirm_channel_change') is not True:
            return {'error': 'Channel change acknowledgement required'}, 400
        status = version_status(force=True)
        release = status['channels'].get(target, {})
        if (status['channel'] != source or not status['installed']
                or status['installed'] != data.get('installed')
                or release.get('state') not in ('current', 'available')
                or release['available'] != data.get('expected_version')
                or (source == target and release['state'] != 'available')):
            return {'error': 'Release unavailable or changed. Refresh and confirm again.'}, 409
        # RemainAfterExit keeps successful units loaded. Never stop a running installer.
        if previous == 'success':
            try:
                stopped = subprocess.run(['systemctl', 'stop', UNIT + '.service'],
                                         timeout=10, capture_output=True).returncode
            except (OSError, subprocess.SubprocessError):
                stopped = None
            if stopped not in (0, 5):  # 5: the unit is no longer loaded.
                return {'error': 'Cannot release the previous update unit'}, 503
        ok, error = run(UNIT, ['/usr/bin/flock', '-n', '-E', '75', '--close', LOCK,
                               '/usr/bin/python3', '-B', str(Path(__file__).resolve()),
                               source, status['installed'], target, release['available']],
                        description='ProxMenux Monitor release update')
        if not ok:
            return {'error': error.get('error', 'Cannot start update')}, error.get('status', 500)
        return state(UNIT), 202
    finally:
        _launch.release()


def _monitor_id():
    value = subprocess.run(['systemctl', 'show', '-p', 'InvocationID', '--value',
                            'proxmenux-monitor.service'], capture_output=True,
                           text=True, timeout=10, check=True).stdout.strip()
    if not value:
        raise RuntimeError('Cannot identify the running Monitor')
    return value


def _monitor_responds():
    # Probe the public login endpoint on loopback only. No proxy, redirects,
    # credentials or cached results. Monitor can use a self-signed certificate.
    for address in ('127.0.0.1', '::1'):
        for tls in (False, True):
            if tls:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
                connection = http.client.HTTPSConnection(address, 8008, timeout=1, context=context)
            else:
                connection = http.client.HTTPConnection(address, 8008, timeout=1)
            try:
                connection.request('GET', '/api/auth/status')
                response = connection.getresponse()
                if response.status == 200:
                    data = json.loads(response.read(16384))
                    if isinstance(data, dict) and type(data.get('auth_enabled')) is bool:
                        return True
            except (OSError, ValueError, http.client.HTTPException):
                pass
            finally:
                connection.close()
    return False


def _wait_for_monitor():
    deadline = time.monotonic() + 30
    while not _monitor_responds():
        if time.monotonic() >= deadline:
            raise RuntimeError('Monitor did not answer after startup')
        time.sleep(1)


def _recover_if_stopped():
    state = subprocess.run(['systemctl', 'show', '-p', 'ActiveState', '--value',
                            'proxmenux-monitor.service'], text=True, capture_output=True,
                           timeout=10, check=True).stdout.strip()
    if state in ('inactive', 'failed'):
        subprocess.run(['systemctl', 'start', 'proxmenux-monitor.service'], timeout=60, check=True)
        _wait_for_monitor()
        raise RuntimeError('Installer left Monitor stopped. Monitor is responding again')
    if state not in ('active', 'activating', 'reloading'):
        raise RuntimeError('Cannot confirm Monitor startup')


def _preferences_id():
    try:
        info = (ROOT / 'monitor-releases.json').stat()
    except OSError:
        return None
    return info.st_ino, info.st_mtime_ns


def _console_config():
    try:
        config = json.loads((ROOT / 'config.json').read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return config if isinstance(config, dict) else None


def _finish_channel_change(source, target, preferences, before):
    # The settings follow the installed channel, whichever version it brought.
    if source == target or active_channel() != target:
        return
    config = _console_config()
    if target == 'stable':
        # Match set_stable_release_config in the console.
        keys = ('beta_program', 'beta_version', 'install_branch')
        # The installer replaces a corrupt file with one without these keys.
        if config is None or any(config.get(key) != (before or {}).get(key) for key in keys):
            raise RuntimeError('Release settings changed or unreadable during installation')
        if config:
            for key in keys:
                config.pop(key, None)
            flags = config.get('update_available', {})
            if isinstance(flags, dict):
                flags.pop('beta', None)
                flags.pop('beta_version', None)
                if not flags:
                    config.pop('update_available', None)
            monitor = config.get('proxmenux_monitor', {})
            if isinstance(monitor, dict) and monitor.get('status') == 'beta_updated':
                monitor['status'] = 'updated'
            _write_json(ROOT / 'config.json', config)
        (ROOT / 'install_proxmenux_beta.sh').unlink(missing_ok=True)
    else:
        # The beta installer writes the marker before enabling the console.
        beta = (config or {}).get('beta_program')
        if not isinstance(beta, dict) or beta.get('status') != 'active':
            raise RuntimeError('Beta was not enabled. Retry from Settings > Change Release Channel in the console.')
    # The restarted Monitor may have saved preferences for the new channel.
    if preferences is not None and _preferences_id() == preferences:
        (ROOT / 'monitor-releases.json').unlink(missing_ok=True)


def install(source, installed, target, version):
    # Load all helpers before starting. The installer may replace the AppImage.
    url = INSTALLERS[target]
    with tempfile.TemporaryDirectory(prefix='proxmenux-release-') as folder:
        script = Path(folder) / 'install.sh'
        subprocess.run(['wget', '-q', '--timeout=30', '--tries=2', '-O', str(script), url],
                       check=True, timeout=90)
        if not script.stat().st_size:
            raise RuntimeError('Empty installer')
        subprocess.run(['/bin/bash', '-n', str(script)], check=True)
        if source != active_channel() or installed != _read_version(source):
            raise RuntimeError('Installation changed while downloading')
        previous = _monitor_id()
        preferences = _preferences_id() if source != target else None
        before = _console_config() if source == 'beta' and target == 'stable' else None
        try:
            subprocess.run(['/bin/bash', str(script), '--update'], check=True)
        except subprocess.CalledProcessError:
            # The installer can fail after replacing the version files.
            try:
                _finish_channel_change(source, target, preferences, before)
            except (OSError, ValueError, RuntimeError) as error:
                print(error, file=sys.stderr)
                if target == 'stable':
                    print('Retry from Settings > Change Release Channel in the console.', file=sys.stderr)
            # Even a failed installer may have already stopped the service.
            # Keep its original error if recovery fails as well.
            try:
                _recover_if_stopped()
            except (OSError, subprocess.SubprocessError, RuntimeError) as recovery:
                print(recovery, file=sys.stderr)
            raise
    # The installer can return zero after a Monitor installation warning.
    # Settings follow the installed channel even when the Monitor did not start.
    try:
        _finish_channel_change(source, target, preferences, before)
    finally:
        _recover_if_stopped()
    if previous == _monitor_id():
        raise RuntimeError('Installer did not restart Monitor')
    if active_channel() != target:
        raise RuntimeError('Installed release does not match the confirmed release')
    if _read_version(target) != version:
        raise RuntimeError('Installed release does not match the confirmed release')
    _wait_for_monitor()


if __name__ == '__main__':
    install(*sys.argv[1:])
