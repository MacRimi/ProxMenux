"""A volume prepared for the application belongs to the user the application
writes with: the user of the image unless the oci-compose, volume_owner, a user
set in Proxmox or PUID/PGID-style variables name another one, the last of them
winning. It is never root by default."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "remote" / "oci_mount_idmap.py"
INSTALLER = ROOT / "remote" / "install_oci.sh"


def application_ids(deployment, template, config):
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        (folder / "deployment.json").write_text(json.dumps(deployment))
        (folder / "template.json").write_text(json.dumps(template))
        (folder / "ct.conf").write_text(config)
        result = subprocess.run(
            [sys.executable, str(HELPER), "application-ids", "--deployment", str(folder / "deployment.json"),
             "--template", str(folder / "template.json"), "--config", str(folder / "ct.conf")],
            capture_output=True, text=True, check=True, cwd=ROOT / "remote")
    return tuple(map(int, result.stdout.split()))


class ApplicationVolumeOwnerTests(unittest.TestCase):
    def test_an_image_user_without_variables_owns_its_volumes(self):
        config = "arch: amd64\nlxc.init.uid: 1000\nlxc.init.gid: 1000\n"
        self.assertEqual(application_ids({}, {}, config), (1000, 1000))

    def test_an_image_that_starts_as_root_keeps_root(self):
        self.assertEqual(application_ids({}, {}, "arch: amd64\n"), (0, 0))

    def test_variables_and_volume_owner_replace_the_image_user(self):
        config = "lxc.init.uid: 1000\nlxc.init.gid: 1000\n"
        environment = {"environment": [{"name": "PUID", "value": "1500"}, {"name": "PGID", "value": "1501"}]}
        self.assertEqual(application_ids(environment, {}, config), (1500, 1501))
        template = {"proxmox": {"installer_profile": {"volume_owner": {"uid": 2000, "gid": 2001}}}}
        self.assertEqual(application_ids({}, template, config), (2000, 2001))

    def test_what_the_user_set_wins_over_the_volume_owner_of_the_recipe(self):
        config = "lxc.init.uid: 1000\nlxc.init.gid: 1000\n"
        template = {"proxmox": {"installer_profile": {"volume_owner": {"uid": 2000, "gid": 2001}}}}
        environment = {"environment": [{"name": "PUID", "value": "1500"}, {"name": "PGID", "value": "1501"}]}
        self.assertEqual(application_ids(environment, template, config), (1500, 1501))
        overridden = {"custom_lxc": ["lxc.init.uid: 3000", "lxc.init.gid: 3001"]}
        self.assertEqual(application_ids(overridden, template, config), (3000, 3001))
        # A variable set for the application still has the last word.
        self.assertEqual(application_ids(dict(overridden, **environment), template, config), (1500, 1501))

    def test_a_user_set_in_proxmox_outside_the_container_ids_is_refused(self):
        with self.assertRaises(subprocess.CalledProcessError):
            application_ids({"custom_lxc": ["lxc.init.uid: 70000"]}, {}, "arch: amd64\n")

    def test_the_installer_takes_the_owner_from_the_same_resolution(self):
        text = INSTALLER.read_text(encoding="utf-8")
        self.assertIn('oci_mount_idmap.py" application-ids', text)
        self.assertNotIn('| last // "0"', text)
        # The user set in Proxmox replaces the recipe's before the tmpfs owners
        # and HOME are worked out from it.
        flow = text[text.index("apply_installer_profile\napply_lxc_overrides\n"):]
        self.assertLess(flow.index("apply_lxc_overrides\n"), flow.index("--render-tmpfs"))
        self.assertLess(flow.index("apply_lxc_overrides\n"), flow.index("ensure_runtime_home\n"))


if __name__ == "__main__":
    unittest.main()
