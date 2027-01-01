"""Schedule of the automatic LXC and app update check (Settings -> LXC Update Detection)."""
import datetime
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import lxc_update_schedule as schedule  # noqa: E402
import managed_installs  # noqa: E402
import notification_events  # noqa: E402

UTC = datetime.timezone.utc


class FakeSettings:
    def __init__(self, values=None, fail_writes=False):
        self.values = dict(values or {})
        self.fail_writes = fail_writes

    def get_setting(self, key, default=None):
        return self.values.get(key, default)

    def set_setting(self, key, value):
        if self.fail_writes:
            raise OSError("database is read-only")
        self.values[key] = value


def use_settings(test, values=None, fail_writes=False):
    store = FakeSettings(values, fail_writes)
    patcher = patch.object(schedule, "_settings", return_value=store)
    patcher.start()
    test.addCleanup(patcher.stop)
    test.addCleanup(setattr, schedule, "_running", False)
    return store


def use_timezone(test, name):
    previous = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()

    def restore():
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()
    test.addCleanup(restore)


def local(year, month, day, hour, minute):
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


def utc(epoch):
    return datetime.datetime.fromtimestamp(epoch, UTC)


def fake_collector():
    return SimpleNamespace(_last_managed_check=0, UPDATE_CHECK_INTERVAL=86400,
                           _run_managed_installs_check=Mock())


class NextCheckTests(unittest.TestCase):
    def setUp(self):
        use_timezone(self, "UTC")

    def test_without_a_start_time_the_check_counts_from_the_last_one(self):
        for hours in (6, 12, 24):
            self.assertEqual(schedule.next_check_at(1000.0, hours, "", 2000.0), 1000.0 + hours * 3600)

    def test_a_first_run_or_a_clock_moved_back_is_due_now(self):
        self.assertEqual(schedule.next_check_at(None, 24, "15:00", 500.0), 500.0)
        self.assertEqual(schedule.next_check_at(900.0, 24, "", 500.0), 500.0)

    def test_start_time_checks_repeat_every_interval(self):
        late_start = local(2026, 11, 26, 15, 0) + 48  # the collector cycle began 48 s after 15:00
        self.assertEqual(schedule.next_check_at(late_start, 6, "15:00", late_start), local(2026, 11, 26, 21, 0))
        evening = local(2026, 11, 26, 22, 0)
        self.assertEqual(schedule.next_check_at(evening, 6, "15:00", evening), local(2026, 11, 27, 3, 0))
        self.assertEqual(schedule.next_check_at(evening, 12, "15:00", evening), local(2026, 11, 27, 3, 0))
        self.assertEqual(schedule.next_check_at(evening, 24, "15:00", evening), local(2026, 11, 27, 15, 0))

    def test_a_check_missed_while_stopped_runs_once_then_the_schedule_resumes(self):
        last = local(2026, 11, 24, 15, 0)
        restart = local(2026, 11, 26, 14, 0)
        self.assertLessEqual(schedule.next_check_at(last, 24, "15:00", restart), restart)
        self.assertEqual(schedule.next_check_at(restart, 24, "15:00", restart), local(2026, 11, 26, 15, 0))

    def test_a_check_started_less_than_5_minutes_before_a_start_time_counts_for_it(self):
        check_now = local(2026, 11, 26, 14, 58)
        self.assertEqual(schedule.next_check_at(check_now, 6, "15:00", check_now), local(2026, 11, 26, 21, 0))
        earlier = local(2026, 11, 26, 14, 50)
        self.assertEqual(schedule.next_check_at(earlier, 6, "15:00", earlier), local(2026, 11, 26, 15, 0))

    def test_a_start_time_saved_after_its_slot_waits_for_the_next_one(self):
        last = local(2026, 11, 26, 9, 0)
        saved = local(2026, 11, 26, 14, 0)
        self.assertEqual(schedule.next_check_at(last, 24, "12:00", saved, saved), local(2026, 11, 27, 12, 0))
        self.assertEqual(schedule.next_check_at(last, 24, "15:00", saved, saved), local(2026, 11, 26, 15, 0))
        # A save dated ahead of the clock (the clock stepped back) is ignored.
        self.assertEqual(schedule.next_check_at(last, 24, "12:00", saved, saved + 60), local(2026, 11, 26, 12, 0))


