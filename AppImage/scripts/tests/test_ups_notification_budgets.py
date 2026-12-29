"""A UPS connection that comes and goes never silences the power notices."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import notification_manager  # noqa: E402
from notification_events import NotificationEvent  # noqa: E402


class RecordingChannel:
    def __init__(self):
        self.sent = []

    def send(self, title, body, severity, data):
        self.sent.append(data['_event_type'])
        return {'success': True, 'error': ''}


class UpsNotificationBudgetTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        db_path = Path(temp_dir.name) / 'health_monitor.db'
        conn = sqlite3.connect(str(db_path))
        conn.execute('CREATE TABLE notification_last_sent (fingerprint TEXT PRIMARY KEY, '
                     'last_sent_ts INTEGER NOT NULL, count INTEGER DEFAULT 1)')
        conn.execute('CREATE TABLE notification_history (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                     'event_type TEXT, channel TEXT, title TEXT, message TEXT, severity TEXT, '
                     'sent_at TEXT, success INTEGER, error_message TEXT, source TEXT)')
        conn.commit()
        conn.close()
        self.now = 1_800_000_000.0
        for patch in (
            mock.patch.object(notification_manager, 'DB_PATH', db_path),
            mock.patch.object(notification_manager.time, 'time', lambda: self.now),
            mock.patch.object(notification_manager, 'enrich_context_for_ai', return_value=''),
            mock.patch.object(notification_manager, '_format_with_ai_bounded', return_value=None),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def manager(self, **config):
        manager = notification_manager.NotificationManager()
        manager._enabled = True
        manager._config = {'email.enabled': 'true', 'email.rich_format': 'false',
                           'ai_enabled': 'false', **config}
        manager._channels = {'email': RecordingChannel()}
        return manager

    def emit(self, manager, event_type, severity='WARNING'):
        manager._dispatch_event(NotificationEvent(
            event_type, severity, {'hostname': 'pve', 'ups': 'desk'},
            source='journal', entity='ups', entity_id='desk'))

    def flapping_then_outage(self, manager):
        for _ in range(35):
            self.emit(manager, 'ups_commbad')
            self.now += 60
        self.emit(manager, 'ups_onbatt')
        self.emit(manager, 'ups_fsd', 'CRITICAL')
        return manager._channels['email'].sent

    def test_a_flapping_connection_leaves_the_power_notices_through(self):
        self.assertEqual(self.flapping_then_outage(self.manager()),
                         ['ups_commbad', 'ups_onbatt', 'ups_fsd'])

    def test_the_same_with_the_connection_notice_turned_off(self):
        manager = self.manager(**{'email.event.ups_commbad': 'false'})
        self.assertEqual(self.flapping_then_outage(manager), ['ups_onbatt', 'ups_fsd'])

    def test_only_the_lasting_states_have_a_cooldown(self):
        manager = self.manager()
        expected = {'ups_commbad': 3600, 'ups_replbatt': 86400}
        for event_type in notification_manager._UPS_EVENTS:
            with self.subTest(event_type=event_type):
                event = NotificationEvent(event_type, 'WARNING', {'hostname': 'pve'})
                self.assertEqual(manager._cooldown_seconds(event), expected.get(event_type, 0))
        manager._config['cooldown.ups_commbad'] = '60'
        self.assertEqual(manager._cooldown_seconds(
            NotificationEvent('ups_commbad', 'WARNING', {'hostname': 'pve'})), 60)


if __name__ == '__main__':
    unittest.main()
