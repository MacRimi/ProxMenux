"""Guest backup comparison and deletion. No real Proxmox commands or backups."""

import ast
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from flask import Flask, g, jsonify, request

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "AppImage/scripts"
sys.path.insert(0, str(SCRIPTS))
import guest_backup_archives as archives
import lxc_files
import vm_journal

VOLUME = "local:backup/vzdump-lxc-100-2026_10_16-12_00_00.tar.zst"
VM = "local:backup/vzdump-qemu-100-2026_10_16-12_00_00.vma.zst"
OTHER = VOLUME.replace("12_00_00", "13_00_00")
TASK = "UPID:pve1:00000001:00000002:00000003:imgdel:100:root@pam:"


class DeletionTests(unittest.TestCase):
    def setUp(self):
        self.node = patch.object(archives, "_node", return_value="pve1")
        self.node.start()
        self.addCleanup(self.node.stop)
        self.inventory = [{"volid": VOLUME, "vmid": 100, "content": "backup", "protected": False}]
        self.calls = []
        self.response = None
        archives._tasks.clear()

    def run_pvesh(self, args, **kwargs):
        self.calls.append(args)
        if args[0] == "get" and args[1].endswith("/content"):
            return copy.deepcopy(self.inventory)
        if args[0] == "delete":
            if isinstance(self.response, Exception):
                raise self.response
            return self.response
        return {"status": "stopped", "exitstatus": "OK"}

    def delete(self, volumes=(VOLUME,), **kwargs):
        data = {"confirm": True, "backups": [{"storage": v.split(":")[0], "volid": v} for v in volumes]}
        data.update(kwargs)
        with patch.object(archives, "_pvesh", side_effect=self.run_pvesh):
            return archives.delete_guest_backups(100, data)

    def test_success_uses_guest_filtered_native_inventory_and_delete(self):
        self.assertEqual(self.delete()["results"], [{"storage": "local", "volid": VOLUME, "status": "deleted"}])
        self.assertEqual(self.calls, [
            ["get", "/nodes/pve1/storage/local/content", "--content", "backup", "--vmid", "100"],
            ["delete", f"/nodes/pve1/storage/local/content/{VOLUME}", "--delay", "1"],
        ])

    def test_a_deletion_that_ends_within_the_delay_prints_its_log_and_counts_as_deleted(self):
        # Real pvesh output on a directory storage: the task log, not JSON.
        run = subprocess.CompletedProcess([], 0, stdout=f"Removed volume '{VOLUME}'\n", stderr="")
        with patch.object(archives.subprocess, "run", return_value=run):
            self.assertEqual(archives._pvesh(["delete", f"/nodes/pve1/storage/local/content/{VOLUME}", "--delay", "1"]),
                             f"Removed volume '{VOLUME}'")
        self.response = f"Removed volume '{VOLUME}'"
        self.assertEqual(self.delete()["results"][0]["status"], "deleted")
        self.response = "Removed volume 'local:backup/another-archive.tar.zst'"
        self.assertEqual(self.delete()["results"][0]["status"], "unconfirmed")
        with patch.object(archives.subprocess, "run", return_value=run), self.assertRaises(archives.BackupArchiveError):
            archives._pvesh(["get", "/nodes/pve1/storage/local/content"])

    def test_bad_payloads_and_paths_never_reach_proxmox(self):
        payloads = [None, [], {}, {"confirm": 1}, {"confirm": True, "backups": []},
                    {"confirm": True, "backups": [None]}, {"confirm": True, "backups": [VOLUME]},
                    {"confirm": True, "backups": [{"storage": "local", "volid": VOLUME}] * 21}]
        for volid in ("local:../etc/passwd", "local:backup/../x", "local:/etc/pve/storage.cfg", "local:backup//x",
                      "local:backup/x%2fy", "local:backup/x\n--force", "local:backup/x;touch /tmp/x", "other:backup/x"):
            payloads.append({"confirm": True, "backups": [{"storage": "local", "volid": volid}]})
        for storage in ("../local", "-x", "local\n", 2, None):
            payloads.append({"confirm": True, "backups": [{"storage": storage, "volid": VOLUME}]})
        with patch.object(archives, "_pvesh") as run:
            for data in payloads:
                with self.subTest(data=data), self.assertRaises(archives.BackupArchiveError):
                    archives.delete_guest_backups(100, data)
            for vmid in (0, 99, 1000000000):
                with self.assertRaises(archives.BackupArchiveError):
                    archives.delete_guest_backups(vmid, {"confirm": True, "backups": [{"storage": "local", "volid": VOLUME}]})
        run.assert_not_called()

    def test_duplicate_selection_rejected_before_commands(self):
        with self.assertRaises(archives.BackupArchiveError):
            self.delete((VOLUME, VOLUME))
        self.assertEqual(self.calls, [])

    def test_newly_protected_archives_fail_the_whole_batch(self):
        self.inventory.append({"volid": OTHER, "vmid": 100, "content": "backup", "protected": True})
        for protection in (True, 1, "1", "true", "unexpected"):
            self.inventory[-1]["protected"] = protection
            with self.subTest(protection=protection), self.assertRaises(archives.BackupArchiveError) as error:
                self.delete((VOLUME, OTHER))
            self.assertEqual(error.exception.code, 409)
        self.assertFalse(any(call[0] == "delete" for call in self.calls))

    def test_missing_cross_guest_and_non_backup_volumes_are_never_deleted(self):
        for entries in ([], [{"volid": VOLUME, "vmid": 101, "content": "backup"}],
                        [{"volid": VOLUME, "content": "backup"}],
                        [{"volid": VOLUME, "vmid": 100, "content": "images"}]):
            self.inventory = entries
            with self.subTest(entries=entries), self.assertRaises(archives.BackupArchiveError):
                self.delete()
        self.assertFalse(any(call[0] == "delete" for call in self.calls))

    def test_storage_failure_prevents_every_delete(self):
        def unavailable(args):
            self.assertEqual(args[0], "get")
            raise archives.BackupArchiveError("offline", 502)
        with patch.object(archives, "_pvesh", side_effect=unavailable), self.assertRaises(archives.BackupArchiveError):
            archives.delete_guest_backups(100, {"confirm": True, "backups": [
                {"volid": VOLUME, "storage": "local"}, {"volid": "nas:backup/x", "storage": "nas"}]})

    def test_partial_native_errors_remain_unconfirmed(self):
        self.inventory.append({"volid": OTHER, "vmid": 100, "content": "backup"})
        def native(args):
            if args[0] == "delete" and OTHER in args[1]:
                raise archives.BackupArchiveError("backup is protected", 502)
            return self.run_pvesh(args)
        with patch.object(archives, "_pvesh", side_effect=native):
            result = archives.delete_guest_backups(100, {"confirm": True, "backups": [
                {"volid": v, "storage": "local"} for v in (VOLUME, OTHER)]})
        self.assertEqual([item["status"] for item in result["results"]], ["deleted", "unconfirmed"])
        self.assertIn("protected", result["results"][1]["error"])

    def test_native_task_is_not_a_success_until_exit_ok(self):
        self.response = TASK
        result = self.delete()["results"][0]
        self.assertEqual(result["status"], "pending")
        for native, expected in (({"status": "running"}, "pending"),
                                 ({"status": "stopped", "exitstatus": "OK"}, "deleted"),
                                 ({"status": "stopped", "exitstatus": "cannot delete protected backup"}, "unconfirmed"),
                                 ({"status": "stopped"}, "unconfirmed")):
            with patch.object(archives, "_pvesh", return_value=native) as run:
                answer = archives.guest_backup_deletion_status(100, TASK)
            self.assertEqual(answer["status"], expected)
            run.assert_called_once_with(["get", f"/nodes/pve1/tasks/{TASK}/status"])

    def test_poll_cannot_read_arbitrary_tasks_or_other_guests(self):
        self.response = TASK
        self.delete()
        with patch.object(archives, "_pvesh") as run:
            for vmid, task in ((101, TASK), (100, "../../status"), (100, None), (100, TASK + "x")):
                with self.assertRaises(archives.BackupArchiveError):
                    archives.guest_backup_deletion_status(vmid, task)
            archives._tasks[TASK]["created"] -= 3601
            with self.assertRaises(archives.BackupArchiveError):
                archives.guest_backup_deletion_status(100, TASK)
        run.assert_not_called()

    def test_invalid_native_task_answers_never_claim_success(self):
        for response in ("", {}, [TASK], TASK.replace("imgdel", "vzdump"), TASK.replace("pve1", "pve2")):
            self.response = response
            with self.subTest(response=response):
                self.assertEqual(self.delete()["results"][0]["status"], "unconfirmed")

    def test_pvesh_uses_argv_and_handles_failure_and_timeout(self):
        with patch.object(archives.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="null")) as run:
            self.assertIsNone(archives._pvesh(["delete", "/native/path"]))
        self.assertEqual(run.call_args.args[0], ["pvesh", "delete", "/native/path", "--output-format", "json"])
        self.assertNotIn("shell", run.call_args.kwargs)
        with patch.object(archives.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="")):
            self.assertIsNone(archives._pvesh(["delete", "/native/path"]))
        for response in (types.SimpleNamespace(returncode=1, stderr="protected", stdout=""),
                         types.SimpleNamespace(returncode=0, stdout="not JSON")):
            with patch.object(archives.subprocess, "run", return_value=response), self.assertRaises(archives.BackupArchiveError):
                archives._pvesh(["delete", "/native/path"])
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("pvesh", 20)):
            with patch.object(archives.subprocess, "run", side_effect=error), self.assertRaises(archives.BackupArchiveError):
                archives._pvesh(["delete", "/native/path"])


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.local = Path(root.name)
        for folder in ("lxc", "qemu-server"):
            (self.local / folder).mkdir()
        local = patch.object(archives, "_LOCAL", self.local)
        local.start()
        self.addCleanup(local.stop)
        self.path = self.local / "lxc/100.conf"
        self.saved = "meta: ctime=123,uid=abcdefghijklmnopqrst\nmemory: 512\n"
        self.path.write_text(self.saved)
        self.row = {"vmid": 100, "content": "backup", "volid": VOLUME, "subtype": "lxc", "protected": 1}

    def compare(self, entries=None, kind="lxc", volume=VOLUME):
        with patch.object(archives, "_node", return_value="pve1"), patch.object(
                archives, "_pvesh", side_effect=[entries if entries is not None else [self.row], self.saved]) as run:
            self.run_pvesh = run
            return archives.compare_guest_backup(100, kind, volume.split(":")[0], volume)

    def test_compare_protected_archive_excludes_secrets_pending_snapshots_and_metadata(self):
        self.saved += "mp1: old\nnet0: firewall=0\nargs: private\n#qmdump#map:scsi0:private\n[snap]\ncores: 2\n"
        self.path.write_text("meta: uid=abcdefghijklmnopqrst,rtime=15\nnet0: firewall=1\nmemory: 1024\n"
                             "dev0: /dev/private\nlxc.environment: PASSWORD=private\n[PENDING]\nmp1: later\n")
        self.assertEqual(self.compare(), {"added": ["dev0"], "modified": ["memory", "net0"], "removed": ["mp1"]})
        self.assertEqual([call.args[0] for call in self.run_pvesh.call_args_list], [
            ["get", "/nodes/pve1/storage/local/content", "--content", "backup", "--vmid", "100"],
            ["get", "/nodes/pve1/vzdump/extractconfig", "--volume", VOLUME],
        ])

    def test_vm_and_lxc_on_both_storages_without_changes_or_cache(self):
        for kind, group, folder in (("lxc", "ct", "lxc"), ("qemu", "vm", "qemu-server")):
            path = self.local / folder / "100.conf"
            for volume in (VOLUME.replace("lxc", kind).replace("tar", "vma") if kind == "qemu" else VOLUME,
                           f"pbs:backup/{group}/100/2026-10-16T12:00:00Z"):
                with self.subTest(volume=volume):
                    self.row.update(volid=volume, subtype=kind)
                    path.write_text(self.saved)
                    self.assertEqual(self.compare(kind=kind, volume=volume), {"added": [], "modified": [], "removed": []})
                    path.write_text(self.saved + "cores: 2\n")
                    self.assertEqual(self.compare(kind=kind, volume=volume)["added"], ["cores"])

    def test_two_restore_points_use_the_selected_direction_and_one_inventory_per_storage(self):
        target = self.saved.replace("512", "768") + "cores: 2\nargs: private\n"
        source = self.saved + "swap: 16\n"
        self.path.write_text(self.saved + "cpuunits: 101\n")
        for volume in (OTHER, "pbs:backup/ct/100/2026-10-16T12:00:00Z"):
            store = volume.split(":")[0]
            row = dict(self.row, volid=volume)
            inventories = [[self.row, row]] if store == "local" else [[self.row], [row]]
            with self.subTest(volume=volume), patch.object(archives, "_node", return_value="pve1"), patch.object(
                    archives, "_pvesh", side_effect=[*inventories, source, target]) as run:
                diff = archives.compare_guest_backup(100, "lxc", "local", VOLUME,
                                                     target_storage=store, target_volid=volume)
                self.assertEqual(diff, {"added": ["cores"], "removed": ["swap"], "modified": ["memory"]})
                self.assertEqual(run.call_count, len(inventories) + 2)
                self.assertEqual([call.args[0][-1] for call in run.call_args_list[-2:]], [VOLUME, volume])

    def test_invalid_or_duplicate_target_does_not_read_guest_data(self):
        with patch.object(archives, "_pvesh") as run:
            for store, volume in (("local", VOLUME), ("local", None), (None, OTHER), ("wrong", OTHER),
                                  ("local", OTHER.replace("100", "101")), ("pbs", "pbs:backup/vm/100/x")):
                with self.subTest(volume=volume), self.assertRaises(archives.BackupArchiveError):
                    archives.compare_guest_backup(100, "lxc", "local", VOLUME,
                                                  target_storage=store, target_volid=volume)
            run.assert_not_called()

    def test_both_backups_must_match_each_other_and_the_current_guest(self):
        target = dict(self.row, volid=OTHER)
        pair = [self.row, target]
        foreign = self.saved.replace("abcdefghijklmnopqrst", "zzzzzzzzzzzzzzzzzzzz")
        legacy = "meta: ctime=123\nmemory: 512\n"
        for live, responses, code in (
                (self.saved, [[self.row]], 409),
                (self.saved, [[*pair, target]], 409),
                (self.saved, [[self.row, dict(target, subtype="qemu")]], 409),
                (self.saved, [pair, self.saved, "memory: 1024"], 422),
                (self.saved, [pair, self.saved, foreign], 409),
                (foreign, [pair, self.saved, self.saved], 409),
                (legacy, [pair, self.saved, foreign], 409),
                (self.saved, [pair, self.saved, archives.BackupArchiveError("private", 502)], 502)):
            self.path.write_text(live)
            with self.subTest(code=code), patch.object(archives, "_node", return_value="pve1"), patch.object(
                    archives, "_pvesh", side_effect=responses) as run, self.assertRaises(archives.BackupArchiveError) as err:
                archives.compare_guest_backup(100, "lxc", "local", VOLUME, target_storage="local", target_volid=OTHER)
            self.assertEqual(err.exception.code, code)
            self.assertEqual(run.call_count, len(responses))
            self.assertNotIn("private", str(err.exception))

    def test_unavailable_stale_or_ambiguous_backup_is_not_extracted(self):
        for entries in ([], [self.row, self.row], [dict(self.row, content="images")], [dict(self.row, vmid=101)],
                        [dict(self.row, subtype="qemu")], [dict(self.row, volid=OTHER)]):
            with self.assertRaises(archives.BackupArchiveError) as error:
                self.compare(entries)
            self.assertEqual(error.exception.code, 409)
            self.assertEqual(self.run_pvesh.call_count, 1)

    def test_invalid_ids_kinds_paths_and_cross_guest_volumes_never_reach_proxmox(self):
        with patch.object(archives, "_pvesh") as run:
            for args in ((99, "lxc", "local", VOLUME), (100, "../", "local", VOLUME),
                         (100, "qemu", "local", VOLUME), (100, "lxc", "local", VOLUME.replace("100", "1000")),
                         (100, "lxc", "local", VOLUME + "/../config"), (100, "lxc", "pbs", VOLUME),
                         (100, "qemu", "pbs", "pbs:backup/ct/100/x"), (100, "lxc", "pbs", "pbs:backup/vm/100/x")):
                with self.assertRaises(archives.BackupArchiveError):
                    archives.compare_guest_backup(*args)
            run.assert_not_called()

    def test_reused_id_legacy_identity_missing_config_and_command_errors(self):
        self.saved = "meta: ctime=123\nmemory: 512\n"
        self.assertEqual(self.compare()["modified"], [])
        for self.saved, code in (("meta: ctime=124\nmemory: 512", 409),
                                 ("meta: ctime=123,uid=zzzzzzzzzzzzzzzzzzzz\nmemory: 512", 409),
                                 ("memory: 512", 422), ("meta: ctime=0\nmemory: 512", 422),
                                 ("meta: ctime=123,ctime=123\nmemory: 512", 422),
                                 ("meta: uid=broken,ctime=123\nmemory: 512", 422),
                                 ("memory: 128\nmemory: 512", 502), ("", 502), (None, 502),
                                 (archives.BackupArchiveError("private secret", 502), 502)):
            with self.assertRaises(archives.BackupArchiveError) as error:
                self.compare()
            self.assertEqual(error.exception.code, code)
            self.assertNotIn("private", str(error.exception))

    def test_removed_or_concurrently_modified_guest_has_no_result(self):
        for current in (FileNotFoundError(), self.saved + "cores: 2\n"):
            with patch.object(Path, "read_text", side_effect=[self.saved, current]), self.assertRaises(
                    archives.BackupArchiveError) as error:
                self.compare()
            self.assertEqual(error.exception.code, 409)


    def test_changed_files_checks_the_selected_backup_and_running_instance(self):
        current = self.saved + "ostype: debian\nunprivileged: 1\n"
        self.path.write_text(current)
        row = dict(self.row, ctime=123)
        payload = {"limited": False, "files": [[124, "/etc/demo/site.conf"]]}
        with patch.object(archives, "_node", return_value="pve1"), patch.object(
                archives, "_pvesh") as pve, patch.object(lxc_files, "_editable", return_value=True) as allowed, \
                patch.object(lxc_files, "_instance", return_value="same") as instance, \
                patch.object(lxc_files.guest_exec, "status", return_value=(True, "200")), \
                patch.object(Path, "stat", return_value=Mock(st_ino=12)), \
                patch.object(lxc_files, "bounded_run", return_value=json.dumps(payload)) as read:
            def check(saved=self.saved):
                pve.side_effect = [[row], saved]
                return archives.changed_files(100, "local", VOLUME)

            self.assertEqual(check(), {"timestamp": 123, "limited": False,
                                       "files": [{"path": "/etc/demo/site.conf", "modified": 124}]})
            self.assertEqual(read.call_args.args[0], [lxc_files.guest_exec.LXC_ATTACH, "-n", "100",
                             "--clear-env", "--", "/usr/bin/python3", "-ISB", "-c",
                             archives._MODIFIED_CONFIGS, "123", "12"])
            read.reset_mock()
            with self.assertRaises(archives.BackupArchiveError):
                check(self.saved.replace("abcdefghijklmnopqrst", "zzzzzzzzzzzzzzzzzzzz"))
            allowed.return_value = False
            with self.assertRaises(archives.BackupArchiveError):
                check()
            allowed.return_value = True
            instance.side_effect = ["first", "new"]
            with self.assertRaises(archives.BackupArchiveError):
                check()
            read.assert_not_called()
            instance.side_effect = ["first", "first", "new"]
            with self.assertRaises(archives.BackupArchiveError):
                check()
            read.assert_called_once()

    @unittest.skipUnless(sys.platform == "linux", "Linux mount IDs")
    def test_metadata_probe_on_an_isolated_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app").mkdir(mode=0o755)
            (root / "app").chmod(0o755)
            (root / "app/service.conf").write_text("private contents")
            (root / "app/service.conf").chmod(0o644)
            (root / "password.txt").write_text("private")
            (root / "app/symlink.conf").symlink_to(root / "password.txt")
            (root / "app/loop").symlink_to(root)
            os.mkfifo(root / "app/pipe.ini")
            (root / "app/old.cfg").touch()
            os.utime(root / "app/old.cfg", (100, 100))
            os.utime(root / "app/service.conf", (101, 101))
            # The fixture directory takes the place of /etc. Use the runner's
            # UID and mount as the synthetic root instead of requiring root.
            script = archives._MODIFIED_CONFIGS.replace("os.open('/etc',", f"os.open({tmp!r},").replace(
                "os.open('/',", f"os.open({tmp!r},").replace("info.st_uid != 0", "info.st_uid != os.getuid()")

            def scan():
                output = subprocess.check_output([sys.executable, "-ISB", "-c", script, "100",
                                                  str(Path("/proc/self/ns/pid").stat().st_ino)], timeout=4)
                self.assertNotIn(b"private", output)
                return archives._validate_files(output, 100)

            root.chmod(0o770)
            with self.assertRaises(subprocess.CalledProcessError):
                scan()
            root.chmod(0o700)
            result = scan()
            self.assertFalse(result["limited"])
            self.assertEqual([row["path"] for row in result["files"]], ["/etc/app/service.conf"])
            unit = root / "openvpn@client.service.d"
            unit.mkdir()
            unit.chmod(0o755)
            (unit / "override.conf").touch()
            (unit / "override.conf").chmod(0o644)
            # Writable by others: ignored unless it is a folder or a newer configuration file.
            for name, stamp in (("old.conf", 100), ("notes.txt", 101)):
                (unit / name).touch()
                (unit / name).chmod(0o664)
                os.utime(unit / name, (stamp, stamp))
            result = scan()
            self.assertFalse(result["limited"])
            self.assertEqual([row["path"] for row in result["files"]],
                             ["/etc/openvpn@client.service.d/override.conf", "/etc/app/service.conf"])
            os.utime(unit / "old.conf", (101, 101))
            limited = scan()
            self.assertTrue(limited["limited"])
            self.assertEqual(limited["files"], result["files"])
            (unit / "old.conf").unlink()
            unit.chmod(0o775)
            limited = scan()
            self.assertTrue(limited["limited"])
            self.assertEqual([row["path"] for row in limited["files"]], ["/etc/app/service.conf"])
            unit.chmod(0o755)
            for index in range(101):
                (root / f"demo-{index}.toml").touch(mode=0o644)
            result = scan()
            self.assertTrue(result["limited"])
            self.assertEqual(len(result["files"]), 100)

    def test_changed_files_rejects_malformed_guest_metadata_without_partial_rows(self):
        item = [125, "/etc/test.conf"]
        for invalid in ([item, item], [item, [125, "/etc/../private.cfg"]], [[126, "/etc/demo.log"]],
                        [[126, "/etc/.hidden.conf"]], [[123, "/etc/too-old.conf"]], [[True, "/etc/bad.conf"]],
                        [[10**20, "/etc/future.conf"]], [item, "bad"], [item] * 101):
            with self.assertRaises(ValueError):
                archives._validate_files(json.dumps({"files": invalid, "limited": False}), 123)
        unit = [[125, "/etc/systemd/system/openvpn@client.service.d/override.conf"]]
        self.assertEqual(archives._validate_files(json.dumps({"files": unit, "limited": False}), 123)["files"],
                         [{"path": unit[0][1], "modified": 125}])
        self.assertEqual(archives._validate_files('{"files":[],"limited":true}', 123),
                         {"timestamp": 123, "files": [], "limited": True})
        ahead = [[int(archives.time.time()) + 1800, "/etc/ahead.conf"], item]
        self.assertEqual(archives._validate_files(json.dumps({"files": ahead, "limited": False}), 123),
                         {"timestamp": 123, "files": [{"path": item[1], "modified": 125}], "limited": True})

    def test_package_history_checks_archive_identity_before_reading_the_lxc(self):
        current = self.saved + "ostype: debian\n"
        self.path.write_text(current)
        row = dict(self.row, ctime=123)
        with patch.object(archives, "_node", return_value="pve1"), patch.object(
                archives, "_pvesh") as pve, patch.object(lxc_files, "dpkg_since", return_value=[]) as read:
            pve.side_effect = [[row], self.saved]
            self.assertEqual(archives.package_history(100, "local", VOLUME), {"timestamp": 123, "events": []})
            read.assert_called_once_with(100, current, 123)
            read.reset_mock()
            for item, saved, conf in [
                (row, self.saved.replace("abcdefghijklmnopqrst", "zzzzzzzzzzzzzzzzzzzz"), current),
                (row, self.saved, current + "entrypoint: /app\n"),
                (row, self.saved, current.replace("debian", "alpine")),
                (row, self.saved, self.saved + "[snap]\nostype: ubuntu\n"),
                (dict(row, ctime=True), self.saved, current), (self.row, self.saved, current),
                (dict(row, ctime=10**14), self.saved, current),
            ]:
                self.path.write_text(conf)
                pve.side_effect = [[item], saved]
                with self.assertRaises(archives.BackupArchiveError):
                    archives.package_history(100, "local", VOLUME)
            read.assert_not_called()


class VmHistoryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(vm_journal.pve_mirror, PVE_DIR=str(root), QEMU_RUN_DIR=str(root), PROC_DIR=str(root)))
        self.enterContext(patch.multiple(archives, _LOCAL=root / "local", _node=lambda: "pve1"))
        self.path = root / "local/qemu-server/100.conf"
        self.path.parent.mkdir(parents=True)
        self.config = "meta: ctime=123,uid=abcdefghijklmnopqrst\nostype: l26\nagent: enabled=1\n[snap]\nagent: 0\n"
        self.path.write_text(self.config)
        self.pid = root / "100.pid"
        self.pid.write_text("73\n")
        self.stat = root / "73/stat"
        self.stat.parent.mkdir()
        self.stat.write_text("73 (kvm) S " + "0 " * 18 + "234\n")
        self.stat.with_name("cmdline").write_bytes(b"kvm\0-pidfile\0" + str(self.pid).encode() + b"\0")
        self.row = {"vmid": 100, "content": "backup", "volid": VM, "subtype": "qemu", "ctime": 123}
        self.pve = self.enterContext(patch.object(archives, "_pvesh"))
        self.probe = self.enterContext(patch.object(vm_journal, "bounded_run"))
        self.reply = {"exited": 1, "exitcode": 0, "out-data": "2026-12-27 17:00:00\n2026-12-27 18:00:00\n"
                      "2026-12-27 17:00:00 install before:all <none> 1\n2026-12-27 17:01:03 upgrade one:all 1 2\n"}
        self.probe.return_value = json.dumps(self.reply)

    def read(self, saved=None):
        self.pve.side_effect = [[self.row], saved or self.config]
        return archives.package_history(100, "local", VM, kind="qemu")

    def test_vm_file_history_checks_instance_and_metadata(self):
        def read(saved=None):
            self.pve.side_effect = [[self.row], saved or self.config]
            return archives.changed_files(100, "local", VM, kind="qemu")

        with self.assertRaises(archives.BackupArchiveError):
            read(self.config.replace("abcdefghijklmnopqrst", "zzzzzzzzzzzzzzzzzzzz"))
        for setting in ("agent: 0", "lock: backup", "ostype: win11"):
            self.path.write_text(self.config.replace("agent: enabled=1", setting))
            with self.assertRaises(archives.BackupArchiveError):
                read()
        self.path.write_text(self.config)
        self.probe.assert_not_called()
        payload = {"limited": True, "files": [[124, "/etc/site.conf"]]}
        self.reply["out-data"] = json.dumps(payload)
        self.probe.return_value = json.dumps(self.reply)
        self.assertEqual(read(), {"timestamp": 123, "limited": True,
                                  "files": [{"path": "/etc/site.conf", "modified": 124}]})
        self.assertEqual(self.probe.call_args.args[0],
                         ["/usr/sbin/qm", "guest", "exec", "100", "--timeout", "4", "--",
                          "/usr/bin/timeout", "-k", "1", "2", "/usr/bin/python3", "-ISB", "-c",
                          archives._MODIFIED_CONFIGS, "123", "qemu"])
        for bad in [{"out-truncated": 1}, {"exitcode": 1}, {"err-data": "secret"},
                    {"out-data": json.dumps({"limited": False, "files": [[124, "/etc/../private.cfg"]]})}]:
            self.probe.return_value = json.dumps({**self.reply, **bad})
            with self.assertRaisesRegex(archives.BackupArchiveError, "^File metadata unavailable$"):
                read()

        def restart(*args, **kwargs):
            self.stat.write_text(self.stat.read_text().replace("234", "235"))
            return json.dumps(self.reply)
        self.probe.side_effect = restart
        with self.assertRaises(archives.BackupArchiveError):
            read()
        self.probe.side_effect = None
        self.probe.reset_mock()
        self.pid.unlink()
        with self.assertRaises(archives.BackupArchiveError):
            read()
        self.probe.assert_not_called()

    def test_only_the_fixed_guest_read_with_the_verified_backup_time(self):
        self.assertEqual(self.read(), {"timestamp": 123, "events": [
            {"time": "2026-12-27 17:01:03", "action": "upgrade", "package": "one:all"}]})
        cmd = self.probe.call_args.args[0]
        self.assertEqual(cmd[:9], ["/usr/sbin/qm", "guest", "exec", "100", "--timeout", "4", "--", "/bin/sh", "-c"])
        self.assertEqual(cmd[10:], ["read", "/var/log/dpkg.log", "123"])
        self.assertIn("/etc/os-release", cmd[9])
        self.assertIn("tail -n 200", cmd[9])

    def test_archive_and_running_linux_vm_required_before_read(self):
        with self.assertRaises(archives.BackupArchiveError):
            self.read(self.config.replace("abcdefgh", "12345678"))
        with self.assertRaises(archives.BackupArchiveError):
            archives.package_history(100, "local", VOLUME, kind="qemu")
        for config in (self.config.replace("enabled=1", "enabled=0"),
                       self.config.replace("l26", "win11"), "lock: migrate\n" + self.config,
                       "template: 1\n" + self.config):
            self.path.write_text(config)
            with self.assertRaises(archives.BackupArchiveError):
                self.read()
        # A change between archive validation and the first QGA request.
        self.path.write_text("memory: 1024\n" + self.config)
        with self.assertRaises(lxc_files.Unavailable):
            vm_journal.dpkg_since(100, self.config, 123)
        self.path.write_text(self.config)
        self.pid.unlink()
        with self.assertRaises(archives.BackupArchiveError):
            self.read()
        self.probe.assert_not_called()

    def test_guest_distribution_is_checked_without_sourcing_os_release(self):
        # Exercise only the VM gate. Stub the shared dpkg read, never open host logs.
        release = self.path.parent / "release"
        command = lxc_files.dpkg_command(123, vm=True)
        command[2] = command[2].replace("/etc/os-release", '"$1"').replace(lxc_files._DPKG, "echo passed")
        command[4] = str(release)
        for os_id, accepted in (("ID=debian", True), ('ID="ubuntu"', True), ("ID=alpine", False),
                                ("ID=ubuntu\nID=debian", False), ("ID=$(echo ubuntu)", False)):
            release.write_text(os_id + "\n")
            result = subprocess.run(command, env={}, capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout), (0, "passed\n") if accepted else (1, ""))

    def test_partial_failed_or_replaced_guest_must_retry(self):
        for bad in [{"out-truncated": 1}, {"err-truncated": 1}, {"err-data": "secret"}, {"exitcode": 1},
                    {"exited": 0}, {"out-data": self.reply["out-data"].rstrip()}, {"out-data": "X" * 65537}]:
            self.probe.return_value = json.dumps({**self.reply, **bad})
            with self.assertRaisesRegex(archives.BackupArchiveError, "^Package history unavailable$"):
                self.read()

        def restart(*args, **kwargs):
            self.stat.write_text(self.stat.read_text().replace("234", "235"))
            return json.dumps(self.reply)

        self.probe.side_effect = restart
        with self.assertRaises(archives.BackupArchiveError):
            self.read()
        self.probe.side_effect = None
        self.probe.return_value = json.dumps(self.reply)
        self.assertEqual(len(self.read()["events"]), 1)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.config = "ostype: ubuntu\n"
        self.clock = "2026-12-27 17:00:00\n2026-12-27 18:00:00\n"
        self.enterContext(patch.object(Path, "read_text", return_value=self.config))
        self.instance = self.enterContext(patch.object(lxc_files, "_instance", return_value="same"))
        self.run = self.enterContext(patch.object(lxc_files, "bounded_run"))

    def read(self, text):
        self.run.return_value = text
        return lxc_files.dpkg_since(100, self.config, 1798387200)

    def test_only_recent_dpkg_actions_no_versions_or_untrusted_text(self):
        output = self.clock + """2026-12-27 17:00:00 install before:all <none> 1
2026-12-27 17:01:03 install one:all <none> 1
2026-12-27 17:01:04 upgrade libtwo++:amd64 2 3
2026-12-27 17:01:04 status installed libtwo++:amd64 3
2026-12-27 17:01:05 remove one:all 1 <none>
2026-12-27 17:01:06 purge one:all 1 <none>
2026-12-27 17:01:06 install <img> private
2026-12-27 18:00:01 remove future:all 1 <none>
"""
        events = self.read(output)
        self.assertEqual([x["action"] for x in events], ["install", "upgrade", "remove", "purge"])
        self.assertEqual(events[1], {"time": "2026-12-27 17:01:04", "action": "upgrade", "package": "libtwo++:amd64"})
        argv = self.run.call_args.args[0]
        self.assertEqual(argv[-2:], ["/var/log/dpkg.log", "1798387200"])
        self.assertEqual(argv[-6:-2], ["/bin/sh", "-c", lxc_files._DPKG, "read"])
        self.assertEqual(self.read(output), events)
        # A freshly rotated log contains no entries from the previous file.
        self.assertEqual(self.read(self.clock), [])

    def test_no_result_after_restart_or_config_change_or_unreadable_log(self):
        for bad in ("", "not a clock", self.clock + "\x00", self.clock + "x\n" * 201):
            with self.assertRaises(lxc_files.Unavailable):
                self.read(bad)
        self.run.reset_mock()
        with self.assertRaises(lxc_files.Unavailable):
            lxc_files.dpkg_since(100, "different", 123)
        self.run.assert_not_called()
        self.instance.side_effect = ["first", "second"]
        with self.assertRaises(lxc_files.Unavailable):
            self.read(self.clock)
        self.instance.side_effect = None
        with self.assertRaises(lxc_files.Unavailable):
            self.read(self.clock + "2026-12-27 17:01:03 install one:all <none> 1\n!\n")

    @unittest.skipUnless(subprocess.run(["date", "-d", "@0"], capture_output=True).returncode == 0, "GNU date")
    def test_script_keeps_the_last_200_actions_not_the_last_200_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "dpkg.log"
            rows = [f"2026-12-27 17:{n // 60:02}:{n % 60:02} upgrade pkg{n}:amd64 1 2" for n in range(250)]
            log.write_text("".join(row + "\n2026-12-27 17:59:59 status installed pkg:amd64 2\n" for row in rows))
            stamp = subprocess.run(["date", "-d", "2026-12-27 17:00:00", "+%s"], capture_output=True,
                                   text=True, check=True, env={"PATH": "/usr/bin:/bin"}).stdout.strip()
            output = subprocess.run(["/bin/sh", "-c", lxc_files._DPKG, "read", str(log), stamp],
                                    capture_output=True, text=True, check=True, env={}).stdout.splitlines()
            self.assertEqual(output[0], "2026-12-27 17:00:00")
            self.assertEqual(output[2:], rows[-200:])
            log.write_text("2026-12-27 17:00:01 status installed pkg:amd64 2\n")
            output = subprocess.run(["/bin/sh", "-c", lxc_files._DPKG, "read", str(log), stamp],
                                    capture_output=True, text=True, check=True, env={}).stdout.splitlines()
            self.assertEqual(len(output), 2)


