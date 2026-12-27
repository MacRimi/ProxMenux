"""Background probes of guests avoid starting a Perl client per guest: commands
inside a container go through lxc-attach, `pvesm status` is shared between
containers, and the backups of every guest come from one read per storage."""

import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from flask import Flask, jsonify, request

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import guest_exec  # noqa: E402
from guest_backup_archives import BUILTIN_BACKUP_TYPES  # noqa: E402
import lxc_mount_points  # noqa: E402


def completed(stdout, returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


class GuestExecTests(unittest.TestCase):
    def test_a_command_runs_through_lxc_attach_as_pct_exec_does(self):
        argv = guest_exec.command(101, ["cat", "/etc/os-release"])
        self.assertEqual(argv, ["/usr/bin/env", "-u", "SSL_CERT_FILE", "-u", "SSL_CERT_DIR",
                                "PATH=/sbin:/bin:/usr/sbin:/usr/bin", "/usr/bin/lxc-attach", "-n", "101",
                                "--keep-env", "--", "cat", "/etc/os-release"])
        self.assertTrue(guest_exec.is_command(argv))
        self.assertFalse(guest_exec.is_command(["pct", "status", "101"]))

    def test_status_reads_state_and_init_pid_from_lxc_info(self):
        with patch.object(guest_exec.subprocess, "run", return_value=completed("State:          RUNNING\nPID:            4242\n")) as run:
            self.assertEqual(guest_exec.status(101), (True, "4242"))
        self.assertEqual(run.call_args.args[0], ["/usr/bin/lxc-info", "-n", "101", "-s", "-p"])
        with patch.object(guest_exec.subprocess, "run", return_value=completed("State:          STOPPED\n")):
            self.assertEqual(guest_exec.status(101), (False, ""))
        with patch.object(guest_exec.subprocess, "run", side_effect=subprocess.TimeoutExpired("lxc-info", 5)):
            self.assertEqual(guest_exec.status(101), (False, ""))

    def test_no_background_probe_starts_pct_exec(self):
        for name in ("lxc_apps.py", "managed_installs.py", "native_app_discovery.py",
                     "docker_app_discovery.py", "lxc_mount_points.py"):
            text = (SCRIPTS / name).read_text(encoding="utf-8")
            for spelling in ('"pct", "exec"', "'pct', 'exec'", '_PCT_BIN, "exec"', '_PCT, "exec"'):
                self.assertNotIn(spelling, text, name)


class SharedStorageStatusTests(unittest.TestCase):
    def setUp(self):
        lxc_mount_points._storages_cache.update(at=0.0, value=None)
        self.addCleanup(lxc_mount_points._storages_cache.update, at=0.0, value=None)

    def test_pvesm_status_is_read_once_for_every_container_within_a_minute(self):
        output = "Name Type Status Total Used Available %\nlocal dir active 100 40 60 40.00%\n"
        with patch.object(lxc_mount_points.subprocess, "run", return_value=completed(output)) as run:
            first = lxc_mount_points._list_pve_storages()
            second = lxc_mount_points._list_pve_storages()
        self.assertEqual(first, second)
        self.assertEqual(first["local"]["total_kib"], 100)
        self.assertEqual(run.call_count, 1)

    def test_a_failed_read_is_not_kept(self):
        with patch.object(lxc_mount_points.subprocess, "run", return_value=completed("", 1)) as run:
            lxc_mount_points._list_pve_storages()
            lxc_mount_points._list_pve_storages()
        self.assertEqual(run.call_count, 2)


def backup_functions(run):
    names = ("_backup_entry", "_scan_backup_storages", "_guest_backups_payload", "_BackupScan",
             "_vm_cache_get", "_vm_cache_put", "_vm_cache_invalidate", "get_cached_pvesh_storage_list",
             "_vm_modal_prewarmer_pass", "api_vm_backups", "api_vms_modal_cache_all",
             "_begin_backup_read", "_finish_backup_read")
    nodes = [node for node in ast.parse((SCRIPTS / "flask_server.py").read_text(encoding="utf-8")).body
             if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    namespace = {"subprocess": SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired), "json": json,
                 "datetime": datetime, "format_bytes": lambda size: f"{size} B",
                 "BUILTIN_BACKUP_TYPES": BUILTIN_BACKUP_TYPES,
                 "get_proxmox_node_name": lambda: "pve",
                 "pve_mirror": SimpleNamespace(storage_list=lambda: [
                     {"storage": "local", "content": "iso,backup"},
                     {"storage": "pbs", "type": "pbs", "content": ""},
                     {"storage": "data", "content": "images"}]),
                 "app": Flask(__name__), "request": request, "jsonify": jsonify, "require_auth": lambda f: f,
                 "time": time, "sys": sys, "re": re, "_vm_modal_cache_lock": threading.Lock(),
                 "_pvesh_cache": {"storage_list": None, "storage_list_time": 0}, "_PVESH_STORAGE_LIST_TTL": 30,
                 "_vm_backups_cache": {}, "_VM_BACKUPS_TTL": 3600, "_detect_vm_type_local": lambda vmid: "qemu",
                 "_vm_details_cache": {}, "_VM_DETAILS_TTL": 60, "get_vm_config": lambda vmid: None,
                 "_vm_conf_cache_get": lambda *_: None, "_guest_details_for_reader": lambda details: details,
                 "get_cached_pvesh_cluster_resources_vm": lambda: [{"vmid": i, "type": "qemu"} for i in range(100, 110)]}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "flask_server.py", "exec"), namespace)
    return namespace


