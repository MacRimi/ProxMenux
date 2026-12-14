"""How the Monitor decides whether an OCI application has an update: an
installed image the registry no longer serves, what a registry refusal means,
the members of a stack, the PostgreSQL major version of a new image, the image
the catalog installs now and the daily summary."""
import ast
import json
import sys
import tempfile
import types
from pathlib import Path
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import lxc_apps
sys.path.insert(0, str(SCRIPTS.parents[1] / "oci" / "remote"))
import oci_installation_state

REFERENCE = "ghcr.io/example/app:latest"
INSTALLED = "sha256:" + "a1" * 32
PUBLISHED = "sha256:" + "b2" * 32
LAYERS = ["sha256:" + "c3" * 32]
BUILT = "2026-11-01T00:00:00Z"
IMAGE = {"manifest_digest": INSTALLED, "layers": LAYERS, "created": BUILT, "architecture": "amd64",
         "defaults": {"Env": ["APP_VERSION=1.2.3"]}}


class Engine:
    """The engine reading a registry, with the causes its messages carry."""
    image_tag = staticmethod(oci_installation_state.image_tag)
    same_image = staticmethod(oci_installation_state.same_image)
    postgres_major = staticmethod(oci_installation_state.postgres_major)
    same_major_reference = staticmethod(oci_installation_state.same_major_reference)
    version_from_environment = staticmethod(oci_installation_state.version_from_environment)

    def __init__(self, published=None, installed_gone=False, failure=None, catalog=None):
        self.published = published or {"manifest_digest": INSTALLED, "layers": LAYERS, "created": BUILT}
        self.installed_gone, self.failure, self.catalog, self.asked = installed_gone, failure, catalog, []

    @staticmethod
    def translate(text):
        return "translated: " + text

    def resolve_candidate(self, reference, architecture):
        self.asked.append(reference)
        if "@" in reference:
            if self.installed_gone:
                raise RuntimeError(self.translate("The image or its tag does not exist in the registry."))
            return {"manifest_digest": INSTALLED, "version": "1.2.3", "created": BUILT}
        if self.failure:
            raise self.failure
        return dict(self.published)

    def catalog_image_change(self, template, recipe):
        return self.catalog


def versions(engine, known=None, image=IMAGE, reference=REFERENCE, vmid=120):
    meta = {"image_reference": reference, "installed_digest": INSTALLED, "registry_digest": INSTALLED,
            "architecture": "amd64", "repository": None, "installed_image": image,
            "image_template": {"id": "image-app"}, "image_recipe": {"id": "image-app"}}
    with patch.object(lxc_apps, "_oci_operation_running", return_value=False), \
            patch.object(lxc_apps, "_oci_instance_meta", return_value=meta), \
            patch.object(lxc_apps, "_oci_state_module", return_value=engine), \
            patch.object(lxc_apps.time, "sleep"):
        return lxc_apps._oci_image_versions(vmid, known=known)


class InstalledImageNoLongerServed(unittest.TestCase):
    def test_the_record_describes_the_installed_image(self):
        result = versions(Engine(installed_gone=True))
        self.assertNotIn("error", result)
        self.assertFalse(result["update_available"])
        self.assertEqual((result["installed_version"], result["image_created"]), ("1.2.3", BUILT))

    def test_a_new_image_is_still_found(self):
        newer = {"manifest_digest": PUBLISHED, "layers": ["sha256:" + "d4" * 32], "created": "2026-12-01T00:00:00Z"}
        result = versions(Engine(published=newer, installed_gone=True))
        self.assertTrue(result["update_available"])
        self.assertEqual(result["latest_digest"], PUBLISHED)

    def test_without_a_comparable_record_the_cause_is_said(self):
        result = versions(Engine(installed_gone=True), image={"manifest_digest": INSTALLED})
        self.assertEqual(result["error"], "image tag not found")
        self.assertFalse(result.get("registry_retry"))


class RegistryAnswers(unittest.TestCase):
    def test_each_lasting_cause_has_its_own_state_and_is_not_asked_again(self):
        for cause, error in (("The registry refused access to the image.", "registry access refused"),
                             ("The image or its tag does not exist in the registry.", "image tag not found"),
                             ("A single matching image platform cannot be resolved", "image platform unsupported")):
            with self.subTest(cause=cause):
                result = versions(Engine(failure=RuntimeError(Engine.translate(cause))))
                self.assertEqual(result["error"], error)
                self.assertFalse(result.get("registry_retry"))
                # A platform the image does not publish is a ValueError of the engine.
                result = versions(Engine(failure=ValueError(cause)))
                self.assertEqual(result["error"], error)

    def test_a_passing_failure_is_asked_again(self):
        for error in (RuntimeError(Engine.translate("The registry could not be reached. Check the connection and try again.")),
                      RuntimeError("skopeo failed with exit code 1")):
            result = versions(Engine(failure=error))
            self.assertEqual(result["error"], "registry unreachable")
            self.assertTrue(result["registry_retry"])

    def test_a_lasting_cause_replaces_the_previous_answer(self):
        first = versions(Engine())
        result = versions(Engine(failure=RuntimeError("The registry refused access to the image.")), known=first)
        self.assertEqual(result["error"], "registry access refused")
        self.assertIsNone(result.get("update_available"))


