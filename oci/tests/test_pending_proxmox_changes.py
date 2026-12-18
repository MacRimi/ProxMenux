"""A change Proxmox keeps pending until the container restarts (a mount point
taken off a running container) is shown by `pct config` as already done. It is
not taken as a change of the user: the operation stops before anything is
stopped, names the setting and its path, and says to restart the container."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_reconcile as reconcile  # noqa: E402
import oci_stack_modify as stack_modify  # noqa: E402
from oci_installation_state import sha  # noqa: E402

MARKER = "11111111-1111-1111-1111-111111111111"
SAVED = (f"description: proxmenux-instance={MARKER}\n"
         "rootfs: local-lvm:vm-106-disk-0,size=8G\n"
         "mp0: local-lvm:vm-106-disk-1,mp=/home/node/.n8n,backup=1,size=16G\n").encode()
# What `pct config` prints: the pending deletion already applied.
SHOWN = (f"description: proxmenux-instance={MARKER}\n"
         "rootfs: local-lvm:vm-106-disk-0,size=8G\n").encode()
RAW = (f"#proxmenux-instance={MARKER}\n"
       "mp0: local-lvm:vm-106-disk-1,mp=/home/node/.n8n,backup=1,size=16G\n"
       "rootfs: local-lvm:vm-106-disk-0,size=8G\n"
       "\n[pve:pending]\n"
       "delete: mp0\n")


def record():
    return {
        "vmid": 106, "status": "installed", "installation_id": MARKER,
        "template": {"container_contract": {"volumes": [{"container_path": "/home/node/.n8n", "required": True}]}},
        "deployment": {"rootfs": {"storage": "local-lvm", "size_gb": 8}, "devices": [], "environment": [],
                       "mounts": [{"type": "managed-volume", "container_path": "/home/node/.n8n",
                                   "source": "local-lvm", "size_gb": 16, "backup": True, "read_only": False}]},
        "observed": {"config": SAVED.decode(), "config_sha256": sha(SAVED), "archive_path": "/unused.tar",
                     "resolved_registry_digest": "sha256:test", "image": {"manifest_digest": "sha256:test"}},
    }


class PendingChanges(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.configs = Path(folder.name)
        patcher = patch.object(reconcile, "CONFIGS", self.configs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, text, vmid=106):
        (self.configs / f"{vmid}.conf").write_text(text)

    def test_a_pending_removal_names_the_setting_and_its_path(self):
        self.write(RAW)
        self.assertEqual(reconcile.pending_changes(106), ["mp0 (/home/node/.n8n)"])

    def test_pending_values_and_forced_removals_are_listed(self):
        self.write("memory: 512\nmp1: /mnt/media,mp=/media\ndev0: /dev/dri/renderD128,gid=104\n"
                   "\n[pve:pending]\ndelete: !mp1,dev0\nmemory: 1024\nrootfs: local-lvm:vm-1-disk-0,size=8G,acl=1\n")
        self.assertEqual(reconcile.pending_changes(106),
                         ["dev0 (/dev/dri/renderD128)", "memory", "mp1 (/media)", "rootfs (/)"])

    def test_a_snapshot_is_not_a_pending_change(self):
        self.write("memory: 512\n\n[before-update]\nmemory: 256\ndelete: mp0\n")
        self.assertEqual(reconcile.pending_changes(106), [])

    def test_a_missing_configuration_has_nothing_pending(self):
        self.assertEqual(reconcile.pending_changes(106), [])

    def test_the_adoption_stops_before_reading_the_change_as_the_users(self):
        self.write(RAW)
        with patch.object(reconcile.instances, "identity", return_value=MARKER), \
                patch.object(reconcile.transaction.nested_mounts, "stale",
                             side_effect=AssertionError("went past the check")), \
                self.assertRaises(ValueError) as refused:
            reconcile.propose(record(), SHOWN)
        message = str(refused.exception)
        self.assertIn("mp0 (/home/node/.n8n)", message)
        self.assertIn("Restart the container", message)
        self.assertNotIn("cannot be adopted safely", message)

    def test_a_stack_member_with_pending_changes_is_refused_before_anything_stops(self):
        self.write(RAW)
        member = dict(record(), stack_member={"primary_vmid": 105})
        with patch.object(stack_modify.instances, "read", return_value=member), \
                patch.object(stack_modify.instances, "command", return_value=SHOWN), \
                patch.object(stack_modify.instances, "same_config_except_notes", return_value=False), \
                patch.object(stack_modify, "record_member", side_effect=AssertionError("recorded")), \
                patch.object(stack_modify.reconcile, "propose", side_effect=AssertionError("adopted")), \
                self.assertRaises(ValueError) as refused:
            stack_modify.adopt(Path("/nonexistent"), 106)
        self.assertIn("mp0 (/home/node/.n8n)", str(refused.exception))

    def test_modify_of_a_stack_member_with_pending_changes_stops_before_anything_is_written(self):
        self.write(RAW)
        member = dict(record(), stack_member={"primary_vmid": 105})
        changes = {"resources": {"cores": 2}}
        with patch.object(stack_modify.instances, "read", return_value=member), \
                patch.object(stack_modify.instances, "command", return_value=SHOWN), \
                patch.object(stack_modify.instances, "identity", return_value=MARKER), \
                patch.object(stack_modify, "validate", side_effect=AssertionError("validated")), \
                patch.object(stack_modify, "run", side_effect=AssertionError("ran a command")), \
                patch.object(stack_modify, "_modify", side_effect=AssertionError("modified")), \
                self.assertRaises(ValueError) as refused:
            stack_modify.modify(Path("/nonexistent"), 106, changes)
        self.assertIn("mp0 (/home/node/.n8n)", str(refused.exception))
        self.assertIn("revert the pending changes", str(refused.exception))


if __name__ == "__main__":
    unittest.main()
