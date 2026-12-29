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

    def test_exported_title_and_dialog_backtitles(self):
        bindir = self.root / 'bin'
        bindir.mkdir()
        for name in ('dialog', 'whiptail'):
            stub = bindir / name
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\nexit "${STUB_CODE:-0}"\n')
            stub.chmod(0o755)
        env = {'PATH': f'{bindir}:{os.environ["PATH"]}', 'TERM': 'xterm'}

        def run(command):
            result = subprocess.run(['bash', '--noprofile', '--norc', '-c', command],
                                    cwd=self.root, capture_output=True, text=True, timeout=5,
                                    env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.splitlines()

        self.assertEqual(run('source ./utils.sh; printf "%s" "$PROXMENUX_TITLE"'),
                         ['ProxMenux - 1.3.1'])
        lines = run('source ./utils.sh; dialog --backtitle "ProxMenux" --title Test --msgbox Body 8 40')
        self.assertEqual(lines[1], 'ProxMenux - 1.3.1')
        lines = run('source ./utils.sh; whiptail --backtitle "ProxMenux Configuration" --title Test --msgbox Body 8 40')
        self.assertEqual(lines[1], 'ProxMenux - 1.3.1 Configuration')
        self.config.write_text('{"beta_program":{"status":"active"}}')
        self.beta.write_text('1.4.0\n')
        lines = run('source ./utils.sh; dialog --backtitle=ProxMenux --title Test --msgbox Body 8 40')
        self.assertEqual(lines[0], '--backtitle=ProxMenux - 1.4.0 beta')
        lines = run('source ./utils.sh; whiptail --backtitle "ProxMenuX" --title Test --msgbox Body 8 40')
        self.assertEqual(lines[1], 'ProxMenux - 1.4.0 beta')
        lines = run('source ./utils.sh; bash -c \'source ./utils.sh; dialog --backtitle "ProxMenux" --title Test --msgbox Body 8 40\'')
        self.assertEqual(lines[1], 'ProxMenux - 1.4.0 beta')

        self.assertEqual(run('source ./utils.sh; source ./utils.sh; '
                             'dialog --backtitle "$PROXMENUX_TITLE" --title "ProxMenux"'),
                         ['--backtitle', 'ProxMenux - 1.4.0 beta', '--title', 'ProxMenux'])
        self.assertEqual(run('source ./utils.sh; dialog --backtitle "$PROXMENUX_TITLE Configuration"'),
                         ['--backtitle', 'ProxMenux - 1.4.0 beta Configuration'])
        self.assertEqual(run('source ./utils.sh; dialog --backtitle Other --msgbox "" 9 44'),
                         ['--backtitle', 'Other', '--msgbox', '', '9', '44'])
        self.assertEqual(run('source ./utils.sh; dialog --menu Pick 8 40 1 --backtitle ProxMenux'),
                         ['--menu', 'Pick', '8', '40', '1', '--backtitle', 'ProxMenux'])
        self.assertEqual(run("source ./utils.sh; bash -c 'echo \"$PROXMENUX_TITLE\"; type -t dialog'"),
                         ['ProxMenux - 1.4.0 beta', 'file'])
        self.assertEqual(run('dialog() { echo local; }; source ./utils.sh; dialog'), ['local'])
        self.assertEqual(run('PATH=/nonexistent; source ./utils.sh; '
                             'type -t dialog || echo missing; type -t whiptail || echo missing'),
                         ['missing', 'missing'])
        for tool, status in (('dialog', 255), ('whiptail', 1)):
            self.assertEqual(run(f'source ./utils.sh; STUB_CODE={status} {tool} '
                                 '--backtitle ProxMenux >/dev/null; echo $?'), [str(status)])

        root = Path(__file__).resolve().parents[1]
        oci_src = root / 'oci' / 'src'
        script = (
            'import os, sys; sys.path.insert(0, sys.argv[1]); '
            'from proxmenux_oci import ui, console; '
            'assert ui.DialogUI().backtitle == "ProxMenux - 1.4.0 beta"; '
            'calls = []; '
            'console.subprocess.run = lambda cmd, **kw: calls.append(cmd) or type("R", (), {"returncode": 0})(); '
            'console.ask_yes_no("Continue?"); '
            'assert calls and calls[0][2] == "ProxMenux - 1.4.0 beta" and calls[0][4] == "ProxMenux - 1.4.0 beta"'
        )
        result = subprocess.run(['python3', '-c', script, str(oci_src)],
                                cwd=self.root, capture_output=True, text=True, timeout=5,
                                env=dict(env, PROXMENUX_TITLE='ProxMenux - 1.4.0 beta',
                                         PYTHONPATH=str(oci_src)))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_backup_window_title_rejects_terminal_controls(self):
        library = UTILS.parent / 'backup_restore/lib_host_backup_common.sh'
        command = """
source "$1"
HB_STATE_DIR=$PWD
clear() { :; }
dialog() { return 1; }
hb_ask_pbs_encryption
"""
        for title, expected in (('ProxMenux - 1.4.0 beta', 'ProxMenux - 1.4.0 beta'),
                                ('ProxMenux - 1.4\007\033]0;unexpected', 'ProxMenux')):
            result = subprocess.run(['bash', '-c', command, 'bash', str(library)], cwd=self.root,
                                    env={'PATH': os.environ['PATH'], 'PROXMENUX_TITLE': title},
                                    check=True, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.stdout, f'\033]0;{expected}\007')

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
