"""Offline checks for explicit, bounded guest log forwarding."""
from argparse import Namespace
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
import tempfile
import sqlite3
import socket
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage/scripts"))
import guest_journal_forward as relay


class GuestSyslogTest(unittest.TestCase):
    def test_guest_lines_go_only_to_the_dedicated_socket(self):
        self.assertEqual(relay.SYSLOG_SOCKET, Path("/run/proxmenux-guest.sock"))
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
            path = Path(temp) / "guest"
            receiver.bind(str(path))
            receiver.settimeout(1)
            connect = socket.socket.connect

            def only_test_receiver(sock, address):
                self.assertEqual(address, str(path))
                return connect(sock, address)

            with patch.object(relay, "SYSLOG_SOCKET", path), patch.object(socket.socket, "connect", only_test_receiver):
                for guest in ("lxc-321", "qemu-321"):
                    relay.syslog(guest, [("3", "Failed to start worker.service"), ("", "next entry")])
                    self.assertEqual(receiver.recv(512), f"<131>proxmenux-guest: {guest} Failed to start worker.service".encode())
                    self.assertEqual(receiver.recv(512), f"<134>proxmenux-guest: {guest} next entry".encode())

    def test_missing_or_redirected_receiver_never_falls_back_to_the_host(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
            path = Path(temp) / "guest"
            host = Path(temp) / "host"
            receiver.bind(str(host))
            with patch.object(relay, "SYSLOG_SOCKET", path, create=True), patch.object(relay.socket, "socket") as send:
                with self.assertRaises(OSError):
                    relay.syslog("lxc-321", [("3", "private line")])
                path.symlink_to(host)
                with self.assertRaises(OSError):
                    relay.syslog("lxc-321", [("3", "private line")])
                path.unlink()
                os.link(host, path)
                with self.assertRaises(OSError):
                    relay.syslog("lxc-321", [("3", "private line")])
                send.assert_not_called()

    def test_wrong_owner_and_receiver_failure_are_reported_without_guest_text(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
            path = Path(temp) / "guest"
            receiver.bind(str(path))
            with patch.object(relay, "SYSLOG_SOCKET", path), patch.object(relay.os, "geteuid", return_value=os.geteuid() + 1), \
                    patch.object(relay.socket, "socket") as send:
                with self.assertRaises(OSError):
                    relay.syslog("lxc-321", [("3", "private line")])
                send.assert_not_called()
        with patch.object(sys, "argv", ["forward", "lxc", "321", "--syslog", "--send"]), \
                patch.object(relay.os, "geteuid", return_value=0), \
                patch.object(relay, "forward", side_effect=OSError("private line")), \
                self.assertRaises(SystemExit) as failure:
            relay.main()
        self.assertIn(str(relay.SYSLOG_SOCKET), str(failure.exception))
        self.assertNotIn("private line", str(failure.exception))


class JournalReadTest(unittest.TestCase):
    def test_raw_limits_and_truncated_vm_output_never_yield_partial_logs(self):
        for source in (relay.lxc_files, relay.vm_journal):
            with patch.object(source, "_instance", return_value="current"), patch.object(source, "bounded_run") as read:
                read.side_effect = source.ProbeError("output_limit")
                with self.assertRaises(relay.lxc_files.JournalTooLarge):
                    source.preview(321, "journal", "current")
                read.side_effect = source.ProbeError("timeout")
                with self.assertRaises(relay.lxc_files.Unavailable) as error:
                    source.preview(321, "journal", "current")
                self.assertIs(type(error.exception), relay.lxc_files.Unavailable)
        with patch.object(relay.vm_journal, "_instance", return_value="current"), \
                patch.object(relay.vm_journal, "bounded_run") as read:
            for data in ({"out-truncated": True}, {"out-data": "x" * (192 * 1024 + 1)}):
                read.return_value = json.dumps({"exited": 1, "exitcode": 0, **data})
                with self.assertRaises(relay.lxc_files.JournalTooLarge):
                    relay.vm_journal.preview(321, "journal", "current")


class ForwardTest(unittest.TestCase):
    def setUp(self):
        self.args = Namespace(retain_days=None, prune=False, loki=None, syslog=True, ca=None, kind="lxc", vmid=321,
                              service="demo", follow=False, send=False)
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.source = self.enterContext(patch.object(relay.lxc_files, "preview"))
        self.local = self.enterContext(patch.object(relay, "syslog"))
        self.listing = {"instance": "current", "files": [{"key": "journal"}]}
        self.data = {"journal": [{"priority": "4", "service": "demo"}, {"priority": "6", "service": "other"}],
                     "text": "synthetic\\nvalue\nunselected"}

    def test_retention_uses_age_and_size_even_after_many_small_polls(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "logs"
        self.enterContext(patch.object(relay, "ARCHIVE", root))
        with patch.object(relay.time, "time", return_value=100):
            relay.retain("lxc-321", "first", [("4", "first")], 7)
        with contextlib.closing(sqlite3.connect(root / "lxc-321.sqlite")) as db:
            with db:
                db.executemany("INSERT INTO batches(instance,collected,expires,payload) VALUES(?,?,?,?)",
                               (("same", t, t + 7 * 86400, b'[["4","ok"]]') for t in range(110, 41070, 10)))
            with patch.object(relay.time, "time", return_value=41070):
                relay.retain("lxc-321", "last", [("4", "last")], 7)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM batches").fetchone()[0], 4098)
            with patch.object(relay.time, "time", return_value=100 + 7 * 86400):
                relay.retain("lxc-321")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM batches").fetchone()[0], 4097)

    def test_follow_waits_for_backup_only_and_keeps_window_and_identity(self):
        self.args.follow = self.args.send = True
        newer = {"journal": self.data["journal"] + [{"priority": "5", "service": "demo"}],
                 "text": self.data["text"] + "\nnew"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(relay.lxc_files, "_CONFIG", Path(tmp)), \
                patch.object(relay.vm_journal.pve_mirror, "PVE_DIR", tmp), patch.object(relay.time, "sleep"):
            (Path(tmp) / "local/qemu-server").mkdir(parents=True)
            for kind, source, directory in [("lxc", relay.lxc_files, Path(tmp)),
                                            ("qemu", relay.vm_journal, Path(tmp) / "local/qemu-server")]:
                self.args.kind = kind
                conf = directory / "321.conf"
                conf.write_text("lock: migrate\n")
                with self.assertRaises(relay.lxc_files.Unavailable) as error:
                    source._instance(321)
                self.assertIs(type(error.exception), relay.lxc_files.Unavailable)
                for name in ("snapshot", "snapshot-delete", "backup") if kind == "lxc" else ("backup",):
                    conf.write_text(f"lock: {name}\n")
                    with self.assertRaises(relay.lxc_files.BackupLocked) as locked:
                        source._instance(321)
                for resumed in (newer, relay.lxc_files.Unavailable):
                    self.local.reset_mock()
                    with patch.object(source, "preview", side_effect=[
                            self.listing, self.data, locked.exception, resumed, KeyboardInterrupt]) as preview:
                        with self.assertRaises(KeyboardInterrupt if resumed is newer else relay.lxc_files.Unavailable):
                            relay.forward(self.args)
                        self.assertGreaterEqual(preview.call_count, 4)
                        for call in preview.call_args_list[1:]:
                            self.assertEqual(call.args, (321, "journal", "current"))
                    if resumed is newer:
                        self.assertEqual(self.local.call_count, 2)
                        self.local.assert_called_with(f"{kind}-321", [("5", "new")])
                    else:
                        self.local.assert_called_once()

    def test_follow_times_out_but_one_shot_does_not_wait(self):
        with patch.object(relay.time, "sleep") as sleep, patch.object(relay.time, "monotonic", side_effect=[0, 0, 301]):
            self.source.side_effect = [self.listing, relay.lxc_files.BackupLocked, self.listing,
                                       relay.lxc_files.BackupLocked, relay.lxc_files.BackupLocked]
            with self.assertRaises(relay.lxc_files.BackupLocked):
                relay.forward(self.args)
            sleep.assert_not_called()
            self.args.follow = self.args.send = True
            with self.assertRaises(relay.lxc_files.BackupLocked):
                relay.forward(self.args)
            sleep.assert_called_once_with(10)
            self.local.assert_not_called()

    def test_follow_never_waits_without_a_pinned_instance(self):
        self.args.follow = self.args.send = True
        self.source.side_effect = relay.lxc_files.BackupLocked
        with patch.object(relay.time, "sleep") as sleep, self.assertRaises(relay.lxc_files.BackupLocked):
            relay.forward(self.args)
        sleep.assert_not_called()
        self.source.assert_called_once_with(321)
        self.local.assert_not_called()

    def test_oversized_preview_explains_limit_before_filtering(self):
        def read(*args):
            if len(args) == 1:
                return self.listing
            return relay.lxc_files.journal_preview((json.dumps({"MESSAGE": "private" * 50}) + "\n") * 200, 321)
        self.source.side_effect = read
        with patch.object(sys, "argv", ["forward", "lxc", "321", "--syslog", "--send", "--service", "demo"]), \
                patch.object(relay.os, "geteuid", return_value=0), self.assertRaises(SystemExit) as failure:
            relay.main()
        message = str(failure.exception)
        for word in ("200", "64 KiB", "--service"):
            self.assertIn(word, message)
        self.assertNotIn("private", message)
        self.local.assert_not_called()

    def test_retention_and_offline_prune(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "logs"
        self.enterContext(patch.object(relay, "ARCHIVE", root))
        self.args.retain_days, self.args.syslog = 2, False
        self.source.side_effect = [self.listing, self.data] * 2
        relay.forward(self.args)
        self.assertFalse(root.exists())
        self.args.send = True
        with patch.object(relay.time, "time", return_value=100):
            relay.forward(self.args)
        db = root / "lxc-321.sqlite"
        self.assertEqual(db.stat().st_mode & 0o777, 0o600)
        with contextlib.closing(sqlite3.connect(db)) as conn:
            row = conn.execute("SELECT instance,expires,payload FROM batches").fetchone()
            self.assertEqual(row[:2], ("current", 172900))
            self.assertEqual(json.loads(row[2]), [["4", "synthetic\\nvalue"]])
            self.args.prune, self.args.send = True, False
            for stamp, count in [(172899, 1), (172900, 0), (172901, 0)]:
                with patch.object(relay.time, "time", return_value=stamp):
                    relay.forward(self.args)
                self.assertEqual(conn.execute("SELECT count(*) FROM batches").fetchone()[0], count)
        self.local.assert_not_called()
        self.assertNotIn("synthetic", self.output.getvalue())

    def test_budget_and_unsafe_paths(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "logs"
        self.enterContext(patch.object(relay, "ARCHIVE", root))
        with patch.object(relay, "MAX_BYTES", 15):
            for key in ["old", "new"]:
                relay.retain("lxc-321", key, [("4", key)], 1)
            with self.assertRaises(ValueError):
                relay.retain("lxc-321", "huge", [("4", "x" * 50)], 1)
        db = root / "lxc-321.sqlite"
        with contextlib.closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute("SELECT instance FROM batches").fetchall(), [("new",)])
        (root / "qemu-321.sqlite").symlink_to(db)
        with self.assertRaises(OSError):
            relay.retain("qemu-321")
        root.chmod(0o755)
        with self.assertRaises(OSError):
            relay.retain("lxc-321")

    def test_explicit_and_filtered(self):
        self.source.side_effect = [self.listing, self.data] * 2
        relay.forward(self.args)
        self.local.assert_not_called()
        self.args.send = True
        relay.forward(self.args)
        self.local.assert_called_once_with("lxc-321", [("4", "synthetic\\nvalue")])
        self.assertNotIn("synthetic", self.output.getvalue())

    def test_follow_stops_at_identity_change(self):
        self.args.follow = self.args.send = True
        self.args.kind = "qemu"
        with patch.object(relay.vm_journal, "preview", side_effect=[
                self.listing, self.data, self.data, relay.lxc_files.Unavailable]) as vm, patch.object(relay.time, "sleep"):
            with self.assertRaises(relay.lxc_files.Unavailable):
                relay.forward(self.args)
            vm.assert_called_with(321, "journal", "current")
        self.local.assert_called_once()
        self.source.assert_not_called()

    def test_quiet_service_rotates_out_without_losing_the_window(self):
        self.args.follow = self.args.send = True
        other = {"journal": [{"priority": "6", "service": "other"}], "text": "unselected"}
        self.source.side_effect = [self.listing, self.data, other, KeyboardInterrupt]
        with patch.object(relay.time, "sleep"), self.assertRaises(KeyboardInterrupt):
            relay.forward(self.args)
        self.local.assert_called_once()

    def test_overlap(self):
        self.assertEqual(relay.delta(["a", "b"], ["b", "b"]), ["b"])
        self.assertEqual(relay.delta(["a"], ["a"]), [])
        with self.assertRaises(ValueError):
            relay.delta(["lost"], ["current"])

    def test_destination_validation(self):
        for origin in ("http://example.test", "https://u:p@example.test", "https://example.test/x",
                       "https://example.test?auth=a", "https://example.test:0", "file:///tmp/test"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                relay.endpoint(origin, None)
        with patch.object(relay.ssl, "create_default_context") as tls:
            relay.endpoint("https://example.test", "ca.crt")
            tls.assert_called_once_with(cafile="ca.crt")

    def test_no_redirect_or_logging_response(self):
        conn = Mock()
        conn.getresponse.return_value.status = 302
        with self.assertRaises(OSError):
            relay.push(conn, "qemu-321", [("2", "test")])
        conn.close.assert_called_once()
        conn.request.assert_called_once()
        method, path, body = conn.request.call_args.args
        self.assertEqual((method, path), ("POST", "/loki/api/v1/push"))
        self.assertEqual(json.loads(body)["streams"][0]["values"][0][1], "test")


if __name__ == "__main__":
    unittest.main()
