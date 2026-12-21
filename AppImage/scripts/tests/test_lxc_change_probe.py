"""Updates applied outside ProxMenux are noticed by the 15-minute change probe."""
import copy
import datetime
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import lxc_apps  # noqa: E402
import lxc_change_probe as probe  # noqa: E402
import lxc_check_job  # noqa: E402
import managed_installs  # noqa: E402
import notification_events  # noqa: E402

OBSERVED = "2026-11-27T10:00:00Z"
OBSERVED_AT = int(datetime.datetime(2026, 11, 27, 10, 0, tzinfo=datetime.timezone.utc).timestamp())
DPKG = "/var/lib/dpkg/status"


def app(app_id, via, **fields):
    return {"id": app_id, "installed_via": via, "state": {"checked_at": OBSERVED}, **fields}


def os_row(family="debian", last_check="2026-11-27T10:00:00.250000Z"):
    return {"_os_family": family, "update_check": {"last_check": last_check}}


def start(test, target, name, **kwargs):
    patcher = patch.object(target, name, **kwargs)
    mock = patcher.start()
    test.addCleanup(patcher.stop)
    return mock


class WatchedPathsTests(unittest.TestCase):
    def test_packages_and_app_files_are_watched_from_their_last_observation(self):
        apps = [app("pkg", "dpkg"), app("musl", "apk"),
                app("ddns", "file", file_path="/root/.cloudflare-ddns"),
                app("tool", "binary", binary_path="/usr/local/bin/tool"),
                app("py", "python_dist"), app("cmd", "command"), app("man", "manual"),
                app("img", "oci_image"), app("stack", "docker_label"),
                {"id": "new", "installed_via": "file", "file_path": "/opt/new", "state": {}}]
        self.assertEqual(probe.watched(os_row(), apps), [
            (DPKG, OBSERVED_AT, None),
            (DPKG, OBSERVED_AT, "pkg"),
            ("/lib/apk/db/installed", OBSERVED_AT, "musl"),
            ("/root/.cloudflare-ddns", OBSERVED_AT, "ddns"),
            ("/usr/local/bin/tool", OBSERVED_AT, "tool"),
        ])

    def test_an_app_is_watched_from_the_later_of_its_upstream_check_and_local_observation(self):
        later = {"id": "ddns", "installed_via": "file", "file_path": "/root/.cloudflare-ddns",
                 "state": {"checked_at": OBSERVED, "observed_at": "2026-11-27T11:00:00Z"}}
        self.assertEqual(probe.watched(None, [later]), [("/root/.cloudflare-ddns", OBSERVED_AT + 3600, "ddns")])

    def test_an_unsupported_or_never_checked_os_is_not_watched(self):
        self.assertEqual(probe.watched(os_row("arch"), []), [])
        self.assertEqual(probe.watched({"_os_family": "debian", "update_check": {}}, []), [])
        self.assertEqual(probe.watched(os_row("alpine"), []), [("/lib/apk/db/installed", OBSERVED_AT, None)])


