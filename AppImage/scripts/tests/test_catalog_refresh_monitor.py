"""The Monitor's catalog refresh button reuses the engine worker, reports the
last successful check and avoids duplicate or unauthorized refreshes."""
from pathlib import Path
import fcntl
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import catalog_tab  # noqa: E402


class RefreshControlTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.engine = self.root / "oci" / "engine"
        (self.engine / "src").mkdir(parents=True)
        (self.engine / "src" / "proxmenux_oci").mkdir()
        (self.engine / "src" / "proxmenux_oci" / "catalog_news.py").write_text("")
        self.cache = self.engine.parent / "catalog-cache"
        self.cache.mkdir()
        patches = (
            mock.patch.object(catalog_tab.lxc_apps, "_OCI_ENGINE_DIR", str(self.engine)),
            mock.patch.object(catalog_tab, "_refresh_processes", []),
            mock.patch.object(catalog_tab, "_news_cache", None),
            mock.patch.object(catalog_tab, "_product", return_value="pve"),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def process(self, running=True):
        process = mock.Mock()
        process.poll.return_value = None if running else 0
        return process

    def test_unavailable_engine_cannot_be_refreshed(self):
        with mock.patch.object(catalog_tab.lxc_apps, "_OCI_ENGINE_DIR", str(self.root / "missing")):
            self.assertEqual(catalog_tab.refresh_catalog_now(),
                             {"started": False, "refreshing": False, "unavailable": True})

    def test_a_backup_server_has_no_catalog_to_refresh(self):
        with mock.patch.object(catalog_tab, "_product", return_value="pbs"), \
                mock.patch.object(catalog_tab.subprocess, "Popen") as spawn:
            self.assertTrue(catalog_tab.refresh_catalog_now()["unavailable"])
        spawn.assert_not_called()

    def test_force_bypasses_the_six_hour_throttle_and_spawns_the_engine_worker(self):
        stamp = self.cache / "monitor-refresh.stamp"
        stamp.write_text("fresh")
        process = self.process()
        with mock.patch.object(catalog_tab.subprocess, "Popen", return_value=process) as spawn, \
                mock.patch.object(catalog_tab.threading, "Thread") as reaper:
            self.assertFalse(catalog_tab._refresh_catalog())
            spawn.assert_not_called()
            result = catalog_tab.refresh_catalog_now()
        self.assertEqual(result, {"started": True, "refreshing": True})
        self.assertEqual(spawn.call_count, 1)
        command = spawn.call_args.args[0]
        self.assertIn("catalog_refresh", command[2])
        self.assertEqual(command[-2:], [str(self.engine), "1"])
        self.assertEqual(reaper.call_args.kwargs["target"], catalog_tab._reap_refresh_process)
        self.assertEqual(reaper.call_args.kwargs["args"][0], process)
        self.assertEqual(reaper.call_args.kwargs["args"][1], str(self.cache / catalog_tab._FORCE_MARKER))
        reaper.return_value.start.assert_called_once_with()
        self.assertTrue((self.cache / catalog_tab._FORCE_MARKER).exists())

    def test_spawn_failure_removes_the_pending_marker_and_reports_an_error(self):
        with mock.patch.object(catalog_tab.subprocess, "Popen", side_effect=OSError("no spawn")):
            self.assertEqual(catalog_tab.refresh_catalog_now(),
                             {"started": False, "refreshing": False, "error": "spawn_failed"})
        self.assertFalse((self.cache / catalog_tab._FORCE_MARKER).exists())

    def test_a_forced_marker_survives_a_restart_and_stale_markers_are_reclaimed(self):
        marker = self.cache / catalog_tab._FORCE_MARKER
        marker.write_text("pending")
        with mock.patch.object(catalog_tab.subprocess, "Popen") as spawn:
            self.assertEqual(catalog_tab.refresh_catalog_now(),
                             {"started": False, "refreshing": True})
            spawn.assert_not_called()
        old = __import__("time").time() - catalog_tab._REFRESH_RETRY_AFTER_FAILURE - 1
        __import__("os").utime(marker, (old, old))
        process = self.process()
        with mock.patch.object(catalog_tab.subprocess, "Popen", return_value=process) as spawn, \
                mock.patch.object(catalog_tab.threading, "Thread"):
            self.assertTrue(catalog_tab.refresh_catalog_now()["started"])
        self.assertEqual(spawn.call_count, 1)

    def test_a_failed_automatic_refresh_retries_sooner_but_success_keeps_six_hours(self):
        import os
        import time
        stamp = self.cache / "monitor-refresh.stamp"
        result = self.cache / "develop-result.json"
        now = time.time()
        stamp.write_text("stamp")
        result.write_text('{"ok": false}')
        os.utime(stamp, (now - 3601, now - 3601))
        os.utime(result, (now - 3600, now - 3600))
        process = self.process()
        with mock.patch.object(catalog_tab.subprocess, "Popen", return_value=process) as spawn, \
                mock.patch.object(catalog_tab.threading, "Thread"):
            self.assertTrue(catalog_tab._refresh_catalog())
        self.assertEqual(spawn.call_count, 1)
        # A successful result keeps the six-hour throttle, even when older than an hour.
        process.poll.return_value = 0
        result.write_text('{"ok": true}')
        os.utime(stamp, (now - 3601, now - 3601))
        os.utime(result, (now - 3600, now - 3600))
        with mock.patch.object(catalog_tab.subprocess, "Popen") as spawn:
            self.assertFalse(catalog_tab._refresh_catalog())
            spawn.assert_not_called()

    def test_a_forced_refresh_is_not_queued_twice(self):
        process = self.process()
        with mock.patch.object(catalog_tab.subprocess, "Popen", return_value=process) as spawn, \
                mock.patch.object(catalog_tab.threading, "Thread"):
            self.assertTrue(catalog_tab.refresh_catalog_now()["started"])
            second = catalog_tab.refresh_catalog_now()
        self.assertEqual(second, {"started": False, "refreshing": True})
        self.assertEqual(spawn.call_count, 1)

    def test_a_forced_refresh_queues_behind_an_automatic_refresh(self):
        first, second = self.process(), self.process()
        with mock.patch.object(catalog_tab.subprocess, "Popen", side_effect=[first, second]) as spawn, \
                mock.patch.object(catalog_tab.threading, "Thread"):
            self.assertTrue(catalog_tab._refresh_catalog())
            self.assertTrue(catalog_tab.refresh_catalog_now()["started"])
            third = catalog_tab.refresh_catalog_now()
        self.assertEqual(third, {"started": False, "refreshing": True})
        commands = [call.args[0][-1] for call in spawn.call_args_list]
        self.assertEqual(commands, ["0", "1"])

    def test_a_cli_worker_holding_the_engine_lock_is_seen_as_running(self):
        lock_path = self.cache / "refresh.lock"
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertTrue(catalog_tab._refresh_running())
        self.assertFalse(catalog_tab._refresh_running())


class CatalogStatusPayloadTests(unittest.TestCase):
    def metadata(self, value):
        with mock.patch.object(catalog_tab, "_product", return_value="pve"), \
                mock.patch.object(catalog_tab.lxc_apps, "oci_catalog_dir", return_value="/catalog/abc"), \
                mock.patch.object(catalog_tab, "_news", return_value=value), \
                mock.patch.object(catalog_tab, "_refresh_catalog", return_value=False), \
                mock.patch.object(catalog_tab, "_refresh_running", return_value=False):
            return catalog_tab.list_items("en", known="abc")

    def test_the_unchanged_answer_carries_the_last_update_and_failure_state(self):
        answer = self.metadata({
            "days": 30, "dates": {"a": "2026-01-01"},
            "updated_at": "2026-01-01T10:00:00Z",
            "refresh": {"ok": True, "error": "", "finished_at": "2026-01-01T10:00:00Z"},
        })
        self.assertEqual(answer["updated_at"], "2026-01-01T10:00:00Z")
        self.assertEqual(answer["new_days"], 30)
        self.assertFalse(answer["refresh_failed"])
        self.assertFalse(answer["refreshing"])

    def test_a_failed_worker_is_reported_without_losing_the_last_update(self):
        answer = self.metadata({
            "days": 30, "dates": {},
            "updated_at": "2026-01-01T10:00:00Z",
            "refresh": {"ok": False, "error": "offline", "finished_at": "2026-01-01T10:05:00Z"},
        })
        self.assertTrue(answer["refresh_failed"])
        self.assertEqual(answer["updated_at"], "2026-01-01T10:00:00Z")

    def test_news_normalizes_the_engine_answer_and_varies_with_the_cache(self):
        output = ('{"days": 30, "dates": {"a": "2026-01-01"}, "updated_at": "2026-01-01T10:00:00Z", '
                  '"refresh": {"ok": true, "error": "", "finished_at": "2026-01-01T10:00:00Z"}}')
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=output))
        engine = self.engine()
        with mock.patch.object(catalog_tab.subprocess, "run", run), \
                mock.patch.object(catalog_tab.lxc_apps, "_OCI_ENGINE_DIR", str(engine)), \
                mock.patch.object(catalog_tab.lxc_apps, "oci_catalog_dir", return_value="/catalog/abc"), \
                mock.patch.object(catalog_tab, "_catalog_cache_stamp", side_effect=[1, 2]):
            first = catalog_tab._news()
            second = catalog_tab._news()
        self.assertEqual(first["updated_at"], "2026-01-01T10:00:00Z")
        self.assertEqual(first["refresh"]["ok"], True)
        self.assertEqual(second, first)
        self.assertEqual(run.call_count, 2)

    def engine(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "oci" / "engine"
        (root / "src" / "proxmenux_oci").mkdir(parents=True)
        (root / "src" / "proxmenux_oci" / "catalog_news.py").write_text("")
        return root


if __name__ == "__main__":
    unittest.main()
