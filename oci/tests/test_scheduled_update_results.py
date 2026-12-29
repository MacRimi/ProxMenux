"""A scheduled update says how it ended: an image already up to date, a busy
registry, a container that no longer matches its record, a failure with or
without a restore. The minimum age counts from when a scheduled run first saw
an image, and the update installs the image that was checked."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

from proxmenux_oci import management  # noqa: E402
import oci_installation_state as state  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_instances  # noqa: E402
import oci_stack_native as stack_native  # noqa: E402
import oci_update_current as update_current  # noqa: E402
import host_isolation  # noqa: E402

INSTALLED = {"manifest_digest": "sha256:" + "a" * 64, "layers": ["sha256:" + "1" * 64], "created": "2020-01-01T00:00:00Z"}


def digest(char):
    return "sha256:" + char * 64


def candidate(char, created=None, layers=None):
    """What the registry serves: the platform manifest and the tag's index."""
    value = {"manifest_digest": digest(char), "registry_digest": "sha256:f" + char * 63}
    if created is not None:
        value["created"] = created
    if layers is not None:
        value["layers"] = layers
    return value


class UnattendedResults(unittest.TestCase):
    """The exit code of `manage --unattended` for each way the update ends."""

    def setUp(self):
        host_isolation.isolate(self)
        self.row = {"vmid": 110, "reason": "matched", "stack": False, "pending": False, "stack_pending": False,
                    "status": "installed"}
        for target, name, value in [
            (management.os, "geteuid", 0), (management.shutil, "which", "/usr/sbin/pct"),
            (management, "recover_automatically", None), (management, "_interrupted_operation", False),
        ]:
            item = patch.object(target, name, return_value=value)
            item.start()
            self.addCleanup(item.stop)
        item = patch.object(management, "saved_inventory", return_value=[self.row])
        item.start()
        self.addCleanup(item.stop)

    def run_with(self, completed, outcome=None, **options):
        def manage(project, ui, row, action, lifecycle_args):
            if outcome:
                Path(os.environ["OCI_RESULT_FILE"]).write_text(outcome)
            if options.get("unmatched"):
                management._unmatched(ui)
            return completed
        with patch.object(management, "manage_instance", side_effect=manage), \
                contextlib.redirect_stdout(io.StringIO()):
            return management.direct_management(ROOT, 110, "update", unattended=True)

    def test_an_image_already_up_to_date_is_not_an_update(self):
        self.assertEqual(self.run_with(True, "up-to-date"), management.EXIT_UP_TO_DATE)
        self.assertEqual(self.run_with(True), management.EXIT_DONE)

    def test_a_busy_registry_is_not_a_failure(self):
        self.assertEqual(self.run_with(False, "busy"), management.EXIT_BUSY)

    def test_a_restore_is_reported_only_when_it_happened(self):
        self.assertEqual(self.run_with(False, "restored"), management.EXIT_RESTORED)
        self.assertEqual(self.run_with(False, "not-modified"), management.EXIT_FAILED)
        self.assertEqual(self.run_with(False), management.EXIT_FAILED)

    def test_a_failure_that_left_an_operation_to_recover_is_a_failure(self):
        with patch.object(management, "_interrupted_operation", side_effect=[False, True]):
            self.assertEqual(self.run_with(False), management.EXIT_FAILED_PENDING)
        with patch.object(management, "_interrupted_operation", return_value=True), \
                patch.object(management, "manage_instance") as manage, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(management.direct_management(ROOT, 110, "update", unattended=True),
                             management.EXIT_PENDING)
        manage.assert_not_called()

    def test_a_container_that_does_not_match_its_record_is_not_a_failure(self):
        self.assertEqual(self.run_with(False, unmatched=True), management.EXIT_NOT_MATCHED)

    def test_the_real_mismatch_path_marks_the_scheduled_run(self):
        ui = management.UnattendedUI()
        row = dict(self.row, reason="identity")
        with patch.object(management, "carry_records", return_value={110: "current"}), \
                patch.object(management, "check_selected", return_value=row), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(management.manage_instance(ROOT, ui, row, action="update"))
        self.assertTrue(ui.unmatched)

    def test_the_interactive_result_is_unchanged(self):
        with patch.object(management, "manage_instance", return_value=True), \
                patch("proxmenux_oci.ui.interactive_ui"):
            self.assertEqual(management.direct_management(ROOT, 110, "update"), management.EXIT_DONE)
        self.assertNotIn("OCI_RESULT_FILE", os.environ)

    def test_an_unreadable_registry_defers_the_run(self):
        with patch.object(management, "_image_too_recent", side_effect=RuntimeError("registry down")), \
                patch.object(management, "manage_instance") as manage, contextlib.redirect_stdout(io.StringIO()):
            result = management.direct_management(ROOT, 110, "update", unattended=True, min_image_age_days=3)
        self.assertEqual(result, management.EXIT_REGISTRY_UNREACHABLE)
        manage.assert_not_called()

    def test_an_image_the_update_cannot_use_is_a_failure_not_a_deferral(self):
        for error in (ValueError("A single matching image platform cannot be resolved"),
                      ValueError("The manifest does not match its digest"), KeyError("template")):
            with self.subTest(error=error), \
                    patch.object(management, "_image_too_recent", side_effect=error), \
                    patch.object(management, "manage_instance") as manage, contextlib.redirect_stdout(io.StringIO()):
                result = management.direct_management(ROOT, 110, "update", unattended=True, min_image_age_days=3)
            self.assertEqual(result, management.EXIT_FAILED)
            manage.assert_not_called()

    def test_a_tag_that_keeps_moving_is_named(self):
        with patch.object(management, "_image_too_recent", return_value="tag-changing"), \
                patch.object(management, "manage_instance") as manage, contextlib.redirect_stdout(io.StringIO()):
            result = management.direct_management(ROOT, 110, "update", unattended=True, min_image_age_days=3)
        self.assertEqual(result, management.EXIT_TAG_CHANGING)
        manage.assert_not_called()

    def test_the_checked_image_is_passed_to_the_update(self):
        def ready(project, vmid, days, pins):
            pins[110] = (digest("b"), None)
            return False
        with patch.object(management, "_image_too_recent", side_effect=ready), \
                patch.object(management, "manage_instance", return_value=True) as manage, \
                contextlib.redirect_stdout(io.StringIO()):
            management.direct_management(ROOT, 110, "update", ["--keep-backup", "local"], unattended=True,
                                         min_image_age_days=3)
        self.assertEqual(manage.call_args.args[4], ["--keep-backup", "local", "--pinned-digest", digest("b")])