class PostgresMajor(unittest.TestCase):
    OLD = dict(IMAGE, defaults={"Env": ["PG_MAJOR=16"]})

    class Database(Engine):
        def __init__(self, major):
            super().__init__()
            self.major = major

        def resolve_candidate(self, reference, architecture):
            self.asked.append(reference)
            if reference.endswith(":16"):
                return {"manifest_digest": INSTALLED, "layers": LAYERS, "created": BUILT,
                        "defaults": {"Env": ["PG_MAJOR=16"]}}
            digest = INSTALLED if self.major == "16" else PUBLISHED
            return {"manifest_digest": digest, "layers": LAYERS if self.major == "16" else ["sha256:" + "e5" * 32],
                    "created": BUILT, "defaults": {"Env": [f"PG_MAJOR={self.major}"]}}

        def resolve_candidate_metadata(self, reference, architecture, known):
            self.asked.append(("metadata", reference))
            return {"manifest_digest": known["manifest_digest"], "version": None, "created": BUILT}

    def test_a_later_move_of_the_tag_to_another_major_is_found(self):
        reference = "docker.io/library/postgres:latest"
        first = versions(self.Database("16"), image=self.OLD, reference=reference)
        self.assertFalse(first["update_available"])
        self.assertEqual(first["latest_reference"], reference)
        engine = self.Database("17")
        later = versions(engine, known=first, image=self.OLD, reference=reference)
        # The tag of the major version of the data is followed instead.
        self.assertEqual(later["latest_reference"], "docker.io/library/postgres:16")
        self.assertFalse(later["update_available"])
        self.assertNotIn(("metadata", reference), engine.asked)
        # Once kept, the tag of the data's major version is reused.
        engine = self.Database("17")
        again = versions(engine, known=later, image=self.OLD, reference=reference)
        self.assertEqual(again["latest_reference"], "docker.io/library/postgres:16")
        self.assertEqual(engine.asked, [("metadata", "docker.io/library/postgres:16")])

    def test_another_image_keeps_the_light_lookup(self):
        class Light(Engine):
            def resolve_candidate_metadata(self, reference, architecture, known):
                self.asked.append(("metadata", reference))
                return {"manifest_digest": known["manifest_digest"], "version": None, "created": BUILT}

        first = versions(Light())
        engine = Light()
        versions(engine, known=first)
        self.assertEqual(engine.asked, [("metadata", REFERENCE)])


class CatalogImage(unittest.TestCase):
    def test_the_image_the_catalog_installs_now_is_reported(self):
        moved = "ghcr.io/example/app-next:latest"
        self.assertEqual(versions(Engine(catalog=moved))["catalog_reference"], moved)
        self.assertIsNone(versions(Engine())["catalog_reference"])


