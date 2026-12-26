"""An exec probe must finish within the service's remaining startup budget."""
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))
import oci_stack_native as native


class StackExecDeadlineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        check = dict(type='exec', argv=['check'], timeout_seconds=5, url='http://localhost/')
        service = dict(vmid=4800, name='web', frontend=True, healthcheck=check)
        member = {'vmid': 4800, 'deployment': {}, 'stack': {'deployment': {'services': [service]}}}
        self.adapter = native.NativeAdapter(root/'registry', root/'journal',
                                            {'members': [member], 'primary_vmid': 4800})
        self.now = 0
        self.enterContext(patch.object(native, 'time')).monotonic.side_effect = lambda: self.now
        native.time.sleep.side_effect = self.advance
        self.enterContext(patch.object(self.adapter, 'is_running', side_effect=self.running))
        self.web = self.enterContext(patch.object(self.adapter, 'web_answers'))
        self.enterContext(patch.object(native.member_tx, 'init_ended', return_value=False))
        self.enterContext(patch.object(native.member_tx, 'space_note', return_value=''))
        self.enterContext(patch.object(native.uncaught_log, 'report'))
        self.enterContext(patch.object(native.member_tx.gpu_devices, 'validate_runtime'))
        self.enterContext(patch.object(native.member_tx, 'run', side_effect=AssertionError('unbounded probe')))
        self.launch = self.enterContext(patch.object(native.subprocess, 'Popen'))
        self.proc = self.launch.return_value.__enter__.return_value
        self.log = self.enterContext(patch.object(native.member_tx, 'log'))
        self.kill = self.enterContext(patch.object(native.os, 'killpg'))

    def advance(self, seconds):
        self.now += seconds

    def running(self, vmid):
        self.advance(1)
        return True

    def test_timeout_stops_the_group_and_skips_http(self):
        def expire(timeout):
            self.advance(timeout)
            raise subprocess.TimeoutExpired('pct', timeout)
        self.proc.wait.side_effect = expire
        with self.assertRaises(native.NotReady):
            self.adapter.service_ready(4800)
        self.launch.assert_called_once_with(['pct', 'exec', '4800', '--', 'check'],
                                            start_new_session=True, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.proc.wait.assert_called_once_with(timeout=4)
        self.kill.assert_called_once_with(self.proc.pid, signal.SIGKILL)
        self.web.assert_not_called()
        self.assertEqual(self.now, 5)
        self.log.assert_called_once_with('CT 4800: exec probe timed out')

    def test_retry_shares_the_budget_with_http(self):
        self.proc.wait.side_effect = [1, 0]
        self.adapter.service_ready(4800)
        self.assertEqual([call.kwargs['timeout'] for call in self.proc.wait.call_args_list], [4, 1])
        self.assertEqual(self.web.call_args.args[-1], 1)
        self.kill.assert_not_called()

    def test_late_success_does_not_start_http(self):
        def late(timeout):
            self.advance(timeout + 1)
            return 0
        self.proc.wait.side_effect = late
        with self.assertRaises(native.NotReady):
            self.adapter.service_ready(4800)
        self.web.assert_not_called()
        self.kill.assert_not_called()

    def test_late_http_cannot_complete_an_exec_check(self):
        self.proc.wait.return_value = 0
        self.web.side_effect = lambda vmid, check, left: self.advance(left + 0.1)
        with self.assertRaises(native.NotReady):
            self.adapter.service_ready(4800)
        self.web.assert_called_once()
        self.kill.assert_not_called()

    def test_no_launch_after_slow_status_read(self):
        with patch.object(self.adapter, 'is_running', side_effect=lambda _: self.advance(6) or True):
            with self.assertRaises(native.NotReady):
                self.adapter.service_ready(4800)
        self.launch.assert_not_called()

    def test_cancelled_operation_stops_the_probe_group(self):
        # The probe has its own session: a cancel sent to the operation's
        # process group does not reach it.
        self.proc.wait.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.adapter.service_ready(4800)
        self.kill.assert_called_once_with(self.proc.pid, signal.SIGKILL)
        self.web.assert_not_called()
