"""No live guests, package operations or Proxmox services."""
from email.utils import formatdate
import json
import os
import subprocess
import tempfile
from pathlib import Path
import sys
from threading import Barrier, Event, Lock
import unittest
from flask import Flask, g, jsonify, request
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "tests"))
from test_access_modes import functions
import jwt_middleware as auth
import managed_installs as registry
import permissions
import vm_journal
import vm_updates as updates

INSTANCE = "a" * 64
NOW = 1800000000
ROW = "libssl3/stable-security 3.0.2-1 amd64 [upgradable from: 3.0.1-1]\n"


def output(stamp=NOW-30, rows=""):
    date = formatdate(stamp, usegmt=True)
    return f"ID=debian\nupdates|{date}|\nsecurity|{date}|\nListing...\n{rows}END\n"


def response(**overrides):
    data = {"exited": 1, "exitcode": 0, "out-data": output()}
    data.update(overrides)
    return json.dumps(data)


class PackageTests(unittest.TestCase):
    def test_age_is_separate_from_check_time(self):
        fresh = updates._parse(output(), NOW)
        self.assertIs(fresh["available"], False)
        self.assertEqual(fresh["package_lists_age_seconds"], 30)
        self.assertEqual(fresh["count"], 0)
        for stamp in (0, NOW+1, NOW-259200):
            stale = updates._parse(output(stamp), NOW)
            self.assertTrue(stale["package_lists_stale"])
            for key in ("available", "count", "security_count"):
                self.assertIsNone(stale[key])

    def test_missing_channel_and_bad_dates_cannot_confirm_zero(self):
        for line in ("", "unknown", "security|invalid|", "security|bad|bad",
                     "security|" + formatdate(NOW+1, usegmt=True) + "|"):
            lines = output().splitlines()
            lines[2] = line
            result = updates._parse("\n".join(lines), NOW)
            self.assertEqual(result["package_lists_status"], "unknown")
            self.assertIsNone(result["available"])

    def test_expiry_rechecked_without_guest_call(self):
        text = output().replace("|\nListing", "|" + formatdate(NOW+10, usegmt=True) + "\nListing")
        check = updates._parse(text, NOW)
        self.assertEqual(check["package_lists_status"], "fresh")
        row = dict(observed=NOW, session="session", update_check=check)
        with patch.object(updates.time, "time", return_value=NOW+10):
            expired = updates._aged(row, "session")
        self.assertEqual(expired["package_lists_status"], "expired")
        self.assertIsNone(expired["available"])
        self.assertEqual(check["package_lists_status"], "fresh")

    def test_expired_security_metadata_keeps_positive_evidence(self):
        text = output(rows=ROW).replace("|\nListing", "|" + formatdate(NOW-1, usegmt=True) + "\nListing")
        data = updates._parse(text, NOW)
        self.assertEqual(data["package_lists_status"], "expired")
        self.assertTrue(data["available"])
        self.assertEqual(data["security_count"], 1)

    def test_ubuntu_space_padded_hour(self):
        self.assertEqual(updates._release_time(" Tue, 15 Dec 2026  3:43:53 UTC"),
                         updates._release_time("Tue, 15 Dec 2026 03:43:53 GMT"))

    def test_oldest_mirror_wins(self):
        extra = "updates|" + formatdate(NOW-259200, usegmt=True) + "|\n"
        data = updates._parse(output().replace("Listing", extra+"Listing"), NOW)
        self.assertEqual(data["package_lists_status"], "stale")

    def test_known_updates_survive_stale_lists(self):
        text = output(NOW-270000, ROW).replace("debian", '"ubuntu"')
        result = updates._parse(text, NOW)
        self.assertTrue(result["available"])
        self.assertEqual(result["security_count"], 1)
        self.assertEqual(result["packages"][0]["current"], "3.0.1-1")
        self.assertTrue(result["package_lists_stale"])
        self.assertEqual(result["os"], "ubuntu")

    def test_partial_or_unrecognized_output_is_never_clean(self):
        for text in (output()[:-4], output(rows="unexpected\n"), output(rows="<script>\n"),
                     output().replace("debian", "fedora"), output().replace("Listing...", ""),
                     output(rows=ROW.replace("libssl3", "<b>"))):
            with self.subTest(text=text), self.assertRaises(updates.Unavailable):
                updates._parse(text, NOW)


