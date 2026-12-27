"""Tailscale is a small gateway: a new installation gets 1 core, 512 MB of RAM,
a 2 GB rootfs and a 1 GB state volume. Installations made with the previous
defaults keep their resources on update."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote'), str(Path(__file__).resolve().parent)]

import oci_instance_transaction as transaction  # noqa: E402
from proxmenux_oci.catalog import Catalog  # noqa: E402
from proxmenux_oci.installer import DEFAULT_MODE, build_deployment  # noqa: E402
from proxmenux_oci.recommended import recommendation  # noqa: E402
from test_advanced_flow_order import RecordingUI, storages  # noqa: E402

STATE = '/var/lib/tailscale'
DEFAULTS = {'cores': 1, 'memory_mb': 512, 'rootfs_size_gb': 2}


def read(name):
    return json.loads((ROOT / 'catalog' / name).read_text(encoding='utf-8'))


def state_volume(template):
    return next(v for v in template['container_contract']['volumes'] if v['container_path'] == STATE)


class CatalogFiles(unittest.TestCase):
    def test_every_file_that_carries_the_recipe_has_the_small_defaults(self):
        for name in ('apps/tailscale.json', 'overlays/tailscale.json'):
            with self.subTest(name=name):
                data = read(name)
                defaults = data['proxmox']['defaults']
                self.assertEqual({key: defaults[key] for key in DEFAULTS}, DEFAULTS)
                self.assertEqual(state_volume(data)['managed_volume'], {'backup': True, 'default_size_gb': 1})
        self.assertEqual(read('volume-policy.json')['sizes']['tailscale'], {STATE: 1})

    def test_the_composed_recipe_keeps_them_and_still_does_not_start_with_the_host(self):
        template = Catalog(ROOT).compose('tailscale')
        defaults = template['proxmox']['defaults']
        self.assertEqual({key: defaults[key] for key in DEFAULTS}, DEFAULTS)
        self.assertFalse(defaults['onboot'])
        volume = state_volume(template)
        self.assertEqual(volume['managed_volume'], {'backup': True, 'default_size_gb': 1})
        self.assertEqual(volume['installation_choice'], ['managed-volume'])


@patch('proxmenux_oci.host.unmounted_mountpoint', new=lambda *args, **kwargs: None)
@patch('proxmenux_oci.installer.host.gpus', return_value={'intel': [], 'amd': [], 'nvidia': False})
@patch('proxmenux_oci.i18n.language', return_value='en')
@patch('proxmenux_oci.installer.host.storages', side_effect=storages)
@patch('proxmenux_oci.installer.host.bridges', return_value=[{'iface': 'vmbr0', 'cidr': '192.0.2.10/24'}])
@patch('proxmenux_oci.installer.host.timezone', return_value='Europe/Madrid')
@patch('proxmenux_oci.installer.host.memory_total_mb', return_value=32768)
@patch('proxmenux_oci.installer.host.cpu_count', return_value=16)
class NewInstallation(unittest.TestCase):
    def test_a_default_installation_uses_them(self, *_):
        plan = build_deployment(Catalog(ROOT).compose('tailscale'), RecordingUI(), DEFAULT_MODE)
        self.assertEqual((plan['resources']['cores'], plan['resources']['memory_mb']), (1, 512))
        self.assertEqual(plan['rootfs']['size_gb'], 2)
        self.assertEqual([(m['container_path'], m['type'], m['size_gb']) for m in plan['mounts']],
                         [(STATE, 'managed-volume', 1)])


def installed():
    """An installation made with the previous defaults of the recipe."""
    template = read('apps/tailscale.json')
    template['proxmox']['defaults'].update(cores=2, memory_mb=1024, rootfs_size_gb=8)
    state_volume(template)['managed_volume']['default_size_gb'] = 16
    deployment = {'vmid': 130, 'network': {'bridge': 'vmbr0', 'ipv4': 'dhcp'}, 'environment': [],
                  'rootfs': {'storage': 'local-lvm', 'size_gb': 8},
                  'resources': {'cores': 2, 'memory_mb': 1024, 'swap_mb': 512},
                  'mounts': [{'type': 'managed-volume', 'container_path': STATE, 'source': 'local-lvm',
                              'size_gb': 16, 'backup': True, 'read_only': False, 'create_if_missing': True}]}
    return {'status': 'installed', 'vmid': 130, 'installation_id': 'tailscale-130', 'template': template,
            'deployment': deployment, 'observed': {'config': '', 'config_sha256': '0'}}


class InstalledApplications(unittest.TestCase):
    def test_an_update_keeps_the_resources_of_the_installation(self):
        record = installed()
        with patch.object(transaction.usb_passthrough, 'migrated', side_effect=lambda devices: devices):
            candidate = transaction.candidate_contract(copy.deepcopy(record), 'update')
        deployment = candidate['deployment']
        self.assertEqual(deployment['resources'], record['deployment']['resources'])
        self.assertEqual(deployment['rootfs'], record['deployment']['rootfs'])
        self.assertEqual(deployment['mounts'], record['deployment']['mounts'])

    def test_the_new_recipe_recommends_nothing_lower(self):
        self.assertIsNone(recommendation(installed(), Catalog(ROOT).compose('tailscale'), 32768, 16))


if __name__ == '__main__':
    unittest.main()
