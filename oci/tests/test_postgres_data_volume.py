"""PostgreSQL keeps all its data in PGDATA. A recipe that mounts
/var/lib/postgresql/data below the /var/lib/postgresql a PostgreSQL 18 image
declares keeps that data on its volume, so the update accepts it; a volume
whose data would stay in the rootfs is still refused."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_installation_state as state  # noqa: E402
import oci_instance_transaction  # noqa: E402
import oci_stack_native  # noqa: E402
import oci_stack_replay  # noqa: E402
from proxmenux_oci.catalog import Catalog  # noqa: E402

DECLARED = {"/var/lib/postgresql"}
MOUNTED = ["/var/lib/postgresql/data"]
IMAGE_ENV = ["PATH=/usr/local/bin:/usr/bin", "PGDATA=/var/lib/postgresql/18/docker"]


def env(value):
    return [{"name": "POSTGRES_DB", "value": "bookorbit"}, {"name": "PGDATA", "value": value}]


class PostgresDataVolumeTests(unittest.TestCase):
    def test_pgdata_on_the_mount_below_the_declared_volume_is_covered(self):
        self.assertEqual(state.unmounted_image_volumes(DECLARED, MOUNTED, env("/var/lib/postgresql/data/pgdata"), IMAGE_ENV), [])

    def test_the_image_default_pgdata_outside_the_mount_is_refused(self):
        # Without the recipe's PGDATA, PostgreSQL 18 writes to 18/docker, in the rootfs.
        self.assertEqual(state.unmounted_image_volumes(DECLARED, MOUNTED, [], IMAGE_ENV), ["/var/lib/postgresql"])

    def test_without_pgdata_a_parent_volume_is_still_refused(self):
        self.assertEqual(state.unmounted_image_volumes({"/data"}, ["/data/db"], [], []), ["/data"])

    def test_a_pgdata_that_leaves_the_mount_is_refused(self):
        for value in ("/var/lib/postgresql/data/../other", "relative/data", ""):
            with self.subTest(value=value):
                self.assertEqual(state.unmounted_image_volumes(DECLARED, MOUNTED, env(value), IMAGE_ENV),
                                 ["/var/lib/postgresql"])

    def test_volumes_inside_a_mount_are_covered_as_before(self):
        self.assertEqual(state.unmounted_image_volumes({"/var/lib/postgresql", "/config/cache"},
                                                       ["/var/lib/postgresql", "/config"]), [])
        self.assertEqual(state.unmounted_image_volumes({"/var/lib/postgresqlx"}, ["/var/lib/postgresql"]),
                         ["/var/lib/postgresqlx"])

    def test_every_update_path_uses_the_same_rule(self):
        for module in (oci_instance_transaction, oci_stack_native, oci_stack_replay):
            with self.subTest(module=module.__name__):
                self.assertIs(module.unmounted_image_volumes, state.unmounted_image_volumes)

    def test_bookorbit_keeps_its_database_on_the_volume(self):
        template = Catalog(ROOT).compose("bookorbit")
        database = next(s for s in template["compose_stack"]["services"] if s["name"] == "postgres")
        compose = database["compose"]
        targets = [volume.split(":", 1)[1] for volume in compose["volumes"]]
        environment = [{"name": k, "value": v} for k, v in compose["environment"].items()]
        self.assertEqual(state.unmounted_image_volumes(DECLARED, targets, environment, IMAGE_ENV), [])


if __name__ == "__main__":
    unittest.main()
