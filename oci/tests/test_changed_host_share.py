"""A share of the host that changes, as from CIFS to NFS at the same path, is
shown with what it was and what it is, and whoever changed it accepts it. No
other operation takes it as good, a scheduled run stops before changing
anything, and a share that is only not mounted is never offered."""
import copy
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

import oci_host_mounts as host_mounts  # noqa: E402
import oci_instance_reconcile as reconcile  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_resource_modify as resource_modify  # noqa: E402
import oci_stack_modify as stack_modify  # noqa: E402
from oci_installation_state import sha  # noqa: E402
from proxmenux_oci import management  # noqa: E402

VMID, MAIN = 161, 160
IDS = {VMID: "11111111-1111-4111-8111-111111111111", MAIN: "22222222-2222-4222-8222-222222222222"}
CIFS, NFS = ("cifs://nas/photos", "cifs"), ("nfs4:nas:/photos", "nfs4")


class SharedDirectory(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.root, self.share = base / "instances", base / "photos"
        self.share.mkdir()
        (self.share / "one.jpg").write_text("x")
        self.fstab = base / "fstab"
        self.fstab.write_text("")
        self.mounted, self.memory = CIFS, 512
        for stub in (patch.object(host_mounts, "filesystem", side_effect=lambda path: self.mounted),
                     patch.object(host_mounts, "FSTAB", self.fstab),
                     patch.object(host_mounts, "STORAGE_CONFIG", base / "none"),
                     patch.object(host_mounts, "mounted_points", side_effect=lambda *_: self.points),
                     patch.object(host_mounts, "unwritable", return_value=False),
                     patch.object(instances, "ROOT", self.root),
                     patch.object(instances, "command", side_effect=self.command)):
            stub.start()
            self.addCleanup(stub.stop)
        self.points = {"/"}
        for vmid in IDS:
            self.save(vmid)

    def config(self, vmid=VMID):
        return (f"arch: amd64\ncores: 2\ndescription: proxmenux-instance={IDS[vmid]}\nhostname: app\n"
                f"memory: {self.memory}\nmp0: {self.share},mp=/photos,backup=0\n"
                f"rootfs: local-lvm:vm-{vmid}-disk-0,size=8G\n").encode()

    def command(self, *args):
        if args[:2] == ("pct", "config"):
            return self.config(int(args[2]))
        if args[:3] == ("pvesh", "get", "/cluster/resources"):
            return json.dumps([{"type": "lxc", "vmid": vmid, "node": "pve"} for vmid in IDS]).encode()
        if args[:2] == ("pvesh", "get") and args[2].endswith("/config"):
            return b"{}"
        raise AssertionError(args)

    def save(self, vmid=VMID, **extra):
        config = self.config(vmid)
        instances.write(instances.location(self.root, vmid), {
            "schema_version": 1, "vmid": vmid, "installation_id": IDS[vmid], "status": "installed", "template": {},
            "deployment": {"resources": {"cores": 2, "memory_mb": self.memory}, "mounts": [
                {"type": "host-bind", "source": str(self.share), "container_path": "/photos", "backup": False}]},
            "observed": {"config": config.decode(), "config_sha256": sha(config), "archive_path": "/a", "image": {"i": 1},
                         "resolved_registry_digest": "sha256:x",
                         "host_bind_sources": host_mounts.capture_sources(config)}, **extra})

    def recorded(self, vmid=VMID):
        return instances.read(self.root, vmid)["observed"]["host_bind_sources"][str(self.share)]["filesystem"]

    def freeze(self, candidate=None):
        record = instances.read(self.root, VMID)
        with patch.object(transaction, "log"):
            return transaction.freeze_host_sources(record, candidate or record, True)


class Engine(SharedDirectory):
    def test_the_refusal_says_what_the_directory_was_and_what_it_is(self):
        self.mounted = NFS
        with self.assertRaises(host_mounts.SourceChanged) as refused:
            self.freeze()
        self.assertTrue(str(refused.exception).endswith(
            f"{self.share}: //nas/photos (cifs) → nas:/photos (nfs4)"), refused.exception)

    def test_accepting_it_lets_the_update_go_on_and_changes_nothing_else(self):
        before = instances.read(self.root, VMID)
        self.mounted = NFS
        shown = reconcile.changed_host_sources(self.root, VMID)
        self.assertEqual(list(shown), [str(self.share)])
        reconcile.accept_host_sources(self.root, VMID, shown)
        self.freeze()
        after = instances.read(self.root, VMID)
        self.assertEqual(self.recorded(), "nfs4:nas:/photos")
        after["observed"]["host_bind_sources"] = before["observed"]["host_bind_sources"]
        self.assertEqual(after, before)
        saved = list((self.root / str(VMID) / "history").iterdir())
        self.assertEqual([json.loads(path.read_text()) for path in saved], [before])
        self.assertEqual(reconcile.changed_host_sources(self.root, VMID), {})

    def test_only_what_was_shown_is_accepted(self):
        self.mounted = NFS
        shown = reconcile.changed_host_sources(self.root, VMID)
        self.mounted = ("nfs4:nas:/other", "nfs4")
        with self.assertRaisesRegex(ValueError, "no longer match"):
            reconcile.accept_host_sources(self.root, VMID, shown)
        self.assertEqual(self.recorded(), "cifs://nas/photos")

    def test_nothing_is_accepted_with_an_operation_pending(self):
        self.save(pending_transaction="/journal")
        self.mounted = NFS
        with self.assertRaisesRegex(ValueError, "pending"):
            reconcile.accept_host_sources(self.root, VMID, reconcile.changed_host_sources(self.root, VMID))

    def test_a_declared_share_that_is_not_mounted_is_refused_and_never_offered(self):
        self.fstab.write_text(f"nas:/photos {self.share} nfs defaults 0 0\n")
        self.mounted = ("uuid:root", "ext4")
        with self.assertRaises(ValueError) as refused:
            self.freeze()
        self.assertNotIsInstance(refused.exception, host_mounts.SourceChanged)
        self.assertIn("is not mounted", str(refused.exception))
        self.assertIn(str(self.fstab), str(refused.exception))
        with self.assertRaisesRegex(ValueError, "is not mounted"):
            reconcile.changed_host_sources(self.root, VMID)

    def test_a_directory_that_did_not_change_is_not_stopped_by_an_unused_declaration(self):
        self.fstab.write_text(f"nas:/old {self.share} nfs noauto 0 0\n")
        self.freeze()

    def test_a_share_that_is_not_mounted_is_told_before_another_that_changed(self):
        music = self.share.with_name("music")
        music.mkdir()
        record = instances.read(self.root, VMID)
        record["deployment"]["mounts"].append(dict(record["deployment"]["mounts"][0], source=str(music)))
        record["observed"]["host_bind_sources"][str(music)] = host_mounts.snapshot(str(music))
        self.mounted = NFS
        self.fstab.write_text(f"nas:/music {music} nfs defaults 0 0\n")
        with patch.object(transaction, "log"), self.assertRaises(ValueError) as refused:
            transaction.freeze_host_sources(record, record, True)
        self.assertIn(f"{music} is not available", str(refused.exception))

    def test_an_automount_is_looked_into_and_never_offered_while_it_is_not_mounted(self):
        states = [("autofs:systemd-1", "autofs"), CIFS]
        with patch.object(host_mounts, "filesystem", side_effect=lambda _: states.pop(0) if len(states) > 1 else states[0]):
            self.assertEqual(reconcile.changed_host_sources(self.root, VMID), {})
        self.mounted = ("autofs:systemd-1", "autofs")
        with self.assertRaisesRegex(ValueError, "not available") as refused:
            self.freeze()
        self.assertNotIsInstance(refused.exception, host_mounts.SourceChanged)

    def test_an_update_checks_them_before_a_kept_backup(self):
        source = (ROOT / "remote/oci_update_current.py").read_text()
        body = source[source.index("def update(vmid"):source.index("def main():")]
        check = body.index("transaction.freeze_host_sources(")
        self.assertLess(body.index("transaction.report_result('up-to-date')"), check)
        self.assertLess(check, body.index("oci_keep_backup.before_update("))
        self.assertLess(check, body.rindex("oci_operation_notice.operation("))

    def test_a_directory_being_taken_away_is_not_compared(self):
        self.mounted = NFS
        candidate = instances.read(self.root, VMID)
        candidate["deployment"]["mounts"] = []
        original, desired = self.freeze(candidate)
        self.assertEqual((list(original), desired), ([str(self.share)], {}))

    def test_another_directory_with_the_same_path_is_told_so(self):
        previous = host_mounts.snapshot(str(self.share))
        text = host_mounts.describe_change("/x", previous, dict(previous, inode=previous["inode"] + 1))
        self.assertIn("another directory with the same path", text)
        disk = dict(previous, filesystem="uuid:58a4", fstype="ext4")
        self.assertEqual(host_mounts.source_label(disk), "disk of the host (ext4 UUID 58a4)")


class OtherOperations(SharedDirectory):
    """They observe the container again, and that accepts no share."""

    def test_a_change_of_ram_keeps_the_share_recorded_before(self):
        record = instances.read(self.root, VMID)
        config = self.config()
        candidate = copy.deepcopy(record)
        candidate["deployment"]["resources"]["memory_mb"] = 1024
        self.mounted = NFS

        def guarded_set(*_):
            self.memory = 1024
        with patch.object(resource_modify, "guarded_set", side_effect=guarded_set), \
                patch.object(transaction, "open_log"), redirect_stdout(io.StringIO()):
            resource_modify.apply(self.root, record, candidate, config,
                                  resource_modify.changes(record, candidate, config))
        self.assertEqual(instances.read(self.root, VMID)["deployment"]["resources"]["memory_mb"], 1024)
        self.assertEqual(self.recorded(), "cifs://nas/photos")

    def test_a_modify_that_takes_it_away_and_is_undone_does_not_accept_it(self):
        import oci_native_modify as native_modify
        record = instances.read(self.root, VMID)
        self.mounted = NFS
        config = self.config()
        now = b"".join(line for line in config.splitlines(keepends=True) if not line.startswith(b"mp0"))
        with patch.object(native_modify, "set_config"):
            restored = native_modify.restore_settings(self.root, record, config, now,
                                                      {"values": {}, "delete": ["mp0"], "restart": False})
        self.assertEqual(restored["observed"]["host_bind_sources"][str(self.share)]["filesystem"], "cifs://nas/photos")
        source = (ROOT / "remote/oci_instance_transaction.py").read_text()
        body = source[source.index("def complete_recovery("):]
        self.assertLess(body.index("host_mounts.verify_observation("), body.index("host_mounts.keep_recorded(record['observed']"))
        self.assertLess(body.index("host_mounts.keep_recorded(record['observed']"), body.index("instances.write("))

    def test_a_recovery_takes_the_directory_it_left_or_the_recorded_one_when_it_is_back(self):
        record = instances.read(self.root, VMID)
        self.mounted = ("uuid:root", "ext4")
        state = {"record": record, "original_host_sources": {str(self.share): host_mounts.validate_source(str(self.share))}}
        host_mounts.verify_sources(host_mounts.original_sources(state))
        self.mounted = CIFS
        host_mounts.verify_sources(host_mounts.original_sources(state))
        self.mounted = NFS
        with self.assertRaisesRegex(ValueError, "changed its identity"):
            host_mounts.verify_sources(host_mounts.original_sources(state))

    def test_a_refused_adoption_leaves_the_configuration_as_it_was(self):
        line = f"lxc.mount.entry: {self.share} photos none rbind,rslave,create=dir 0 0\n".encode()
        mapped = self.config().replace(b"backup=0", b"backup=0,idmap=u:0:100000:65536") + line
        foreign = self.config().replace(IDS[VMID].encode(), IDS[MAIN].encode()) + line.replace(b"photos none", b"other none")
        for config, message in ((mapped, "shadowed by a recursive bind"), (foreign, "identity changed")):
            with patch.object(instances, "command", return_value=config), \
                    patch.object(stack_modify.reconcile, "refuse_pending"), \
                    patch.object(stack_modify.oci_nested_mounts, "follow") as follow:
                with self.assertRaisesRegex(ValueError, message):
                    stack_modify.adopt(self.root, VMID)
            follow.assert_not_called()

    def test_recording_a_member_keeps_it_unless_it_was_restored_on_this_host(self):
        self.mounted = NFS
        for restored, expected in ((False, "cifs://nas/photos"), (True, "nfs4:nas:/photos")):
            with patch.object(stack_modify, "snapshot"), \
                    patch.object(stack_modify, "current_mounts", return_value=[]), \
                    patch.object(stack_modify, "entries", return_value={}):
                stack_modify.register(self.root, VMID, restored=restored)
            self.assertEqual(self.recorded(), expected)

    def test_the_other_observations_keep_it_too(self):
        for name, times in (("oci_instance_reconcile", 2), ("oci_nvidia_refresh", 2), ("oci_extra_network", 1),
                            ("oci_stack_native", 1)):
            source = (ROOT / f"remote/{name}.py").read_text()
            self.assertEqual(source.count("host_mounts.keep_recorded("), times, name)
        self.assertIn("oci_stack_modify.register(root, vmid, restored=True)",
                      (ROOT / "remote/oci_restore_recovery.py").read_text())

    def test_a_path_changed_in_proxmox_on_a_member_rewrites_the_line_of_the_old_one(self):
        # Also when the change was already taken into the record: the line left
        # behind stopped every later update.
        old = "lxc.mount.entry: /mnt/old photos none rbind,rslave,create=dir 0 0"
        state = {"line": old}
        config = self.config

        def command(*args):
            if args[:2] == ("pct", "config"):
                return config(VMID) + state["line"].encode() + b"\n"
            return self.command(*args)

        def follow(_):
            state["line"] = old.replace("/mnt/old", str(self.share))
        record = instances.read(self.root, VMID)
        record["observed"]["config"] = command("pct", "config", VMID).decode()
        with patch.object(instances, "command", side_effect=command), \
                patch.object(instances, "read", return_value=record), \
                patch.object(stack_modify.oci_nested_mounts, "follow", side_effect=follow) as followed, \
                patch.object(stack_modify.reconcile, "refuse_pending") as pending, \
                patch.object(stack_modify, "record_member", return_value=[]), \
                patch.object(stack_modify.reconcile, "propose", return_value=None), \
                patch.object(stack_modify, "rebind_job"):
            stack_modify.adopt(self.root, VMID)
            followed.assert_called_once_with(VMID)
            pending.assert_called_with(VMID)
            stack_modify.oci_nested_mounts.check(command("pct", "config", VMID))


class Menu(SharedDirectory):
    def ask(self, answer, action="update", vmids=(VMID,), unattended=False):
        ui = Mock(unattended=unattended)
        ui.review.return_value = answer
        return management._host_sources_consent(ROOT, ui, vmids, action), ui

    def test_the_person_sees_the_change_and_accepts_it(self):
        self.mounted = NFS
        agreed, ui = self.ask(True)
        self.assertIs(agreed, True)
        self.assertIn(f"CT {VMID} · {self.share}: //nas/photos (cifs) → nas:/photos (nfs4)", ui.review.call_args.args[0])
        self.assertIs(ui.review.call_args.kwargs["default"], False)
        self.assertEqual(self.recorded(), "nfs4:nas:/photos")

    def test_declining_records_nothing_and_only_modify_goes_on(self):
        self.mounted = NFS
        for action, expected in (("update", management.CANCELLED), ("tag", management.CANCELLED),
                                 ("recreate", management.CANCELLED), ("modify", True)):
            self.assertIs(self.ask(False, action)[0], expected)
        self.assertEqual(self.recorded(), "cifs://nas/photos")

    def test_nothing_is_asked_without_a_change_nor_for_a_share_that_is_not_mounted(self):
        agreed, ui = self.ask(False)
        self.assertIs(agreed, True)
        ui.review.assert_not_called()
        self.fstab.write_text(f"nas:/photos {self.share} nfs defaults 0 0\n")
        self.mounted = ("uuid:root", "ext4")
        agreed, ui = self.ask(True)
        self.assertIs(agreed, True)
        ui.review.assert_not_called()
        self.assertEqual(self.recorded(), "cifs://nas/photos")

    def test_an_empty_directory_and_one_it_cannot_write_to_are_pointed_out(self):
        (self.share / "one.jpg").unlink()
        self.mounted = NFS
        with patch.object(host_mounts, "unwritable", return_value=True):
            text = self.ask(False)[1].review.call_args.args[0]
        self.assertIn("This directory is empty now", text)
        self.assertIn("cannot write", text)

    def test_the_members_of_a_stack_are_accepted_together_with_the_copy_of_the_main_one(self):
        member = {"primary_vmid": MAIN}
        self.save(VMID, stack_member=member)
        self.save(MAIN, stack={"members": [{"vmid": MAIN}, instances.read(self.root, VMID)]})
        self.mounted = NFS
        agreed, ui = self.ask(True, vmids=(MAIN, VMID))
        self.assertIs(agreed, True)
        ui.review.assert_called_once()
        self.assertEqual((self.recorded(MAIN), self.recorded(VMID)), ("nfs4:nas:/photos",) * 2)
        copied = instances.read(self.root, MAIN)["stack"]["members"][1]
        self.assertEqual(copied["observed"]["host_bind_sources"][str(self.share)]["filesystem"], "nfs4:nas:/photos")

    def test_a_scheduled_run_accepts_nothing_and_says_it_needs_a_person(self):
        self.mounted = NFS
        agreed, ui = self.ask(True, unattended=True)
        self.assertIs(agreed, True)
        ui.review.assert_not_called()
        self.assertEqual(self.recorded(), "cifs://nas/photos")
        with self.assertRaises(host_mounts.SourceChanged) as refused:
            self.freeze()
        with tempfile.TemporaryDirectory() as folder:
            result = Path(folder) / "result"
            with patch.dict(os.environ, {"OCI_RESULT_FILE": str(result)}):
                transaction.report_skipped(ValueError("other"))
                self.assertFalse(result.exists())
                transaction.report_skipped(refused.exception)
            self.assertEqual(result.read_text(), "host-sources")
        with patch.object(management, "_interrupted_operation", return_value=False):
            self.assertEqual(management._unattended_result(ROOT, VMID, management.UnattendedUI(), False, "host-sources"),
                             management.EXIT_NEEDS_REVIEW)


if __name__ == "__main__":
    unittest.main()
