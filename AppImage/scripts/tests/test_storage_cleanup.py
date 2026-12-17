"""Cleanup may only run a confirmed, bounded operation against the same target."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_cleanup as clean
import permissions


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.writes = []
        self.table = "1 2 0:1 / / rw - ext4 root rw\n"
        self.boot = "original"
        self.engine = "engine1 /var/lib/docker"
        self.state = "running"
        self.fail = None
        self.link = None
        self.guest = "lxc"
        self.enterContext(patch.dict(clean._pending, clear=True))
        self.original_identity = clean._identity
        self.identity = self.enterContext(patch.object(clean, "_identity", return_value="guest1"))
        self.runner = self.enterContext(patch.object(clean.usage, "_run", side_effect=self.run_command))

    def run_command(self, vmid, args, deadline, limit):
        vm = args[0] == "qm"
        if vm:
            self.assertEqual(args[:4], ["qm", "guest", "exec", "101"])
            self.assertIn("/usr/bin/timeout", args)
            args = args[args.index("/usr/bin/env"):]
        self.assertEqual(args[:2], ["/usr/bin/env", "-i"])
        command = [args[5].split("/")[-1], *args[6:]]
        answer = self.fake(command)
        if vm:
            return json.dumps({"exited": 1, "exitcode": 0, **({"out-data": answer} if answer else {})})
        return answer

    def fake(self, cmd):
        if cmd in clean._COMMANDS.values():
            self.writes.append(cmd)
            if cmd == self.fail:
                raise clean.Unavailable
            return ""
        if cmd[0] == "df":
            return f"/dev/root 500 250 {230 if self.writes else 200} 50% /\n"
        if cmd[0] == "cat":
            return self.table if cmd[1].endswith("mountinfo") else self.boot
        if cmd[0] == "realpath":
            return "/elsewhere" if self.link == cmd[-1] else cmd[-1].replace("/var/run/", "/run/")
        if cmd[0] == "docker" and "info" in cmd:
            return self.engine
        return {"test": "", "du": "12 /var/cache/apt/archives", "find": "8\n4\n"}[cmd[0]]

    def call(self, body, actor="admin", kind="host", vmid=0):
        return clean.cleanup(kind, vmid, body, actor, lambda _: self.guest, lambda *_: self.state)

    def test_permission_and_strict_input(self):
        rule = "/api/storage/cleanup/<kind>/<int:vmid>"
        self.assertEqual(permissions.classify(rule, "POST"), "admin")
        for actions in (None, [], ["apt"] * 2, ["volume"], ["--all"], ["apt", {}], "apt"):
            self.assertEqual(self.call({"actions": actions}), {"error": "invalid"})
        for extra in ({"confirm": True}, {"path": "/tmp"}, {"confirm": None}):
            self.assertEqual(self.call(dict(actions=["apt"], **extra)), {"error": "invalid"})
        self.runner.assert_not_called()

    def test_preview_and_one_time_confirm(self):
        for kind, vmid in (("host", 0), ("lxc", 101), ("qemu", 101)):
            self.guest = kind
            self.writes.clear()
            body = {"actions": ["apt", "journal", "images", "builder"]}
            preview = self.call(body, kind=kind, vmid=vmid)
            self.assertEqual(preview["estimates"], {"apt": 12288, "journal": 6144, "images": None, "builder": None})
            self.assertFalse(self.writes)
            body["confirm"] = preview["token"]
            result = self.call(body, kind=kind, vmid=vmid)
            self.assertEqual(result["after"] - result["before"], 30 * 1024)
            self.assertEqual(result["results"], dict.fromkeys(body["actions"], "ok"))
            self.assertEqual(self.call(body, kind=kind, vmid=vmid), {"error": "changed"})
            self.assertEqual(len(self.writes), 4)
            self.assertEqual(self.writes[0][-1], "clean")
            self.assertEqual(self.writes[1], ["journalctl", "--vacuum-time=30d"])
            for cmd, category in zip(self.writes[2:], ["image", "builder"]):
                self.assertEqual(cmd, ["docker", "--host=unix:///var/run/docker.sock", category, "prune", "--force"])

    def test_consent_binding(self):
        for kw in ({"actor": "another"}, {"kind": "lxc", "vmid": 101}, {}):
            token = self.call({"actions": ["apt"]})["token"]
            self.assertEqual(self.call({"actions": ["apt" if kw else "journal"], "confirm": token}, **kw),
                             {"error": "changed"})
        self.assertFalse(self.writes)

    def test_expired_preview(self):
        with patch.object(clean.time, "monotonic", return_value=200):
            token = self.call({"actions": ["apt"]})["token"]
        with patch.object(clean.time, "monotonic", return_value=321):
            self.assertEqual(self.call({"actions": ["apt"], "confirm": token}), {"error": "changed"})
        self.assertFalse(self.writes)

    def test_changed_boot_or_engine_or_guest(self):
        for key in ("boot", "engine", "identity"):
            body = {"actions": ["images"]}
            body["confirm"] = self.call(body)["token"]
            if key == "identity":
                self.identity.return_value = "guest2"
            else:
                setattr(self, key, "new" + getattr(self, key))
            self.assertEqual(self.call(body), {"error": "changed"})
        self.assertFalse(self.writes)

    def test_restarted_or_locked_guest_invalidates_the_preview(self):
        with patch.object(clean, "_identity", self.original_identity), \
                patch.object(Path, "read_bytes", return_value=b"cores: 2") as config, \
                patch.object(Path, "read_text", return_value="321") as pid, \
                patch.object(clean.usage.guest_exec, "status", return_value=(True, "321")) as lxc:
            for kind in ("lxc", "qemu"):
                self.guest = kind
                body = {"actions": ["apt"]}
                body["confirm"] = self.call(body, kind=kind, vmid=101)["token"]
                if kind == "lxc":
                    lxc.return_value = (True, "322")
                else:
                    pid.return_value = "322"
                self.assertEqual(self.call(body, kind=kind, vmid=101), {"error": "changed"})
            config.return_value = b"lock: backup\n"
            self.assertEqual(self.call({"actions": ["apt"]}, kind="qemu", vmid=101), {"error": "unavailable"})
        self.assertFalse(self.writes)

    def test_guest_must_be_running_local_and_correct_type(self):
        body = {"actions": ["apt"]}
        for kind, vmid in (("qemu", 101), ("lxc", 0), ("host", 101), ("remote", 101)):
            self.assertEqual(self.call(body, kind=kind, vmid=vmid), {"error": "target"})
        self.state = "stopped"
        self.assertEqual(self.call(body, kind="lxc", vmid=101), {"error": "stopped"})
        self.runner.assert_not_called()

    def test_bind_mounts_and_symlinks_refused_even_after_preview(self):
        root = self.table
        for path, action in (("/var/cache", "apt"), ("/var/cache/apt/archives/foo", "apt"),
                             ("/var/log/journal/saved", "journal"), ("/run/docker.sock", "images"),
                             ("/var/lib", "builder"), ("/run", "builder")):
            self.table = root
            body = {"actions": [action]}
            body["confirm"] = self.call(body)["token"]
            self.table += f"2 1 0:1 /shared {path} rw - ext4 root rw\n"
            self.assertEqual(self.call(body), {"error": "changed"})
        self.table = root
        self.link = "/var/cache/apt/archives"
        self.assertEqual(self.call({"actions": ["apt"]}), {"error": "unsupported"})
        self.assertFalse(self.writes)

    def test_lxc_must_not_share_host_run_even_as_a_whole_tmpfs(self):
        self.table += "2 1 0:44 / /run rw - tmpfs tmpfs rw\n"
        with patch.object(clean.os, "stat") as stat:
            stat.return_value.st_dev = clean.os.makedev(0, 44)
            for action in ("journal", "images", "builder"):
                self.assertEqual(self.call({"actions": [action]}, kind="lxc", vmid=101), {"error": "unsupported"})
        self.assertFalse(self.writes)

    def test_docker_store_symlinks_are_refused(self):
        for self.link in ("/var/lib/docker", "/var/lib/containerd"):
            self.assertEqual(self.call({"actions": ["images"]}), {"error": "unsupported"})

    def test_no_retry_after_indeterminate_result(self):
        body = {"actions": ["apt", "journal", "images"]}
        body["confirm"] = self.call(body)["token"]
        self.fail = clean._COMMANDS["journal"]
        self.assertEqual(self.call(body)["results"], {"apt": "ok", "journal": "unknown", "images": "skipped"})
        self.assertEqual(self.call(body), {"error": "changed"})
        self.assertEqual(len(self.writes), 2)

    def test_scan_and_cleanup_are_serialized(self):
        with clean.usage._scan_lock:
            self.assertEqual(self.call({"actions": ["apt"]}), {"error": "busy"})
        self.runner.assert_not_called()
