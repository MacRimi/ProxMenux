"""Images whose project publishes no rolling tag: updates follow their
releases as the oci-compose declares in lifecycle.version_tracking, one
release branch at a time when the application requires it. Without the
declaration, an image keeps following its tag."""

import contextlib
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_installation_state as state  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_stack_native as native  # noqa: E402
import oci_update_current as update  # noqa: E402
from proxmenux_oci import recommended, updates  # noqa: E402
import host_isolation  # noqa: E402

REPOSITORY = "ghcr.io/goauthentik/server"
TRACKING = {"repository": REPOSITORY, "pattern": r"^([0-9]+)\.([0-9]+)\.([0-9]+)$", "sequential": "branch"}
LATEST = {"repository": REPOSITORY, "pattern": r"^([0-9]+)\.([0-9]+)\.([0-9]+)$"}
# What the registry lists for Authentik: releases, candidates, variants,
# branch tags, a moving tag and signature artifacts.
PUBLISHED = ["2026.5.10", "2026.8.0", "2026.8.4", "2026.8.5", "2026.8.6", "2026.8.7", "2026.11.0",
             "2026.11.0-rc2", "2026.11.0-rc3-distroless", "2026.11.0-distroless", "2026.11", "2026.11-distroless",
             "2026.8", "stable", "latest-dev", "sha256-" + "a" * 64, "gh-1234"]


def template(reference, tracking=(TRACKING,)):
    result = {"id": "image-authentik", "container_contract": {"image": {
        "reference": reference, "repository": state.image_repository(reference), "tag": state.image_tag(reference)}}}
    if tracking is not None:
        result["lifecycle"] = {"version_tracking": [dict(entry) for entry in tracking]}
    return result


def stack_recipe(reference, tracking=(TRACKING,)):
    """The recipe of the Authentik stack: the server is its main container."""
    result = template(reference, tracking)
    result["compose_stack"] = {"services": [{"name": "postgresql", "image": "docker.io/library/postgres:16-alpine"},
                                            {"name": "worker", "image": reference},
                                            {"name": "server", "image": reference}]}
    return result


def member(reference, name, tracking=None):
    """The recipe a container of the stack records: its own, under its own id."""
    result = template(reference, tracking)
    result["id"] = f"image-{name}"
    return result


@contextlib.contextmanager
def empty_catalog():
    with tempfile.TemporaryDirectory() as directory:
        with patch.object(state, "active_catalog", return_value=Path(directory)):
            yield Path(directory)


def write_recipe(catalog, recipe, folder="curated"):
    (catalog / folder).mkdir(parents=True, exist_ok=True)
    (catalog / folder / "authentik.json").write_text(json.dumps(recipe))