class BackupScanTests(unittest.TestCase):
    def test_every_guest_comes_from_one_read_of_each_backup_storage(self):
        calls = []
        listings = {
            "local": [{"content": "backup", "vmid": 100, "volid": "local:backup/vzdump-lxc-100-a.tar.zst",
                       "size": 10, "ctime": 1}],
            "pbs": [{"content": "backup", "vmid": 100, "volid": "pbs:backup/ct/100/b", "subtype": "lxc",
                     "size": 20, "ctime": 2},
                    {"content": "backup", "vmid": 200, "volid": "pbs:backup/vm/200/c", "subtype": "qemu",
                     "size": 30, "ctime": 3}],
        }

        def run(command, **_kwargs):
            calls.append(command)
            return completed(json.dumps(listings[command[2].split("/")[4]]))

        functions = backup_functions(run)
        found = functions["_scan_backup_storages"]()
        self.assertEqual(sorted(found), [100, 200])
        self.assertEqual(len(calls), 2)
        self.assertTrue(all("--vmid" not in command and command[3:5] == ["--content", "backup"] for command in calls))
        payload = functions["_guest_backups_payload"](100, found, "lxc")
        self.assertEqual([item["storage"] for item in payload["backups"]], ["pbs", "local"])
        self.assertEqual(payload["backups"][1]["type"], "lxc")

    def test_archives_without_a_guest_keep_the_inventory_complete(self):
        listings = {
            "local": [{"content": "backup", "vmid": 100, "volid": "local:backup/vzdump-lxc-100-a.tar.zst",
                       "size": 10, "ctime": 1},
                      {"content": "backup", "volid": "local:backup/host-daily-20261227_000025.tar.zst",
                       "subtype": "unknown", "size": 5, "ctime": 4}],
            "pbs": [{"content": "backup", "volid": "pbs:backup/host/pve/2026-12-27T00:00:25Z",
                     "size": 5, "ctime": 4}],
        }
        found = backup_functions(lambda command, **_: completed(json.dumps(listings[command[2].split("/")[4]])))[
            "_scan_backup_storages"]()
        self.assertFalse(found.incomplete)
        self.assertEqual(sorted(found), [100])
        listings["local"].append({"content": "backup", "volid": "local:backup/vzdump-qemu-101-b.vma.zst",
                                  "size": 5, "ctime": 4})
        self.assertTrue(backup_functions(lambda command, **_: completed(json.dumps(listings[command[2].split("/")[4]])))[
            "_scan_backup_storages"]().incomplete)

    def test_host_archive_with_a_guest_number_does_not_prevent_caching(self):
        host = {"content": "backup", "volid": "local:backup/hostcfg-pve-100-20260905_000000.tar.zst",
                "vmid": 100, "subtype": "unknown", "size": 5, "ctime": 4}
        guest = {"content": "backup", "volid": "local:backup/vzdump-lxc-100-a.tar.zst",
                 "vmid": 100, "size": 10, "ctime": 1}
        for rows in ([host], [host, guest]):
            f = backup_functions(lambda *args, **kwargs: completed(json.dumps(rows)))
            f["pve_mirror"].storage_list = lambda: [{"storage": "local", "content": "backup", "type": "dir"}]
            for scope in (None, 100):
                with self.subTest(scope=scope, with_guest=guest in rows):
                    found = f["_scan_backup_storages"](scope)
                    payload = f["_guest_backups_payload"](100, found, "lxc")
                    self.assertNotIn("incomplete", payload)
                    self.assertEqual([row["volid"] for row in payload["backups"]],
                                     [guest["volid"]] if guest in rows else [])
                    marker, _ = f["_begin_backup_read"](100, "lxc", fresh=True)
                    f["_finish_backup_read"](100, "lxc", marker, payload)
                    self.assertEqual(f["_begin_backup_read"](100, "lxc")[1], payload)

    def test_unrecognised_guest_backups_still_warn(self):
        for plugin, name, subtype in (
            ("thirdparty", "custom-100.tar.zst", "unknown"),
            ("dir", "vzdump-lxc-100-bad.vma.zst", "unknown"),
            ("dir", "custom-100.tar.zst", "lxc"),
            ("dir", "vm/100/snapshot", "unknown"),
            ("dir", "other-101-archive.tar.zst", "unknown"),
            ("dir", "group/host-100-archive.tar.zst", "unknown"),
            ("dir", "", "unknown"),
        ):
            with self.subTest(plugin=plugin, name=name):
                row = {"content": "backup", "volid": "local:backup/" + name, "vmid": 100,
                       "subtype": subtype, "size": 10, "ctime": 1}
                f = backup_functions(lambda *args, **kwargs: completed(json.dumps([row])))
                f["pve_mirror"].storage_list = lambda: [{"storage": "local", "content": "backup", "type": plugin}]
                found = f["_scan_backup_storages"]()
                result = f["_guest_backups_payload"](100, found, "lxc")
                self.assertTrue(result.get("incomplete"))
                self.assertEqual(result["backups"], [])

    def test_only_pbs_reports_its_last_result_and_a_refresh_replaces_it(self):
        calls = []
        verification = {"state": "ok", "upid": "private"}

        def run(command, **_kwargs):
            calls.append(command)
            rows = [{"content": "backup", "vmid": 100, "subtype": "lxc", "verification": verification}]
            if "--vmid" not in command:
                rows.append({"content": "backup", "vmid": 200, "subtype": "qemu"})
            return completed(json.dumps(rows))

        scan = backup_functions(run)["_scan_backup_storages"]
        entries = scan()
        self.assertEqual(len(calls), 2)
        for vmid, expected in ((100, "ok"), (200, "unknown")):
            by_storage = {b["storage"]: b for b in entries[vmid]}
            self.assertNotIn("verification", by_storage["local"])
            self.assertEqual(by_storage["pbs"]["verification"], expected)
        self.assertNotIn("private", json.dumps(entries))
        for value in ({"state": "failed"}, {"state": "Failed"}, None, "ok", {}, {"state": "busy"}, {"state": []}):
            verification = value
            calls.clear()
            row = next(b for b in scan(100)[100] if b["storage"] == "pbs")
            self.assertEqual(len(calls), 2)
            self.assertEqual(row["verification"], "failed" if value in ({"state": "failed"}, {"state": "Failed"}) else "unknown")

    def test_one_guest_is_asked_by_its_id(self):
        calls = []

        def run(command, **_kwargs):
            calls.append(command)
            return completed("[]")

        backup_functions(run)["_scan_backup_storages"](105)
        self.assertTrue(all(command[5:7] == ["--vmid", "105"] for command in calls))