class DaylightSavingTests(unittest.TestCase):
    def setUp(self):
        use_timezone(self, "Europe/Madrid")

    def test_a_start_time_skipped_by_the_change_runs_once_the_clock_passes_it(self):
        # 29 March 2026: 02:00 CET jumps to 03:00 CEST, so 02:30 does not exist.
        last = local(2026, 3, 28, 2, 30)
        self.assertEqual(utc(schedule.next_check_at(last, 24, "02:30", last)),
                         datetime.datetime(2026, 3, 29, 1, 30, tzinfo=UTC))  # 03:30 CEST

    def test_a_repeated_start_time_runs_once(self):
        # 25 October 2026: 03:00 CEST goes back to 02:00 CET, so 02:30 happens twice.
        before = local(2026, 10, 25, 1, 0)
        first = schedule.next_check_at(before, 24, "02:30", before)
        self.assertEqual(utc(schedule.next_check_at(first, 24, "02:30", first)),
                         datetime.datetime(2026, 10, 26, 1, 30, tzinfo=UTC))  # 02:30 CET next day


class SettingsTests(unittest.TestCase):
    def test_invalid_stored_values_fall_back_to_every_24_hours(self):
        for interval, anchor in (("7", "25:00"), ("abc", "9:00"), (None, None), ("12.0", "")):
            use_settings(self, {schedule._INTERVAL_KEY: interval, schedule._ANCHOR_KEY: anchor})
            self.assertEqual(schedule.interval_hours(), 24)
            self.assertEqual(schedule.anchor(), "")

    def test_save_accepts_only_6_12_or_24_hours_and_an_optional_hh_mm(self):
        store = use_settings(self)
        for interval, anchor in (("6", ""), (12, "09:05"), ("24", None), (24, "23:59")):
            self.assertIsNone(schedule.save(interval, anchor), (interval, anchor))
        saved = dict(store.values)
        self.assertIsNotNone(saved.pop(schedule._SAVED_KEY, None))
        self.assertEqual(saved, {schedule._INTERVAL_KEY: "24", schedule._ANCHOR_KEY: "23:59"})
        before = dict(store.values)
        for interval, anchor in (("7", ""), (True, ""), (None, ""), (24.0, ""),
                                 ("24", "24:00"), ("24", "9:00"), ("24", 900), ("24", "09:00 ")):
            self.assertIsNotNone(schedule.save(interval, anchor), (interval, anchor))
        self.assertEqual(store.values, before)

    def test_saving_a_start_time_whose_slot_has_passed_runs_no_check(self):
        use_timezone(self, "UTC")
        now = local(2026, 11, 26, 14, 0)
        store = use_settings(self, {schedule._STARTED_KEY: str(local(2026, 11, 26, 9, 0))})
        with patch.object(schedule.time, "time", return_value=now):
            self.assertIsNone(schedule.save(24, "12:00"))
        self.assertFalse(schedule.due(now))
        self.assertEqual(schedule.status(now)["next_check_at"], "2026-11-27T12:00:00Z")
        saved = store.values[schedule._SAVED_KEY]
        with patch.object(schedule.time, "time", return_value=now + 60):
            self.assertIsNone(schedule.save("24", "12:00"))
        self.assertEqual(store.values[schedule._SAVED_KEY], saved, "an unchanged schedule keeps its date")

    def test_a_restart_runs_the_check_only_when_one_is_due(self):
        now = 1_800_000_000.0
        use_settings(self, {schedule._INTERVAL_KEY: "6", schedule._STARTED_KEY: str(now - 3600)})
        self.assertFalse(schedule.due(now))
        use_settings(self, {schedule._INTERVAL_KEY: "6", schedule._STARTED_KEY: str(now - 7 * 3600)})
        self.assertTrue(schedule.due(now))

    def test_a_database_that_cannot_store_the_start_does_not_rerun_every_cycle(self):
        now = 1_800_000_000.0
        use_settings(self, fail_writes=True)
        self.assertTrue(schedule.due(now))
        schedule.mark_started(now)
        self.assertFalse(schedule.due(now + 60, fallback_start=now))

    def test_status_reports_the_running_check_and_the_next_one(self):
        now = 1_800_000_000.0
        store = use_settings(self, {schedule._INTERVAL_KEY: "12"})
        schedule.mark_started(now)
        self.assertEqual(schedule.status(now + 5)["state"], "running")
        schedule.mark_finished(now + 90)
        status = schedule.status(now + 100)
        self.assertEqual(status["state"], "idle")
        self.assertEqual(status["interval_hours"], 12)
        self.assertEqual(status["last_check_started_at"], utc(now).isoformat().replace("+00:00", "Z"))
        self.assertEqual(status["last_check_finished_at"], utc(now + 90).isoformat().replace("+00:00", "Z"))
        self.assertEqual(status["next_check_at"], utc(now + 12 * 3600).isoformat().replace("+00:00", "Z"))
        self.assertEqual(store.values[schedule._FINISHED_KEY], str(now + 90))