class Releases(unittest.TestCase):
    def test_only_tags_that_match_the_pattern_whole_are_releases(self):
        for tag in ("2026.11.0-rc2", "2026.11.0-distroless", "2026.11", "stable", "latest", "v2026.8.5",
                    "sha256-" + "a" * 64, "2026.8.5 ", "2026.8.٥"):
            with self.subTest(tag=tag):
                self.assertIsNone(state.release(tag, TRACKING))
        self.assertEqual(state.release("2026.8.5", TRACKING), (2026, 8, 5))

    def test_components_compare_as_integers(self):
        self.assertGreater(state.release("2026.11.0", TRACKING), state.release("2026.8.7", TRACKING))
        self.assertGreater(state.release("10.0.0", TRACKING), state.release("9.12.3", TRACKING))
        self.assertEqual(state.next_release("9.5.1", ["9.5.2", "10.0.0", "9.10.0"], LATEST), "10.0.0")

    def test_the_same_branch_comes_first_then_only_the_next_branch(self):
        self.assertEqual(state.next_release("2026.8.5", PUBLISHED, TRACKING), "2026.8.7")
        self.assertEqual(state.next_release("2026.8.7", PUBLISHED, TRACKING), "2026.11.0")
        # Several branches behind: one at a time, never a jump.
        self.assertEqual(state.next_release("2026.5.10", PUBLISHED, TRACKING), "2026.8.7")
        self.assertEqual(state.next_release("2026.2.3", PUBLISHED, TRACKING), "2026.5.10")
        self.assertIsNone(state.next_release("2026.11.0", PUBLISHED, TRACKING))

    def test_without_sequential_the_newest_release_is_taken(self):
        self.assertEqual(state.next_release("2026.5.10", PUBLISHED, LATEST), "2026.11.0")

    def test_an_installed_tag_that_is_no_release_is_not_moved(self):
        self.assertIsNone(state.next_release("stable", PUBLISHED, TRACKING))
        self.assertIsNone(state.next_release("2026.8", PUBLISHED, TRACKING))

    def test_a_declaration_that_cannot_be_followed_is_ignored(self):
        for entry in ({"repository": REPOSITORY, "pattern": "(["},
                      {"repository": REPOSITORY, "pattern": r"^(\d+)$", "sequential": "branch"},
                      {"repository": REPOSITORY, "pattern": r"^\d+$"},
                      {"repository": REPOSITORY, "pattern": r"^(\d+)\.(\d+)$", "sequential": "major"},
                      {"pattern": r"^(\d+)\.(\d+)$"}, "pattern", None):
            with self.subTest(entry=entry):
                self.assertIsNone(state.tracking_entry(entry))
        self.assertEqual(state.tracking_entry(TRACKING), TRACKING)


