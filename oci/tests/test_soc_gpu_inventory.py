"""The GPU of a SoC (V3D, Mali, Adreno...) is found by its kernel driver and
its render node, never by the board, and it is recorded without a PCI vendor.

The tree copies the layout of a Raspberry Pi 5: V3D renders and has a render
node, VC4 drives the display only. Intel and NVIDIA GPUs sit on PCI.
"""
from pathlib import Path
import os
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))

import lxc_hardware
import oci_gpu_devices as devices

MONITOR = ROOT.parent / 'AppImage/scripts'


class Tree:
    def __init__(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()

    def device(self, location, driver, compatible=None, vendor=None, module=None):
        device = self.root / 'sys/devices' / location
        device.mkdir(parents=True)
        drivers = self.root / 'sys/bus/drivers' / driver
        drivers.mkdir(parents=True, exist_ok=True)
        (device / 'driver').symlink_to(drivers)
        if module and not (drivers / 'module').exists():
            (self.root / 'sys/module' / module).mkdir(parents=True, exist_ok=True)
            (drivers / 'module').symlink_to(self.root / 'sys/module' / module)
        if compatible:
            (device / 'of_node').mkdir()
            (device / 'of_node/compatible').write_bytes(compatible.encode() + b'\0')
        if vendor:
            (device / 'vendor').write_text(vendor + '\n')
        return device

    def node(self, name, device):
        node = self.root / 'sys/class/drm' / name
        node.mkdir(parents=True)
        (node / 'device').symlink_to(device)

    def pi5(self):
        v3d = self.device('platform/axi/1002000000.v3d', 'v3d', 'brcm,2712-v3d', module='v3d')
        self.node('card0', v3d)
        self.node('renderD128', v3d)
        self.node('card1', self.device('platform/axi/axi:gpu', 'vc4-drm', 'brcm,bcm2712-vc6', module='vc4'))
        return v3d

    def intel(self, render='renderD129', card='card2'):
        i915 = self.device('pci0000:00/0000:00:02.0', 'i915', vendor='0x8086')
        self.node(card, i915)
        self.node(render, i915)


def inventory(tree, machine='aarch64'):
    with patch('lxc_hardware.platform.machine', return_value=machine), \
            patch('lxc_hardware.shutil.which', return_value=None):
        return lxc_hardware.gpus(tree.root)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.tree = Tree()
        self.addCleanup(self.tree.directory.cleanup)

    def test_a_pi_has_one_soc_gpu_and_no_intel_or_amd(self):
        self.tree.pi5()
        found = inventory(self.tree)
        self.assertEqual((found['intel'], found['amd'], found['nvidia'], found['arch']), ([], [], False, 'arm64'))
        self.assertEqual(found['soc'], [{
            'render': '/dev/dri/renderD128', 'cards': ['/dev/dri/card0'], 'driver': 'v3d', 'name': 'V3D',
            'compatible': 'brcm,2712-v3d', 'device': '/sys/devices/platform/axi/1002000000.v3d',
            'capabilities': ['render', 'vulkan']}])

    def test_an_intel_host_keeps_its_inventory_and_has_no_soc_gpu(self):
        self.tree.intel(render='renderD128', card='card0')
        found = inventory(self.tree, 'x86_64')
        self.assertEqual((found['intel'], found['amd'], found['soc'], found['arch']),
                         (['/dev/dri/renderD128'], [], [], 'amd64'))

    def test_npus_virtual_devices_and_nvidia_are_not_soc_gpus(self):
        # Bus drivers as the kernel names them, which can differ from the DRM driver.
        npu = self.tree.device('platform/fdab0000.npu', 'RKNPU', 'rockchip,rk3588-rknpu', module='rknpu')
        self.tree.node('card3', npu)
        self.tree.node('renderD130', npu)
        self.tree.node('renderD131', self.tree.device('faux/vgem', 'faux_driver'))
        self.tree.node('renderD134', self.tree.device('platform/fdac0000.npu', 'vendor-npu', 'acme,x1-npu'))
        self.tree.node('card4', self.tree.device('platform/simple-framebuffer.0', 'simple-framebuffer'))
        self.tree.node('renderD132', self.tree.device('pci0000:00/0000:00:01.0/0000:01:00.0', 'nvidia',
                                                      vendor='0x10de'))
        self.tree.node('renderD133', self.tree.device('pci0000:00/0000:00:03.0/usb1/1-1', 'udl'))
        self.assertEqual(inventory(self.tree)['soc'], [])

    def test_an_x86_host_with_vgem_loaded_has_no_soc_gpu(self):
        self.tree.intel(render='renderD128', card='card0')
        vgem = self.tree.device('faux/vgem', 'faux_driver')
        self.tree.node('card1', vgem)
        self.tree.node('renderD129', vgem)
        found = inventory(self.tree, 'x86_64')
        self.assertEqual((found['intel'], found['soc']), (['/dev/dri/renderD128'], []))

    def test_a_mali_without_vulkan_driver_renders_only_and_is_named_by_its_model(self):
        mali = self.tree.device('platform/fb000000.gpu', 'lima', 'arm,mali-450')
        self.tree.node('renderD128', mali)
        gpu = inventory(self.tree)['soc'][0]
        self.assertEqual((gpu['name'], gpu['capabilities']), ('Mali 450', ['render']))

    def test_a_device_tree_without_compatible_is_named_by_its_driver(self):
        self.tree.node('renderD128', self.tree.device('platform/gpu', 'etnaviv'))
        self.assertEqual(inventory(self.tree)['soc'][0]['name'], 'etnaviv')

    def test_an_unknown_architecture_is_not_guessed(self):
        self.assertIsNone(inventory(self.tree, 'riscv64')['arch'])

    @unittest.skipUnless((MONITOR / 'hardware_sysfs.py').is_file(), 'the Monitor is not in this tree')
    def test_the_monitor_finds_the_same_soc_gpus(self):
        self.tree.pi5()
        self.tree.intel()
        sys.path.insert(0, str(MONITOR))
        try:
            import hardware_sysfs
        finally:
            sys.path.remove(str(MONITOR))
        monitor = hardware_sysfs.platform_gpus(str(self.tree.root / 'sys/class/drm'))
        engine = inventory(self.tree)['soc']
        self.assertEqual([(gpu['pci_driver'], gpu['name'], [n for n in gpu['drm_nodes'] if 'renderD' in n])
                          for gpu in monitor],
                         [(gpu['driver'], gpu['name'], [gpu['render']]) for gpu in engine])


class CharacterDevice:
    st_mode, st_uid, st_gid, st_rdev = stat.S_IFCHR | 0o660, 0, 992, os.makedev(226, 128)


def fake_stat(path):
    """The node of the host as stat reads it; any other path as it is."""
    real = Path.stat

    def stat_(self, *args, **kwargs):
        return CharacterDevice() if str(self) == path else real(self, *args, **kwargs)
    return stat_


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tree = Tree()
        self.addCleanup(self.tree.directory.cleanup)

    def snapshot(self, device):
        with patch('lxc_hardware.drm_platform_device', return_value=device), \
                patch('pathlib.Path.stat', fake_stat('/dev/dri/renderD128')):
            return lxc_hardware.device_snapshot('/dev/dri/renderD128')

    def test_a_soc_render_node_is_recorded_by_its_driver_and_platform_path(self):
        v3d = self.tree.pi5()
        value = self.snapshot(v3d)
        self.assertEqual(value, {'path': '/dev/dri/renderD128', 'major': 226, 'minor': 128, 'uid': 0,
                                 'gid': 992, 'mode': 0o660, 'driver': 'v3d', 'platform_path': str(v3d)})
        self.assertNotIn('vendor', value)

    def test_a_device_that_is_not_a_gpu_is_refused_without_an_os_error(self):
        for location, driver, module in (('platform/npu', 'RKNPU', 'rknpu'), ('faux/vgem', 'faux_driver', None)):
            device = self.tree.device(location, driver, module=module)
            with self.subTest(driver=driver), self.assertRaises(ValueError):
                self.snapshot(device)
        with self.assertRaises(ValueError):
            self.snapshot(self.tree.root / 'sys/devices/platform/missing')


V3D = {'path': '/dev/dri/renderD128', 'major': 226, 'minor': 128, 'uid': 0, 'gid': 992, 'mode': 0o660,
       'driver': 'v3d', 'platform_path': '/sys/devices/platform/axi/1002000000.v3d'}
SOC_DEVICE = {'kind': 'character-device', 'host_path': '/dev/dri/renderD128',
              'container_path': '/dev/dri/renderD128', 'gid_strategy': 'host-device-gid', 'mode': '0660',
              'drm_drivers': ['v3d']}


class DeviceRecordTests(unittest.TestCase):
    @patch.object(devices, 'snapshot', return_value=V3D)
    def test_a_soc_gpu_is_checked_by_its_driver(self, _snapshot):
        self.assertEqual(devices.planned({'devices': [SOC_DEVICE]}), {'/dev/dri/renderD128': V3D})
        with self.assertRaises(ValueError):
            devices.planned({'devices': [dict(SOC_DEVICE, drm_drivers=['panfrost'])]})
        # A profile written for Intel or AMD never takes the GPU of a SoC.
        with self.assertRaises(ValueError):
            devices.planned({'devices': [dict(SOC_DEVICE, drm_drivers=None, drm_vendor_ids=['0x8086'])]})

    def test_capture_records_a_soc_render_node_and_skips_other_platform_nodes(self):
        config = b'dev0: /dev/dri/renderD128,gid=992,mode=0660\ndev1: /dev/dri/renderD129,mode=0660\n'
        drivers = {'renderD128': 'v3d', 'renderD129': ''}
        with patch.object(devices, 'drm_platform_device', side_effect=lambda node: Path('/platform') / node.name), \
                patch.object(devices, 'soc_gpu_driver', side_effect=lambda device: drivers[device.name]), \
                patch.object(devices, 'snapshot', return_value=V3D):
            self.assertEqual(devices.capture(config), {'/dev/dri/renderD128': V3D})

    def test_reconcile_adopts_a_soc_render_node_with_its_driver(self):
        import oci_instance_reconcile as reconcile
        with patch.object(reconcile.gpu_devices, 'snapshot', return_value=V3D):
            device = reconcile._device('dev0', '/dev/dri/renderD128,gid=992,mode=0660')
        self.assertEqual(device['drm_drivers'], ['v3d'])
        self.assertNotIn('drm_vendor_ids', device)


if __name__ == '__main__':
    unittest.main()
