"""An update takes into the record what the user changed in Proxmox, as OCI
Manage does, instead of refusing it: the same adoption, from the menu, the
Monitor or a scheduled update."""

import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_reconcile as reconcile  # noqa: E402
import oci_update_current as update_current  # noqa: E402
from oci_installation_state import sha  # noqa: E402

MARKER = "11111111-1111-1111-1111-111111111111"
SAVED = (f"description: proxmenux-instance={MARKER}\n"
         "rootfs: local-lvm:vm-106-disk-0,size=8G\n"
         "mp0: local-lvm:vm-106-disk-1,mp=/home/node/.n8n,backup=1,size=16G\n"
         "lxc.environment.runtime: TZ=Europe/Madrid\n"
         "lxc.environment.runtime: HOME=/home/node\n").encode()


def record():
    return {
        "vmid": 106, "status": "installed", "installation_id": MARKER,
        "template": {"container_contract": {"volumes": [{"container_path": "/home/node/.n8n", "required": True}]}},
        "deployment": {"rootfs": {"storage": "local-lvm", "size_gb": 8}, "devices": [],
                       "environment": [{"name": "TZ", "value": "Europe/Madrid", "sensitive": False}],
                       "mounts": [{"type": "managed-volume", "container_path": "/home/node/.n8n",
                                   "source": "local-lvm", "size_gb": 16, "backup": True, "read_only": False}]},
        "observed": {"config": SAVED.decode(), "config_sha256": sha(SAVED), "archive_path": "/unused.tar",
                     "resolved_registry_digest": "sha256:test", "image": {"manifest_digest": "sha256:test"}},
    }


def propose(saved, config):
    with (patch.object(reconcile.instances, "identity", return_value=MARKER),
          patch.object(reconcile.instances, "location", return_value=Path(__file__)),
          patch.object(reconcile.accelerators, "capture", return_value={}),
          patch.object(reconcile.host_mounts, "capture_sources", return_value={}),
          patch.object(reconcile.transaction, "preflight")):
        return reconcile.propose(saved, config)


