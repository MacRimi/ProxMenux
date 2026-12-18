"""Host backups keep the boot settings of boards that boot from firmware or
U-Boot files, and a restore never applies a command line whose root is gone."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
LIB = ROOT / 'scripts/backup_restore/lib_host_backup_common.sh'
RESTORE = ROOT / 'scripts/backup_restore/backup_host.sh'
BOOT_FILES = ('/boot/firmware/config.txt', '/boot/firmware/cmdline.txt', '/boot/config.txt',
              '/boot/cmdline.txt', '/boot/extlinux/extlinux.conf')


def function(name, path=LIB):
    text = path.read_text()
    start = text.index(name + '() {')
    return text[start:text.index('\n}', start) + 2] + '\n'


def bash(script, *names, path=LIB):
    source = ''.join(function(name, path) for name in names)
    result = subprocess.run(['bash', '-c', source + script], capture_output=True, text=True, timeout=20)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return result.stdout


class BootConfigBackup(unittest.TestCase):
    def test_boot_files_the_host_has_are_in_the_default_profile_as_single_files(self):
        fake = 'hb_boot_config_files() { echo /boot/firmware/config.txt; echo /boot/firmware/cmdline.txt; }\n'
        paths = bash(fake + 'hb_default_profile_paths', 'hb_default_profile_paths').splitlines()
        self.assertIn('/boot/firmware/config.txt', paths)
        self.assertIn('/boot/firmware/cmdline.txt', paths)
        self.assertNotIn('/boot/firmware', paths)
        self.assertNotIn('/boot', paths)

    def test_only_the_boot_files_present_are_listed(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(bash(f'hb_boot_config_files "{folder}"', 'hb_boot_config_files'), '')
            for path in ('/boot/firmware/config.txt', '/boot/extlinux/extlinux.conf'):
                target = Path(folder + path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('')
            self.assertEqual(bash(f'hb_boot_config_files "{folder}"', 'hb_boot_config_files').split(),
                             ['/boot/firmware/config.txt', '/boot/extlinux/extlinux.conf'])

    def test_boot_files_are_written_before_the_restore_reboot(self):
        # The firmware and U-Boot read them before any boot-time apply runs.
        script = ''.join(f'hb_classify_path {p.lstrip("/")}\n' for p in BOOT_FILES) + 'hb_classify_path etc/kernel\n'
        self.assertEqual(bash(script, 'hb_classify_path').split(), ['hot'] * len(BOOT_FILES) + ['reboot'])

    def test_cross_version_restore_skips_boot_files(self):
        listed = [line.split('\t')[0] for line in bash('hb_unsafe_paths_cross_version',
                                                        'hb_unsafe_paths_cross_version').splitlines()]
        for path in BOOT_FILES:
            self.assertIn(path, listed)


class BootCommandLineDrift(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.staging = Path(folder.name)
        cmdline = self.staging / 'rootfs/boot/firmware/cmdline.txt'
        cmdline.parent.mkdir(parents=True)
        cmdline.write_text('console=tty1 root=PARTUUID=6c586e13-02 rootfstype=ext4 cgroup_enable=memory\n')

    def drift(self, live_partuuids):
        fake = ('hb_translate() { echo "$1"; }\n'
                'blkid() { [[ "$2" == PARTUUID ]] && printf "%s\\n" ' + ' '.join(live_partuuids or ['']) + '; return 0; }\n')
        return bash(fake + f'hb_assess_hardware_drift "{self.staging}"',
                    '_hb_cmdline_roots', '_hb_live_boot_ids', '_hb_live_uuids', '_hb_live_zpool_guids',
                    '_hb_fstab_uuids', 'hb_boot_cmdline_drift', 'hb_assess_hardware_drift')

    def test_command_line_naming_a_missing_root_is_skipped(self):
        out = self.drift(['0a1b2c3d-02'])
        self.assertIn('/boot/firmware/cmdline.txt\tskip\t', out)
        self.assertIn('PARTUUID=6c586e13-02', out)

    def test_command_line_of_this_card_is_restored(self):
        self.assertNotIn('cmdline.txt', self.drift(['6C586E13-02']))

    def custom_restore_skips(self, selected, live_partuuids):
        drift = ''.join(function(name) for name in ('_hb_cmdline_roots', '_hb_live_boot_ids',
                                                     'hb_boot_cmdline_drift'))
        stubs = ('translate() { echo "$1"; }\nhb_translate() { echo "$1"; }\ndialog() { :; }\n'
                 'blkid() { [[ "$2" == PARTUUID ]] && printf "%s\\n" ' + ' '.join(live_partuuids) + '; return 0; }\n'
                 '_rs_select_component_paths() { selected_paths=(' + ' '.join(selected) + '); }\n'
                 '_rs_collect_stats_for_paths() { RS_SEL_TOTAL=0; }\n')
        out = bash(drift + stubs + f'_rs_run_custom_restore "{self.staging}"; printf "%s" "$RS_SKIP_PATHS"',
                   '_rs_run_custom_restore', path=RESTORE)
        return out.splitlines()

    def test_custom_restore_skips_a_command_line_naming_a_missing_root(self):
        self.assertEqual(self.custom_restore_skips(['boot/firmware/cmdline.txt', 'etc/hosts'], ['0a1b2c3d-02']),
                         ['/boot/firmware/cmdline.txt'])
        self.assertEqual(self.custom_restore_skips(['boot/firmware/cmdline.txt'], ['6c586e13-02']), [])
        self.assertEqual(self.custom_restore_skips(['etc/hosts'], ['0a1b2c3d-02']), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
