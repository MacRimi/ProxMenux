"""Snapshots in Proxmox never block an update or a Modify. Proxmox does not
move a disk a snapshot uses to another container and deletes the snapshots of
the root disk with the container, so the person who runs the operation sees
the snapshots that would be lost and agrees to lose them; they are removed
after the backup of the operation, newest first. A scheduled run never removes
one: it skips the application with its own reason. The recovery of a failed
operation still restores the installation, and taking a snapshot is still no
change of the container."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

from proxmenux_oci import management  # noqa: E402
import oci_installation_state as state  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_stack_native as stack_native  # noqa: E402
import oci_update_current as update_current  # noqa: E402

CURRENT = (b"arch: amd64\nhostname: app\nmemory: 512\n"
           b"mp0: local-lvm:vm-120-disk-1,mp=/data,backup=1,size=4G\n"
           b"rootfs: local-lvm:vm-120-disk-0,size=8G\n")
# The old container once its data volumes are moved aside.
PARKED = CURRENT.replace(b"mp0: local-lvm:vm-120-disk-1,mp=/data,backup=1,size=4G\n", b"")
FILE = (CURRENT.replace(b"memory: 512\n", b"memory: 512\nparent: second\n")
        + b"\n[first]\n#before the upgrade\narch: amd64\nmemory: 512\nsnaptime: 1700000000\n"
        + b"\n[second]\narch: amd64\nmemory: 512\nparent: first\nsnaptime: 1700000100\n"
        + b"\n[vzdump]\narch: amd64\nsnapstate: prepare\nsnaptime: 1700000200\n"
        + b"\n[pve:pending]\nmemory: 1024\n")


class ConfigurationFile(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.configs = Path(folder.name)
        patcher = patch.object(transaction, "CONFIG_DIR", self.configs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, text, vmid=120):
        (self.configs / f"{vmid}.conf").write_bytes(text)


class Listing(ConfigurationFile):
    def test_the_snapshots_of_the_user_are_listed_newest_first_with_their_dates(self):
        self.assertEqual(state.listed_snapshots(FILE), [{"name": "second", "time": 1700000100},
                                                        {"name": "first", "time": 1700000000}])

    def test_all_snapshots_are_read_from_the_file_even_when_none_is_the_latest(self):
        # Deleting the snapshot the container came from leaves the others
        # without a `parent:` line in the current settings.
        self.write(CURRENT + b"\n[kept]\narch: amd64\nsnaptime: 1700000300\n")
        self.assertEqual([s["name"] for s in transaction.user_snapshots(120, CURRENT)], ["kept"])

    def test_the_backup_snapshot_and_the_pending_changes_are_not_snapshots_of_the_user(self):
        self.write(CURRENT + b"parent: vzdump\n\n[vzdump]\nsnaptime: 1\n\n[pve:pending]\nmemory: 2048\n")
        self.assertEqual(transaction.user_snapshots(120), [])

    def test_without_the_file_the_latest_one_is_still_named(self):
        self.assertEqual(transaction.user_snapshots(None, CURRENT + b"parent: before-upgrade\n"),
                         [{"name": "before-upgrade", "time": None}])


class Consent(ConfigurationFile):
    def test_a_container_with_snapshots_is_replaced_only_when_all_of_them_were_agreed(self):
        self.write(FILE)
        with self.assertRaises(transaction.SnapshotsPresent) as refused:
            transaction.refuse_snapshots(CURRENT, (), 120)
        self.assertIn("second, first", str(refused.exception))
        with self.assertRaises(transaction.SnapshotsPresent):
            transaction.refuse_snapshots(CURRENT, {"second"}, 120)
        found = transaction.refuse_snapshots(CURRENT, {"first", "second"}, 120)
        self.assertEqual([s["name"] for s in found], ["second", "first"])

    def test_the_agreement_names_each_snapshot_of_each_container(self):
        self.assertEqual(transaction.acknowledged_snapshots(["120:first,120:second", "121:x"]),
                         {120: {"first", "second"}, 121: {"x"}})
        for wrong in ("120", "120:1abc", "abc:first", "120:first;reboot"):
            with self.assertRaises(ValueError):
                transaction.acknowledged_snapshots([wrong])

    def test_a_preflight_refuses_them_unless_they_are_checked_later(self):
        self.write(FILE)
        with self.assertRaises(transaction.SnapshotsPresent):
            transaction.refuse_snapshots(CURRENT, None or (), 120)
        source = (ROOT / "remote/oci_instance_transaction.py").read_text()
        self.assertIn("if not in_place and not adopting and snapshots is not None:\n"
                      "        refuse_snapshots(config, snapshots, record['vmid'])", source)


class Removal(ConfigurationFile):
    def setUp(self):
        super().setUp()
        self.calls, self.phases = [], []
        self.write(FILE)

        def run(*args):
            self.calls.append(args)
            if args[:2] == ("pct", "delsnapshot"):
                text = (self.configs / "120.conf").read_bytes()
                kept = [s for s in state.listed_snapshots(text) if s["name"] != args[3]]
                self.write(CURRENT + b"".join(b"\n[%s]\nsnaptime: %d\n" % (s["name"].encode(), s["time"])
                                              for s in kept))
            if args[:3] == ("pvesh", "get", "/cluster/replication"):
                return b"[]"
            return b""

        for name, value in (("run", run), ("owned", lambda vmid, marker: CURRENT),
                            ("checkpoint", lambda path, saved, phase: self.phases.append(phase)),
                            ("log", lambda text: None)):
            patcher = patch.object(transaction, name, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(transaction.instances, "write")
        patcher.start()
        self.addCleanup(patcher.stop)

    def remove(self, saved):
        with contextlib.redirect_stdout(io.StringIO()):
            return transaction.remove_snapshots(120, "id", Path("/journal"), saved, show=True)

    def test_the_agreed_snapshots_are_removed_newest_first(self):
        saved = {"snapshots_acknowledged": ["first", "second"]}
        self.assertEqual(self.remove(saved), ["second", "first"])
        self.assertEqual([c for c in self.calls if c[:2] == ("pct", "delsnapshot")],
                         [("pct", "delsnapshot", "120", "second"), ("pct", "delsnapshot", "120", "first")])
        self.assertEqual(self.phases, ["removing-snapshots"])

    def test_one_taken_after_the_agreement_stops_the_operation_before_anything_is_removed(self):
        with self.assertRaises(transaction.SnapshotsPresent):
            self.remove({"snapshots_acknowledged": ["second"]})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.phases, [])

    def test_the_storage_replication_goes_first_because_proxmox_keeps_what_it_has_not_sent(self):
        saved = {"snapshots_acknowledged": ["first", "second"],
                 "replication_jobs": [{"id": "120-0", "target": "pve2"}]}
        self.remove(saved)
        commands = [c[:2] for c in self.calls if c[0] in ("pvesr", "pct")]
        self.assertEqual(commands[:2], [("pvesr", "delete"), ("pvesr", "run")])
        self.assertEqual(commands[2:], [("pct", "delsnapshot")] * 2)
        self.assertTrue(saved["replication_removed"])
        # The step before the old container is removed does not remove it twice.
        self.calls.clear()
        transaction.detach_replication(120, saved, show=False)
        self.assertEqual(self.calls, [])

    def test_each_snapshot_is_recorded_once_it_is_gone_and_a_partial_removal_says_which(self):
        def refused(*args):
            if args[:2] == ("pct", "delsnapshot") and args[3] == "first":
                raise RuntimeError("pct failed with exit code 255")
            return run(*args)
        run = transaction.run.side_effect
        saved = {"snapshots_acknowledged": ["first", "second"]}
        output = io.StringIO()
        with patch.object(transaction, "run", side_effect=refused), contextlib.redirect_stdout(output), \
                self.assertRaises(RuntimeError):
            transaction.remove_snapshots(120, "id", Path("/journal"), saved, show=True)
        self.assertEqual(saved["snapshots_removed"], ["second"])
        self.assertIn("Snapshots removed: second (CT 120)", output.getvalue())

    def test_a_container_without_snapshots_changes_nothing(self):
        self.write(CURRENT)
        self.assertEqual(self.remove({"snapshots_acknowledged": []}), [])
        self.assertEqual((self.calls, self.phases), ([], []))

    def test_the_removal_comes_after_the_backup_and_before_any_disk_is_moved(self):
        source = (ROOT / "remote/oci_instance_transaction.py").read_text()
        body = source[source.index("def apply(root, vmid, archive"):source.index("def remove_empty_format_directories")]
        backup = body.index("checkpoint(journal, state, 'backup-ready')")
        removal = body.index("remove_snapshots(vmid, record['installation_id'], journal, state, show)")
        self.assertLess(backup, removal)
        self.assertLess(removal, body.index("checkpoint(journal, state, 'creating-stage')"))
        self.assertLess(removal, body.index("'pct', 'move-volume'"))
        self.assertIn("coordinated, snapshots=acknowledge_snapshots)", body)
        self.assertIn("'snapshots_acknowledged': sorted(acknowledge_snapshots or ())", body)


class Recovery(unittest.TestCase):
    def test_a_container_whose_snapshots_were_removed_is_as_the_operation_found_it(self):
        before = (CURRENT + b"parent: second\nonboot: 1\n").decode()
        self.assertTrue(transaction.as_found({"before_config": before}, CURRENT + b"onboot: 1\n"))
        self.assertTrue(transaction.as_found({"before_config": before, "start_at_boot_held": True},
                                             CURRENT + b"onboot: 0\n"))
        self.assertFalse(transaction.as_found({"before_config": before}, CURRENT + b"onboot: 1\ncores: 4\n"))

    def guard(self, current, expected, file=None):
        with tempfile.TemporaryDirectory() as folder, patch.object(transaction, "CONFIG_DIR", Path(folder)):
            if file is not None:
                (Path(folder) / "120.conf").write_bytes(file)
            transaction.refuse_concurrent_change(120, current, expected)

    def test_the_old_container_is_removed_once_the_agreed_snapshots_are_gone(self):
        self.guard(PARKED, PARKED + b"parent: second\n", PARKED)
        # A snapshot a backup left behind is no snapshot of the user.
        self.guard(PARKED + b"parent: vzdump\n", PARKED + b"parent: vzdump\n")

    def test_a_snapshot_taken_after_the_removal_keeps_the_old_container(self):
        late = PARKED + b"parent: late\n"
        with self.assertRaisesRegex(ValueError, "late"):
            self.guard(late, PARKED + b"parent: second\n", late + b"\n[late]\nsnaptime: 1700000400\n")
        # Without the configuration file, the name of the latest one is enough.
        with self.assertRaisesRegex(ValueError, "late"):
            self.guard(late, PARKED)
        # One that no longer is the latest is still listed in the file.
        with self.assertRaisesRegex(ValueError, "older"):
            self.guard(PARKED, PARKED, PARKED + b"\n[older]\nsnaptime: 1700000400\n")

    def test_any_other_change_still_keeps_the_old_container(self):
        with self.assertRaisesRegex(ValueError, "concurrent change"):
            self.guard(PARKED.replace(b"memory: 512", b"memory: 1024"), PARKED, PARKED)

    def test_the_old_container_is_checked_right_before_it_is_removed(self):
        source = (ROOT / "remote/oci_instance_transaction.py").read_text()
        body = source[source.index("def apply(root, vmid, archive"):source.index("def remove_empty_format_directories")]
        self.assertLess(body.index("refuse_concurrent_change(vmid, current, expected)"),
                        body.index("run('pct', 'destroy', str(vmid))"))

    def test_the_previous_installation_is_not_restored_over_a_snapshot_nobody_agreed_to_lose(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(transaction, "CONFIG_DIR", Path(folder)):
            (Path(folder) / "120.conf").write_bytes(PARKED + b"\n[late]\nsnaptime: 1700000400\n"
                                                    + b"\n[first]\nsnaptime: 1700000000\n")
            with self.assertRaisesRegex(ValueError, "late"):
                transaction.refuse_restore_over_snapshots(120, PARKED, {"snapshots_acknowledged": ["first"]})
            # One the person agreed to lose, still there after a removal that stopped, may go.
            transaction.refuse_restore_over_snapshots(120, PARKED, {"snapshots_acknowledged": ["first", "late"]})
        source = (ROOT / "remote/oci_instance_transaction.py").read_text()
        body = source[source.index("def recover(root, journal):"):source.index("def phase_label(phase):")]
        self.assertLess(body.index("refuse_restore_over_snapshots(vmid, current, state)"),
                        body.index("run('pct', 'restore', str(vmid)"))

    def test_the_recovery_of_an_untouched_container_names_the_snapshots_already_removed(self):
        source = (ROOT / "remote/oci_instance_transaction.py").read_text()
        untouched = source[source.index("Recovery completed. The container had not been modified yet."):]
        self.assertIn("if state.get('snapshots_removed'):", untouched[:400])

    def test_a_killed_removal_leaves_a_lock_its_recovery_frees(self):
        self.assertEqual(transaction.STEP_LOCKS["removing-snapshots"], {"snapshot-delete"})
        self.assertIn("removing-snapshots", transaction.phase_label("removing-snapshots"))

    def test_a_snapshot_is_still_no_change_of_the_container(self):
        saved = {"observed": {"config": CURRENT.decode()}, "deployment": {}}
        self.assertEqual(transaction.settings(CURRENT + b"parent: second\n"), transaction.settings(CURRENT))
        self.assertEqual(transaction.without_latest_snapshot(CURRENT + b"parent: second\n"), CURRENT)
        self.assertEqual(transaction.external_changes(dict(saved, observed={"config": CURRENT.decode(),
                                                                            "config_sha256": ""}),
                                                      CURRENT + b"parent: second\n"), {})


class StackMembersCompared(unittest.TestCase):
    def test_a_member_with_a_snapshot_is_still_the_one_its_record_saw(self):
        import oci_instances as instances
        identity = "0f8e7d6c-5b4a-4321-9876-0123456789ab"
        config = f"description: proxmenux-instance={identity}\n".encode() + CURRENT
        record = {"installation_id": identity, "observed": {"config": config.decode()}}
        self.assertTrue(instances.same_config_except_notes(record, config + b"parent: second\n", ignore_tags=True))
        self.assertEqual(instances.changed_settings(record, config + b"parent: second\n"), [])
        self.assertFalse(instances.same_config_except_notes(record, config + b"cores: 4\n", ignore_tags=True))


class UpdateDecides(unittest.TestCase):
    def test_the_check_waits_for_a_new_image_and_comes_before_anything_is_stopped(self):
        source = (ROOT / "remote/oci_update_current.py").read_text()
        body = source[source.index("def update(vmid"):source.index("def main():")]
        self.assertIn("transaction.preflight(record, desired, config, snapshots=None)", body)
        up_to_date = body.index("transaction.report_result('up-to-date')")
        refusal = body.index("transaction.refuse_snapshots(config, acknowledge_snapshots, vmid)")
        self.assertLess(up_to_date, refusal)
        self.assertLess(refusal, body.index("oci_keep_backup.before_update(vmid, keep_backup)"))
        self.assertLess(refusal, body.index("transaction.apply("))
        self.assertIn("acknowledge_snapshots=acknowledge_snapshots)", body)

    def test_a_refusal_is_reported_as_such_and_the_agreement_reaches_the_update(self):
        with tempfile.TemporaryDirectory() as folder:
            result = Path(folder) / "result"
            refusal = transaction.SnapshotsPresent(120, [{"name": "first", "time": None}])
            with patch.object(sys, "argv", ["oci_update_current.py", "120", "--acknowledge-snapshots", "120:first",
                                            "--acknowledge-snapshots", "121:other"]), \
                    patch.object(update_current.os, "geteuid", return_value=0), \
                    patch.object(update_current, "update", side_effect=refusal) as update, \
                    patch.object(transaction, "report_error"), \
                    patch.object(transaction, "pending_journal", return_value=None), \
                    patch.object(transaction, "journal_phase", return_value=None), \
                    patch.dict(os.environ, {"OCI_RESULT_FILE": str(result)}):
                self.assertEqual(update_current.main(), 1)
            self.assertEqual(update.call_args.args[5], {"first"})
            self.assertEqual(result.read_text(), "snapshots")

    def test_a_refusal_after_the_container_was_stopped_reports_how_the_recovery_ended(self):
        with tempfile.TemporaryDirectory() as folder:
            result = Path(folder) / "result"
            refusal = transaction.SnapshotsPresent(120, [{"name": "late", "time": None}])
            with patch.object(sys, "argv", ["oci_update_current.py", "120", "--acknowledge-snapshots", "120:first"]), \
                    patch.object(update_current.os, "geteuid", return_value=0), \
                    patch.object(update_current, "update", side_effect=refusal), \
                    patch.object(transaction, "report_error"), \
                    patch.object(transaction, "pending_journal", return_value=Path("/journal")), \
                    patch.object(transaction, "recover_failed_update", return_value=True), \
                    patch.object(transaction, "journal_phase", return_value="rolled-back"), \
                    patch.dict(os.environ, {"OCI_RESULT_FILE": str(result)}):
                self.assertEqual(update_current.main(), 1)
            self.assertEqual(result.read_text(), "restored")

    def test_a_stack_skipped_for_its_snapshots_is_one_that_no_member_was_stopped_or_changed(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = Path(folder) / "transaction.json"
            result = Path(folder) / "result"
            with patch.dict(stack_native._current, {"journal": journal, "primary": 121}), \
                    patch.object(stack_native.instances, "read", return_value={}), \
                    patch.dict(os.environ, {"OCI_RESULT_FILE": str(result)}), \
                    contextlib.redirect_stdout(io.StringIO()):
                journal.write_text(json.dumps({"phase": "rolled-back", "stop_intent": False}))
                self.assertEqual(stack_native.failure_summary(False), "not-modified")
                journal.write_text(json.dumps({"phase": "rolled-back", "stop_intent": True}))
                self.assertEqual(stack_native.failure_summary(False), "restored")
                journal.write_text(json.dumps({"phase": "replacing", "stop_intent": True}))
                self.assertIsNone(stack_native.failure_summary(False))
            source = (ROOT / "remote/oci_stack_native.py").read_text()
            self.assertIn("if failure_summary(args.recover) == 'not-modified' and isinstance(error, member_tx.SnapshotsPresent):",
                          source)

    def test_a_change_applied_in_place_keeps_the_container_and_its_snapshots(self):
        record = {"vmid": 120}
        with patch.object(update_current.instances, "read", return_value=record), \
                patch.object(update_current.instances, "command", return_value=CURRENT), \
                patch.object(update_current.transaction, "candidate_contract", return_value={}), \
                patch.object(update_current, "in_place_changes", return_value=("native", None)):
            self.assertFalse(update_current.replaces_container(120, {"operation": "recreate"}))
        with patch.object(update_current, "in_place_changes", return_value=(None, None)), \
                patch.object(update_current.instances, "read", return_value=record), \
                patch.object(update_current.instances, "command", return_value=CURRENT), \
                patch.object(update_current.transaction, "candidate_contract", return_value={}):
            self.assertTrue(update_current.replaces_container(120, {"operation": "recreate"}))
        with patch.object(update_current.instances, "read", side_effect=OSError("gone")):
            self.assertTrue(update_current.replaces_container(120, {"operation": "recreate"}))
        with patch.object(update_current.instances, "read", return_value=record):
            self.assertTrue(update_current.replaces_container(120))


class Stack(ConfigurationFile):
    def adapter(self, operation, unchanged, agreed):
        adapter = stack_native.NativeAdapter.__new__(stack_native.NativeAdapter)
        adapter.plan = {"operation": operation, "start_order": [120, 121]}
        adapter.services = {120: {"name": "db"}, 121: {"name": "app"}}
        adapter.snapshots = agreed
        prepared = {"120": {"unchanged": unchanged}, "121": {"unchanged": True}}
        return adapter, {"prepared": prepared}

    def check(self, *args):
        adapter, saved = self.adapter(*args)
        with patch.object(stack_native.instances, "command", return_value=CURRENT), \
                contextlib.redirect_stdout(io.StringIO()):
            adapter.check_snapshots(saved)

    def test_every_member_needs_the_agreement_because_a_rollback_restores_them_all(self):
        # A member that keeps its image is not replaced, but a failed update
        # restores it from its backup, which deletes its snapshots too.
        self.write(FILE, 120)
        with self.assertRaises(transaction.SnapshotsPresent):
            self.check("update", True, {})
        with self.assertRaises(transaction.SnapshotsPresent):
            self.check("update", False, {})
        with self.assertRaises(transaction.SnapshotsPresent):
            self.check("recreate", True, {})
        self.check("update", False, {120: {"first", "second"}})
        with patch.object(stack_native.member_tx, "log") as log:
            self.check("update", True, {120: {"first", "second"}})
        self.assertIn("only if the stack is rolled back: CT 120", log.call_args.args[0])

    def test_a_scheduled_run_stops_before_a_member_with_its_image_unchanged_is_restored_over_its_snapshots(self):
        import oci_stack_transaction as stack_tx
        self.write(FILE, 120)
        calls = []

        class Members:
            check_snapshots = stack_native.NativeAdapter.check_snapshots
            plan, snapshots = None, {}

            def describe(self, vmid):
                return f"CT {vmid}"

            def validate(self, plan):
                pass

            def is_running(self, vmid):
                return True

            def prepare(self, candidate, operation):
                # The database (120) keeps its image; the frontend gets a new one.
                return {"unchanged": True, "digest": "d"} if candidate["vmid"] == 120 else {"archive": "/a", "digest": "d"}

            def stop(self, vmid):
                calls.append(("stop", vmid))

            def backup(self, vmid, identity):
                calls.append(("backup", vmid))

        plan = {"operation": "update", "primary_vmid": 121, "members": [{"vmid": 120}, {"vmid": 121}],
                "start_order": [120, 121], "stop_order": [121, 120]}
        adapter = Members()
        adapter.plan = plan
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(stack_native.instances, "command", return_value=CURRENT), \
                patch.object(stack_tx.member_tx, "log"), patch.object(stack_tx.member_tx, "report_error"), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(transaction.SnapshotsPresent):
                stack_tx.execute(Path(folder) / "stack" / "transaction.json", adapter, plan)
            journal = json.loads((Path(folder) / "stack" / "transaction.json").read_text())
        self.assertEqual(calls, [])
        self.assertEqual((journal["phase"], journal["stop_intent"]), ("rolled-back", False))

    def test_a_job_member_rebuilt_with_its_image_unchanged_is_checked_before_the_stack_stops(self):
        import oci_stack_transaction as stack_tx
        self.write(FILE, 120)
        calls = []

        class Members:
            check_snapshots = stack_native.NativeAdapter.check_snapshots
            plan, snapshots = None, {}

            def describe(self, vmid):
                return f"CT {vmid}"

            def validate(self, plan):
                pass

            def is_running(self, vmid):
                return True

            def prepare(self, candidate, operation):
                # The job (120) keeps its image; the main member gets a new one.
                return {"unchanged": True, "digest": "d"} if candidate["vmid"] == 120 else {"archive": "/a", "digest": "d"}

            def prepare_changed_stack(self, state):
                calls.append("prepare_changed_stack")
                state["prepared"]["120"] = {"archive": "/a", "digest": "d"}

            def stop(self, vmid):
                calls.append(("stop", vmid))

        plan = {"operation": "update", "primary_vmid": 121, "members": [{"vmid": 120}, {"vmid": 121}],
                "start_order": [120, 121], "stop_order": [121, 120]}
        adapter = Members()
        adapter.plan = plan
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(stack_native.instances, "command", return_value=CURRENT), \
                patch.object(stack_tx.member_tx, "log"), patch.object(stack_tx.member_tx, "report_error"), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(transaction.SnapshotsPresent):
                stack_tx.execute(Path(folder) / "stack" / "transaction.json", adapter, plan)
            journal = json.loads((Path(folder) / "stack" / "transaction.json").read_text())
        self.assertEqual(calls, ["prepare_changed_stack"])
        self.assertEqual((journal["phase"], journal["stop_intent"]), ("rolled-back", False))

    def test_the_stack_checks_them_once_it_knows_what_changes_and_before_it_stops(self):
        text = (ROOT / "remote/oci_stack_transaction.py").read_text()
        source = text[text.index("def _apply("):text.index("def execute(")]
        check = source.index("adapter.check_snapshots(state)")
        self.assertLess(source.index("state['no_change'] = True"), check)
        self.assertLess(source.index("adapter.prepare_changed_stack(state)"), check)
        self.assertLess(check, source.index("msg_info(translate('Stopping the stack...'))"))
        native = (ROOT / "remote/oci_stack_native.py").read_text()
        self.assertIn("member_tx.preflight(checked, checked, config, coordinated=True, snapshots=None)", native)
        self.assertIn("acknowledge_snapshots=self.snapshots.get(vmid, ()),", native)


class Menu(ConfigurationFile):
    def test_a_scheduled_run_never_agrees_and_reports_its_own_reason(self):
        ui = management.UnattendedUI()
        self.write(FILE)
        self.assertEqual(management._snapshots_consent(ROOT, ui, [120], "Update OCI"), [])
        with patch.object(management, "_interrupted_operation", return_value=False):
            self.assertEqual(management._unattended_result(ROOT, 120, ui, False, "snapshots"),
                             management.EXIT_SNAPSHOTS)
        self.assertEqual(management.EXIT_SNAPSHOTS, 14)

    def test_a_scheduled_run_left_halfway_needs_recovery_whatever_stopped_it(self):
        ui = management.UnattendedUI()
        with patch.object(management, "_interrupted_operation", return_value=True):
            self.assertEqual(management._unattended_result(ROOT, 120, ui, False, "snapshots"),
                             management.EXIT_FAILED_PENDING)

    def test_the_person_sees_names_and_dates_and_agrees_or_nothing_is_done(self):
        self.write(FILE)
        shown = {}

        class Ask:
            answer = False

            def review(self, text, title=None, question=None, default=None, **_):
                shown.update(text=text, title=title, default=default)
                return self.answer

        ask = Ask()
        self.assertIsNone(management._snapshots_consent(ROOT, ask, [120], "Update OCI"))
        self.assertIn("CT 120 · second", shown["text"])
        self.assertIn("CT 120 · first", shown["text"])
        self.assertIn("2023-11-1", shown["text"])
        self.assertIn("backup", shown["text"])
        self.assertIs(shown["default"], False)
        ask.answer = True
        self.assertEqual(management._snapshots_consent(ROOT, ask, [120], "Update OCI"),
                         ["--acknowledge-snapshots", "120:second,120:first"])
        self.write(CURRENT)
        self.assertEqual(management._snapshots_consent(ROOT, ask, [120], "Update OCI"), [])

    def test_the_menu_asks_before_anything_runs_and_passes_the_agreement(self):
        source = (ROOT / "src/proxmenux_oci/management.py").read_text()
        single = source[source.index("def manage_instance("):source.index("def _removal_summary(")]
        ask = single.index("_snapshots_consent(project, ui, [row['vmid']], title, replaced=proposal is not None)")
        self.assertLess(ask, single.index("_work_backup_ready(project, ui, row['vmid'], proposal is None)"))
        self.assertIn("*lifecycle_args, *consent]", single)
        stack = source[source.index("def _manage_stack("):source.index("class UnattendedUI")]
        self.assertLess(stack.index("_snapshots_consent(project, ui, [member['vmid'] for member in members]"),
                        stack.index("_work_backup_ready(project, ui, primary_id)"))
        self.assertIn("command.extend(consent)", stack)
        self.assertIn("else translate('Update OCI stack'), replaced=action == 'recreate')", stack)

    def test_an_update_says_its_snapshots_may_be_lost_and_a_replacement_that_they_will(self):
        # An update replaces only the containers with a newer image; its
        # rollback restores every container from its backup.
        self.write(FILE)
        shown = []

        class Ask:
            def review(self, text, title=None, question=None, default=None, **_):
                shown.append(text)
                return True

        self.assertEqual(management._snapshots_consent(ROOT, Ask(), [120], "Update OCI stack", replaced=False),
                         ["--acknowledge-snapshots", "120:second,120:first"])
        self.assertIn("These snapshots may be lost:", shown[0])
        self.assertIn("restored from their backup", shown[0])
        self.assertNotIn("will be lost", shown[0])
        management._snapshots_consent(ROOT, Ask(), [120], "Modify OCI")
        self.assertIn("These snapshots will be lost:", shown[1])


if __name__ == "__main__":
    unittest.main()