class RouteTests(unittest.TestCase):
    """Compile the real route bodies/decorators without starting host services."""
    def setUp(self):
        log = patch.dict(sys.modules, access_log=Mock())
        log.start()
        self.addCleanup(log.stop)
        auth = types.ModuleType("auth_manager")
        auth.load_auth_config = lambda: {"enabled": True}
        auth.access_mode = lambda config=None: "password"
        auth.verify_token = lambda token: "tester" if token == "admin" else None
        auth.verify_token_full = lambda token: ("tester", token)
        auth.profile_for = lambda mode, username=None, scope=None: {
            "admin": "admin", "reader": "observer", "backup": "custom:guests:backup", "operator": "custom:guests:guests"
        }.get(scope)
        spec = importlib.util.spec_from_file_location("guest_backup_test_middleware", SCRIPTS / "jwt_middleware.py")
        middleware = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, auth_manager=auth):
            spec.loader.exec_module(middleware)
        self.app = Flask(__name__)
        self.service = Mock(return_value={"results": []})
        self.compare = Mock(return_value={"added": [], "removed": [], "modified": ["cores"]})
        self.status = Mock(return_value={"volid": VOLUME, "status": "deleted"})
        self.invalidate = Mock()
        self.packages = Mock(return_value={"timestamp": 123, "events": []})
        self.files = Mock(return_value={"timestamp": 123, "files": [], "limited": False})
        self.namespace = {"app": self.app, "changed_files": self.files, "package_history": self.packages, "g": g, "require_admin_scope": middleware.require_admin_scope,
                          "require_auth": middleware.require_auth, "compare_guest_backup": self.compare,
                          "request": request, "jsonify": jsonify, "BackupArchiveError": archives.BackupArchiveError,
                          "delete_guest_backups": self.service, "guest_backup_deletion_status": self.status,
                          "_vm_cache_invalidate": self.invalidate, "_vm_backups_cache": {}}
        source = ast.parse((SCRIPTS / "flask_server.py").read_text())
        wanted = {"api_delete_vm_backups", "api_vm_backup_deletion_status", "api_compare_vm_backup",
                  "api_backup_packages", "api_backup_changed_files", "_backup_history"}
        routes = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
        self.assertEqual(len(routes), len(wanted))
        exec(compile(ast.Module(body=routes, type_ignores=[]), "flask_server.py", "exec"), self.namespace)
        self.client = self.app.test_client()

    def test_file_history_requires_admin_and_accepts_only_the_archive_reference(self):
        url = f"/api/vms/100/backups/changed-files?storage=local&volid={VOLUME}"
        self.assertEqual(self.client.get(url).status_code, 401)
        for token in ("backup", "operator", "reader"):
            self.assertEqual(self.client.get(url, headers={"Authorization": "Bearer " + token}).status_code, 403)
        headers = {"Authorization": "Bearer admin"}
        for extra in ("&storage=other", "&path=/tmp", "&timestamp=123", "&kind=unknown"):
            self.assertEqual(self.client.get(url + extra, headers=headers).status_code, 400)
        self.assertEqual(self.client.head(url, headers=headers).status_code, 400)
        self.files.assert_not_called()
        response = self.client.get(url, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.files.assert_called_once_with(100, storage="local", volid=VOLUME)
        self.packages.assert_not_called()

    def test_vm_file_history_is_admin_only_and_never_takes_commands(self):
        url = f"/api/vms/100/backups/changed-files?storage=local&volid={VM}&kind=qemu"
        self.assertEqual(self.client.get(url).status_code, 401)
        for token in ("backup", "operator", "reader"):
            self.assertEqual(self.client.get(url, headers={"Authorization": "Bearer " + token}).status_code, 403)
        headers = {"Authorization": "Bearer admin"}
        for extra in ("&kind=qemu", "&command=id", "&path=/tmp", "&timestamp=123"):
            self.assertEqual(self.client.get(url + extra, headers=headers).status_code, 400)
        self.assertEqual(self.client.head(url, headers=headers).status_code, 400)
        self.files.assert_not_called()
        response = self.client.get(url, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.files.assert_called_once_with(100, storage="local", volid=VM, kind="qemu")

    def test_vm_package_history_is_admin_only_and_never_takes_commands(self):
        url = f"/api/vms/100/backups/packages?storage=local&volid={VM}&kind=qemu"
        self.assertEqual(self.client.get(url).status_code, 401)
        for token in ("backup", "operator", "reader"):
            self.assertEqual(self.client.get(url, headers={"Authorization": "Bearer " + token}).status_code, 403)
        headers = {"Authorization": "Bearer admin"}
        for extra in ("&kind=qemu", "&command=id", "&path=/tmp", "&timestamp=123"):
            self.assertEqual(self.client.get(url + extra, headers=headers).status_code, 400)
        self.assertEqual(self.client.head(url, headers=headers).status_code, 400)
        self.packages.assert_not_called()
        self.assertEqual(self.client.get(url, headers=headers).status_code, 200)
        self.packages.assert_called_once_with(100, storage="local", volid=VM, kind="qemu")

    def test_package_history_requires_admin_and_rejects_paths_dates_and_extra_arguments(self):
        url = f"/api/vms/100/backups/packages?storage=local&volid={VOLUME}"
        self.assertEqual(self.client.get(url).status_code, 401)
        for token in ("backup", "operator", "reader"):
            self.assertEqual(self.client.get(url, headers={"Authorization": "Bearer " + token}).status_code, 403)
        headers = {"Authorization": "Bearer admin"}
        for extra in ("&storage=other", "&path=/tmp", "&timestamp=123", "&kind=unknown"):
            self.assertEqual(self.client.get(url + extra, headers=headers).status_code, 400)
        self.assertEqual(self.client.head(url, headers=headers).status_code, 400)
        self.packages.assert_not_called()
        response = self.client.get(url, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.packages.assert_called_once_with(100, storage="local", volid=VOLUME)

    def test_routes_reject_unauthenticated_and_read_only_requests(self):
        for headers, status in (({}, 401), ({"Authorization": "Bearer reader"}, 403)):
            self.assertEqual(self.client.post("/api/vms/100/backups/delete", json={}, headers=headers).status_code, status)
            self.assertEqual(self.client.get("/api/vms/100/backups/delete-status?task=x", headers=headers).status_code, status)
            self.assertEqual(self.client.get("/api/vms/100/backups/compare", headers=headers).status_code, status)
        self.compare.assert_not_called()
        self.service.assert_not_called()
        self.status.assert_not_called()
        self.invalidate.assert_not_called()

    def test_second_volume_requires_both_parameters_and_backup_permission(self):
        url = f"/api/vms/100/backups/compare?volid={VOLUME}&storage=local&kind=lxc"
        pair = url + f"&target_storage=local&target_volid={OTHER}"
        headers = {"Authorization": "Bearer backup"}
        self.assertEqual(self.client.get(pair, headers={"Authorization": "Bearer operator"}).status_code, 403)
        for invalid in (url + "&target_storage=local", url + f"&target_volid={OTHER}",
                        pair + "&target_storage=local", pair + f"&target_volid={OTHER}"):
            self.assertEqual(self.client.get(invalid, headers=headers).status_code, 400)
        self.compare.assert_not_called()
        response = self.client.get(pair, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.compare.assert_called_once_with(100, volid=VOLUME, storage="local", kind="lxc",
                                             target_storage="local", target_volid=OTHER)
        self.invalidate.assert_not_called()

    def test_comparison_requires_backup_permission_one_volume_and_no_cache(self):
        url = f"/api/vms/100/backups/compare?volid={VOLUME}&storage=local&kind=lxc"
        self.assertEqual(self.client.get(url, headers={"Authorization": "Bearer operator"}).status_code, 403)
        headers = {"Authorization": "Bearer backup"}
        for extra in ("&kind=qemu", "&path=/tmp", "&volid=other"):
            self.assertEqual(self.client.get(url + extra, headers=headers).status_code, 400)
        self.compare.assert_not_called()
        response = self.client.get(url, headers=headers)
        self.assertEqual(response.json, self.compare.return_value)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.compare.assert_called_once_with(100, volid=VOLUME, storage="local", kind="lxc")
        self.compare.side_effect = archives.BackupArchiveError("Unavailable", 422)
        response = self.client.get(url, headers=headers)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.invalidate.assert_not_called()

    def test_admin_route_passes_payload_and_invalidates_even_after_errors(self):
        data = {"confirm": True, "backups": [{"storage": "local", "volid": VOLUME}]}
        headers = {"Authorization": "Bearer admin"}
        self.assertEqual(self.client.post("/api/vms/100/backups/delete", json=data, headers=headers).status_code, 200)
        self.service.assert_called_once_with(100, data)
        self.invalidate.assert_called_once_with(100, {})
        self.service.side_effect = archives.BackupArchiveError("protected", 409)
        self.assertEqual(self.client.post("/api/vms/100/backups/delete", json=data, headers=headers).status_code, 409)
        self.assertEqual(self.invalidate.call_count, 2)

    def test_poll_invalidates_only_after_completion(self):
        headers = {"Authorization": "Bearer admin"}
        self.status.return_value = {"status": "pending"}
        self.client.get("/api/vms/100/backups/delete-status?task=x", headers=headers)
        self.invalidate.assert_not_called()
        self.status.return_value = {"status": "deleted"}
        self.client.get("/api/vms/100/backups/delete-status?task=x", headers=headers)
        self.status.assert_called_with(100, "x")
        self.invalidate.assert_called_once_with(100, {})

    def test_runtime_module_is_shipped(self):
        self.assertIn('cp "$SCRIPT_DIR/guest_backup_archives.py" "$APP_DIR/usr/bin/"', (SCRIPTS / "build_appimage.sh").read_text())


if __name__ == "__main__":
    unittest.main()
