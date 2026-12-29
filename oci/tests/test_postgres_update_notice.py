"""The Monitor announces an update of a PostgreSQL image only when the update
would install something: after postgres:latest moved to the next major
version, it compares with the tag of the major version the data has, the one
the updater takes, and keeps that choice for the installed image."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote"), str(ROOT.parent / "AppImage/scripts")]

import lxc_apps  # noqa: E402
import oci_installation_state as state  # noqa: E402

INSTALLED = "sha256:" + "1" * 64
PG18 = "sha256:" + "2" * 64
PG19 = "sha256:" + "3" * 64


def image(digest, major, version):
    return {"manifest_digest": digest, "registry_digest": digest, "version": version, "created": "2026-12-01",
            "layers": [digest], "defaults": {"Env": [f"PG_MAJOR={major}"] if major else []}}


class Registry:
    def __init__(self, served):
        self.served, self.asked = served, []

    def resolve_candidate(self, reference, architecture, **_):
        self.asked.append(reference)
        key = reference.split("@", 1)[1] if "@" in reference else reference
        return dict(self.served[key])

    def resolve_candidate_metadata(self, reference, architecture, known):
        self.asked.append(reference)
        served = self.served[reference]
        return {key: served[key] for key in ("manifest_digest", "registry_digest", "version", "created")}


def versions(registry, known=None, installed_major=18):
    module = SimpleNamespace(resolve_candidate=registry.resolve_candidate,
                             resolve_candidate_metadata=registry.resolve_candidate_metadata,
                             same_major_reference=state.same_major_reference,
                             postgres_major=state.postgres_major,
                             postgres_major_reference=state.postgres_major_reference,
                             same_image=lambda candidate, installed: candidate["manifest_digest"] == installed.get("manifest_digest"))
    meta = {"image_reference": "postgres:latest", "installed_digest": INSTALLED, "architecture": "amd64",
            "installed_image": image(INSTALLED, installed_major, f"{installed_major}.6")}
    with patch.object(lxc_apps, "_oci_operation_running", return_value=False), \
            patch.object(lxc_apps, "_oci_instance_meta", return_value=meta), \
            patch.object(lxc_apps, "_oci_state_module", return_value=module):
        return lxc_apps._oci_image_versions(133, known=known)


class PostgresNotice(unittest.TestCase):
    def served(self, pg18=PG18):
        return {INSTALLED: image(INSTALLED, 18, "18.6"), "postgres:latest": image(PG19, 19, "19.0"),
                "postgres:18": image(pg18, 18, "18.7")}

    def test_a_new_release_of_the_same_major_is_announced(self):
        result = versions(Registry(self.served()))
        self.assertTrue(result["update_available"])
        self.assertEqual((result["latest_reference"], result["latest_version"]), ("postgres:18", "18.7"))

    def test_nothing_is_announced_when_the_major_of_the_data_has_nothing_new(self):
        result = versions(Registry(self.served(pg18=INSTALLED)))
        self.assertFalse(result["update_available"])
        self.assertEqual(result["latest_reference"], "postgres:18")

    def test_the_choice_is_kept_for_the_installed_image(self):
        first = versions(Registry(self.served()))
        known = {**first, "latest_reference": first["latest_reference"]}
        registry = Registry(self.served())
        again = versions(registry, known=known)
        self.assertNotIn("postgres:latest", registry.asked)
        self.assertEqual(again["latest_reference"], "postgres:18")

    def test_a_cache_from_before_is_checked_again_once(self):
        old = {"installed_digest": INSTALLED, "image_reference": "postgres:latest", "latest_digest": PG19,
               "latest_layers": [PG19], "installed_registry_digest": INSTALLED, "installed_version": "18.6"}
        result = versions(Registry(self.served()), known=old)
        self.assertEqual(result["latest_reference"], "postgres:18")

    def test_an_image_without_postgres_follows_its_reference(self):
        served = {INSTALLED: {**image(INSTALLED, 18, "1"), "defaults": {"Env": []}},
                  "postgres:latest": {**image(PG19, 19, "2"), "defaults": {"Env": []}}}
        module_meta = versions(Registry(served), installed_major=None)
        self.assertEqual(module_meta["latest_reference"], "postgres:latest")
        self.assertTrue(module_meta["update_available"])

    def test_a_major_move_whose_own_tag_does_not_answer_is_asked_again(self):
        served = self.served()
        del served["postgres:18"]
        result = versions(Registry(served))
        self.assertNotIn("update_available", result)
        self.assertEqual(result["error"], lxc_apps._OCI_REGISTRY_UNREACHABLE)
        self.assertTrue(result["registry_retry"])

    def test_a_major_move_without_a_tag_of_the_major_of_the_data_needs_a_migration(self):
        served = self.served()
        served["postgres:18"] = image(PG19, 19, "19.0")
        result = versions(Registry(served))
        self.assertFalse(result["update_available"])
        self.assertEqual(result["error"], lxc_apps._OCI_POSTGRES_MAJOR)
        self.assertNotIn("registry_retry", result)


if __name__ == "__main__":
    unittest.main()
