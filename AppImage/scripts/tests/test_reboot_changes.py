"""A reboot that ProxMenux changes wait for names those changes."""
from pathlib import Path
import sys
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kernel_reboot  # noqa: E402


class RebootChanges(unittest.TestCase):
    def detail(self, pkgs):
        with mock.patch.object(kernel_reboot.Path, 'exists', return_value=True), \
             mock.patch.object(kernel_reboot.Path, 'read_text', return_value=pkgs):
            reboot = kernel_reboot.reboot_status()
        return kernel_reboot.with_reboot_status({'status': 'OK', 'checks': {}}, reboot)

    def test_the_changes_of_proxmenux_are_named(self):
        result = self.detail('ProxMenux: log2ram\nlinux-image-amd64\nProxMenux: post-install\n')
        self.assertTrue(result['reboot_required'])
        self.assertEqual(result['checks']['reboot_required']['detail'],
                         'Reboot required by ProxMenux changes: log2ram, post-install')

    def test_a_marker_from_packages_keeps_its_detail(self):
        result = self.detail('linux-image-amd64\n')
        self.assertEqual(result['checks']['reboot_required']['detail'], 'Reboot required by the operating system')


if __name__ == '__main__':
    unittest.main()
