"""The route start hook reads only the running configuration of a member:
snapshot and pending sections of Proxmox never stop it from starting."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))
import oci_stack_public_routes as routes
import test_stack_public_routes as base
from test_stack_public_routes import MAC, OWNER, PRIMARY


def append(vmid, text):
    path = routes.CONFIGS / f'{vmid}.conf'
    path.write_text(path.read_text() + text)


class ConfigSectionTests(unittest.TestCase):
    setUp = base.PublicRouteTests.setUp
    config = base.PublicRouteTests.config
    install = base.PublicRouteTests.install

    def members(self):
        self.install()
        self.config(4901, OWNER, '10.77.5.31/24')
        self.config(4900, PRIMARY, '10.77.5.30/24', '172.30.249.90/24')

    def test_snapshot_sections_do_not_stop_the_start(self):
        self.members()
        include = f'lxc.include: {routes.include_path(4901)}\n'
        append(4901, '\n[before-upgrade]\n# proxmenux-instance=%s\n'
                     'net0: name=eth0,bridge=vmbr15,ip=10.77.5.31/24,hwaddr=%s\n%s'
                     'snaptime: 1700000000\n' % (OWNER, MAC, include))
        append(4900, '\n[before-upgrade]\nnet0: name=eth0,bridge=vmbr15,ip=10.77.5.30/24\n'
                     'net1: name=eth1,bridge=vmbr909,ip=172.30.249.80/24\n')
        self.assertEqual(routes.live_contract(self.spec), (MAC, self.spec['routes']))

    def test_pending_section_does_not_stop_the_start(self):
        self.members()
        append(4901, '\n[pve:pending]\nnet0: name=eth0,bridge=vmbr15,ip=10.77.5.31/24,hwaddr=%s,rate=10\n'
                     'description: other%%0Aproxmenux-instance=%s\n' % (MAC, PRIMARY))
        append(4900, '\n[pve:pending]\nnet1: name=eth1,bridge=vmbr909,ip=172.30.249.70/24\n')
        self.assertEqual(routes.live_contract(self.spec), (MAC, self.spec['routes']))

    def test_check_counts_only_the_include_of_the_running_configuration(self):
        self.install()
        line = f'lxc.include: {routes.include_path(4901)}'
        text = f'{line}\n\n[snap]\n{line}\nsnaptime: 1\n'
        self.assertEqual(routes.check(text, self.deployment, 4901, OWNER), self.spec)
        with self.assertRaises(routes.RouteError):
            routes.check(f'arch: amd64\n\n[snap]\n{line}\n', self.deployment, 4901, OWNER)


if __name__ == '__main__':
    unittest.main()
