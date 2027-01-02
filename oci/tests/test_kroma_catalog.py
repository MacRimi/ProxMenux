"""KROMA gets the GPU the host has, and the CPU where its image cannot use one."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'remote'))

import oci_installation_state as state
from proxmenux_oci import image_choice, installer
from proxmenux_oci.catalog import Catalog

NODE = '/dev/dri/renderD128'


class KromaCatalogTests(unittest.TestCase):
    def setUp(self):
        self.template = Catalog(ROOT).compose('kroma')
        self.profile = self.template['proxmox']['installer_profile']

    def choose(self, arch='amd64', **found):
        found = {'intel': [], 'amd': [], 'nvidia': False, 'nvidia_gpus': [], 'arch': arch, **found}
        ui = Mock()
        ui.choose.side_effect = lambda text, options, default=None: default
        with patch.object(installer.host, 'gpus', return_value=found), \
                patch('proxmenux_oci.extra_devices.by_identity', side_effect=lambda device: device):
            devices, selected, _, env = installer.configure_acceleration(
                self.profile, [], True, ui, installer.DEFAULT_MODE)
        return devices, selected, {item['name']: item['value'] for item in env}

    def test_intel_and_amd_pass_the_render_node_kroma_uses(self):
        for vendor, expected in (('intel', 'vaapi'), ('amd', 'vaapi-amd')):
            devices, selected, env = self.choose(**{vendor: [NODE]})
            self.assertEqual((selected, [d['host_path'] for d in devices]), (expected, [NODE]))
            self.assertEqual(env['KROMA_RENDER_NODE'], NODE)

    def test_a_gpu_the_stable_image_supports_goes_before_amd(self):
        other = '/dev/dri/renderD129'
        devices, selected, env = self.choose(amd=[NODE], intel=[other])
        self.assertEqual((selected, devices[0]['host_path'], env['KROMA_RENDER_NODE']), ('vaapi', other, other))
        card = {'name': 'RTX 3060', 'compute_capability': '8.6'}
        self.assertEqual(self.choose(amd=[NODE], nvidia=True, nvidia_gpus=[card])[1], 'nvidia')

    def test_nvidia_needs_a_generation_its_driver_supports(self):
        new = {'name': 'RTX 3060', 'compute_capability': '8.6'}
        old = {'name': 'Quadro P1000', 'compute_capability': '6.1'}
        devices, selected, env = self.choose(nvidia=True, nvidia_gpus=[new])
        self.assertEqual((selected, devices[0]['kind']), ('nvidia', 'nvidia-runtime'))
        self.assertEqual(env, {'NVIDIA_VISIBLE_DEVICES': 'all'})
        self.assertEqual(self.choose(nvidia=True, nvidia_gpus=[old])[1], 'none')

    def test_arm_hosts_convert_on_the_cpu(self):
        self.assertEqual(self.choose(arch='arm64', amd=[NODE])[:2], ([], 'none'))

    def test_installs_the_stable_channel_and_asks_for_it(self):
        self.assertEqual(self.template['container_contract']['image']['tag'], 'stable')
        choices = image_choice.offered(self.template)
        self.assertEqual((choices['default'], [c['tag'] for c in choices['choices']]), ('stable', ['stable', 'latest']))

    def test_an_installation_on_latest_is_never_moved_to_stable(self):
        """Its database can be newer than the one the stable release opens."""
        saved = copy.deepcopy(self.template)
        image_choice.apply(saved, 'latest')
        del saved['proxmox']['installer_profile']['image_choices']
        recipe = copy.deepcopy(self.template)
        image_choice.keep(saved, recipe)
        self.assertEqual(recipe['container_contract']['image']['reference'], 'ghcr.io/kromatv/kroma:latest')
        with patch.object(state, 'active_catalog', return_value=ROOT / 'catalog'):
            self.assertIsNone(state.catalog_image_change(saved))

    def test_keeps_its_data(self):
        volumes = {v['container_path']: v for v in self.template['container_contract']['volumes']}
        self.assertEqual(set(volumes), {'/data', '/media'})
        self.assertTrue(volumes['/data']['required'])

    def test_asks_where_to_keep_each_volume(self):
        """The torrents are kept in /data, so it is as large as /media."""
        for volume in self.template['container_contract']['volumes']:
            self.assertEqual(volume['installation_choice'], ['managed-volume', 'host-bind'])
            self.assertEqual(volume['managed_volume']['default_size_gb'], 32)
        self.assertEqual({v['container_path']: v['default'] for v in self.template['container_contract']['volumes']},
                         {'/data': 'managed-volume', '/media': 'host-bind'})


if __name__ == '__main__':
    unittest.main()
