"""A stack recovery that restored every member, and one was changed in
Proxmox afterwards, can close keeping the current state; a full volume is
named when a start fails, and a nearly full one before an update."""

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_instance_transaction as member_tx
import oci_stack_transaction as transaction
import host_isolation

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
        native.member_tx.cleanup_restored_format_dirs.assert_not_called()

    def test_keeping_current_state_never_falls_back_to_replacing_an_unverified_member(self):
        adapter, native = self.adapter()
        adapter.keep_current = True
        for journal in ((None, None), (Path("/j"), {"phase": "restoring"})):
            with self.subTest(journal=journal):
                adapter.member_journal.return_value = journal
                with self.assertRaisesRegex(ValueError, "every member was already recovered"):
                    adapter.restore(311, {"archive": "b"}, "op")
        native.member_tx.cleanup_restored_format_dirs.assert_not_called()

    def test_keep_current_does_not_start_a_previously_stopped_service(self):
        adapter, _ = self.adapter()
        adapter.keep_current = True
        adapter.state.return_value.update(phase="recovering", replacement_intent=True)
        with (patch.object(adapter, "start") as start, patch.object(adapter, "stop") as stop,
              patch.object(adapter, "healthcheck") as check):
            adapter.restore_running_state({"310": False, "311": True}, [311, 310])
        start.assert_called_once_with(311)
        check.assert_called_once_with(311)
        stop.assert_not_called()

    def test_keep_current_does_not_force_a_completed_job_to_run_again(self):
        adapter, _ = self.adapter()
        adapter.keep_current = True
        adapter.services[311]["healthcheck"] = {"type": "completed"}
        adapter.state.return_value.update(phase="recovering", replacement_intent=True)
        with (patch.object(adapter, "start") as start, patch.object(adapter, "stop") as stop,
              patch.object(adapter, "_ensure_job") as job, patch.object(adapter, "healthcheck") as check):
            adapter.restore_running_state({"310": True, "311": False}, [311, 310])
        start.assert_called_once_with(310)
        check.assert_called_once_with(310)
        stop.assert_not_called()
        job.assert_not_called()

    def test_an_ordinary_retry_still_finishes_the_restored_volume_preparation(self):
        adapter, native = self.adapter()
        adapter.restore(310, {"archive": "b"}, "op")
        native.member_tx.cleanup_restored_format_dirs.assert_called_once()


