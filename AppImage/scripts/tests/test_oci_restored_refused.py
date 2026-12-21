"""A restored container the menu left unregistered, because its data volumes
are not in it, shows why in ProxMenux Monitor instead of Register again."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import oci_instance_info  # noqa: E402

INSTALLATION = "0f8fad5b-d9cb-469f-a165-70867728950e"
REASON = "its data volumes are not in the container: /etc/app."


def config(*mounts):
    lines = [f"#%3C!-- proxmenux-instance={INSTALLATION} --%3E", "arch: amd64", "hostname: app",
             "rootfs: local-lvm:vm-120-disk-0,size=20G"]
    lines += [f"mp{index}: {value}" for index, value in enumerate(mounts)]
    return "\n".join(lines) + "\n"


class RestoredRefused(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "instances"
        self.conf = Path(self.tmp.name) / "lxc"
        self.root.mkdir()
        self.conf.mkdir()
        for patch in (mock.patch.object(oci_instance_info, "ROOT", str(self.root)),
                      mock.patch.object(oci_instance_info, "_conf_dir", return_value=self.conf),
                      mock.patch.object(oci_instance_info, "copy_of", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def refuse(self, entries):
        (self.root / ".refused-registrations.json").write_text(json.dumps(entries))

    def write(self, vmid, text):
        (self.conf / f"{vmid}.conf").write_text(text)

    def test_a_container_without_its_data_volumes_shows_the_reason(self):
        self.write(120, config())
        self.refuse({"120": {"installation_id": INSTALLATION, "missing": ["/etc/app"], "reason": REASON}})
        result = oci_instance_info.info(120)
        self.assertEqual(result.get("restored_refused"), REASON)
        self.assertFalse(result["restored"])

    def test_once_the_volume_is_back_it_can_be_registered_again(self):
        self.write(120, config("local-lvm:vm-120-disk-1,mp=/etc/app,backup=1,size=2G"))
        self.refuse({"120": {"installation_id": INSTALLATION, "missing": ["/etc/app"], "reason": REASON}})
        result = oci_instance_info.info(120)
        self.assertNotIn("restored_refused", result)
        self.assertTrue(result["restored"])

    def test_a_reason_saved_for_another_installation_is_ignored(self):
        self.write(120, config())
        self.refuse({"120": {"installation_id": "other", "missing": ["/etc/app"], "reason": REASON}})
        result = oci_instance_info.info(120)
        self.assertNotIn("restored_refused", result)
        self.assertTrue(result["restored"])

    def test_another_container_of_the_same_application_follows_it(self):
        self.write(120, config())
        self.write(121, config())
        self.refuse({"120": {"installation_id": INSTALLATION, "missing": ["/etc/app"], "reason": REASON},
                     "121": {"installation_id": INSTALLATION, "with": [120], "reason": "another container: CT 120."}})
        self.assertEqual(oci_instance_info.info(121).get("restored_refused"), "another container: CT 120.")
        self.write(120, config("local-lvm:vm-120-disk-1,mp=/etc/app,size=2G"))
        self.assertNotIn("restored_refused", oci_instance_info.info(121))


if __name__ == "__main__":
    unittest.main()
