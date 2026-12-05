"""The .link files written by persistent_network 1.0 are recognised for
migration whatever the case of their MAC address (#768)."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FUNCTIONS = ROOT / "scripts" / "global" / "utils-install-functions.sh"


def matcher():
    text = FUNCTIONS.read_text()
    match = re.search(r"^_pmx_link_matches_legacy_10\(\) \{.*?^\}", text, re.S | re.M)
    assert match, "matcher not found"
    return match.group(0)


def is_legacy(directory, name, content):
    path = Path(directory) / name
    path.write_text(content)
    script = matcher() + '\n_pmx_link_matches_legacy_10 "$1"'
    return subprocess.run(["bash", "-c", script, "bash", str(path)]).returncode == 0


class LegacyLinkFiles(unittest.TestCase):
    def test_lowercase_mac_written_by_1_0(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertTrue(is_legacy(directory, "10-nic4.link",
                                      "[Match]\nMACAddress=58:47:ca:7a:b2:6f\n\n[Link]\nName=nic4\n"))

    def test_uppercase_mac(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertTrue(is_legacy(directory, "10-nic3.link",
                                      "[Match]\nMACAddress=58:47:CA:7A:B2:6F\n\n[Link]\nName=nic3\n"))

    def test_file_changed_by_hand_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(is_legacy(directory, "10-nic9.link",
                                       "[Match]\nMACAddress=58:47:ca:7a:b2:6f\n\n[Link]\nName=nic9\nMTUBytes=9000\n"))

    def test_name_must_match_the_file(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(is_legacy(directory, "10-nic1.link",
                                       "[Match]\nMACAddress=58:47:ca:7a:b2:6f\n\n[Link]\nName=nic2\n"))

    def test_update_is_offered_again(self):
        for script in ("auto_post_install.sh", "customizable_post_install.sh"):
            text = (ROOT / "scripts" / "post_install" / script).read_text()
            self.assertIn('setup_persistent_network() {\n    local FUNC_VERSION="1.3"', text, script)


if __name__ == "__main__":
    unittest.main()
