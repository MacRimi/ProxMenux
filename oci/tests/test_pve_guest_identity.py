"""Proxmox VE 9.2.33 and later keep a read-only `meta:` line in each guest
configuration (creation time and identity) and renew it on their own. It is
never a change of the user, and a container that has it can still be updated
and modified."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_installation_state as installation_state  # noqa: E402
from oci_installation_state import guest_identity_override, without_guest_identity  # noqa: E402

MARKER = "proxmenux-instance=11111111-2222-3333-4444-555555555555"
SAVED = (f"arch: amd64\ndescription: {MARKER}\nhostname: app\nmemory: 512\n"
         "net0: name=eth0,bridge=vmbr0,ip=dhcp\nrootfs: local-lvm:vm-130-disk-0,size=4G\n"
         "lxc.init.uid: 1000\nlxc.environment.runtime: A=1\nlxc.environment.runtime: B=2\n").encode()
WITH_META = SAVED.replace(b"memory: 512\n", b"memory: 512\nmeta: ctime=1772444467,rtime=1794320571482,uid=w5qczgiem26qnwzwsoil\n")
RENEWED = WITH_META.replace(b"uid=w5qczgiem26qnwzwsoil", b"uid=ioo24izjjjaxyalxeyz4")


class GuestIdentityTests(unittest.TestCase):
    def test_the_identity_line_is_not_a_setting(self):
        self.assertEqual(without_guest_identity(WITH_META), SAVED)
        self.assertEqual(transaction.settings(WITH_META), transaction.settings(SAVED))
        self.assertIn("meta", transaction.BASIC)

    def test_a_renewed_identity_or_regrouped_variables_are_the_same_configuration(self):
        self.assertEqual(transaction.as_written(RENEWED), transaction.as_written(SAVED))
        apart = SAVED.replace(b"lxc.environment.runtime: B=2\n", b"").replace(
            b"lxc.init.uid: 1000\n", b"lxc.init.uid: 1000\nlxc.environment.runtime: B=2\n")
        apart = apart.replace(b"lxc.environment.runtime: A=1\n", b"") + b"lxc.environment.runtime: A=1\n"
        self.assertNotEqual(transaction.as_written(apart), transaction.as_written(SAVED))
        moved = SAVED.replace(b"lxc.environment.runtime: A=1\nlxc.environment.runtime: B=2\n", b"")
        moved = moved.replace(b"lxc.init.uid: 1000\n",
                              b"lxc.environment.runtime: A=1\nlxc.init.uid: 1000\nlxc.environment.runtime: B=2\n")
        self.assertEqual(transaction.as_written(moved), transaction.as_written(SAVED))

    def test_a_real_change_still_counts(self):
        changed = RENEWED.replace(b"memory: 512", b"memory: 1024")
        self.assertNotEqual(transaction.as_written(changed), transaction.as_written(SAVED))

    def test_the_saved_record_matches_a_configuration_with_identity(self):
        record = {"installation_id": MARKER.split("=", 1)[1], "observed": {"config": SAVED.decode()}}
        self.assertTrue(instances.same_config_except_notes(record, RENEWED))
        self.assertEqual(instances.changed_settings(record, RENEWED), [])
        self.assertEqual(instances.changed_settings(record, RENEWED.replace(b"memory: 512", b"memory: 1024")),
                         ["memory"])

    def test_external_changes_ignore_the_identity(self):
        import hashlib
        record = {"installation_id": MARKER.split("=", 1)[1],
                  "observed": {"config": SAVED.decode(), "config_sha256": hashlib.sha256(SAVED).hexdigest()}}
        self.assertEqual(transaction.external_changes(record, WITH_META), {})

    @patch.object(installation_state, "restore_knows_identity", return_value=True)
    def test_only_a_container_with_an_identity_gets_the_restore_override(self, _knows):
        self.assertEqual(guest_identity_override(SAVED), [])
        self.assertEqual(guest_identity_override(SAVED + b"meta: creation-qemu=1,ctime=1\n"), [])
        self.assertEqual(guest_identity_override(WITH_META), ["--allow-identity-mismatch", "1"])
        snapshot = SAVED + b"\n[before]\nmeta: ctime=1,uid=w5qczgiem26qnwzwsoil\n"
        self.assertEqual(guest_identity_override(snapshot), [])

    @patch.object(installation_state, "restore_knows_identity", return_value=False)
    def test_a_pct_without_the_option_gets_no_override(self, _knows):
        self.assertEqual(guest_identity_override(WITH_META), [])

    def test_the_option_is_looked_up_once_in_the_help_of_pct_restore(self):
        for help_text, expected in ((b"  --allow-identity-mismatch <boolean>\n", True),
                                    (b"  --force <boolean>\n", False)):
            installation_state.restore_knows_identity.cache_clear()
            self.addCleanup(installation_state.restore_knows_identity.cache_clear)
            answer = type("Result", (), {"stdout": help_text, "returncode": 0})()
            with self.subTest(expected=expected), \
                    patch.object(installation_state.subprocess, "run", return_value=answer) as run:
                self.assertIs(installation_state.restore_knows_identity(), expected)
                self.assertIs(installation_state.restore_knows_identity(), expected)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], ["pct", "help", "restore", "--verbose"])
        installation_state.restore_knows_identity.cache_clear()
        with patch.object(installation_state.subprocess, "run", side_effect=FileNotFoundError("pct")):
            self.assertFalse(installation_state.restore_knows_identity())


class LabRecoveryIdentityTests(unittest.TestCase):
    """The update lab restores its backup over the container it created, never
    over another guest with the identity override."""

    def recover(self, config):
        import oci_update_lab as lab
        with tempfile.TemporaryDirectory() as folder:
            backup = Path(folder) / "backup.tar.zst"
            backup.write_bytes(b"backup")
            journal = Path(folder) / "transaction.json"
            state = {"id": "tx-1", "vmid": 130, "phase": "installing-candidate", "backup": str(backup),
                     "backup_sha256": lab.filehash(backup), "cfg": {"rootfs": "local-lvm:vm-130-disk-0,size=4G"},
                     "was_running": True, "record": {}}
            journal.write_text(json.dumps(state))
            commands = []

            def run(*args):
                commands.append(args)
                return config if args[:2] == ("pct", "config") else b""

            exists = Path.exists
            with patch.object(installation_state, "restore_knows_identity", return_value=True), \
                    patch.object(lab, "run", side_effect=run), patch.object(lab, "stop"), \
                    patch.object(lab, "health"), patch.object(lab, "save_record"), \
                    patch.object(Path, "exists", lambda path: str(path) == "/etc/pve/lxc/130.conf" or exists(path)), \
                    contextlib.redirect_stdout(io.StringIO()):
                lab.recover(type("Args", (), {"state_dir": Path(folder)})(), journal)
        restore, = (args for args in commands if args[:2] == ("pct", "restore"))
        return restore

    def test_the_container_of_the_operation_is_restored_with_the_override(self):
        candidate = WITH_META.replace(MARKER.encode(), b"tx-1")
        self.assertEqual(self.recover(candidate)[-2:], ("--allow-identity-mismatch", "1"))
        self.assertNotIn("--allow-identity-mismatch", self.recover(SAVED.replace(MARKER.encode(), b"tx-1")))

    def test_a_container_recognised_only_by_its_disk_keeps_the_identity_check(self):
        self.assertNotIn("--allow-identity-mismatch", self.recover(WITH_META))


if __name__ == "__main__":
    unittest.main()