class TrackingSource(unittest.TestCase):
    def test_the_record_declaration_comes_first(self):
        with empty_catalog():
            self.assertEqual(state.version_tracking(template(f"{REPOSITORY}:2026.8.5")), TRACKING)

    def test_an_older_installation_follows_the_catalog_declaration_of_its_recipe(self):
        with empty_catalog() as catalog:
            write_recipe(catalog, template(f"{REPOSITORY}:2026.11.0"))
            installed = template(f"{REPOSITORY}:2026.8.5", tracking=None)
            self.assertEqual(state.version_tracking(installed), TRACKING)
            # Another application that runs the same image is not this recipe.
            installed["id"] = "image-my-sso"
            self.assertIsNone(state.version_tracking(installed))
            self.assertIsNone(state.version_tracking(template("docker.io/library/postgres:16-alpine", tracking=None)))

    def test_the_members_of_a_stack_follow_the_declaration_of_the_stack_recipe(self):
        with empty_catalog() as catalog:
            write_recipe(catalog, stack_recipe(f"{REPOSITORY}:2026.11.0"))
            installed = stack_recipe(f"{REPOSITORY}:2026.8.5", tracking=None)
            worker = member(f"{REPOSITORY}:2026.8.5", "worker")
            self.assertEqual(state.version_tracking(worker, installed), TRACKING)
            self.assertIsNone(state.version_tracking(worker))
            self.assertIsNone(state.version_tracking(member("docker.io/library/postgres:16-alpine", "postgresql"),
                                                     installed))
            primary = {"vmid": 101, "template": member(f"{REPOSITORY}:2026.8.5", "server"),
                       "stack": {"template": installed}}
            secondary = {"vmid": 103, "template": worker, "stack_member": {"primary_vmid": 101}}
            self.assertIs(state.installed_recipe(primary), installed)
            self.assertIs(state.installed_recipe(secondary, primary), installed)
            self.assertEqual(state.installed_recipe(secondary), {})
            self.assertIsNone(state.version_tracking(worker, state.installed_recipe(secondary)))

    def test_an_authentik_stack_installed_before_the_declaration_follows_the_catalog(self):
        from proxmenux_oci import catalog_refresh
        installed = json.loads((ROOT / "catalog/curated/authentik.json").read_text(encoding="utf-8"))
        del installed["lifecycle"]["version_tracking"]
        worker = member(f"{REPOSITORY}:2026.8.5", "worker")
        with patch.object(catalog_refresh, "current_catalog", return_value=ROOT / "catalog"):
            self.assertEqual(state.version_tracking(worker, installed), TRACKING)

    def test_a_definition_the_user_wrote_keeps_its_tag(self):
        with empty_catalog() as catalog, patch.object(state, "list_tags", return_value=PUBLISHED) as listed:
            write_recipe(catalog, stack_recipe(f"{REPOSITORY}:2026.11.0"))
            # A Compose pasted under the same name, with the server alone.
            pasted = template(f"{REPOSITORY}:2026.2.3", tracking=None)
            pasted["compose_stack"] = {"services": [{"name": "server", "image": f"{REPOSITORY}:2026.2.3"}]}
            self.assertIsNone(state.update_reference(pasted))
            # The same stack pasted by hand under the same name.
            custom = stack_recipe(f"{REPOSITORY}:2026.2.3", tracking=None)
            custom["proxmox"] = {"custom_compose_stack": True, "custom_definition": True}
            worker = member(f"{REPOSITORY}:2026.2.3", "worker")
            self.assertIsNone(state.update_reference(worker, recipe=custom))
            self.assertEqual(state.update_references({101: member(f"{REPOSITORY}:2026.2.3", "server"), 103: worker},
                                                     recipe=custom), {})
        listed.assert_not_called()
        with empty_catalog() as catalog, patch.object(state, "list_tags", return_value=PUBLISHED) as listed:
            write_recipe(catalog, template(f"{REPOSITORY}:2026.11.0"))
            # A single image installed from a definition the user gave.
            given = template(f"{REPOSITORY}:2026.2.3", tracking=None)
            given["proxmox"] = {"custom_definition": True}
            self.assertIsNone(state.update_reference(given))
        listed.assert_not_called()

    def test_a_compose_an_image_or_a_docker_run_the_user_gives_is_marked_as_written_by_hand(self):
        from proxmenux_oci import custom
        single = f"name: authentik\nservices:\n  server:\n    image: {REPOSITORY}:2026.2.3\n"
        stack = single + "  redis:\n    image: docker.io/library/redis:7\n"
        for template_made in (custom.template_from_compose(single), custom.template_from_compose(stack)):
            with self.subTest(services=len(template_made["compose_stack"]["services"])):
                self.assertIs(template_made["proxmox"]["custom_definition"], True)
                with empty_catalog() as catalog:
                    write_recipe(catalog, stack_recipe(f"{REPOSITORY}:2026.11.0"))
                    worker = member(f"{REPOSITORY}:2026.2.3", "worker")
                    self.assertIsNone(state.version_tracking(worker, template_made))

    def test_only_the_catalog_the_menu_uses_declares(self):
        from proxmenux_oci import catalog_refresh
        with tempfile.TemporaryDirectory() as directory:
            active, other = Path(directory) / "active", Path(directory) / "other"
            write_recipe(other, template(f"{REPOSITORY}:2026.11.0"))
            active.mkdir()
            installed = template(f"{REPOSITORY}:2026.8.5", tracking=None)
            with patch.object(catalog_refresh, "current_catalog", return_value=active) as current:
                self.assertEqual(state.active_catalog(), active)
                self.assertIsNone(state.version_tracking(installed))
            current.assert_called_with(ROOT)
            with patch.object(catalog_refresh, "current_catalog", return_value=other):
                self.assertEqual(state.version_tracking(installed), TRACKING)

    def test_a_digest_pinned_image_follows_nothing(self):
        with empty_catalog():
            self.assertIsNone(state.version_tracking(template(f"{REPOSITORY}@sha256:" + "a" * 64)))

    def test_the_catalog_ships_valid_declarations_that_its_own_tags_satisfy(self):
        for path in sorted([*ROOT.glob("catalog/apps/*.json"), *ROOT.glob("catalog/curated/*.json")]):
            text = path.read_text(encoding="utf-8")
            if '"version_tracking"' not in text:
                continue
            recipe = json.loads(text)
            entries = recipe["lifecycle"]["version_tracking"]
            images = [recipe["container_contract"]["image"]["reference"],
                      *[service.get("image") for service in (recipe.get("compose_stack") or {}).get("services", [])]]
            for entry in entries:
                with self.subTest(recipe=path.name, repository=entry.get("repository")):
                    checked = state.tracking_entry(entry)
                    self.assertIsNotNone(checked)
                    tags = [state.image_tag(image) for image in images
                            if image and state.image_repository(image) == checked["repository"]]
                    self.assertTrue(tags)
                    self.assertTrue(all(state.release(tag, checked) for tag in tags))


