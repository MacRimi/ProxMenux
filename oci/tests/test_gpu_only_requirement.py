"""An application that only runs on a GPU says so before any question on a
host without one, read from its recipe: acceleration profiles without a CPU
one, or a GPU device it needs to start. A host that can run only one of its
GPU profiles installs that one without the message of a CPU fallback."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(Path(__file__).resolve().parent)]

from proxmenux_oci import installer  # noqa: E402
from proxmenux_oci.catalog import Catalog  # noqa: E402
from test_nvidia_compute_capability import P1000, RTX, nvidia_host  # noqa: E402

NONE = {'nvidia': False, 'intel': [], 'amd': [], 'nvidia_gpus': []}


def profile(app):
    return Catalog(ROOT).compose(app)['proxmox']['installer_profile']


def unmet(app, found, kfd=False):
    with patch('proxmenux_oci.i18n.language', return_value='en'), \
            patch.object(installer.host, 'rocm_support', return_value=None), \
            patch.object(installer.Path, 'is_char_device', return_value=kfd):
        return installer.unmet_gpu_requirement(profile(app), found)


class Requirement(unittest.TestCase):
    def test_a_gpu_only_application_is_refused_without_a_gpu(self):
        text = unmet('strata', NONE)
        self.assertIsNotNone(text)
        self.assertIn('Strata', text)

    def test_a_gpu_only_application_with_a_usable_gpu_goes_on(self):
        self.assertIsNone(unmet('strata', nvidia_host(RTX)))
        self.assertIsNone(unmet('strata', nvidia_host(P1000)))

    def test_a_required_gpu_device_missing_is_named(self):
        text = unmet('halogen-flash-server', NONE)
        self.assertIn('/dev/kfd', text)

    def test_a_required_nvidia_runtime_needs_nvidia(self):
        self.assertIsNotNone(unmet('open-webui-cuda', NONE))
        self.assertIsNone(unmet('open-webui-cuda', nvidia_host(RTX)))

    def test_an_application_with_a_cpu_profile_is_never_refused(self):
        self.assertIsNone(unmet('ollama', NONE))

    def test_devices_that_are_not_gpus_are_left_to_the_installer(self):
        self.assertIsNone(unmet('windows', NONE))

    def test_the_question_never_comes_first(self):
        template = Catalog(ROOT).compose('strata')
        ui = Mock()
        with patch('proxmenux_oci.i18n.language', return_value='en'), \
                patch.object(installer.host, 'gpus', return_value=NONE), \
                patch.object(installer.host, 'rocm_support', return_value=None):
            with self.assertRaises(installer.InstallError):
                installer.build_deployment(template, ui, installer.DEFAULT_MODE)
        ui.choose.assert_not_called()
        ui.ask.assert_not_called()


class OneGpuProfileLeft(unittest.TestCase):
    def test_it_is_installed_without_the_cpu_fallback_message(self):
        ui = Mock()
        ui.choose.side_effect = lambda text, options, default=None, **kw: default
        with patch('proxmenux_oci.i18n.language', return_value='en'), \
                patch.object(installer.host, 'gpus', return_value=nvidia_host(P1000)), \
                patch.object(installer.host, 'rocm_support', return_value=None):
            selected = installer.configure_acceleration(profile('strata'), [], True, ui, installer.DEFAULT_MODE)[1]
        self.assertEqual(selected, 'nvidia-cuda12')
        messages = ' '.join(call.args[0] for call in ui.message.call_args_list)
        self.assertNotIn('without hardware acceleration', messages)
        self.assertNotIn('has none of them', messages)
        ui.choose.assert_not_called()


if __name__ == '__main__':
    unittest.main()