class CollectorTests(unittest.TestCase):
    def test_lxc_requests_do_not_move_the_vm_deadline(self):
        started = 1_800_000_000
        use_settings(self)
        schedule.mark_vm_started(started)
        schedule.mark_started(started + 86000)
        schedule.mark_finished(started + 86001)
        self.assertFalse(schedule.vm_due(started + 86399, 0))
        self.assertTrue(schedule.vm_due(started + 86400, 0))
        self.assertFalse(schedule.due(started + 86400))

    def test_vm_cycle_uses_the_shared_anchor_and_interval(self):
        use_timezone(self, "UTC")
        use_settings(self, {schedule._ANCHOR_KEY: "09:00", schedule._INTERVAL_KEY: "6"})
        start = local(2026, 11, 26, 10, 0)
        self.assertFalse(schedule.vm_due(start + 5 * 3600 - 1, start))
        self.assertTrue(schedule.vm_due(start + 5 * 3600, start))

    def test_the_automatic_check_runs_only_when_due_and_records_its_start_and_end(self):
        now = 1_800_000_000.0
        store = use_settings(self, {schedule._STARTED_KEY: str(now - 3600)})
        collector = fake_collector()
        with patch.object(notification_events.time, "time", return_value=now):
            notification_events.PollingCollector._check_managed_installs_updates(collector)
        collector._run_managed_installs_check.assert_not_called()

        store.values[schedule._STARTED_KEY] = str(now - 25 * 3600)
        with patch.object(notification_events.time, "time", return_value=now):
            notification_events.PollingCollector._check_managed_installs_updates(collector)
        collector._run_managed_installs_check.assert_called_once_with(force_package_cache=False)
        self.assertEqual(store.values[schedule._STARTED_KEY], str(now))
        self.assertEqual(store.values[schedule._FINISHED_KEY], str(now))
        self.assertFalse(schedule._running)

    def test_a_failed_check_still_records_its_end(self):
        store = use_settings(self)
        collector = fake_collector()
        collector._run_managed_installs_check.side_effect = RuntimeError("registry unavailable")
        with self.assertRaises(RuntimeError):
            notification_events.PollingCollector._check_managed_installs_updates(collector)
        self.assertIn(schedule._FINISHED_KEY, store.values)
        self.assertFalse(schedule._running)


