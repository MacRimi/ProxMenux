"""An application offers the acceleration profiles the host can run."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from proxmenux_oci import image_choice, recreation
from proxmenux_oci.catalog import Catalog
from proxmenux_oci.cli import _app_detail_text
from proxmenux_oci.installer import ADVANCED_MODE, DEFAULT_MODE, build_deployment, configure_acceleration
from test_advanced_flow_order import RecordingUI, storages

NODE = "/dev/dri/renderD128"
V3D = {"render": NODE, "cards": ["/dev/dri/card0"], "driver": "v3d", "name": "V3D", "compatible": "brcm,2712-v3d",
       "device": "/sys/devices/platform/axi/1002000000.v3d", "capabilities": ["render", "vulkan"]}
PI = {"intel": [], "amd": [], "nvidia": False, "arch": "arm64", "soc": [V3D]}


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

    def offered(self, app, gpus, kfd=False, answer=None, desktop=None):
        template = self.catalog.compose(app)
        prompt = template["proxmox"]["installer_profile"]["hardware_acceleration"]["prompt"]
        ui = OptionsUI({**({prompt: answer} if answer else {}), **({"Desktop to install": desktop} if desktop else {})}
                       or None)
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

    def test_a_selkies_desktop_renders_on_the_gpu_of_a_soc(self, *_):
        for desktop in (None, "alpine-kde"):
            options, _, plan = self.offered("webtop", PI, answer="render", desktop=desktop)
            self.assertEqual(options, ["none", "render"], desktop)
            self.assertEqual(plan["hardware_profile"], "render")
            device, = plan["devices"]
            self.assertEqual((device["host_path"], device["container_path"], device["mode"], device["gid_strategy"],
                              device["drm_drivers"]), (NODE, NODE, "0660", "host-device-gid", ["v3d"]))
            self.assertNotIn("drm_vendor_ids", device)
            environment = {item["name"]: item["value"] for item in plan["environment"]}
            self.assertEqual((environment["DRINODE"], environment["ATTACHED_DEVICES_PERMS"],
                              environment["PIXELFLUX_WAYLAND"], environment["AUTO_GPU"]),
                             (NODE, NODE, "true", "false"))
            # The LinuxServer init points DRI_NODE at the only render node itself.
            self.assertNotIn("DRI_NODE", environment)

    def test_applications_that_cannot_use_the_gpu_of_a_soc_say_so(self, *_):
        for app in ("jellyfin", "plex", "frigate", "ollama", "llamacpp"):
            options, ui, plan = self.offered(app, PI)
            self.assertIsNone(options, app)
            self.assertEqual(plan["devices"], [], app)
            message, = ui.messages
            self.assertIn("V3D (v3d)", message, app)
            self.assertIn("none of the GPU options of this application supports it", message, app)
            self.assertNotIn("No usable GPU", message, app)

    def test_an_x86_host_is_never_offered_the_soc_profile(self, *_):
        for gpus in ({"intel": [NODE], "amd": [], "nvidia": False, "arch": "amd64", "soc": []},
                     {"intel": [NODE], "amd": [], "nvidia": False}):
            self.assertEqual(self.offered("webtop", gpus)[0], ["none", "vaapi"])
        self.assertEqual(self.offered("webtop", {"intel": [], "amd": [], "nvidia": True})[0], ["none", "nvidia"])

    def test_profiles_of_images_published_for_amd64_only_are_left_out_on_arm64(self, *_):
        amd = {"intel": [], "amd": [NODE], "nvidia": False, "arch": "arm64", "soc": []}
        self.assertEqual(self.offered("frigate", amd, kfd=True)[0], ["none", "vaapi"])
        self.assertEqual(self.offered("frigate", dict(amd, arch="amd64"), kfd=True)[0], ["none", "vaapi", "rocm"])

    def test_a_gpu_whose_images_are_published_for_amd64_only_is_named_on_arm64(self, *_):
        amd = {"intel": [], "amd": [NODE], "nvidia": False, "arch": "arm64", "soc": []}
        for app in ("ollama", "llamacpp"):
            options, ui, plan = self.offered(app, amd, kfd=True)
            self.assertIsNone(options, app)
            message, = ui.messages
            self.assertIn("The GPU of this host, AMD, needs images of this application that are published for "
                          "amd64 only, not for arm64.", message, app)
            self.assertNotIn("No usable GPU", message, app)


PROMPT = "Selkies desktop and streaming acceleration"


class SocDeviceTests(unittest.TestCase):
    def configure(self, profile, gpus, answers):
        ui = OptionsUI(answers)
        with patch("proxmenux_oci.installer.host.gpus", return_value=gpus):
            result = configure_acceleration(profile, [], True, ui, ADVANCED_MODE)
        return ui, result

    def test_the_driver_recorded_is_the_one_of_the_node_chosen(self):
        mali = dict(V3D, render="/dev/dri/renderD129", driver="panthor", name="Mali Valhall")
        profile = Catalog(ROOT).compose("webtop")["proxmox"]["installer_profile"]
        prompt = profile["hardware_acceleration"]["prompt"]
        _, (devices, *_) = self.configure(profile, dict(PI, soc=[V3D, mali]),
                                          {prompt: "render", "GPU render node": "/dev/dri/renderD129"})
        self.assertEqual([(device["host_path"], device["drm_drivers"]) for device in devices],
                         [("/dev/dri/renderD129", ["panthor"])])

    def test_a_va_api_render_node_is_not_offered_when_the_only_gpu_is_a_soc(self):
        intel = {"intel": [NODE], "amd": [], "nvidia": False, "arch": "amd64", "soc": []}
        for app in ("emby", "tvheadend"):
            profile = Catalog(ROOT).compose(app)["proxmox"]["installer_profile"]
            prompt = next(item["enable_prompt"] for item in profile["device_requests"] if item["id"] == "vaapi-render")
            for gpus, offered in ((PI, False), (dict(PI, amd=[NODE]), True), (intel, True)):
                with self.subTest(app=app, offered=offered):
                    ui, (devices, *_) = self.configure(profile, gpus, {prompt: True})
                    self.assertEqual(prompt in ui.asked, offered)
                    self.assertEqual(any(device["id"] == "vaapi-render" for device in devices), offered)


def recorded_webtop(tag=None):
    """Webtop as an installation recorded it before the profile for the GPU of
    a SoC existed."""
    template = Catalog(ROOT).compose("webtop")
    if tag:
        image_choice.apply(template, tag)
    profile = template["proxmox"]["installer_profile"]
    hardware = profile["hardware_acceleration"]
    hardware["profiles"] = [item for item in hardware["profiles"] if item["id"] != "render"]
    for choice in profile["image_choices"]["choices"]:
        if "hardware_profiles" in choice:
            choice["hardware_profiles"] = [item for item in choice["hardware_profiles"] if item != "render"]
    return template


class RecordedSelkiesTests(unittest.TestCase):
    def edit(self, template, gpus, answer="render"):
        candidate = {"template": template, "deployment": {
            "hardware_profile": "none", "devices": [], "security": {"unprivileged": True},
            "environment": [{"name": "AUTO_GPU", "value": "false", "sensitive": False}]}}
        prompt = template["proxmox"]["installer_profile"]["hardware_acceleration"]["prompt"]
        ui = OptionsUI({prompt: answer})
        with patch("proxmenux_oci.installer.host.gpus", return_value=gpus), \
                patch("proxmenux_oci.host.soc_gpus", return_value=gpus.get("soc", [])):
            recreation.edit_acceleration(candidate, ui, confirm=False)
        return ui.options.get(prompt), ui, candidate

    def test_a_desktop_installed_before_the_soc_profile_is_offered_it_on_a_soc_host(self):
        for tag in (None, "alpine-kde"):
            with self.subTest(tag=tag):
                options, ui, candidate = self.edit(recorded_webtop(tag), PI)
                self.assertEqual(options, ["none", "render"])
                self.assertEqual(ui.messages, [])
                deployment = candidate["deployment"]
                self.assertEqual(deployment["hardware_profile"], "render")
                self.assertEqual([(device["host_path"], device["drm_drivers"]) for device in deployment["devices"]],
                                 [(NODE, ["v3d"])])
                self.assertIn({"name": "DRINODE", "value": NODE, "sensitive": False}, deployment["environment"])
                profiles = candidate["template"]["proxmox"]["installer_profile"]["hardware_acceleration"]["profiles"]
                self.assertIn("render", [item["id"] for item in profiles])

    def test_a_recorded_desktop_on_an_x86_host_is_left_as_it_was(self):
        template = recorded_webtop()
        before = [item["id"] for item in template["proxmox"]["installer_profile"]["hardware_acceleration"]["profiles"]]
        options, _, candidate = self.edit(template, {"intel": [NODE], "amd": [], "nvidia": False, "arch": "amd64",
                                                     "soc": []}, answer="none")
        self.assertEqual(options, ["none", "vaapi"])
        profiles = candidate["template"]["proxmox"]["installer_profile"]["hardware_acceleration"]["profiles"]
        self.assertEqual([item["id"] for item in profiles], before)


@patch("proxmenux_oci.i18n.language", return_value="en")
class DetailTextTests(unittest.TestCase):
    def detail(self, soc):
        catalog = Catalog(ROOT)
        with patch("proxmenux_oci.host.soc_gpus", return_value=soc):
            return _app_detail_text(catalog, {"id": "webtop"}, catalog.compose("webtop"))

    def test_the_soc_option_is_listed_only_on_a_host_with_a_soc_gpu(self, _):
        label = "SoC GPU (desktop rendering; video encoded by the CPU)"
        self.assertNotIn(label, self.detail([]))
        self.assertIn("Intel/AMD (streaming rendering and encoding)", self.detail([]))
        self.assertIn(label, self.detail([V3D]))


if __name__ == "__main__":
    unittest.main()
