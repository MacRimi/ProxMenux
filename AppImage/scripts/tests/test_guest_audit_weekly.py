"""Weekly notifications use synthetic saved audits and disconnected channels."""
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_notification_manager import _NotificationManagerTestBase
import audit_checks
import audit_store as store
import notification_manager as notifications
from audit_checks import audit_lxc, audit_vm


class TestWeeklyGuestAudit(_NotificationManagerTestBase):
    monday = datetime(2026, 3, 30, 9)
    key = 'telegram.event.guest_audit_weekly'

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(store, 'DB_PATH', self.db_path.with_name('audit.db')))
        self.enterContext(patch.object(store, '_schema_ready', False))
        self.enterContext(patch('notification_events._hostname', return_value='lab'))
        self.enterContext(patch('notification_manager.resolve_notification_hostname', return_value='lab'))
        self.enterContext(patch('oci_operations.quiet', return_value=False))
        self.manager._enabled = True
        self.manager._config.update({
            'notification_language': 'es', 'ai_enabled': 'false',
            'telegram.enabled': 'true', 'email.enabled': 'true',
            'telegram.digest_enabled': 'true', 'cooldown.vm_ct': '0',
        })
        self.telegram = Mock()
        self.telegram.send.return_value = {'success': True}
        self.email = Mock()
        self.manager._channels = {'telegram': self.telegram, 'email': self.email}

    def record(self, days, *, reverse=False, host='fixture', identity='PRIVATE', partial=False, first=None):
        checks = [audit_vm.FAILED, audit_lxc.FAILED, 'system.example']
        when = self.monday - timedelta(days=days)
        with patch.object(store.time, 'time', return_value=when.timestamp()):
            run = store.start_run('full', {
                'host': host, 'checks': checks,
                'vm_targets': {'101': identity}, 'lxc_kernel_targets': {'102': 'PRIVATE'},
            }, len(checks))
            store.record_findings(run, [
                {'check_id': key, 'area': key.split('.')[0], 'evidence': 'PRIVATE',
                 'severity': 'WARNING', 'affected': [{'name': 'PRIVATE'}],
                 'classification': first if first and i == 0 else
                 store.CLASS_WARNING if (i == 0) != reverse else store.CLASS_CONFORMANT}
                for i, key in enumerate(checks)
            ])
            store.finish_run(run, checks_total=len(checks), partial=partial)

    def enabled(self):
        self.manager._config[self.key] = 'true'

    def tick(self):
        self.manager._maybe_weekly_guest_audit(self.monday)

    def test_explicit_opt_in_and_monday_window_before_reading_any_reports(self):
        with patch.object(audit_checks, 'weekly_guest_changes') as changes:
            self.tick()
            self.manager._config[self.key] = 'invalid'
            self.tick()
            self.enabled()
            for delta in (-1, 5, 1440):
                self.manager._maybe_weekly_guest_audit(self.monday + timedelta(minutes=delta))
            self.manager._config['telegram.events.vm_ct'] = 'false'
            self.tick()
            changes.assert_not_called()

    def test_missing_database_partial_reports_and_other_hosts_stay_silent(self):
        self.enabled()
        self.tick()
        self.assertFalse(store.DB_PATH.exists())
        self.record(15)
        self.record(10, partial=True)
        self.record(9, host='elsewhere')
        self.record(3)
        self.tick()
        self.telegram.send.assert_not_called()

    def test_only_guest_counts_no_daily_delay_or_duplicate_after_restart(self):
        self.enabled()
        self.record(12)
        self.record(6)
        self.record(2, reverse=True)
        self.record(1, partial=True)
        self.record(0)
        with patch.object(notifications, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = self.monday
            self.manager._maybe_flush_digests()
        self.tick()
        restarted = notifications.NotificationManager()
        restarted._enabled = True
        restarted._config.update(self.manager._config)
        restarted._channels = self.manager._channels
        restarted._load_cooldowns_from_db()
        restarted._maybe_weekly_guest_audit(self.monday)
        restarted._cooldowns.clear()
        restarted._maybe_weekly_guest_audit(self.monday)
        self.telegram.send.assert_called_once()
        self.email.send.assert_not_called()
        title, body, severity, data = self.telegram.send.call_args.args
        self.assertEqual(severity, 'INFO')
        self.assertIn('lab: Auditoría semanal', title)
        self.assertIn('Nuevos 1', body)
        self.assertIn('Resueltos 1', body)
        self.assertNotIn('PRIVATE', repr((title, body, data)))
        self.assertTrue(notifications._should_bypass_ai('guest_audit_weekly'))

    def test_retry_after_failure_and_reused_vmid_does_not_count_as_resolved(self):
        self.enabled()
        self.record(8)
        self.record(1, reverse=True, identity='replacement')
        self.telegram.send.side_effect = [{'success': False}, {'success': True}]
        self.tick()
        self.tick()
        self.tick()
        self.assertEqual(self.telegram.send.call_count, 2)
        body = self.telegram.send.call_args.args[1]
        self.assertIn('Sin verificar 1', body)
        self.assertIn('Resueltos 0', body)

    def test_quiet_release_keeps_counts_once(self):
        self.enabled()
        self.record(8)
        self.record(1, reverse=True)
        with patch.object(self.manager, '_in_quiet_hours', return_value=True):
            self.tick()
            self.tick()
        self.telegram.send.assert_not_called()
        self.manager._flush_quiet_for_channel('telegram', self.telegram)
        self.telegram.send.assert_called_once()
        self.assertEqual(self.telegram.send.call_args.args[1].count('Nuevos 1'), 1)

    def test_saving_an_unrelated_channel_setting_does_not_opt_in(self):
        self.manager._enabled = False
        self.manager._config.clear()
        result = self.manager.save_settings({'telegram.silent_noncritical': 'true'})
        self.assertTrue(result['success'])
        self.manager._load_config()
        cfg = self.manager.get_settings()['config']
        for channel in cfg['channel_overrides'].values():
            self.assertIs(channel['events']['guest_audit_weekly'], False)
        self.assertFalse(self.manager._channel_allows('telegram', 'guest_audit_weekly'))

    def test_both_clock_changes_use_local_midnight(self):
        self.enabled()
        try:
            with patch.dict(os.environ, TZ='CET-1CEST,M3.5.0,M10.5.0/3'):
                time.tzset()
                for monday, hours in [(self.monday, 167), (datetime(2026, 10, 26, 9), 169)]:
                    with patch.object(audit_checks, 'weekly_guest_changes', return_value=None) as changes:
                        self.manager._maybe_weekly_guest_audit(monday)
                        start, split, end = changes.call_args.args
                        self.assertEqual(end - split, hours * 3600)
                        self.assertEqual(split - start, 168 * 3600)
                        for boundary in (start, split, end):
                            self.assertEqual(datetime.fromtimestamp(boundary).hour, 0)
        finally:
            time.tzset()

    def test_unavailable_reports_cannot_break_daily_notification_loop_or_expose_errors(self):
        self.enabled()
        with patch.object(notifications, 'datetime', wraps=datetime) as clock, \
                patch.object(audit_checks, 'weekly_guest_changes', side_effect=ValueError('PRIVATE')), \
                patch('builtins.print') as output:
            clock.now.return_value = self.monday
            self.manager._maybe_flush_digests()
            self.assertIn('ValueError', repr(output.call_args_list))
            self.assertNotIn('PRIVATE', repr(output.call_args_list))
        self.telegram.send.assert_not_called()

    def test_next_week_uses_a_fresh_pair_even_with_an_existing_delivery(self):
        self.enabled()
        self.record(8)
        self.record(1, reverse=True)
        self.tick()
        self.record(-1, reverse=True)
        self.manager._maybe_weekly_guest_audit(self.monday + timedelta(days=7))
        self.assertEqual(self.telegram.send.call_count, 2)
        self.assertIn('Sin cambios 2', self.telegram.send.call_args.args[1])

    def test_changes_between_results_that_are_not_problems_are_counted(self):
        for before, after, expected in (
                (store.CLASS_CONFORMANT, store.CLASS_OBSERVATION, 'worse'),
                (store.CLASS_OBSERVATION, store.CLASS_CONFORMANT, 'better'),
                (store.CLASS_UNVERIFIED, store.CLASS_CONFORMANT, 'unverified')):
            with self.subTest(before=before, after=after):
                store.DB_PATH.unlink(missing_ok=True)
                store._schema_ready = False
                self.record(8, first=before)
                self.record(1, first=after)
                start, split, end = (int((self.monday - timedelta(days=d)).timestamp()) for d in (14, 7, 0))
                counts = audit_checks.weekly_guest_changes(start, split, end)
                self.assertEqual((counts[expected], sum(counts.values())), (1, 2))

    def test_no_message_if_either_reports_findings_were_pruned(self):
        self.enabled()
        self.record(8)
        self.record(1, reverse=True)
        original = store.get_findings
        with patch.object(store, 'get_findings', side_effect=lambda run: original(run)[1:]):
            self.tick()
        self.telegram.send.assert_not_called()
