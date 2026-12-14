"""A scheduled update that takes changes made in Proxmox into the record says
in its log what it kept, as the review of the menu shows them."""
import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

from proxmenux_oci import management  # noqa: E402

DETAILS = ["mp0: Interno:106/vm-106-disk-1.raw (16G)", "lxc.init.uid: 2000 (added in Proxmox)"]


class UnattendedAdoption(unittest.TestCase):
    def run_update(self, adoption):
        ui = management.UnattendedUI()
        row = {"vmid": 106, "reason": "matched", "status": "installed", "stack": False, "pending": False}
        record = {"vmid": 106, "deployment": {}}
        output = io.StringIO()
        with patch.object(management, "carry_records", side_effect=lambda *_, vmids=None, **__: dict.fromkeys(vmids or (), 'current')), \
                patch.object(management, "check_selected", return_value=row), \
                patch("oci_work_backup.unreleased", return_value=[]), \
                patch("oci_instances.read", return_value=record), \
                patch.object(management, "_selected_configuration", return_value=b"arch: amd64\n"), \
                patch("oci_instance_reconcile.propose", return_value=adoption), \
                patch("oci_instance_reconcile.commit", return_value=record) as commit, \
                patch.object(management, "_work_backup_ready", return_value=False), \
                contextlib.redirect_stdout(output):
            management.manage_instance(ROOT, ui, row, action="update")
        return output.getvalue(), commit, ui

    def test_the_log_lists_what_was_adopted(self):
        log, commit, ui = self.run_update({"details": DETAILS, "review": True, "candidate": {}})
        commit.assert_called_once()
        self.assertIsNone(ui.declined)
        self.assertIn("Changes made in Proxmox kept in the application record", log)
        for line in DETAILS:
            self.assertIn(line, log)

    def test_nothing_is_logged_without_an_adoption(self):
        log, commit, _ = self.run_update(None)
        commit.assert_not_called()
        self.assertNotIn("Changes made in Proxmox", log)


class StackMemberAdoption(unittest.TestCase):
    def test_what_a_member_took_from_proxmox_is_said_and_logged(self):
        import oci_stack_modify as stack_modify
        said, logged = [], []
        record = {"vmid": 4801, "deployment": {}}
        with patch.object(stack_modify.instances, "read", return_value=record), \
                patch.object(stack_modify.instances, "command", return_value=b"arch: amd64\n"), \
                patch.object(stack_modify.instances, "same_config_except_notes", return_value=False), \
                patch.object(stack_modify.reconcile, "refuse_pending"), \
                patch.object(stack_modify.reconcile, "propose", return_value={"details": DETAILS}), \
                patch.object(stack_modify.reconcile, "commit_locked"), \
                patch.object(stack_modify, "snapshot"), \
                patch.object(stack_modify, "msg_ok", side_effect=said.append), \
                patch.object(stack_modify, "msg_info2", side_effect=said.append), \
                patch.object(stack_modify.transaction, "log", side_effect=logged.append):
            stack_modify.adopt(Path("/nonexistent"), 4801)
        self.assertIn("Changes made in Proxmox kept in the application record: CT 4801", said)
        for line in DETAILS:
            self.assertIn(line, said)
            self.assertIn(f"adopted from Proxmox: CT 4801: {line}", logged)

    def test_a_member_rebuilt_by_an_adapter_says_and_logs_it_too(self):
        import oci_stack_modify as stack_modify
        said, logged = [], []
        record = {"vmid": 4802, "deployment": {"replay_profile": {"adapter": "immich"}},
                  "observed": {"config": "arch: amd64\n"}}
        with patch.dict(stack_modify.CONVERTERS, {"immich": lambda record: record}), \
                patch.object(stack_modify.instances, "read", return_value=record), \
                patch.object(stack_modify.instances, "command", return_value=b"arch: amd64\nmemory: 4096\n"), \
                patch.object(stack_modify.instances, "same_config_except_notes", return_value=False), \
                patch.object(stack_modify.instances, "write"), \
                patch.object(stack_modify.instances, "location", return_value=Path("/nonexistent")), \
                patch.object(stack_modify.reconcile, "refuse_pending"), \
                patch.object(stack_modify.reconcile, "adopt_settings", return_value=DETAILS), \
                patch.object(stack_modify.transaction, "remember_application_ids"), \
                patch.object(stack_modify, "register"), \
                patch.object(stack_modify, "msg_ok", side_effect=said.append), \
                patch.object(stack_modify, "msg_info2", side_effect=said.append), \
                patch.object(stack_modify.transaction, "log", side_effect=logged.append):
            stack_modify.adopt(Path("/nonexistent"), 4802)
        self.assertIn("Changes made in Proxmox kept in the application record: CT 4802", said)
        for line in DETAILS:
            self.assertIn(line, said)
            self.assertIn(f"adopted from Proxmox: CT 4802: {line}", logged)

    def test_a_member_its_adapter_reads_natively_is_not_rewritten(self):
        import oci_stack_modify as stack_modify
        record = {"vmid": 4803, "deployment": {"replay_profile": {"adapter": "immich"}, "native_config": "arch: amd64\n"},
                  "observed": {"config": "arch: amd64\n"}}
        with patch.dict(stack_modify.CONVERTERS, {"immich": lambda record: record}), \
                patch.object(stack_modify.instances, "read", return_value=record), \
                patch.object(stack_modify.instances, "command", return_value=b"arch: amd64\nmemory: 4096\n"), \
                patch.object(stack_modify.instances, "write") as write, \
                patch.object(stack_modify.reconcile, "adopt_settings", side_effect=AssertionError("adopted")), \
                patch.object(stack_modify, "register") as register:
            self.assertIsNone(stack_modify.adopt_member_settings(record, b"arch: amd64\n"))
            self.assertEqual(stack_modify.record_member(Path("/nonexistent"), 4803), [])
        write.assert_not_called()
        register.assert_called_once_with(Path("/nonexistent"), 4803)


class StackPendingChanges(unittest.TestCase):
    def test_no_member_record_is_touched_when_a_later_member_waits_for_a_restart(self):
        import oci_instance_reconcile as reconcile
        import oci_stack_modify as stack_modify
        import oci_stack_native as native
        primary = {"vmid": 4800, "stack": {"members": [{"vmid": 4800}, {"vmid": 4801}]}}

        def pending(vmid):
            if vmid == 4801:
                raise ValueError("waits for the container to restart")

        with patch.object(native.native_reads, "session", return_value=contextlib.nullcontext()), \
                patch.object(native.instances, "locked", return_value=contextlib.nullcontext()), \
                patch.object(native.instances, "read", return_value=primary), \
                patch.object(native, "msg_info"), \
                patch.object(reconcile, "refuse_pending", side_effect=pending), \
                patch.object(stack_modify, "adopt", side_effect=AssertionError("adopted")), \
                self.assertRaises(ValueError) as refused:
            native.run(4800)
        self.assertIn("restart", str(refused.exception))


if __name__ == "__main__":
    unittest.main()