class StatTests(unittest.TestCase):
    def test_one_stat_without_a_shell_reports_only_existing_paths(self):
        output = f"{DPKG}|1800000000\n/opt/a|b|1800000100\nnoise\n/elsewhere|5\n"
        pct = start(self, lxc_apps, "_pct_exec",
                    return_value=(1, output, "stat: cannot statx '/missing': No such file"))
        paths = ["/missing", "/opt/a|b", DPKG]
        self.assertEqual(probe._ctimes("101", paths), {DPKG: 1800000000, "/opt/a|b": 1800000100})
        pct.assert_called_once_with("101", ["stat", "-L", "-c", "%n|%Z", "--", *paths], timeout=5)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.reservation = Mock()
        self.guard = start(self, lxc_check_job, "guard")
        self.acquire = start(self, lxc_check_job, "acquire", return_value=self.reservation)
        self.refresh = start(self, managed_installs, "refresh_lxc")
        self.capture = start(self, lxc_apps, "capture_installed_observations", return_value=[
            {"id": "pkg", "verified": True}, {"id": "ddns", "verified": False}])
        self.store = start(self, lxc_apps, "store_installed_observations")
        self.apps = [app("pkg", "dpkg"), app("ddns", "file", file_path="/root/.cloudflare-ddns")]

    def stat(self, ctimes):
        return start(self, probe, "_ctimes", return_value=ctimes)

    def test_nothing_newer_than_the_last_observation_takes_no_lock(self):
        self.stat({DPKG: OBSERVED_AT - 1, "/root/.cloudflare-ddns": OBSERVED_AT - 1})
        probe.probe("101", os_row(), self.apps)
        self.guard.assert_not_called()
        self.acquire.assert_not_called()
        self.refresh.assert_not_called()
        self.capture.assert_not_called()

    def test_a_package_change_rereads_pending_packages_and_package_apps_only(self):
        self.stat({DPKG: OBSERVED_AT, "/root/.cloudflare-ddns": OBSERVED_AT - 1})
        probe.probe("101", os_row(), self.apps)
        self.refresh.assert_called_once_with(101, refresh_package_cache=False)
        self.capture.assert_called_once_with("101", {"pkg"})
        self.store.assert_called_once_with("101", [{"id": "pkg", "verified": True}])
        self.reservation.close.assert_called_once_with()

    def test_a_changed_app_file_rereads_that_app_without_the_package_list(self):
        self.stat({DPKG: OBSERVED_AT - 1, "/root/.cloudflare-ddns": OBSERVED_AT + 600})
        probe.probe("101", os_row(), self.apps)
        self.refresh.assert_not_called()
        self.capture.assert_called_once_with("101", {"ddns"})

    def test_the_lock_is_released_when_rereading_fails(self):
        self.stat({DPKG: OBSERVED_AT + 1})
        self.refresh.side_effect = OSError("could not persist LXC update check")
        with self.assertRaises(OSError):
            probe.probe("101", os_row(), [])
        self.reservation.close.assert_called_once_with()

    def test_a_ct_busy_with_another_operation_is_left_for_the_next_round(self):
        self.stat({DPKG: OBSERVED_AT + 1})
        self.acquire.side_effect = BlockingIOError("update running")
        with self.assertRaises(BlockingIOError):
            probe.probe("101", os_row(), [])
        self.refresh.assert_not_called()

    def test_a_changed_ct_that_is_oci_locked_or_disabled_is_not_reread(self):
        self.guard.side_effect = RuntimeError("Container is locked by Proxmox")
        self.stat({DPKG: OBSERVED_AT + 1})
        with self.assertRaises(RuntimeError):
            probe.probe("101", os_row(), [])
        self.acquire.assert_not_called()
        self.refresh.assert_not_called()


class RoundTests(unittest.TestCase):
    def setUp(self):
        self.enabled = start(self, managed_installs, "_lxc_updates_detection_enabled", return_value=True)
        start(self, managed_installs, "get_active_items", return_value=[
            {"type": "lxc", "_vmid": "101", **os_row()}, {"type": "nvidia_xfree86"}])
        start(self, managed_installs, "_list_pve_lxcs", return_value=[
            {"vmid": "101", "status": "running"}, {"vmid": "102", "status": "stopped"},
            {"vmid": "103", "status": "running"}, {"vmid": "104", "status": "running"}])
        start(self, lxc_apps, "load_sidecar", side_effect=lambda vmid: {"apps": [app(vmid, "dpkg")]})
        self.oci = start(self, managed_installs, "_get_oci_managed_vmids", return_value={})

    def test_only_running_cts_are_probed_and_one_failure_does_not_stop_the_round(self):
        each = start(self, probe, "probe", side_effect=[BlockingIOError(), OSError("disk full"), None])
        probe.run()
        self.assertEqual([c.args[0] for c in each.call_args_list], ["101", "103", "104"])
        self.assertEqual(each.call_args_list[0].args[1]["_os_family"], "debian")
        self.assertIsNone(each.call_args_list[1].args[1])

    def test_oci_cts_are_skipped_with_one_oci_lookup_per_round(self):
        self.oci.return_value = {"103": "secure-gateway"}
        each = start(self, probe, "probe")
        probe.run()
        self.assertEqual([c.args[0] for c in each.call_args_list], ["101", "104"])
        self.oci.assert_called_once_with()

    def test_nothing_runs_while_detection_is_disabled(self):
        self.enabled.return_value = False
        each = start(self, probe, "probe")
        probe.run()
        each.assert_not_called()