class UpdateReference(unittest.TestCase):
    def test_the_next_release_is_read_from_the_registry_tags(self):
        with empty_catalog(), patch.object(state, "list_tags", return_value=PUBLISHED) as listed:
            self.assertEqual(state.update_reference(template(f"{REPOSITORY}:2026.8.5")), f"{REPOSITORY}:2026.8.7")
            self.assertEqual(state.update_reference(template(f"{REPOSITORY}:2026.8.7")), f"{REPOSITORY}:2026.11.0")
            self.assertIsNone(state.update_reference(template(f"{REPOSITORY}:2026.11.0")))
        listed.assert_called_with(REPOSITORY)

    def test_the_release_after_one_that_serves_the_installed_image(self):
        with empty_catalog(), patch.object(state, "list_tags", return_value=PUBLISHED) as listed:
            published = {}
            installed = template(f"{REPOSITORY}:2026.8.5")
            self.assertEqual(state.update_reference(installed, published, after=f"{REPOSITORY}:2026.8.7"),
                             f"{REPOSITORY}:2026.11.0")
            self.assertIsNone(state.update_reference(installed, published, after=f"{REPOSITORY}:2026.11.0"))
            with self.assertRaises(ValueError):
                state.update_reference(installed, published, after="ghcr.io/other/server:2026.8.7")
        listed.assert_called_once_with(REPOSITORY)

    def test_without_the_field_the_tag_is_followed_and_no_tags_are_listed(self):
        with empty_catalog(), patch.object(state, "list_tags") as listed:
            self.assertIsNone(state.update_reference(template("nginx:latest", tracking=None)))
            self.assertIsNone(state.update_reference(template(f"{REPOSITORY}:2026.8.5", tracking=None)))
            # A tracked image installed with a moving tag keeps following it.
            self.assertIsNone(state.update_reference(template(f"{REPOSITORY}:stable")))
        listed.assert_not_called()

    def test_registry_failures_are_reported_with_their_cause(self):
        refused = subprocess.CompletedProcess([], 1, b"", b"Error: unauthorized: authentication required")
        with patch.object(state.subprocess, "run", return_value=refused) as run:
            with self.assertRaisesRegex(RuntimeError, "refused access"):
                state.list_tags(REPOSITORY)
        self.assertEqual(run.call_args.args[0][:3], ("skopeo", "list-tags", "--retry-times"))
        self.assertEqual(run.call_args.args[0][-1], "docker://" + REPOSITORY)
        limited = subprocess.CompletedProcess([], 1, b"", b"toomanyrequests: rate limit")
        with patch.object(state.subprocess, "run", return_value=limited), empty_catalog():
            with self.assertRaisesRegex(RuntimeError, "limited the requests"):
                state.update_reference(template(f"{REPOSITORY}:2026.8.5"))
        broken = subprocess.CompletedProcess([], 0, b'{"Repository": "x"}', b"")
        with patch.object(state.subprocess, "run", return_value=broken):
            with self.assertRaises(RuntimeError):
                state.list_tags(REPOSITORY)
        listed = subprocess.CompletedProcess([], 0, json.dumps({"Tags": PUBLISHED}).encode(), b"")
        with patch.object(state.subprocess, "run", return_value=listed):
            self.assertEqual(state.list_tags(REPOSITORY), PUBLISHED)

    def test_a_recipe_moves_only_to_another_tag_of_its_repository(self):
        moved = state.with_image_reference(template(f"{REPOSITORY}:2026.8.5"), f"{REPOSITORY}:2026.8.7")
        self.assertEqual(moved["container_contract"]["image"]["reference"], f"{REPOSITORY}:2026.8.7")
        self.assertEqual(moved["container_contract"]["image"]["tag"], "2026.8.7")
        for reference in ("ghcr.io/other/server:2026.8.7", f"{REPOSITORY}@sha256:" + "a" * 64, REPOSITORY,
                          f"{REPOSITORY}:bad tag", None):
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                state.with_image_reference(template(f"{REPOSITORY}:2026.8.5"), reference)