class ReconcileCarriesWhatTheUserChanged(unittest.TestCase):
    def test_disks_moved_to_another_storage_and_the_variables_rewritten_by_proxmox(self):
        # The n8n of the report: both disks moved to "Interno", and Proxmox
        # 9.3 rewrote the variables as one env line with the same values.
        moved = (f"description: proxmenux-instance={MARKER}\n"
                 "env: TZ=Europe/Madrid\0HOME=/home/node\n"
                 "rootfs: Interno:106/vm-106-disk-0.raw,size=8G\n"
                 "mp0: Interno:106/vm-106-disk-1.raw,mp=/home/node/.n8n,backup=1,size=16G\n").encode()
        proposal = propose(record(), moved)
        deployment = proposal["candidate"]["deployment"]
        self.assertEqual(deployment["rootfs"], {"storage": "Interno", "size_gb": 8})
        self.assertEqual(deployment["mounts"][0]["source"], "Interno")
        self.assertEqual(deployment["environment"], record()["deployment"]["environment"])
        self.assertEqual(proposal["candidate"]["observed"]["config_sha256"], sha(moved))
        # The update lists where each disk is kept, so the user sees it.
        self.assertEqual(sorted(proposal["details"]), ["mp0: Interno:106/vm-106-disk-1.raw (16G)",
                                                       "rootfs: Interno:106/vm-106-disk-0.raw (8G)"])

    def test_a_disk_detached_in_proxmox_is_carried(self):
        detached = SAVED + b"unused0: local-lvm:vm-106-disk-2\n"
        proposal = propose(record(), detached)
        self.assertEqual(proposal["details"], ["unused0: local-lvm:vm-106-disk-2 (disk detached in Proxmox)"])
        self.assertFalse(proposal["review"])
        self.assertEqual(proposal["candidate"]["observed"]["config"], detached.decode())

    def test_a_host_directory_removed_in_proxmox_leaves_the_record_and_is_listed(self):
        saved = record()
        saved["deployment"]["mounts"].append({"type": "host-bind", "container_path": "/extra", "source": "/mnt/extra",
                                              "size_gb": None, "backup": False, "read_only": False})
        with_bind = SAVED + b"mp1: /mnt/extra,mp=/extra,backup=0\n"
        saved["observed"].update(config=with_bind.decode(), config_sha256=sha(with_bind))
        proposal = propose(saved, SAVED)
        self.assertEqual(proposal["details"], ["mp1: /mnt/extra (removed from the container in Proxmox)"])
        self.assertEqual([m["container_path"] for m in proposal["candidate"]["deployment"]["mounts"]],
                         ["/home/node/.n8n"])

    def test_a_volume_replaced_with_a_host_directory_becomes_that_directory(self):
        # The volume moved to a folder of a NAS mounted on the host, with the
        # flags Proxmox needs for it in a cluster; the old disk stays unused.
        with tempfile.TemporaryDirectory() as nas:
            replaced = SAVED.replace(b"local-lvm:vm-106-disk-1,mp=/home/node/.n8n,backup=1,size=16G",
                                     f"{nas},mp=/home/node/.n8n,replicate=0,shared=1".encode())
            replaced += b"unused0: local-lvm:vm-106-disk-1\n"
            proposal = propose(record(), replaced)
        self.assertTrue(proposal["review"])
        self.assertEqual(proposal["candidate"]["deployment"]["mounts"], [{
            "type": "host-bind", "container_path": "/home/node/.n8n", "source": nas, "size_gb": None,
            "backup": False, "read_only": False, "create_if_missing": False,
            "proxmox_options": {"replicate": "0", "shared": "1"}}])
        self.assertEqual(proposal["details"], [
            f"mp0: /home/node/.n8n <- {nas} (host-bind, backup=0)",
            "unused0: local-lvm:vm-106-disk-1 (disk detached in Proxmox)"])

    def test_the_flags_of_a_moved_host_directory_follow_it(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            saved = record()
            saved["deployment"]["mounts"].append({"type": "host-bind", "container_path": "/extra", "source": first,
                                                  "size_gb": None, "backup": False, "read_only": False,
                                                  "proxmox_options": {"shared": "1"}})
            with_bind = SAVED + f"mp1: {first},mp=/extra,shared=1\n".encode()
            saved["observed"].update(config=with_bind.decode(), config_sha256=sha(with_bind))
            proposal = propose(saved, SAVED + f"mp1: {second},mp=/extra,replicate=0\n".encode())
        moved = proposal["candidate"]["deployment"]["mounts"][1]
        self.assertEqual((moved["source"], moved["proxmox_options"]), (second, {"replicate": "0"}))
        self.assertFalse(proposal["review"])

    def test_other_values_of_those_flags_are_refused(self):
        with self.assertRaisesRegex(ValueError, "Unsupported mount options"):
            reconcile._mount("mp1", "/srv,mp=/extra,shared=yes", 106)

    def test_a_data_volume_removed_in_proxmox_is_still_refused(self):
        removed = b"".join(line for line in SAVED.splitlines(keepends=True) if not line.startswith(b"mp0"))
        with self.assertRaisesRegex(ValueError, "mp0"):
            propose(record(), removed)


class TheUpdateAdoptsFirst(unittest.TestCase):
    def test_changes_are_committed_before_the_update_and_listed(self):
        proposal = {"details": ["mp0: local-lvm -> Interno"], "candidate": {}}
        adopted = dict(record(), adopted=True)
        with (patch.object(reconcile, "propose", return_value=proposal) as proposed,
              patch.object(reconcile, "commit_locked", return_value=adopted) as committed,
              patch.object(update_current.instances, "command", return_value=b"fresh config\n"),
              patch.object(update_current, "msg_ok"), patch.object(update_current, "msg_info2") as listed,
              patch.object(update_current.transaction, "log")):
            result = update_current.adopt_proxmox_changes(record(), b"old config\n", 106)
        proposed.assert_called_once()
        committed.assert_called_once_with(update_current.instances.ROOT, 106, proposal)
        self.assertEqual(result, (adopted, b"fresh config\n"))
        listed.assert_called_once_with("mp0: local-lvm -> Interno")

    def test_nothing_to_adopt_leaves_record_and_config_as_they_are(self):
        saved = record()
        with patch.object(reconcile, "propose", return_value=None):
            self.assertEqual(update_current.adopt_proxmox_changes(saved, SAVED, 106), (saved, SAVED))

    def test_stack_members_are_left_to_their_stack(self):
        member = dict(record(), stack_member={"primary_vmid": 105})
        with patch.object(reconcile, "propose") as proposed:
            self.assertEqual(update_current.adopt_proxmox_changes(member, SAVED, 106), (member, SAVED))
        proposed.assert_not_called()

    def test_the_update_runs_the_adoption_and_a_modify_proposal_does_not(self):
        source = (ROOT / "remote" / "oci_update_current.py").read_text()
        body = source[source.index("def update("):]
        self.assertIn("if operation == 'update':\n", body)
        self.assertLess(body.index("adopt_proxmox_changes(record, config, vmid)"),
                        body.index("transaction.candidate_contract(record, operation, proposal)"))


if __name__ == "__main__":
    unittest.main()