class CommandTests(unittest.TestCase):
    """Run the actual guest shell against a temporary OS release, indexes and APT fixture."""

    def simulate(self, release, ages):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "os-release").write_text(release)
            with (root / "targets").open("w") as targets:
                for i, age in enumerate([9999999, *ages]):
                    suite = ("noble", "noble-updates", "noble-security")[i]
                    prefix = f"mirror_dists_{suite}"
                    path = root / f"{prefix}_main_binary-amd64_Packages.lz4"
                    print(f"./{path.name}|{suite}|{suite}|Ubuntu", file=targets)
                    if age is None:
                        continue
                    path.write_bytes(b"fixture")
                    os.utime(path, (1, 1))
                    date = formatdate(NOW-age, usegmt=True).replace("GMT", "UTC")
                    suffix = "InRelease" if i != 2 else "Release"
                    (root / f"{prefix}_{suffix}").write_text(f"Date: {date}\nSHA256:\n")
            command = list(updates._COMMAND)
            command[-1] = r"""
fixture_targets() { echo 'W: Target configured multiple times' >&2; cat targets; }
apt() {
    [ "$*" = "-o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= -o APT::Cmd::Disable-Script-Warning=1 list --upgradable" ] || exit 90
    echo 'W: Target configured multiple times' >&2
    echo 'Listing...'
}
""" + command[-1].replace("apt-get", "fixture_targets").replace("/etc/os-release", "./os-release").replace("/var/lib/apt/lists/", "./")
            return subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=6)

    def test_simulated_ubuntu_uses_oldest_index(self):
        run = self.simulate('NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\n', [20, 297000])
        self.assertEqual(run.returncode, 0)
        data = updates._parse(run.stdout, NOW)
        self.assertEqual(data["package_lists_age_seconds"], 297000)
        self.assertIsNone(data["available"])

    def test_old_base_and_unchanged_files_do_not_mask_fresh_releases(self):
        run = self.simulate("ID=ubuntu\n", [60, 30])
        data = updates._parse(run.stdout, NOW)
        self.assertEqual(data["package_lists_age_seconds"], 60)
        self.assertIs(data["available"], False)

    def test_missing_component_is_unknown(self):
        run = self.simulate("ID=ubuntu\n", [30, None])
        self.assertIsNone(updates._parse(run.stdout, NOW)["available"])

    def test_simulated_empty_indexes_are_unknown(self):
        run = self.simulate('ID="ubuntu"\n', [])
        self.assertEqual(run.returncode, 0)
        self.assertIsNone(updates._parse(run.stdout, NOW)["available"])

    def test_simulated_derivative_is_not_debian(self):
        run = self.simulate("ID=linuxmint\nID_LIKE=ubuntu\n", [60])
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn("Listing...", run.stdout)


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.osinfo = self.enterContext(patch.object(updates, "bounded_run", return_value='{"id":"debian"}'))
        self.enterContext(patch.object(updates, "_attempts", {}))
        self.enterContext(patch.object(registry, "vm_update_entries", return_value={}))
        self.instance = self.enterContext(patch.object(vm_journal, "_instance", return_value=INSTANCE))
        self.run = self.enterContext(patch.object(vm_journal, "bounded_run", return_value=response()))

    def test_context_is_local_and_no_retargeting(self):
        self.assertEqual(updates._instance(300), INSTANCE)
        with self.assertRaises(updates.Unavailable):
            updates.refresh(300, "b" * 64)
        self.instance.side_effect = updates.Unavailable
        with self.assertRaises(updates.Unavailable):
            updates.refresh(300, INSTANCE)
        self.run.assert_not_called()

    def test_check_is_bounded_and_read_only(self):
        self.assertEqual(updates.refresh(300, INSTANCE)["vmid"], 300)
        args = self.run.call_args.args[0]
        self.assertEqual(args[:7], ["/usr/sbin/qm", "guest", "exec", "300", "--timeout", "8", "--"])
        self.assertEqual(tuple(args[7:]), updates._COMMAND)
        self.assertEqual(args[7:11], ["/usr/bin/timeout", "-k", "1", "6"])
        self.assertEqual(self.run.call_args.kwargs["max_seconds"], 10)
        self.assertNotIn("apt update", args[-1])
        self.assertIn("indextargets --format", args[-1])
        self.assertNotIn("apt-get update", args[-1])
        self.assertIn("list --upgradable", args[-1])
        self.assertEqual(self.instance.call_count, 4)

    def test_replaced_during_check(self):
        self.instance.side_effect = [INSTANCE, INSTANCE, INSTANCE, "b" * 64]
        with self.assertRaises(updates.Unavailable):
            updates.refresh(300, INSTANCE)

    def test_unfinished_qm_job_is_not_an_empty_package_list(self):
        self.run.return_value = json.dumps({"pid": 1987})
        with self.assertRaises(updates.Unavailable):
            updates.refresh(300, INSTANCE)
        self.run.assert_called_once()

    def test_reject_incomplete_agent_responses(self):
        for bad in ({"out-truncated": 1}, {"exitcode": 1}, {"exited": 0}, {"err-data": "warning"}):
            updates._attempts.clear()
            self.run.return_value = response(**bad)
            with self.assertRaises(updates.Unavailable):
                updates.refresh(300, INSTANCE)
        updates._attempts.clear()
        self.run.side_effect = updates.ProbeError("timeout")
        with self.assertRaises(updates.Unavailable):
            updates.refresh(300, INSTANCE)