# The recipe an Authentik stack was installed with before it declared the tracking.
INSTALLED_STACK = stack_recipe(f"{REPOSITORY}:2026.8.5", tracking=None)


class StackMembers(unittest.TestCase):
    def templates(self, server="2026.8.5", worker="2026.8.5"):
        return {101: member(f"{REPOSITORY}:{server}", "server", (TRACKING,)),
                102: member("docker.io/library/postgres:16-alpine", "postgresql"),
                103: member(f"{REPOSITORY}:{worker}", "worker")}

    def test_members_with_the_tracked_image_move_together_and_the_others_keep_their_tag(self):
        with empty_catalog() as catalog, patch.object(state, "list_tags", return_value=PUBLISHED) as listed:
            write_recipe(catalog, stack_recipe(f"{REPOSITORY}:2026.11.0"), "apps")
            self.assertEqual(state.update_references(self.templates(), recipe=INSTALLED_STACK),
                             {101: f"{REPOSITORY}:2026.8.7", 103: f"{REPOSITORY}:2026.8.7"})
        listed.assert_called_once_with(REPOSITORY)
        with empty_catalog() as catalog, patch.object(state, "list_tags", return_value=PUBLISHED):
            write_recipe(catalog, stack_recipe(f"{REPOSITORY}:2026.11.0"), "apps")
            # Without the recipe of the stack only the declared member is known to follow its versions.
            self.assertEqual(state.update_references(self.templates()), {101: f"{REPOSITORY}:2026.8.7"})

    def test_members_on_different_releases_move_from_the_oldest_and_never_back(self):
        with empty_catalog() as catalog, patch.object(state, "list_tags", return_value=PUBLISHED):
            write_recipe(catalog, stack_recipe(f"{REPOSITORY}:2026.11.0"), "apps")
            self.assertEqual(state.update_references(self.templates(server="2026.8.7", worker="2026.8.5"),
                                                     recipe=INSTALLED_STACK), {103: f"{REPOSITORY}:2026.8.7"})
            self.assertEqual(state.update_references(self.templates(server="2026.11.0", worker="2026.8.7"),
                                                     recipe=INSTALLED_STACK), {103: f"{REPOSITORY}:2026.11.0"})
            self.assertEqual(state.update_references(self.templates(server="2026.11.0", worker="2026.11.0"),
                                                     recipe=INSTALLED_STACK), {})


class Stop(Exception):
    pass


