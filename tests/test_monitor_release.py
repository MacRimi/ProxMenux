"""Monitor release checks. No external traffic or host service actions."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'AppImage/scripts'))
import proxmenux_release as release
import proxmenux_version_status as versions


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for module in (versions, release):
            self.enterContext(patch.object(module, 'ROOT', self.root))
        versions._cache.clear()
        self.addCleanup(versions._cache.clear)
        (self.root / 'version.txt').write_text('1.3.0')
        self.enterContext(patch.object(versions.urllib.request, 'urlopen',
                                      side_effect=lambda *a, **k: io.BytesIO(b'1.3.1')))
        self.state = Mock(return_value={'state': 'idle'})
        self.run = Mock(return_value=(True, {}))
        self.system = self.enterContext(patch.object(release.subprocess, 'run'))
        self.system.return_value.returncode = 0
        self.responds = self.enterContext(patch.object(release, '_monitor_responds', return_value=True))
        self.data = dict(confirm=True, expected_channel='stable', channel='stable',
                         installed='1.3.0', expected_version='1.3.1')

    def request(self, admin=True, **kw):
        return release.start(dict(self.data, **kw), self.run, self.state, can_switch=admin)[1]

    def test_strict_confirmation_and_stale_or_invalid_requests(self):
        for args in [dict(confirm=1), dict(channel=[]), dict(channel='main'),
                     dict(channel='beta'), dict(channel='beta', confirm_channel_change='true')]:
            self.assertEqual(self.request(**args), 400)
        for args in [dict(expected_channel='beta'), dict(installed='1.3.1'), dict(expected_version='1.3.2')]:
            self.assertEqual(self.request(**args), 409)
        (self.root / 'version.txt').write_text('1.3.1')
        self.assertEqual(self.request(installed='1.3.1'), 409)
        self.run.assert_not_called()
        self.system.assert_not_called()

    def test_same_channel_and_acknowledged_switch(self):
        self.assertEqual(self.request(), 202)
        self.assertEqual(self.run.call_args.args[1][:6],
                         ['/usr/bin/flock', '-n', '-E', '75', '--close', release.LOCK])
        self.assertEqual(self.run.call_args.args[1][-4:], ['stable', '1.3.0', 'stable', '1.3.1'])
        self.assertEqual(self.request(channel='beta', confirm_channel_change=True), 202)
        self.assertEqual(self.run.call_args.args[1][-2:], ['beta', '1.3.1'])
        (self.root / 'beta_version.txt').write_text('1.3.2')
        self.assertEqual(self.request(expected_channel='beta', installed='1.3.2'), 400)
        self.assertEqual(self.request(expected_channel='beta', installed='1.3.2',
                                      confirm_channel_change=True), 202)

    def test_only_an_administrator_changes_the_channel(self):
        for args in [dict(channel='beta'), dict(channel='beta', confirm_channel_change=True)]:
            self.assertEqual(self.request(admin=False, **args), 403)
        self.run.assert_not_called()
        self.assertEqual(self.request(admin=False), 202)
        (self.root / 'beta_version.txt').write_text('1.3.0')
        self.assertEqual(self.request(admin=False, expected_channel='beta',
                                      confirm_channel_change=True), 403)
        self.assertEqual(self.request(admin=False, expected_channel='beta', channel='beta'), 202)

    def test_overlap_rejected_and_completed_unit_released(self):
        with release._launch:
            self.assertEqual(self.request(), 409)
        for state in ('running', 'unknown'):
            self.state.return_value = {'state': state}
            self.assertEqual(self.request(), 409)
        self.system.assert_not_called()
        self.run.assert_not_called()
        self.state.return_value = {'state': 'success'}
        self.system.side_effect = OSError()
        self.assertEqual(self.request(), 503)
        self.run.assert_not_called()
        self.system.side_effect = None
        self.assertEqual(self.request(), 202)
        self.assertEqual(self.system.call_args.args[0], ['systemctl', 'stop', release.UNIT + '.service'])

    def test_download_errors_never_execute_partial_script(self):
        self.system.side_effect = subprocess.CalledProcessError(1, 'wget')
        with self.assertRaises(subprocess.CalledProcessError):
            release.install('stable', '1.3.0', 'beta', '1.3.1')
        self.system.assert_called_once()

    def test_zero_exit_with_old_monitor_is_not_success(self):
        def execute(argv, **kwargs):
            if argv[0] == 'wget':
                Path(argv[-2]).write_text('exit 0')
            return Mock(returncode=0, stdout="active")
        self.system.side_effect = execute
        with patch.object(release, '_monitor_id', return_value='unchanged'):
            with self.assertRaisesRegex(RuntimeError, 'did not restart'):
                release.install('stable', '1.3.0', 'stable', '1.3.1')

    def _installer(self, *, status, active, start_error=False, version=None):
        def execute(argv, **kwargs):
            if argv[0] == 'wget':
                Path(argv[-2]).write_text('exit 0')
            elif argv[-1] == '--update':
                if version:
                    (self.root / 'version.txt').write_text(version)
                if status:
                    raise subprocess.CalledProcessError(status, argv)
            elif argv[:4] == ['systemctl', 'show', '-p', 'ActiveState']:
                return Mock(stdout=active)
            elif argv[:2] == ['systemctl', 'start'] and start_error:
                raise subprocess.CalledProcessError(5, argv)
            return Mock(returncode=0, stdout="active")
        self.system.side_effect = execute
        self.enterContext(patch.object(release, '_monitor_id', side_effect=['old', 'new']))

    def test_nonzero_exit_recovers_stopped_monitor_and_keeps_failure(self):
        self._installer(status=42, active='inactive')
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            release.install('stable', '1.3.0', 'stable', '1.3.1')
        self.assertEqual(failed.exception.returncode, 42)
        self.assertEqual(self.system.call_args.args[0], ['systemctl', 'start', 'proxmenux-monitor.service'])

    def test_recovery_error_does_not_replace_installer_error(self):
        self._installer(status=42, active='failed', start_error=True)
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            release.install('stable', '1.3.0', 'stable', '1.3.1')
        self.assertEqual(failed.exception.returncode, 42)
        self.assertEqual(self.system.call_args.args[0], ['systemctl', 'start', 'proxmenux-monitor.service'])

    def test_failing_installer_leaves_active_service_alone(self):
        self._installer(status=43, active='active')
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            release.install('stable', '1.3.0', 'stable', '1.3.1')
        self.assertEqual(failed.exception.returncode, 43)
        self.assertFalse(any(c.args[0][:2] == ['systemctl', 'start'] for c in self.system.call_args_list))

    def test_zero_exit_with_stopped_monitor_still_fails_after_recovery(self):
        self._installer(status=0, active='inactive')
        with self.assertRaisesRegex(RuntimeError, 'left Monitor stopped'):
            release.install('stable', '1.3.0', 'stable', '1.3.1')
        self.assertEqual(self.system.call_args.args[0], ['systemctl', 'start', 'proxmenux-monitor.service'])

    def test_activating_monitor_not_ready_yet(self):
        self._installer(status=0, active='activating')
        self.responds.side_effect = [False, True]
        with patch.object(release.time, 'sleep') as sleep:
            release.install('stable', '1.3.0', 'stable', '1.3.0')
        sleep.assert_called_once_with(1)
        self.assertEqual(self.responds.call_count, 2)
        self.assertFalse(any(c.args[0][:2] == ['systemctl', 'start'] for c in self.system.call_args_list))

    def test_unknown_service_state_cannot_trigger_start(self):
        self._installer(status=0, active='')
        with self.assertRaisesRegex(RuntimeError, 'Cannot confirm'):
            release.install('stable', '1.3.0', 'stable', '1.3.1')
        self.assertFalse(any(c.args[0][:2] == ['systemctl', 'start'] for c in self.system.call_args_list))


    def test_active_monitor_never_ready_is_not_success(self):
        self._installer(status=0, active='active')
        self.responds.return_value = False
        with patch.object(release.time, 'monotonic', side_effect=[0, 31]):
            with self.assertRaisesRegex(RuntimeError, 'did not answer'):
                release.install('stable', '1.3.0', 'stable', '1.3.0')
        self.assertFalse(any(c.args[0][:2] == ['systemctl', 'start'] for c in self.system.call_args_list))

    def _leave_beta(self, *, active, status=0, after=None):
        beta = self.root / 'beta_version.txt'
        beta.write_text('1.3.1')
        (self.root / 'monitor-releases.json').write_text('{}')
        (self.root / 'install_proxmenux_beta.sh').write_text('exit 0')
        config = self.root / 'config.json'
        config.write_text(json.dumps({'beta_program': {'status': 'active'}, 'beta_version': '1.3.1',
                                      'install_branch': 'develop', 'other': 123}))
        self._installer(status=status, active=active)
        execute = self.system.side_effect

        def leave(argv, **kwargs):
            if argv[-1] == '--update':
                beta.unlink()
                if after:
                    after()
            return execute(argv, **kwargs)
        self.system.side_effect = leave
        return config

    def _assert_beta_removed(self, config):
        self.assertEqual(json.loads(config.read_text()), {'other': 123})
        self.assertFalse((self.root / 'monitor-releases.json').exists())
        self.assertFalse((self.root / 'install_proxmenux_beta.sh').exists())

    def test_leave_beta_finishes_before_waiting_for_a_slow_monitor(self):
        config = self._leave_beta(active='active')
        self.responds.return_value = False
        with patch.object(release.time, 'monotonic', side_effect=[0, 31]):
            with self.assertRaisesRegex(RuntimeError, 'did not answer'):
                release.install('beta', '1.3.1', 'stable', '1.3.0')
        self._assert_beta_removed(config)

    def test_leave_beta_finishes_when_installer_left_monitor_stopped(self):
        config = self._leave_beta(active='inactive')
        with self.assertRaisesRegex(RuntimeError, 'left Monitor stopped'):
            release.install('beta', '1.3.1', 'stable', '1.3.0')
        self._assert_beta_removed(config)

    def test_leave_beta_finishes_after_a_late_error_and_keeps_the_exit_code(self):
        config = self._leave_beta(active='failed', status=42)
        config.write_text(json.dumps(dict(json.loads(config.read_text()), update_available={'beta': True})))
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            release.install('beta', '1.3.1', 'stable', '1.3.0')
        self.assertEqual(failed.exception.returncode, 42)
        self.assertEqual(self.system.call_args.args[0], ['systemctl', 'start', 'proxmenux-monitor.service'])
        self._assert_beta_removed(config)
        self._installer(status=0, active='active', version='1.3.2')
        release.install('stable', '1.3.0', 'stable', '1.3.2')
        self._assert_beta_removed(config)

    def test_a_different_stable_version_still_removes_beta_settings(self):
        for status, error in ((0, RuntimeError), (42, subprocess.CalledProcessError)):
            with self.subTest(status=status):
                config = self._leave_beta(active='active', status=status)
                with self.assertRaises(error):
                    release.install('beta', '1.3.1', 'stable', '1.3.2')
                self._assert_beta_removed(config)

    def test_a_corrupt_configuration_replaced_by_the_installer_is_accepted(self):
        config = self._leave_beta(active='active', after=lambda: config.write_text('{"other": 123}'))
        config.write_text('{')
        release.install('beta', '1.3.1', 'stable', '1.3.0')
        self.assertEqual(json.loads(config.read_text()), {'other': 123})

    def test_preferences_already_saved_on_the_new_channel_survive(self):
        def save():
            versions.save_preferences(dict(versions.preferences(), notify_beta=True,
                                           expected=dict(notify_beta=False, show_all_channels=False)))
        config = self._leave_beta(active='active', after=save)
        release.install('beta', '1.3.1', 'stable', '1.3.0')
        self.assertEqual(json.loads(config.read_text()), {'other': 123})
        self.assertTrue(versions.preferences()['notify_beta'])

    def test_leaving_beta_does_not_overwrite_a_concurrent_channel_edit(self):
        for key in ('beta_program', 'beta_version', 'install_branch'):
            with self.subTest(key=key):
                def edit():
                    data = json.loads(config.read_text())
                    data[key] = {'status': 'edited'}
                    config.write_text(json.dumps(data))
                config = self._leave_beta(active='active', after=edit)
                with self.assertRaisesRegex(RuntimeError, 'changed'):
                    release.install('beta', '1.3.1', 'stable', '1.3.0')
                self.assertEqual(json.loads(config.read_text())[key], {'status': 'edited'})
                self.assertTrue((self.root / 'monitor-releases.json').exists())

    def test_a_beta_marker_alone_does_not_enable_beta_in_the_console(self):
        prefs = self.root / 'monitor-releases.json'
        prefs.write_text('{}')
        self._installer(status=0, active='active')
        execute = self.system.side_effect

        def enter(argv, **kwargs):
            if argv[-1] == '--update':
                (self.root / 'beta_version.txt').write_text('1.3.1')
            return execute(argv, **kwargs)
        self.system.side_effect = enter
        with self.assertRaisesRegex(RuntimeError, 'Change Release Channel'):
            release.install('stable', '1.3.0', 'beta', '1.3.1')
        self.assertTrue(prefs.exists())

    def test_settings_write_failure_does_not_replace_the_installer_error_or_prevent_recovery(self):
        self._leave_beta(active='failed', status=42)
        with patch.object(release, '_write_json', side_effect=OSError('read-only')), \
                patch('sys.stderr', new_callable=io.StringIO) as errors, \
                self.assertRaises(subprocess.CalledProcessError) as failed:
            release.install('beta', '1.3.1', 'stable', '1.3.0')
        self.assertEqual(failed.exception.returncode, 42)
        self.assertEqual(self.system.call_args.args[0], ['systemctl', 'start', 'proxmenux-monitor.service'])
        self.assertIn('read-only', errors.getvalue())
        self.assertTrue((self.root / 'monitor-releases.json').exists())

    def test_unreadable_configuration_does_not_prevent_recovery(self):
        self._leave_beta(active='inactive').write_text('{')
        with self.assertRaisesRegex(RuntimeError, 'left Monitor stopped'):
            release.install('beta', '1.3.1', 'stable', '1.3.0')
        self.assertEqual(self.system.call_args.args[0], ['systemctl', 'start', 'proxmenux-monitor.service'])

    def test_leave_beta_preserves_unrelated_configuration(self):
        beta = self.root / 'beta_version.txt'
        beta.write_text('1.3.1')
        config = self.root / 'config.json'
        config.write_text(json.dumps({'beta_program': {'status': 'active'}, 'other': 123}))
        versions.save_preferences(dict(versions.preferences(), notify_beta=False,
                                       expected=dict(notify_beta=True, show_all_channels=True)))

        def execute(argv, **kwargs):
            if argv[0] == 'wget':
                self.assertEqual(argv[-1], release.INSTALLERS['stable'])
                Path(argv[-2]).write_text('exit 0')
            elif argv[-1] == '--update':
                beta.unlink()
            return Mock(returncode=0, stdout="active")

        self.system.side_effect = execute
        with patch.object(release, '_monitor_id', side_effect=['old', 'new']):
            release.install('beta', '1.3.1', 'stable', '1.3.0')
        self.assertEqual(json.loads(config.read_text()), {'other': 123})
        self.assertEqual(versions.preferences(), dict(channel='stable', notify_beta=False,
                                                      show_all_channels=False))


class MonitorProbeTest(unittest.TestCase):
    def test_loopback_only_ignores_redirects_and_non_monitor_replies(self):
        with patch.object(release.http.client, 'HTTPConnection') as http, \
                patch.object(release.http.client, 'HTTPSConnection') as https:
            http.return_value.getresponse.return_value.status = 302
            https.return_value.getresponse.side_effect = [
                Mock(status=200, read=Mock(return_value=b'{"auth_enabled": "yes"}')),
                Mock(status=200, read=Mock(return_value=b'{"auth_enabled": false}')),
            ]
            self.assertTrue(release._monitor_responds())
            for client in (http, https):
                self.assertEqual([c.args for c in client.call_args_list], [('127.0.0.1', 8008), ('::1', 8008)])
                self.assertEqual(client.return_value.close.call_count, 2)
                for call in client.return_value.request.call_args_list:
                    self.assertEqual(call.args, ('GET', '/api/auth/status'))
                    self.assertEqual(call.kwargs, {})

    def test_invalid_or_unreachable_listener(self):
        with patch.object(release.http.client, 'HTTPConnection') as http, \
                patch.object(release.http.client, 'HTTPSConnection') as https:
            http.return_value.request.side_effect = TimeoutError()
            https.return_value.getresponse.return_value = Mock(status=200, read=Mock(return_value=b'bad'))
            self.assertFalse(release._monitor_responds())


if __name__ == '__main__':
    unittest.main()
