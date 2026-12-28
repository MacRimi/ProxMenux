"""Render both CLI logo layouts with an isolated installation directory."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

UTILS = Path(__file__).resolve().parents[1] / 'scripts/utils.sh'


class ReleaseHeader(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = self.root / 'config.json'
        self.stable = self.root / 'version.txt'
        self.beta = self.root / 'beta_version.txt'
        self.stable.write_text('1.3.1\n')
        self.config.write_text('{}')
        source = UTILS.read_text()
        self.assertIn('BASE_DIR="/usr/local/share/proxmenux"', source)
        (self.root / 'utils.sh').write_text(source.replace(
            'BASE_DIR="/usr/local/share/proxmenux"', 'BASE_DIR="$PWD"'))

    def render(self, ssh, title):
        command = """
source ./utils.sh
clear() { :; }
who() { :; }
show_proxmenux_logo
"""
        result = subprocess.run(['bash', '--noprofile', '--norc', '-c', command],
                                cwd=self.root, capture_output=True, text=True, timeout=5,
                                env={'PATH': os.environ['PATH'], 'TERM': 'xterm',
                                     'SSH_TTY': '/dev/pts/1' if ssh else ''})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 14 if ssh else 11)
        self.assertTrue(lines[4 if ssh else 2].endswith(f'\033[1m{title}\033[0m'))
        self.assertEqual(result.stdout.count('ProxMenux'), 1)

    def test_both_layouts_follow_config_not_leftover_files_or_branch(self):
        self.config.write_text('{"install_branch":"develop"}')
        self.beta.write_bytes(b' \t1.03.1.007 \r\nignored')
        for ssh in (True, False):
            self.render(ssh, 'ProxMenux - 1.3.1')
        self.config.write_text('{"beta_program":{"status":"active"},"install_branch":"main"}')
        for ssh in (True, False):
            self.render(ssh, 'ProxMenux - 1.03.1.007 beta')

    def test_beta_fallback_keeps_channel_and_trims_first_line(self):
        self.config.write_text('{"beta_program":{"status":"active"}}')
        self.stable.write_text('  1.3.1  ')
        self.render(True, 'ProxMenux - 1.3.1 beta')
        self.beta.write_text('  \t\r\n1.9')
        self.render(False, 'ProxMenux - 1.3.1 beta')
        self.stable.unlink()
        self.render(True, 'ProxMenux')

    def test_missing_invalid_or_empty_inputs_keep_brand_only(self):
        self.config.unlink()
        self.render(True, 'ProxMenux')
        for data in ('not json', '', '  ', 'null', '[]'):
            self.config.write_text(data)
            self.render(False, 'ProxMenux')
        self.config.write_text('{}')
        for data in ('', ' \t\n', r'1.2\c', '1.2\x1b[0m'):
            self.stable.write_text(data)
            self.render(True, 'ProxMenux')
        self.stable.unlink()
        self.render(False, 'ProxMenux')
        self.stable.mkdir()
        self.render(True, 'ProxMenux')


if __name__ == '__main__':
    unittest.main()
