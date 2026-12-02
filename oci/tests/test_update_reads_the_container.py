"""An update reads the disks of the container as they are now and keeps them,
instead of refusing what the user changed in Proxmox: a disk moved to another
storage or grown, a host directory changed or made read-only, a mount point
added or an extra one removed. Missing required data is still refused."""

import copy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402

TEMPLATE = {"container_contract": {"volumes": [{"container_path": "/home/node/.n8n", "required": True}]}}
DEPLOYMENT = {
    "rootfs": {"storage": "local-lvm", "size_gb": 8},
    "mounts": [
        {"type": "managed-volume", "container_path": "/home/node/.n8n", "source": "local-lvm", "size_gb": 16,
         "backup": True, "read_only": False},
        {"type": "host-bind", "container_path": "/media", "source": "/mnt/pve/nas/", "backup": False,
         "read_only": False, "custom": True},
    ],
}
CONFIG = (b"rootfs: local-lvm:vm-106-disk-0,size=8G\n"
          b"mp0: local-lvm:vm-106-disk-1,mp=/home/node/.n8n,backup=1,size=16G\n"
          b"mp1: /mnt/pve/nas/,mp=/media,backup=0\n")


def contracts():
    record = {"template": copy.deepcopy(TEMPLATE), "deployment": copy.deepcopy(DEPLOYMENT)}
    return record, copy.deepcopy(record)


