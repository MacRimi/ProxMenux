"""postgres:latest moved from 18 to 19, and the data of one major version
does not start on another: an update of an image that follows a moving tag
stays on the tag of the major version its data has, instead of being refused
or failing at start."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_update_current as update  # noqa: E402


def image(major):
    return {"defaults": {"Env": ["PATH=/usr/bin", f"PG_MAJOR={major}", f"PG_VERSION={major}.1"]}}


class SameMajorTag(unittest.TestCase):
    def test_latest_moved_to_the_next_major(self):
        self.assertEqual(update.same_major_reference("postgres:latest", image(18), image(19)), "postgres:18")
        self.assertEqual(update.same_major_reference("postgres", image(18), image(19)), "postgres:18")
        self.assertEqual(update.same_major_reference("docker.io/library/postgres:latest", image(17), image(19)),
                         "docker.io/library/postgres:17")

    def test_a_variant_tag_keeps_its_variant(self):
        self.assertEqual(update.same_major_reference("postgres:alpine", image(18), image(19)), "postgres:18-alpine")

    def test_nothing_changes_within_a_major_or_without_postgres(self):
        self.assertIsNone(update.same_major_reference("postgres:latest", image(18), image(18)))
        self.assertIsNone(update.same_major_reference("redis:latest", {"defaults": {"Env": []}}, {"defaults": {}}))

    def test_a_tag_that_names_its_version_or_a_digest_is_left_alone(self):
        self.assertIsNone(update.same_major_reference("postgres:18", image(18), image(19)))
        self.assertIsNone(update.same_major_reference("pgvector/pgvector:0.8.0-pg17", image(17), image(18)))
        self.assertIsNone(update.same_major_reference("postgres@sha256:" + "a" * 64, image(18), image(19)))

    def test_a_registry_with_a_port_keeps_it(self):
        self.assertEqual(update.same_major_reference("registry.lan:5000/postgres:latest", image(18), image(19)),
                         "registry.lan:5000/postgres:18")


if __name__ == "__main__":
    unittest.main()
