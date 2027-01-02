import json
import sys
import unittest
from pathlib import Path
from queue import Empty, Queue
from unittest.mock import patch


SCRIPTS_DIR = Path(__file__).resolve().parents[1]
APPIMAGE_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import notification_events  # noqa: E402
import notification_templates  # noqa: E402


class KernelTraceNotificationTests(unittest.TestCase):
    def setUp(self):
        hostname = patch.object(notification_events, "_hostname", return_value="lab")
        hostname.start()
        self.addCleanup(hostname.stop)
        self.queue = Queue()
        self.watcher = notification_events.JournalWatcher(self.queue)

    def _check(self, message, *, syslog_id="kernel", transport="kernel"):
        self.watcher._check_kernel_critical(
            message,
            syslog_id,
            4,
            {
                "_TRANSPORT": transport,
                "__REALTIME_TIMESTAMP": "1788883200000000",
            },
        )

    def test_bare_call_trace_is_not_an_event(self):
        self._check("Call Trace:")
        with self.assertRaises(Empty):
            self.queue.get_nowait()

    def test_kernel_warning_carries_attributable_fields(self):
        self._check(
            "WARNING: CPU: 2 PID: 418 Comm: z_wr_iss at arc_evict_state+0x12/0x80"
        )
        event = self.queue.get_nowait()
        self.assertEqual(event.event_type, "kernel_warning")
        self.assertEqual(event.severity, "WARNING")
        self.assertIn("Type: Kernel warning", event.data["kernel_details"])
        self.assertIn("Process: z_wr_iss (PID 418)", event.data["kernel_details"])
        self.assertIn("Component: arc_evict_state", event.data["kernel_details"])
        self.assertIn("Recorded: 2026-", event.data["kernel_details"])
        self.assertIn("WARNING: CPU", event.data["_journal_context"])

        self._check("Call Trace:")
        with self.assertRaises(Empty):
            self.queue.get_nowait()

    def test_application_text_cannot_impersonate_kernel_warning(self):
        self._check(
            "WARNING: CPU: 0 PID: 99 Comm: example at fake_function+0x1/0x2",
            syslog_id="systemd",
            transport="stdout",
        )
        with self.assertRaises(Empty):
            self.queue.get_nowait()

    def test_application_copies_do_not_start_an_oom_or_hide_the_next_kernel_warning(self):
        warning = "WARNING: CPU: 0 PID: 99 Comm: example at example_fn+0x1/0x2"
        for source in ("kernel", ""):
            for transport in ("stdout", "syslog", "journal", ""):
                with self.subTest(source=source, transport=transport):
                    self._check("copied " + warning, syslog_id=source, transport=transport)
                    self._check("copied kernel panic", syslog_id=source, transport=transport)
                    self._check("copied task invoked oom-killer", syslog_id=source, transport=transport)
                    self.assertTrue(self.queue.empty())
                    self.assertEqual(self.watcher._oom_lines, [])
        self._check(warning)
        event = self.queue.get_nowait()
        self.assertEqual(event.event_type, "kernel_warning")
        self.assertNotIn("copied", event.data["_journal_context"])
        self.assertTrue(self.queue.empty())

    def test_a_real_kernel_oom_ignores_copied_lines_before_its_victim(self):
        self._check("task invoked oom-killer", syslog_id="")
        self._check("copied Out of memory: Killed process 101 (copy)", transport="stdout")
        self.assertTrue(self.queue.empty())
        self._check("Out of memory: Killed process 202 (actual)")
        event = self.queue.get_nowait()
        self.assertEqual(event.event_type, "oom_kill")
        self.assertEqual(event.data["oom_analysis"]["victim_process"], "actual")
        self.assertEqual(event.data["oom_analysis"]["victim_process"], "actual")
        self.assertTrue(self.queue.empty())

    def test_plain_fallback_and_systemd_notifications_still_work(self):
        self.watcher._check_kernel_critical("INFO: task txg_sync:812 blocked for more than 120 seconds.", "", 6)
        self.assertEqual(self.queue.get_nowait().event_type, "kernel_warning")
        self._check("Out of memory", syslog_id="systemd", transport="journal")
        self.assertEqual(self.queue.get_nowait().event_type, "system_problem")

    def test_blocked_task_is_identified(self):
        self._check("INFO: task txg_sync:812 blocked for more than 120 seconds.")
        event = self.queue.get_nowait()
        self.assertEqual(event.event_type, "kernel_warning")
        self.assertIn("Type: Blocked kernel task", event.data["kernel_details"])
        self.assertIn("Process: txg_sync", event.data["kernel_details"])

    def test_event_is_visible_and_translated_in_every_monitor_locale(self):
        services = notification_templates.get_event_types_by_group()["services"]
        self.assertIn("kernel_warning", {item["type"] for item in services})
        for locale in ("en", "es", "de", "fr", "it", "pt", "ru", "sk", "sv"):
            messages = json.loads(
                (APPIMAGE_DIR / "messages" / locale / "common.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertTrue(
                messages["settings"]["notifications"]["eventTypes"]["kernel_warning"]
            )


if __name__ == "__main__":
    unittest.main()
