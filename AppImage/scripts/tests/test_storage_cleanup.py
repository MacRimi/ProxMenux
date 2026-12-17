"""Cleanup may only run a confirmed, bounded operation against the same target."""
import json
from pathlib import Path
import sys
import tempfile
import time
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
        self.machine = "0123456789abcdef0123456789abcdef"
        self.engine = "engine1 /var/lib/docker"
        self.state = "running"
        self.fail_command = None
        self.link = None
        self.journal = ""
        self.journal_probe = None
        self.log2ram = False
        self.no_docker = False
        self.guest = "lxc"
        self.enterContext(patch.dict(clean._pending, clear=True))
        self.original_identity = clean._identity
        self.original_run = clean.usage._run
        self.identity = self.enterContext(patch.object(clean, "_identity", return_value="guest1"))
        self.runner = self.enterContext(patch.object(clean.usage, "_run", side_effect=self.run_command))

    def run_command(self, vmid, args, deadline, limit):
        vm = args[0] == "qm"
        if vm:
            self.assertEqual(args[:4], ["qm", "guest", "exec", "101"])
            self.assertIn("/usr/bin/timeout", args)
            args = args[args.index("/usr/bin/env"):]
        self.assertEqual(args[:2], ["/usr/bin/env", "-i"])
        if args[5] == "/bin/sh":
            self.assertEqual(args[6], "-c")
            self.assertEqual(args[8], "sh")
            if "builder" in args[9:]:
                self.assertIn("BUILDX_CONFIG=", args[7])
                self.assertIn("mktemp -d /run/", args[7])
            else:
                self.assertTrue(vm)
                self.assertEqual(args[7], 'exec "$@" >/dev/null 2>&1')
            args = args[:5] + args[9:]
        command = [args[5].split("/")[-1], *args[6:]]
        answer = self.fake(command)
        if vm:
            return json.dumps({"exited": 1, "exitcode": 0, **({"out-data": answer} if answer else {})})
        return answer

    def fake(self, cmd):
        if cmd in clean._COMMANDS.values():
            self.writes.append(cmd)
            if cmd == self.fail_command:
                raise clean.Unavailable
            return ""
        if cmd[0] == "df":
            return f"/dev/root 500 250 {230 if self.writes else 200} 50% /\n"
        if cmd[0] == "cat":
            if cmd[1] == "/etc/machine-id":
                return self.machine + "\n"
            return self.table if cmd[1].endswith("mountinfo") else self.boot
        if cmd[0] == "realpath":
            def resolve(path):
                if self.log2ram and path == "/var/log/journal":
                    return "/var/hdd.journal"
                return "/elsewhere" if self.link == path else path.replace("/var/run/", "/run/")
            return "\n".join(map(resolve, cmd[2:]))
        if cmd[0] == "readlink":
            return "/var/hdd.journal" if self.log2ram else "/untrusted"
        if cmd[0] == "sh":
            self.assertEqual(cmd[-1], clean._VOLATILE)
            return self.journal_probe if self.journal_probe is not None else "\n".join(cmd[-2:])
        if cmd[0] == "test" and cmd[-1] == "/usr/bin/docker" and self.no_docker:
            raise clean.Unavailable
        if cmd[0] == "find":
            return self.journal if cmd[1] != "/run/log/journal" else ""
        if cmd[0] == "date":
            return str(int(time.time() * 1_000_000))
        if cmd[0] == "docker" and "info" in cmd:
            return self.engine
        return {"test": "", "du": "12 /var/cache/apt/archives"}[cmd[0]]

    def call(self, body, actor="admin", kind="host", vmid=0):
        return clean.cleanup(kind, vmid, body, actor, lambda _: self.guest, lambda *_: self.state)

    def test_missing_docker_does_not_block_apt_or_expand_consent(self):
        self.no_docker = True
        body = {"actions": ["images", "apt", "builder"]}
        preview = self.call(body)
        self.assertEqual(preview["unavailable"], {"images": "unsupported", "builder": "unsupported"})
        self.assertEqual(preview["estimates"], {"apt": 12288})
        self.assertEqual(self.call(dict(body, confirm=preview["token"])), {"error": "changed"})
        preview = self.call(body)
        self.no_docker = False
        self.assertEqual(self.call({"actions": ["apt"], "confirm": preview["token"]})["results"], {"apt": "ok"})
        self.assertEqual(self.writes, [clean._COMMANDS["apt"]])

    def test_host_log2ram_only_allows_the_exact_local_layout(self):
        self.log2ram = True
        self.table += "2 1 0:4 / /var/log rw - tmpfs log2ram rw\n"
        body = {"actions": ["journal"]}
        preview = self.call(body)
        self.assertIn("token", preview)
        self.assertTrue(any("/var/hdd.journal" in call.args[1] and "/usr/bin/find" in call.args[1]
                            for call in self.runner.call_args_list))
        self.assertNotIn("token", self.call(body, kind="lxc", vmid=101))
        self.table += "3 1 0:5 / /var/hdd.journal rw - nfs remote rw\n"
        self.assertNotIn("token", self.call(body))
        self.assertEqual(self.call(dict(body, confirm=preview["token"])), {"error": "changed"})
        self.assertFalse(self.writes)

    def test_journal_links_never_redirect_the_vacuum_or_block_apt(self):
        body = {"actions": ["journal", "apt"]}
        token = self.call(body)["token"]
        self.journal_probe = "/var/log/journal\nlink\n/run/log/journal\n"
        preview = self.call(body)
        self.assertEqual(preview["unavailable"], {"journal": "shared"})
        self.assertEqual(list(preview["estimates"]), ["apt"])
        self.assertEqual(self.call(dict(body, confirm=token)), {"error": "changed"})
        self.assertFalse(self.writes)
        self.journal_probe = "/run/log/journal\n"
        self.assertIn("token", self.call({"actions": ["journal"]}))
        self.journal_probe = ""
        self.assertNotIn("token", self.call({"actions": ["journal"]}))

    def test_journal_confirms_only_the_machine_previewed(self):
        body = {"actions": ["journal"]}
        for kind, vmid in (("host", 0), ("lxc", 101), ("qemu", 101)):
            self.guest = kind
            token = self.call(body, kind=kind, vmid=vmid)["token"]
            self.machine = self.machine[::-1]
            self.assertEqual(self.call(dict(body, confirm=token), kind=kind, vmid=vmid), {"error": "changed"})
        self.assertFalse(self.writes)

    def test_bad_machine_id_cannot_expand_the_journal_scope_or_block_apt(self):
        for self.machine in ("", "uninitialized", "0" * 32, "../remote", "*" * 32, "f" * 33):
            preview = self.call({"actions": ["journal", "apt"]})
            self.assertEqual(preview["unavailable"], {"journal": "unsupported"})
            self.assertEqual(list(preview["estimates"]), ["apt"])
        self.journal_probe = "/run/log/journal\n"
        self.assertIn("token", self.call({"actions": ["journal"]}))

    @unittest.skipUnless(sys.platform == "linux", "GNU find and stat")
    def test_real_journal_preview_matches_default_vacuum_directories(self):
        # Exercise the actual metadata query. Never run journalctl on the test host.
        with tempfile.TemporaryDirectory() as tmp:
            persistent, runtime = Path(tmp) / "persistent", Path(tmp) / "runtime"
            self.enterContext(patch.object(clean, "_VOLATILE", str(runtime)))
            self.enterContext(patch.object(clean, "_JOURNAL", str(persistent)))
            old = (int(time.time()) - 40 * 86400) * 1000000
            name = f"system@{'c'*32}-{'1'*16}-{old:016x}.journal"
            local = (self.machine, "01234567-89AB-CDEF-0123-456789ABCDEF")
            foreign = ("b" * 32, "FEDCBA98-7654-3210-FEDC-BA9876543210")
            eligible = []
            for root in (persistent, runtime):
                for sub in ("", *local, *foreign, "remote", self.machine + ".ns", "g" * 32, self.machine + "/nested"):
                    archive = root / sub / name
                    archive.parent.mkdir(parents=True, exist_ok=True)
                    archive.write_bytes(b"x" * 8192)
                    if not sub or sub in local or (root == runtime and sub in foreign):
                        eligible.append(archive)

            def preview():
                return self.call({"actions": ["journal"]})["estimates"]["journal"]

            self.runner.side_effect = lambda vmid, args, end, limit: (
                self.original_run(vmid, args, end, limit) if args[5] in ("/usr/bin/find", "/usr/bin/sh")
                else self.run_command(vmid, args, end, limit))
            self.assertEqual(preview(), sum(path.stat().st_blocks * 512 for path in eligible))
            for path in eligible:
                path.unlink()
            self.assertEqual(preview(), 0)
            self.assertFalse(self.writes)

    def test_docker_config_does_not_block_buildx(self):
        body = {"actions": ["builder"]}
        body["confirm"] = self.call(body)["token"]
        self.assertEqual(self.call(body)["results"], {"builder": "ok"})
        docker = next(c.args[1] for c in self.runner.call_args_list if "/usr/bin/docker" in c.args[1] and "info" in c.args[1])
        self.assertIn("DOCKER_CONFIG=/nonexistent", docker)
        builder = next(c.args[1] for c in self.runner.call_args_list if "builder" in c.args[1])
        self.assertIn("/bin/sh", builder)
        self.link = "/nonexistent"
        self.assertNotIn("token", self.call({"actions": ["builder"]}))

    def test_estimate_uses_archive_head_and_oldest_timestamp_not_just_mtime(self):
        now = int(time.time())
        recent = now - 2 * 86400
        old = now - 40 * 86400

        def archive(head, ctime=recent, atime=recent, mtime=recent, birth=0):
            return (f"system@{'a'*32}-{'1'*16}-{head*1000000:016x}.journal\0"
                    f"8 {ctime} {atime} {mtime} {birth}\0")

        self.journal = (archive(old) + archive(recent) + archive(recent, ctime=old) +
                        archive(recent, atime=old) + archive(recent, mtime=old) + archive(recent, birth=old) +
                        f"system.journal\x008 {old} {old} {old} 0\0")
        self.assertEqual(self.call({"actions": ["journal"]})["estimates"]["journal"], 5 * 8 * 512)
        self.journal = f"system@{old*1000000:016x}-{'f'*16}.journal~\x008 {recent} {recent} {recent} 0\0"
        self.assertEqual(self.call({"actions": ["journal"]})["estimates"]["journal"], 8 * 512)
        self.journal = "incomplete metadata"
        self.assertIsNone(self.call({"actions": ["journal"]})["estimates"]["journal"])

    def test_large_prune_uses_exit_status_and_does_not_skip_the_next_action(self):
        body = {"actions": ["images", "apt"]}
        body["confirm"] = self.call(body)["token"]
        self.assertEqual(self.call(body)["results"], {"images": "ok", "apt": "ok"})
        for call in self.runner.call_args_list:
            if "prune" in call.args[1]:
                self.assertIsNone(call.args[3])

    def test_discard_still_checks_exit_status_and_leaves_reads_bounded(self):
        data = [sys.executable, "-c", 'import sys; sys.stdout.write("x"*400000); sys.exit(int(sys.argv[1]))']
        self.assertEqual(self.original_run(0, data + ["0"], time.monotonic() + 5, None), "")
        with self.assertRaises(clean.Unavailable):
            self.original_run(0, data + ["1"], time.monotonic() + 5, None)
        with self.assertRaises(clean.Unavailable):
            self.original_run(0, data + ["0"], time.monotonic() + 5)

    def test_mid_cleanup_lock_keeps_results_and_explains_remaining_steps(self):
        body = {"actions": ["apt", "journal", "builder"]}
        body["confirm"] = self.call(body, kind="lxc", vmid=101)["token"]
        self.identity.side_effect = ["guest1", "guest1", clean.Locked(), clean.Locked()]
        result = self.call(body, kind="lxc", vmid=101)
        self.assertEqual(result["results"], {"apt": "ok", "journal": "skipped", "builder": "skipped"})
        self.assertEqual(result["reasons"], {"journal": "locked", "builder": "previous"})
        self.assertEqual(self.writes, [clean._COMMANDS["apt"]])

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
            self.assertEqual(preview["estimates"], {"apt": 12288, "journal": 0, "images": None, "builder": None})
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
            config.return_value = b"cores: 2\n[old]\nlock: snapshot\n"
            body = {"actions": ["apt"]}
            token = self.call(body, kind="qemu", vmid=101)["token"]
            config.return_value = b"lock: backup\n"
            self.assertEqual(self.call(body, kind="qemu", vmid=101), {"error": "locked"})
            body["confirm"] = token
            self.assertEqual(self.call(body, kind="qemu", vmid=101), {"error": "locked"})
            self.assertEqual(self.call(body, kind="qemu", vmid=101), {"error": "changed"})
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
                             ("/var/lib/apt/lists/partial", "apt"),
                             ("/var/log/journal/saved", "journal"), ("/run/docker.sock", "images"),
                             ("/var/lib", "builder"), ("/run", "builder")):
            self.table = root
            body = {"actions": [action]}
            body["confirm"] = self.call(body)["token"]
            self.table += f"2 1 0:1 /shared {path} rw - ext4 root rw\n"
            self.assertEqual(self.call(body), {"error": "changed"})
        self.table = root
        self.link = "/var/cache/apt/archives"
        self.assert_shared("apt")
        self.assertFalse(self.writes)

    def assert_shared(self, action, **kwargs):
        preview = self.call({"actions": [action]}, **kwargs)
        self.assertEqual(preview["unavailable"], {action: "shared"})
        self.assertNotIn("token", preview)

    def test_lxc_must_not_share_host_run_even_as_a_whole_tmpfs(self):
        self.table += "2 1 0:44 / /run rw - tmpfs tmpfs rw\n"
        with patch.object(clean.os, "stat") as stat:
            stat.return_value.st_dev = clean.os.makedev(0, 44)
            for action in ("journal", "images", "builder"):
                self.assert_shared(action, kind="lxc", vmid=101)
        self.assertFalse(self.writes)

    def test_incomplete_mount_metadata_cannot_authorize_cleanup(self):
        body = {"actions": ["journal"]}
        token = self.call(body)["token"]
        self.table += "2 1 0:44 / /var/log rw opt opt opt -\n"
        self.assertEqual(self.call(body), {"error": "unavailable"})
        self.assertEqual(self.call(dict(body, confirm=token)), {"error": "unavailable"})
        self.assertFalse(self.writes)

    def test_docker_store_symlinks_are_refused(self):
        for self.link in ("/var/lib/docker", "/var/lib/containerd"):
            self.assert_shared("images")

    def test_no_retry_after_indeterminate_result(self):
        body = {"actions": ["apt", "journal", "images"]}
        body["confirm"] = self.call(body)["token"]
        self.fail_command = clean._COMMANDS["journal"]
        result = self.call(body)
        self.assertEqual(result["results"], {"apt": "ok", "journal": "unknown", "images": "skipped"})
        self.assertEqual(result["reasons"], {"images": "previous"})
        self.assertEqual(self.call(body), {"error": "changed"})
        self.assertEqual(len(self.writes), 2)

    def test_scan_and_cleanup_are_serialized(self):
        with clean.usage._scan_lock:
            self.assertEqual(self.call({"actions": ["apt"]}), {"error": "busy"})
        self.runner.assert_not_called()
