"""pct destroy removes the guest firewall of the container an update or a
recreation replaces. The new container gets it back as soon as it is created,
before anything starts it: its health check never runs without the rules."""

from pathlib import Path
import json
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = (ROOT / "remote/install_oci.sh").read_text()


def restore(journal, directory):
    function = re.search(r"^restore_transaction_firewall\(\) \{\n.*?^\}\n", INSTALLER, re.M | re.S).group(0)
    function = function.replace("/etc/pve/firewall", str(directory))
    script = ("VMID=900\ntranslate() { printf '%s' \"$1\"; }\ndie() { echo \"[ERROR] $*\"; exit 1; }\n"
              f"oci_log() {{ :; }}\n{function}\nrestore_transaction_firewall\n")
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    if journal is not None:
        env["PROXMENUX_OCI_TRANSACTION"] = str(journal)
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)


class FirewallBeforeFirstStart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_the_saved_rules_are_written_exactly(self):
        rules = "[OPTIONS]\nenable: 1\n\n[RULES]\nIN ACCEPT -p tcp -dport 443\n"
        journal = self.dir / "journal.json"
        journal.write_text(json.dumps({"firewall_config": rules}))
        result = restore(journal, self.dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.dir / "900.fw").read_text(), rules)

    def test_nothing_is_written_without_saved_rules_or_outside_an_operation(self):
        journal = self.dir / "journal.json"
        journal.write_text(json.dumps({"firewall_config": None}))
        for path in (journal, None):
            with self.subTest(journal=path):
                self.assertEqual(restore(path, self.dir).returncode, 0)
                self.assertFalse((self.dir / "900.fw").exists())

    def test_it_comes_right_after_the_creation_and_before_any_start(self):
        created = INSTALLER.index('msg_ok "$(translate "Container created:") CT $VMID ($HOSTNAME)"')
        restored = INSTALLER.index("\nrestore_transaction_firewall\n")
        self.assertLess(created, restored)
        later = INSTALLER[created:]
        first_start = re.search(r"pct start \"\$VMID\"", later).start()
        self.assertLess(later.index("\nrestore_transaction_firewall\n"), first_start)


if __name__ == "__main__":
    unittest.main()
