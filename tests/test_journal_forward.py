"""Offline checks for explicit, bounded guest log forwarding."""
from argparse import Namespace
import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
import tempfile
import sqlite3
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage/scripts"))
import guest_journal_forward as relay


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
