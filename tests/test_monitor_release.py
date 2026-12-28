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
        self.data = dict(confirm=True, expected_channel='stable', channel='stable',
                         installed='1.3.0', expected_version='1.3.1')

    def request(self, **kw):
        return release.start(dict(self.data, **kw), self.run, self.state)[1]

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
            return Mock(returncode=0)
        self.system.side_effect = execute
        with patch.object(release, '_monitor_id', return_value='unchanged'):
            with self.assertRaisesRegex(RuntimeError, 'did not restart'):
                release.install('stable', '1.3.0', 'stable', '1.3.1')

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
            return Mock(returncode=0)

        self.system.side_effect = execute
        with patch.object(release, '_monitor_id', side_effect=['old', 'new']):
            release.install('beta', '1.3.1', 'stable', '1.3.0')
        self.assertEqual(json.loads(config.read_text()), {'other': 123})
        self.assertEqual(versions.preferences(), dict(channel='stable', notify_beta=False,
                                                      show_all_channels=False))


if __name__ == '__main__':
    unittest.main()
