"""A stack recovery that restored every member, and one was changed in
Proxmox afterwards, can close keeping the current state; a full volume is
named when a start fails, and a nearly full one before an update."""

from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_instance_transaction as member_tx
import oci_stack_transaction as transaction

DF = b"""MP     Volume                    Size Used Avail Use% Path
rootfs local-lvm:vm-311-disk-0   7.8G 2.1G  5.3G 27.1 /
mp0    local-lvm:vm-311-disk-1   7.8G 7.7G  0.1G 98.6 /var/lib/postgresql
mp1    /srv/shared photos        1.8T 1.6T  0.2T 91.0 /mnt/shared photos
"""


class VolumeSpace(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(member_tx, "translate", side_effect=lambda text: text)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_use_of_each_volume_is_read_from_pct_df(self):
        with patch.object(member_tx, "run", return_value=DF):
            self.assertEqual(member_tx.volume_usage(311), [
                ("rootfs", "/", 27.1), ("mp0", "/var/lib/postgresql", 98.6), ("mp1", "/mnt/shared photos", 91.0)])

    def test_a_failed_start_names_the_full_volumes(self):
        with patch.object(member_tx, "run", return_value=DF):
            note = member_tx.space_note([311], lambda vmid: f"database (CT {vmid})")
        self.assertEqual(note, " A volume is full, which may be the cause: /var/lib/postgresql of database (CT 311) (99%).")

    def test_nothing_is_added_when_no_volume_is_full_or_it_cannot_be_read(self):
        with patch.object(member_tx, "run", return_value=DF.replace(b"98.6", b"60.0").replace(b"91.0", b"10.0")):
            self.assertEqual(member_tx.space_note([311]), "")
        with patch.object(member_tx, "run", side_effect=RuntimeError("pct df failed")):
            self.assertEqual(member_tx.space_note([311]), "")

    def test_an_update_warns_about_nearly_full_volumes_and_goes_on(self):
        warned = []
        with patch.object(member_tx, "run", return_value=DF), patch.object(member_tx, "msg_warn", side_effect=warned.append):
            full = member_tx.warn_nearly_full([311])
        self.assertEqual(full, ["/var/lib/postgresql of CT 311 (99%)", "/mnt/shared photos of CT 311 (91%)"])
        self.assertEqual(len(warned), 1)
        self.assertIn("/var/lib/postgresql of CT 311 (99%)", warned[0])


class KeepCurrentState(unittest.TestCase):
    def recover(self, keep_current):
        plan = {"operation": "update", "primary_vmid": 310, "members": [{"vmid": 310}, {"vmid": 311}],
                "start_order": [311, 310], "stop_order": [310, 311]}
        state = {"phase": "recovery-failed", "id": "stack-operation", "plan": plan,
                 "running": {"310": True, "311": True}, "stop_intent": True, "replacement_intent": True,
                 "backups": {"310": {"archive": "a"}, "311": {"archive": "b"}}}
        adapter = MagicMock(spec=["validate", "verify_backups", "stop", "restore", "restore_contracts",
                                  "restore_running_state", "finalize", "keep_current"])
        adapter.keep_current = keep_current
        self.said = []
        with patch.object(transaction, "save"), patch.object(transaction, "translate", side_effect=lambda text: text), \
                patch.object(transaction, "msg_info"), patch.object(transaction, "msg_ok", side_effect=self.said.append):
            transaction.recover_state(Path("/nonexistent/journal.json"), state, adapter)
        return adapter

    def test_keeping_the_current_state_stops_nothing(self):
        adapter = self.recover(keep_current=True)
        adapter.stop.assert_not_called()
        self.assertEqual([call.args[0] for call in adapter.restore.call_args_list], [311, 310])
        adapter.restore_running_state.assert_called_once()
        adapter.finalize.assert_called_once()
        self.assertEqual([line for line in self.said if line.startswith(("Restored", "Current"))],
                         ["Current state kept: CT 311", "Current state kept: CT 310"])

    def test_a_plain_recovery_still_stops_the_stack_first(self):
        adapter = self.recover(keep_current=False)
        self.assertEqual([call.args[0] for call in adapter.stop.call_args_list], [310, 311])


class RestoredMember(unittest.TestCase):
    def adapter(self):
        import oci_stack_native as native
        plan = {"primary_vmid": 310, "members": [
            {"vmid": 310, "installation_id": "i310", "deployment": {}, "stack": {"deployment": {"services": [
                {"vmid": 310, "name": "immich-server"}, {"vmid": 311, "name": "database"}]}}},
            {"vmid": 311, "installation_id": "i311", "deployment": {}}]}
        adapter = native.NativeAdapter(Path("/nonexistent"), Path("/nonexistent/stack/transaction.json"), plan)
        child = {"phase": "rolled-back", "restore_config_sha256": "restored", "backup": "b"}
        patches = [patch.object(adapter, "validate"), patch.object(adapter, "state", return_value={"id": "op"}),
                   patch.object(adapter, "member_journal", return_value=(Path("/j"), child)),
                   patch.object(native.member_tx, "owned", side_effect=lambda vmid, _: b"config %d" % vmid),
                   patch.object(native, "sha", side_effect=lambda config: "restored" if config == b"config 310" else "grown"),
                   patch.object(native.member_tx, "cleanup_restored_format_dirs"), patch.object(native.member_tx, "log"),
                   patch.object(native, "translate", side_effect=lambda text: text)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return adapter, native

    def test_the_members_changed_after_their_recovery_are_found(self):
        adapter, _ = self.adapter()
        self.assertEqual(adapter.recovered_members(), {310: False, 311: True})

    def test_a_changed_member_stops_the_recovery_unless_its_state_is_kept(self):
        adapter, native = self.adapter()
        with self.assertRaisesRegex(ValueError, "modified after it was recovered"):
            adapter.restore(311, {"archive": "b"}, "op")
        native.member_tx.cleanup_restored_format_dirs.assert_not_called()
        adapter.keep_current = True
        adapter.restore(311, {"archive": "b"}, "op")
        native.member_tx.cleanup_restored_format_dirs.assert_called_once()


class ReplacedMemberJournal(unittest.TestCase):
    def test_a_replaced_member_is_found_by_its_own_journal_and_linked(self):
        import json
        import tempfile
        import oci_stack_native as native
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stack_journal = root / "310" / "stack-transactions" / "op" / "transaction.json"
            stack_journal.parent.mkdir(parents=True)
            other = root / "311" / "transactions" / "a-other" / "transaction.json"
            mine = root / "311" / "transactions" / "b-mine" / "transaction.json"
            for path, identity in ((other, "another-operation"), (mine, "op-id")):
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"phase": "rolled-back", "coordinated": {
                    "id": identity, "journal": str(stack_journal)}}))
            plan = {"primary_vmid": 310, "members": [
                {"vmid": 310, "stack": {"deployment": {"services": []}}}, {"vmid": 311}]}
            adapter = native.NativeAdapter(root, stack_journal, plan)
            write = lambda path, value: Path(path).write_text(json.dumps(value))
            with patch.object(native.instances, "read", return_value={}), \
                    patch.object(native.instances, "location", side_effect=lambda base, vmid: base / str(vmid) / "record.json"), \
                    patch.object(native.instances, "write", side_effect=write):
                journal, child = adapter.member_journal(311, "op-id")
                self.assertEqual(journal, mine)
                self.assertEqual(child["phase"], "rolled-back")
                link = stack_journal.parent / "member-311.json"
                self.assertEqual(json.loads(link.read_text()), {"journal": str(mine)})
                # A later run follows the link.
                with patch.object(Path, "glob", side_effect=AssertionError("scanned again")):
                    self.assertEqual(adapter.member_journal(311, "op-id")[0], mine)
                self.assertEqual(adapter.member_journal(310, "op-id"), (None, None))
                self.assertFalse((stack_journal.parent / "member-310.json").exists())


if __name__ == "__main__":
    unittest.main()
