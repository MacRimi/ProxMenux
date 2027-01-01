"""The video encoder of a Raspberry Pi 4 is offered where there is one."""
import json
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'remote'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_generic_stack as installer
import oci_accelerators as accelerators
from proxmenux_oci import host, recreation
from proxmenux_oci.catalog import Catalog
from proxmenux_oci.cli import _app_detail_text
from proxmenux_oci.installer import ADVANCED_MODE, DEFAULT_MODE, build_deployment
from test_acceleration_profiles_of_the_host import PI, OptionsUI
from test_advanced_flow_order import storages

NODE = '/dev/video11'
PI4 = {**PI, 'h264_encoder': NODE}
APPS = ('kroma', 'jellyfin', 'jellyfin-official')
PI4_NODES = {'video10': 'bcm2835-codec-decode', 'video11': 'bcm2835-codec-encode', 'video12': 'bcm2835-codec-isp',
             'video19': 'rpi-hevc-dec', 'video31': 'bcm2835-codec-encode_image'}
PI5_NODES = {'video19': 'rpi-hevc-dec', 'video20': 'pispbe-input', 'video21': 'pispbe-output0'}


class DetectionTests(unittest.TestCase):
    def found(self, nodes):
        with tempfile.TemporaryDirectory() as root:
            for node, name in nodes.items():
                folder = Path(root) / 'sys/class/video4linux' / node
                folder.mkdir(parents=True)
                (folder / 'name').write_text(name + '\n')
            return host.h264_encoder(Path(root))

    def test_the_encoder_is_found_by_its_driver_name(self):
        self.assertEqual(self.found(PI4_NODES), NODE)
        self.assertEqual(self.found({'video5': 'bcm2835-codec-encode'}), '/dev/video5')

    def test_other_video_devices_are_not_an_encoder(self):
        for nodes in ({}, PI5_NODES, {'video11': 'USB Camera'}, {'video31': 'bcm2835-codec-encode_image'}):
            self.assertIsNone(self.found(nodes))


@patch('proxmenux_oci.host.unmounted_mountpoint', new=lambda *args, **kwargs: None)
@patch('proxmenux_oci.i18n.language', return_value='en')
@patch('proxmenux_oci.installer.host.storages', side_effect=storages)
@patch('proxmenux_oci.installer.host.bridges', return_value=[{'iface': 'vmbr0', 'cidr': '192.0.2.10/24'}])
@patch('proxmenux_oci.installer.host.timezone', return_value='Europe/Madrid')
class ProfileTests(unittest.TestCase):
    catalog = Catalog(ROOT)

    def install(self, app, gpus, answer=None, mode=DEFAULT_MODE):
        template = self.catalog.compose(app)
        prompt = template['proxmox']['installer_profile']['hardware_acceleration']['prompt']
        ui = OptionsUI({prompt: answer} if answer else None)
        with patch('proxmenux_oci.installer.host.gpus', return_value=gpus):
            plan = build_deployment(template, ui, mode)
        return ui, prompt, plan, template

    def test_a_raspberry_pi_4_gets_its_encoder(self, *_):
        for app in APPS:
            for mode in (DEFAULT_MODE, ADVANCED_MODE):
                with self.subTest(app=app, mode=mode):
                    ui, prompt, plan, _template = self.install(app, PI4, 'raspberry-pi', mode)
                    self.assertEqual(ui.options[prompt], ['none', 'raspberry-pi'])
                    self.assertEqual([(d['host_path'], d['container_path'], d['gid_strategy'])
                                      for d in plan['devices']], [(NODE, NODE, 'host-device-gid')])

    def test_the_node_is_the_one_found_on_the_host(self, *_):
        plan = self.install('kroma', {**PI4, 'h264_encoder': '/dev/video5'}, 'raspberry-pi')[2]
        self.assertEqual(plan['devices'][0]['host_path'], '/dev/video5')

    def test_only_kroma_proposes_it(self, *_):
        for app, expected in (('kroma', 'raspberry-pi'), ('jellyfin', 'none'), ('jellyfin-official', 'none')):
            self.assertEqual(self.install(app, PI4)[2]['hardware_profile'], expected, app)

    def test_a_raspberry_pi_5_stays_on_the_cpu(self, *_):
        for app in APPS:
            ui, _prompt, plan, _template = self.install(app, {**PI, 'h264_encoder': None})
            self.assertEqual((plan['hardware_profile'], plan['devices']), ('none', []), app)
            self.assertIn('V3D', ui.messages[0])

    def test_jellyfin_is_configured_for_it(self, *_):
        for app in ('jellyfin', 'jellyfin-official'):
            plan = self.install(app, PI4, 'raspberry-pi')[2]
            self.assertEqual(plan['post_start_configurations'][0]['settings'],
                             {'HardwareAccelerationType': 'v4l2m2m', 'EnableHardwareEncoding': 'true'})
        plan = self.install('jellyfin', PI4, 'raspberry-pi')[2]
        self.assertIn(NODE, [e['value'] for e in plan['environment'] if e['name'] == 'ATTACHED_DEVICES_PERMS'])

    def test_modify_can_add_and_remove_it(self, *_):
        _ui, prompt, plan, template = self.install('jellyfin', PI4, 'none')
        for answer, nodes in (('raspberry-pi', [NODE]), ('raspberry-pi', [NODE]), ('none', [])):
            with patch('proxmenux_oci.host.gpus', return_value=PI4):
                recreation.edit_acceleration({'template': template, 'deployment': plan},
                                             OptionsUI({prompt: answer}), confirm=False)
            self.assertEqual([d['host_path'] for d in plan['devices']], nodes)

    def test_the_details_list_it_only_on_a_host_with_the_encoder(self, *_):
        template = self.catalog.compose('kroma')
        for node, expected in ((NODE, True), (None, False)):
            with patch('proxmenux_oci.host.h264_encoder', return_value=node):
                self.assertEqual('Raspberry Pi 4' in _app_detail_text(None, {'title': 'KROMA'}, template), expected)


