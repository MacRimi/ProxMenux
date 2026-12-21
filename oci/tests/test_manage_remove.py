"""The Monitor removes an OCI application through the same flow as the menu:
`manage <vmid> --action remove`, which shows what is deleted and asks first."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from proxmenux_oci import cli, management


class ManageRemove(unittest.TestCase):
    def test_the_command_accepts_remove(self):
        args = cli.build_parser().parse_args(['manage', '101', '--action', 'remove'])
        self.assertEqual((args.vmid, args.action), (101, 'remove'))

    def test_remove_reaches_the_removal_of_the_menu(self):
        with patch.object(management, 'direct_management', return_value=0) as direct:
            self.assertEqual(cli.main(['manage', '101', '--action', 'remove']), 0)
        self.assertEqual(direct.call_args.args[1:3], (101, 'remove'))

    def test_an_unattended_removal_is_refused(self):
        with patch.object(management.os, 'geteuid', return_value=0), \
                patch.object(management.shutil, 'which', return_value='/usr/sbin/pct'):
            self.assertEqual(management.direct_management(ROOT, 101, 'remove', unattended=True),
                             management.EXIT_FAILED)

    def test_the_monitor_script_lets_remove_through(self):
        script = (ROOT.parent / 'scripts/oci/manage_instance.sh').read_text()
        self.assertIn('${ACTION:-} != "remove"', script)


if __name__ == '__main__':
    unittest.main()
