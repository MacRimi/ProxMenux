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
    postgres_major_reference = staticmethod(oci_installation_state.postgres_major_reference)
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


class OciDetectorPreview(unittest.TestCase):
    def setUp(self):
        self.record = {"vmid": 120, "status": "installed", "observed": {"image": IMAGE},
                       "template": {"container_contract": {"image": {"reference": REFERENCE}}}}
        self.read = self.enterContext(patch.object(lxc_apps, "_read_oci_record", return_value=self.record))
        self.busy = self.enterContext(patch.object(lxc_apps, "_oci_operation_running", return_value=False))
        self.sidecar = self.enterContext(patch.object(lxc_apps, "_read_sidecar", return_value=None))
        self.enterContext(patch.object(lxc_apps, "_oci_catalog_icons", return_value={}))
        self.enterContext(patch.object(lxc_apps.time, "sleep"))
        for name in ("_write_sidecar", "_fire_update_notification", "_retry_oci_registry",
                     "_recheck_after_oci_operation", "_pct_exec", "fetch_latest_upstream_details", "compare"):
            forbidden = self.enterContext(patch.object(lxc_apps, name, side_effect=AssertionError(name)))
            self.addCleanup(forbidden.assert_not_called)

    def preview(self, engine, **fields):
        with patch.object(lxc_apps, "_oci_state_module", return_value=engine):
            ok, result = lxc_apps.test_config(120, {"name": "Example", "installed_via": "oci_image", **fields})
        self.assertTrue(ok, result)
        self.assertFalse(result["persisted"])
        self.assertTrue(result["upstream"]["configured"])
        self.assertEqual(result["upstream"]["type"], "oci_image")
        self.assertIsNone(result["installed"]["effective_regex"])
        return result

    def test_only_the_record_selects_the_registry_and_image(self):
        for registry in ("docker.io", "ghcr.io", "quay.io", "lscr.io", "registry.example:5000"):
            with self.subTest(registry=registry):
                repo = registry + "/owner/app"
                self.record["template"]["container_contract"]["image"]["reference"] = repo + ":stable"
                engine = Engine({"version": "2.0", "manifest_digest": PUBLISHED})
                result = self.preview(engine, repo="other/source", image_reference="untrusted.example/test")
                self.assertEqual(engine.asked, [repo + "@" + INSTALLED, repo + ":stable"])
                self.assertEqual(result["installed"]["version"], "1.2.3")
                self.assertEqual(result["upstream"]["version"], "2.0")
                self.assertIs(result["update_available"], True)

    def test_installed_registry_digest_and_platform_come_from_the_record(self):
        digest = "sha256:" + "ef" * 32
        self.record["observed"] = {"image": dict(IMAGE, architecture="arm64"), "resolved_registry_digest": digest}
        engine = Engine()
        with patch.object(engine, "resolve_candidate", wraps=engine.resolve_candidate) as resolve:
            result = self.preview(engine, architecture="amd64", upstream_type="http_json",
                                  upstream_url="https://untrusted.example/test", upstream_json_path="version")
        self.assertEqual([call.args for call in resolve.call_args_list],
                         [("ghcr.io/example/app@" + digest, "arm64"), (REFERENCE, "arm64")])
        self.assertIs(result["update_available"], False)

    def test_invalid_draft_stops_before_the_first_probe(self):
        ok, _ = lxc_apps.test_config(120, {"installed_via": "oci_image", "name": ""})
        self.assertFalse(ok)
        self.read.assert_not_called()

    def test_rebuild_and_equivalent_manifest_follow_the_native_comparison(self):
        rebuilt = self.preview(Engine({"version": "1.2.3", "manifest_digest": PUBLISHED}))
        self.assertTrue(rebuilt["update_available"])
        self.assertIn("a1a1a1a1", rebuilt["installed"]["version"])
        self.assertIn("b2b2b2b2", rebuilt["upstream"]["version"])
        same = self.preview(Engine({"manifest_digest": PUBLISHED, "created": BUILT, "layers": LAYERS}))
        self.assertIs(same["update_available"], False)
        self.assertEqual(same["upstream"]["version"], "2026-11-01 · b2b2b2b2")

    def test_failure_does_not_replace_the_installed_version_or_claim_no_update(self):
        for failure, message in ((TimeoutError("private detail"), "registry unreachable"),
                                 (ValueError("The registry refused access to the image."), "registry access refused")):
            result = self.preview(Engine(failure=failure))
            self.assertEqual(result["installed"]["version"], "1.2.3")
            self.assertIsNone(result["installed"]["error"])
            self.assertEqual(result["upstream"]["error"], message)
            self.assertIsNone(result["upstream"]["version"])
            self.assertIsNone(result["update_available"])
            self.assertNotIn("private detail", json.dumps(result))

    def test_missing_digest_is_not_a_successful_check(self):
        result = self.preview(Engine({"version": "2.0"}))
        self.assertEqual(result["upstream"]["error"], "missing image digest")
        self.assertIsNone(result["upstream"]["version"])
        self.assertIsNone(result["update_available"])

    def test_busy_or_unmatched_installation_does_not_contact_a_registry(self):
        engine = Engine()
        self.busy.return_value = True
        self.assertIn("operation", self.preview(engine)["upstream"]["error"])
        self.busy.return_value = False
        self.read.return_value = None
        self.assertIn("no OCI installation record", self.preview(engine)["installed"]["error"])
        self.assertEqual(engine.asked, [])

    def test_secondary_member_reads_only_its_installed_digest(self):
        self.record["stack_member"] = {"primary_vmid": 119}
        engine = Engine()
        result = self.preview(engine)
        self.assertEqual(engine.asked, ["ghcr.io/example/app@" + INSTALLED])
        self.assertIn("primary container", result["upstream"]["error"])
        self.assertIsNone(result["update_available"])

    def test_engine_failure_does_not_expose_exception_details(self):
        with patch.object(lxc_apps, "_oci_state_module", side_effect=ImportError("private detail")):
            ok, result = lxc_apps.test_config(120, {"name": "Example", "installed_via": "oci_image"})
        self.assertTrue(ok)
        self.assertEqual(result["upstream"]["error"], "OCI engine unavailable")
        self.assertNotIn("private detail", json.dumps(result))
        self.assertIsNone(result["update_available"])

    def test_replaced_record_discards_both_results(self):
        self.read.side_effect = [self.record, self.record, None]
        result = self.preview(Engine())
        self.assertIsNone(result["installed"]["version"])
        self.assertIsNone(result["upstream"]["version"])
        self.assertIsNone(result["update_available"])

    class Light(Engine):
        def resolve_candidate_metadata(self, reference, architecture, known):
            self.asked.append(("metadata", reference))
            if self.failure:
                raise self.failure
            return {"manifest_digest": known["manifest_digest"], "version": known["version"], "created": BUILT}

    def saved_check(self):
        state = versions(self.Light())
        self.sidecar.return_value = {"apps": [{"id": "image", "installed_via": "oci_image", "state": state}]}
        return json.loads(json.dumps(self.sidecar.return_value))

    def test_the_saved_check_is_reused_and_left_as_it_was(self):
        before = self.saved_check()
        engine = self.Light()
        result = self.preview(engine)
        # The installed digest is not asked again; the tag is still asked now.
        self.assertEqual(engine.asked, [("metadata", REFERENCE)])
        self.assertEqual(result["installed"]["version"], "1.2.3")
        self.assertIs(result["update_available"], False)
        self.assertEqual(self.sidecar.return_value, before)

    def test_a_registry_that_does_not_answer_now_hides_the_saved_answer(self):
        self.saved_check()
        result = self.preview(self.Light(failure=TimeoutError("private detail")))
        self.assertEqual(result["installed"]["version"], "1.2.3")
        self.assertEqual(result["upstream"]["error"], "registry unreachable")
        self.assertIsNone(result["upstream"]["version"])
        self.assertIsNone(result["update_available"])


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

    def test_a_retry_never_redirects_the_next_check_to_a_former_tag(self):
        old = versions(Engine(published={"manifest_digest": PUBLISHED}))
        self.assertTrue(old["update_available"])
        new = REFERENCE.replace(":latest", ":2")
        for cache in (old, {k: v for k, v in old.items() if k != "image_reference"}):
            with self.subTest(legacy="image_reference" not in cache):
                retry = versions(Engine(failure=TimeoutError()), known=cache, reference=new)
                self.assertTrue(retry["registry_retry"])
                self.assertIsNone(retry.get("update_available"))
                self.assertNotIn("latest_reference", retry)
                recovered = Engine()
                result = versions(recovered, known=retry, reference=new)
                self.assertEqual(recovered.asked, [new])
                self.assertFalse(result["update_available"])

    def test_a_previous_retry_cannot_pin_an_ordinary_image_to_a_different_tag(self):
        stale = versions(Engine(published={"manifest_digest": PUBLISHED}))
        new = REFERENCE.replace(":latest", ":2")
        stale.update(image_reference=new, registry_retry=True)
        recovered = Engine()
        result = versions(recovered, known=stale, reference=new)
        self.assertEqual(recovered.asked, [new])
        self.assertFalse(result["update_available"])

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

    def test_a_pinned_database_never_inherits_a_previous_moving_tag(self):
        pinned = "docker.io/library/postgres:16-alpine"
        known = versions(self.Database("16"), image=self.OLD, reference=pinned)
        known.update(latest_reference="docker.io/library/postgres:latest", registry_retry=True)
        recovered = self.Database("16")
        result = versions(recovered, known=known, image=self.OLD, reference=pinned)
        self.assertEqual(recovered.asked, [pinned])
        self.assertEqual(result["latest_reference"], pinned)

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
        with patch.object(lxc_apps, "_oci_image_versions", side_effect=lambda vmid, known=None, stack=None: members[vmid]), \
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

    def test_a_registry_retry_cannot_turn_a_dependency_update_into_a_main_update(self):
        current = {"update_available": False, "installed_digest": INSTALLED}
        changed = dict(current, update_available=True, latest_digest=PUBLISHED)
        for main_update in (False, True):
            with self.subTest(main_update=main_update):
                published = {"manifest_digest": PUBLISHED, "layers": ["new"]} if main_update else None
                first = self.check({121: changed, 122: current}, own=versions(Engine(published)))
                self.assertTrue(first["update_available"])
                self.assertIs(first["image_update_available"], main_update)
                # The dependency caught up. Only the main registry now times out.
                own = versions(Engine(failure=RuntimeError("unreachable")), known=first)
                retry = self.check({121: current, 122: current}, own=own)
                self.assertTrue(retry["registry_retry"])
                self.assertIs(retry["image_update_available"], main_update)
                self.assertIs(retry["update_available"], main_update)
                self.assertEqual(retry["changed_members"], [])

    def test_a_cached_member_answer_also_schedules_a_retry_until_it_recovers(self):
        current = versions(Engine())
        retry = versions(Engine(failure=RuntimeError("unreachable")), known=current)
        for changed in (False, True):
            with self.subTest(other_update=changed):
                result = self.check({121: retry, 122: dict(current, update_available=changed)})
                self.assertIs(result["update_available"], changed)
                self.assertTrue(result.get("registry_retry"))
        self.assertFalse(self.check({121: current, 122: current}).get("registry_retry"))

    def test_a_second_member_failure_does_not_hide_the_first_reason_or_a_pending_retry(self):
        denied = {"installed_digest": INSTALLED, "error": "registry access refused"}
        down = {"installed_digest": INSTALLED, "error": "registry unreachable", "registry_retry": True}
        result = self.check({121: denied, 122: down})
        self.assertTrue(result["registry_retry"])
        self.assertEqual(result["error"], denied["error"])
        self.assertEqual(result["failed_member"]["vmid"], 121)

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



