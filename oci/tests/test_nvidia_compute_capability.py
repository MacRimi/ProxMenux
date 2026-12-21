"""A CUDA image built for newer NVIDIA generations only is not offered on a
host whose GPUs are all older, and the installation says why before anything
is downloaded. A capability the driver does not report never blocks."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from proxmenux_oci import host, installer, recreation
from proxmenux_oci.catalog import Catalog

P1000 = {'name': 'Quadro P1000', 'compute_capability': '6.1'}
RTX = {'name': 'NVIDIA GeForce RTX 3060', 'compute_capability': '8.6'}
UNKNOWN = {'name': 'Tesla K80', 'compute_capability': None}


def nvidia_host(*gpus, amd=False):
    return {'intel': [], 'amd': ['/dev/dri/renderD128'] if amd else [], 'nvidia': True,
            'amd_gfx_target': 100300 if amd else None, 'nvidia_gpus': list(gpus)}


def run(output='', returncode=0):
    return Mock(return_value=subprocess.CompletedProcess([], returncode, stdout=output, stderr=''))


class Detection(unittest.TestCase):
    def test_a_capability_is_read_as_major_and_minor(self):
        self.assertEqual(host.compute_capability('6.1'), (6, 1))
        self.assertEqual(host.compute_capability(' 7.5\n'), (7, 5))
        self.assertEqual(host.compute_capability('12.0'), (12, 0))
        self.assertGreater(host.compute_capability('10.0'), host.compute_capability('7.5'))
        for garbage in ('', None, '[N/A]', '7', 'sm_75', '7.5.1'):
            self.assertIsNone(host.compute_capability(garbage), garbage)

    def test_each_gpu_comes_with_its_name_and_capability(self):
        self.assertEqual(host.nvidia_gpus('Quadro P1000, 6.1\n'), [P1000])
        self.assertEqual(host.nvidia_gpus('Quadro P1000, 6.1\nNVIDIA GeForce RTX 3060, 8.6\n\n'), [P1000, RTX])
        self.assertEqual(host.nvidia_gpus('Tesla K80, [N/A]\n'), [UNKNOWN])
        self.assertEqual(host.nvidia_gpus('garbage\n'), [{'name': 'garbage', 'compute_capability': None}])
        self.assertEqual(host.nvidia_gpus(''), [])

    def test_the_driver_is_asked_for_the_name_and_capability(self):
        with patch.object(host.subprocess, 'run', run('Quadro P1000, 6.1\n')) as called:
            self.assertEqual(host.nvidia_gpus(), [P1000])
        self.assertEqual(called.call_args.args[0],
                         ['nvidia-smi', '--query-gpu=name,compute_cap', '--format=csv,noheader'])

    def test_a_missing_or_old_driver_knows_nothing(self):
        with patch.object(host.subprocess, 'run', side_effect=FileNotFoundError):
            self.assertEqual(host.nvidia_gpus(), [])
        with patch.object(host.subprocess, 'run', side_effect=subprocess.TimeoutExpired('nvidia-smi', 15)):
            self.assertEqual(host.nvidia_gpus(), [])
        # A driver older than the compute_cap field refuses the whole query.
        with patch.object(host.subprocess, 'run', run('Field "compute_cap" is not a valid field to query.', 2)):
            self.assertEqual(host.nvidia_gpus(), [])

    def test_the_hardware_of_the_host_carries_the_nvidia_gpus(self):
        with patch.object(host._hardware, 'gpus', return_value={'intel': [], 'amd': [], 'nvidia': True}), \
                patch.object(host, 'nvidia_gpus', return_value=[P1000]):
            self.assertEqual(host.gpus()['nvidia_gpus'], [P1000])
        with patch.object(host._hardware, 'gpus', return_value={'intel': [], 'amd': [], 'nvidia': False}), \
                patch.object(host, 'nvidia_gpus') as asked:
            self.assertEqual(host.gpus()['nvidia_gpus'], [])
        asked.assert_not_called()

    def test_below_only_when_every_gpu_is_known_and_older(self):
        self.assertTrue(host.nvidia_below('7.5', [P1000]))
        self.assertFalse(host.nvidia_below('7.5', [RTX]))
        self.assertFalse(host.nvidia_below('6.1', [P1000]))
        self.assertFalse(host.nvidia_below('7.5', [P1000, RTX]))
        self.assertFalse(host.nvidia_below('7.5', [P1000, UNKNOWN]))
        self.assertFalse(host.nvidia_below('7.5', []))
        self.assertFalse(host.nvidia_below('7.5', None))
        self.assertFalse(host.nvidia_below(None, [P1000]))


CPU = {'id': 'cpu', 'label': 'CPU', 'device_requests': []}
CUDA = {'id': 'nvidia', 'label': 'NVIDIA (CUDA)', 'nvidia_min_compute_capability': '7.5',
        'device_requests': [{'id': 'nvidia-runtime', 'kind': 'nvidia-runtime'}]}
VULKAN = {'id': 'vulkan', 'label': 'Intel/AMD (Vulkan)',
          'device_requests': [{'id': 'gpu', 'kind': 'character-device', 'host_path_default': '/dev/dri/renderD128',
                               'drm_vendor_ids': ['0x1002']}]}


def configured(profile, found, mode=installer.DEFAULT_MODE):
    ui = Mock()
    ui.choose.side_effect = lambda text, options, default=None, **kw: default
    with patch('proxmenux_oci.i18n.language', return_value='en'), \
            patch.object(installer.host, 'gpus', return_value=found):
        selected = installer.configure_acceleration(profile, [], True, ui, mode)[1]
    offered = [tag for tag, _ in ui.choose.call_args_list[0].args[1]] if ui.choose.called else None
    messages = [call.args[0] for call in ui.message.call_args_list]
    return selected, offered, messages


def generic(*profiles, preselect=('nvidia',), unsupported=None):
    hardware = {'prompt': 'Acceleration', 'default': 'cpu', 'preselect_detected': list(preselect),
                'profiles': list(profiles)}
    if unsupported:
        hardware['unsupported_gpu'] = {'warning': unsupported}
    return {'hardware_acceleration': hardware}


class Offer(unittest.TestCase):
    def test_a_gpu_too_old_falls_back_to_the_cpu_and_says_why(self):
        selected, offered, messages = configured(generic(CPU, CUDA), nvidia_host(P1000))
        self.assertEqual(selected, 'cpu')
        self.assertIsNone(offered)
        self.assertEqual(len(messages), 1)
        self.assertIn('Quadro P1000 (6.1)', messages[0])
        self.assertIn('7.5 or newer', messages[0])
        self.assertNotIn('No usable GPU', messages[0])

    def test_the_recipe_warning_follows_the_reason(self):
        messages = configured(generic(CPU, CUDA, unsupported='Use a newer GPU.'), nvidia_host(P1000))[2]
        self.assertTrue(messages[0].endswith('so it is not offered.\n\nUse a newer GPU.'), messages[0])

    def test_a_gpu_new_enough_is_preselected(self):
        self.assertEqual(configured(generic(CPU, CUDA), nvidia_host(RTX))[:2], ('nvidia', ['cpu', 'nvidia']))

    def test_one_gpu_new_enough_among_several_is_enough(self):
        selected, offered, messages = configured(generic(CPU, CUDA), nvidia_host(P1000, RTX))
        self.assertEqual((selected, offered, messages), ('nvidia', ['cpu', 'nvidia'], []))

    def test_an_unknown_capability_keeps_the_profile(self):
        for gpus in ([UNKNOWN], [P1000, UNKNOWN], []):
            with self.subTest(gpus=gpus):
                selected, offered, messages = configured(generic(CPU, CUDA), nvidia_host(*gpus))
                self.assertEqual((selected, offered, messages), ('nvidia', ['cpu', 'nvidia'], []))
        found = nvidia_host()
        del found['nvidia_gpus']
        self.assertEqual(configured(generic(CPU, CUDA), found)[0], 'nvidia')

    def test_a_profile_without_a_minimum_is_offered_as_before(self):
        plain = {key: value for key, value in CUDA.items() if key != 'nvidia_min_compute_capability'}
        self.assertEqual(configured(generic(CPU, plain), nvidia_host(P1000))[0], 'nvidia')

    def test_another_gpu_takes_the_preselection_and_the_reason_is_said(self):
        found = nvidia_host(P1000, amd=True)
        selected, offered, messages = configured(generic(CPU, CUDA, VULKAN, preselect=('nvidia', 'vulkan')), found)
        self.assertEqual((selected, offered), ('vulkan', ['cpu', 'vulkan']))
        self.assertEqual(len(messages), 1)
        self.assertIn('Quadro P1000 (6.1)', messages[0])

    def test_modify_keeps_the_profile_in_use(self):
        template = Catalog(ROOT).compose('unsloth')
        candidate = {'template': template, 'deployment': {'hardware_profile': 'nvidia', 'environment': [],
                                                          'devices': []}}
        ui = Mock()
        ui.choose.side_effect = lambda text, options, default=None, **kw: default
        with patch('proxmenux_oci.i18n.language', return_value='en'), \
                patch.object(installer.host, 'gpus', return_value=nvidia_host(P1000)):
            recreation.edit_acceleration(candidate, ui, confirm=False)
        self.assertEqual(candidate['deployment']['hardware_profile'], 'nvidia')


class Unsloth(unittest.TestCase):
    def test_the_nvidia_profile_needs_turing(self):
        texts = []
        for path in ('catalog/curated/unsloth.json', 'catalog/apps/unsloth.json'):
            texts.append((ROOT / path).read_bytes())
            hardware = json.loads(texts[-1])['proxmox']['installer_profile']['hardware_acceleration']
            nvidia = next(item for item in hardware['profiles'] if item['id'] == 'nvidia')
            self.assertEqual(nvidia['nvidia_min_compute_capability'], '7.5')
            self.assertIn('Turing (RTX 20) or newer', nvidia['label'])
        self.assertEqual(texts[0], texts[1])

    def test_a_quadro_p1000_installs_on_the_cpu_before_any_download(self):
        profile = Catalog(ROOT).compose('unsloth')['proxmox']['installer_profile']
        with patch('pathlib.Path.is_char_device', return_value=False):
            selected, offered, messages = configured(profile, nvidia_host(P1000))
        self.assertEqual((selected, offered), ('cpu', None))
        self.assertIn('Quadro P1000 (6.1)', messages[0])
        self.assertIn('7.5 or newer', messages[0])
        self.assertIn('Turing (RTX 20) or newer', messages[0])

    def test_a_turing_gpu_is_preselected(self):
        profile = Catalog(ROOT).compose('unsloth')['proxmox']['installer_profile']
        turing = {'name': 'NVIDIA GeForce RTX 2060', 'compute_capability': '7.5'}
        with patch('pathlib.Path.is_char_device', return_value=False):
            self.assertEqual(configured(profile, nvidia_host(turing))[0], 'nvidia')


if __name__ == '__main__':
    unittest.main()