class SingleUpdate(unittest.TestCase):
    """The update of one application resolves, downloads and records the
    next release, and the transaction moves the tag of the record."""

    def run_update(self, target, same=()):
        """`same` are the releases that serve the installed image."""
        record = {"vmid": 120, "status": "installed", "installation_id": "id-120",
                  "template": template(f"{REPOSITORY}:2026.8.5"), "deployment": {},
                  "observed": {"image": {"manifest_digest": "sha256:" + "a" * 64}, "archive_path": "/old.tar"}}
        archive = Path("/var/lib/vz/template/cache/new.tar")

        def following(_template, _published=None, after=None):
            return target if after is None else {f"{REPOSITORY}:2026.8.7": f"{REPOSITORY}:2026.11.0"}.get(after)

        def resolve(*_args, **kwargs):
            if kwargs.get("reference") in same:
                return None, "sha256:" + "a" * 64
            return archive, "sha256:" + "b" * 64
        with patch.object(update.native_reads, "session", lambda **_: contextlib.nullcontext()), \
                patch.object(update.instances, "locked", lambda *_, **__: contextlib.nullcontext()), \
                patch.object(update.instances, "read", return_value=copy.deepcopy(record)), \
                patch.object(update.instances, "command", return_value=b"arch: amd64\n"), \
                patch.object(update, "adopt_proxmox_changes", side_effect=lambda r, c, v: (r, c)), \
                patch.object(update.transaction, "candidate_contract", side_effect=lambda r, *_: copy.deepcopy(r)), \
                patch.object(update.transaction, "external_changes", return_value={}), \
                patch.object(update.transaction, "preflight"), \
                patch.object(update.transaction, "warn_nearly_full"), \
                patch.object(update.layer_cache, "enabled", return_value=False), \
                patch.object(update, "update_reference", side_effect=following), \
                patch.object(update, "resolve_archive", side_effect=resolve) as resolved, \
                patch("oci_operation_notice.operation", lambda *_: contextlib.nullcontext()), \
                patch.object(update.transaction, "apply") as applied, \
                patch.object(update, "msg_info"), patch.object(update, "msg_ok") as done, \
                patch.object(update, "msg_info2") as said, patch.object(update.transaction, "log"):
            update.update(120)
        self.done = done
        return resolved, applied, said

    def test_the_next_release_is_resolved_and_given_to_the_transaction(self):
        resolved, applied, said = self.run_update(f"{REPOSITORY}:2026.8.7")
        self.assertEqual(resolved.call_args.kwargs["reference"], f"{REPOSITORY}:2026.8.7")
        self.assertEqual(applied.call_args.kwargs["reference"], f"{REPOSITORY}:2026.8.7")
        self.assertIn("2026.8.7", said.call_args.args[0])

    def test_a_release_that_serves_the_installed_image_is_passed_over_for_the_next_branch(self):
        resolved, applied, said = self.run_update(f"{REPOSITORY}:2026.8.7", same={f"{REPOSITORY}:2026.8.7"})
        self.assertEqual([call.kwargs["reference"] for call in resolved.call_args_list],
                         [f"{REPOSITORY}:2026.8.7", f"{REPOSITORY}:2026.11.0"])
        self.assertEqual(applied.call_args.kwargs["reference"], f"{REPOSITORY}:2026.11.0")
        self.assertIn("2026.11.0", said.call_args.args[0])

    def test_nothing_changes_when_every_newer_release_serves_the_installed_image(self):
        same = {f"{REPOSITORY}:2026.8.7", f"{REPOSITORY}:2026.11.0"}
        resolved, applied, _ = self.run_update(f"{REPOSITORY}:2026.8.7", same=same)
        self.assertEqual(resolved.call_count, 2)
        applied.assert_not_called()
        self.assertIn("already up to date", self.done.call_args.args[0])

    def test_an_image_that_follows_its_tag_is_updated_as_before(self):
        resolved, applied, _ = self.run_update(None)
        self.assertNotIn("reference", resolved.call_args.kwargs)
        self.assertNotIn("reference", applied.call_args.kwargs)

    def test_the_registry_is_asked_for_the_next_release(self):
        desired = {"template": template(f"{REPOSITORY}:2026.8.5"), "observed": {"image": {}}}
        lookups = []

        def query(args, error, capture=False):
            lookups.append(args[-2])
            return json.dumps({"manifest_digest": "sha256:" + "c" * 64, "defaults": {}})

        with patch.object(update, "run_quiet", side_effect=query), patch.object(update, "msg_info"), \
                patch.object(update, "msg_ok"), patch.object(update.transaction, "log"), \
                self.assertRaises(Stop):
            update.resolve_archive(desired, b"arch: amd64\n", {}, lambda: (_ for _ in ()).throw(Stop()),
                                   reference=f"{REPOSITORY}:2026.8.7")
        self.assertEqual(lookups, [f"{REPOSITORY}:2026.8.7"])

    def test_the_transaction_moves_the_tag_before_anything_changes(self):
        record = {"vmid": 120, "template": template(f"{REPOSITORY}:2026.8.5")}
        seen = []

        def stop(_vmid):
            raise Stop()

        with patch.object(transaction.instances, "read", return_value=copy.deepcopy(record)), \
                patch.object(transaction, "candidate_contract", side_effect=lambda r, *_: seen.append(r) or r), \
                patch.object(transaction, "drop_backup_snapshot", side_effect=stop), \
                patch.object(transaction, "msg_info"), self.assertRaises(Stop):
            transaction.apply(Path("/registry"), 120, Path("/new.tar"), "update", reference=f"{REPOSITORY}:2026.8.7")
        image = seen[0]["template"]["container_contract"]["image"]
        self.assertEqual((image["reference"], image["tag"]), (f"{REPOSITORY}:2026.8.7", "2026.8.7"))
        with patch.object(transaction.instances, "read", return_value=copy.deepcopy(record)), \
                patch.object(transaction, "candidate_contract", side_effect=lambda r, *_: r), \
                patch.object(transaction, "drop_backup_snapshot", side_effect=stop), \
                patch.object(transaction, "msg_info"), self.assertRaisesRegex(ValueError, "Unsupported operation"):
            transaction.apply(Path("/registry"), 120, Path("/new.tar"), "recreate",
                              reference=f"{REPOSITORY}:2026.8.7")


