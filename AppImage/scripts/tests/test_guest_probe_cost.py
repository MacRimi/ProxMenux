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
import vm_os_cache  # noqa: E402
from guest_backup_archives import BUILTIN_BACKUP_TYPES, backup_guest  # noqa: E402
import lxc_mount_points  # noqa: E402


def completed(stdout, returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


class VmOsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        names = {"get_proxmox_vms", "_handle_guest_lifecycle", "_vm_disk_refresh_one", "_vm_disk_refresher_loop",
                 "_refresh_started_guest"}
        nodes = [n for n in ast.parse((SCRIPTS / "flask_server.py").read_text()).body
                 if isinstance(n, ast.FunctionDef) and n.name in names]
        cls.code = compile(ast.Module(body=nodes, type_ignores=[]), "vm inventory", "exec")

    def setUp(self):
        for name, value in (("_reports", {}), ("_pending", {}), ("_started", {}), ("_refresh_at", 0.0),
                            ("refresh_requested", threading.Event())):
            self.enterContext(patch.object(vm_os_cache, name, value))
        self.config = self.enterContext(patch.object(vm_os_cache.pve_mirror, "read_guest_config",
                                                     return_value="agent: enabled=1\nmeta: ctime=123\n"))
        self.running = self.enterContext(patch.object(vm_os_cache.pve_mirror, "qemu_running", return_value=True))
        self.cmd = self.enterContext(patch.object(vm_os_cache.subprocess, "run",
                                                  return_value=completed('{"pretty-name":"Guest OS 1"}')))
        self.vm = {"node": "pve", "type": "qemu", "vmid": 101, "status": "running"}
        self.resources = [self.vm]
        self.scope = {
            "vm_os_cache": vm_os_cache, "_get_lxc_update_status_map": lambda: {},
            "_get_lxc_app_watch_map": lambda: {}, "_get_lxc_docker_inventory_map": lambda: {},
            "get_proxmox_node_name": lambda: "pve", "_get_cached_vm_list_search_notes": lambda *_: {},
            "get_cached_pvesh_cluster_resources_vm": lambda: self.resources, "get_cached_vm_disk": lambda _: None,
            "_guest_lifecycle_lock": threading.RLock(), "_guest_modal_cache_revision": {}, "_guest_modal_cache_epoch": 1,
            "_pvesh_cache": {}, "_vm_cache_invalidate": lambda *_: None, "_vm_disk_cache": {},
            "_schedule_started_guest_refresh": lambda *_: None, "_publish_guest_modal_cache_revision": lambda *_: None,
            "_oci_operation_running": lambda _: True, "_invalidate_lxc_ip": lambda *_: None,
            "_wait_for_started_guest": lambda *_: True, "_warm_started_guest_handler": lambda *_: None,
            "get_vm_config": None, "api_vm_backups": None, "_guest_refresh_inflight": set(),
            "time": time, "threading": threading,
        }
        exec(self.code, self.scope)

    def test_guest_list_is_passive_and_never_uses_a_stale_lxc_entry_for_a_vm(self):
        self.scope["_get_lxc_update_status_map"] = lambda: {"101": {"os_display": "Debian 13"}}
        rows = self.scope["get_proxmox_vms"]
        self.assertIsNone(rows()[0]["image_os"])
        self.cmd.assert_not_called()
        vm_os_cache.refresh(101, "pve")
        self.cmd.assert_called_once_with(["qm", "guest", "cmd", "101", "get-osinfo"],
                                         capture_output=True, text=True, timeout=3)
        for status in ("running", "running", "stopped"):
            self.vm["status"] = status
            self.assertEqual(rows()[0]["image_os"], "Guest OS 1")
        self.assertEqual(self.cmd.call_count, 1)
        # PVE 9.3 adds uid= and rtime= on the next config write of an older VM.
        self.config.return_value = "agent: 1\nmeta: ctime=123,rtime=123000,uid=abc\n"
        self.assertEqual(rows()[0]["image_os"], "Guest OS 1")
        self.config.return_value = "agent: 1\nmeta: ctime=456"
        self.assertIsNone(rows()[0]["image_os"])

    def test_no_agent_unknown_identity_and_stopped_guest_are_not_probed(self):
        for text in (None, "agent: 0\nmeta: ctime=123", "agent: 1"):
            self.config.return_value = text
            vm_os_cache.refresh(101, "pve")
        self.config.return_value = "agent: 1\nvmgenid: example"
        self.running.return_value = False
        vm_os_cache.refresh(101, "pve")
        self.cmd.assert_not_called()

    def test_failure_keeps_the_last_name_of_the_same_vm_until_a_read_succeeds(self):
        for failure in (completed("{}", 1), completed("bad"), completed("[]"),
                        completed('{"name":42}'), subprocess.TimeoutExpired("qm", 3)):
            vm_os_cache._reports.clear()
            self.cmd.side_effect = [completed('{"name":"Guest","version-id":"2"}'), failure, failure,
                                    completed('{"name":"Guest","version-id":"3"}')]
            vm_os_cache.refresh(101, "pve")
            self.assertEqual(vm_os_cache.cached(101, "pve"), "Guest 2")
            self.assertIs(vm_os_cache.refresh(101, "pve", force=True), False)
            self.assertEqual(vm_os_cache.cached(101, "pve"), "Guest 2")
            vm_os_cache.request_refresh()
            vm_os_cache.refresh(101, "pve")
            self.assertEqual(vm_os_cache.cached(101, "pve"), "Guest 2")
            vm_os_cache.refresh(101, "pve")
            self.assertEqual(self.cmd.call_count, 3)
            vm_os_cache.refresh(101, "pve", force=True)
            self.assertEqual(vm_os_cache.cached(101, "pve"), "Guest 3")
            self.cmd.reset_mock()
        self.cmd.side_effect = [completed("{}", 1)]
        self.config.return_value = "agent: 1\nmeta: ctime=456"
        vm_os_cache.refresh(101, "pve", force=True)
        self.assertIsNone(vm_os_cache.cached(101, "pve"))

    def test_disabled_agent_reuse_and_eviction(self):
        for vmid in (101, 102, 103):
            vm_os_cache.refresh(vmid, "pve")
        self.config.return_value = "agent: 0\nmeta: ctime=123"
        self.assertIsNone(vm_os_cache.cached(101, "pve"))
        vm_os_cache.retain({101, 102})
        self.assertEqual(set(vm_os_cache._reports), {101, 102})

    def test_wakeup_coinciding_with_regular_sweep_and_unavailable_agent_backoff(self):
        self.cmd.side_effect = [completed("{}"), completed('{"name":"new"}')]
        vm_os_cache.refresh(101, "pve")
        vm_os_cache.refresh(101, "pve")
        self.assertEqual(self.cmd.call_count, 1)
        vm_os_cache.request_refresh()
        vm_os_cache.refresh_requested.clear()
        vm_os_cache.refresh(101, "pve")
        self.assertEqual(vm_os_cache.cached(101, "pve"), "new")

    def test_check_cycle_wakes_the_worker_without_probing_inline(self):
        import managed_installs
        with patch.object(managed_installs, "_read_registry", return_value={"items": []}), \
                patch.object(managed_installs, "_write_registry"):
            for manual in (True, False):
                vm_os_cache.refresh_requested.clear()
                managed_installs.check_for_updates(force=manual)
                self.assertTrue(vm_os_cache.refresh_requested.is_set())
        self.cmd.assert_not_called()

    def test_sidecar_image_overrides_an_old_distribution_without_a_guest_probe(self):
        self.scope.update(_get_lxc_app_watch_map=lambda: {"101": [{"installed_via": "oci_image"}]},
                          _get_lxc_update_status_map=lambda: {"101": {"os_display": "Debian 13"}},
                          _fast_guest_status=lambda *_: "stopped", _observe_guest_app_source=lambda _: None)
        self.vm["type"] = "lxc"
        image = "registry.example/a/image:1.2.3@sha256:" + "a" * 64
        apps = SimpleNamespace(oci_image_reference=lambda _: image)
        with patch.dict(sys.modules, {"lxc_apps": apps}):
            self.assertEqual(self.scope["get_proxmox_vms"]()[0]["image_os"], image)
            apps.oci_image_reference = lambda _: None
            self.assertIsNone(self.scope["get_proxmox_vms"]()[0]["image_os"])
        self.cmd.assert_not_called()

    def test_stop_and_restart_retain_a_report_but_lifecycle_events_discard_late_results(self):
        lifecycle = self.scope["_handle_guest_lifecycle"]
        vm_os_cache.refresh(101, "pve")
        for action in ("stop", "start", "reboot"):
            lifecycle("101", "qemu", action)
            self.assertEqual(vm_os_cache.cached(101, "pve"), "Guest OS 1")
        for action, expected in (("reboot", "Guest OS 1"), ("start", "Guest OS 1"), ("destroy", None)):
            def during_probe(*_, **kwargs):
                lifecycle("101", "qemu", action)
                return completed('{"name":"late"}')
            self.cmd.side_effect = during_probe
            vm_os_cache.refresh(101, "pve", force=True)
            self.assertEqual(vm_os_cache.cached(101, "pve"), expected)
        self.cmd.side_effect = None
        self.config.side_effect = ["agent: 1\nmeta: ctime=1", "agent: 1\nmeta: ctime=2"]
        vm_os_cache.refresh(101, "pve")
        self.assertNotIn(101, vm_os_cache._reports)

    def test_started_vm_retries_until_the_agent_answers(self):
        sleeps = self.enterContext(patch.object(vm_os_cache.time, "sleep"))
        vm_os_cache.refresh(101, "pve")
        self.scope["_handle_guest_lifecycle"]("101", "qemu", "reboot")
        self.cmd.side_effect = [completed("{}", 1), subprocess.TimeoutExpired("qm", 3),
                                completed('{"pretty-name":"Guest OS 2"}')]
        self.scope["_refresh_started_guest"](101, "qemu")
        self.assertEqual(self.scope["_guest_refresh_inflight"], set())
        self.join_os_retries()
        self.assertEqual(vm_os_cache.cached(101, "pve"), "Guest OS 2")
        self.assertEqual(self.cmd.call_count, 4)
        self.assertEqual(sleeps.call_count, 2)

    def join_os_retries(self):
        for thread in threading.enumerate():
            if thread.name.startswith("vm-os-refresh-"):
                thread.join(5)
                self.assertFalse(thread.is_alive())

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            threading.Event().wait(0.01)  # time.sleep may be patched

    def test_a_reboot_during_agent_retries_still_rebuilds_the_vm_cache(self):
        node = next(n for n in ast.parse((SCRIPTS / "flask_server.py").read_text()).body
                    if isinstance(n, ast.FunctionDef) and n.name == "_schedule_started_guest_refresh")
        exec(compile(ast.Module(body=[node], type_ignores=[]), "schedule", "exec"), self.scope)
        published = []
        self.scope["_publish_guest_modal_cache_revision"] = published.append
        release = threading.Event()
        self.enterContext(patch.object(vm_os_cache.time, "sleep", side_effect=lambda _: release.wait(5)))
        self.cmd.return_value = completed("{}", 1)
        schedule = self.scope["_schedule_started_guest_refresh"]
        try:
            self.assertTrue(schedule(101, "qemu"))
            self.wait_for(lambda: self.cmd.call_count == 1 and not self.scope["_guest_refresh_inflight"])
            self.assertEqual(published, [101])
            self.assertTrue(schedule(101, "qemu"))
            self.wait_for(lambda: self.cmd.call_count == 2 and not self.scope["_guest_refresh_inflight"])
            self.assertEqual(published, [101, 101])
        finally:
            release.set()
            self.join_os_retries()
        # The first retry loop gives way to the one of the reboot.
        self.assertEqual(self.cmd.call_count, 9)
        self.assertEqual(vm_os_cache._started, {})

    def test_started_vm_retries_are_bounded_and_stop_when_the_vm_cannot_answer(self):
        sleeps = self.enterContext(patch.object(vm_os_cache.time, "sleep"))
        self.cmd.return_value = completed("{}", 1)
        vm_os_cache.refresh_started(101, "pve", attempts=4)
        self.assertEqual((self.cmd.call_count, sleeps.call_count), (4, 3))
        self.assertIsNone(vm_os_cache.cached(101, "pve"))
        self.cmd.reset_mock()
        sleeps.reset_mock()
        for config, running in (("agent: 1\nmeta: ctime=123", False), ("agent: 0\nmeta: ctime=123", True)):
            self.config.return_value, self.running.return_value = config, running
            vm_os_cache.refresh_started(101, "pve")
        self.cmd.assert_not_called()
        sleeps.assert_not_called()

    def test_lxc_destroy_forgets_its_distribution_label(self):
        forgotten = threading.Event()
        modules = {name: SimpleNamespace(forget=lambda _: None, mark_stale=lambda _: None)
                   for name in ("native_app_discovery", "docker_app_discovery")}
        modules["managed_installs"] = SimpleNamespace(forget_lxc_os_display=lambda vmid: forgotten.set()
                                                      if vmid == 104 else None)
        with patch.dict(sys.modules, modules):
            self.scope["_handle_guest_lifecycle"]("104", "lxc", "stop")
            self.assertFalse(forgotten.is_set())
            self.scope["_handle_guest_lifecycle"]("104", "lxc", "destroy")
            self.assertTrue(forgotten.is_set())
        self.cmd.assert_not_called()

    def test_explicit_wakeup_does_not_repeat_disk_probes_or_visit_other_nodes(self):
        self.resources.extend([dict(self.vm, vmid=102, node="other"), dict(self.vm, vmid=103, status="stopped"),
                               dict(self.vm, vmid=104, type="lxc"), dict(self.vm, vmid=105)])
        disks = []
        self.scope.update(time=SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=lambda _: None),
                          _VM_DISK_REFRESH_PERIOD=300, _VM_DISK_REFRESH_WORKERS=2,
                          _VM_DISK_GA_TIMEOUT=3, _VM_DISK_PROBE_SPACING=0,
                          _vm_guest_agent_enabled=lambda vmid, _: vmid != 105,
                          _fetch_vm_guest_fsinfo=disks.append, _compute_vm_disk_from_fsinfo=lambda _: None)
        with patch.object(vm_os_cache.refresh_requested, "wait") as wait:
            def wake(_):
                if wait.call_count == 1:
                    vm_os_cache.request_refresh()
                else:
                    raise StopIteration
            wait.side_effect = wake
            with self.assertRaises(StopIteration):
                self.scope["_vm_disk_refresher_loop"]()
        vm_os_cache.refresh(101, "pve")
        self.assertEqual([call.args[0][3] for call in self.cmd.call_args_list], ["101", "101"])
        self.assertEqual(disks, [101])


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
             "_vm_modal_prewarmer_pass", "api_backups", "api_vm_backups", "api_vms_modal_cache_all",
             "_begin_backup_read", "_finish_backup_read")
    nodes = [node for node in ast.parse((SCRIPTS / "flask_server.py").read_text(encoding="utf-8")).body
             if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    namespace = {"subprocess": SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired), "json": json,
                 "datetime": datetime, "format_bytes": lambda size: f"{size} B",
                 "BUILTIN_BACKUP_TYPES": BUILTIN_BACKUP_TYPES, "backup_guest": backup_guest,
                 "get_proxmox_node_name": lambda: "pve", "is_pbs_host": lambda: False,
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
        self.commands = []
        self.local = {"content": "backup", "vmid": 100, "ctime": 1, "size": 12, "volid": "local:backup/vzdump-qemu-100-a.vma.zst"}
        self.pbs = {"content": "backup", "vmid": "100", "ctime": 2, "size": 15, "volid": "pbs:backup/vm/100/b", "subtype": "qemu"}
        self.answers = {"local": [self.local], "pbs": [self.pbs]}
        self.functions = backup_functions(self.run_command)
        self.client = self.functions["app"].test_client()

    def run_command(self, command, **kwargs):
        storage = "inventory" if command[2] == "/storage" else command[2].split("/")[4]
        self.calls.append(storage)
        self.commands.append(command)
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

    def guest_archives(self):
        response = self.client.get("/api/backups?scope=guests")
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def test_ambiguous_backup_scopes_do_not_fall_back_to_the_unfiltered_list(self):
        for scope in ("", "all", "guests&scope=guests", "private&scope=guests"):
            with self.subTest(scope=scope):
                response = self.client.get("/api/backups?scope=" + scope)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("private", response.get_data(as_text=True))
        self.assertEqual(self.calls, [])

    def test_a_backup_server_has_no_guests_and_is_not_an_incomplete_list(self):
        self.functions["is_pbs_host"] = lambda: True
        self.assertEqual(self.guest_archives(), {"scope": "guests", "backups": [], "total": 0})
        self.assertEqual(self.calls, [])

    def test_guest_inventory_across_storages_in_one_pass_without_host_files_or_private_metadata(self):
        self.functions["pve_mirror"].storage_list = lambda: [
            {"storage": "local", "type": "dir", "content": "backup,iso"},
            {"storage": "pbs", "type": "pbs"},
            {"storage": "shared", "type": "cephfs", "content": "backup"},
            {"storage": "images", "type": "dir", "content": "images"},
            {"storage": "elsewhere", "type": "pbs", "nodes": "pve2"}]
        # VMID 100 has been used for both types. The global history must retain
        # both, even if the corresponding guest no longer exists on this node.
        local = dict(self.local, size=17, notes="private", protected=1, path="/private/file")
        vm = dict(self.pbs, vmid=100, size=23, verification={"state": "ok", "upid": "private"})
        ct = dict(vm, vmid="100", volid="pbs:backup/ct/100/c", subtype="", ctime=4)
        other = dict(local, vmid=102, volid="shared:backup/vzdump-lxc-102-d.tar.zst", ctime=3)
        self.answers = {
            "local": [local, {"content": "backup", "vmid": 100, "volid": "local:backup/host-pve-100-a.tar.zst"}],
            "pbs": [ct, vm, {"content": "backup", "volid": "pbs:backup/host/private/2026-12-27T00:00:25Z"}],
            "shared": [other],
        }
        result = self.guest_archives()
        self.assertCountEqual(self.calls, ["local", "pbs", "shared"])
        self.assertTrue(all(c[3:5] == ["--content", "backup"] and "--vmid" not in c for c in self.commands))
        rows = [{"vmid": str(item["vmid"]), "type": kind, "storage": item["volid"].split(":")[0],
                 "volid": item["volid"], "timestamp": item["ctime"], "size": item["size"],
                 "size_human": f"{item['size']} B",
                 "created": datetime.fromtimestamp(item["ctime"]).strftime("%Y-%m-%d %H:%M:%S")}
                for item, kind in ((ct, "lxc"), (other, "lxc"), (vm, "qemu"), (local, "qemu"))]
        self.assertEqual(result, {"scope": "guests", "backups": rows, "total": 4})
        self.assertEqual(self.functions["_vm_backups_cache"], {})

    def test_guest_inventory_empty_partial_unavailable_and_retry(self):
        empty = {"scope": "guests", "backups": [], "total": 0}
        self.answers = {"local": [], "pbs": []}
        self.assertEqual(self.guest_archives(), empty)
        self.answers = {"local": [self.local], "pbs": subprocess.TimeoutExpired("private", 15)}
        partial = self.guest_archives()
        self.assertTrue(partial.get("incomplete"))
        self.assertEqual(partial["total"], 1)
        self.assertEqual([entry["volid"] for entry in partial["backups"]], [self.local["volid"]])
        self.assertNotIn("private", json.dumps(partial))
        self.answers["local"] = completed("not JSON")
        self.assertEqual(self.guest_archives(), dict(empty, incomplete=True))
        self.answers = {"local": [], "pbs": [self.pbs]}
        recovered = self.guest_archives()
        self.assertNotIn("incomplete", recovered)
        self.assertEqual([row["vmid"] for row in recovered["backups"]], ["100"])

    def test_guest_inventory_does_not_turn_stale_storage_or_unknown_size_into_verified_zeros(self):
        self.functions["pve_mirror"].storage_list = lambda: None
        self.functions["_pvesh_cache"].update(storage_list=[{"storage": "pbs", "type": "pbs"}], storage_list_time=0)
        self.answers["inventory"] = completed("private", 1)
        self.assertEqual(self.guest_archives(), {"scope": "guests", "backups": [], "total": 0, "incomplete": True})
        self.assertEqual(self.calls, ["inventory"])
        self.answers["inventory"] = [{"storage": "pbs", "type": "pbs"}]
        missing = dict(self.pbs)
        del missing["size"]
        for item in (dict(self.pbs, size=None), missing):
            with self.subTest(present="size" in item):
                self.answers["pbs"] = [item]
                result = self.guest_archives()
                self.assertTrue(result.get("incomplete"))
                self.assertEqual([row["size"] for row in result["backups"]], [0])
        self.answers["pbs"] = [dict(self.pbs, size=0)]
        self.assertNotIn("incomplete", self.guest_archives())

    def test_guest_inventory_rejects_mismatched_volume_owner_storage_and_type(self):
        self.answers["pbs"] += [dict(self.pbs, vmid=101), dict(self.pbs, subtype="lxc"),
                                dict(self.pbs, volid="foreign:backup/vm/100/b"), dict(self.pbs, ctime=0),
                                dict(self.pbs, volid="pbs:backup/vm/0100/b")]
        self.answers["local"] = [dict(self.local, volid="local:backup/vzdump-qemu-100-b.tar.zst")]
        response = self.guest_archives()
        self.assertTrue(response.get("incomplete"))
        self.assertEqual(response["total"], 1)
        self.assertEqual([row["volid"] for row in response["backups"]], [self.pbs["volid"]])

    def test_type_comes_from_the_archive_prefix_even_if_the_label_names_another_vm(self):
        volid = "local:backup/vzdump-lxc-100-before-vzdump-qemu-101-migration.tar"
        self.answers = {"local": [dict(self.local, volid=volid)], "pbs": []}
        self.functions["_detect_vm_type_local"] = lambda vmid: "lxc"
        for result in (self.guest_archives(), self.fetch(fresh=True)):
            self.assertNotIn("incomplete", result)
            self.assertEqual([(b["volid"], b["type"]) for b in result["backups"]], [(volid, "lxc")])

    def test_backup_names_are_one_component_in_global_and_per_guest_inventories(self):
        for name in ("nested/private", "broken\rname"):
            self.answers = {
                "local": [self.local, dict(self.local, volid=f"local:backup/vzdump-qemu-100-{name}.vma.zst")],
                "pbs": [self.pbs, dict(self.pbs, volid=f"pbs:backup/vm/100/{name}")],
            }
            for result in (self.guest_archives(), self.fetch(fresh=True)):
                with self.subTest(name=name, scope=result.get("scope", "single")):
                    self.assertTrue(result.get("incomplete"))
                    self.assertEqual([row["volid"] for row in result["backups"]],
                                     [self.pbs["volid"], self.local["volid"]])

    def test_unscoped_integrations_still_see_host_backups(self):
        self.functions["pve_mirror"].storage_list = lambda: [{"storage": "local", "type": "dir", "content": "backup"}]
        host = "local:backup/hostcfg-pve-100-daily.tar.zst"
        self.answers["local"].append({"content": "backup", "volid": host, "ctime": 2})
        response = self.client.get("/api/backups").get_json()
        self.assertNotIn("scope", response)
        self.assertEqual(response["total"], 2)
        self.assertEqual([(b["volid"], b["type"], b["vmid"]) for b in response["backups"]],
                         [(host, None, None), (self.local["volid"], "qemu", "100")])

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
