"""After a restore, the root of every managed volume gets back the owner and
mode the backup recorded, also for a recipe that does not prepare its
volumes: n8n runs as node (1000), and a root that Proxmox handed to root made
it stop right after the recovery started it."""

import gzip
import io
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
