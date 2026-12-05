"""A grouped burst names its events and what each one is about."""
import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import notification_manager  # noqa: E402
from notification_events import NotificationEvent  # noqa: E402
from notification_templates import render_template  # noqa: E402


def oci_update(app, vmid):
    return NotificationEvent('oci_update_completed', 'INFO', {
        'hostname': 'constructor', 'app_name': app, 'vmid': vmid,
        'containers': f'CT {vmid}', 'reason': ''}, entity='ct', entity_id=vmid)


def backup_start(reason):
    return NotificationEvent('backup_start', 'INFO', {
        'hostname': 'constructor', 'vmid': '101, 102', 'vmname': '',
        'reason': reason, 'storage': 'local'}, entity='backup', entity_id='vzdump_101_102')


class BurstSummaryTests(unittest.TestCase):
    def summary(self, events):
        aggregator = notification_manager.BurstAggregator()
        return aggregator._create_summary(events, notification_manager._DEFAULT_AGGREGATION)

    def test_oci_updates_list_each_application(self):
        summary = self.summary([oci_update('Jellyfin', '105'), oci_update('Sonarr', '106'),
                                oci_update('CT 107', '107')])
        self.assertEqual(summary.data['details'], '  - Sonarr (CT 106)\n  - CT 107')

    def test_backup_start_lists_its_guests_not_the_heading(self):
        reason = 'VM/CT:\n  CT web (101)\n  VM db (102)\n\U0001F5C4️ Storage: local'
        summary = self.summary([backup_start(reason), backup_start(reason)])
        self.assertEqual(summary.data['details'],
                         '  - CT web (101) · VM db (102) · \U0001F5C4️ Storage: local')

    def test_an_empty_reason_falls_back_to_the_guest(self):
        summary = self.summary([backup_start(''), backup_start('')])
        self.assertEqual(summary.data['details'], '  - 101, 102')

    def test_title_names_the_events_in_the_users_language(self):
        summary = self.summary([oci_update('Jellyfin', '105'), oci_update('Sonarr', '106')])
        for language, label in (('en', 'OCI application updated'), ('es', 'Aplicación OCI actualizada')):
            rendered = render_template('burst_generic', summary.data, language)
            self.assertIn(label, rendered['title'])
            self.assertNotIn('oci_update_completed', rendered['title'] + rendered['body'])
            self.assertIn('Sonarr (CT 106)', rendered['body'])


def ct_start(vmid, name):
    return NotificationEvent('ct_start', 'INFO', {'hostname': 'constructor', 'vmid': vmid, 'vmname': name},
                             entity='ct', entity_id=vmid)


class BurstFlushTests(unittest.TestCase):
    """Only a real burst becomes a summary; anything else arrives as itself."""

    def flush(self, events):
        aggregator = notification_manager.BurstAggregator()
        passed = [event for event in events if aggregator.ingest(event) is event]
        for key in aggregator._deadlines:
            aggregator._deadlines[key] = 0
        return passed, aggregator.flush_expired()

    def test_the_same_event_twice_is_not_one_more(self):
        passed, flushed = self.flush([ct_start('112', 'rustdesk'), ct_start('112', 'rustdesk')])
        self.assertEqual(len(passed), 1)
        self.assertEqual(flushed, [])

    def test_one_more_event_arrives_with_its_own_message(self):
        first, second = ct_start('112', 'rustdesk'), ct_start('119', 'race')
        passed, flushed = self.flush([first, second])
        self.assertEqual(passed, [first])
        self.assertEqual(flushed, [second])

    def test_fewer_than_a_burst_of_its_kind_are_not_lost(self):
        failures = [NotificationEvent('auth_fail', 'WARNING', {'hostname': 'constructor', 'username': user},
                                      entity='user', entity_id=user) for user in ('root', 'admin')]
        passed, flushed = self.flush(failures)
        self.assertEqual(passed + flushed, failures)

    def test_a_real_burst_lists_every_other_event(self):
        events = [ct_start('112', 'rustdesk'), ct_start('119', 'race'), ct_start('120', 'nut')]
        _, flushed = self.flush(events)
        self.assertEqual(len(flushed), 1)
        self.assertEqual(flushed[0].event_type, 'burst_generic')
        self.assertEqual(flushed[0].data['details'], '  - race (119)\n  - nut (120)')

    def test_summaries_are_not_rewritten_by_the_ai(self):
        for event_type in ('burst_generic', 'burst_system', 'burst_service_fail', 'burst_auth_fail'):
            self.assertTrue(notification_manager._should_bypass_ai(event_type))
        self.assertFalse(notification_manager._should_bypass_ai('ct_start'))


if __name__ == '__main__':
    unittest.main()
