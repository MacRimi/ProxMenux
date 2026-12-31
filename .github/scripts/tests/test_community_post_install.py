"""Run the post-install dispatcher with synthetic payloads and no network."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

MENU = Path(__file__).resolve().parents[3] / 'scripts/menus/menu_post_install.sh'

UTILS = r'''
load_language() { :; }
initialize_cache() { :; }
translate() { echo "translated $1"; }
msg_success() { echo "PAUSE $1"; }
msg_error() { echo "ERROR $1"; }
clear() { :; }
dialog() {
    if [[ -f "$BASE_DIR/visited" ]]; then
        read -r next
        echo "NEXT=$next" >&3
        return 255
    fi
    touch "$BASE_DIR/visited"
    echo 5 >&2
}
download() {
    echo "${!#}" >> "$BASE_DIR/downloads"
    printf '%s' "$PAYLOAD"
    return "$DOWNLOAD_STATUS"
}
curl() { download "$@"; }
wget() { download "$@"; }
'''


class PostInstall(unittest.TestCase):
    def run_menu(self, name='', payload='echo RAN', status=0, pbs=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'scripts/global').mkdir(parents=True)
            (root / 'scripts/menus').mkdir()
            (root / 'scripts/global/platform-functions.sh').write_text(
                'pmx_is_pbs() { ' + ('true' if pbs else 'false') + '; }')
            (root / 'scripts/menus/main_menu.sh').write_text('echo BACK')
            (root / 'utils.sh').write_text(UTILS)
            script = root / 'menu.sh'
            script.write_text(MENU.read_text().replace('/usr/local/share/proxmenux', folder))
            env = dict(PATH=os.environ['PATH'], PAYLOAD=payload, DOWNLOAD_STATUS=str(status),
                       PROXMENUX_CATALOG='1' if name else '0')
            run = subprocess.run(['bash', str(script), name], text=True, capture_output=True,
                                 timeout=5, input='answer\n\nnext\n', env=env)
            self.assertNotIn('command not found', run.stderr)
            self.assertEqual(run.stdout.count('PAUSE translated Press ENTER to continue...'), 1, run)
            return run.stdout, (root / 'downloads').read_text().splitlines()

    def test_parent_pauses_once_after_each_interactive_script(self):
        for pbs, title, filename in (
                (False, 'Proxmox VE Post Install', 'post-pve-install'),
                (False, 'Proxmox VE Microcode', 'microcode'),
                (True, 'Proxmox Backup Server Post Install', 'post-pbs-install'),
                (True, 'Proxmox Backup Server Microcode', 'pbs-microcode')):
            with self.subTest(name=title):
                out, urls = self.run_menu(title, 'read -r value; echo "RAN $value"', pbs=pbs)
                self.assertEqual(urls, ['https://raw.githubusercontent.com/community-scripts/'
                                        f'ProxmoxVE/main/tools/pve/{filename}.sh'])
                self.assertIn('RAN answer\n', out)
                self.assertNotIn('ERROR', out)

    def test_partial_or_blank_download_never_runs(self):
        for payload, code in [('echo RAN', 8), (' \n\t', 0)]:
            out, _ = self.run_menu('Proxmox VE Microcode', payload, code)
            self.assertNotIn('RAN', out)
            self.assertIn('Error: Failed to download the script.', out)

    def test_child_exit_preserves_menu_input_and_escape_returns_to_main(self):
        out, urls = self.run_menu(payload='read -r value; exit 23')
        self.assertEqual(len(urls), 1)
        self.assertIn('exit code 23', out)
        self.assertIn('NEXT=next', out)
        self.assertIn('BACK', out)
