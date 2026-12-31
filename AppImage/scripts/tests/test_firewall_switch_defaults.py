"""Proxmox leaves the datacenter firewall off and the node one on when their
`enable` option is not written."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import security_manager  # noqa: E402


class FirewallSwitchTests(unittest.TestCase):
    def status(self, cluster=None, host=None):
        with tempfile.TemporaryDirectory() as folder:
            files = {"cluster.fw": cluster, "host.fw": host}
            for name, text in files.items():
                if text is not None:
                    (Path(folder) / name).write_text(text)
            with mock.patch.object(security_manager, "HOST_FW_DIR", folder), \
                 mock.patch.object(security_manager, "CLUSTER_FW", str(Path(folder) / "cluster.fw")), \
                 mock.patch.object(security_manager, "_run_cmd", return_value=(1, "", "")), \
                 mock.patch.object(security_manager, "get_firewall_backend", return_value={
                     "backend": "iptables", "usable": True, "issue": None, "tools": [], "modules": []}):
                result = security_manager.get_firewall_status()
        return result["cluster_fw_enabled"], result["host_fw_enabled"]

    def test_defaults_of_proxmox(self):
        self.assertEqual(self.status(), (False, True))
        omitted = "[OPTIONS]\nnftables: 0\n\n[RULES]\nIN ACCEPT -p tcp -dport 22\n"
        self.assertEqual(self.status(omitted, omitted), (False, True))

    def test_a_written_option_decides(self):
        on, off = "[OPTIONS]\n\nenable: 1\n", "[OPTIONS]\nenable: 0\n"
        self.assertEqual(self.status(on, on), (True, True))
        self.assertEqual(self.status(off, off), (False, False))

    def test_only_the_options_section_counts(self):
        other = "[OPTIONS]\nnftables: 1\n[RULES]\nenable: 0\n"
        self.assertEqual(self.status(other.replace("0", "1"), other), (False, True))

    def test_timed_cluster_preview_expires_without_a_configuration_change(self):
        preview = "[OPTIONS]\nenable: 940\n"
        for now, expected in ((999, True), (1000.9, True), (1001, False)):
            with self.subTest(now=now), mock.patch("time.time", return_value=now):
                self.assertEqual(self.status(preview), (expected, True))

    def test_last_valid_enable_in_options_wins(self):
        cluster = "[OPTIONS]\nenable: 1\nEnable: 0\nenable: 1bad\n"
        host = "[OPTIONS]\nenable: 1\nenable: 0\nenable: 940\n"
        self.assertEqual(self.status(cluster, host), (False, False))
        self.assertEqual(self.status("[OPTIONS]\nenable: 1bad\n", "[OPTIONS]\nenable: 0bad\n"),
                         (False, True))

    def test_cluster_accepts_leading_zeroes_but_host_expects_one_digit(self):
        padded = "[OPTIONS]\nenable: " + "0" * 80 + "1\n"
        self.assertEqual(self.status(padded, "[OPTIONS]\nenable: 0\nenable: 01\n"),
                         (True, False))

    def test_unreadable_files_keep_the_defaults(self):
        for error in (PermissionError(), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte")):
            with self.subTest(error=type(error)), mock.patch("builtins.open", side_effect=error):
                self.assertEqual(self.status(), (False, True))


if __name__ == "__main__":
    unittest.main()
