"""On-demand guest file previews. No host paths or real guests are used."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from unittest.mock import patch

from flask import Flask, g, jsonify, request

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import jwt_middleware as auth  # noqa: E402
import lxc_files as files  # noqa: E402
from test_access_modes import functions  # noqa: E402

ROUTE = "/api/lxc/<int:vmid>/files"
URL = "/api/lxc/301/files"


def task(kind="vzdump", vmid=301, start=1000, end=1020):
    return f"UPID:host:ABC:123:{start:08X}:{kind}:{vmid}:private@realm: {end:08X} private status\n".encode()


class PreviewTests(unittest.TestCase):
    def setUp(self):
        scope = functions(SCRIPTS / "flask_server.py", "api_lxc_files", "_guest_preview", g=g, request=request, jsonify=jsonify)
        app = Flask(__name__)
        app.add_url_rule(ROUTE, view_func=auth.require_admin_scope(scope["api_lxc_files"]))
        self.client = app.test_client()
        self.identity = self.enterContext(patch.object(auth, "request_identity"))
        self.identity.return_value = ("password", auth._identity("example", "admin"), None)
        self.enterContext(patch("access_log.refused"))
        self.index = Path(self.enterContext(tempfile.TemporaryDirectory())) / "index"
        self.enterContext(patch.object(files.pve_task_context, "INDEX", self.index))
        self.instance = self.enterContext(patch.object(files, "_instance", return_value="token"))
        self.probe = self.enterContext(patch.object(files, "bounded_run", return_value="/etc/hosts\n"))

    def test_only_a_signed_in_administrator_can_list_or_read(self):
        self.assertEqual(auth.permissions.required(ROUTE, "GET"), "admin")
        for mode, name, profile in [
            ("open", None, "admin"), ("read_only", None, "observer"),
            ("password", "test", "observer"), ("proxmox", "test", "operator"),
        ]:
            self.identity.return_value = (mode, auth._identity(name, profile), None)
            for url in (URL, URL + "?key=hosts&instance=token", URL + "?key=journal&instance=token"):
                self.assertEqual(self.client.get(url).status_code, 403)
        self.identity.return_value = ("password", None, ("Unauthorized", 401))
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.instance.assert_not_called()
        self.probe.assert_not_called()

    def test_no_paths_commands_ambiguous_requests_or_writes(self):
        for suffix in ("?path=/etc/hosts", "?key=hosts", "?instance=token",
                       "?key=/etc/hosts&instance=token", "?key=../hosts&instance=token",
                       "?key=journal&instance=token&unit=sshd", "?key=journal%20-f&instance=token",
                       "?key=hosts&key=hosts&instance=token", "?key=hosts&instance=token&x=1"):
            self.assertEqual(self.client.get(URL + suffix).status_code, 400)
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertEqual(self.client.open(URL, method=method).status_code, 405)
        self.assertEqual(self.client.head(URL).status_code, 400)
        self.assertEqual(self.client.get("/api/lxc/1/files").status_code, 400)
        self.instance.assert_not_called()
        self.probe.assert_not_called()

    def test_distro_details_and_package_logs_use_only_fixed_sources(self):
        sources = {
            "debian": "/etc/debian_version", "alpine": "/etc/alpine-release",
            "locale": "/etc/locale.conf", "shells": "/etc/shells",
            "kernel": "/var/log/kern.log", "aptterm": "/var/log/apt/term.log",
            "apk": "/var/log/apk.log", "pacman": "/var/log/pacman.log",
        }
        self.probe.return_value = "\n".join([*sources.values(), "/etc/shadow", "/var/log/other"])
        result = self.client.get(URL).json
        self.assertEqual({f["key"]: f["path"] for f in result["files"]}, sources)
        for key, path in sources.items():
            self.probe.return_value = "hello\n"
            self.assertEqual(self.client.get(URL + f"?key={key}&instance=token").json, {"text": "hello"})
            self.assertEqual(self.probe.call_args.args[0][-1], path)
        self.probe.return_value = "Setting up a ...\r\nProgress\r50%\r\n"
        self.assertEqual(self.client.get(URL + "?key=aptterm&instance=token").json,
                         {"text": "Setting up a ...\nProgress\ufffd50%"})
        self.probe.return_value = ""
        self.assertEqual(self.client.get(URL).json["files"], [])

    def test_only_known_files_are_listed_and_only_selected_file_is_read(self):
        self.probe.return_value = "/etc/hosts\n/other\n/etc/hosts\n"
        listing = self.client.get(URL)
        self.assertEqual(listing.headers["Cache-Control"], "no-store")
        self.assertEqual(listing.json, {"instance": "token", "files": [{"key": "hosts", "path": "/etc/hosts"}]})
        self.probe.return_value = "hello\n<em>plain</em>\x1b\u202e\n"
        response = self.client.get(URL + "?key=hosts&instance=token")
        argv = self.probe.call_args.args[0]
        self.assertIn("--clear-env", argv)
        self.assertEqual(argv[-1], "/etc/hosts")
        self.assertNotIn("token", argv)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json["text"], "hello\n<em>plain</em>��")

    def test_journal_is_opt_in_and_only_runs_a_fixed_bounded_command(self):
        self.probe.return_value = "/etc/hosts\njournalctl\njournalctl\n"
        self.assertEqual(self.client.get(URL).json["files"], [
            {"key": "hosts", "path": "/etc/hosts"}, {"key": "journal", "path": "journalctl"},
        ])
        self.probe.assert_called_once()
        self.assertNotIn("--lines", self.probe.call_args.args[0])
        self.probe.return_value = json.dumps({
            "__REALTIME_TIMESTAMP": "1000000", "__CURSOR": "private", "PRIORITY": "0",
            "SYSLOG_IDENTIFIER": "job", "_SYSTEMD_UNIT": "job.service",
            "MESSAGE": "<b>message</b>\x1b\u202e\nmore",
        })
        with patch.object(files.time, "monotonic", return_value=10):
            response = self.client.get(URL + "?key=journal&instance=token")
        self.probe.assert_called_with([files.guest_exec.LXC_ATTACH, "-n", "301", "--clear-env", "--",
                                       "/usr/bin/journalctl", "--no-pager", "--quiet",
                                       "--output=json", "--lines=200",
                                       "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,UNIT,SYSLOG_IDENTIFIER,_TRANSPORT,_COMM"],
                                      13, output_bytes=192 * 1024)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json, {
            "text": "1970-01-01T00:00:01Z job.service: <b>message</b>��\\nmore",
            "journal": [{"service": "job.service", "priority": "0"}],
        })

    def test_journal_activity_preserves_the_unit_and_uses_no_extra_read(self):
        ssh = {"_TRANSPORT": "syslog", "_SYSTEMD_UNIT": "ssh.service", "_COMM": "sshd-session",
               "SYSLOG_IDENTIFIER": "sshd-session", "PRIORITY": "6",
               "MESSAGE": "Accepted publickey for alice from 192.0.2.1 port 1234 ssh2: ED25519 SHA256:abc"}
        sudo = {"_TRANSPORT": "syslog", "_SYSTEMD_UNIT": "session-42.scope", "_COMM": "sudo",
                "SYSLOG_IDENTIFIER": "sudo", "PRIORITY": "5", "__REALTIME_TIMESTAMP": "1010000000",
                "MESSAGE": "   alice : TTY=pts/0 ; PWD=/home/alice ; USER=root ; COMMAND=/usr/bin/id"}
        entries = [
            ssh, sudo, dict(ssh, _COMM="sshd", SYSLOG_IDENTIFIER="sshd", _SYSTEMD_UNIT="sshd.service",
                            MESSAGE="Accepted password for alice from ::1 port 22 ssh2"),
            dict(sudo, _SYSTEMD_UNIT="ssh.service", MESSAGE="alice : PWD=/tmp/a b ; USER=root ; COMMAND=/usr/bin/echo <b>text</b>"),
        ]
        for entry in (ssh, sudo):
            entries.extend([dict(entry, _SYSTEMD_UNIT="example.service"), dict(entry, _COMM="logger"),
                            dict(entry, _TRANSPORT="stdout"), dict(entry, SYSLOG_IDENTIFIER="example"),
                            dict(entry, SYSLOG_IDENTIFIER=["sudo"]), dict(entry, MESSAGE=None),
                            dict(entry, MESSAGE="example: " + entry["MESSAGE"]),
                            dict(entry, MESSAGE=entry["MESSAGE"] + "\nsecond line")])
        entries.extend([
            dict(ssh, MESSAGE="Failed password for alice from 192.0.2.1 port 1234 ssh2"),
            dict(ssh, MESSAGE="Accepted publickey for alice"),
            dict(sudo, MESSAGE="alice : user NOT in sudoers ; TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/usr/bin/id"),
            dict(sudo, MESSAGE="alice : 3 incorrect password attempts ; PWD=/ ; USER=root ; COMMAND=/usr/bin/id"),
            dict(sudo, MESSAGE="pam_unix(sudo:session): session closed for user root"),
        ])
        # Every field sudo writes, any unit, and one SSH unit per connection.
        first = len(entries)
        fields = "alice : TTY=pts/0 ; CHROOT=/srv ; PWD=/ ; USER=root ; GROUP=adm ; TSID=00001A ; ENV=A=b c=d ; COMMAND=/usr/bin/id"
        entries.extend([
            dict(sudo, MESSAGE=fields), dict(sudo, _SYSTEMD_UNIT="user@1000.service"), dict(sudo, _SYSTEMD_UNIT=None),
            dict(ssh, _SYSTEMD_UNIT="sshd@3-192.0.2.2:22-192.0.2.1:1234.service"),
            dict(ssh, MESSAGE="Accepted publickey for alice from fe80::1%eth0 port 50 ssh2: ED25519 SHA256:abc"),
            dict(ssh, _SYSTEMD_UNIT=["ssh.service"], _COMM="sshd", SYSLOG_IDENTIFIER="sshd"),
            dict(sudo, MESSAGE="alice : command not allowed ; PWD=/ ; USER=root ; ENV=A=b ; COMMAND=/usr/bin/id"),
        ])
        self.index.write_bytes(task())
        self.probe.return_value = "\n".join(map(json.dumps, entries))
        url = URL + "?key=journal&instance=token"
        preview = self.client.get(url).json
        self.probe.assert_called_once()
        self.assertEqual([(i, row["activity"]) for i, row in enumerate(preview["journal"]) if "activity" in row],
                         [(0, "ssh"), (1, "sudo"), (2, "ssh"), (3, "sudo"), (12, "sudo"), (first, "sudo"), (first + 1, "sudo"),
                          (first + 2, "sudo"), (first + 3, "ssh"), (first + 4, "ssh")])
        self.assertEqual(preview["journal"][1], {"service": "session-42.scope", "priority": "5",
                                                 "activity": "sudo", "timestamp": 1010})
        self.assertEqual(preview["pveTasks"], [{"type": "vzdump", "start": 1000, "end": 1020}])
        self.assertNotIn("sshd-session", json.dumps(preview))
        self.assertNotIn("_COMM", json.dumps(preview))
        # No local task is needed to order access events across guest journals.
        self.index.unlink()
        self.probe.return_value = "\n".join(map(json.dumps, [
            sudo, dict(ssh, __REALTIME_TIMESTAMP="2000123456"), dict(ssh, __REALTIME_TIMESTAMP=None),
            dict(sudo, _COMM=None)]))
        result = self.client.get(url).json
        self.assertNotIn("pveTasks", result)
        self.assertEqual([row.get("timestamp") for row in result["journal"]], [1010, 2000, None, None])
        self.probe.return_value = json.dumps(dict(sudo, _COMM=None))
        self.assertNotIn("activity", self.client.get(url).json["journal"][0])

    def test_journal_marks_only_complete_kernel_block_errors_in_the_selected_preview(self):
        error = "I/O error, dev vda, sector 128 op 0x0:(READ) flags 0x0 phys_seg 1 prio class 0"
        row = {"_TRANSPORT": "kernel", "PRIORITY": "3", "SYSLOG_IDENTIFIER": "kernel", "MESSAGE": error}
        entries = [
            row, dict(row, MESSAGE="blk_update_request: " + error),
            dict(row, MESSAGE="Buffer I/O error on dev dm-0, logical block 16, lost async page write"),
            dict(row, MESSAGE="Disk I/O and errors"), dict(row, MESSAGE="Disk I/O & Errors"),
            dict(row, MESSAGE="SMART Health: PASSED"), dict(row, MESSAGE="I/O error count: 0"),
            dict(row, MESSAGE="example: " + error), dict(row, MESSAGE=error + "\nnext line"),
            dict(row, MESSAGE="I/O error, dev vda, sector unknown"),
            dict(row, MESSAGE=[1, 2]), dict(row, MESSAGE=None),
            dict(row, PRIORITY="6"), dict(row, PRIORITY=None), dict(row, _TRANSPORT="syslog"),
            {"SYSLOG_IDENTIFIER": "kernel", "MESSAGE": error, "PRIORITY": "3"},
        ]
        self.probe.return_value = "\n".join(map(json.dumps, entries))
        url = URL + "?key=journal&instance=token"
        preview = self.client.get(url).json
        self.probe.assert_called_once()
        self.assertEqual(len(preview["journal"]), len(entries))
        self.assertEqual([i for i, item in enumerate(preview["journal"]) if item.get("ioError")], [0, 1, 2])
        self.assertNotIn("_TRANSPORT", json.dumps(preview))
        self.probe.return_value = json.dumps(dict(row, MESSAGE="No I/O errors"))
        self.assertEqual(self.client.get(url).json["journal"], [{"service": "kernel", "priority": "3"}])

    def test_journal_marks_the_block_errors_of_older_kernels_and_ext4(self):
        marked = [
            "print_req_error: I/O error, dev sda, sector 2048",
            "print_req_error: I/O error, dev sda, sector 2048 flags 80700",
            "critical medium error, dev sda, sector 2048 op 0x0:(READ) flags 0x80700 phys_seg 1 prio class 0",
            "Buffer I/O error on device sda1, logical block 5",
        ]
        plain = [
            "critical target error, dev sda, sector 2048 op 0x3:(DISCARD) flags 0x800 phys_seg 1 prio class 0",
            "print_req_error: I/O error, dev sda, sector 2048 flags",
        ]
        self.probe.return_value = "\n".join(json.dumps({"_TRANSPORT": "kernel", "PRIORITY": "3", "MESSAGE": message})
                                            for message in marked + plain)
        journal = self.client.get(URL + "?key=journal&instance=token").json["journal"]
        self.assertEqual([item.get("ioError", False) for item in journal], [True] * len(marked) + [False] * len(plain))

    def test_journal_context_matches_only_local_guest_tasks_and_real_timestamps(self):
        self.index.write_bytes(task("vzstart") + task("qmstart") + task(vmid=3010)
                               + task(vmid="") + task("other") + task(start=1021, end=999)
                               + task(start=1400, end=1800) + task().rstrip())
        self.probe.return_value = json.dumps({"MESSAGE": "1970-01-01T00:16:40Z"})
        url = URL + "?key=journal&instance=token"
        with patch.object(files.pve_task_context, "tail") as tail:
            self.assertNotIn("pveTasks", self.client.get(url).json)
            tail.assert_not_called()
        for stamp in (699, 700, 1000, 1320):
            self.probe.return_value = json.dumps({"MESSAGE": "msg", "__REALTIME_TIMESTAMP": str(stamp * 1000000)})
            result = self.client.get(url).json
            if stamp == 699:
                self.assertNotIn("pveTasks", result)
                continue
            expected = [{"type": "vzstart", "start": 1000, "end": 1020}]
            if stamp == 1320:
                expected.insert(0, {"type": "vzdump", "start": 1400, "end": 1800})
            self.assertEqual(result["pveTasks"], expected)
            self.assertEqual(result["journal"][0]["timestamp"], stamp)
            self.assertNotIn("private", json.dumps(result))
        self.index.unlink()
        self.assertNotIn("pveTasks", self.client.get(url).json)

    def test_only_complete_recent_records_for_the_current_vmid_incarnation(self):
        nearby = files.pve_task_context.nearby
        for kind in ("vzcreate", "vzdestroy", "qmcreate", "qmdestroy", "qmrestore", "vzrestore"):
            self.index.write_bytes(task("vzstop") + task(kind) + task("vzstart", start=999, end=1021)
                                   + task("vzdump", start=1022, end=1023))
            self.assertEqual([t["type"] for t in nearby(301, False, [1000])],
                             ["vzdump", "vzrestore"] if kind == "vzrestore" else ["vzdump"])
        self.index.write_bytes(b"old" + task().ljust(65536))
        self.assertEqual(nearby(301, False, [1000]), [])
        self.index.write_bytes(b"old\n" + task().ljust(65536))
        self.assertEqual(len(nearby(301, False, [1000])), 1)
        self.index.write_bytes(b"".join(task(start=t) for t in range(980, 1000)))
        self.assertEqual([t["start"] for t in nearby(301, False, [1000])], list(range(999, 983, -1)))
        self.assertEqual(nearby(301, False, [100, 2000]), [])
        self.index.write_bytes(task("vzrollback"))
        self.assertEqual([t["type"] for t in nearby(301, False, [1000])], ["vzrollback"])

    def test_journal_transport_allows_cursor_overhead_but_limits_the_preview(self):
        record = json.dumps({"MESSAGE": "example", "PRIORITY": "4", "__CURSOR": "x" * 400})
        self.probe.return_value = (record + "\n") * 200
        self.assertGreater(len(self.probe.return_value), 65536)
        result = self.client.get(URL + "?key=journal&instance=token").json
        self.assertLess(len(self.probe.return_value), self.probe.call_args.kwargs["output_bytes"])
        self.assertEqual(result["text"].splitlines(), ["example"] * 200)
        self.assertEqual(len(result["journal"]), 200)
        self.assertNotIn("__CURSOR", result)

    def test_journal_filters_use_fields_not_message_text(self):
        entries = [
            {"SYSLOG_IDENTIFIER": "test", "PRIORITY": "6", "MESSAGE": "ERROR"},
            {"_SYSTEMD_UNIT": "init.scope", "UNIT": "app.service", "MESSAGE": "notice"},
            {"_SYSTEMD_UNIT": ["fake"], "PRIORITY": "8", "MESSAGE": [0, 27]},
            {"PRIORITY": "2"},
            {"SYSLOG_IDENTIFIER": "<b>fake</b>", "PRIORITY": ["3"], "MESSAGE": None},
        ]
        self.probe.return_value = "\n".join(map(json.dumps, entries))
        result = self.client.get(URL + "?key=journal&instance=token").json
        self.assertEqual(result["journal"], [
            {"service": "test", "priority": "6"}, {"service": "app.service", "priority": ""},
            {"service": "", "priority": ""}, {"service": "", "priority": "2"}, {"service": "", "priority": ""},
        ])
        self.assertEqual(result["text"].splitlines(), ["test: ERROR", "app.service: notice", "…", "…", "…"])

    def test_invalid_or_oversized_journal_is_unavailable_without_partial_results(self):
        for bad in ("{}", "[]", "private", "[" * 2000, '{"MESSAGE":"\\ud800"}',
                    json.dumps({"MESSAGE": "é" * 32769}), '{"MESSAGE":"private"}\n' * 201):
            self.probe.return_value = bad
            response = self.client.get(URL + "?key=journal&instance=token")
            self.assertEqual(response.status_code, 409)
            self.assertNotIn(b"private", response.data)

    def test_journal_disappears_or_exceeds_limits_without_leaking_partial_logs(self):
        self.probe.side_effect = [files.ProbeError("timeout"), files.ProbeError("output_limit"),
                                  "private\0bytes", ""]
        url = URL + "?key=journal&instance=token"
        for _ in range(3):
            result = self.client.get(url)
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result.json, {"error": "File preview unavailable"})
        self.assertEqual(self.client.get(url).json, {"text": "", "journal": []})

    def test_stopped_restarted_or_replaced_guest_discards_content(self):
        self.probe.return_value = "discard"
        self.instance.side_effect = [files.Unavailable(), "reused", "token", "new"]
        for _ in range(3):
            result = self.client.get(URL + "?key=hosts&instance=token")
            self.assertEqual(result.status_code, 409)
            self.assertNotIn(b"discard", result.data)
        self.probe.assert_called_once()

    def test_errors_do_not_echo_guest_data_and_read_can_be_retried(self):
        self.probe.side_effect = [files.ProbeError("timeout"), files.ProbeError("output_limit"),
                                  "private\0bytes", OSError("private"), "ok"]
        for _ in range(4):
            result = self.client.get(URL + "?key=hosts&instance=token")
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            self.assertEqual(result.json, {"error": "File preview unavailable"})
        self.assertEqual(self.client.get(URL + "?key=hosts&instance=token").json, {"text": "ok"})


class GuestIdentity(unittest.TestCase):
    def test_missing_locked_and_stopped_do_not_attach(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(files, "_CONFIG", Path(tmp)), \
                patch.object(files.guest_exec, "status", return_value=(False, "")) as status, \
                patch.object(files, "bounded_run") as probe:
            config = Path(tmp) / "301.conf"
            self.assertRaises(files.Unavailable, files.preview, 301)
            config.write_text("lock: backup\n", encoding="utf-8")
            self.assertRaises(files.Unavailable, files.preview, 301)
            status.assert_not_called()
            config.write_text("hostname: sample\n", encoding="utf-8")
            self.assertRaises(files.Unavailable, files.preview, 301)
            probe.assert_not_called()

    def test_a_config_change_or_reused_pid_invalidates_an_earlier_listing(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config, stat = root / "301.conf", root / "stat"
        # The test runner itself can be PID 1. Give the CT its own init
        # identity, including the start time in field 22 of /proc/PID/stat.
        original = "hostname: original\n"
        config.write_text(original, encoding="utf-8")
        prefix = "42 (init) S " + "0 " * 18
        stat.write_text(prefix + "100\n")
        with patch.object(files, "_CONFIG", root), \
                patch.object(files, "Path", side_effect={"/proc/42/stat": stat}.__getitem__), \
                patch.object(files.guest_exec, "status", return_value=(True, "42")) as status, \
                patch.object(files, "bounded_run", return_value="/etc/hosts\n") as probe:
            instance = files.preview(301)["instance"]
            config.write_text("hostname: replacement\n", encoding="utf-8")
            self.assertRaises(files.Unavailable, files.preview, 301, "hosts", instance)
            config.write_text(original, encoding="utf-8")
            stat.write_text(prefix + "200\n")
            self.assertRaises(files.Unavailable, files.preview, 301, "hosts", instance)
            status.return_value = (True, "1")
            self.assertRaises(files.Unavailable, files.preview, 301)
            probe.assert_called_once()

            status.return_value = (True, "42")
            current = files.preview(301)["instance"]
            self.assertNotEqual(current, instance)
            probe.return_value = "updated\n"
            self.assertEqual(files.preview(301, "hosts", current)["text"], "updated")

    @unittest.skipUnless(Path("/proc/self/stat").is_file(), "Linux procfs")
    def test_live_process_identity_survives_listing_and_reading(self):
        # Retain coverage of the real procfs format with our own child.
        with tempfile.TemporaryDirectory() as tmp, patch.object(files, "_CONFIG", Path(tmp)), \
                subprocess.Popen([sys.executable, "-IB", "-c", "import sys; sys.stdin.read()"],
                                 stdin=subprocess.PIPE) as child, \
                patch.object(files.guest_exec, "status", return_value=(True, str(child.pid))), \
                patch.object(files, "bounded_run", side_effect=["/etc/hosts\n", "current\n"]):
            (Path(tmp) / "301.conf").write_text("hostname: sample\n", encoding="utf-8")
            instance = files.preview(301)["instance"]
            self.assertEqual(files.preview(301, "hosts", instance)["text"], "current")


class FixedCommands(unittest.TestCase):
    def test_regular_files_only_and_recheck_after_selection(self):
        def run(script, *args):
            return subprocess.run(["/bin/sh", "-c", script, "probe", *args],
                                  capture_output=True, timeout=2, text=True)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve()
            data = directory / "data"
            data.mkdir()
            path = data / "tiny"
            path.write_text("a\n" * 200 + "end\n", encoding="utf-8")
            alias = directory / "alias"
            alias.symlink_to(data)
            # macOS /tmp and /var are themselves symlinks, hence resolve().
            self.assertEqual(run(files._LIST, data, path, alias / "tiny").stdout, str(path) + "\n")
            self.assertEqual(run(files._READ, path).stdout, "a\n" * 200)
            path.unlink()
            path.symlink_to(directory / "target")
            path.write_text("private", encoding="utf-8")
            self.assertNotEqual(run(files._READ, path).returncode, 0)
            self.assertEqual(run(files._LIST, path, alias / "tiny").stdout, "")


class VMJournalTests(unittest.TestCase):
    url = "/api/qemu/301/journal"

    def setUp(self):
        import vm_journal
        scope = functions(SCRIPTS / "flask_server.py", "api_vm_journal", "_guest_preview",
                          g=g, request=request, jsonify=jsonify)
        app = Flask(__name__)
        route = "/api/qemu/<int:vmid>/journal"
        self.assertEqual(auth.permissions.required(route, "GET"), "admin")
        app.add_url_rule(route, view_func=auth.require_admin_scope(scope["api_vm_journal"]))
        self.client = app.test_client()
        self.identity = self.enterContext(patch.object(auth, "request_identity"))
        self.identity.return_value = ("proxmox", auth._identity("example", "admin"), None)
        self.enterContext(patch("access_log.refused"))
        self.probe = self.enterContext(patch.object(vm_journal, "bounded_run"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(vm_journal.pve_mirror, PVE_DIR=str(root), QEMU_RUN_DIR=str(root),
                                         PROC_DIR=str(root)))
        self.index = root / "index"
        self.enterContext(patch.object(files.pve_task_context, "INDEX", self.index))
        self.config = root / "local/qemu-server/301.conf"
        self.config.parent.mkdir(parents=True)
        self.config.write_text("ostype: l26\nagent: enabled=1,freeze-fs-on-backup=0\n[snapshot]\nagent: 0\n")
        self.pid = root / "301.pid"
        self.pid.write_text("73\n")
        self.stat = root / "73/stat"
        self.stat.parent.mkdir()
        self.stat.write_text("73 (kvm) S " + "0 " * 18 + "234\n")
        self.cmd = self.stat.with_name("cmdline")
        self.cmd.write_bytes(b"kvm\0-pidfile\0" + str(self.pid).encode() + b"\0")

    def selection(self):
        listing = self.client.get(self.url)
        self.assertEqual(listing.headers["Cache-Control"], "no-store")
        self.assertEqual(listing.json["files"], [{"key": "journal", "path": "journalctl"}])
        return self.url + "?key=journal&instance=" + listing.json["instance"]

    def test_signed_in_admin_only_and_no_untrusted_arguments(self):
        for suffix in ("?path=/etc/hosts", "?key=hosts&instance=t", "?key=journal",
                       "?key=journal&key=journal&instance=x", "?key=journal&instance=x&cmd=ls"):
            self.assertEqual(self.client.get(self.url + suffix).status_code, 400)
        self.assertEqual(self.client.get("/api/qemu/1/journal").status_code, 400)
        self.assertEqual(self.client.head(self.url).status_code, 400)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        selected = self.selection()
        for mode, name, profile in [("open", None, "admin"), ("read_only", None, "observer"),
                                    ("password", "test", "observer"), ("proxmox", "test", "operator")]:
            self.identity.return_value = (mode, auth._identity(name, profile), None)
            for url in (self.url, selected):
                self.assertEqual(self.client.get(url).status_code, 403)
        self.probe.assert_not_called()

    def test_local_linux_only_and_no_reads_on_listing_or_changed_identity(self):
        selected = self.selection()
        self.stat.write_text("73 (kvm) S " + "0 " * 18 + "235\n")
        self.assertEqual(self.client.get(selected).status_code, 409)
        for config in ("ostype: win11\nagent: 1", "ostype: l26\nagent: 0\n[old]\nagent: 1",
                       "ostype: l26\nagent: 1\nlock: migrate", "ostype: l26\nagent: 1\ntemplate: 1"):
            self.config.write_text(config)
            self.assertEqual(self.client.get(self.url).status_code, 409)
        self.config.write_text("ostype: l26\nagent: 1")
        self.cmd.write_bytes(b"other\0")
        self.assertEqual(self.client.get(self.url).status_code, 409)
        self.pid.unlink()
        self.assertEqual(self.client.get(self.url).status_code, 409)
        self.config.unlink()
        self.assertEqual(self.client.get(self.url).status_code, 409)
        self.probe.assert_not_called()

    def test_vm_task_context_ignores_lxc_and_pre_restore_tasks(self):
        selected = self.selection()
        self.index.write_bytes(task("vzdump") + task("qmrestore") + task("qmstart", start=1021, end=1022) + task("vzstart"))
        entry = json.dumps({"__REALTIME_TIMESTAMP": "1000000000", "MESSAGE": "msg"})
        self.probe.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": entry})
        response = self.client.get(selected)
        self.assertEqual([item["type"] for item in response.json["pveTasks"]], ["qmstart", "qmrestore"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.probe.assert_called_once()
        for kind in ("qmigrate", "qmreset", "qmrollback"):
            self.index.write_bytes(task(kind))
            self.assertEqual([t["type"] for t in files.pve_task_context.nearby(301, True, [1000])], [kind])

    def test_qga_marks_the_same_kernel_error_but_not_an_application_copy(self):
        selected = self.selection()
        entry = {"PRIORITY": "3", "MESSAGE": "Buffer I/O error on dev sda1, logical block 1, async page read"}
        lines = "\n".join(json.dumps(dict(entry, _TRANSPORT=source)) for source in ("kernel", "stdout"))
        self.probe.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": lines})
        self.assertEqual(self.client.get(selected).json["journal"],
                         [{"service": "", "priority": "3", "ioError": True}, {"service": "", "priority": "3"}])
        self.probe.assert_called_once()

    def test_qga_marks_sudo_in_a_session_but_not_an_identical_copy_from_logger(self):
        selected = self.selection()
        entry = {"_TRANSPORT": "syslog", "_SYSTEMD_UNIT": "session-1.scope", "SYSLOG_IDENTIFIER": "sudo",
                 "MESSAGE": "alice : TTY=pts/0 ; PWD=/ ; USER=root ; COMMAND=/usr/bin/id"}
        lines = "\n".join(json.dumps(dict(entry, _COMM=name)) for name in ("sudo", "logger"))
        self.probe.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": lines})
        response = self.client.get(selected).json
        self.assertEqual(response["journal"], [{"service": "session-1.scope", "priority": "", "activity": "sudo"},
                                               {"service": "session-1.scope", "priority": ""}])
        self.assertEqual(response["text"].splitlines(), ["session-1.scope: " + entry["MESSAGE"]] * 2)
        self.probe.assert_called_once()

    def test_qga_exec_is_fixed_bounded_and_only_returns_the_preview(self):
        selected = self.selection()
        self.probe.assert_not_called()
        entry = json.dumps({"MESSAGE": "<b>line</b>\n\x1b", "UNIT": "job", "PRIORITY": "2", "secret": "private"})
        self.probe.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": entry})
        response = self.client.get(selected)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json, {"text": "job: <b>line</b>\\n�",
                                         "journal": [{"service": "job", "priority": "2"}]})
        self.assertEqual(self.probe.call_args.args[0],
                         ["/usr/sbin/qm", "guest", "exec", "301", "--timeout", "4", "--",
                          "/usr/bin/journalctl", "--no-pager", "--quiet", "--output=json", "--lines=200",
                          "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,UNIT,SYSLOG_IDENTIFIER,_TRANSPORT,_COMM"])
        self.assertEqual(self.probe.call_args.kwargs, {"max_seconds": 6, "output_bytes": 384 * 1024})
        self.probe.return_value = '{"exited": 1, "exitcode": 0}'
        self.assertEqual(self.client.get(selected).json, {"text": "", "journal": []})
        # qm serializes the decoded guest bytes as Latin-1 characters.
        entry = json.dumps({"MESSAGE": "mañana €", "UNIT": "job"}, ensure_ascii=False)
        self.probe.return_value = json.dumps({"exited": 1, "exitcode": 0,
                                              "out-data": entry.encode().decode("latin-1")})
        self.assertEqual(self.client.get(selected).json["text"], "job: mañana €")
        # Text that was not double-encoded stays as it is.
        entry = json.dumps({"MESSAGE": "año", "UNIT": "job"}, ensure_ascii=False)
        self.probe.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": entry})
        self.assertEqual(self.client.get(selected).json["text"], "job: año")
        self.probe.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": "\xff"})
        self.assertEqual(self.client.get(selected).status_code, 409)

    def test_failures_truncation_and_replacement_never_release_partial_data(self):
        selected = self.selection()
        ok = {"exited": 1, "exitcode": 0, "out-data": '{"MESSAGE":"private"}'}
        for result in ({"pid": 42}, {"exitcode": 0}, dict(ok, exitcode=1), dict(ok, **{"out-truncated": 1}),
                       dict(ok, **{"out-data": "bad"}), dict(ok, **{"err-data": "private"}),
                       dict(ok, **{"out-data": json.dumps({"MESSAGE": "x"*65537})})):
            self.probe.return_value = json.dumps(result)
            response = self.client.get(selected)
            self.assertEqual(response.status_code, 409)
            self.assertNotIn("private", response.get_data(as_text=True))
        self.probe.side_effect = files.ProbeError("timeout")
        self.assertEqual(self.client.get(selected).status_code, 409)

        def changed(*args, **kwargs):
            self.config.write_text("ostype: l26\nagent: 1\nname: another")
            return json.dumps(ok)

        self.probe.side_effect = changed
        response = self.client.get(selected)
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("private", response.get_data(as_text=True))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        scope = functions(SCRIPTS / "flask_server.py", "api_lxc_config_files",
                          "api_lxc_log_files", "_lxc_file_request",
                          g=g, request=request, jsonify=jsonify)
        app = Flask(__name__)
        self.route = "/api/lxc/<int:vmid>/config-files"
        app.add_url_rule(self.route, view_func=auth.require_admin_scope(scope["api_lxc_config_files"]),
                         methods=["POST"])
        self.log_route = "/api/lxc/<int:vmid>/log-files"
        app.add_url_rule(self.log_route, view_func=auth.require_admin_scope(scope["api_lxc_log_files"]),
                         methods=["POST"])
        self.logs = "/api/lxc/301/log-files"
        self.client = app.test_client()
        self.url = "/api/lxc/301/config-files"
        self.identity = self.enterContext(patch.object(auth, "request_identity"))
        self.identity.return_value = ("password", auth._identity("example", "admin"), None)
        self.enterContext(patch("access_log.refused"))
        self.audit = self.enterContext(patch("access_log.record"))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(files, "_CONFIG", self.tmp))
        self.enterContext(patch.object(files, "_OCI_ROOT", self.tmp / "instances"))
        self.enterContext(patch.object(files.guest_exec, "status", return_value=(True, str(os.getpid()))))
        self.index = Path(self.enterContext(tempfile.TemporaryDirectory())) / "index"
        self.enterContext(patch.object(files.pve_task_context, "INDEX", self.index))
        self.instance = self.enterContext(patch.object(files, "_instance", return_value="token"))
        self.conf = self.tmp / "301.conf"
        self.conf.write_text("ostype: debian\nunprivileged: 1\n")
        self.save = dict(action="save", path="/etc/sample/config.ini", instance="token",
                         revision="e" * 64, text="private draft\n")

    def test_signed_in_admin_required_even_for_browsing(self):
        self.assertEqual(auth.permissions.required(self.log_route, "POST"), "admin")
        self.assertEqual(auth.permissions.required(self.route, "POST"), "admin")
        for mode, name, profile in [
            ("open", None, "admin"), ("read_only", None, "observer"),
            ("password", "test", "observer"), ("proxmox", "test", "operator"),
        ]:
            self.identity.return_value = (mode, auth._identity(name, profile), None)
            logs = dict(action="list", path="/var/log", instance="token")
            self.assertEqual(self.client.post(self.logs, json=logs).status_code, 403)
            for data in (self.save, dict(action="list", path="/etc", instance="token"),
                         dict(action="history", path=self.save["path"], instance="token")):
                self.assertEqual(self.client.post(self.url, json=data).status_code, 403)
        self.instance.assert_not_called()

    def test_log_browser_is_separate_from_config_and_backups(self):
        path = "/var/log/nginx/error.log"
        data = dict(instance="token", path=path, action="read")
        self.assertEqual(self.client.get(self.logs).status_code, 405)
        self.assertEqual(self.client.post(self.logs + "?path=x", json=data).status_code, 400)
        for action in ("save", "history", "previous", "pbs", "prune"):
            self.assertEqual(self.client.post(self.logs, json=dict(data, action=action)).status_code, 400)
        for bad in ("/etc/nginx/site.conf", "/var/log", "/var/log/../x.log", "/var/logger/x.log",
                    "/var/log//x.log", "/var/log/.x.log", "/var/log/a.gz", "/var/log/a.log.1", None):
            self.assertEqual(self.client.post(self.logs, json=dict(data, path=bad)).status_code, 400)
        self.assertEqual(self.client.post(self.logs, json=dict(data, text="ignored")).status_code, 400)
        self.assertEqual(self.client.post(self.url, json=dict(self.save, path=path)).status_code, 400)
        self.assertEqual(self.client.post(self.url, json=dict(data, action="list", path="/var/log")).status_code, 400)
        self.instance.assert_not_called()
        # The attempted editor save above is still audited, log reads never are.
        self.audit.assert_called_once_with("lxc_config_save", actor="example", target="301", ok=False)

    @unittest.skipUnless(sys.platform == "linux", "Linux procfs and memfd")
    def test_read_only_log_browser_uses_a_bounded_window_and_tracks_rotation(self):
        root = self.tmp / "root"
        logs = root / "var/log/nginx"
        logs.mkdir(parents=True)
        path = logs / "error.log"
        path.write_text("first\n" + "é" * 40000 + "\n" + "".join(f"row {i}\r\n" for i in range(250)))
        (logs / "ignored.ini").write_text("private")
        (logs / "link.log").symlink_to(path)
        (logs / "binary.log").write_bytes(b"private\x00")
        os.mkfifo(logs / "pipe.log")
        (logs / "x").symlink_to(logs)
        os.link(logs / "ignored.ini", logs / "hard.log")

        after_read = ""

        def run(argv, deadline, *, stdin, **limits):
            self.assertEqual(argv[-1], files._LOG_READER)
            self.assertNotIn(str(path), str(argv))
            script = argv[-1].replace("os.open('/', os.O_DIRECTORY)", "os.open('.', os.O_DIRECTORY)")
            if after_read:
                script = script.replace("    check(len(body) ==", "    " + after_read + "\n    check(len(body) ==")
            proc = subprocess.run([sys.executable, "-ISB", "-c", script], cwd=root,
                                  stdin=stdin, capture_output=True, timeout=5)
            if proc.returncode:
                raise files.ProbeError("private failure")
            return proc.stdout.decode()

        def request(name="", action="read"):
            return self.client.post(self.logs, json=dict(instance="token", action=action,
                                                         path="/var/log/nginx" + name))

        with patch.object(files, "bounded_run", side_effect=run):
            listing = request(action="list")
            self.assertEqual(listing.headers["Cache-Control"], "no-store")
            self.assertEqual({e["name"] for e in listing.json["entries"]}, {"error.log", "binary.log"})
            for bad in ("/link.log", "/x/error.log", "/pipe.log", "/hard.log", "/binary.log"):
                response = request(bad)
                self.assertEqual(response.status_code, 409, bad)
                self.assertNotIn("private", response.get_data(as_text=True))
            self.assertEqual(request("/error.log").json, {"text": "\n".join(f"row {i}" for i in range(50, 250))})
            path.rename(logs / "error.log.1")
            self.assertEqual(request("/error.log").status_code, 409)
            path.write_text("replacement\n")
            self.assertEqual(request("/error.log").json, {"text": "replacement"})
            # A new lookup must still reach the selected file. Appending is safe.
            after_read = "open(path[1:], 'a').write('next\\n')"
            self.assertEqual(request("/error.log").json, {"text": "replacement"})
            after_read = "os.truncate(path[1:], 0)"
            self.assertEqual(request("/error.log").status_code, 409)
            path.write_text("before\n")
            after_read = ("os.rename('var/log/nginx', 'var/log/old'); os.mkdir('var/log/nginx'); "
                          "open(path[1:], 'w').write('after\\n')")
            self.assertEqual(request("/error.log").status_code, 409)
            after_read = ""
            self.assertEqual(request("/error.log").json, {"text": "after"})
            deepest = "/sub" * 10
            nested = logs / deepest[1:]
            (nested / "next").mkdir(parents=True)
            (nested / "last.log").write_text("end")
            self.assertEqual(request(deepest, "list").json["entries"], [{"name": "last.log", "directory": False}])
            self.assertEqual(request(deepest + "/last.log").json, {"text": "end"})
            self.assertEqual(request(deepest + "/next", "list").status_code, 400)
            path.write_text("")
            self.assertEqual(request("/error.log").json, {"text": ""})
        self.assertFalse((root / "root").exists())
        self.audit.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Linux procfs and memfd")
    def test_log_browser_rejects_bad_guest_output_and_changed_identity(self):
        data = dict(instance="token", path="/var/log/demo.log", action="read")
        folder = dict(data, path="/var/log", action="list")
        with patch.object(files, "bounded_run") as probe:
            for body, result in ((folder, {"entries": [{"name": "other.ini", "directory": False}]}),
                                 (folder, {"entries": [{"name": "../x.log", "directory": True}]}),
                                 (data, {"text": "a" * 65537}), (data, {"text": "x\n" * 201}),
                                 (data, {"text": "x\x00"})):
                probe.return_value = json.dumps(result)
                self.assertEqual(self.client.post(self.logs, json=body).status_code, 409)
            # A log with colour codes opens like any other.
            probe.return_value = json.dumps({"text": "\x1b" * 23000})
            self.assertEqual(self.client.post(self.logs, json=data).json, {"text": "\ufffd" * 23000})
            probe.return_value = json.dumps({"text": "private"})
            self.instance.side_effect = ("token", "token", "changed")
            response = self.client.post(self.logs, json=data)
            self.assertEqual(response.status_code, 409)
            self.assertNotIn("private", response.get_data(as_text=True))

    def test_read_only_token_downgrades_even_an_admin(self):
        import auth_manager
        with patch.object(auth_manager, "find_user", return_value={"profile": "admin"}):
            role = auth_manager.profile_for("password", "example", "read_only")
        self.identity.return_value = ("password", auth._identity("example", role), None)
        self.assertEqual(self.client.post(self.url, json=self.save).status_code, 403)
        logs = dict(action="list", path="/var/log", instance="token")
        self.assertEqual(self.client.post(self.logs, json=logs).status_code, 403)
        self.instance.assert_not_called()

    def test_search_rejects_bad_scope_and_untrusted_matches(self):
        for url, prefix in ((self.url, "/etc"), (self.logs, "/var/log")):
            body = dict(instance="token", path=prefix, action="search", mode="name", query="test")
            for override in (dict(path=prefix + "/../root"), dict(path=prefix + "/a"*12),
                             dict(query=" "), dict(query="x"*129), dict(query="a\nb"),
                             dict(mode="regex"), dict(text="write"), dict(query=True)):
                self.assertEqual(self.client.post(url, json=dict(body, **override)).status_code, 400)
            self.instance.assert_not_called()
            for row in ({"path": prefix + "/../other.log"}, {"path": prefix + "/secret.key"},
                        {"path": "/elsewhere/test.ini"}, {"path": prefix + "/test.log", "text": "secret"}):
                with self.assertRaises(files.Unavailable):
                    files._search_result(body, dict(matches=[row], truncated=False), logs=url == self.logs)
        self.identity.return_value = ("password", auth._identity("example", "observer"), None)
        self.assertEqual(self.client.post(self.logs, json=body).status_code, 403)
        self.assertEqual(self.client.post(self.url, json=dict(body, path="/etc")).status_code, 403)
        self.instance.assert_not_called()
        for line in (True, 0, 201, "2"):
            with self.assertRaises(files.Unavailable):
                files._search_result(dict(body, mode="content"),
                                     dict(matches=[dict(path="/var/log/test.log", line=line)], truncated=False),
                                     logs=True)

    @unittest.skipUnless(sys.platform == "linux", "Linux procfs and memfd")
    def test_recursive_search_reads_only_supported_files_and_returns_no_contents(self):
        def run(argv, deadline, *, stdin, **limits):
            self.assertNotIn("UniqueTest", str(argv))
            script = (argv[-1].replace("os.open('/', os.O_DIRECTORY)", "os.open('.', os.O_DIRECTORY)")
                      .replace("s.st_uid == 0", "s.st_uid == os.getuid()"))
            return subprocess.check_output([sys.executable, "-ISB", "-c", script],
                                           cwd=self.tmp, stdin=stdin, timeout=5).decode()

        self.enterContext(patch.object(files, "bounded_run", side_effect=run))
        for url, prefix, suffix in ((self.url, "etc", ".cfg"), (self.logs, "var/log", ".log")):
            folder = self.tmp / prefix / "sample"
            folder.mkdir(parents=True)
            file = folder / ("Test" + suffix)
            file.write_text("first\nUniqueTest secret\nUniqueTest\n")
            file.chmod(0o640)
            (folder / "link").symlink_to(folder)
            (folder / ("other" + suffix)).symlink_to(file)
            (folder / "ignore.txt").write_text("UniqueTest")
            os.mkfifo(folder / ("pipe" + suffix))
            body = dict(instance="token", path="/" + prefix, action="search", mode="content", query="UniqueTest")
            response = self.client.post(url, json=body)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            path = "/" + str(file.relative_to(self.tmp))
            self.assertEqual(response.json, {"matches": [{"path": path, "line": 2}], "truncated": True})
            self.assertNotIn("secret", response.get_data(as_text=True))
            self.assertFalse(self.client.post(url, json=dict(body, query=".*")).json["matches"])
            body.update(mode="name", query="test")
            self.assertEqual(self.client.post(url, json=body).json["matches"], [{"path": path}])
            for i in range(110):
                (folder / ("test%d" % i + suffix)).touch(mode=0o600)
            limited = self.client.post(url, json=body).json
            self.assertTrue(limited["truncated"])
            self.assertEqual(len(limited["matches"]), 100)
        self.audit.assert_not_called()

    def test_guest_helper_compiles_without_warnings(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            compile(files._CONFIG_EDITOR, "guest", "exec")
            compile(files._LOG_READER, "logs", "exec")

    def test_pbs_preview_requires_explicit_same_ct_volume_and_admin(self):
        volid = "test:backup/ct/301/2026-01-02T03:04:05Z"
        body = dict(instance="token", path=self.save["path"], action="pbs", volid=volid)
        for bad in ({"volid": volid.replace("301", "302")}, {"volid": volid.replace("ct", "vm")},
                    {"volid": volid + "/other"}, {"path": "/etc/../private.ini"}, {"text": "unsafe"}):
            self.assertEqual(self.client.post(self.url, json=dict(body, **bad)).status_code, 400)
        for mode, name, profile in (("open", None, "admin"), ("password", "test", "observer"),
                                    ("password", "test", "operator")):
            self.identity.return_value = (mode, auth._identity(name, profile), None)
            self.assertEqual(self.client.post(self.url, json=body).status_code, 403)
        self.instance.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Linux procfs and memfd")
    def test_pbs_preview_rechecks_live_revision_and_never_saves(self):
        import guest_backup_archives as archives

        volid = "test:backup/ct/301/2026-01-02T03:04:05Z"
        body = dict(instance="token", path=self.save["path"], action="pbs", volid=volid)
        meta = "unprivileged: 1\nmeta: ctime=123\n"
        (self.tmp / "lxc").mkdir()
        (self.tmp / "lxc/301.conf").write_text(meta)
        self.enterContext(patch.object(archives, "_LOCAL", self.tmp))
        self.enterContext(patch.object(archives, "_node", return_value="node"))
        record = {"vmid": 301, "subtype": "lxc", "volid": volid}
        inventory = self.enterContext(patch.object(archives, "_inventory", return_value=[record]))
        extract = self.enterContext(patch.object(archives, "_pvesh", return_value=meta))
        received = []
        output = "5\nold!\n"
        revision = "a" * 64

        def run(argv, deadline, *, stdin, **limits):
            nonlocal revision
            if argv[-1] == files._CONFIG_EDITOR:
                self.assertEqual(json.load(stdin)["action"], "read")
                return json.dumps({"text": "live", "revision": revision})
            self.assertEqual(argv, ["/usr/bin/perl", "-e", files._PBS_FILE])
            self.assertEqual(json.load(stdin), ["test", volid, body["path"]])
            received.append(True)
            if output == "change":
                revision = "b" * 64
                return "5\nold!\n"
            return output

        self.enterContext(patch.object(files, "bounded_run", side_effect=run))
        for entries in ([], [record, record], [{**record, "verification": {"state": "failed"}}]):
            inventory.return_value = entries
            self.assertEqual(self.client.post(self.url, json=body).status_code, 409)
        inventory.return_value = [record]
        for value in (meta.replace("123", "124"), meta.replace("ctime", "uid=" + "a" * 20 + ",ctime")):
            extract.return_value = value
            self.assertEqual(self.client.post(self.url, json=body).status_code, 409)
        (self.tmp / "lxc/301.conf").write_text(meta.replace("ctime", "uid=" + "b" * 20 + ",ctime"))
        self.assertEqual(self.client.post(self.url, json=body).status_code, 409)
        (self.tmp / "lxc/301.conf").write_text(meta)
        self.assertFalse(received)
        extract.return_value = meta
        result = self.client.post(self.url, json=body)
        self.assertEqual(result.json, {"text": "old!\n"})
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        for output in ("2\nx", "2\nx\0", "1\n\u202e", "65537\n" + "x" * 65537, "private detail", "change"):
            result = self.client.post(self.url, json=body)
            self.assertEqual(result.status_code, 409)
            self.assertNotIn("private", result.get_data(as_text=True))
        self.audit.assert_not_called()

    def test_editor_visibility_requires_python_and_eligible_container(self):
        with patch.object(files, "bounded_run", return_value="config-editor\n") as probe:
            self.assertTrue(files.preview(301)["configEditor"])
            self.conf.write_text("unprivileged: 1\nmeta: ctime=123\n")
            self.assertEqual(files.preview(301)["created"], 123)
            self.conf.write_text("unprivileged: 0\n")
            self.assertNotIn("configEditor", files.preview(301))
            self.conf.write_text("unprivileged: 1\n")
            probe.return_value = ""
            self.assertNotIn("configEditor", files.preview(301))

    def test_reject_invalid_requests_without_accessing_the_guest(self):
        for bad in [{"path": s} for s in ("/etc/../abc.ini", "/etc/.ssh/config.ini", "/etc/hosts",
                                          "/etc//bad.conf", "/root/private.ini", "/etc/foo.conf\n")] + [
            {"text": "a\x00b"}, {"text": "é" * 32769}, {"text": "a\rb"}, {"text": 1},
            {"command": []}, {"action": "write"}, {"revision": ""}, {"action": "read"},
        ]:
            response = self.client.post(self.url, json=dict(self.save, **bad))
            self.assertEqual(response.status_code, 400, bad.keys())
        self.instance.assert_not_called()
        self.assertNotIn("private draft", str(self.audit.call_args_list))

    def test_reject_changed_instance_privileged_and_managed(self):
        with patch.object(files, "bounded_run") as probe:
            logs = dict(action="list", path="/var/log", instance="token")
            self.assertEqual(self.client.post(self.logs, json=dict(logs, instance="old")).status_code, 409)
            self.assertEqual(self.client.post(self.url, json=dict(self.save, instance="old")).status_code, 409)
            for conf in ("", "unprivileged: 0", "unprivileged: 1\nostype: unmanaged"):
                self.conf.write_text(conf)
                self.assertEqual(self.client.post(self.logs, json=logs).status_code, 409)
                self.assertEqual(self.client.post(self.url, json=self.save).status_code, 409)
            self.conf.write_text("unprivileged: 1\n")
            directory = files._OCI_ROOT / "301"
            directory.mkdir(parents=True)
            (directory / "oci-compose.json").write_text("{}")
            self.assertEqual(self.client.post(self.logs, json=logs).status_code, 409)
            self.assertEqual(self.client.post(self.url, json=self.save).status_code, 409)
            probe.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Linux procfs and memfd")
    def test_guest_script_and_route_in_an_isolated_tree(self):
        root = self.tmp
        folder = root / "etc/sample"
        folder.mkdir(parents=True)
        (root / "root").mkdir()
        path = folder / "config.ini"
        path.write_text("previous\n")
        path.chmod(0o640)
        (folder / "link.ini").symlink_to(path)
        # Bind the fixed helper to a synthetic root, owned by the CI runner.
        def run(argv, deadline, *, stdin, **limits):
            self.assertNotIn("private draft", str(argv))
            self.assertEqual(argv[-1], files._CONFIG_EDITOR)
            script = (argv[-1].replace("os.open('/', os.O_DIRECTORY)", "os.open('.', os.O_DIRECTORY)")
                      .replace("os.stat(path,", "os.stat('.' + path,")
                      .replace("s.st_uid == 0", "s.st_uid == os.getuid()")
                      .replace("os.fchown(fd, 0,", "os.fchown(fd, os.getuid(),"))
            proc = subprocess.run([sys.executable, "-ISB", "-c", script], cwd=root,
                                  stdin=stdin, capture_output=True, timeout=5)
            if proc.returncode:
                raise files.ProbeError("private failure")
            return proc.stdout.decode()

        self.enterContext(patch.object(files, "bounded_run", side_effect=run))
        def post(**fields):
            return self.client.post(self.url, json=dict(instance="token", **fields))

        listing = post(action="list", path="/etc/sample")
        self.assertEqual(listing.json["entries"], [{"directory": False, "name": "config.ini"}])
        self.assertEqual(post(action="read", path="/etc/sample/link.ini").status_code, 409)
        before = post(action="read", path=self.save["path"]).json
        self.assertEqual(before["text"], "previous\n")
        self.save["revision"] = before["revision"]
        self.assertEqual(self.client.post(self.url, json=dict(self.save, text=before["text"])).json, before)
        self.assertFalse(list((root / "root").iterdir()))
        saved = self.client.post(self.url, json=self.save)
        self.assertEqual(saved.headers["Cache-Control"], "no-store")
        self.assertEqual(path.read_text(), self.save["text"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        backup = root / saved.json["backup"].lstrip("/")
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(backup.read_text(), before["text"])
        history = post(action="history", path=self.save["path"]).json["versions"]
        self.assertEqual(len(history), 1)
        fields = dict(action="previous", path=self.save["path"], version=history[0]["id"])
        self.assertEqual(post(**fields).json["text"], before["text"])
        self.assertEqual(path.read_text(), self.save["text"])
        self.assertEqual(post(**dict(fields, version="../other")).status_code, 400)
        (folder / "other.ini").write_text("another file")
        self.assertEqual(post(**dict(fields, path="/etc/sample/other.ini")).status_code, 409)
        backup.write_text("tampered")
        self.assertEqual(post(**fields).status_code, 409)
        backup.unlink()
        backup.symlink_to(path)
        self.assertEqual(post(**fields).status_code, 409)
        path.write_text("another editor")
        conflict = self.client.post(self.url, json=self.save)
        self.assertEqual(conflict.status_code, 409)
        self.assertNotIn("private", conflict.get_data(as_text=True))
        self.assertEqual(path.read_text(), "another editor")
        self.assertEqual(list((root / "root").iterdir()), [backup])
        self.assertNotIn("private draft", str(self.audit.call_args_list))


class PbsFileTests(unittest.TestCase):
    # Minimal stand-ins for the PVE modules. The listing comes from the test.
    STUBS = r"""
