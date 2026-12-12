"""After a restore, the root of every managed volume gets back the owner and
mode the backup recorded, also for a recipe that does not prepare its
volumes: n8n runs as node (1000), and a root that Proxmox handed to root made
it stop right after the recovery started it."""

import gzip
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402

DEPLOYMENT = {"security": {"unprivileged": True}, "environment": [], "mounts": [
    {"type": "managed-volume", "container_path": "/home/node/.n8n", "backup": True},
    {"type": "managed-volume", "container_path": "/cache", "backup": True, "read_only": True},
    {"type": "managed-volume", "container_path": "/mapped", "backup": True, "idmap": "u 0 100000 65536"},
    {"type": "host-bind", "container_path": "/media", "source": "/mnt/media"},
]}


def backup(path, entries):
    """A vzdump-like archive: directories of the container with its own IDs."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, uid, gid, mode in entries:
            info = tarfile.TarInfo(name)
            info.type, info.uid, info.gid, info.mode = tarfile.DIRTYPE, uid, gid, mode
            archive.addfile(info)
        info = tarfile.TarInfo("./home/node/.n8n/config")
        payload = b"{}"
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    Path(path).write_bytes(gzip.compress(data.getvalue()))


ENTRIES = [("./", 0, 0, 0o755), ("./home/node/.n8n/", 1000, 1000, 0o750), ("./cache/", 1000, 1000, 0o700),
           ("./mapped/", 1000, 1000, 0o700), ("./media/", 1000, 1000, 0o700)]


class RestoredOwnersFromBackup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = Path(self.tmp.name, "vzdump-lxc-106.tar.gz")
        backup(self.archive, ENTRIES)

    def test_the_backup_gives_the_owner_of_each_managed_volume(self):
        owners = transaction.archived_volume_owners(self.archive, "gzip", DEPLOYMENT)
        # Volumes with their own ID mapping keep theirs and are not read.
        self.assertEqual(owners, {"/home/node/.n8n": (1000, 1000, 0o750), "/cache": (1000, 1000, 0o700)})

    def test_a_volume_without_a_recipe_preparation_gets_its_owner_back(self):
        rootfs = Path(self.tmp.name, "rootfs")
        for name in ("home/node/.n8n", "cache", "mapped", "media"):
            (rootfs / name).mkdir(parents=True)
        archived = transaction.archived_volume_owners(self.archive, "gzip", DEPLOYMENT)
        with patch.object(transaction.os, "chown") as chown, patch.object(transaction.os, "chmod") as chmod:
            transaction.restore_volume_owners(rootfs, DEPLOYMENT, {}, b"arch: amd64\n", archived)
        resolved = rootfs.resolve()
        self.assertEqual({str(c.args[0].relative_to(resolved)): c.args[1:3] for c in chown.call_args_list},
                         {"home/node/.n8n": (101000, 101000)})
        self.assertEqual({str(c.args[0].relative_to(resolved)): c.args[1] for c in chmod.call_args_list},
                         {"home/node/.n8n": 0o750})

    def test_failed_n8n_update_restores_directory_permissions_before_start(self):
        # The old root is gone and pct create could not install the candidate.
        # Run the automatic recovery with a real archive, registry and journal.
        base = Path(self.tmp.name).resolve()
        root = base / "instances"
        journal = root / "106/transactions/op/transaction.json"
        data = base / "106/rootfs/home/node/.n8n"
        identity = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        config = b"mp0: local:vm-106-disk-1,mp=/home/node/.n8n,backup=1,size=8G\n"
        record = {"schema_version": 1, "vmid": 106, "installation_id": identity,
                  "status": "installed", "template": {},
                  "deployment": {"vmid": 106, "rootfs": {"storage": "local"},
                                 "security": {"unprivileged": True},
                                 "mounts": [dict(DEPLOYMENT["mounts"][0], source="local")]},
                  "observed": {"archive_path": "old.tar", "resolved_registry_digest": "sha256:a", "image": {}}}
        transaction.instances.write(journal, {
            "id": "op", "phase": "installing-candidate", "vmid": 106, "record": record, "was_running": True,
            "backup": str(self.archive), "backup_sha256": transaction.filehash(self.archive),
            "backup_compression": "gzip", "before_config": config.decode()})
        transaction.instances.write(transaction.instances.location(root, 106), dict(
            record, status="updating", transaction_id="op", pending_transaction=str(journal)))

        def local_path(path):
            if path == "/var/lib/lxc":
                return base
            if path == "/etc/pve/lxc/106.conf":
                return base / "absent.conf"
            return Path(path)

        def run(*cmd):
            if cmd[:2] == ("pvesh", "get"):
                return b"[]"
            if cmd[:2] == ("gzip", "-t"):
                gzip.decompress(Path(cmd[2]).read_bytes())
            elif cmd[:2] == ("pct", "restore"):
                # Model a reformatted root while the archived config comes back intact.
                data.mkdir(parents=True, mode=0o700)
                with tarfile.open(cmd[3]) as saved:
                    (data / "config").write_bytes(saved.extractfile("./home/node/.n8n/config").read())
            elif cmd[:2] == ("pct", "status"):
                return b"status: stopped"
            elif cmd[:2] == ("pct", "start"):
                chown.assert_called_once_with(data, 101000, 101000, follow_symlinks=False)
                self.assertEqual(data.stat().st_mode & 0o777, 0o750)
                self.assertEqual((data / "config").read_bytes(), b"{}")
            else:
                self.assertIn(cmd[:2], (("pct", "mount"), ("pct", "unmount")))
            return b""

        with (patch.object(transaction, "Path", side_effect=local_path),
              patch.object(transaction, "run", side_effect=run) as commands,
              patch.object(transaction, "owned", return_value=config),
              patch.object(transaction.os, "chown") as chown,
              patch.object(transaction.instances, "observe", return_value=record["observed"]),
              patch.object(transaction.runtime_settings, "restore"),
              patch.object(transaction.public_routes, "restore"),
              patch.object(transaction.usb_passthrough, "write_rules"),
              patch.object(transaction, "healthcheck", return_value=None),
              patch.object(transaction, "discard_stage", return_value=True),
              patch.object(transaction, "log") as logged):
            self.assertTrue(transaction.recover_failed_update(root, journal), logged.call_args)
        self.assertIn(("pct", "start", "106"), [c.args for c in commands.call_args_list])
        self.assertEqual(json.loads(journal.read_text())["phase"], "rolled-back")
        current = transaction.instances.read(root, 106)
        self.assertEqual((current["status"], current["recovered_transaction"]), ("installed", "op"))
        self.assertNotIn("pending_transaction", current)

    def test_an_unreadable_or_missing_backup_changes_nothing(self):
        self.assertEqual(transaction.archived_volume_owners(None, "zstd", DEPLOYMENT), {})
        broken = Path(self.tmp.name, "broken.tar.gz")
        broken.write_bytes(b"not an archive")
        self.assertEqual(transaction.archived_volume_owners(broken, "gzip", DEPLOYMENT), {})

    def test_ids_outside_the_container_range_are_not_applied(self):
        rootfs = Path(self.tmp.name, "rootfs")
        (rootfs / "home/node/.n8n").mkdir(parents=True)
        with patch.object(transaction.os, "chown") as chown, patch.object(transaction.os, "chmod"):
            transaction.restore_volume_owners(rootfs, DEPLOYMENT, {}, b"", {"/home/node/.n8n": (70000, 1000, 0o750)})
        chown.assert_not_called()


if __name__ == "__main__":
    unittest.main()
