"""The overview and the health monitor count the same pending packages: the
plan of the host update, with the upgrades and the new packages it installs,
listed behind the count of the overview."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import apt_plan

PLAN = """NOTE: This is only a simulation!
Reading package lists...
Inst bsdutils [1:2.41-5] (1:2.41.5-0+deb13u1 Debian:13.8/stable, Debian-Security:13/stable-security [amd64])
Inst libpve-access-control [9.2.3] (9.2.4 Proxmox Debian Repository:stable [all])
Inst kpartx (0.11.1-2 Debian:13.8/stable [amd64])
Inst proxmox-firewall-data (0.1 Proxmox Debian Repository:stable [all]) []
Conf bsdutils (1:2.41.5-0+deb13u1 Debian:13.8/stable [amd64])
"""


class Plan(unittest.TestCase):
    def setUp(self):
        apt_plan._cache.update(stamp=None, time=0.0, result=None)

    def test_upgrades_and_new_packages_are_listed(self):
        packages = {item['name']: item for item in apt_plan.parse(PLAN)}
        self.assertEqual(sorted(packages), ['bsdutils', 'kpartx', 'libpve-access-control', 'proxmox-firewall-data'])
        self.assertEqual(packages['libpve-access-control']['installed'], '9.2.3')
        self.assertEqual(packages['kpartx']['installed'], '')
        self.assertEqual(packages['proxmox-firewall-data']['version'], '0.1')
        self.assertIn('security', packages['bsdutils']['origin'].lower())

    def test_the_plan_is_taken_once_until_apt_changes(self):
        done = subprocess.CompletedProcess([], 0, PLAN, '')
        with mock.patch.object(apt_plan.subprocess, 'run', return_value=done) as run, \
                mock.patch.object(apt_plan, '_stamp', return_value=(1,)):
            self.assertEqual(len(apt_plan.packages()), 4)
            self.assertEqual(len(apt_plan.packages()), 4)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ['apt-get', 'dist-upgrade', '--dry-run'])

    def test_a_failed_plan_lists_nothing(self):
        with mock.patch.object(apt_plan.subprocess, 'run', return_value=subprocess.CompletedProcess([], 100, '', 'E')):
            self.assertEqual(apt_plan.packages(), [])

    def test_both_parts_of_the_monitor_read_this_plan(self):
        self.assertIn('apt_plan.dry_run()', (SCRIPTS / 'health_monitor.py').read_text())
        server = (SCRIPTS / 'flask_server.py').read_text()
        self.assertIn('apt_plan.packages()', server)
        self.assertNotIn("['apt', 'list', '--upgradable']", server)
        self.assertIn('cp "$SCRIPT_DIR/apt_plan.py"', (SCRIPTS / 'build_appimage.sh').read_text())


if __name__ == "__main__":
    unittest.main()