BEGIN { $INC{'PVE/Storage.pm'} = $INC{'PVE/PBSClient.pm'} = 1; }
sub PVE::Storage::config { {} }
sub PVE::Storage::storage_config { {type => 'pbs'} }
sub PVE::Storage::parse_volname { (undef, 'snapshot') }
sub PVE::PBSClient::new { bless {}, shift }
sub PVE::PBSClient::file_restore_list {
    die unless $_[2] eq '/root.pxar.didx/etc/example';
    [map { {filepath => MIME::Base64::encode_base64($_, ''), type => 'f', size => 2} } split /,/, $ENV{ROWS}]
}
sub PVE::PBSClient::file_restore_extract { print STDERR "extract $_[3]" }
"""

    def read(self, *rows):
        return subprocess.run(["perl", "-e", self.STUBS + files._PBS_FILE], text=True, capture_output=True, timeout=10,
                              input=json.dumps(["store", "volume", "/etc/example/app.conf"]),
                              env=dict(os.environ, ROWS=",".join(rows)))

    def test_accepts_single_and_split_archives_only(self):
        for archive in ("root.pxar.didx", "root.mpxar.didx"):
            result = self.read(archive + "/etc/example/app.conf", archive + "/etc/example/appXconf")
            self.assertEqual((result.returncode, result.stdout), (0, "2\n"), result.stderr)
            self.assertEqual(result.stderr, "extract /root.pxar.didx/etc/example/app.conf")
        for row in ("root.ppxar.didx/etc/example/app.conf", "other.pxar.didx/etc/example/app.conf",
                    "root.mpxar.didx/etc/example/appXconf", "root.pxar.didx/etc/example/app.conf/x"):
            result = self.read(row)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("extract", result.stderr)


class PbsExportTests(unittest.TestCase):
    def setUp(self):
        import lxc_pbs_export as export

        self.volume = "store:backup/ct/301/2026-01-02T03:04:05Z"
        self.export = lambda: export.export_directory(301, self.volume, "/etc/example")
        self.instance = self.enterContext(patch.object(export, "_instance", return_value="token"))
        self.enterContext(patch.object(export, "_editable", return_value=True))
        self.settings = self.enterContext(patch.object(export.archives, "_checked_settings", return_value="ok"))
        self.read = self.enterContext(patch.object(export, "_pbs_read"))
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        create = tempfile.mkdtemp
        self.stage = self.enterContext(patch.object(export.tempfile, "mkdtemp",
                                                     side_effect=lambda **kw: create(dir=self.temp)))

    @staticmethod
    def row(name, kind="f", archive="root.pxar.didx"):
        from base64 import b64encode
        path = (archive + "/etc/example/" + name).encode()
        return dict(filepath=b64encode(path).decode(), type=kind)

    def test_private_export_and_retry_do_not_overwrite(self):
        self.read.side_effect = [[self.row("sub", "d")], [self.row("sub/app.conf")], "value\n"] * 2
        first = self.export()
        self.assertEqual(first.stat().st_mode & 0o777, 0o700)
        path = first / "sub/app.conf"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.write_text("changed")
        second = self.export()
        self.assertNotEqual(first, second)
        self.assertEqual((second / "sub/app.conf").read_text(), "value\n")
        self.assertEqual(path.read_text(), "changed")
        self.settings.assert_called_with(301, "lxc", "store", self.volume, for_restore=True)

    def test_split_archives_are_listed_with_the_metadata_name(self):
        split = "root.mpxar.didx"
        self.read.side_effect = [[self.row("sub", "d", split)], [self.row("sub/app.conf", archive=split)], "value\n"]
        self.assertEqual((self.export() / "sub/app.conf").read_text(), "value\n")

    def test_refuse_links_invalid_paths_duplicates_and_large_trees(self):
        for rows in ([], [self.row("../secret")], [self.row("nested/path")], [self.row("link", "l")],
                     [self.row("a", archive="root.ppxar.didx")], [self.row("a", archive="other.pxar.didx")],
                     [self.row("dup")] * 2, [self.row(str(i)) for i in range(33)]):
            self.read.side_effect = [rows, "ok"]
            with self.assertRaises(files.Unavailable):
                self.export()
        self.stage.assert_not_called()

    def test_no_partial_output_after_failure_or_identity_change(self):
        self.read.side_effect = [[self.row("a")], files.Unavailable, [self.row("a")], "ok"]
        self.instance.side_effect = ["token", "token", "new"]
        for _ in range(2):
            with self.assertRaises(files.Unavailable):
                self.export()
        self.stage.assert_not_called()
        self.instance.side_effect = None
        self.read.side_effect = [[self.row("a")], "ok"]
        with patch("os.fchmod", side_effect=OSError), self.assertRaises(OSError):
            self.export()
        self.assertEqual(list(self.temp.iterdir()), [])
