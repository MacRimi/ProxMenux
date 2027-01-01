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
import notification_events  # noqa: E402
import notification_templates  # noqa: E402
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
            mock.patch.object(notification_events, '_hostname', return_value='lab'),
            mock.patch.object(notification_templates, '_get_hostname', return_value='lab'),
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

    def test_internal_battery_transitions_are_opt_in_and_separate_from_nut(self):
        from queue import Queue
        queue = Queue()
        poller = notification_events.PollingCollector(queue)
        events = ("battery_discharging", "battery_low", "battery_restored")
        manager = self.manager(**{"email.event." + kind: "true" for kind in events})
        for kind in events:
            self.assertFalse(self.manager().is_event_enabled(kind))
            self.assertTrue(manager.is_event_enabled(kind))

        def poll(external, status, low):
            pack = {"external": external, "name": "BAT1", "status": status, "low": low,
                    "capacity": 9, "runtime": None if external else 600}
            with mock.patch("hardware_sysfs.system_batteries", return_value=[pack]):
                poller._check_batteries()
            while not queue.empty():
                manager._dispatch_event(queue.get_nowait())

        poll(True, "full", False)
        poll(None, "discharging", True)
        poll(True, "discharging", True)
        poll(False, "charging", False)
        self.assertEqual(manager._channels["email"].sent, [])
        poll(False, "discharging", False)
        poll(False, "discharging", True)
        poll(False, "discharging", None)
        poll(False, "discharging", True)
        poller = notification_events.PollingCollector(queue)
        poll(False, "discharging", True)
        poll(False, "discharging", True)
        poll(True, "charging", False)
        poll(True, "full", False)
        self.assertEqual(manager._channels["email"].sent, list(events))
        self.emit(manager, 'ups_onbatt')
        poll(False, "discharging", True)
        self.assertEqual(manager._channels["email"].sent[-3:], ["ups_onbatt", *events[:2]])

    def test_an_adapter_connected_while_the_battery_drains_is_external_power(self):
        from queue import Queue
        for polls, expected in (
                ((True, True, False, False), ["battery_discharging"]),
                ((True, False, True, False), ["battery_discharging", "battery_restored", "battery_discharging"]),
                ((True, True), [])):
            queue = Queue()
            poller = notification_events.PollingCollector(queue)
            for external in polls:
                pack = {"external": external, "name": "BAT0", "status": "discharging", "low": False,
                        "capacity": 60, "runtime": None}
                with mock.patch("hardware_sysfs.system_batteries", return_value=[pack]):
                    poller._check_batteries()
            self.assertEqual([queue.get_nowait().event_type for _ in range(queue.qsize())], expected)

    def test_two_packs_share_external_power_and_removal_starts_a_new_baseline(self):
        from queue import Queue
        queue = Queue()
        poller = notification_events.PollingCollector(queue)
        packs = [{"external": True, "name": name, "status": "full", "low": False,
                  "capacity": 100, "runtime": None} for name in ("left", "right")]
        with mock.patch("hardware_sysfs.system_batteries", return_value=packs):
            poller._check_batteries()
            for pack in packs:
                pack.update(external=False, status="discharging", capacity=45)
            poller._check_batteries()
            self.assertEqual(queue.get_nowait().event_type, "battery_discharging")
            packs[1].update(low=True, capacity=8)
            poller._check_batteries()
            event = queue.get_nowait()
            self.assertEqual((event.event_type, event.entity_id), ("battery_low", "right"))
            packs.pop()
            packs[0].update(external=True, status="charging")
            poller._check_batteries()
            packs.clear()
            poller._check_batteries()
            self.assertTrue(queue.empty())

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
