"""On-demand guest file previews. No host paths or real guests are used."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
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


class PreviewTests(unittest.TestCase):
    def setUp(self):
        scope = functions(SCRIPTS / "flask_server.py", "api_lxc_files", g=g, request=request, jsonify=jsonify)
        app = Flask(__name__)
        app.add_url_rule(ROUTE, view_func=auth.require_admin_scope(scope["api_lxc_files"]))
        self.client = app.test_client()
        self.identity = self.enterContext(patch.object(auth, "request_identity"))
        self.identity.return_value = ("password", auth._identity("example", "admin"), None)
        self.enterContext(patch("access_log.refused"))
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
                                       "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,UNIT,SYSLOG_IDENTIFIER"],
                                      13, output_bytes=192 * 1024)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json, {
            "text": "1970-01-01T00:00:01Z job.service: <b>message</b>��\\nmore",
            "journal": [{"service": "job.service", "priority": "0"}],
        })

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

    @unittest.skipUnless(Path("/proc/self/stat").is_file(), "Linux procfs")
    def test_a_config_change_invalidates_an_earlier_listing(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(files, "_CONFIG", Path(tmp)), \
                patch.object(files.guest_exec, "status", return_value=(True, str(os.getpid()))), \
                patch.object(files, "bounded_run", return_value="/etc/hosts\n") as probe:
            config = Path(tmp) / "301.conf"
            config.write_text("hostname: original\n", encoding="utf-8")
            instance = files.preview(301)["instance"]
            config.write_text("hostname: replacement\n", encoding="utf-8")
            self.assertRaises(files.Unavailable, files.preview, 301, "hosts", instance)
            probe.assert_called_once()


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
