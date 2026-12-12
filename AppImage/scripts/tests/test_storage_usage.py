"""The storage analyzer never starts guests, changes data or follows guest mounts."""
from pathlib import Path
import json
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_usage as usage
import permissions

MOUNTS = ("1 2 0:1 / / rw - zfs pool rw\n"
          "3 1 0:1 /old /srv/pinned rw - zfs pool rw\n"
          "4 1 0:2 / /var/lib/docker rw - zfs store rw\n"
          "5 1 0:3 / /mnt/a\\040b rw - nfs remote rw\n"
          "6 1 0:4 / /var/lib/docker/tmp rw - overlay overlay rw\n")


class StorageUsage(unittest.TestCase):
    def setUp(self):
        self.target = Mock(return_value="lxc")
        self.state = Mock(return_value="running")
        self.disk = Mock(return_value=(40, 100))

    def analyze(self, kind, vmid):
        return usage.analyze(kind, vmid, self.target, self.state, self.disk)

    def test_only_admin_can_start_a_scan(self):
        rule = "/api/storage/analysis/<kind>/<int:vmid>"
        self.assertEqual(permissions.classify(rule, "POST"), "admin")
        for profile in ("operator", "observer", "operator_no_terminal"):
            self.assertFalse(permissions.allows(permissions.permissions_of(profile), "admin"))

    def test_no_probing_invalid_or_nonlocal_targets(self):
        with patch.object(usage, "_run") as run:
            for pair in (("lxc", 1), ("host", 104), ("qemu", 104), ("other", 0)):
                self.assertEqual(self.analyze(*pair), {"error": "target"})
            self.target.return_value = None
            self.assertEqual(self.analyze("lxc", 104), {"error": "target"})
            self.state.assert_not_called()
            run.assert_not_called()

    def test_stopped_guests_are_never_started(self):
        self.state.return_value = "stopped"
        with patch.object(usage, "_run") as run:
            self.assertEqual(self.analyze("lxc", 106), {"error": "stopped"})
            run.assert_not_called()

    def test_vm_uses_only_cached_agent_data(self):
        self.target.return_value = "qemu"
        with patch.object(usage, "_run") as run:
            self.assertEqual(self.analyze("qemu", 103), {"filesystem": {"used": 40, "total": 100}})
            self.disk.return_value = None
            self.assertEqual(self.analyze("qemu", 103), {"error": "agent"})
            run.assert_not_called()

    def scan_vm(self):
        return usage.analyze("qemu", 103, self.target, self.state, self.disk, scan_vm=True)

    def test_explicit_scan_uses_bounded_guest_commands_and_excludes_mounts(self):
        self.target.return_value = "qemu"

        def respond(host, argv, deadline, limit):
            self.assertEqual(host, 0)
            self.assertEqual(argv[:5], ["qm", "guest", "exec", "103", "--timeout"])
            self.assertEqual(argv[6:10], ["--", "/usr/bin/timeout", "-k", "1"])
            tool = argv[11]
            self.assertGreaterEqual(int(argv[10]), 1)
            self.assertGreater(deadline, time.monotonic())
            if tool == "/usr/bin/du":
                self.assertNotIn("--exclude=/lost+found", argv)
                self.assertIn("--exclude=/srv/pinned", argv)
                self.assertIn("--exclude=/mnt/a b", argv)
                self.assertEqual(argv[-2:], ["--", "/"])
            rows = {"/usr/bin/df": "disk 100 30 70 30% /\n",
                    "/usr/bin/cat": MOUNTS, "/usr/bin/docker": "",
                    "/usr/bin/du": "6\t/var\0" "6\t/\0"}
            return json.dumps({"exited": 1, "exitcode": 0, "out-data": rows[tool]})

        with patch.object(usage, "_run", side_effect=respond) as run:
            result = self.scan_vm()
            self.assertTrue(result["scanned"])
            self.assertEqual(result["filesystem"], {"used": 30720, "total": 102400})
            self.assertEqual(result["largest"], [{"path": "/var", "bytes": 6144}])
            self.assertEqual(run.call_count, 4)
            self.disk.assert_not_called()

    def test_explicit_scan_never_runs_on_the_wrong_or_stopped_guest(self):
        with patch.object(usage, "_run") as run:
            self.assertEqual(self.scan_vm(), {"error": "target"})
            self.target.return_value = "qemu"
            self.state.return_value = "stopped"
            self.assertEqual(self.scan_vm(), {"error": "stopped"})
            run.assert_not_called()

    def test_missing_agent_or_incomplete_output_falls_back_to_cache(self):
        self.target.return_value = "qemu"
        for reply in ("bad json", "[]", "{}", '{"exited":0}',
                      '{"exited":1,"exitcode":0,"out-truncated":1,"out-data":"d 100 30 70 30% /"}',
                      '{"exited":1,"exitcode":124,"out-data":"d 100 30 70 30% /"}'):
            with patch.object(usage, "_run", return_value=reply) as run:
                self.assertEqual(self.scan_vm(), {"cached_only": True, "filesystem": {"used": 40, "total": 100}})
                run.assert_called_once()
        self.disk.return_value = None
        with patch.object(usage, "_run", side_effect=usage.Unavailable):
            self.assertEqual(self.scan_vm(), {"error": "vmUnavailable"})

    def test_guest_output_and_command_limits(self):
        with patch.object(usage, "_run", return_value='{"exited":1,"exitcode":0,"out-data":"12345"}') as run:
            for name, seconds in (("id", 5), ("df", 0), ("du", 5)):
                with self.assertRaises(usage.Unavailable):
                    usage._vm_read(103, [name], time.monotonic() + seconds, 4)
            run.assert_called_once()

    def test_only_one_walk_at_a_time_and_cleanup_after_failure(self):
        with usage._scan_lock:
            self.assertEqual(self.analyze("host", 0), {"error": "busy"})
        with patch.object(usage, "_run", side_effect=usage.Unavailable):
            self.assertEqual(self.analyze("host", 0), {"error": "unavailable"})
        self.assertFalse(usage._scan_lock.locked())

    def test_exclude_same_device_bind_and_nas_and_identify_split_store(self):
        def answer(vmid, argv, deadline, limit):
            self.assertEqual(vmid, 123)
            if argv[0] == "df":
                return "/dev/root 500 400 100 80% /\n"
            if argv[0] == "cat":
                return MOUNTS
            if argv[0] == "docker":
                if "info" in argv:
                    return "/var/lib/docker\n"
                return ('{"Type":"Images","Reclaimable":"1.2GB (65%)"}\n'
                        '{"Type":"Build Cache","Reclaimable":"30MB (99%)"}\n'
                        '{"Type":"Local Volumes","Reclaimable":"9GB (90%)"}\n')
            self.assertEqual(argv[0], "du")
            for path in ("/var/lib/docker", "/mnt/a b", "/srv/pinned"):
                self.assertIn("--exclude=" + path, argv)
            self.assertNotIn("--exclude=/var/lib/docker/tmp", argv)
            return ("3\t/root\0" "9\t/root/private\0" "2\t/etc\0" "300\t/var\0"
                    "200\t/var/lib/containerd\0" "31\t/var/cache/apt/archives\0"
                    "99\t/var/lib/docker\0" "400\t/\0")
        with patch.object(usage, "_run", side_effect=answer):
            report = self.analyze("lxc", 123)
        self.assertTrue(report["split_store"])
        self.assertEqual(report["filesystem"]["used"], 400 * 1024)
        self.assertEqual(report["sizes"], {"/var/lib/containerd": 200 * 1024,
                                           "/var/cache/apt/archives": 31 * 1024})
        self.assertEqual([x["path"] for x in report["largest"]], ["/var", "/root", "/etc"])
        self.assertEqual(report["docker"], {"images": "1.2GB", "build": "30MB"})
        self.assertNotIn("private", str(report))

    def test_host_owned_ext4_recovery_directory_does_not_break_lxc_breakdown(self):
        def answer(vmid, argv, deadline, limit):
            if argv[0] == "df":
                return "disk 100 30 70 30% /"
            if argv[0] == "cat":
                return MOUNTS
            if argv[0] == "du":
                if vmid and "--exclude=/lost+found" not in argv:
                    raise usage.Unavailable
                self.assertEqual("--exclude=/lost+found" in argv, bool(vmid))
                return "21\t/usr\0" "30\t/\0"
            raise usage.Unavailable
        with patch.object(usage, "_run", side_effect=answer):
            for kind, vmid in (("lxc", 123), ("host", 0)):
                self.assertEqual(self.analyze(kind, vmid)["largest"], [{"path": "/usr", "bytes": 21504}])

    def test_no_split_store_warning_on_an_unverified_docker_root_or_empty_containerd(self):
        for docker, size in (([usage.Unavailable], 10), (["/var/lib/docker", ""], 0)):
            values = ["root 150 100 50 67% /", MOUNTS, *docker,
                      f"{size}\t/var/lib/containerd\0" "100\t/\0"]
            with patch.object(usage, "_run", side_effect=values):
                self.assertFalse(self.analyze("host", 0).get("split_store"))

    def test_nested_mounts_use_path_components_and_the_table_is_bounded(self):
        self.assertTrue(usage._external("/srv/pinned/a/b/c", {"/srv/pinned"}))
        self.assertFalse(usage._external("/srv/pinned2/cache", {"/srv/pinned"}))
        extra = "".join(f"1 2 0:1 / /m{i} rw - zfs pool rw\n" for i in range(8200))
        with self.assertRaises(usage.Unavailable):
            usage._mounts(MOUNTS + extra)

    def test_do_not_walk_without_a_mount_table(self):
        for table in ("", "short", MOUNTS.splitlines()[1]):
            with patch.object(usage, "_run", side_effect=["root 500 300 200 60% /", table]) as run:
                self.assertEqual(self.analyze("host", 0), {"filesystem": {"used": 307200, "total": 512000}})
                self.assertEqual(run.call_count, 2)

    def test_unavailable_tools_keep_the_disk_totals(self):
        with patch.object(usage, "_run", side_effect=["root 150 100 50 67% /", MOUNTS,
                                                    usage.Unavailable, usage.Unavailable]):
            data = self.analyze("host", 0)
        self.assertEqual(data["filesystem"]["total"], 153600)
        self.assertNotIn("largest", data)

    def test_no_invented_zeroes_or_arbitrary_docker_text(self):
        for output in ("", "root ??? 10 5 1% /", "fake 1 5 2 100% /", "a 100 50 50 50% /dev"):
            with self.assertRaises(usage.Unavailable):
                usage._df(output)
        self.assertEqual(usage._docker_estimates('[]\nnot-json\n{"Type":"Images","Reclaimable":"error"}'), {})
        with self.assertRaises(usage.Unavailable):
            usage._breakdown("3\t/usr\0", set())

    def test_output_size_and_time_are_bounded(self):
        self.assertEqual(usage._run(0, ["printf", "ok"], time.monotonic() + 2), "ok")
        with self.assertRaises(usage.Unavailable):
            usage._run(0, ["printf", "oversized"], time.monotonic() + 2, limit=1)
        with self.assertRaises(usage.Unavailable):
            usage._run(0, ["sleep", "3"], time.monotonic() + 0.1)
        with self.assertRaises(usage.Unavailable):
            usage._run(0, ["false"], time.monotonic() + 2)

    @unittest.skipUnless(sys.platform == "linux", "Linux du")
    def test_real_du_skips_same_device_directory_with_glob_in_its_name(self):
        with tempfile.TemporaryDirectory() as root:
            top = Path(root)
            skip = ("data[1]", "data*", "data?", r"data\1", "data[")
            keep = ("data", "data1", "kept")
            for name in (*keep, *skip):
                (top / name).mkdir()
                (top / name / "file").write_bytes(b"x" * 8192)
            (top / "link").symlink_to(top / "data")
            excluded = usage._excludes({str(top / name) for name in skip})
            raw = usage._run(0, ["du", "-kx", "--null", "--max-depth=4", *excluded, "--", root],
                             time.monotonic() + 3)
            for name in keep:
                self.assertIn(str(top / name) + "\0", raw)
            for name in skip:
                self.assertNotIn(str(top / name) + "\0", raw)
            self.assertNotIn("link", raw)


if __name__ == "__main__":
    unittest.main()