class BackupInventoryTests(unittest.TestCase):
    """Exercise the route and bulk cache without importing Monitor or querying the host."""
    def setUp(self):
        self.calls = []
        self.local = {"content": "backup", "vmid": 100, "ctime": 1, "volid": "local:backup/vzdump-qemu-100-a.vma.zst"}
        self.pbs = {"content": "backup", "vmid": "100", "ctime": 2, "volid": "pbs:backup/vm/100/b", "subtype": "qemu"}
        self.answers = {"local": [self.local], "pbs": [self.pbs]}
        self.functions = backup_functions(self.run_command)
        self.client = self.functions["app"].test_client()

    def run_command(self, command, **kwargs):
        storage = "inventory" if command[2] == "/storage" else command[2].split("/")[4]
        self.calls.append(storage)
        result = self.answers[storage]
        if isinstance(result, Exception):
            raise result
        if isinstance(result, subprocess.CompletedProcess):
            return result
        return completed(json.dumps(result))

    def fetch(self, fresh=False):
        response = self.client.get("/api/vms/100/backups" + ("?fresh=1" if fresh else ""))
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def bulk(self):
        return self.client.get("/api/vms/modal-cache-all").get_json()["guests"]

    def test_guest_names_from_another_storage_without_a_vmid_still_warn(self):
        for name in ("vzdump-qemu-100-b.vma.zst", "ct/100/snapshot"):
            with self.subTest(name=name):
                self.answers["local"] = [{"content": "backup", "volid": "elsewhere:backup/" + name}]
                result = self.fetch(fresh=True)
                self.assertTrue(result.get("incomplete"))
                self.assertEqual([row["storage"] for row in result["backups"]], ["pbs"])
                self.assertIsNone(self.bulk()[0]["backups"])

    def test_partial_refresh_drops_old_snapshot_and_a_normal_read_recovers(self):
        self.assertEqual(self.fetch()["total"], 2)
        self.assertEqual(self.bulk()[0]["backups"]["total"], 2)
        self.answers["pbs"] = subprocess.TimeoutExpired("private", 15)
        result = self.fetch(fresh=True)
        self.assertTrue(result.get("incomplete"))
        self.assertEqual([row["storage"] for row in result["backups"]], ["local"])
        self.assertEqual(result["total"], 1)
        self.assertIsNone(self.bulk()[0]["backups"])
        self.answers["pbs"] = [self.pbs]
        recovered = self.fetch()
        self.assertNotIn("incomplete", recovered)
        self.assertEqual([row["storage"] for row in recovered["backups"]], ["pbs", "local"])
        self.assertEqual(self.fetch(), recovered)
        self.assertEqual(len(self.calls), 6)

    def test_unavailable_storages_are_not_reported_as_a_successful_empty_read(self):
        for failure in (completed("", 1), completed("private"), {}, None, FileNotFoundError("private")):
            with self.subTest(failure=failure):
                self.answers = {"local": failure, "pbs": failure}
                self.assertEqual(self.fetch(), {"vmid": 100, "backups": [], "total": 0, "incomplete": True})
        self.answers = {"local": [], "pbs": []}
        self.assertEqual(self.fetch(), {"vmid": 100, "backups": [], "total": 0})

    def test_storage_inventory_failure_with_or_without_a_stale_list_is_retryable(self):
        self.functions["pve_mirror"].storage_list = lambda: None
        for old in (None, [{"storage": "local", "content": "backup"}]):
            self.functions["_pvesh_cache"].update(storage_list=old, storage_list_time=0)
            for failure in (completed("", 1), completed("bad"), {}, subprocess.TimeoutExpired("private", 10)):
                self.answers["inventory"] = failure
                self.assertTrue(self.fetch().get("incomplete"))
            # The other consumers retain their original best-effort fallback.
            self.assertEqual(self.functions["get_cached_pvesh_storage_list"](), old or [])
        self.answers["inventory"] = []
        self.assertEqual(self.fetch(), {"vmid": 100, "backups": [], "total": 0})
        self.assertEqual(set(self.calls), {"inventory"})

    def test_disabled_and_remote_storages_do_not_cause_a_warning(self):
        self.functions["pve_mirror"].storage_list = lambda: [
            {"storage": "local", "content": "backup", "disable": "0", "nodes": "pve2,pve"},
            {"storage": "remote", "type": "pbs", "nodes": "pve2,pve3"},
            {"storage": "off", "type": "pbs", "disable": 1},
            {"storage": "off2", "content": "backup", "disable": "1"}]
        result = self.fetch()
        self.assertNotIn("incomplete", result)
        self.assertEqual(result["total"], 1)
        self.assertEqual(self.calls, ["local"])

    def test_guest_disappearing_or_changing_type_during_scan_leaves_no_rows(self):
        for kind in (None, "lxc"):
            with self.subTest(after=kind):
                types = iter(("qemu", kind))
                self.functions["_detect_vm_type_local"] = lambda vmid: next(types)
                response = self.fetch(fresh=True)
                self.assertEqual(response, {"vmid": 100, "total": 0, "backups": [], "incomplete": True})
                self.assertIsNone(self.bulk()[0]["backups"])

    def test_invalid_or_unrelated_rows_never_get_assigned_to_the_requested_guest(self):
        self.answers["pbs"].insert(0, dict(self.pbs, ctime=2**63))
        self.answers["pbs"] += [dict(self.pbs, vmid=101), dict(self.pbs, vmid=None),
                                dict(self.pbs, volid="pbs:backup/vm/101/b"), dict(self.pbs, volid="elsewhere:backup/vm/100/b"),
                                dict(self.pbs, volid="pbs:backup/vm/100/"), dict(self.pbs, subtype="lxc"),
                                dict(self.pbs, volid="pbs:backup/vzdump-qemu-100-a.vma.zst"),
                                dict(self.pbs, ctime="not a date"), dict(self.pbs, ctime=True), None]
        self.answers["local"] += [dict(self.local, volid="local:backup/vzdump-qemu-100-b.tar.zst")]
        result = self.fetch()
        self.assertTrue(result.get("incomplete"))
        self.assertEqual([b["volid"] for b in result["backups"]], [self.pbs["volid"], self.local["volid"]])

    def test_reused_id_and_missing_guest_never_inherit_cached_backups(self):
        self.answers["pbs"].append(dict(self.pbs, volid="pbs:backup/ct/100/c", subtype=""))
        self.assertEqual(self.fetch()["total"], 2)
        self.functions["get_cached_pvesh_cluster_resources_vm"] = lambda: [{"vmid": 100, "type": "lxc"}]
        self.functions["_detect_vm_type_local"] = lambda _: "lxc"
        with patch.dict(sys.modules, lxc_apps=SimpleNamespace(load_sidecar=lambda _: None)):
            self.functions.update(_cached_lxc_app_suggestions=lambda _: None, _vm_schedule_cache={},
                                  _VM_SCHEDULE_TTL=60, _vm_mounts_cache={}, _VM_MOUNTS_TTL=60)
            self.assertIsNone(self.bulk()[0]["backups"])
        self.assertEqual([row["type"] for row in self.fetch()["backups"]], ["lxc"])
        self.functions["_detect_vm_type_local"] = lambda _: None
        self.assertEqual(self.fetch(), {"vmid": 100, "backups": [], "total": 0, "incomplete": True})

    def test_incomplete_prewarm_never_fans_out_or_warms_partial_entries(self):
        self.answers["pbs"] = completed("", 1)
        for vmid in range(100, 110):
            self.functions["_vm_details_cache"][vmid] = (time.time(), {})
        with patch.dict(sys.modules, lxc_apps=SimpleNamespace(forget_missing_guests=lambda: None)):
            self.assertEqual(self.functions["_vm_modal_prewarmer_pass"](), 10)
            self.assertTrue(all(row["backups"] is None for row in self.bulk()))
            self.assertCountEqual(self.calls, ["local", "pbs"])
            self.answers["pbs"] = [dict(self.pbs, subtype="lxc", volid="pbs:backup/ct/100/c")]
            self.assertEqual(self.functions["_vm_modal_prewarmer_pass"](), 10)
            self.assertEqual(self.bulk()[0]["backups"]["total"], 1)
            self.assertEqual(self.functions["_vm_modal_prewarmer_pass"](), 10)
            self.assertEqual(len(self.calls), 4)

    def test_late_refresh_and_prewarm_cannot_undo_a_newer_read_or_invalidation(self):
        f = self.functions
        f["get_cached_pvesh_cluster_resources_vm"] = lambda: [{"vmid": 100, "type": "qemu"}]
        f["_vm_details_cache"][100] = (time.time(), {})
        scan = f["_scan_backup_storages"]
        cache = f["_vm_backups_cache"]

        def delayed(*args):
            found = scan(*args)
            if not arrived.is_set():
                arrived.set()
                release.wait(5)
            return found

        def refresh():
            return f["app"].test_client().get("/api/vms/100/backups?fresh=1").get_json()

        with patch.dict(sys.modules, lxc_apps=SimpleNamespace(forget_missing_guests=lambda: None)), \
                patch.dict(f, _scan_backup_storages=delayed), ThreadPoolExecutor(max_workers=1) as pool:
            for older in (refresh, f["_vm_modal_prewarmer_pass"]):
                for action in ("refresh", "failure", "delete"):
                    with self.subTest(older=older.__name__, action=action):
                        cache.clear()
                        self.answers["pbs"] = [self.pbs]
                        arrived, release = threading.Event(), threading.Event()
                        pending = pool.submit(older)
                        try:
                            self.assertTrue(arrived.wait(3))
                            self.assertIsNone(self.bulk()[0]["backups"])
                            self.answers["pbs"] = []
                            if action == "delete":
                                f["_vm_cache_invalidate"](100, cache)
                            elif action == "failure":
                                self.answers["pbs"] = completed("", 1)
                                self.assertTrue(refresh()["incomplete"])
                                self.answers["pbs"] = []
                            else:
                                self.assertEqual(refresh()["total"], 1)
                            self.assertFalse(pending.done())  # No cache lock held during storage I/O.
                        finally:
                            release.set()
                        late = pending.result(timeout=3)
                        if older is refresh:
                            self.assertEqual(late["total"], 1 if action == "refresh" else 0)
                            self.assertEqual(bool(late.get("incomplete")), action != "refresh")
                        if action != "refresh":
                            self.assertNotIn(100, cache)
                        self.assertEqual(self.fetch()["total"], 1)
                        self.assertEqual(self.bulk()[0]["backups"]["total"], 1)


if __name__ == "__main__":
    unittest.main()
