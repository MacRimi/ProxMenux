"""Generated notification labels are not evidence of an incident."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ai_context_enrichment as enrichment
import journal_search
import notification_manager
from notification_templates import render_template


USAGE = 'Filesystem is 88.7% full (threshold 85%)\nSMART Health: PASSED'
DIAGNOSIS = 'Disk I/O operation failed'
ERROR = 'kernel: Buffer I/O error on dev sda'


class NotificationEvidence(unittest.TestCase):
    def setUp(self):
        for name in ('get_event_frequency', 'get_smart_data'):
            mock = patch.object(enrichment, name, return_value=None)
            self.addCleanup(mock.stop)
            mock.start()

    def test_title_never_creates_a_diagnosis_but_still_identifies_the_device(self):
        for label in ('Disk I/O & Errors', 'Disk I/O and errors'):
            context = enrichment.enrich_context_for_ai(
                f'host: Warning health status - {label} /dev/sda', USAGE,
                'state_change', {'category': 'disks'})
            self.assertNotIn(DIAGNOSIS, context)
            enrichment.get_smart_data.assert_called_with('sda')

    def test_disk_errors_in_findings_and_journal_still_match(self):
        for body, journal in ((ERROR, ''), (USAGE, ERROR)):
            context = enrichment.enrich_context_for_ai(
                'Health warning', body, 'state_change', {'category': 'disks'}, journal)
            self.assertIn(DIAGNOSIS, context)
        self.assertIn('<journal_context>', context)

    def test_unstructured_and_missing_findings(self):
        for data in (None, {}, {'health_degraded': None}, {'health_degraded': {'categories': []}}):
            self.assertIn(DIAGNOSIS, enrichment.enrich_context_for_ai(
                '', ERROR, 'health_degraded', data))
        data = {'health_degraded': {'categories': [None, {'cat_key': 'disks'}, {'reason': None}]}}
        self.assertNotIn(DIAGNOSIS, enrichment.enrich_context_for_ai(
            '', 'Disk I/O and errors', 'health_degraded', data))
        self.assertIn(DIAGNOSIS, enrichment.enrich_context_for_ai(
            '', '', 'health_degraded', data, ERROR))

    def test_grouped_labels_and_disabled_findings_are_not_evidence(self):
        manager = notification_manager.NotificationManager()
        manager._enabled = True
        manager._config = {'email.event.disk_io_error': 'false'}
        manager._channels = {'email': Mock(), 'telegram': Mock()}
        for channel in manager._channels.values():
            channel.send.return_value = {'success': True}
        for reason in (USAGE, ERROR):
            data = {'hostname': 'host', '_notification_language': 'en',
                    'health_degraded': {'categories': [
                        {'cat_key': 'disks', 'status': 'WARNING', 'reason': reason},
                        {'cat_key': 'memory', 'status': 'WARNING', 'reason': 'RAM 92%'},
                    ]}}
            rendered = render_template('health_degraded', data, language='en')
            self.assertIn('Disk I/O and errors', rendered['body'])
            with patch.object(manager, '_record_history'), \
                 patch.object(notification_manager, '_format_with_ai_bounded', return_value=None) as rewrite:
                self.assertTrue(manager._dispatch_to_channels(
                    rendered['title'], rendered['body'], 'WARNING', 'health_degraded', data, 'test'))
            email, telegram = [call.kwargs['journal_context'] for call in rewrite.call_args_list]
            self.assertNotIn(DIAGNOSIS, email)
            self.assertEqual(DIAGNOSIS in telegram, reason == ERROR)

    def test_ata_devices_without_unrelated_database_messages(self):
        devices = ['kernel: ata1.00: failed command', 'kernel: SATA link down', 'kernel: ATA error',
                   'kernel: ata_piix loaded', 'kernel: libata version 3.00 loaded']
        output = '\n'.join(['postfix: open database /etc/aliases.db', 'daemon: metadata'] + devices)
        with patch.object(journal_search.subprocess, 'run', return_value=Mock(stdout=output)):
            found = journal_search.matching_lines(['ata'], '10 minutes ago', 30)
        self.assertEqual(found.splitlines(), devices)
