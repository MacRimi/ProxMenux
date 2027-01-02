"""A restored installation changed in Proxmox afterwards (disks moved, the
variables rewritten by an upgrade) is still confirmed: the recovery takes into
the record what OCI Manage would adopt, and stops only on what Manage refuses."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_reconcile as reconcile  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
from oci_installation_state import sha  # noqa: E402

MARKER = "22222222-2222-2222-2222-222222222222"
RESTORED = (f"description: proxmenux-instance={MARKER}\n"
            "rootfs: local-lvm:vm-106-disk-0,size=8G\n"
            "mp0: local-lvm:vm-106-disk-1,mp=/home/node/.n8n,backup=1,size=16G\n"
            "lxc.environment.runtime: TZ=Europe/Madrid\n"
            "lxc.environment.runtime: HOME=/home/node\n").encode()
# The n8n of the report: both disks on "Interno" and the variables as one
# env line, as Proxmox 9.3 writes them, with the same values.
MOVED = (f"description: proxmenux-instance={MARKER}\n"
         "env: TZ=Europe/Madrid\0HOME=/home/node\n"
         "rootfs: Interno:106/vm-106-disk-0.raw,size=8G\n"
         "mp0: Interno:106/vm-106-disk-1.raw,mp=/home/node/.n8n,backup=1,size=16G\n").encode()


def state(**extra):
    record = {
        "vmid": 106, "status": "installed", "installation_id": MARKER, "template": {},
        "deployment": {"rootfs": {"storage": "local-lvm", "size_gb": 8}, "devices": [],
                       "environment": [{"name": "TZ", "value": "Europe/Madrid", "sensitive": False}],
                       "mounts": [{"type": "managed-volume", "container_path": "/home/node/.n8n",
                                   "source": "local-lvm", "size_gb": 16, "backup": True, "read_only": False}]},
        "observed": {"config": RESTORED.decode(), "config_sha256": sha(RESTORED), "archive_path": "/unused.tar",
                     "resolved_registry_digest": "sha256:test", "image": {"manifest_digest": "sha256:test"}},
    }
    return {"vmid": 106, "record": record, "restore_config_sha256": sha(RESTORED), **extra}


def restored(saved, config):
    with (patch.object(reconcile.instances, "identity", return_value=MARKER),
          patch.object(reconcile.instances, "location", return_value=Path(__file__)),
          patch.object(reconcile.accelerators, "capture", return_value={}),
          patch.object(reconcile.host_mounts, "capture_sources", return_value={}),
          patch.object(transaction, "preflight"), patch.object(transaction, "log") as logged,
          patch.object(transaction, "msg_ok"), patch.object(transaction, "msg_info2")):
        return transaction.restored_record(saved, config), logged


class RecoveryFollowsTheContainer(unittest.TestCase):
    def test_the_container_as_restored_keeps_the_record(self):
        saved = state()
        self.assertIs(restored(saved, RESTORED)[0], saved["record"])

    def test_disks_moved_and_variables_rewritten_after_the_restore_are_adopted(self):
        record, logged = restored(state(), MOVED)
        self.assertEqual(record["deployment"]["rootfs"], {"storage": "Interno", "size_gb": 8})
        self.assertEqual(record["deployment"]["mounts"][0]["source"], "Interno")
        self.assertEqual(record["deployment"]["environment"], state()["record"]["deployment"]["environment"])
        logged.assert_any_call("adopted from Proxmox: mp0: Interno:106/vm-106-disk-1.raw (16G)")

    def test_a_data_volume_removed_after_the_restore_still_stops_it_and_says_which(self):
        removed = b"".join(line for line in MOVED.splitlines(keepends=True) if not line.startswith(b"mp0"))
        with self.assertRaisesRegex(ValueError, "(?s)recovery is not confirmed: .*mp0"):
            restored(state(), removed)

    def test_a_member_of_a_stack_is_left_to_its_stack(self):
        with self.assertRaisesRegex(ValueError, "recovery is not confirmed$"):
            restored(state(coordinated=True), MOVED)

    def test_the_whole_check_uses_the_adopted_record(self):
        source = (ROOT / "remote" / "oci_instance_transaction.py").read_text()
        body = source[source.index("def complete_recovery("):source.index("def check_recovery_runtime(")]
        self.assertIn("record = restored_record(state, config)", body)
        self.assertNotIn("state['record']['deployment']", body)
        self.assertIn("restored = copy.deepcopy(record)", body)


if __name__ == "__main__":
    unittest.main()
