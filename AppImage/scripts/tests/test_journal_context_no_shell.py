"""Words taken from log lines never reach a shell, and a disk error is read
only from the kernel."""
import re
import subprocess
import sys
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import journal_search  # noqa: E402
import notification_events  # noqa: E402

QUOTE_BREAK = "';id>/tmp/ROOTPWN;:'"
JOURNAL = '\n'.join([
    'Dec 21 kernel: blk_update_request: I/O error, dev sdc, sector 2048',
    'Dec 21 smartd[1]: SMART Usage Attribute: 194 Temperature_Celsius changed from 61 to 62',
    "Dec 21 user: blk_update_request: I/O error UNC dev " + QUOTE_BREAK + " end",
    'Dec 21 pvedaemon[2]: unrelated line',
])


def journal(*args, **kwargs):
    return subprocess.CompletedProcess(args[0], 0, stdout=JOURNAL, stderr='')


class MatchingLines(unittest.TestCase):
    def test_the_journal_is_read_without_a_shell(self):
        with patch.object(journal_search.subprocess, 'run', side_effect=journal) as run:
            found = journal_search.matching_lines([QUOTE_BREAK, 'sdc'], '5 minutes ago', 30)
        argv = run.call_args.args[0]
        self.assertIsInstance(argv, list)
        self.assertNotIn('shell', run.call_args.kwargs)
        self.assertFalse(any(QUOTE_BREAK in part for part in argv))
        self.assertIn('dev sdc', found)
        self.assertIn(QUOTE_BREAK, found)

    def test_lines_are_filtered_and_limited_as_before(self):
        noise = re.compile(r'SMART (Usage|Prefailure) Attribute: .* changed from')
        with patch.object(journal_search.subprocess, 'run', side_effect=journal):
            found = journal_search.matching_lines(['SMART', 'I/O ERROR'], '5 minutes ago', 1, exclude=noise)
        self.assertEqual(found.splitlines(), ["Dec 21 user: blk_update_request: I/O error UNC dev " + QUOTE_BREAK + " end"])

    def test_nothing_to_look_for_reads_nothing(self):
        with patch.object(journal_search.subprocess, 'run') as run:
            self.assertEqual(journal_search.matching_lines(['', None], 'today', 30), '')
        run.assert_not_called()

    def test_the_notification_helper_uses_it(self):
        with patch.object(journal_search.subprocess, 'run', side_effect=journal):
            found = notification_events.capture_journal_context(['SMART'], lines=30)
        self.assertNotIn('changed from', found)

    def test_no_journal_pipeline_is_built_for_a_shell(self):
        for name in ('notification_events.py', 'flask_server.py'):
            source = (SCRIPTS_DIR / name).read_text()
            self.assertNotIn("grep -iE '{pattern}'", source, name)


class DiskErrorSource(unittest.TestCase):
    def setUp(self):
        self.watcher = notification_events.JournalWatcher(Queue())

    def recorded(self, message, transport):
        entry = {'MESSAGE': message, 'SYSLOG_IDENTIFIER': 'kernel', 'PRIORITY': '3'}
        if transport:
            entry['_TRANSPORT'] = transport
        with patch.object(self.watcher, '_record_disk_io_observation') as record, \
             patch.object(self.watcher, '_quick_smart_health', return_value='PASSED'), \
             patch.object(notification_events, 'capture_journal_context', return_value='') as context, \
             patch.object(self.watcher, '_emit'), \
             patch.object(self.watcher, '_save_disk_io_notified'), \
             patch.object(self.watcher, '_identify_block_device', return_value=''):
            self.watcher._process_entry(entry)
        return [call.args[0] for call in record.call_args_list], context.call_count

    def test_a_line_written_by_a_user_is_not_a_disk_error(self):
        # A real device name and the identifier and priority of the kernel:
        # only the transport, which journald sets, tells them apart.
        message = 'blk_update_request: I/O error UNC dev sdc end'
        for transport in ('syslog', 'journal', 'stdout', None):
            self.assertEqual(self.recorded(message, transport), ([], 0), transport)

    def test_a_kernel_disk_error_is_still_read(self):
        found, _ = self.recorded('blk_update_request: I/O error, dev sdc, sector 2048 op 0x0:(READ)', 'kernel')
        self.assertEqual(found, ['sdc'])

    def test_a_device_name_that_is_not_one_is_ignored(self):
        message = "blk_update_request: I/O error UNC dev " + QUOTE_BREAK + " end"
        self.assertEqual(self.recorded(message, 'kernel'), ([], 0))


if __name__ == '__main__':
    unittest.main()
