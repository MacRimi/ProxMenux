"""An image whose application runs as one fixed user, such as Selkies Desktop
(ubuntu, 1000), gets the render node it chose for that user, because it has
no init that grants the node to it."""

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from proxmenux_oci import installer  # noqa: E402
from proxmenux_oci.catalog import Catalog  # noqa: E402

HOST = {"intel": [], "amd": ["/dev/dri/renderD128"], "nvidia": False, "amd_gfx_target": None}


class ChooseVaapi:
    def __init__(self):
        self.asked = []

    def choose(self, text, options, default=None, **kwargs):
        self.asked.append(text)
        return "vaapi"

    def message(self, *args, **kwargs):
        pass


def configure(profile):
    ui = ChooseVaapi()
    with patch.object(installer.host, "gpus", return_value=HOST), \
            patch("proxmenux_oci.extra_devices.by_identity", side_effect=lambda device, **kw: device):
        devices, selected, _, environment = installer.configure_acceleration(
            profile, [], True, ui, mode=installer.DEFAULT_MODE)
    return ui, devices, selected, environment


class FixedGpuUser(unittest.TestCase):
    def setUp(self):
        template = Catalog(ROOT).compose("selkies-desktop")
        self.profile = copy.deepcopy(template["proxmox"]["installer_profile"])

    def test_the_default_install_asks_and_the_render_node_belongs_to_ubuntu(self):
        ui, devices, selected, environment = configure(self.profile)
        self.assertEqual(len(ui.asked), 1)
        self.assertEqual(selected, "vaapi")
        self.assertEqual([(d["host_path"], d["uid"], d["mode"]) for d in devices],
                         [("/dev/dri/renderD128", 1000, "0660")])
        self.assertIn({"name": "DRI_NODE", "value": "/dev/dri/renderD128", "sensitive": False}, environment)

    def test_an_invalid_uid_is_refused(self):
        request = self.profile["hardware_acceleration"]["profiles"][1]["device_requests"][0]
        for invalid in (True, -1, 4294967295, "1000"):
            request["uid"] = invalid
            with self.subTest(uid=invalid), self.assertRaises(installer.InstallError):
                configure(self.profile)

    def test_a_request_without_uid_keeps_the_root_owner(self):
        del self.profile["hardware_acceleration"]["profiles"][1]["device_requests"][0]["uid"]
        _, devices, _, _ = configure(self.profile)
        self.assertNotIn("uid", devices[0])


if __name__ == "__main__":
    unittest.main()