class RouteTests(unittest.TestCase):
    url = "/api/qemu/301/updates"

    @classmethod
    def setUpClass(cls):
        scope = functions(SCRIPTS / "flask_server.py", "api_vm_updates", "api_managed_installs_get", g=g, request=request, jsonify=jsonify)
        app = Flask(__name__)
        route = "/api/qemu/<int:vmid>/updates"
        app.add_url_rule(route, view_func=auth.require_admin_scope(scope["api_vm_updates"]),
                         methods=["GET", "PUT", "POST"])
        app.add_url_rule("/api/managed-installs", view_func=auth.require_auth(scope["api_managed_installs_get"]))
        cls.app = app

    def setUp(self):
        self.osinfo = self.enterContext(patch.object(updates, "bounded_run", return_value='{"id":"debian"}'))
        self.client = self.app.test_client()
        self.user = self.enterContext(patch.object(auth, "request_identity"))
        self.user.return_value = ("proxmox", auth._identity("example", "admin"), None)
        self.enterContext(patch("access_log.refused"))
        self.enterContext(patch.object(updates, "_attempts", {}))
        self.probe = self.enterContext(patch.object(vm_journal, "bounded_run", return_value=response()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(vm_journal.pve_mirror, PVE_DIR=str(self.root),
                                         QEMU_RUN_DIR=str(self.root), PROC_DIR=str(self.root)))
        self.path = self.root / "managed_installs.json"
        self.enterContext(patch.multiple(registry, _DB_DIR=str(self.root), _REGISTRY_PATH=str(self.path)))
        self.config = self.root / "local/qemu-server/301.conf"
        self.config.parent.mkdir(parents=True)
        self.config.write_text("ostype: l26\nagent: 1\nvmgenid: 11111111-2222-3333-4444-555555555555\n")
        self.pid = self.root / "301.pid"
        self.pid.write_text("73\n")
        self.stat = self.root / "73/stat"
        self.stat.parent.mkdir()
        self.stat.write_text("73 (kvm) S " + "0 " * 18 + "234\n")
        self.stat.with_name("cmdline").write_bytes(b"kvm\0-pidfile\0" + str(self.pid).encode() + b"\0")
        self.instance = self.client.get(self.url).json["instance"]
        self.assertTrue(self.instance)
        self.enable = {"enabled": True, "instance": self.instance}
        self.check = {"check": True, "instance": self.instance}

    def test_signed_in_admin_only(self):
        for method in ("GET", "POST", "PUT"):
            self.assertEqual(permissions.classify("/api/qemu/<int:vmid>/updates", method), "admin")
            for mode, name, profile in [("open", None, "admin"), ("proxmox", "x", "operator"),
                                        ("password", "x", "observer")]:
                self.user.return_value = (mode, auth._identity(name, profile), None)
                self.assertEqual(self.client.open(self.url, method=method, json=self.enable).status_code, 403)
        self.assertFalse(self.path.exists())
        self.probe.assert_not_called()

    def test_unsupported_os_never_reaches_a_shell(self):
        for family in ("haos", "fedora", "alpine", "arch", "freebsd", "mswindows"):
            with self.subTest(family=family):
                self.osinfo.return_value = json.dumps({"id": family})
                self.assertEqual(self.client.put(self.url, json=self.enable).status_code, 422)
                self.assertEqual(self.client.post(self.url, json=self.check).status_code, 422)
                updates._attempts.clear()
        self.assertEqual(self.osinfo.call_args.args[0],
                         ["/usr/sbin/qm", "guest", "cmd", "301", "get-osinfo"])
        self.probe.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_unavailable_or_malformed_osinfo(self):
        for data in ("{}", "[]", "bad", '{"id": []}', '{"id":"<b>"}'):
            self.osinfo.return_value = data
            self.assertEqual(self.client.put(self.url, json=self.enable).status_code, 409)
        self.osinfo.side_effect = updates.ProbeError("timeout")
        self.assertEqual(self.client.put(self.url, json=self.enable).status_code, 409)
        self.probe.assert_not_called()

    def test_mismatching_os_is_not_a_valid_observation(self):
        self.osinfo.return_value = '{"id":"ubuntu"}'
        self.assertEqual(self.client.post(self.url, json=self.check).status_code, 409)

    def test_ubuntu_through_admin_and_shared_api(self):
        self.osinfo.return_value = '{"id":"ubuntu"}'
        row = "libc6/jammy-updates,jammy-security 2.35-0ubuntu3.9 amd64 [upgradable from: 2.35-0ubuntu3.8]\n"
        text = output(rows=row).replace("debian", "ubuntu")
        self.probe.return_value = response(**{"out-data": text})
        self.assertEqual(self.client.put(self.url, json=self.enable).status_code, 200)
        result = self.client.post(self.url, json=self.check).json["update_check"]
        self.assertEqual(result["os"], "ubuntu")
        self.assertEqual(result["security_count"], 1)
        self.assertEqual(result["packages"][0]["name"], "libc6")
        self.osinfo.reset_mock()
        self.probe.reset_mock()
        summary = self.client.get("/api/managed-installs").json["vm_updates"]["301"]
        self.assertEqual(summary["count"], 1)
        self.assertEqual(summary["last_check"], result["checked_at"])
        self.assertFalse({"identity", "generation", "instance", "session", "packages"} & summary.keys())
        self.user.return_value = ("proxmox", auth._identity("example", "observer"), None)
        observer = self.client.get("/api/managed-installs")
        self.assertEqual(observer.status_code, 200)
        self.assertNotIn("vm_updates", observer.json)
        self.osinfo.assert_not_called()
        self.probe.assert_not_called()

    def test_disable_during_os_query_cancels_scheduled_shell(self):
        self.client.put(self.url, json=self.enable)
        def revoke(*args, **kwargs):
            updates.disable(301)
            return '{"id":"debian"}'
        self.osinfo.side_effect = revoke
        updates.refresh_selected(registry.vm_update_entries())
        self.probe.assert_not_called()
        self.assertFalse(registry.vm_update_entries())

    def test_invalid_cached_result_does_not_break_shared_endpoint(self):
        self.client.put(self.url, json=self.enable)
        self.client.post(self.url, json=self.check)
        record = json.loads(self.path.read_text())
        record["vm_updates"]["301"]["update_check"] = {"available": False}
        self.path.write_text(json.dumps(record))
        self.assertEqual(self.client.get("/api/managed-installs").json["vm_updates"], {"301": None})

    def test_instance_change_during_osinfo_prevents_shell(self):
        def replace(*args, **kwargs):
            self.stat.write_text(self.stat.read_text().replace("234", "235"))
            return '{"id":"debian"}'
        self.osinfo.side_effect = replace
        self.assertEqual(self.client.post(self.url, json=self.check).status_code, 409)
        self.probe.assert_not_called()

    def test_strict_selection(self):
        for bad in ({}, {"enabled": True}, {"enabled": 1, "instance": self.instance},
                    dict(self.enable, command="custom")):
            self.assertEqual(self.client.put(self.url, json=bad).status_code, 400)
        for bad in (None, {}, dict(self.check, check=1), dict(self.check, command="custom")):
            self.assertEqual(self.client.post(self.url, json=bad).status_code, 400)
        self.assertEqual(self.client.get(self.url + "?check=1").status_code, 400)
        self.assertEqual(self.client.put(self.url, json=dict(self.enable, instance=INSTANCE)).status_code, 409)
        self.probe.assert_not_called()

    def test_scheduled_vm_notification_uses_only_enrolled_results(self):
        from queue import Queue
        import notification_events as events
        from notification_manager import notification_manager
        from notification_templates import TEMPLATES, render_template

        queue = Queue()
        collector = events.PollingCollector(queue)
        service = self.enterContext(patch.object(notification_manager, "get_status", return_value={"enabled": True}))
        enabled = self.enterContext(patch.object(notification_manager, "is_event_enabled", return_value=True))
        self.enterContext(patch.object(events, "_hostname", return_value="fixture"))
        self.enterContext(patch.object(updates, "_last_start", 0))
        self.enterContext(patch("lxc_update_schedule.vm_due", return_value=True))
        self.enterContext(patch("lxc_update_schedule.mark_vm_started"))
        self.assertFalse(TEMPLATES["vm_updates_available"]["default_enabled"])

        def sweep():
            updates._attempts.clear()
            worker = updates.start_if_due(NOW, collector._notify_vm_updates)
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive())

        self.probe.return_value = response(**{"out-data": output(rows=ROW)})
        self.assertEqual(self.client.post(self.url, json=self.check).status_code, 200)
        sweep()
        service.assert_not_called()
        enabled.assert_not_called()
        self.client.put(self.url, json=self.enable)
        sweep()
        enabled.assert_called_once_with("vm_updates_available")
        event = queue.get_nowait()
        self.assertEqual(event.event_type, "vm_updates_available")
        self.assertEqual(event.data["security_count"], 1)
        self.assertEqual(event.data["total_packages"], 1)
        self.assertIn("VM 301", event.data["vm_list"])
        self.assertNotIn("libssl", json.dumps(event.data))
        with patch("notification_templates._get_hostname", return_value="fixture"):
            message = render_template(event.event_type, event.data, language="de")
        self.assertIn("VM 301", message["body"])
        self.assertIn("Paketupdates", message["title"])
        sweep()
        self.assertTrue(queue.empty())
        self.probe.return_value = response(**{"out-data": output(rows=ROW.replace("3.0.2", "3.0.3"))})
        sweep()
        self.assertNotEqual(queue.get_nowait().entity_id, event.entity_id)
        self.pid.unlink()
        sweep()
        self.assertTrue(queue.empty())

    def test_vm_notifications_recheck_consent_and_do_not_repeat_after_unknown(self):
        from queue import Queue
        import notification_events as events
        from notification_manager import notification_manager

        queue = Queue()
        collector = events.PollingCollector(queue)
        service = self.enterContext(patch.object(notification_manager, "get_status", return_value={"enabled": True}))
        enabled = self.enterContext(patch.object(notification_manager, "is_event_enabled", return_value=False))
        self.enterContext(patch.object(events, "_hostname", return_value="fixture"))
        self.enterContext(patch.object(updates.time, "time", return_value=NOW))
        self.client.put(self.url, json=self.enable)

        def read(rows, age):
            updates._attempts.clear()
            self.probe.return_value = response(**{"out-data": output(NOW - age, rows)})
            return updates.refresh_selected(registry.vm_update_entries())

        selected = read(ROW, 270000)
        collector._notify_vm_updates(selected)
        self.assertTrue(queue.empty())
        enabled.return_value = True
        service.return_value = {"enabled": False}
        collector._notify_vm_updates(selected)
        self.assertTrue(queue.empty())
        service.return_value = {"enabled": True}
        collector._notify_vm_updates(selected)
        self.assertEqual(queue.get_nowait().data["stale_count"], 1)
        collector._notify_vm_updates(read("", 270000))
        collector._notify_vm_updates(read(ROW, 30))
        self.assertTrue(queue.empty())
        collector._notify_vm_updates(read("", 30))
        collector._notify_vm_updates(read(ROW, 30))
        self.assertEqual(queue.get_nowait().data["count"], 1)
        self.client.put(self.url, json={"enabled": False})
        self.client.put(self.url, json=self.enable)
        replacement = read(ROW, 30)
        collector._notify_vm_updates(selected)
        self.assertTrue(queue.empty())
        collector._notify_vm_updates(replacement)
        self.assertEqual(queue.qsize(), 1)

    def test_manual_check_during_sweep_cannot_supply_a_notification(self):
        from queue import Queue
        import notification_events as events
        from notification_manager import notification_manager

        queue = Queue()
        collector = events.PollingCollector(queue)
        self.enterContext(patch.object(updates.time, "time", return_value=NOW))
        self.enterContext(patch.object(notification_manager, "get_status", return_value={"enabled": True}))
        self.enterContext(patch.object(notification_manager, "is_event_enabled", return_value=True))
        self.client.put(self.url, json=self.enable)
        completed = updates.refresh_selected(registry.vm_update_entries())
        self.assertEqual(self.client.get(self.url).json["update_check"]["count"], 0)

        # Other VMs are still running when the first VM's cooldown ends.
        updates._attempts[301] -= 65
        self.probe.return_value = response(**{"out-data": output(rows=ROW)})
        self.assertEqual(self.client.post(self.url, json=self.check).json["update_check"]["count"], 1)
        collector._notify_vm_updates(completed)
        self.assertTrue(queue.empty())

        updates._attempts[301] -= 65
        collector._notify_vm_updates(updates.refresh_selected(registry.vm_update_entries()))
        self.assertEqual(queue.qsize(), 1)

    def test_vm_batch_omits_guest_output_and_limits_details(self):
        from queue import Queue
        import notification_events as events
        from notification_manager import notification_manager

        queue = Queue()
        collector = events.PollingCollector(queue)
        selected = {str(i): f"opt-in-{i}" for i in range(300, 330)}
        records = {key: {"generation": value, "scheduled": True} for key, value in selected.items()}
        result = updates._parse(output(rows=ROW), NOW)
        with patch.object(notification_manager, "get_status", return_value={"enabled": True}), \
                patch.object(notification_manager, "is_event_enabled", return_value=True), \
                patch.object(events, "_hostname", return_value="fixture"), \
                patch.object(registry, "vm_update_entries", return_value=records), \
                patch.object(updates, "status", return_value={"update_check": result}):
            collector._notify_vm_updates(selected)
            collector._notify_vm_updates(dict(reversed(list(selected.items()))))
        self.assertEqual(queue.qsize(), 1)
        data = queue.get_nowait().data
        self.assertEqual((data["count"], data["total_packages"], data["security_count"]), (30, 30, 30))
        self.assertEqual(data["vm_list"].count("VM "), 25)
        self.assertTrue(data["vm_list"].endswith("… +5"))
        self.assertNotIn("libssl", json.dumps(data))

    def test_registry_and_scheduled_check(self):
        initial = {"items": [{"id": "lxc:301", "type": "lxc", "removed_at": "old"}], "version": 1}
        self.path.write_text(json.dumps(initial))
        self.assertFalse(self.client.get(self.url).json["enabled"])
        self.assertTrue(self.client.put(self.url, json=self.enable).json["enabled"])
        self.probe.assert_not_called()
        self.assertIn("301", json.loads(self.path.read_text())["vm_updates"])
        with patch.object(updates, "_last_start", 0), \
                patch("lxc_update_schedule.vm_due", return_value=True), \
                patch("lxc_update_schedule.mark_vm_started"):
            worker = updates.start_if_due(NOW)
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive())
        self.probe.assert_called_once()
        self.assertEqual(registry.get_registry()["items"], initial["items"])
        state = self.app.test_client().get(self.url)
        self.assertEqual(state.headers["Cache-Control"], "no-store")
        self.assertEqual(state.json["update_check"]["os"], "debian")
        self.assertEqual(self.client.post(self.url, json=self.check).status_code, 429)
        self.assertTrue(self.client.put(self.url, json=self.enable).json["update_check"])
        self.pid.unlink()
        self.assertTrue(self.client.get(self.url).json["enabled"])
        self.assertIsNone(self.client.get(self.url).json["update_check"])
        updates.refresh_selected(registry.vm_update_entries())
        self.probe.assert_called_once()
        self.assertFalse(self.client.put(self.url, json={"enabled": False}).json["enabled"])
        self.assertFalse(registry.vm_update_entries())

    def test_detection_and_lxc_purge_keep_vm_settings(self):
        self.client.put(self.url, json=self.enable)
        before = registry.vm_update_entries()
        with patch.object(registry, "_DETECTORS", []):
            registry.detect_and_register()
        registry._purge_lxc_entries_from_registry()
        self.assertEqual(registry.vm_update_entries(), before)
        self.probe.assert_not_called()

    def test_unidentifiable_vm_cannot_enrol(self):
        self.config.write_text("ostype: l26\nagent: 1\n")
        instance = self.client.get(self.url).json["instance"]
        reply = self.client.put(self.url, json={"enabled": True, "instance": instance})
        self.assertEqual(reply.status_code, 409)
        self.assertFalse(self.path.exists())
        self.probe.assert_not_called()

    def test_queued_sweep_cannot_read_after_opt_out(self):
        self.client.put(self.url, json=self.enable)
        queued = registry.vm_update_entries()
        self.client.put(self.url, json={"enabled": False})
        updates.refresh_selected(queued)
        self.probe.assert_not_called()

    def test_independent_guests_and_ubuntu_result(self):
        self.client.put(self.url, json=self.enable)
        other = self.config.with_name("302.conf")
        other.write_text(self.config.read_text().replace("11111111", "22222222"))
        (self.root / "302.pid").write_text("74")
        (self.root / "74").mkdir()
        (self.root / "74/stat").write_text(self.stat.read_text().replace("73", "74"))
        (self.root / "74/cmdline").write_bytes(
            b"kvm\0-pidfile\0" + str(self.root / "302.pid").encode() + b"\0")
        target = self.url.replace("301", "302")
        self.assertFalse(self.client.get(target).json["enabled"])
        self.assertEqual(self.client.put(target, json=self.enable).status_code, 409)
        instance = self.client.get(target).json["instance"]
        self.assertTrue(self.client.put(target, json=dict(self.enable, instance=instance)).json["enabled"])
        # Dispatch by VM ID because concurrent probes can finish in either order.
        def probe(argv, *args, **kwargs):
            if argv[3] == "301":
                raise updates.ProbeError("timeout")
            return response(**{"out-data": output(rows=ROW).replace("debian", "ubuntu")})

        self.osinfo.side_effect = lambda argv, *a, **k: json.dumps(
            {"id": "debian" if argv[3] == "301" else "ubuntu"})
        self.probe.side_effect = probe
        updates.refresh_selected(registry.vm_update_entries())
        self.assertIsNone(self.client.get(self.url).json["update_check"])
        self.assertEqual(self.client.get(target).json["update_check"]["os"], "ubuntu")
        self.client.put(self.url, json={"enabled": False})
        self.assertEqual(list(registry.vm_update_entries()), ["302"])

    def test_failed_write_does_not_claim_success(self):
        with patch.object(registry, "_write_registry", return_value=False):
            self.assertEqual(self.client.put(self.url, json=self.enable).status_code, 503)
        self.assertFalse(self.client.get(self.url).json["enabled"])

    def test_no_consent_transfer(self):
        self.client.put(self.url, json=self.enable)
        self.stat.write_text(self.stat.read_text().replace("234", "235"))
        self.assertTrue(self.client.get(self.url).json["enabled"])
        self.config.write_text(self.config.read_text().replace("11111111", "22222222"))
        self.assertFalse(self.client.get(self.url).json["enabled"])
        updates.refresh_selected(registry.vm_update_entries())
        self.probe.assert_not_called()

    def test_snapshot_rollback_keeps_consent(self):
        uuid = "smbios1: uuid=aaaaaaaa-2222-3333-4444-555555555555\n"
        self.config.write_text(self.config.read_text() + uuid)
        self.enable["instance"] = self.client.get(self.url).json["instance"]
        self.client.put(self.url, json=self.enable)
        self.config.write_text(self.config.read_text().replace("11111111", "22222222"))
        self.assertTrue(self.client.get(self.url).json["enabled"])
        self.config.write_text(self.config.read_text().replace("aaaaaaaa", "bbbbbbbb"))
        self.assertFalse(self.client.get(self.url).json["enabled"])

    def test_snapshot_or_notes_keep_the_saved_result(self):
        self.client.put(self.url, json=self.enable)
        self.client.post(self.url, json=self.check)
        self.config.write_text("#notes\n" + self.config.read_text() + "parent: daily\n[daily]\nagent: 1\n")
        state = self.client.get(self.url).json
        self.assertNotEqual(state["instance"], self.instance)
        self.assertIsNotNone(state["update_check"])
        self.stat.write_text(self.stat.read_text().replace("234", "235"))
        self.assertIsNone(self.client.get(self.url).json["update_check"])

    def test_destroyed_vm_is_forgotten_without_waiting_for_the_registry(self):
        self.client.put(self.url, json=self.enable)
        with registry._lock:
            worker = updates.forget(301)
            self.assertTrue(worker.is_alive())
        worker.join(5)
        self.assertEqual(registry.vm_update_entries(), {})

    def test_result_outlives_the_daily_interval(self):
        self.client.put(self.url, json=self.enable)
        self.client.post(self.url, json=self.check)
        row = registry.vm_update_entries()["301"]
        for hours, kept in ((25, True), (48, False)):
            with patch.object(updates.time, "time", return_value=row["observed"] + hours * 3600):
                self.assertEqual(updates._aged(row, row["session"]) is not None, kept)

    def test_disable_while_waiting_does_not_restore_result(self):
        self.client.put(self.url, json=self.enable)
        def revoke(*args, **kwargs):
            updates.disable(301)
            updates.enable(301, self.instance)
            return response()
        self.probe.side_effect = revoke
        self.assertEqual(self.client.post(self.url, json=self.check).status_code, 200)
        self.assertIsNone(self.client.get(self.url).json["update_check"])

    def test_one_shot_does_not_enrol(self):
        self.assertEqual(self.client.post(self.url, json=self.check).status_code, 200)
        self.assertFalse(self.path.exists())

    def test_schedule_limits_concurrent_reads(self):
        # Hold each pair together so the test cannot pass with serial reads.
        barrier = Barrier(2)
        lock = Lock()
        active = peak = 0

        def read(entry):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
            barrier.wait(timeout=3)
            with lock:
                active -= 1

        with patch.object(updates, "_refresh_one", side_effect=read) as worker:
            updates.refresh_selected({str(i): {} for i in range(300, 312)})
        self.assertEqual(worker.call_count, 12)
        self.assertEqual(peak, 2)

    def test_cached_result_without_expiry_field_is_not_fresh(self):
        self.client.put(self.url, json=self.enable)
        self.client.post(self.url, json=self.check)
        record = json.loads(self.path.read_text())
        del record["vm_updates"]["301"]["update_check"]["package_lists_valid_until"]
        self.path.write_text(json.dumps(record))
        self.assertIsNone(self.client.get(self.url).json["update_check"])

    def test_generic_manual_refresh_does_not_run_vm_checks(self):
        self.client.put(self.url, json=self.enable)
        self.osinfo.reset_mock()
        with patch("vm_os_cache.request_refresh"):
            registry.check_for_updates(force=True)
            registry.check_for_updates(force_package_cache=True)
        self.osinfo.assert_not_called()
        self.probe.assert_not_called()

    def test_sweeps_cannot_overwrite_invalid_registry(self):
        with patch("vm_os_cache.request_refresh"), patch.object(registry, "_DETECTORS", []):
            for raw in ("{bad", '[]', '{"items":[null]}', '{"items":[],"vm_updates":[]}'):
                self.path.write_text(raw)
                with self.subTest(raw=raw), self.assertRaises(OSError):
                    registry.check_for_updates()
                self.assertEqual(self.path.read_text(), raw)

    def test_detection_sets_a_damaged_registry_aside_and_goes_on(self):
        backup = self.path.with_name(self.path.name + ".corrupt")
        kept = {"identity": "a", "generation": "b"}
        item = {"id": "lxc:100", "type": "lxc", "removed_at": "2026-01-01T00:00:00Z"}
        with patch.object(registry, "_DETECTORS", []):
            for raw in ("{bad", "", "[]", '{"items":[null]}'):
                with self.subTest(raw=raw):
                    self.path.write_text(raw)
                    self.assertEqual(registry.detect_and_register()["items"], [])
                    self.assertEqual(backup.read_text(), raw)
                    self.assertEqual(registry.vm_update_entries(), {})
            raw = json.dumps({"items": [item], "vm_updates": {"301": kept, "302": {}}})
            self.path.write_text(raw)
            registry.detect_and_register()
            self.assertEqual(json.loads(self.path.read_text())["items"], [item])
            self.assertEqual(registry.vm_update_entries(), {"301": kept})
            self.assertEqual(backup.read_text(), raw)
            for items in ([None, item], None):
                with self.subTest(items=items):
                    self.path.write_text(json.dumps({"items": items, "vm_updates": {"301": kept}}))
                    registry.detect_and_register()
                    self.assertEqual(json.loads(self.path.read_text())["items"], [item] if items else [])
                    self.assertEqual(registry.vm_update_entries(), {"301": kept})

    def test_a_failed_rebuild_leaves_the_damaged_registry_for_the_next_detection(self):
        kept = {"identity": "a", "generation": "b"}
        raw = json.dumps({"items": [], "vm_updates": {"301": kept, "302": {}}})
        self.path.write_text(raw)
        with patch.object(registry, "_DETECTORS", []):
            with patch.object(registry, "_write_registry", return_value=False):
                registry.detect_and_register()
            self.assertEqual(self.path.read_text(), raw)
            registry.detect_and_register()
        self.assertEqual(registry.vm_update_entries(), {"301": kept})

    def test_detection_never_replaces_a_registry_it_cannot_read(self):
        self.path.write_text('{"items":[]}')
        with patch.object(registry, "_DETECTORS", []), patch("builtins.open", side_effect=PermissionError), \
                patch.object(registry.os, "replace") as replace, self.assertRaises(OSError):
            registry.detect_and_register()
        replace.assert_not_called()

    def test_revalidate_instance_after_waiting_for_registry(self):
        self.client.put(self.url, json=self.enable)
        original = updates._selection
        calls = 0

        def change_instance(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.stat.write_text(self.stat.read_text().replace("234", "235"))
            return original(*args)

        with patch.object(updates, "_selection", side_effect=change_instance):
            updates.refresh_selected(registry.vm_update_entries())
        self.assertEqual(calls, 2)
        self.probe.assert_not_called()

    def test_waiting_to_store_an_observation_does_not_extend_freshness(self):
        self.client.put(self.url, json=self.enable)
        self.probe.return_value = response(**{"out-data": output(NOW - 259190)})
        original = registry.change_vm_update

        def delayed_store(*args):
            with patch.object(updates.time, "time", return_value=NOW + 20):
                original(*args)

        with patch.object(updates.time, "time", return_value=NOW), \
                patch.object(registry, "change_vm_update", side_effect=delayed_store):
            updates.refresh(301, self.instance)
        with patch.object(updates.time, "time", return_value=NOW + 20):
            result = updates.status(301)["update_check"]
        self.assertEqual(result["package_lists_age_seconds"], 259210)
        self.assertIsNone(result["available"])

    def test_collector_returns_during_read_and_skips_overlapping_sweep(self):
        self.client.put(self.url, json=self.enable)
        started, release = Event(), Event()

        def wait_for_guest(entries):
            started.set()
            release.wait(3)

        with patch.object(updates, "_last_start", 0), \
                patch("lxc_update_schedule.vm_due", return_value=True), \
                patch("lxc_update_schedule.mark_vm_started") as mark, \
                patch.object(updates, "refresh_selected", side_effect=wait_for_guest):
            worker = updates.start_if_due(NOW)
            try:
                self.assertTrue(started.wait(2))
                self.assertTrue(worker.is_alive())
                self.assertIsNone(updates.start_if_due(NOW + 1))
            finally:
                release.set()
                worker.join(timeout=3)
            mark.assert_called_once_with(NOW)

    def test_backup_lock_skips_enrolled_vm(self):
        self.client.put(self.url, json=self.enable)
        self.config.write_text(self.config.read_text() + "lock: backup\n")
        updates.refresh_selected(registry.vm_update_entries())
        self.probe.assert_not_called()
        self.assertIsNone(self.client.get(self.url).json["update_check"])

    def test_missing_registry_is_empty_but_invalid_registry_is_unavailable(self):
        self.assertIs(self.client.get(self.url).json["enabled"], False)
        self.assertFalse(self.path.exists())
        for data in ("{bad", '{"items":[],"vm_updates":[]}', '{"items":[],"vm_updates":{"301":null}}'):
            with self.subTest(data=data):
                self.path.write_text(data)
                self.assertEqual(self.client.get(self.url).status_code, 503)
                self.assertEqual(self.client.get("/api/managed-installs").status_code, 503)
                self.assertEqual(self.client.post(self.url, json=self.check).status_code, 503)
                self.assertEqual(self.path.read_text(), data)
        self.probe.assert_not_called()

    def test_corrupt_registry_preserved(self):
        self.path.write_text("{bad")
        self.assertEqual(self.client.put(self.url, json=self.enable).status_code, 503)
        self.assertEqual(self.path.read_text(), "{bad")

    def test_stale_data_and_failed_checks(self):
        self.client.put(self.url, json=self.enable)
        self.probe.return_value = response(**{"out-data": output(NOW - 259000)})
        with patch.object(updates.time, "time", return_value=NOW):
            self.client.post(self.url, json=self.check)
            self.assertIs(self.client.get(self.url).json["update_check"]["available"], False)
        with patch.object(updates.time, "time", return_value=NOW + 300):
            result = self.client.get(self.url).json["update_check"]
            self.assertTrue(result["package_lists_stale"])
            self.assertIsNone(result["available"])
        updates._attempts.clear()
        self.probe.side_effect = updates.ProbeError("timeout")
        self.assertEqual(self.client.post(self.url, json=self.check).status_code, 409)
        self.assertIsNone(self.client.get(self.url).json["update_check"])


if __name__ == "__main__":
    unittest.main()
