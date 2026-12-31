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
from notification_templates import _format_vzdump_body, _parse_vzdump_message, render_template


USAGE = 'Filesystem is 88.7% full (threshold 85%)\nSMART Health: PASSED'
DIAGNOSIS = 'Disk I/O operation failed'
ERROR = 'kernel: Buffer I/O error on dev sda'


class BackupSizeEvidence(unittest.TestCase):
    @staticmethod
    def report(*sizes, total=""):
        lines = []
        for vmid, size in enumerate(sizes, 100):
            lines.append(f"INFO: Starting Backup of VM {vmid} (lxc)")
            if size:
                lines.append(f"INFO: root.pxar: had to backup 1 KiB of {size}")
            lines.append(f"INFO: Finished Backup of VM {vmid} (00:00:02)")
        if total:
            lines.append(f"Total size: {total}")
        return _parse_vzdump_message("\n".join(lines))

    def test_summary_adds_all_reported_units_and_preserves_a_native_total(self):
        for sizes, expected in [
            (("1 MiB", "512 KiB"), "1.500 MiB"),
            (("1 GB", "1 GB"), "1.863 GiB"),
            (("1024 B", "1 KiB"), "2.000 KiB"),
            (("1.5 GiB", "512 MiB"), "2.000 GiB"),
            (("1 PiB", "512 TiB"), "1.500 PiB"),
            (("0 B", "0 B"), "0 B"),
        ]:
            with self.subTest(sizes=sizes):
                parsed = self.report(*sizes)
                self.assertEqual(parsed["total_size"], expected)
                self.assertIn(expected, _format_vzdump_body(parsed, True))
        self.assertEqual(self.report("1 GiB", None, total="900 MB")["total_size"], "900 MB")

    def test_partial_or_malformed_sizes_do_not_become_a_total(self):
        for value in (None, "1 blocks", "1..2 GiB", "9" * 400 + " MiB", "1 KiB", "1 kİB"):
            parsed = self.report("1 GiB", value)
            self.assertEqual(parsed["total_size"], "")
            self.assertIn("1 GiB", _format_vzdump_body(parsed, True))
        self.assertEqual(self.report("8 KiB")["total_size"], "8.000 KiB")

    def test_source_sizes_and_transfers_are_not_one_quantity(self):
        ct = "INFO: Starting Backup of VM 100 (lxc)\nINFO: root.pxar: had to backup 2 KiB of 1 MiB\n"
        vm = "INFO: Starting Backup of VM 101 (qemu)\nINFO: transferred 2 MiB in 2 seconds\n"
        parsed = _parse_vzdump_message(ct + vm)
        self.assertEqual([row["size"] for row in parsed["vms"]], ["1 MiB", "2 MiB"])
        self.assertEqual(parsed["total_size"], "")
        self.assertEqual(_parse_vzdump_message(vm)["total_size"], "2.000 MiB")
        self.assertEqual(_parse_vzdump_message(ct + "INFO: transferred 300 KiB in 2 seconds")["total_size"], "1.000 MiB")
        self.assertEqual(_parse_vzdump_message(vm + "INFO: root.pxar: had to backup 2 KiB of 1 MiB")["total_size"], "2.000 MiB")
        self.assertEqual(_parse_vzdump_message(ct + vm + "Total size: 3 MiB")["total_size"], "3 MiB")

    def test_complete_table_can_supply_the_total_without_guessing_from_partial_rows(self):
        rows = ("VMID    Name    Status    Time     Size       Filename\n"
                "100     one     ok        1m 1s    1 MiB      ct/100/a\n"
                "101     two     ok        1m 2s    512 KiB    vm/101/b\n")
        self.assertEqual(_parse_vzdump_message(rows)["total_size"], "")
        report = _parse_vzdump_message(rows + "Total running time: 2m 3s")
        self.assertEqual(report["total_size"], "1.500 MiB")

    def test_partial_durations_are_not_a_job_total(self):
        table = ("VMID    Name    Status    Time        Size       Filename\n"
                 "100     one     ok        00:05:00    1 MiB      ct/100/a\n")
        log = ("INFO: Starting Backup of VM 100 (qemu)\nINFO: Finished Backup of VM 100 (00:05:00)\n"
               "INFO: Starting Backup of VM 101 (qemu)\n")
        for message in (table + "Total running time: interrupted",
                        table + "101     two     ok        3s          512 KiB    vm/101/b",
                        log, log + "INFO: Finished Backup of VM 101 (3s)",
                        log + "INFO: Finished Backup of VM 101 (00:90:75)"):
            self.assertEqual(_parse_vzdump_message(message)["total_time"], "")
        complete = log + "INFO: Finished Backup of VM 101 (00:00:03)"
        self.assertEqual(_parse_vzdump_message(complete)["total_time"], "5m 3s")
        queue = Queue()
        with patch.object(notification_events, "_hostname", return_value="node"):
            watcher = notification_events.ProxmoxHookWatcher(queue)
            watcher.process_webhook({"fields": {"type": "vzdump"}, "message": complete})
        self.assertNotIn("duration", queue.get_nowait().data)

    def test_webhook_and_rendered_totals_ignore_diagnostics(self):
        table = ("Details\n=======\nVMID    Name    Status    Time     Size       Filename\n"
                 "100     one     ok        1m 1s    1 MiB      ct/100/a\n"
                 "101     two     ok        1m 2s    512 KiB    vm/101/b\n")
        timed = table + "\nTotal running time: 2m 3s\n"
        native = timed + "Total size: 2 MiB\n"
        hook = "INFO: hook: Total size: 9 GiB\nINFO: hook: Total running time: 8h\n"
        queue = Queue()
        watcher = notification_events.ProxmoxHookWatcher(queue)
        with patch.object(notification_events, "_hostname", return_value="node"), \
             patch("notification_templates._get_hostname", return_value="node"):
            for message, size, duration in (
                (native + "Logs\n====\n" + hook, "2 MiB", "2m 3s"),
                (hook + native, "2 MiB", "2m 3s"),
                (native + "Logs\n====\nTotal size: 9 GiB\nTotal running time: 8h", "2 MiB", "2m 3s"),
                (timed + "Total size:\nLogs\n====\n", "1.500 MiB", "2m 3s"),
                (timed + hook, "1.500 MiB", "2m 3s"),
                (table + hook, None, None),
                (timed + "Total size: 9 GiB of files", "1.500 MiB", "2m 3s"),
                (table + "Total running time: interrupted", None, None),
                (table + "Total running time: 00:90:75", None, None),
                (table + "Total running time: 6s of 7s\nTotal size: 2 MiB", "2 MiB", None),
                ("setup stopped\nTotal running time: 0s", None, "0s"),
                (table + "Total running time: 00:02:03\r\n  Total size: 0 B\r\n", "0 B", "00:02:03"),
            ):
                with self.subTest(message=message):
                    watcher.process_webhook({"fields": {"type": "vzdump"}, "message": message})
                    event = queue.get_nowait()
                    self.assertEqual(event.data.get("size"), size)
                    self.assertEqual(event.data.get("duration"), duration)
                    self.assertEqual(event.data["pve_message"], message)
                    body = render_template(event.event_type, event.data, "en")["body"]
                    self.assertNotIn("9 GiB", body)
                    self.assertNotIn("8h", body)
                    if size:
                        self.assertIn(size, body)
                    if duration and size:
                        self.assertIn(duration, body)
                    if message.startswith(table):
                        expected = "confirmed" if duration else "unconfirmed"
                        self.assertEqual(event.data["backup_outcome"], expected)
                    if "setup stopped" in message:
                        self.assertIn("setup stopped", body)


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