class CheckedImagesStillInstalled(unittest.TestCase):
    """A saved check names the images it compared; an update from outside the
    Monitor, of the main image or of a dependency, makes it stale."""
    PRIMARY = {"vmid": 149, "stack": {"members": [{"vmid": 149}, {"vmid": 150}]},
               "observed": {"image": {"manifest_digest": INSTALLED}}}
    STATE = {"checked_at": "2026-12-21T10:00:00Z", "installed_digest": INSTALLED, "update_available": True,
             "members": {"150": {"installed_digest": INSTALLED}}}

    def current(self, member_digest, main_digest=INSTALLED):
        records = {149: {**self.PRIMARY, "observed": {"image": {"manifest_digest": main_digest}}},
                   150: {"vmid": 150, "observed": {"image": {"manifest_digest": member_digest}}}}
        with patch.object(lxc_apps, "_read_oci_record", side_effect=lambda vmid: records.get(int(vmid))):
            return lxc_apps._oci_state_current(149, self.STATE)

    def test_the_same_images_keep_the_check(self):
        self.assertTrue(self.current(INSTALLED))

    def test_an_updated_dependency_makes_it_stale(self):
        self.assertFalse(self.current(PUBLISHED))

    def test_an_updated_main_image_makes_it_stale(self):
        self.assertFalse(self.current(INSTALLED, main_digest=PUBLISHED))

    def test_different_tags_can_share_the_installed_image_but_have_different_updates(self):
        def template(tag):
            return {"container_contract": {"image": {"reference": tag}}}

        state = dict(self.STATE, image_reference=REFERENCE,
                     members={"150": {"installed_digest": INSTALLED, "image_reference": REFERENCE}})
        changed = REFERENCE.replace(":latest", ":2")
        for app, member, expected in ((REFERENCE, REFERENCE, True),
                                      (changed, REFERENCE, False), (REFERENCE, changed, False)):
            with self.subTest(app=app, member=member):
                record = dict(self.PRIMARY, template=template(app))
                dependency = {"template": template(member), "observed": record["observed"]}
                with patch.object(lxc_apps, "_read_oci_record", return_value=dependency):
                    self.assertIs(lxc_apps._oci_state_current(149, state, record), expected)

    def test_a_state_never_checked_is_left_alone(self):
        self.assertTrue(lxc_apps._oci_state_current(149, {"update_available": None}))

    def test_a_stale_result_is_not_reused_by_the_cache_and_is_not_shown(self):
        sidecar = {"vmid": 149, "apps": [{"id": "app", "installed_via": "oci_image", "state": dict(self.STATE)}]}
        records = {149: self.PRIMARY, 150: {"vmid": 150, "stack_member": {"primary_vmid": 149},
                                         "observed": {"image": {"manifest_digest": PUBLISHED}}}}
        with patch.object(lxc_apps, "_read_sidecar", return_value=sidecar), \
                patch.object(lxc_apps, "_read_oci_record", side_effect=lambda vmid: records.get(int(vmid))), \
                patch.object(lxc_apps, "_recheck_after_oci_operation") as recheck:
            shown = lxc_apps.load_sidecar(149)
        self.assertIsNone(shown["apps"][0]["state"]["update_available"])
        recheck.assert_called_once_with(149, "app")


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
            with patch.object(lxc_apps, "_APPS_DIR", directory), \
                    patch.object(lxc_apps, "_read_oci_record", return_value={"vmid": 120, "status": "installed"}), \
                    patch.dict(sys.modules, {"notification_manager": module}):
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
            # Only "Check now" forces it: the scheduled pass and a restart of
            # the Monitor do not ask every registry again.
            self.assertEqual(ast.unparse(keywords["force"]), "force_package_cache")
            self.assertEqual(ast.unparse(keywords["max_age"]), "sweep_max_age")
        # The age follows the interval chosen in Settings, a little below it.
        source = (SCRIPTS / "notification_events.py").read_text(encoding="utf-8")
        self.assertIn("sweep_max_age = lxc_update_schedule.interval_hours() * 3600 * 5 // 6", source)
        self.assertIn("sweep_max_age = lxc_apps.SWEEP_MAX_AGE_SEC", source)
        import lxc_update_schedule
        for hours in lxc_update_schedule.INTERVALS:
            self.assertLess(hours * 3600 * 5 // 6, hours * 3600)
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