class CatalogTests(unittest.TestCase):
    def test_an_engine_that_does_not_know_the_encoder_keeps_its_recipe(self):
        # A catalog reaches an engine before its update does: the engine only
        # holds back a recipe with an installer_profile key it does not have.
        found = set()
        for folder in ('apps', 'curated', 'overlays'):
            for path in sorted((ROOT / 'catalog' / folder).glob('*.json')):
                text = path.read_text(encoding='utf-8')
                profile = json.loads(text).get('proxmox', {}).get('installer_profile', {})
                with self.subTest(path=path.name, folder=folder):
                    self.assertEqual('"v4l2_encoder"' in text, bool(profile.get('video_encoder')))
                if profile.get('video_encoder'):
                    found.add(path.stem)
        self.assertEqual(found, set(APPS))


class NumberTests(unittest.TestCase):
    """The kernel can give a node other numbers after a reboot."""
    BEFORE = {NODE: {'path': NODE, 'major': 81, 'minor': 2, 'uid': 0, 'gid': 44, 'mode': 0o660}}

    def host(self, **changes):
        return patch.object(accelerators.drm, 'snapshot', return_value={**self.BEFORE[NODE], **changes})

    def test_other_numbers_are_the_same_device(self):
        with self.host(minor=5):
            accelerators.verify_baseline(self.BEFORE, {'devices': []})
            accelerators.verify(self.BEFORE)
            accelerators.verify_observation(self.BEFORE, {'gpu_devices': {NODE: {**self.BEFORE[NODE], 'minor': 5}}})

    def test_other_permissions_are_still_refused(self):
        for change in ({'gid': 992}, {'mode': 0o666}, {'uid': 1000}, {'path': '/dev/video12'}):
            with self.subTest(change=change), self.host(**{'minor': 5, **change}):
                for check in (lambda: accelerators.verify_baseline(self.BEFORE, {'devices': []}),
                              lambda: accelerators.verify(self.BEFORE)):
                    with self.assertRaises(ValueError):
                        check()


class SuiteTests(unittest.TestCase):
    """The Arr suite creates its containers stopped, so what Jellyfin needs
    once it has started is applied by the suite and not by each container."""
    SETTING = {'id': 'jellyfin-raspberry-pi', 'type': 'jellyfin-encoding-xml', 'required': True, 'timeout_seconds': 0,
               'candidate_paths': ['/config/encoding.xml'], 'settings': {'HardwareAccelerationType': 'v4l2m2m'}}

    def service(self):
        return {'name': 'jellyfin', 'vmid': 9001, 'template': {}, 'healthcheck': {'type': 'http', 'url': 'http://192.0.2.5:8096'},
                'deployment': {'mounts': [], 'post_start_configurations': [dict(self.SETTING)]}}

    def test_the_container_is_created_without_it(self):
        service = self.service()
        with tempfile.TemporaryDirectory() as folder, patch.object(installer.subprocess, 'Popen') as popen, \
                patch.object(installer, 'relay_child_output', return_value={'vmid': 9001}):
            popen.return_value.wait.return_value = 0
            popen.return_value.poll.return_value = 0
            installer.create_service(service, Path(folder))
            plan = json.loads((Path(folder) / 'deployment.json').read_text())
        self.assertEqual(plan['post_start_configurations'], [])
        self.assertEqual(len(service['deployment']['post_start_configurations']), 1)

    def apply(self, found, **changes):
        service, steps = self.service(), []
        service['deployment']['post_start_configurations'][0].update(changes)
        with patch.object(installer, 'run', side_effect=lambda *args, **_: steps.append(' '.join(map(str, args[:2])))), \
                patch.object(installer.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0 if found else 1)), \
                patch.object(installer.oci_halt_relay, 'stop', side_effect=lambda *_: steps.append('stop')), \
                patch.object(installer.oci_mount_lock, 'release', side_effect=lambda *_: steps.append('unmount')), \
                patch.object(installer, 'wait_web', side_effect=lambda *_: steps.append('ready')), \
                patch.object(installer, 'msg_info'), patch.object(installer, 'msg_ok'), patch.object(installer, 'msg_warn'):
            installer.apply_post_start_configurations(service)
        return steps

    def test_it_is_applied_with_the_container_stopped(self):
        self.assertEqual(self.apply(True), ['stop', 'pct mount', f"python3 {installer.HERE / 'configure_jellyfin_encoding.py'}",
                                            'unmount', 'pct start', 'ready'])

    def test_a_missing_configuration_stops_only_a_required_one(self):
        with self.assertRaises(RuntimeError):
            self.apply(False)
        self.assertEqual(self.apply(False, required=False), [])


if __name__ == '__main__':
    unittest.main()
