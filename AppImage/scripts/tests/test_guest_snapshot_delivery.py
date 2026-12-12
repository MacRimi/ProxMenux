"""End-to-end snapshot warnings with synthetic guests, a temporary database and no network."""
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from test_notification_manager import _NotificationManagerTestBase
import notification_events
from notification_channels import TelegramChannel


class TestSnapshotDelivery(_NotificationManagerTestBase):
    """Run the real collector, switches, delivery claims and cooldowns offline."""

    def setUp(self):
        super().setUp()
        self.active = []
        health = Mock()
        health.health_persistence.get_active_errors.return_value = self.active
        self.enterContext(patch.dict(sys.modules, health_persistence=health))
        self.enterContext(patch.object(notification_events, '_hostname', return_value='lab'))
        self.enterContext(patch.object(notification_events.startup_grace, 'should_suppress_category', return_value=False))
        self.enterContext(patch.object(notification_events.PollingCollector, '_save_known_errors_meta'))
        self.enterContext(patch.object(notification_events, 'Path', return_value=self.db_path))
        self.enterContext(patch('guest_snapshots.age_limit', return_value=7))
        self.manager._enabled = True
        self.manager._config.update({
            'notification_language': 'es', 'ai_enabled': 'false',
            'telegram.enabled': 'true', 'email.enabled': 'true', 'email.events.storage': 'false',
        })
        self.telegram = Mock()
        self.telegram.send.return_value = {'success': True}
        self.email = Mock()
        self.manager._channels = {'telegram': self.telegram, 'email': self.email}
        self.queue = self.manager._event_queue
        self.poller = notification_events.PollingCollector(self.queue)
        self.clock = self.enterContext(patch.object(notification_events.time, 'time', return_value=1770000000))
        self.db = sqlite3.connect(self.db_path)
        self.addCleanup(self.db.close)

    def add_snapshots(self, number):
        for _ in range(number):
            vmid = 101 + len(self.active)
            self.active.append({
                'error_key': f'guest_snapshot_VM_{vmid}_abc_1767100000',
                'category': 'storage', 'severity': 'WARNING',
                'details': {'guest': f'VM {vmid}', 'snapshot': f'snap_{vmid}',
                            'created': '2025-12-30 13:06 UTC', 'days': 30},
            })

    def dispatch(self):
        self.poller._check_persistent_health()
        event = self.queue.get_nowait()
        self.assertTrue(self.queue.empty())
        self.manager._process_event(event)
        return event

    def test_distinct_batches_reach_only_selected_channels_with_full_localized_details(self):
        self.add_snapshots(4)
        first = self.dispatch()
        self.assertTrue(first.delivered)
        self.clock.return_value += 960
        self.add_snapshots(4)
        second = self.dispatch()
        self.assertNotEqual(first.fingerprint, second.fingerprint)
        self.assertTrue(second.delivered)
        self.assertEqual(self.telegram.send.call_count, 2)
        self.email.send.assert_not_called()
        for i, call in enumerate(self.telegram.send.call_args_list):
            title, body, severity, data = call.args
            self.assertIn("Instantáneas de más de 7 d", title)
            self.assertEqual(severity, 'WARNING')
            self.assertEqual(data['_topic_group'], 'storage')
            self.assertEqual(body.count('2025-12-30 13:06 UTC'), 4)
            for vmid in range(101 + i * 4, 105 + i * 4):
                self.assertIn(f'snap_{vmid} de VM {vmid}', body)
        self.assertFalse(self.manager._aggregator.flush_expired())
        restarted = notification_events.PollingCollector(self.queue)
        restarted._load_last_notified()
        self.assertEqual(set(restarted._last_notified), {row['error_key'] for row in self.active})
        restarted._check_persistent_health()
        self.assertTrue(self.queue.empty())

    def test_muted_throttled_and_failed_sends_do_not_consume_the_only_warning(self):
        self.add_snapshots(1)
        self.manager._config['telegram.event.guest_snapshot_old'] = 'false'
        self.assertFalse(self.dispatch().delivered)
        self.manager._config['telegram.event.guest_snapshot_old'] = 'true'
        with patch.object(self.manager._group_limiter, 'allow', return_value=False):
            self.assertFalse(self.dispatch().delivered)
        self.telegram.send.assert_not_called()
        self.telegram.send.return_value = {'success': False, 'error': 'offline'}
        self.assertFalse(self.dispatch().delivered)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM notification_last_sent").fetchone()[0], 0)
        self.telegram.send.return_value = {'success': True}
        self.assertTrue(self.dispatch().delivered)
        self.assertIn('VM 101', self.telegram.send.call_args.args[0])
        self.poller._check_persistent_health()
        self.assertTrue(self.queue.empty())

    def test_quiet_hours_keep_every_snapshot_once_and_defer_overflow(self):
        self.add_snapshots(13)
        with patch.object(self.manager, '_in_quiet_hours', return_value=True):
            self.assertEqual(len(self.dispatch().keys), 12)
            self.assertEqual(len(self.dispatch().keys), 1)
            self.poller._check_persistent_health()
        self.assertTrue(self.queue.empty())
        self.telegram.send.assert_not_called()
        bodies = [row[0] for row in self.db.execute("SELECT body FROM quiet_pending")]
        self.assertEqual(len(bodies), 2)
        self.manager._flush_quiet_for_channel('telegram', self.telegram)
        self.telegram.send.assert_called_once()
        title, body = self.telegram.send.call_args.args
        data = self.telegram.send.call_args.kwargs['data']
        rich, _ = TelegramChannel('dummy', '123')._build_rich_content(title, body, 'INFO', data)
        for output in (''.join(bodies), body, rich):
            self.assertEqual(output.count('2025-12-30 13:06 UTC'), 13)
            for vmid in range(101, 114):
                self.assertEqual(output.count(f'snap_{vmid} '), 1)
