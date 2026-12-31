"""HWEncoderX selects the render nodes of one or more GPUs for its fixed UID."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from proxmenux_oci import installer, recreation
from proxmenux_oci.catalog import Catalog


class HWEncoderXCatalogTests(unittest.TestCase):
    def setUp(self):
        self.template = Catalog(ROOT).compose('hwencoderx')
        self.profile = self.template['proxmox']['installer_profile']
        self.nodes = ['/dev/dri/renderD128', '/dev/dri/renderD129', '/dev/dri/renderD130']
        self.host = {'intel': self.nodes[:2], 'amd': self.nodes[2:], 'nvidia': True}
        self.ui = Mock()
        self.ui.choose.side_effect = lambda text, options, default=None: default
        self.ui.checklist.return_value = [self.nodes[-1]]

    def configure(self, advanced=False):
        with patch.object(installer.host, 'gpus', return_value=self.host), \
                patch('proxmenux_oci.extra_devices.by_identity', side_effect=lambda device: device):
            return installer.configure_acceleration(self.profile, [], True, self.ui,
                                                    installer.ADVANCED_MODE if advanced else installer.DEFAULT_MODE)

    def test_default_passes_all_detected_nodes_and_nvidia(self):
        devices, selected, _, env = self.configure()
        self.assertEqual(selected, 'vaapi-nvidia')
        render = [d for d in devices if d['kind'] == 'character-device']
        self.assertEqual([(d['host_path'], d['uid']) for d in render], [(p, 10001) for p in self.nodes])
        self.assertEqual(devices[-1]['kind'], 'nvidia-runtime')
        self.assertEqual(next(e['value'] for e in env if e['name'] == 'GPU_DEVICE'), self.nodes[0])

    def test_advanced_passes_only_selected_render_nodes(self):
        devices, _, _, env = self.configure(advanced=True)
        self.assertEqual([d['host_path'] for d in devices if 'host_path' in d], self.nodes[-1:])
        self.assertEqual(next(e['value'] for e in env if e['name'] == 'GPU_DEVICE'), self.nodes[-1])

    def test_switch_to_web_only_releases_every_assigned_gpu(self):
        devices, selected, _, env = self.configure()
        manual = {'id': 'manual-usb', 'kind': 'usb'}
        deployment = {'hardware_profile': selected, 'devices': devices + [manual], 'environment': env}
        self.ui.choose.side_effect = lambda *args: 'none'
        with patch.object(installer.host, 'gpus', return_value=self.host):
            recreation.edit_acceleration({'template': self.template, 'deployment': deployment}, self.ui, confirm=False)
        self.assertEqual(deployment['devices'], [manual])
        self.assertEqual(deployment['environment'], [])

    def test_web_only_without_hardware_and_originals_read_only(self):
        self.host = {'intel': [], 'amd': [], 'nvidia': False}
        self.assertEqual(self.configure()[:2], ([], 'none'))
        volumes = {v['container_path']: v for v in self.template['container_contract']['volumes']}
        self.assertTrue(volumes['/input']['read_only'])
        self.assertEqual(volumes['/input']['installation_choice'], ['host-bind'])
        self.assertFalse(volumes['/output']['read_only'])