class CheckNowTests(unittest.TestCase):
    def test_a_request_runs_the_check_on_the_next_cycle(self):
        now = 1_800_000_000.0
        use_settings(self, {schedule._STARTED_KEY: str(now - 3600)})
        self.assertFalse(schedule.due(now))
        code, payload = schedule.request_check_now(now)
        self.assertEqual((code, payload["state"]), (202, "queued"))
        self.assertTrue(schedule.due(now + 30))
        self.assertTrue(schedule.requested())
        schedule.mark_started(now + 30)
        self.assertFalse(schedule.requested())
        self.assertFalse(schedule.due(now + 90))

    def test_another_request_waits_for_the_running_check_and_the_cooldown(self):
        now = 1_800_000_000.0
        use_settings(self, {schedule._STARTED_KEY: str(now - 3600)})
        self.assertEqual(schedule.request_check_now(now)[0], 202)
        self.assertEqual(schedule.request_check_now(now + 1)[0], 409)  # queued
        schedule.mark_started(now + 30)
        self.assertEqual(schedule.request_check_now(now + 40)[0], 409)  # running
        schedule.mark_finished(now + 120)
        code, payload = schedule.request_check_now(now + 130)
        self.assertEqual((code, payload["retry_after"]), (429, 201))
        self.assertEqual(schedule.status(now + 130)["cooldown_seconds"], 201)
        self.assertEqual(schedule.request_check_now(now + 330)[0], 202)

    def test_the_collector_runs_a_requested_check_with_a_fresh_package_index(self):
        now = 1_800_000_000.0
        use_settings(self, {schedule._STARTED_KEY: str(now - 3600), schedule._REQUESTED_KEY: str(now - 10)})
        collector = fake_collector()
        with patch.object(notification_events.time, "time", return_value=now):
            notification_events.PollingCollector._check_managed_installs_updates(collector)
        collector._run_managed_installs_check.assert_called_once_with(force_package_cache=True)

    def test_a_forced_check_asks_the_lxc_checker_to_refresh_the_index(self):
        use_settings(self)
        item = {"id": "lxc:101", "type": "lxc", "_vmid": "101"}
        checker = Mock(return_value={"available": False, "latest": None, "error": None})
        with patch.object(managed_installs, "_read_registry", return_value={"items": [item]}), \
                patch.object(managed_installs, "_write_registry", return_value=True), \
                patch.object(managed_installs, "_list_pve_lxcs",
                             return_value=[{"vmid": "101", "status": "running", "name": "web"}]), \
                patch.object(managed_installs, "_clear_lxc_check_invalid_marker"), \
                patch.dict(managed_installs._CHECKERS, {"lxc": checker}):
            managed_installs.check_for_updates(force_package_cache=True)
            managed_installs.check_for_updates(force=True)
        self.assertEqual(checker.call_args_list, [call(item, force_package_cache=True), call(item)])

    def test_a_forced_refresh_ignores_the_index_age(self):
        now = 1_800_000_000
        use_settings(self)
        with patch.object(managed_installs, "_run_pct_pkg_listing", return_value=(True, f"{now - 60}\n", "")), \
                patch.object(managed_installs.time, "time", return_value=now), \
                patch.object(managed_installs.subprocess, "run",
                             return_value=SimpleNamespace(returncode=0, stderr="")):
            self.assertTrue(managed_installs._refresh_lxc_pkg_cache_if_stale("101", "debian", force=True)["refreshed"])


class PackageIndexThresholdTests(unittest.TestCase):
    def test_the_index_is_refreshed_once_per_check_interval(self):
        now = 1_800_000_000
        for interval, age, refreshed in (("6", 7 * 3600, True), ("24", 7 * 3600, False),
                                         ("24", 25 * 3600, True), (None, 25 * 3600, True)):
            use_settings(self, {schedule._INTERVAL_KEY: interval})
            listing = (True, f"{now - age}\n", "")
            with patch.object(managed_installs, "_run_pct_pkg_listing", return_value=listing), \
                    patch.object(managed_installs.time, "time", return_value=now), \
                    patch.object(managed_installs.subprocess, "run",
                                 return_value=SimpleNamespace(returncode=0, stderr="")) as run:
                result = managed_installs._refresh_lxc_pkg_cache_if_stale("101", "debian")
            self.assertEqual(result["refreshed"], refreshed, (interval, age))
            self.assertEqual(run.called, refreshed)


class RouteTests(unittest.TestCase):
    def test_routes_require_authentication(self):
        source = (SCRIPTS_DIR / "flask_server.py").read_text()
        for route in ("@app.route('/api/lxc-updates/schedule', methods=['GET'])",
                      "@app.route('/api/lxc-updates/schedule', methods=['POST'])",
                      "@app.route('/api/lxc-updates/check-now', methods=['POST'])"):
            self.assertIn(route + "\n@require_auth\n", source)


if __name__ == "__main__":
    unittest.main()
