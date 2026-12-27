"""An unfinished stack removes one marked CT, not the entire application."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote')]

import oci_remove
from proxmenux_oci import i18n, management
from proxmenux_oci.ui import DialogUI


class RemovalConfirmationTests(unittest.TestCase):
    def preview(self, members, incomplete=None):
        ui = DialogUI()
        plan = [(vmid, {}, b'rootfs: local:disk,size=4G\n', state) for vmid, state in members]
        with patch.object(i18n, '_language', 'en'), \
                patch.object(oci_remove, 'removal_plan', return_value=(150, {}, plan)), \
                patch.object(ui, '_run', return_value=subprocess.CompletedProcess([], 1)) as dialog, \
                patch.object(management, '_run_lifecycle') as launch:
            if incomplete:
                row = {'vmid': 150, 'incomplete': incomplete}
                result = management._manage_incomplete(ROOT, ui, row, action='remove')
            else:
                result = management._remove(ROOT, ui, 150)
        self.assertFalse(result)
        launch.assert_not_called()
        dialog.assert_called_once()
        widget = dialog.call_args.args[0]
        self.assertIn('--defaultno', widget)
        return widget[widget.index('--yesno') + 1]

    def test_incomplete_stack_asks_only_about_the_selected_container(self):
        text = self.preview([(150, 'destroy')], incomplete='approval')
        self.assertIn('Only the selected container will be removed.', text)
        self.assertIn('CT 150', text)
        self.assertTrue(text.endswith('Remove the container? Its disks are deleted, and only a backup can bring them back.'))

    def test_regular_removal_still_asks_about_the_application(self):
        for members in ([(150, 'destroy')], [(151, 'destroy'), (150, 'destroy')],
                        [(151, 'kept'), (150, 'destroy')]):
            with self.subTest(members=members):
                text = self.preview(members)
                self.assertTrue(text.endswith('Remove the application? Its container disks are deleted, '
                                              'and only a backup can bring them back.'))

    def test_keeping_every_container_still_asks_to_release_the_application(self):
        text = self.preview([(151, 'kept'), (150, 'kept')])
        self.assertIn('Release the application? No container is deleted', text)


if __name__ == '__main__':
    unittest.main()