class InterruptedStackRecovery(unittest.TestCase):
    def setUp(self):
        host_isolation.isolate(self)

    def test_immich_retry_keeps_the_running_database_after_a_volume_resize(self):
        self.retry_after_resize("recovery-failed")

    def test_interrupted_recovery_also_offers_and_accepts_keep_current(self):
        self.retry_after_resize("recovering")

    def retry_after_resize(self, phase):
        import oci_stack_native as native

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as patches:
            root = Path(tmp).resolve()
            journal = root / "310/stack-transactions/op/transaction.json"
            pgdata = root / "311/rootfs/var/lib/postgresql"
            pgdata.mkdir(parents=True)
            volume = {"type": "managed-volume", "container_path": "/var/lib/postgresql",
                      "source": "local", "size_gb": 8, "backup": True, "read_only": False}
            services = [{"vmid": 310, "name": "immich-server"}, {"vmid": 311, "name": "database"}]
            plan = {"primary_vmid": 310, "operation": "update", "members": [],
                    "start_order": [311, 310], "stop_order": [310, 311]}
            configs, backups = {}, {}
            for service in services:
                vmid = service["vmid"]
                identity = f"00000000-0000-4000-8000-{vmid:012d}"
                configs[vmid] = (f"description: proxmenux-instance={identity}\nunprivileged: 1\n"
                                 f"net0: name=eth0,bridge=vmbr0,hwaddr=02:00:00:00:03:{vmid % 100},ip=dhcp\n"
                                 f"rootfs: local:vm-{vmid}-disk-0,size=4G\n").encode()
                if vmid == 311:
                    configs[vmid] += b"mp0: local:vm-311-disk-1,mp=/var/lib/postgresql,backup=1,size=8G\n"
                deployment = {"vmid": vmid, "rootfs": {"storage": "local", "size_gb": 4},
                              "mounts": [volume] if vmid == 311 else [], "devices": [], "environment": []}
                record = {"schema_version": 1, "vmid": vmid, "installation_id": identity,
                          "status": "installed", "deployment": deployment,
                          "template": {"container_contract": {"volumes": [
                              {"container_path": m["container_path"]} for m in deployment["mounts"]]}},
                          "observed": {"archive_path": "app.tar", "resolved_registry_digest": "sha256:a",
                                       "image": {"defaults": {}}, "config": configs[vmid].decode(),
                                       "config_sha256": native.sha(configs[vmid])}}
                service["deployment"] = deployment
                if vmid == 310:
                    record["stack"] = {"deployment": {"services": services}}
                plan["members"].append(record)
                native.instances.write(native.instances.location(root, vmid),
                                       dict(record, pending_stack_transaction=str(journal)))
                backups[str(vmid)] = {"archive": f"backup-{vmid}"}
                # Both members have been restored, but the stack still needs to start.
                native.instances.write(root / str(vmid) / "transactions/first/transaction.json", {
                    "phase": "rolled-back", "restore_config_sha256": native.sha(configs[vmid]),
                    "coordinated": {"id": "op", "journal": str(journal)}, "backup": f"backup-{vmid}"})
            native.instances.write(journal, {
                "schema_version": 1, "id": "op", "phase": "recovering", "plan": plan, "backups": backups,
                "running": {"310": True, "311": True}, "stop_intent": True, "replacement_intent": True})

            running, actions = set(), []
            def command(*args):
                if args[:3] == ("pvesh", "get", "/cluster/resources"):
                    node = native.socket.gethostname().split(".")[0]
                    return json.dumps([{"vmid": n, "type": "lxc", "node": node} for n in configs]).encode()
                if args[:2] == ("pvesh", "get") and args[2].endswith("/config"):
                    return b"{}"
                self.assertEqual(args[0], "pct")
                vmid = int(args[2])
                if args[1] == "config":
                    return configs[vmid]
                if args[1] == "status":
                    return b"status: running" if vmid in running else b"status: stopped"
                self.assertIn(args[1], ("mount", "unmount", "start"))
                actions.append((args[1], vmid))
                if args[1] == "start":
                    if vmid == 310 and b"size=8G" in configs[311]:
                        raise RuntimeError("database volume full")
                    running.add(vmid)
                return b""

            patches.enter_context(patch.dict(native._current))
            patches.enter_context(patch.object(native.instances, "ROOT", root))
            patches.enter_context(patch.object(native.instances, "command", side_effect=command))
            patches.enter_context(patch.object(member_tx, "run", side_effect=command))
            patches.enter_context(patch.object(member_tx, "Path", side_effect=lambda p:
                                               root if p == "/var/lib/lxc" else Path(p)))
            patches.enter_context(patch.object(member_tx, "archived_volume_owners",
                                               return_value={"/var/lib/postgresql": (999, 999, 0o700)}))
            for method in ("open_log", "log", "discard_stage", "release_local_recovery"):
                patches.enter_context(patch.object(member_tx, method))
            patches.enter_context(patch.object(native.image_cache, "prune", return_value=[]))
            patches.enter_context(patch.object(native.NativeAdapter, "verify_backups"))
            stop = patches.enter_context(patch.object(native.NativeAdapter, "stop"))
            checks = patches.enter_context(patch.object(native.NativeAdapter, "healthcheck"))
            owner = patches.enter_context(patch.object(member_tx.os, "chown"))
            # Neither a different stack phase nor a single unfinished member
            # may enter the non-destructive close path.
            for path, unfinished in ((journal, "replacing"),
                                     (root / "311/transactions/first/transaction.json", "recovering")):
                original = json.loads(path.read_text())
                native.instances.write(path, dict(original, phase=unfinished))
                with self.assertRaisesRegex(ValueError, "every member was already recovered"):
                    native.run(310, recover=True, keep_current=True)
                native.instances.write(path, original)
            stop.assert_not_called()
            self.assertEqual(actions, [])
            with self.assertRaisesRegex(RuntimeError, "volume full"):
                native.run(310, recover=True)
            self.assertEqual(json.loads(journal.read_text())["phase"], "recovery-failed")
            self.assertEqual(running, {311})
            owner.assert_called_once_with(pgdata, 100999, 100999, follow_symlinks=False)

            # An interruption before recording the failure leaves the same
            # verified member journals, but the stack still says recovering.
            if phase == "recovering":
                native.instances.write(journal, dict(json.loads(journal.read_text()), phase=phase))
            # The operator grows the disk and repairs permissions while the database stays online.
            configs[311] = configs[311].replace(b"size=8G", b"size=24G")
            pgdata.chmod(0o750)
            marker = pgdata / "added-after-recovery"
            marker.write_bytes(b"new data")
            actions.clear()
            stop.reset_mock()
            owner.reset_mock()
            with self.assertRaisesRegex(ValueError, "Changed in Proxmox"):
                native.run(310, recover=True)
            # Neither declining the second confirmation nor an unattended
            # attempt may start a service the operator has left stopped.
            with patch.object(sys, "path", [str(ROOT / "src"), *sys.path]):
                from proxmenux_oci import management
                ui = MagicMock()
                ui.review.side_effect = [True, False]
                with patch.object(management, "_run_lifecycle") as lifecycle:
                    for client in (ui, management.UnattendedUI()):
                        self.assertIs(management._manage_stack(ROOT, client, {"vmid": 310}), management.CANCELLED)
                    lifecycle.assert_not_called()
                self.assertFalse(ui.review.call_args.kwargs["default"])
            self.assertEqual(actions, [])
            self.assertEqual(running, {311})
            result = native.run(310, recover=True, keep_current=True)
            self.assertEqual(result["phase"], "rolled-back")
            self.assertEqual(marker.read_bytes(), b"new data")
            self.assertEqual(pgdata.stat().st_mode & 0o777, 0o750)
            owner.assert_not_called()
            stop.assert_not_called()
            self.assertEqual(actions, [("start", 310)])
            self.assertEqual([call.args[0] for call in checks.call_args_list], [311, 310])
            for vmid in configs:
                record = native.instances.read(root, vmid)
                self.assertNotIn("pending_stack_transaction", record)
                self.assertEqual(record["observed"]["config"], configs[vmid].decode())
            database = native.instances.read(root, 311)["deployment"]
            self.assertEqual(database["mounts"][0]["size_gb"], 24)
            stack = native.instances.read(root, 310)["stack"]
            for rows in (stack["members"], stack["deployment"]["services"]):
                self.assertEqual(next(row["deployment"] for row in rows if row["vmid"] == 311), database)


class ReplacedMemberJournal(unittest.TestCase):
    def test_a_replaced_member_is_found_by_its_own_journal_and_linked(self):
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
