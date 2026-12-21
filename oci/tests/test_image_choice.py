"""An application published as several images asks which one in every mode,
offers the GPU profiles that image supports, and keeps the image chosen when
its recipe is applied again."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from proxmenux_oci import image_choice, installer, recreation
from proxmenux_oci.catalog import Catalog
from proxmenux_oci.gpu import apply_profile_image
from proxmenux_oci.ui import UserCancelled


def webtop():
    return Catalog(ROOT).compose('webtop')


def profile_ids(profile):
    return [item['id'] for item in profile['hardware_acceleration']['profiles']]


class WebtopDesktops(unittest.TestCase):
    def test_the_desktop_is_asked_and_the_default_is_latest(self):
        template = webtop()
        ui = Mock()
        ui.choose.return_value = 'latest'
        self.assertEqual(image_choice.ask(template, ui), 'latest')
        label, options, default = ui.choose.call_args.args
        self.assertEqual(default, 'latest')
        self.assertIn('alpine-xfce', [tag for tag, _ in options])
        self.assertEqual(template['container_contract']['image']['reference'], 'lscr.io/linuxserver/webtop:latest')

    def test_the_chosen_desktop_is_the_installed_image(self):
        template = webtop()
        ui = Mock()
        ui.choose.return_value = 'debian-kde'
        image_choice.ask(template, ui)
        image = template['container_contract']['image']
        self.assertEqual((image['tag'], image['reference']), ('debian-kde', 'lscr.io/linuxserver/webtop:debian-kde'))

    def test_cancelling_the_question_cancels_the_installation(self):
        ui = Mock()
        ui.choose.return_value = None
        with self.assertRaises(UserCancelled):
            image_choice.ask(webtop(), ui)

    def test_clipboard_and_gpu_choices_like_the_selkies_desktop(self):
        template = webtop()
        names = [item['name'] for item in template['container_contract']['environment']]
        self.assertIn('SELKIES_ENABLE_BINARY_CLIPBOARD', names)
        profile = template['proxmox']['installer_profile']
        self.assertEqual(profile_ids(profile), ['none', 'vaapi', 'render', 'nvidia'])
        self.assertEqual(profile['selkies']['gpu_prompt'], 'every-mode')

    def test_alpine_desktops_offer_no_nvidia_and_x11_ones_no_wayland(self):
        template = webtop()
        image_choice.apply(template, 'alpine-mate')
        profile = image_choice.restrict(template['proxmox']['installer_profile'], template)
        self.assertEqual(profile_ids(profile), ['none', 'vaapi', 'render'])
        for gpu in profile['hardware_acceleration']['profiles'][1:]:
            self.assertNotIn('PIXELFLUX_WAYLAND', [item['name'] for item in gpu['environment']])
        image_choice.apply(template, 'ubuntu-kde')
        profile = image_choice.restrict(template['proxmox']['installer_profile'], template)
        self.assertEqual(profile_ids(profile), ['none', 'vaapi', 'render', 'nvidia'])
        vaapi = profile['hardware_acceleration']['profiles'][1]
        self.assertIn('PIXELFLUX_WAYLAND', [item['name'] for item in vaapi['environment']])

    def test_a_desktop_not_offered_is_refused(self):
        with self.assertRaises(ValueError):
            image_choice.apply(webtop(), 'ubuntu-gnome; rm')


class GpuInTheDefaultInstallation(unittest.TestCase):
    def choose(self, profile, mode):
        ui = Mock()
        ui.choose.return_value = 'vaapi'
        with patch.object(installer.host, 'gpus', return_value={}), \
                patch.object(installer, '_profile_usable', return_value=True):
            try:
                _, selected, _, _ = installer.configure_acceleration(profile, [], True, ui, mode)
            except Exception:
                selected = None
        return ui.choose.called, selected

    def test_webtop_asks_for_the_gpu_in_the_default_installation(self):
        profile = webtop()['proxmox']['installer_profile']
        asked, _ = self.choose(profile, installer.DEFAULT_MODE)
        self.assertTrue(asked)

    def test_other_selkies_applications_keep_the_cpu_there(self):
        profile = Catalog(ROOT).compose('blender')['proxmox']['installer_profile']
        asked, _ = self.choose(profile, installer.DEFAULT_MODE)
        self.assertFalse(asked)


class RecipeAppliedAgain(unittest.TestCase):
    def test_the_desktop_chosen_is_kept(self):
        installed = webtop()
        image_choice.apply(installed, 'alpine-xfce')
        newer = webtop()
        image_choice.keep(installed, newer)
        self.assertEqual(newer['container_contract']['image']['reference'], 'lscr.io/linuxserver/webtop:alpine-xfce')

    def test_modify_keeps_the_image_of_the_gpu_profile(self):
        installed = Catalog(ROOT).compose('llamacpp')
        apply_profile_image(installed, 'nvidia')
        candidate = {'template': installed, 'deployment': {'hardware_profile': 'nvidia'}}
        ui = Mock()
        ui.confirm.return_value = True
        recreation.refresh_template(candidate, ui)
        self.assertEqual(candidate['template']['container_contract']['image']['reference'],
                         'ghcr.io/ggml-org/llama.cpp:server-cuda')
        ui.confirm.assert_not_called()  # nothing changed in the recipe


if __name__ == '__main__':
    unittest.main()
