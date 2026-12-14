"""An application offers the acceleration profiles the host can run."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from proxmenux_oci.catalog import Catalog
from proxmenux_oci.installer import DEFAULT_MODE, build_deployment
from test_advanced_flow_order import RecordingUI, storages

NODE = "/dev/dri/renderD128"


class OptionsUI(RecordingUI):
    def __init__(self, answers=None):
        super().__init__(answers)
        self.options, self.messages = {}, []

    def choose(self, text, options, default=None):
        self.options[text] = [tag for tag, _ in options]
        return super().choose(text, options, default)

    def message(self, text, title=None):
        self.messages.append(text)


@patch("proxmenux_oci.host.unmounted_mountpoint", new=lambda *args, **kwargs: None)
@patch("proxmenux_oci.i18n.language", return_value="en")
@patch("proxmenux_oci.installer.host.storages", side_effect=storages)
@patch("proxmenux_oci.installer.host.bridges", return_value=[{"iface": "vmbr0", "cidr": "192.0.2.10/24"}])
@patch("proxmenux_oci.installer.host.timezone", return_value="Europe/Madrid")
class HostProfileTests(unittest.TestCase):
    catalog = Catalog(ROOT)

    def offered(self, app, gpus, kfd=False, answer=None):
        template = self.catalog.compose(app)
        prompt = template["proxmox"]["installer_profile"]["hardware_acceleration"]["prompt"]
        ui = OptionsUI({prompt: answer} if answer else None)
        with patch("proxmenux_oci.installer.host.gpus", return_value=gpus), \
                patch("pathlib.Path.is_char_device", return_value=kfd):
            plan = build_deployment(template, ui, DEFAULT_MODE)
        return ui.options.get(prompt), ui, plan

    def test_an_amd_host_is_not_offered_nvidia(self, *_):
        amd = {"intel": [], "amd": [NODE], "nvidia": False}
        self.assertEqual(self.offered("frigate", amd, kfd=True)[0], ["none", "vaapi", "rocm"])
        self.assertEqual(self.offered("ollama", amd, kfd=True)[0], ["cpu", "vulkan", "rocm"])
        self.assertEqual(self.offered("llamacpp", amd, kfd=True)[0], ["cpu", "vulkan", "rocm"])

    def test_a_radeon_780m_gets_rocm_as_experimental_with_its_generation(self, *_):
        # gfx1103 is not among the kernels of the Ollama and llama.cpp ROCm
        # images; it runs presented as gfx1100. Without its compute device,
        # Vulkan still uses it.
        amd = {"intel": [], "amd": [NODE], "nvidia": False, "amd_gfx_target": 110003}
        for app in ("ollama", "llamacpp"):
            with patch("proxmenux_oci.installer.confirm_experimental_rocm", return_value=True):
                plan = self.offered(app, amd, kfd=True, answer="rocm")[2]
            override = [item["value"] for item in plan["environment"] if item["name"] == "HSA_OVERRIDE_GFX_VERSION"]
            self.assertEqual(override, ["11.0.0"], app)
            if app == "ollama":
                self.assertIn({"name": "OLLAMA_IGPU_ENABLE", "value": "1", "sensitive": False}, plan["environment"])
            self.assertEqual(self.offered(app, amd, kfd=False)[0], ["cpu", "vulkan"], app)
        # Ollama leaves an integrated GPU out unless it is told to use it.
        plan = self.offered("ollama", amd, kfd=False, answer="vulkan")[2]
        self.assertIn({"name": "OLLAMA_IGPU_ENABLE", "value": "1", "sensitive": False}, plan["environment"])

    def test_rocm_is_not_offered_without_its_compute_device(self, *_):
        amd = {"intel": [], "amd": [NODE], "nvidia": False}
        self.assertEqual(self.offered("frigate", amd, kfd=False)[0], ["none", "vaapi"])

    def test_an_intel_and_nvidia_host_is_not_offered_amd(self, *_):
        both = {"intel": [NODE], "amd": [], "nvidia": True}
        self.assertEqual(self.offered("frigate", both)[0], ["none", "vaapi", "nvidia"])
        self.assertEqual(self.offered("llamacpp", both)[0], ["cpu", "nvidia", "vulkan", "intel"])

    def test_a_host_without_gpu_is_told_and_not_asked(self, *_):
        nothing = {"intel": [], "amd": [], "nvidia": False}
        for app in ("faster-whisper", "ollama", "frigate"):
            options, ui, plan = self.offered(app, nothing)
            self.assertIsNone(options, app)
            self.assertTrue(any("No usable GPU" in message for message in ui.messages), app)
            self.assertEqual(plan["devices"], [], app)

    def test_open_webui_with_ollama_says_what_to_install_for_an_amd_or_intel_gpu(self, *_):
        # Its image carries CUDA but no Vulkan driver of Mesa nor ROCm.
        for gpus in ({"intel": [], "amd": [NODE], "nvidia": False}, {"intel": [NODE], "amd": [], "nvidia": False}):
            options, ui, plan = self.offered("open-webui-ollama", gpus, kfd=True)
            self.assertIsNone(options)
            self.assertTrue(any("install the Ollama application of the catalog" in message for message in ui.messages))
            self.assertEqual(plan["devices"], [])
        options, ui, _ = self.offered("open-webui-ollama", {"intel": [], "amd": [], "nvidia": False})
        self.assertTrue(any("No usable GPU" in message for message in ui.messages))
        options, _, plan = self.offered("open-webui-ollama", {"intel": [], "amd": [], "nvidia": True})
        self.assertEqual(options, ["cpu", "nvidia"])
        self.assertEqual(plan["hardware_profile"], "nvidia")

    def test_lm_studio_runs_its_models_on_the_gpu_of_the_host(self, *_):
        options, _, plan = self.offered("lm-studio", {"intel": [], "amd": [NODE], "nvidia": False})
        self.assertEqual(options, ["none", "vulkan"])
        self.assertEqual(plan["hardware_profile"], "vulkan")
        self.assertEqual([device["host_path"] for device in plan["devices"]], [NODE])
        options, _, plan = self.offered("lm-studio", {"intel": [NODE], "amd": [], "nvidia": True})
        self.assertEqual(options, ["none", "vulkan", "nvidia"])
        self.assertEqual(plan["hardware_profile"], "nvidia")
        self.assertGreaterEqual(plan["rootfs"]["size_gb"], 32)

    def test_the_render_node_proposed_belongs_to_the_gpu_of_the_profile(self, *_):
        # The first render node of this host is the NVIDIA one; Intel's is the second.
        gpus = {"intel": ["/dev/dri/renderD129"], "amd": [], "nvidia": True}
        _, _, plan = self.offered("llamacpp", gpus, answer="intel")
        self.assertEqual([device["host_path"] for device in plan["devices"]], ["/dev/dri/renderD129"])


if __name__ == "__main__":
    unittest.main()
