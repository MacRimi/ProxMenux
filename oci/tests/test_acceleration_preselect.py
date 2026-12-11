"""Ollama and llama.cpp come with the GPU of the host already chosen: NVIDIA
when there is one, Vulkan on an Intel or AMD GPU, the CPU otherwise. The
profile an installation already uses stays chosen in Modify."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from proxmenux_oci import installer, recreation
from proxmenux_oci.catalog import Catalog

NONE = {'nvidia': False, 'intel': False, 'amd': False}
AMD = {**NONE, 'amd': True, 'amd_gfx_target': 'gfx1035'}
NVIDIA = {**NONE, 'nvidia': True}


def preselected(app, found):
    profile = Catalog(ROOT).compose(app)['proxmox']['installer_profile']
    ui = Mock()
    ui.choose.side_effect = lambda text, options, default=None, **kw: default
    with patch.object(installer.host, 'gpus', return_value=found), \
            patch.object(installer.host, 'rocm_support', return_value=None):
        try:
            selected = installer.configure_acceleration(profile, [], True, ui, installer.DEFAULT_MODE)[1]
        except Exception:
            selected = None
    # With nothing but the CPU usable there is no question: the CPU is used.
    return ui.choose.call_args_list[0].args[2] if ui.choose.called else selected


class Preselect(unittest.TestCase):
    def test_an_amd_or_intel_gpu_comes_with_vulkan(self):
        for app in ('ollama', 'llamacpp'):
            with self.subTest(app=app):
                self.assertEqual(preselected(app, AMD), 'vulkan')

    def test_nvidia_comes_first(self):
        for app in ('ollama', 'llamacpp'):
            with self.subTest(app=app):
                self.assertEqual(preselected(app, {**AMD, 'nvidia': True}), 'nvidia')

    def test_without_a_gpu_the_cpu_stays(self):
        self.assertEqual(preselected('ollama', NONE), 'cpu')

    def test_other_applications_keep_their_default(self):
        self.assertEqual(preselected('frigate', AMD),
                         Catalog(ROOT).compose('frigate')['proxmox']['installer_profile']['hardware_acceleration']['default'])

    def test_modify_keeps_the_profile_in_use(self):
        template = Catalog(ROOT).compose('ollama')
        candidate = {'template': template, 'deployment': {'hardware_profile': 'cpu', 'environment': [], 'devices': []}}
        ui = Mock()
        ui.choose.side_effect = lambda text, options, default=None, **kw: default
        with patch.object(installer.host, 'gpus', return_value=AMD), \
                patch.object(installer.host, 'rocm_support', return_value=None):
            recreation.edit_acceleration(candidate, ui, confirm=False)
        self.assertEqual(ui.choose.call_args_list[0].args[2], 'cpu')
        self.assertEqual(candidate['deployment']['hardware_profile'], 'cpu')


if __name__ == '__main__':
    unittest.main()
