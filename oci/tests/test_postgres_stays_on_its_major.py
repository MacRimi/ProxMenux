"""postgres:latest moved from 18 to 19, and the data of one major version
does not start on another: an update of an image that follows a moving tag
stays on the tag of the major version its data has, instead of being refused
or failing at start."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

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


class Stop(Exception):
    pass


def published(major, digest):
    return {**image(major), "manifest_digest": "sha256:" + digest * 64}


class ResolveArchive(unittest.TestCase):
    """The update never gives the data another major version: when the tag of
    its own major version cannot be read, it stops before anything changes."""

    def resolve(self, reference, answers, current=image(18)):
        desired = {"template": {"container_contract": {"image": {"reference": reference}}},
                   "observed": {"image": current}}

        def query(args, error, capture=False):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return json.dumps(answer)

        def ready():
            raise Stop()

        with patch.object(update, "run_quiet", side_effect=query), \
                patch.object(update, "msg_info"), patch.object(update, "msg_info2"), patch.object(update, "msg_ok"), \
                patch.object(update.transaction, "log"):
            return update.resolve_archive(desired, b"arch: amd64\n", current, ready)

    def test_a_failed_lookup_of_the_same_major_tag_stops_the_update_until_it_answers(self):
        with self.assertRaisesRegex(ValueError, "could not be read; try again later: postgres:18"):
            self.resolve("postgres:latest", [published(19, "b"), RuntimeError("registry unreachable")])

    def test_a_same_major_tag_on_another_major_stops_the_update(self):
        with self.assertRaisesRegex(ValueError, "PostgreSQL major version"):
            self.resolve("postgres:latest", [published(19, "b"), published(19, "c")])

    def test_a_tag_that_names_its_version_cannot_move_the_data_either(self):
        with self.assertRaisesRegex(ValueError, "PostgreSQL major version"):
            self.resolve("pgvector/pgvector:0.8.0-pg18", [published(19, "b")])

    def test_the_same_major_tag_is_followed_when_it_answers(self):
        answers = [published(19, "b"), published(18, "c")]
        with self.assertRaises(Stop):
            self.resolve("postgres:latest", answers)
        self.assertEqual(answers, [])

    def test_an_image_without_postgres_is_not_concerned(self):
        with self.assertRaises(Stop):
            self.resolve("redis:latest", [{"defaults": {"Env": []}, "manifest_digest": "sha256:" + "d" * 64}],
                         current={"defaults": {"Env": []}})


if __name__ == "__main__":
    unittest.main()
