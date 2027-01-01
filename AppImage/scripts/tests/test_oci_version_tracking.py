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

    def test_a_saved_moving_tag_is_not_shown_as_a_version(self):
        engine = Engine()
        saved = {"installed_digest": INSTALLED, "installed_registry_digest": INSTALLED,
                 "image_created": "2026-11-20T10:00:00Z", "installed_version": "stable",
                 "latest_digest": PUBLISHED, "latest_version": "Latest"}
        result = self.versions(engine, known=saved)
        self.assertIsNone(result["installed_version"])
        self.assertEqual(result["latest_version"], "2026.8.7")
        self.assertNotIn("Latest", [(known or {}).get("version") for known in engine.known])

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


class StackReleaseTests(unittest.TestCase):
    """The monitor, the app test and Update must name the same release."""
    MAIN, WORKER = 130, 131
    OLD = "ghcr.io/goauthentik/server:2026.5.10"
    NEW = "ghcr.io/goauthentik/server:2026.11.0"
    DIGESTS = {OLD: "sha256:" + "11" * 32, REFERENCE: INSTALLED, NEXT: PUBLISHED, NEW: "sha256:" + "22" * 32}

    def setUp(self):
        self.sidecar = {"apps": [{"id": "test", "installed_via": "oci_image", "state": {}}]}
        self.records = {}
        self.tags = [oci_installation_state.image_tag(tag) for tag in self.DIGESTS]
        self.listed, self.asked = [], []
        self.failure = None

        def tags(repository):
            self.listed.append(repository)
            if self.failure == "tags":
                raise RuntimeError("The registry could not be reached.")
            return self.tags

        def resolve(module, reference, architecture, known=None):
            self.asked.append(reference)
            if self.failure == reference:
                raise RuntimeError("The registry could not be reached.")
            digest = reference.split("@")[-1] if "@" in reference else self.DIGESTS[reference]
            return {"manifest_digest": digest, "layers": [digest]}

        for item in (patch.object(lxc_apps, "_read_oci_record", side_effect=lambda n: self.records.get(n)),
                     patch.object(lxc_apps, "_oci_operation_running", return_value=False),
                     patch.object(lxc_apps, "_read_sidecar", return_value=self.sidecar),
                     patch.object(lxc_apps, "_write_sidecar"), patch.object(lxc_apps, "_retry_oci_registry"),
                     patch.object(lxc_apps, "_oci_catalog_icons", return_value={}),
                     patch.object(lxc_apps, "_oci_state_module", return_value=oci_installation_state),
                     patch.object(lxc_apps, "_oci_resolve", side_effect=resolve),
                     patch.object(oci_installation_state, "catalog_image_change", return_value=None),
                     patch.object(oci_installation_state, "list_tags", side_effect=tags)):
            item.start()
            self.addCleanup(item.stop)

    def install(self, main, worker):
        for vmid, name, reference in [(self.MAIN, "server", main), (self.WORKER, "worker", worker)]:
            template = {"container_contract": {"image": {"reference": reference}}, "lifecycle": TEMPLATE["lifecycle"]}
            self.records[vmid] = {"vmid": vmid, "status": "installed", "template": template,
                                  "stack_member": {"name": name, "primary_vmid": self.MAIN},
                                  "observed": {"image": {"manifest_digest": self.DIGESTS[reference]}}}
        self.records[self.MAIN]["stack"] = {"members": [{"vmid": n} for n in self.records], "template": TEMPLATE}

    def check(self):
        self.listed.clear()
        self.asked.clear()
        return lxc_apps.check_app(self.MAIN, "test", force=True, notify=False)["apps"][0]["state"]

    def test_only_the_older_worker_moves_then_both_take_the_next_branch(self):
        self.install(NEXT, self.OLD)
        for _ in range(2):
            result = self.check()
            self.assertFalse(result["image_update_available"])
            self.assertIsNone(result["latest_tag"])
            self.assertTrue(result["update_available"])
            self.assertEqual(result["changed_members"][0]["version"], "2026.8.7")
            self.assertEqual(self.listed, ["ghcr.io/goauthentik/server"])
            self.assertNotIn(self.NEW, self.asked)
        self.assertEqual(lxc_apps._test_oci_image(self.MAIN)[2:], ("2026.8.7", None, False))
        self.assertNotIn(self.NEW, self.asked)
        self.install(NEXT, NEXT)
        result = self.check()
        self.assertEqual(result["latest_reference"], self.NEW)
        self.assertEqual(result["members"][str(self.WORKER)]["latest_reference"], self.NEW)
        self.assertEqual(len(self.listed), 1)

    def test_newer_worker_stays_on_its_branch_and_is_not_announced(self):
        self.install(REFERENCE, NEXT)
        result = self.check()
        self.assertEqual(result["latest_reference"], NEXT)
        self.assertEqual(result["changed_members"], [])
        self.assertNotIn(self.NEW, self.asked)

    def test_an_older_worker_invalidates_the_previously_announced_branch_on_retry(self):
        self.install(NEXT, NEXT)
        self.assertEqual(self.check()["latest_reference"], self.NEW)
        self.install(NEXT, self.OLD)
        self.failure = "tags"
        failure = self.check()
        self.assertTrue(failure["registry_retry"])
        self.assertFalse(failure.get("update_available"))
        self.assertIsNone(failure.get("latest_reference"))
        self.failure = None
        self.assertFalse(self.check()["image_update_available"])

    def test_an_alias_uses_the_same_tag_list_for_both_following_releases(self):
        with patch.dict(self.DIGESTS, {NEXT: INSTALLED}):
            self.install(REFERENCE, REFERENCE)
            result = self.check()
        self.assertEqual(len(self.listed), 1)
        self.assertEqual(result["latest_reference"], self.NEW)
        self.assertEqual(result["members"][str(self.WORKER)]["latest_reference"], self.NEW)

    def test_a_retagged_worker_also_invalidates_the_plan_without_a_digest_change(self):
        self.install(NEXT, NEXT)
        self.check()
        self.install(NEXT, self.OLD)
        self.records[self.WORKER]["observed"]["image"]["manifest_digest"] = PUBLISHED
        self.failure = "tags"
        self.assertIsNone(self.check().get("latest_reference"))

    def test_registration_changed_while_checking_discard_then_retry(self):
        self.install(NEXT, REFERENCE)

        def moved(repository):
            self.install(NEXT, NEXT)
            return self.tags

        with patch.object(oci_installation_state, "list_tags", side_effect=moved):
            self.assertEqual(self.check(), {})
        self.assertEqual(self.check()["latest_reference"], self.NEW)

    def test_a_secondary_preview_does_not_list_tags_or_choose_a_release(self):
        self.install(NEXT, self.OLD)
        preview = lxc_apps._test_oci_image(self.WORKER)
        self.assertEqual(preview[0], "2026.5.10")
        self.assertIsNone(preview[2])
        self.assertEqual(self.listed, [])

    def test_incomplete_stack_identity_does_not_select_another_members_release(self):
        record = {"stack": {"members": [{"vmid": self.WORKER}]}}
        self.assertIsNone(lxc_apps._oci_stack_check(record, {}))
        self.assertEqual(self.listed, [])

    def test_tag_changes_at_the_registry_do_not_restore_a_different_target(self):
        self.install(REFERENCE, REFERENCE)
        self.assertEqual(self.check()["latest_reference"], NEXT)
        self.tags.remove("2026.8.7")
        self.failure = self.NEW
        result = self.check()
        self.assertTrue(result["registry_retry"])
        self.assertIsNone(result.get("latest_reference"))


if __name__ == "__main__":
    unittest.main()