class StackUpdate(unittest.TestCase):
    """A stack decides the next release once: its server and worker move
    together to it in one transaction, and PostgreSQL is not touched."""

    def adapter(self):
        records = [{"vmid": vmid, "installation_id": f"id-{vmid}", "template": item,
                    "observed": {"image": {}, "archive_path": None}, "deployment": {"mounts": []}}
                   for vmid, item in StackMembers().templates().items()]
        records[0]["stack"] = {"template": copy.deepcopy(INSTALLED_STACK),
                               "deployment": {"services": [{"vmid": 101, "name": "server"},
                                                           {"vmid": 102, "name": "postgresql"},
                                                           {"vmid": 103, "name": "worker"}]}}
        return native.NativeAdapter(Path("/registry"), Path("/journal"),
                                    {"members": records, "primary_vmid": 101, "operation": "update"}), records

    def test_server_and_worker_resolve_the_same_release(self):
        adapter, records = self.adapter()
        asked = []

        def resolve(record, config, **kwargs):
            asked.append((record["vmid"], kwargs.get("reference")))
            if kwargs.get("reference"):
                # A new image: what follows is not this test.
                raise Stop()
            return None, "sha256:" + "d" * 64

        with empty_catalog() as catalog, patch.object(state, "list_tags", return_value=PUBLISHED) as listed, \
                patch.object(native.instances, "read", return_value={}), patch.object(native.instances, "write"), \
                patch.object(native.instances, "command", return_value=b"arch: amd64\n"), \
                patch.object(native, "resolve_archive", side_effect=resolve), \
                patch.object(native, "msg_info2") as said, patch.object(native.member_tx, "log"):
            write_recipe(catalog, stack_recipe(f"{REPOSITORY}:2026.11.0"), "apps")
            for record in records:
                with contextlib.suppress(Stop):
                    adapter.prepare(record, "update")
        self.assertEqual(asked, [(101, f"{REPOSITORY}:2026.8.7"), (102, None), (103, f"{REPOSITORY}:2026.8.7")])
        listed.assert_called_once_with(REPOSITORY)
        self.assertEqual(said.call_count, 2)

    def test_a_release_that_serves_the_installed_image_is_passed_over_by_each_member(self):
        adapter, records = self.adapter()
        asked = []

        def resolve(record, config, **kwargs):
            asked.append((record["vmid"], kwargs.get("reference")))
            return None, "sha256:" + "d" * 64

        with empty_catalog() as catalog, patch.object(state, "list_tags", return_value=PUBLISHED) as listed, \
                patch.object(native.instances, "read", return_value={}), patch.object(native.instances, "write"), \
                patch.object(native.instances, "command", return_value=b"arch: amd64\n"), \
                patch.object(native, "resolve_archive", side_effect=resolve), \
                patch.object(native, "msg_info2"), patch.object(native.member_tx, "log"):
            write_recipe(catalog, stack_recipe(f"{REPOSITORY}:2026.11.0"), "apps")
            prepared = [adapter.prepare(record, "update") for record in records]
        self.assertEqual(asked, [(101, f"{REPOSITORY}:2026.8.7"), (101, f"{REPOSITORY}:2026.11.0"), (102, None),
                                 (103, f"{REPOSITORY}:2026.8.7"), (103, f"{REPOSITORY}:2026.11.0")])
        self.assertTrue(all(item.get("unchanged") for item in prepared))
        self.assertEqual(adapter.releases, {101: f"{REPOSITORY}:2026.11.0", 103: f"{REPOSITORY}:2026.11.0"})
        listed.assert_called_once_with(REPOSITORY)

    def test_each_member_is_replaced_with_its_release(self):
        adapter, _ = self.adapter()
        state_file = {"backups": {"101": {}, "103": {}}}
        with patch.object(adapter, "validate"), patch.object(adapter, "state", return_value=state_file), \
                patch.object(native.member_tx, "apply") as applied:
            adapter.replace(101, {"archive": "/a.tar", "digest": "sha256:" + "e" * 64,
                                  "reference": f"{REPOSITORY}:2026.8.7"}, "tx")
            adapter.replace(103, {"archive": "/b.tar", "digest": "sha256:" + "e" * 64}, "tx")
        self.assertEqual(applied.call_args_list[0].kwargs["reference"], f"{REPOSITORY}:2026.8.7")
        self.assertNotIn("reference", applied.call_args_list[1].kwargs)


