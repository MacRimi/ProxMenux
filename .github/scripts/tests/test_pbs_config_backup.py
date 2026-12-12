"""PBS configuration export with a disposable tree and a stand-in for interactive age."""
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts/backup_restore/pbs_config_backup.sh'
MENU = ROOT / 'scripts/menus/pbs_menu.sh'

# Simulate only the two age calls to exercise the shell's error handling
# without a TTY, a key or any real PBS data. Never invoked by the product.
EXPORT = r"""
source "$1"
age() {
    case "$1" in
        -p) [[ $# == 1 ]] || return 1
            cat || return 1
            [[ "$FAULT" != encrypt ]] ;;
        -d) [[ $# == 2 ]] || return 1
            if [[ "$FAULT" == corrupt ]]; then printf invalid; return; fi
            cat "$2" || return 1
            [[ "$FAULT" != verify ]] ;;
        *) return 1 ;;
    esac
}
tar() {
    command tar "$@" || return 1
    [[ "$FAULT" != read || "$1" != --one-file-system ]]
}
archive=$(pbs_export_config "$2" "$3") || exit 1
printf '%s\n' "$archive"
"""


class PBSConfigBackupTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.work = Path(private.name)
        self.config = self.work / 'etc/proxmox-backup'
        self.config.mkdir(parents=True)
        self.out = self.work / 'root'
        self.out.mkdir()

    def export(self, fault=''):
        return subprocess.run(['bash', '-c', EXPORT, 'fixture', str(SCRIPT),
                               str(self.config.parent), str(self.out)],
                              env={**os.environ, 'FAULT': fault}, capture_output=True,
                              text=True, timeout=15)

    def test_round_trip_preserves_private_modes_and_does_not_follow_links(self):
        (self.config / 'user.cfg').write_text('local user fixture')
        (self.config / 'user.cfg').chmod(0o600)
        (self.config.parent / 'unrelated').write_text('outside')
        (self.config / 'link').symlink_to('../unrelated')
        result = self.export()
        self.assertEqual(result.returncode, 0, result.stderr)
        archive = Path(result.stdout.strip())
        self.assertEqual([archive], list(self.out.iterdir()))
        self.assertTrue(archive.name.endswith('.tar.gz.age'))
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        with tarfile.open(archive, 'r:gz') as backup:
            self.assertTrue(backup.getmember('proxmox-backup/link').issym())
            self.assertNotIn('unrelated', backup.getnames())
            user = backup.getmember('proxmox-backup/user.cfg')
            self.assertEqual(user.mode & 0o777, 0o600)
            self.assertEqual(backup.extractfile(user).read(), b'local user fixture')

    def test_errors_on_either_side_of_a_pipe_preserve_existing_backups(self):
        (self.config / 'datastore.cfg').write_text('fixture')
        previous = self.out / 'earlier.tar.gz.age'
        previous.write_text('earlier')
        for fault in ('read', 'encrypt', 'verify', 'corrupt'):
            with self.subTest(fault=fault):
                result = self.export(fault)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')
                self.assertEqual(list(self.out.iterdir()), [previous])
                self.assertEqual(previous.read_text(), 'earlier')

    def test_empty_config_datastore_or_linked_config_is_refused(self):
        self.assertNotEqual(self.export().returncode, 0)
        (self.config / 'user.cfg').touch()
        (self.config / '.chunks').mkdir()
        self.assertNotEqual(self.export().returncode, 0)
        (self.config / '.chunks').rmdir()
        self.config.rename(self.work / 'elsewhere')
        self.config.symlink_to(self.work / 'elsewhere')
        self.assertNotEqual(self.export().returncode, 0)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_platform_privilege_dependency_and_cancel_guards(self):
        guard = self.work / 'backup.sh'
        src = SCRIPT.read_text().replace('/usr/local/share/proxmenux', '$FIXTURE')
        src = src.replace('$EUID', '$TEST_UID')
        self.assertIn('pbs_export_config /etc /root', src)
        guard.write_text(src.replace('pbs_export_config /etc /root', 'echo attempted >&2'))
        (self.work / 'scripts/global').mkdir(parents=True)
        (self.work / 'scripts/global/platform-functions.sh').write_text("""
pmx_is_pbs() { [[ "$PLATFORM" == pbs ]]; }
pmx_platform_field() { echo "$SUPPORTED"; }
""")
        (self.work / 'utils.sh').write_text("""
load_language() { :; }
initialize_cache() { :; }
translate() { echo "$1"; }
msg_error() { echo "$1"; }
dialog() { echo "$*"; return 1; }
if [[ "$HAS_AGE" == yes ]]; then age() { return 1; }; fi
PATH="$FIXTURE"
""")
        for platform, supported, uid, age, status, message in (
            ('pve', 'true', '0', 'yes', 1, 'supports PBS'),
            ('pbs', 'false', '0', 'yes', 1, 'supports PBS'),
            ('pbs', 'true', '1000', 'yes', 1, 'as root'),
            ('pbs', 'true', '0', 'no', 1, 'Install the Debian package age'),
            ('pbs', 'true', '0', 'yes', 0, '--defaultno'),
        ):
            with self.subTest(message=message):
                result = subprocess.run(
                    ['bash', str(guard)], capture_output=True, text=True, timeout=5,
                    env={**os.environ, 'FIXTURE': str(self.work), 'TEST_UID': uid,
                         'PLATFORM': platform, 'SUPPORTED': supported, 'HAS_AGE': age})
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(message, result.stdout)
                self.assertEqual(result.stderr, '')

    def test_pbs_menu_and_translations(self):
        self.assertIn('7) bash "$LOCAL_SCRIPTS/backup_restore/pbs_config_backup.sh"', MENU.read_text())
        labels = re.findall(r"translate '([^']+)'", SCRIPT.read_text())
        for catalog in (ROOT / 'lang').glob('*.json'):
            messages = json.loads(catalog.read_text())
            for label in labels:
                with self.subTest(language=catalog.stem, label=label):
                    self.assertTrue(messages.get(label))