class StackMembers(unittest.TestCase):
    PRIMARY = {"vmid": 120, "stack": {"members": [{"vmid": 120}, {"vmid": 121}, {"vmid": 122}]}}

    def check(self, members, own=None):
        own = own or {"update_available": False, "latest_digest": INSTALLED, "installed_digest": INSTALLED}
        metas = {121: {"role": "database"}, 122: {"role": "cache"}}
        with patch.object(lxc_apps, "_oci_image_versions", side_effect=lambda vmid, known=None: members[vmid]), \
                patch.object(lxc_apps, "_oci_instance_meta", side_effect=lambda vmid: metas.get(vmid)):
            return lxc_apps._oci_with_members(120, self.PRIMARY, own, {})

    def test_a_member_with_a_new_image_is_an_update_of_the_stack(self):
        result = self.check({121: {"update_available": True, "latest_digest": PUBLISHED, "latest_version": "17.1",
                                   "latest_image_created": BUILT, "installed_digest": INSTALLED},
                             122: {"update_available": False, "installed_digest": INSTALLED}})
        self.assertTrue(result["update_available"])
        self.assertFalse(result["image_update_available"])
        self.assertEqual([member["name"] for member in result["changed_members"]], ["database"])
        self.assertEqual(set(result["members"]), {"121", "122"})
        app = {"id": "app", "name": "App", "installed_via": "oci_image",
               "state": {**result, "installed_version": "1.2.3", "latest_version": None,
                         "image_created": BUILT, "installed_digest": INSTALLED}}
        payload = lxc_apps._app_update_notification_payload(120, app)
        self.assertIn("database: 17.1", payload["latest"])

    def test_a_member_that_cannot_be_checked_keeps_the_stack_from_being_up_to_date(self):
        result = self.check({121: {"error": "registry unreachable", "registry_retry": True,
                                   "installed_digest": INSTALLED},
                             122: {"update_available": False, "installed_digest": INSTALLED}})
        self.assertEqual(result["error"], "registry unreachable")
        self.assertTrue(result["registry_retry"])
        self.assertIsNone(result["update_available"])
        # The error is the member's, not the main image's.
        self.assertEqual(result["failed_member"], {"vmid": 121, "name": "database"})

    def test_a_main_image_that_cannot_be_checked_names_no_member(self):
        own = {"error": "registry access refused", "installed_digest": INSTALLED}
        self.assertNotIn("failed_member", self.check({121: {"update_available": False}}, own=own))

    def test_a_member_without_a_record_here_is_left_to_the_stack(self):
        result = self.check({121: {"error": "no OCI installation record for this container"},
                             122: {"update_available": False, "installed_digest": INSTALLED}})
        self.assertNotIn("error", result)
        self.assertEqual(set(result["members"]), {"122"})

    def test_a_busy_member_waits_for_its_operation(self):
        self.assertEqual(self.check({121: {"busy": True}, 122: {}}), {"busy": True})

    def test_a_single_container_is_unchanged(self):
        own = {"update_available": False}
        self.assertIs(lxc_apps._oci_with_members(120, {"vmid": 120}, own, {}), own)


class DailySummary(unittest.TestCase):
    def test_an_oci_image_without_a_version_is_announced(self):
        calls = []
        module = types.SimpleNamespace(notification_manager=types.SimpleNamespace(
            emit_event=lambda **kwargs: calls.append(kwargs)))
        app = {"id": "app", "name": "App", "installed_via": "oci_image",
               "state": {"update_available": True, "installed_version": None, "latest_version": None,
                         "installed_digest": INSTALLED, "latest_digest": PUBLISHED,
                         "image_created": BUILT, "latest_image_created": "2026-12-01T00:00:00Z"}}
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "120.json").write_text(json.dumps({"vmid": 120, "apps": [app]}), encoding="utf-8")
            with patch.object(lxc_apps, "_APPS_DIR", directory), patch.dict(sys.modules, {"notification_manager": module}):
                self.assertEqual(lxc_apps.emit_all_pending_updates(), 1)
        self.assertEqual(len(calls), 1)
        self.assertIn(PUBLISHED.split(":", 1)[1][:8], calls[0]["data"]["latest"])

    def test_the_daily_sweep_checks_every_result_older_than_a_cycle(self):
        tree = ast.parse((SCRIPTS / "notification_events.py").read_text(encoding="utf-8"))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == "refresh_all_apps"]
        self.assertTrue(calls)
        for call in calls:
            keywords = {keyword.arg: keyword.value for keyword in call.keywords}
            # Not forced: a restart of the Monitor does not ask every registry again.
            self.assertTrue(isinstance(keywords.get("force"), ast.Constant) and keywords["force"].value is False)
            self.assertEqual(ast.unparse(keywords["max_age"]), "lxc_apps.SWEEP_MAX_AGE_SEC")
        interval = next(node.value.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                        and any(getattr(target, "id", None) == "UPDATE_CHECK_INTERVAL" for target in node.targets))
        self.assertLess(lxc_apps.SWEEP_MAX_AGE_SEC, interval)

    def test_a_result_younger_than_the_sweep_age_is_kept(self):
        import datetime
        for hours, asked in ((2, False), (22, True)):
            with self.subTest(hours=hours):
                checked = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
                app = {"id": "app", "installed_via": "dpkg", "repo": "example/app",
                       "state": {"checked_at": checked, "installed_version": "1.0", "latest_version": "1.0"}}
                with tempfile.TemporaryDirectory() as directory:
                    Path(directory, "120.json").write_text(json.dumps({"vmid": 120, "apps": [app]}), encoding="utf-8")
                    with patch.object(lxc_apps, "_APPS_DIR", directory), \
                            patch.object(lxc_apps, "_detect_with_alt_healing", return_value=("1.0", None, False)), \
                            patch.object(lxc_apps, "fetch_latest_upstream_details",
                                         return_value=("1.0", None, None)) as fetched:
                        lxc_apps.refresh_all_apps(force=False, notify=False, max_age=lxc_apps.SWEEP_MAX_AGE_SEC)
                self.assertEqual(fetched.called, asked)


if __name__ == "__main__":
    unittest.main()
