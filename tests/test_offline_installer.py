"""Run both local preflights without executing system installation commands."""
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALLERS = ('install_proxmenux.sh', 'install_proxmenux_beta.sh')


class OfflineInstall(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'local kit'
        for file in ('menu', 'version.txt', 'beta_version.txt', 'scripts/utils.sh',
                     'scripts/menus/main_menu.sh', 'plugins/README.md',
                     'scripts/console/proxmenux-console', 'oci/remote/install_oci.sh',
                     'oci/catalog/index.json', 'oci/src/proxmenux_oci/cli.py',
                     *('lang/' + code + '.json' for code in 'de es fr it pt ru sk sv'.split())):
            path = self.root / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture')
        for file in ('AppImage/scripts/appimage_arch.sh', 'scripts/global/offline_install.sh'):
            path = self.root / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / file).read_bytes())
        for suffix in ('', '-aarch64'):
            image = self.root / 'AppImage' / f'ProxMenux-1.0{suffix}.AppImage'
            image.write_bytes(b'fixture')
            image.with_name(f'ProxMenux-Monitor{suffix}.AppImage.sha256').write_text(
                hashlib.sha256(image.read_bytes()).hexdigest() + '  ' + image.name + '\n')
        for installer in INSTALLERS:
            source = (ROOT / installer).read_text()
            # Keep argument handling and the real architecture and checksum logic.
            # Exclude old-clone cleanup, the root check and every install action.
            script = source[source.index('LOCAL_INSTALL=0'):source.index('    trap remove_install_tree EXIT')]
            script += '    exit 42\nfi\n'
            script += source[source.index('select_monitor_appimage_arch()'):source.index('get_appimage_version()')]
            script += '''
jq() { :; }
dialog() { :; }
whiptail() { :; }
curl() { :; }
git() { :; }
uname() { echo "$ARCH"; }
BASE_DIR=/usr/local/share/proxmenux
INSTALL_DIR=/usr/local/bin
LEGACY_VENV_PATH=/opt/googletrans-env
'''
            script += source[source.rindex('if [[ "$LOCAL_INSTALL" == 1 ]]; then'):source.rindex('\ncleanup_corrupted_files\n')]
            (self.root / installer).write_text(script)

    def check(self, installer, *args, arch='x86_64', status=0):
        result = subprocess.run(['bash', str(self.root / installer), *args],
                                env={'ARCH': arch, 'PATH': '/usr/bin:/bin:/sbin'},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertTrue((self.root / 'menu').is_file())

    def test_channels_architectures_and_existing_update(self):
        for name in INSTALLERS:
            self.check(name, '--offline')
            self.check(name, '--offline', '--update', arch='aarch64')
            self.check(name, '--update', '--offline')
            self.check(name, '--update', status=42)
            self.check(name, '--offline', 'unexpected', status=2)
            self.check(name, '--offline', arch='unknown', status=1)

    def test_incomplete_or_damaged_source(self):
        (self.root / 'beta_version.txt').unlink()
        self.check(INSTALLERS[0], '--offline')
        self.check(INSTALLERS[1], '--offline', status=1)
        (self.root / 'AppImage/ProxMenux-1.0.AppImage').write_bytes(b'damaged')
        self.check(INSTALLERS[0], '--offline', status=1)
        self.check(INSTALLERS[0], '--offline', arch='arm64')
        (self.root / 'oci/catalog/index.json').unlink()
        self.check(INSTALLERS[0], '--offline', arch='arm64', status=1)

    def test_missing_menu_before_install(self):
        (self.root / 'scripts/menus/main_menu.sh').unlink()
        for name in INSTALLERS:
            self.check(name, '--offline', status=1)