class UpdateReadsTheContainer(unittest.TestCase):
    def adopt(self, config, change=None):
        record, candidate = contracts()
        if change:
            change(candidate["deployment"])
        transaction.adopt_container_disks(record, candidate, config)
        return record["deployment"], candidate["deployment"]

    def mount(self, deployment, target):
        return next(m for m in deployment["mounts"] if m["container_path"] == target)

    def test_nothing_changes_when_the_container_matches_the_record(self):
        saved, wanted = self.adopt(CONFIG)
        self.assertEqual(saved, DEPLOYMENT)
        self.assertEqual(wanted, DEPLOYMENT)

    def test_disks_moved_to_another_storage_are_kept_where_they_are(self):
        # The n8n of the report: rootfs and data volume moved to "Interno".
        config = (b"rootfs: Interno:106/vm-106-disk-0.raw,size=8G\n"
                  b"mp0: Interno:106/vm-106-disk-1.raw,mp=/home/node/.n8n,backup=1,size=16G\n"
                  b"mp1: /mnt/pve/nas/,mp=/media,backup=0\n")
        saved, wanted = self.adopt(config)
        for deployment in (saved, wanted):
            self.assertEqual(deployment["rootfs"], {"storage": "Interno", "size_gb": 8})
            self.assertEqual(self.mount(deployment, "/home/node/.n8n")["source"], "Interno")

    def test_grown_disks_keep_their_new_size(self):
        config = CONFIG.replace(b"vm-106-disk-0,size=8G", b"vm-106-disk-0,size=12G") \
                       .replace(b"backup=1,size=16G", b"backup=1,size=32G")
        saved, _ = self.adopt(config)
        self.assertEqual(saved["rootfs"]["size_gb"], 12)
        self.assertEqual(self.mount(saved, "/home/node/.n8n")["size_gb"], 32)

    def test_a_host_directory_changed_or_made_read_only_in_proxmox_is_kept(self):
        config = CONFIG.replace(b"mp1: /mnt/pve/nas/,mp=/media,backup=0",
                                b"mp1: /mnt/pve/nas2/media,mp=/media,backup=0,ro=1")
        saved, wanted = self.adopt(config)
        for deployment in (saved, wanted):
            media = self.mount(deployment, "/media")
            self.assertEqual((media["source"], media["read_only"]), ("/mnt/pve/nas2/media", True))

    def test_the_trailing_slash_of_a_saved_directory_is_not_a_change(self):
        config = CONFIG.replace(b"mp1: /mnt/pve/nas/,", b"mp1: /mnt/pve/nas,")
        saved, _ = self.adopt(config)
        self.assertEqual(self.mount(saved, "/media")["source"], "/mnt/pve/nas/")

    def test_a_mount_point_added_in_proxmox_becomes_an_extra_path(self):
        config = CONFIG + b"mp2: /mnt/pve/backups,mp=/backups,backup=0,ro=1\n" \
                          b"mp3: local-lvm:vm-106-disk-2,mp=/cache,backup=1,size=4G\n"
        saved, wanted = self.adopt(config)
        for deployment in (saved, wanted):
            self.assertEqual(self.mount(deployment, "/backups"),
                             {"container_path": "/backups", "type": "host-bind", "source": "/mnt/pve/backups",
                              "read_only": True, "custom": True, "create_if_missing": False, "backup": False,
                              "size_gb": None})
            cache = self.mount(deployment, "/cache")
            self.assertEqual((cache["type"], cache["source"], cache["size_gb"], cache["backup"]),
                             ("managed-volume", "local-lvm", 4, True))

    def test_an_extra_path_removed_in_proxmox_stays_removed(self):
        config = b"\n".join(line for line in CONFIG.split(b"\n") if not line.startswith(b"mp1"))
        saved, wanted = self.adopt(config)
        for deployment in (saved, wanted):
            self.assertEqual([m["container_path"] for m in deployment["mounts"]], ["/home/node/.n8n"])

    def test_a_missing_required_volume_is_left_for_the_checks_to_refuse(self):
        config = b"\n".join(line for line in CONFIG.split(b"\n") if not line.startswith(b"mp0"))
        saved, _ = self.adopt(config)
        self.assertIn("/home/node/.n8n", [m["container_path"] for m in saved["mounts"]])

    def test_what_modify_asks_for_wins_over_what_proxmox_has(self):
        config = CONFIG.replace(b"mp1: /mnt/pve/nas/,mp=/media,backup=0", b"mp1: /mnt/pve/nas/,mp=/media,backup=0,ro=1")
        saved, wanted = self.adopt(config, lambda d: self.mount(d, "/media").update(source="/mnt/pve/other"))
        self.assertEqual(self.mount(saved, "/media")["read_only"], True)
        # Modify changed the source; the read-only flag it did not touch follows Proxmox.
        self.assertEqual((self.mount(wanted, "/media")["source"], self.mount(wanted, "/media")["read_only"]),
                         ("/mnt/pve/other", True))

    def test_adopting_twice_changes_nothing_more(self):
        config = CONFIG.replace(b"local-lvm:vm-106-disk-1", b"Interno:106/vm-106-disk-1.raw") + \
            b"mp2: /mnt/pve/backups,mp=/backups,backup=0\n"
        record, candidate = contracts()
        transaction.adopt_container_disks(record, candidate, config)
        once = copy.deepcopy((record, candidate))
        transaction.adopt_container_disks(record, candidate, config)
        self.assertEqual((record, candidate), once)

    def test_disk_changes_are_no_longer_refused_as_changes_outside_proxmenux(self):
        record = {"installation_id": "id", "observed": {"config": CONFIG.decode(), "config_sha256": "old"}}
        moved = CONFIG.replace(b"local-lvm:vm-106-disk-0,size=8G", b"Interno:106/vm-106-disk-0.raw,size=10G") \
                      .replace(b"local-lvm:vm-106-disk-1", b"Interno:106/vm-106-disk-1.raw") + \
            b"unused0: local-lvm:vm-106-disk-9\n"
        self.assertEqual(transaction.external_changes(record, moved), {})

    def test_sizes_are_read_in_whole_gib(self):
        for size, gib in (("8G", 8), ("512M", 1), ("1536M", 2), ("1T", 1024), ("2.5G", 3), ("", None)):
            with self.subTest(size=size):
                self.assertEqual(transaction.disk_size_gb({"size": size}), gib)


if __name__ == "__main__":
    unittest.main()
