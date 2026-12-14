"""Every container of a stack is named after its application in the OCI
lists; its own template only carries the name of its Compose service."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from proxmenux_oci import management  # noqa: E402

STACK_ID = "11111111-1111-4111-8111-111111111111"
PRIMARY = {"vmid": 5053, "installation_id": STACK_ID, "status": "installed",
           "template": {"catalog_ui": {"title": {"en_US": "app"}}},
           "stack": {"template": {"catalog_ui": {"title": {"en_US": "BookOrbit"}}}}}
MEMBER = {"vmid": 5054, "status": "installed", "template": {"catalog_ui": {"title": {"en_US": "postgres"}}},
          "stack_member": {"primary_vmid": 5053, "stack_id": STACK_ID, "name": "postgres"}}
SINGLE = {"vmid": 4021, "status": "installed", "template": {"catalog_ui": {"title": {"en_US": "Open WebUI"}}}}
records = {5053: PRIMARY, 5054: MEMBER, 4021: SINGLE}
instances = SimpleNamespace(ROOT=Path("/nonexistent"), read=lambda root, vmid: records[vmid])


def title(record):
    return management._row_title(instances, record, management.public_row(record, {}))


class StackTitles(unittest.TestCase):
    def test_the_main_container_carries_the_name_of_the_application(self):
        self.assertEqual(title(PRIMARY), "BookOrbit")

    def test_a_member_is_named_after_the_application_and_its_role(self):
        self.assertEqual(title(MEMBER), "BookOrbit · postgres")

    def test_a_single_application_keeps_its_own_name(self):
        self.assertEqual(title(SINGLE), "Open WebUI")

    def test_a_member_whose_stack_cannot_be_read_keeps_its_service_name(self):
        lost = dict(MEMBER, stack_member={"primary_vmid": 9999, "name": "postgres"})
        broken = SimpleNamespace(ROOT=Path("/nonexistent"),
                                 read=lambda root, vmid: (_ for _ in ()).throw(OSError("gone")))
        self.assertEqual(management._row_title(broken, lost, management.public_row(lost, {})), "postgres")

    def test_a_member_whose_main_vmid_holds_another_installation_keeps_its_service_name(self):
        other = dict(PRIMARY, installation_id="99999999-9999-4999-8999-999999999999",
                     stack={"template": {"catalog_ui": {"title": {"en_US": "Another"}}}})
        replaced = SimpleNamespace(ROOT=Path("/nonexistent"), read=lambda root, vmid: {5053: other}[vmid])
        self.assertEqual(management._row_title(replaced, MEMBER, management.public_row(MEMBER, {})), "postgres")


if __name__ == "__main__":
    unittest.main()