class MinimumAge(unittest.TestCase):
    """The minimum age of scheduled updates is checked on the release the
    update installs."""

    def setUp(self):
        host_isolation.isolate(self)

    def test_a_release_that_serves_the_installed_image_is_passed_over(self):
        from proxmenux_oci import management
        import oci_instances
        installed = {"manifest_digest": "sha256:" + "a" * 64}
        record = {"vmid": 120, "template": template(f"{REPOSITORY}:2026.8.5"), "observed": {"image": installed}}
        asked = []

        def resolve(reference, _arch):
            asked.append(reference)
            if reference.endswith(":2026.8.7"):
                return dict(installed)
            return {"manifest_digest": "sha256:" + "b" * 64, "created": "2999-01-01T00:00:00Z"}

        with empty_catalog(), patch.object(state, "list_tags", return_value=PUBLISHED), \
                patch.object(state, "resolve_candidate", side_effect=resolve), \
                patch.object(oci_instances, "read", return_value=record), \
                patch.object(oci_instances, "stack_primary", return_value=None), \
                patch.object(oci_instances, "command", return_value=b"arch: amd64\n"):
            self.assertTrue(management._image_too_recent(ROOT, 120, 7))
        self.assertEqual(asked, [f"{REPOSITORY}:2026.8.7", f"{REPOSITORY}:2026.11.0"])


class ModifyKeepsTheRelease(unittest.TestCase):
    def test_a_newer_recipe_keeps_the_installed_release(self):
        latest = template(f"{REPOSITORY}:2026.11.0")
        recommended.keep_release(template(f"{REPOSITORY}:2026.8.5", tracking=None), latest)
        self.assertEqual(latest["container_contract"]["image"]["reference"], f"{REPOSITORY}:2026.8.5")
        self.assertEqual(latest["container_contract"]["image"]["tag"], "2026.8.5")

    def test_a_recipe_that_follows_its_tag_is_left_alone(self):
        with empty_catalog():
            latest = template("nginx:1.29", tracking=None)
            recommended.keep_release(template("nginx:1.27", tracking=None), latest)
        self.assertEqual(latest["container_contract"]["image"]["reference"], "nginx:1.29")


class MenuShowsTheRelease(unittest.TestCase):
    def test_the_list_of_updates_names_the_release(self):
        self.assertEqual(updates._update_label({"vmid": 120, "title": "Authentik", "version": "2026.8.7"}),
                         "CT 120 · Authentik → 2026.8.7")
        self.assertEqual(updates._update_label({"vmid": 121, "title": "Nginx"}), "CT 121 · Nginx")


if __name__ == "__main__":
    unittest.main()