class CollectorCadenceTests(unittest.TestCase):
    def test_the_collector_probes_every_15_minutes(self):
        collector = SimpleNamespace(_last_change_probe=0)
        each = start(self, probe, "run")
        for now in (1000.0, 1899.0, 1900.0):
            with patch.object(notification_events.time, "time", return_value=now):
                notification_events.PollingCollector._check_lxc_changes(collector)
        self.assertEqual(each.call_count, 2)


class OutsideUpdateTests(unittest.TestCase):
    """The real capture and merge, with only the CT and the sidecar file simulated."""

    def setUp(self):
        checked_at = time.time() - 3600
        self.ctime = int(checked_at) + 600
        self.checked_at = (datetime.datetime.fromtimestamp(checked_at, datetime.timezone.utc)
                           .replace(microsecond=0).isoformat().replace("+00:00", "Z"))
        self.data = {"apps": [{
            "id": "ddns", "name": "cloudflare-ddns", "installed_via": "file",
            "file_path": "/root/.cloudflare-ddns", "file_regex": r"(\d+\.\d+\.\d+)", "repo": "favonia/cloudflare-ddns",
            "state": {"installed_version": "1.17.1", "latest_version": "1.18.0", "update_available": True,
                      "error": None, "latest_published_at": None,
                      "checked_at": self.checked_at}}]}
        start(self, lxc_apps, "_read_sidecar", side_effect=lambda _vmid: copy.deepcopy(self.data))
        start(self, lxc_apps, "_write_sidecar", side_effect=self.write)
        start(self, lxc_apps, "detect_installed_version", return_value=("1.18.0", None))
        start(self, lxc_apps, "fetch_latest_upstream_details", side_effect=AssertionError("upstream queried"))
        start(self, lxc_apps, "_fire_update_notification", side_effect=AssertionError("notification sent"))
        start(self, managed_installs, "refresh_lxc", side_effect=AssertionError("package list re-read"))
        start(self, lxc_check_job, "guard")
        self.acquire = start(self, lxc_check_job, "acquire", return_value=Mock())
        start(self, probe, "_ctimes", side_effect=lambda _vmid, _paths: {"/root/.cloudflare-ddns": self.ctime})

    def write(self, _vmid, data, *args, **kwargs):
        self.data = copy.deepcopy(data)
        return True

    def test_an_app_updated_by_hand_loses_its_badge_without_upstream_calls_or_notifications(self):
        probe.probe("101", None, lxc_apps.load_sidecar("101")["apps"])
        state = self.data["apps"][0]["state"]
        self.assertEqual(state["installed_version"], "1.18.0")
        self.assertFalse(state["update_available"])
        self.assertEqual(state["latest_version"], "1.18.0")
        self.assertGreater(probe._observed_at(state["observed_at"]), self.ctime)
        self.assertEqual(state["checked_at"], self.checked_at, "the upstream check keeps its date")

        probe.probe("101", None, lxc_apps.load_sidecar("101")["apps"])
        self.assertEqual(self.acquire.call_count, 1, "an observed change is read once")


if __name__ == "__main__":
    unittest.main()
