"""A stack member whose translated recipe changed between the plan and its
replacement names the fields that differ, and never their values."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402

PLAN = {
    "vmid": 112, "installation_id": "a", "template": {"image": "ml:release"},
    "deployment": {
        "devices": [{"host_path": "/dev/dri/renderD128", "container_gid": 993}],
        "environment": [{"name": "DB_PASSWORD", "value": "secret-one"}],
        "machine_learning": {"acceleration": "openvino"},
    },
}


class TranslatedDifferences(unittest.TestCase):
    def test_the_same_translation_has_no_differences(self):
        self.assertEqual(transaction.translated_differences(PLAN, dict(PLAN)), [])

    def test_each_changed_field_is_named_by_its_path(self):
        current = {**PLAN, "deployment": {
            "devices": [{"host_path": "/dev/dri/renderD128"}],
            "environment": [{"name": "DB_PASSWORD", "value": "secret-two"}],
            "machine_learning": {"acceleration": "openvino"},
            "work_storage": "backups",
        }}
        self.assertEqual(transaction.translated_differences(PLAN, current), [
            "deployment.devices[0].container_gid",
            "deployment.environment[0].value",
            "deployment.work_storage",
        ])

    def test_values_are_never_shown(self):
        current = {**PLAN, "deployment": {**PLAN["deployment"],
                                          "environment": [{"name": "DB_PASSWORD", "value": "secret-two"}]}}
        text = " ".join(transaction.translated_differences(PLAN, current))
        self.assertNotIn("secret", text)

    def test_only_the_compared_keys_count(self):
        current = {**PLAN, "pending_stack_transaction": "/x/transaction.json", "observed": {"config": "x"}}
        self.assertEqual(transaction.translated_differences(PLAN, current), [])

    def test_a_list_of_another_length_is_one_difference(self):
        current = {**PLAN, "deployment": {**PLAN["deployment"], "devices": []}}
        self.assertEqual(transaction.translated_differences(PLAN, current), ["deployment.devices"])


if __name__ == "__main__":
    unittest.main()
