"""An SR-IOV Virtual Function bound on the host has render nodes of its own,
with the PF's vendor. It is a slice of the PF kept for VMs, so the inventory
lists the PF only."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))

import lxc_hardware


class VirtualFunctionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def device(self, bdf, vendor):
        device = self.root / 'sys/devices/pci0000:00' / bdf
        device.mkdir(parents=True)
        (device / 'vendor').write_text(vendor + '\n')
        return device

    def node(self, name, device):
        node = self.root / 'sys/class/drm' / name
        node.mkdir(parents=True)
        (node / 'device').symlink_to(device)

    def inventory(self):
        with patch('lxc_hardware.platform.machine', return_value='x86_64'), \
                patch('lxc_hardware.shutil.which', return_value=None):
            return lxc_hardware.gpus(self.root)

    def test_vf_render_nodes_are_not_gpus(self):
        pf = self.device('0000:00:02.0', '0x8086')
        self.node('card1', pf)
        self.node('renderD129', pf)
        for number, bdf in ((130, '0000:00:02.1'), (131, '0000:00:02.2')):
            vf = self.device(bdf, '0x8086')
            (vf / 'physfn').symlink_to(pf)
            self.node(f'renderD{number}', vf)
        self.node('renderD128', self.device('0000:02:00.0', '0x10de'))
        found = self.inventory()
        self.assertEqual((found['intel'], found['amd']), (['/dev/dri/renderD129'], []))

    def test_a_dangling_physfn_link_still_marks_a_vf(self):
        vf = self.device('0000:00:02.1', '0x8086')
        (vf / 'physfn').symlink_to(self.root / 'missing')
        self.node('renderD130', vf)
        self.assertEqual(self.inventory()['intel'], [])

    def test_a_host_without_sriov_keeps_its_inventory(self):
        self.node('renderD128', self.device('0000:00:02.0', '0x8086'))
        self.node('renderD129', self.device('0000:03:00.0', '0x1002'))
        found = self.inventory()
        self.assertEqual((found['intel'], found['amd']), (['/dev/dri/renderD128'], ['/dev/dri/renderD129']))


if __name__ == '__main__':
    unittest.main()