class PinnedArguments(unittest.TestCase):
    def test_single_container_and_stack(self):
        pins = {110: (digest("b"), "repo/app:2.0"), 111: (digest("c"), None)}
        self.assertEqual(management._pinned_arguments({"vmid": 110, "stack": False}, pins),
                         ["--pinned-digest", digest("b"), "--pinned-release", "repo/app:2.0"])
        self.assertEqual(management._pinned_arguments({"vmid": 110, "stack": True}, pins),
                         ["--pinned", "110", digest("b"), "--pinned-release", "110", "repo/app:2.0",
                          "--pinned", "111", digest("c")])


class FirstSeenAge(unittest.TestCase):
    """The minimum age counts from the first scheduled run that saw an image."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "120").mkdir()
        self.record = {"vmid": 120, "installation_id": "install-1",
                       "template": {"container_contract": {"image": {"reference": "repo/app:latest"}}},
                       "observed": {"image": dict(INSTALLED)}}
        self.answer = None
        self.lookups, self.gone = [], set()
        for target, name, options in [
            (oci_instances, "ROOT", dict(new=self.root)),
            (oci_instances, "read", dict(side_effect=lambda root, vmid: self.record)),
            (oci_instances, "stack_primary", dict(return_value=None)),
            (oci_instances, "command", dict(return_value=b"arch: amd64\n")),
            (state, "update_references", dict(return_value={})),
            (state, "installed_recipe", dict(return_value=None)),
            (state, "resolve_candidate", dict(side_effect=self.resolve)),
        ]:
            item = patch.object(target, name, **options)
            item.start()
            self.addCleanup(item.stop)

    def resolve(self, reference, arch):
        self.lookups.append(reference)
        if "@" in reference and reference.split("@", 1)[1] in self.gone:
            raise RuntimeError("manifest unknown")
        return dict(self.answer)

    def store(self):
        return json.loads((self.root / "120" / management.RELEASE_DELAY_FILE).read_text())

    def seen(self, char, days_ago):
        when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)
        return {"first_seen": when.isoformat(), "registry_digest": candidate(char)["registry_digest"], "release": None}

    def save(self, seen, installed=INSTALLED["manifest_digest"], installation="install-1",
             reference="repo/app:latest", vmid=120):
        saved = {"installation_id": installation, "installed": installed, "seen": seen}
        if reference is not None:
            saved["reference"] = reference
        (self.root / str(vmid) / management.RELEASE_DELAY_FILE).write_text(json.dumps(saved))

    def check(self):
        pins = {}
        return management._image_too_recent(ROOT, 120, 7, pins), pins

    def test_a_new_image_waits_even_with_an_old_or_missing_build_date(self):
        for created in ("2001-01-01T00:00:00Z", None):
            with self.subTest(created=created):
                (self.root / "120" / management.RELEASE_DELAY_FILE).unlink(missing_ok=True)
                self.answer = candidate("b", created=created)
                self.assertIs(self.check()[0], True)
                self.assertIn(digest("b"), self.store()["seen"])

    def test_an_image_seen_long_enough_is_installed_by_digest(self):
        self.answer = candidate("b")
        self.save({digest("b"): self.seen("b", 8)})
        verdict, pins = self.check()
        self.assertFalse(verdict)
        self.assertEqual(pins, {120: (candidate("b")["registry_digest"], None)})

    def test_a_tag_that_moved_again_installs_the_image_that_reached_the_age(self):
        self.answer = candidate("c")
        self.save({digest("b"): self.seen("b", 9)})
        verdict, pins = self.check()
        self.assertFalse(verdict)
        self.assertEqual(pins, {120: (candidate("b")["registry_digest"], None)})
        self.assertEqual(set(self.store()["seen"]), {digest("b"), digest("c")})

    def test_an_image_the_registry_no_longer_serves_is_passed_over(self):
        self.answer = candidate("d")
        self.save({digest("b"): self.seen("b", 9), digest("c"): self.seen("c", 8)})
        self.gone = {candidate("c")["registry_digest"]}
        verdict, pins = self.check()
        self.assertFalse(verdict)
        self.assertEqual(pins, {120: (candidate("b")["registry_digest"], None)})
        self.assertEqual(self.lookups[1:], ["repo/app@" + candidate("c")["registry_digest"],
                                            "repo/app@" + candidate("b")["registry_digest"]])
        self.assertEqual(set(self.store()["seen"]), {digest("b"), digest("d")})
        self.gone.add(candidate("b")["registry_digest"])
        self.assertEqual(self.check(), (True, {}))
        self.assertEqual(set(self.store()["seen"]), {digest("d")})

    def test_a_tag_that_moves_faster_than_the_age_still_reaches_it(self):
        self.answer = candidate("e")
        waiting = {"sha256:%064x" % number: dict(self.seen("b", 6 - number / 10), registry_digest="sha256:%064x" % number)
                   for number in range(40)}
        self.save(dict(waiting, **{digest("b"): self.seen("b", 30)}))
        self.check()
        kept = self.store()["seen"]
        self.assertEqual(len(kept), 20)
        self.assertIn(digest("b"), kept)
        self.assertIn(digest("e"), kept)
        oldest = sorted(waiting, key=lambda key: waiting[key]["first_seen"])[:18]
        self.assertTrue(set(oldest) <= set(kept))

    def test_a_tag_that_moves_before_any_image_reaches_the_age_is_named(self):
        self.answer = candidate("c")
        self.save({digest("b"): self.seen("b", 3)})
        self.assertEqual(self.check(), ("tag-changing", {}))

    def test_images_seen_before_another_installation_never_count(self):
        self.answer = candidate("c")
        self.save({digest("b"): self.seen("b", 9)}, installed=digest("9"))
        self.assertIs(self.check()[0], True)
        self.save({digest("b"): self.seen("b", 9)}, installation="install-0")
        self.assertIs(self.check()[0], True)

    def test_an_older_file_without_a_reference_starts_the_wait_again(self):
        self.save({digest("b"): self.seen("b", 8)}, reference=None)
        self.answer = candidate("b")
        self.assertEqual(self.check(), (True, {}))
        self.assertEqual(self.store()["reference"], "repo/app:latest")
        first = self.store()
        self.assertEqual(self.check(), (True, {}))
        self.assertEqual(self.store(), first)

    def test_an_unreadable_history_or_a_broken_entry_cannot_authorize_an_update(self):
        path = self.root / "120" / management.RELEASE_DELAY_FILE
        self.answer = candidate("c")
        for broken in (None, [], "truncated"):
            with self.subTest(broken=broken):
                if broken == "truncated":
                    path.write_text('{"seen":')
                else:
                    self.save({digest("b"): self.seen("b", 9), digest("c"): broken})
                self.assertEqual(self.check(), (True, {}))
                self.assertEqual(set(self.store()["seen"]), {digest("c")})

    def test_returning_to_the_same_image_under_a_different_tag_starts_a_new_wait(self):
        self.answer = candidate("b")
        self.assertEqual(self.check(), (True, {}))
        old = self.store()
        old["seen"][digest("b")]["first_seen"] = self.seen("b", 8)["first_seen"]
        (self.root / "120" / management.RELEASE_DELAY_FILE).write_text(json.dumps(old))

        # Between scheduled runs, try a different image and return to the
        # original digest through another tag. Both are valid manual choices.
        ui = Mock()
        ui.review.return_value = True
        with patch.object(state, "catalog_version_tracking", return_value=None):
            for tag, image in (("testing", candidate("d")), ("stable", INSTALLED)):
                ui.ask.return_value = tag
                self.answer = image
                args = management._select_update_tag(ui, self.record, b"arch: amd64\n")
                self.assertEqual(args[-1], tag)
                state.with_image_reference(self.record["template"], state.manual_tag_reference(self.record, tag))
                self.record["observed"]["image"] = dict(image)

        self.answer = candidate("c")
        self.lookups.clear()
        self.assertEqual(self.check(), (True, {}))
        self.assertEqual(self.lookups, ["repo/app:stable"])
        self.assertEqual(set(self.store()["seen"]), {digest("c")})
        self.assertEqual(self.check(), (True, {}))
        self.save({digest("c"): self.seen("c", 8)}, reference="repo/app:stable")
        self.assertEqual(self.check(), (False, {120: (candidate("c")["registry_digest"], None)}))

    def test_only_the_stack_member_whose_reference_changed_restarts_its_wait(self):
        self.record["stack"] = {"members": [{"vmid": 120}, {"vmid": 121}]}
        member = dict(self.record, vmid=121, installation_id="install-2",
                      template={"container_contract": {"image": {"reference": "repo/db:stable"}}})
        del member["stack"]
        (self.root / "121").mkdir()
        oci_instances.read.side_effect = lambda root, vmid: self.record if vmid == 120 else member
        self.save({digest("b"): self.seen("b", 9)})
        self.save({digest("b"): self.seen("b", 9)}, installation="install-2", reference="repo/db:latest", vmid=121)
        self.answer = candidate("c")
        self.assertEqual(self.check(), (True, {120: (candidate("b")["registry_digest"], None)}))
        self.assertNotIn("repo/db@" + candidate("b")["registry_digest"], self.lookups)

    def test_a_new_followed_release_keeps_older_candidates_of_the_same_installed_tag(self):
        self.save({digest("b"): dict(self.seen("b", 9), release="repo/app:2")})
        state.update_references.return_value = {120: "repo/app:3"}
        self.answer = candidate("c")
        self.assertEqual(self.check(), (False, {120: (candidate("b")["registry_digest"], "repo/app:2")}))

    def test_the_same_image_in_the_docker_format_is_not_a_new_one(self):
        self.answer = candidate("d", created=INSTALLED["created"], layers=INSTALLED["layers"])
        verdict, pins = self.check()
        self.assertFalse(verdict)
        self.assertEqual(pins, {120: (candidate("d")["registry_digest"], None)})
        self.assertEqual(self.store()["seen"], {})


class PinnedUpdate(unittest.TestCase):
    """The update installs the image the scheduled run checked."""

    def run_update(self, pinned, archive=None):
        record = {"status": "installed", "observed": {"image": dict(INSTALLED),
                                                      "resolved_registry_digest": digest("e")}}
        resolve = patch.object(update_current, "resolve_archive", return_value=(archive, digest("b")))
        with contextlib.ExitStack() as stack, tempfile.TemporaryDirectory() as folder:
            result = Path(folder) / "result"
            stack.enter_context(patch.dict(os.environ, {"OCI_RESULT_FILE": str(result)}))
            stack.enter_context(patch.object(update_current.instances, "locked", return_value=contextlib.nullcontext()))
            stack.enter_context(patch.object(update_current.instances, "read", return_value=record))
            stack.enter_context(patch.object(update_current.instances, "command", return_value=b""))
            stack.enter_context(patch.object(update_current.transaction, "candidate_contract", return_value={}))
            stack.enter_context(patch.object(update_current.transaction, "external_changes", return_value={}))
            stack.enter_context(patch.object(update_current.transaction, "preflight"))
            stack.enter_context(patch.object(update_current.transaction, "warn_nearly_full"))
            stack.enter_context(patch.object(update_current, "adopt_proxmox_changes", side_effect=lambda r, c, v: (r, c)))
            stack.enter_context(patch.object(update_current, "next_version", side_effect=AssertionError("tag followed")))
            for name in ("msg_info", "msg_ok", "msg_info2"):
                stack.enter_context(patch.object(update_current, name))
            resolved = stack.enter_context(resolve)
            update_current.update(101, pinned=pinned)
            return resolved, result.read_text() if result.exists() else None

    def test_the_pinned_digest_is_what_the_registry_is_asked_for(self):
        resolved, outcome = self.run_update((digest("b"), "repo/app:2.0"))
        self.assertEqual(resolved.call_args.kwargs["required_digest"], digest("b"))
        self.assertEqual(resolved.call_args.kwargs["reference"], "repo/app:2.0")
        self.assertEqual(outcome, "up-to-date")

    def test_the_installed_image_needs_no_registry(self):
        resolved, outcome = self.run_update((digest("e"), None))
        resolved.assert_not_called()
        self.assertEqual(outcome, "up-to-date")


class LifecycleResults(unittest.TestCase):
    def outcome(self, journal_phase):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"OCI_RESULT_FILE": f"{folder}/r"}):
            with patch.object(transaction, "journal_phase", return_value=journal_phase):
                transaction.failure_result()
            path = Path(folder) / "r"
            return path.read_text() if path.exists() else None

    def test_a_failure_says_whether_the_container_was_restored(self):
        self.assertEqual(self.outcome(None), "not-modified")
        self.assertEqual(self.outcome("rolled-back"), "restored")
        self.assertIsNone(self.outcome("replacing"))

    def test_a_busy_registry_is_reported_by_the_update(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"OCI_RESULT_FILE": f"{folder}/r"}), \
                patch.object(sys, "argv", ["oci_update_current.py", "101"]), \
                patch.object(update_current.os, "geteuid", return_value=0), \
                patch.object(update_current, "update", side_effect=BlockingIOError()), \
                patch.object(update_current, "msg_error"):
            self.assertEqual(update_current.main(), 1)
            self.assertEqual((Path(folder) / "r").read_text(), "busy")

    def test_the_stack_pins_each_member(self):
        adapter = stack_native.NativeAdapter.__new__(stack_native.NativeAdapter)
        adapter._marked_pending = True
        adapter.pinned = {101: (digest("b"), None)}
        adapter.forced = set()
        record = {"vmid": 101, "observed": {"image": dict(INSTALLED), "archive_path": "/cache/a.tar"}}
        with patch.object(stack_native.instances, "command", return_value=b"arch: amd64\n"), \
                patch.object(adapter, "next_release", side_effect=AssertionError("tag followed"), create=True), \
                patch.object(stack_native, "resolve_archive", return_value=(None, digest("a"))) as resolved:
            prepared = adapter.prepare(record, "update")
        self.assertTrue(prepared["unchanged"])
        self.assertEqual(resolved.call_args.kwargs["required_digest"], digest("b"))
        self.assertEqual(resolved.call_args.kwargs["local_archives"], ())


if __name__ == "__main__":
    unittest.main()
