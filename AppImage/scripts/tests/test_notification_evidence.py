"""Notifications rely on usable journal fields and actual incident evidence."""
import json
import sys
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ai_context_enrichment as enrichment
import journal_search
import notification_events
import notification_manager
from notification_templates import render_template


USAGE = 'Filesystem is 88.7% full (threshold 85%)\nSMART Health: PASSED'
DIAGNOSIS = 'Disk I/O operation failed'
ERROR = 'kernel: Buffer I/O error on dev sda'


class LiveJournal(unittest.TestCase):
    def test_unusable_fields_do_not_interrupt_the_next_notification(self):
        entries = [
            {'MESSAGE': 'before', 'PRIORITY': ['3', '7']},
            {'MESSAGE': 'oversized', 'PRIORITY': None},
            {'MESSAGE': 'invalid', 'PRIORITY': 'other'},
            {'MESSAGE': ['Failed to start fake.service', 'another message']},
            {'MESSAGE': 'Failed to start fake.service', 'UNIT': [1, 2, 255]},
            {'MESSAGE': 'Failed to start fake.service', 'UNIT': ['one.service', 'two.service']},
            {'MESSAGE': 'Failed to start fake.service', '_SYSTEMD_UNIT': ['one.service']},
            {'MESSAGE': 'Failed to start sample.service', '_SYSTEMD_UNIT': 'init.scope',
             'UNIT': 'sample.service', 'INVOCATION_ID': 'a' * 32, 'PRIORITY': '3'},
        ]
        queue = Queue()
        watcher = notification_events.JournalWatcher(queue)
        watcher._running = True
        child = Mock(stdout=map(json.dumps, entries))
        with patch.object(notification_events, 'Path') as cursor, \
             patch.object(notification_events.subprocess, 'Popen', return_value=child) as run, \
             patch.object(notification_events, '_hostname', return_value='node'), \
             patch.object(notification_events, 'is_apt_active_on_host', return_value=False), \
             patch.object(notification_events, '_service_output', return_value=[]) as context:
            cursor.return_value.exists.return_value = False
            watcher._run_journalctl()
        run.assert_called_once()
        child.wait.assert_called_once()
        context.assert_called_once_with('sample.service', 'a' * 32)
        self.assertEqual(queue.qsize(), 1)
        event = queue.get_nowait()
        self.assertEqual((event.event_type, event.entity_id), ('service_fail', 'sample'))

    def test_unusable_identifier_does_not_override_kernel_transport(self):
        watcher = notification_events.JournalWatcher(Queue())
        with patch.object(watcher, '_emit') as emit, \
             patch.object(notification_events, '_hostname', return_value='node'), \
             patch.object(notification_events, 'is_apt_active_on_host', return_value=False):
            entry = {'MESSAGE': 'Kernel panic - not syncing', 'SYSLOG_IDENTIFIER': None}
            watcher._process_entry(entry)
            watcher._process_entry(dict(entry, _TRANSPORT='syslog', SYSLOG_IDENTIFIER=['kernel', 'app']))
            emit.assert_not_called()
            watcher._process_entry(dict(entry, _TRANSPORT='kernel'))
        emit.assert_called_once()
        self.assertEqual(emit.call_args.args[0], 'system_problem')

    def test_missing_unit_uses_sender_and_invalid_invocation_uses_normal_unit_lookup(self):
        watcher = notification_events.JournalWatcher(Queue())
        with patch.object(watcher, '_emit') as emit, \
             patch.object(notification_events, '_hostname', return_value='node'), \
             patch.object(notification_events, 'is_apt_active_on_host', return_value=False), \
             patch.object(notification_events, '_service_output', return_value=[]) as context:
            watcher._process_entry({'MESSAGE': 'Failed to start service', 'PRIORITY': ['7', '3'],
                                    '_SYSTEMD_UNIT': 'worker.service', 'INVOCATION_ID': [1, 255]})
        context.assert_called_once_with('worker.service', '')
        emit.assert_called_once()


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
