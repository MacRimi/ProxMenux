"""An OCI image that follows its versions, such as Authentik, is offered its
next release by the Monitor: the engine decides the release, the panel and
the notification name it, and the update installs it."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import lxc_apps
sys.path.insert(0, str(SCRIPTS.parents[1] / "oci" / "remote"))
import oci_installation_state

REFERENCE = "ghcr.io/goauthentik/server:2026.8.5"
NEXT = "ghcr.io/goauthentik/server:2026.8.7"
INSTALLED = "sha256:" + "a1" * 32
PUBLISHED = "sha256:" + "b2" * 32
TEMPLATE = {"container_contract": {"image": {"reference": REFERENCE}},
            "lifecycle": {"version_tracking": [{"repository": "ghcr.io/goauthentik/server",
                                                "pattern": r"^([0-9]+)\.([0-9]+)\.([0-9]+)$",
                                                "sequential": "branch"}]}}


class Engine:
    """The engine with a registry: the tags and digests of each release."""
    image_tag = staticmethod(oci_installation_state.image_tag)
    same_image = staticmethod(oci_installation_state.same_image)
    postgres_major = staticmethod(oci_installation_state.postgres_major)
    same_major_reference = staticmethod(oci_installation_state.same_major_reference)

    def __init__(self, released=NEXT, failure=None, same=(), following=None):
        self.released, self.failure, self.asked, self.known, self.recipes = released, failure, [], [], []
        # `same` are the releases that serve the installed image.
        self.same, self.following = same, following or {}

    def update_reference(self, template, after=None, recipe=None):
        self.recipes.append(recipe)
        if self.failure:
            raise self.failure
        return self.released if after is None else self.following.get(after)

    def resolve_candidate(self, reference, architecture):
        self.asked.append(reference)
        if reference.endswith(("@" + INSTALLED, ":2026.8.5")) or reference in self.same:
            return {"manifest_digest": INSTALLED, "version": "2026.8.5", "created": "2026-11-20T10:00:00Z"}
        return {"manifest_digest": PUBLISHED, "version": "2026.8.7", "created": "2026-12-04T10:00:00Z",
                "layers": ["sha256:" + "c3" * 32]}

    def resolve_candidate_metadata(self, reference, architecture, known=None):
        self.known.append(known)
        return self.resolve_candidate(reference, architecture)


class VersionTrackingTests(unittest.TestCase):
    def versions(self, engine, known=None, template=TEMPLATE, recipe=TEMPLATE):
        meta = {"image_reference": REFERENCE, "installed_digest": INSTALLED, "registry_digest": INSTALLED,
                "architecture": "amd64", "repository": None, "installed_image": {"manifest_digest": INSTALLED},
                "image_template": template, "image_recipe": recipe}
        with patch.object(lxc_apps, "_oci_operation_running", return_value=False), \
                patch.object(lxc_apps, "_oci_instance_meta", return_value=meta), \
                patch.object(lxc_apps, "_oci_state_module", return_value=engine), \
                patch.object(lxc_apps.time, "sleep"):
            return lxc_apps._oci_image_versions(130, known=known)

    def test_the_next_release_is_an_update_named_by_its_version(self):
        engine = Engine()
        result = self.versions(engine)
        self.assertEqual(engine.asked[-1], NEXT)
        self.assertTrue(result["update_available"])
        self.assertEqual((result["latest_tag"], result["latest_version"], result["latest_reference"]),
                         ("2026.8.7", "2026.8.7", NEXT))
        self.assertEqual(result["installed_version"], "2026.8.5")

    def test_a_release_that_serves_the_installed_image_is_passed_over_for_the_next_branch(self):
        branch = "ghcr.io/goauthentik/server:2026.11.0"
        engine = Engine(same={NEXT}, following={NEXT: branch})
        result = self.versions(engine)
        self.assertEqual(engine.asked[-2:], [NEXT, branch])
        self.assertTrue(result["update_available"])
        self.assertEqual((result["latest_tag"], result["latest_reference"], result["latest_digest"]),
                         ("2026.11.0", branch, PUBLISHED))
        # Without a release after it there is no update, and the release is named.
        engine = Engine(same={NEXT})
        result = self.versions(engine)
        self.assertFalse(result["update_available"])
        self.assertEqual(result["latest_tag"], "2026.8.7")

    def test_the_engine_is_told_the_recipe_the_installation_was_made_from(self):
        stack = {"id": "image-authentik", "compose_stack": {"services": [{}, {}, {}]}}
        engine = Engine(same={NEXT}, following={NEXT: "ghcr.io/goauthentik/server:2026.11.0"})
        self.versions(engine, recipe=stack)
        self.assertEqual(engine.recipes, [stack, stack])
        # A member whose stack cannot be read is told no recipe.
        engine = Engine()
        self.versions(engine, recipe=None)
        self.assertEqual(engine.recipes, [{}])

    def test_without_a_newer_release_the_installed_tag_is_followed(self):
        engine = Engine(released=None)
        result = self.versions(engine)
        self.assertEqual(engine.asked[-1], REFERENCE)
        self.assertFalse(result["update_available"])
        self.assertIsNone(result["latest_tag"])

    def test_the_tag_names_the_release_over_a_label_inherited_from_the_base_image(self):
        class Inherited(Engine):
            tracked_release = staticmethod(oci_installation_state.tracked_release)

            def resolve_candidate(self, reference, architecture):
                return {**super().resolve_candidate(reference, architecture), "version": "22.04"}

        result = self.versions(Inherited())
        self.assertEqual((result["installed_version"], result["latest_version"]), ("2026.8.5", "2026.8.7"))
        result = self.versions(Inherited(released=None))
        self.assertEqual((result["installed_version"], result["latest_version"]), ("2026.8.5", "2026.8.5"))
        # A tag that names no release keeps what the image states.
        moving = {**TEMPLATE, "container_contract": {"image": {"reference": "ghcr.io/goauthentik/server:latest"}}}
        self.assertIsNone(oci_installation_state.tracked_release(moving))
        self.assertEqual(oci_installation_state.tracked_release(TEMPLATE), "2026.8.5")

    def test_an_engine_without_version_tracking_follows_the_tag(self):
        class OlderEngine(Engine):
            update_reference = None

        engine = OlderEngine()
        result = self.versions(engine)
        self.assertEqual(engine.asked[-1], REFERENCE)
        self.assertFalse(result["update_available"])

    def test_the_release_is_asked_again_and_its_metadata_reused_on_the_next_check(self):
        first = self.versions(Engine())
        engine = Engine()
        again = self.versions(engine, known=first)
        self.assertEqual(engine.known[-1]["manifest_digest"], PUBLISHED)
        self.assertTrue(again["update_available"])
        # Once the tags show no newer release, the previous release is not followed.
        engine = Engine(released=None)
        self.versions(engine, known=first)
        self.assertEqual(engine.asked[-1], REFERENCE)

    def test_a_registry_that_does_not_answer_keeps_the_last_result(self):
        first = self.versions(Engine())
        retained = self.versions(Engine(failure=RuntimeError("The registry could not be reached.")), known=first)
        self.assertTrue(retained["registry_retry"])
        self.assertTrue(retained["update_available"])
        self.assertEqual(retained["latest_tag"], "2026.8.7")
        unknown = self.versions(Engine(failure=RuntimeError("The registry could not be reached.")))
        self.assertEqual(unknown["error"], "registry unreachable")
        self.assertTrue(unknown["registry_retry"])
        # A refusal is said as it is, and asking again does not change it.
        refused = self.versions(Engine(failure=RuntimeError("The registry refused access to the image.")), known=first)
        self.assertEqual(refused["error"], "registry access refused")
        self.assertFalse(refused.get("registry_retry"))

    def test_the_notification_names_the_release(self):
        result = self.versions(Engine())
        app = {"id": "authentik", "name": "Authentik", "installed_via": "oci_image", "state": result}
        payload = lxc_apps._app_update_notification_payload(130, app)
        self.assertTrue(payload["latest"].startswith("2026.8.7 · 2026-12-04"))
        self.assertTrue(payload["installed"].startswith("2026.8.5"))


if __name__ == "__main__":
    unittest.main()
