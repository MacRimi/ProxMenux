"""The cleanup of duplicate APT sources comments out only a real copy of a line:
a deb-src line is not a copy of its deb line, and two repositories that share
the same options in brackets are different repositories."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
COMMON = (ROOT / "scripts/global/common-functions.sh").read_text()
SOURCES = """\
deb http://ftp.es.debian.org/debian trixie main contrib non-free-firmware
deb-src http://ftp.es.debian.org/debian trixie main contrib non-free-firmware
deb http://ftp.es.debian.org/debian trixie-backports main contrib non-free-firmware
deb-src http://ftp.es.debian.org/debian trixie-backports main contrib non-free-firmware
deb [arch=amd64 signed-by=/usr/share/keyrings/a.gpg] https://one.example/debian trixie main
deb [arch=amd64 signed-by=/usr/share/keyrings/a.gpg] https://two.example/debian stable main
deb http://ftp.es.debian.org/debian trixie main contrib
"""


def function(name):
    return re.search(rf"^{name}\(\) {{\n.*?^}}\n", COMMON, re.M | re.S).group(0)


def bash_with_maps():
    bash = shutil.which("bash")
    if not bash:
        return None
    major = subprocess.run([bash, "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True).stdout
    return bash if major.strip().isdigit() and int(major) >= 4 else None


@unittest.skipUnless(bash_with_maps(), "needs bash 4 or later")
class DuplicateCleanupTests(unittest.TestCase):
    def cleanup(self, name):
        with tempfile.TemporaryDirectory() as tmp:
            sources = Path(tmp) / "sources.list"
            sources.write_text(SOURCES)
            body = function(name).replace('"/etc/apt/sources.list"', f'"{sources}"') \
                .replace('"/var/backups/proxmenux/apt"', f'"{tmp}/backups"')
            script = "\n".join([
                'translate() { printf "%s" "$1"; }', "msg_info() { :; }", "msg_ok() { :; }",
                "pmx_journal_context() { :; }", 'pmx_write_file() { cat > "$1"; }',
                "apt-get() { :; }", function("pmx_apt_line_key"), body, name])
            subprocess.run([bash_with_maps(), "-c", script], check=True, capture_output=True, text=True)
            return sources.read_text().splitlines()

    def test_only_the_repeated_line_is_commented(self):
        for name in ("cleanup_duplicate_repos_pve9", "cleanup_duplicate_repos_pve8"):
            with self.subTest(name=name):
                lines = self.cleanup(name)
                expected = SOURCES.splitlines()
                expected[-1] = "# " + expected[-1]
                self.assertEqual(lines, expected)


if __name__ == "__main__":
    unittest.main()
