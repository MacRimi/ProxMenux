"""An image built on the LinuxServer Selkies base, but published by someone
else, receives the same GPU profile as the LinuxServer Selkies images."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from proxmenux_oci.catalog import Catalog
from proxmenux_oci import image_choice
from proxmenux_oci.gpu import apply_selkies_contract

ARTCRAFT = ('cadcraft', 'deckcraft', 'designcraft', 'effectcraft', 'figcraft', 'filmcraft', 'gridcraft',
            'lightcraft', 'pdfcraft', 'photocraft', 'soundcraft', 'vectorcraft', 'wordcraft')


def template(reference, base):
    return {'container_contract': {'image': {'reference': reference}, 'environment': []},
            'proxmox': {'installer_profile': {'selkies': {'base': base}}}}


class SelkiesBaseImageTests(unittest.TestCase):
    def test_an_image_built_on_the_selkies_base_gets_the_gpu_profile(self):
        built = template('docker.io/junkerderprovinz/photocraft:latest',
                         'FROM ghcr.io/linuxserver/baseimage-selkies:ubunturesolute')
        apply_selkies_contract(built)
        profiles = built['proxmox']['installer_profile']['hardware_acceleration']['profiles']
        self.assertEqual([item['id'] for item in profiles], ['none', 'vaapi', 'render', 'nvidia'])

    def test_any_other_image_is_still_refused(self):
        other = template('docker.io/someone/desktop:latest', 'FROM ubuntu:24.04')
        with self.assertRaises(ValueError):
            apply_selkies_contract(copy.deepcopy(other))

    def test_every_artcraft_app_offers_the_gpu_to_its_desktop(self):
        catalog = Catalog(ROOT)
        for app in ARTCRAFT:
            with self.subTest(app=app):
                profile = catalog.compose(app)['proxmox']['installer_profile']
                vaapi = next(item for item in profile['hardware_acceleration']['profiles'] if item['id'] == 'vaapi')
                self.assertEqual(set(vaapi['environment_from_devices']),
                                 {'DRINODE', 'DRI_NODE', 'ATTACHED_DEVICES_PERMS'})
                self.assertEqual(profile['device_permissions']['environment'], 'ATTACHED_DEVICES_PERMS')
                self.assertEqual(profile['hardware_acceleration']['default'], 'none')

    def test_every_selkies_app_offers_the_gpu_of_a_soc_to_its_desktop(self):
        catalog = Catalog(ROOT)
        apps = sorted({path.stem for folder in ('apps', 'overlays')
                       for path in (ROOT / 'catalog' / folder).glob('*.json')
                       if json.loads(path.read_text()).get('proxmox', {}).get('installer_profile', {}).get('selkies')})
        self.assertGreater(len(apps), 50)
        for app in apps:
            with self.subTest(app=app):
                profile = catalog.compose(app)['proxmox']['installer_profile']
                ids = [item['id'] for item in profile['hardware_acceleration']['profiles']]
                self.assertEqual(ids.count('render'), 1)
                self.assertEqual(ids.index('render'), ids.index('vaapi') + 1)
                render = next(item for item in profile['hardware_acceleration']['profiles'] if item['id'] == 'render')
                request, = render['device_requests']
                self.assertEqual((request['gpu_capability'], request['gid_strategy'], request['mode'],
                                  request['container_path_strategy']),
                                 ('render', 'host-device-gid', '0660', 'same-as-host'))
                self.assertNotIn('drm_vendor_ids', request)
                self.assertEqual(render['environment_from_devices'],
                                 {'DRINODE': ['selkies-render'], 'ATTACHED_DEVICES_PERMS': ['selkies-render']})
                self.assertEqual(profile['device_permissions']['strategy'], 'linuxserver-native-init')

    def test_the_alpine_desktops_of_webtop_keep_the_soc_profile(self):
        template = Catalog(ROOT).compose('webtop')
        for tag in ('alpine-i3', 'alpine-kde', 'alpine-mate', 'alpine-xfce'):
            with self.subTest(tag=tag):
                image_choice.apply(template, tag)
                profile = image_choice.restrict(template['proxmox']['installer_profile'], template)
                self.assertEqual([item['id'] for item in profile['hardware_acceleration']['profiles']],
                                 ['none', 'vaapi', 'render'])

    def test_the_soc_profile_is_added_once(self):
        built = template('lscr.io/linuxserver/webtop:latest', 'FROM ghcr.io/linuxserver/baseimage-selkies:alpine324')
        apply_selkies_contract(built)
        apply_selkies_contract(built)
        profiles = built['proxmox']['installer_profile']['hardware_acceleration']['profiles']
        self.assertEqual([item['id'] for item in profiles], ['none', 'vaapi', 'render'])


if __name__ == '__main__':
    unittest.main()
