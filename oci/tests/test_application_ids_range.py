"""The application user: a value that is not a number says so, and a
privileged container takes any user LXC accepts, since no user map of 65536
IDs applies to it."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402
import oci_mount_idmap as idmap  # noqa: E402

PRIVILEGED = {"security": {"unprivileged": False}}


class ApplicationIdsRange(unittest.TestCase):
    def test_a_variable_that_is_not_a_number_says_so(self):
        for value in ("abc", "1000x", "-5"):
            with self.subTest(value=value), self.assertRaises(ValueError) as refused:
                idmap.application_ids({"environment": [{"name": "PUID", "value": value}]}, None, "arch: amd64\n")
            self.assertIn("not numeric", str(refused.exception))
            self.assertIn(f"PUID={value}", str(refused.exception))

    def test_a_number_outside_the_map_of_an_unprivileged_container_is_out_of_range(self):
        with self.assertRaises(ValueError) as refused:
            idmap.application_ids({"environment": [{"name": "PUID", "value": "70000"}]}, None, "arch: amd64\n")
        self.assertIn("outside the supported range", str(refused.exception))

    def test_a_privileged_container_takes_users_above_65535(self):
        deployment = dict(PRIVILEGED, custom_lxc=["lxc.init.uid: 70000", "lxc.init.gid: 70001"])
        self.assertEqual(idmap.application_ids(deployment, None, "arch: amd64\n"), (70000, 70001))
        deployment = dict(PRIVILEGED, environment=[{"name": "PUID", "value": "100000"},
                                                   {"name": "PGID", "value": "100001"}])
        self.assertEqual(idmap.application_ids(deployment, None, "arch: amd64\n"), (100000, 100001))
        self.assertEqual(idmap.application_ids(PRIVILEGED, None, "lxc.init.uid: 80000\nlxc.init.gid: 80000\n"),
                         (80000, 80000))

    def test_an_unprivileged_container_keeps_the_limit(self):
        for deployment in ({"custom_lxc": ["lxc.init.uid: 70000"]},
                           {"security": {"unprivileged": True}, "custom_lxc": ["lxc.init.gid: 65536"]}):
            with self.subTest(deployment=deployment), self.assertRaises(ValueError):
                idmap.application_ids(deployment, None, "arch: amd64\n")

    def test_the_check_before_an_update_follows_the_same_range(self):
        transaction.check_lxc_overrides(dict(PRIVILEGED, custom_lxc=["lxc.init.uid: 70000"]))
        with self.assertRaises(ValueError):
            transaction.check_lxc_overrides({"custom_lxc": ["lxc.init.uid: 70000"]})

    def test_the_previous_user_of_a_privileged_container_is_remembered(self):
        record = {"deployment": dict(PRIVILEGED), "observed": {"config": ""},
                  transaction.instances.ADOPTED_FROM_IDS: [70000, 70000]}
        self.assertEqual(transaction.previous_application_ids(record), [70000, 70000])


if __name__ == "__main__":
    unittest.main()
