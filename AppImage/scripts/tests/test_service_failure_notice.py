"""A failed service is one notification, named by its unit, that says what the
service wrote before it stopped."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from health_fixture_modules import load_health_modules  # noqa: E402

LOGROTATE = [
    {'MESSAGE': 'error: state file /var/lib/logrotate/status is already locked',
     '_SYSTEMD_UNIT': 'logrotate.service'},
    {'MESSAGE': 'logrotate does not support parallel execution on the same set of logfiles.',
     '_SYSTEMD_UNIT': 'logrotate.service'},
    {'MESSAGE': 'logrotate.service: Main process exited, code=exited, status=3/NOTIMPLEMENTED',
     '_SYSTEMD_UNIT': 'init.scope', 'UNIT': 'logrotate.service'},
    {'MESSAGE': "logrotate.service: Failed with result 'exit-code'.",
     '_SYSTEMD_UNIT': 'init.scope', 'UNIT': 'logrotate.service'},
    {'MESSAGE': 'Failed to start logrotate.service - Rotate log files.',
     '_SYSTEMD_UNIT': 'init.scope', 'UNIT': 'logrotate.service'},
]


def setUpModule():
    global notification_events, notification_manager
    temporary = tempfile.TemporaryDirectory(prefix='service-failure-')
    unittest.addModuleCleanup(temporary.cleanup)
    _, notification_events, _ = load_health_modules(temporary.name)
    import notification_manager as manager
    notification_manager = manager


class OneFailureOneNotice(unittest.TestCase):
    def watcher(self):
        watcher = notification_events.JournalWatcher.__new__(notification_events.JournalWatcher)
        watcher._emit = MagicMock()
        watcher._recent_service_failures, watcher._dedup_window = {}, 30
        return watcher

    def journal(self):
        return subprocess.CompletedProcess([], 0, stdout='\n'.join(json.dumps(e) for e in LOGROTATE[:2]) + '\n')

    def test_the_lines_of_one_failure_are_one_event_named_by_the_unit(self):
        watcher = self.watcher()
        with patch.object(notification_events, 'is_apt_active_on_host', return_value=False), \
             patch.object(notification_events.subprocess, 'run', return_value=self.journal()):
            for entry in LOGROTATE:
                watcher._check_service_failure(entry['MESSAGE'], entry.get('UNIT') or entry['_SYSTEMD_UNIT'])
        self.assertEqual(watcher._emit.call_count, 1)
        data = watcher._emit.call_args.args[2]
        self.assertEqual(data['service_name'], 'logrotate')
        self.assertEqual(watcher._emit.call_args.kwargs['entity_id'], 'logrotate')
        self.assertIn('status is already locked', data['reason'])
        self.assertEqual(data['output'], LOGROTATE[1]['MESSAGE'])

    def test_without_the_unit_field_the_start_line_still_names_the_unit(self):
        watcher = self.watcher()
        with patch.object(notification_events, 'is_apt_active_on_host', return_value=False), \
             patch.object(notification_events, '_service_output', return_value=[]):
            watcher._check_service_failure('Failed to start logrotate.service - Rotate log files.', '')
        self.assertEqual(watcher._emit.call_args.args[2]['service_name'], 'logrotate')

    def test_only_the_lines_the_service_wrote_are_its_output(self):
        entries = LOGROTATE[:3]
        result = subprocess.CompletedProcess([], 0, stdout='\n'.join(json.dumps(e) for e in entries) + '\n')
        with patch.object(notification_events.subprocess, 'run', return_value=result):
            output = notification_events._service_output('logrotate.service')
        self.assertEqual(output, [LOGROTATE[0]['MESSAGE'], LOGROTATE[1]['MESSAGE']])

    def test_a_grouped_failure_says_why_each_service_stopped(self):
        event = MagicMock(event_type='service_fail',
                          data={'service_name': 'logrotate', 'output': 'state file is already locked'})
        line = notification_manager.BurstAggregator._summarize_event(event)
        self.assertEqual(line, 'logrotate: state file is already locked')


if __name__ == '__main__':
    unittest.main()
