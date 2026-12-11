"""An application installed when its recipe left a data path of the image in
the rootfs (Tor, Whoogle, Kanboard or Chrony from 1.2.7) is updated with that
content carried into the new container, as Docker keeps the anonymous volumes
of a container it recreates, instead of being refused."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402
import oci_rootfs_carry as carry  # noqa: E402


def record(volumes, mounts=(), non_persistent=None):
    profile = {"non_persistent_image_volumes": non_persistent} if non_persistent else {}
    return {"template": {"proxmox": {"installer_profile": profile}, "container_contract": {"volumes": []}},
            "deployment": {"mounts": [{"container_path": path} for path in mounts], "environment": []},
            "observed": {"image": {"defaults": {"Volumes": {path: {} for path in volumes}, "Env": []}}}}


class WhatIsCarried(unittest.TestCase):
    def test_tor_from_1_2_7_carries_its_keys(self):
        tor = record(["/var/lib/tor"])
        self.assertEqual(transaction.carried_rootfs_paths(tor, tor["deployment"]), ["/var/lib/tor"])

    def test_paths_on_a_mount_or_stated_without_data_are_not_carried(self):
        kanboard = record(["/etc/nginx/ssl", "/var/www/app/data"], mounts=["/var/www/app/data"])
        self.assertEqual(transaction.carried_rootfs_paths(kanboard, kanboard["deployment"]), ["/etc/nginx/ssl"])
        chrony = record(["/etc/chrony", "/var/lib/chrony"], non_persistent=["/etc/chrony", "/var/lib/chrony"])
        self.assertEqual(transaction.carried_rootfs_paths(chrony, chrony["deployment"]), [])

    def test_a_stack_member_keeps_the_refusal(self):
        tor = record(["/var/lib/tor"])
        with self.assertRaisesRegex(ValueError, "/var/lib/tor"):
            transaction.carried_rootfs_paths(tor, tor["deployment"], coordinated={"stack": 1})
        clean = record(["/data"], mounts=["/data"])
        self.assertEqual(transaction.carried_rootfs_paths(clean, clean["deployment"], coordinated={"stack": 1}), [])

    def test_a_new_mount_over_the_path_is_refused_because_it_would_hide_the_content(self):
        tor = record(["/var/lib/tor"])
        with self.assertRaisesRegex(ValueError, "/var/lib/tor"):
            transaction.carried_rootfs_paths(tor, {"mounts": [{"container_path": "/var/lib/tor"}]})
        with self.assertRaisesRegex(ValueError, "/var/lib/tor"):
            transaction.carried_rootfs_paths(tor, {"mounts": [{"container_path": "/var/lib"}]})


def gnu_tar():
    try:
        return b"GNU tar" in subprocess.run(["tar", "--version"], capture_output=True).stdout
    except OSError:
        return False


class Content(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.old, self.new = self.folder / "old", self.folder / "new"
        for root in (self.old, self.new):
            (root / "var" / "lib").mkdir(parents=True)

    def test_missing_paths_and_empty_folders_are_left_to_the_new_image(self):
        (self.old / "var" / "lib" / "chrony").mkdir()
        archive = self.folder / "carry.tar"
        self.assertEqual(carry.save(self.old, ["/var/lib/chrony", "/var/lib/tor"], archive), [])
        self.assertFalse(archive.exists())

    def test_a_link_on_the_way_is_not_followed(self):
        outside = self.folder / "host"
        outside.mkdir()
        (outside / "secret").write_text("host")
        (self.old / "etc").symlink_to(outside)
        with self.assertRaises(ValueError):
            carry.kept(self.old, "/etc/secret")
        (self.old / "var" / "lib" / "tor").symlink_to(outside)
        with self.assertRaises(ValueError):
            carry.kept(self.old, "/var/lib/tor")

    def test_the_new_image_with_a_link_on_the_way_is_refused(self):
        (self.new / "etc").symlink_to(self.folder)
        with self.assertRaises(ValueError):
            carry.restore(self.new, self.folder / "unused.tar", ["/etc/nginx/ssl"])

    @unittest.skipUnless(gnu_tar(), "GNU tar")
    def test_the_content_replaces_what_the_new_image_ships(self):
        tor = self.old / "var" / "lib" / "tor"
        (tor / "keys").mkdir(parents=True)
        (tor / "keys" / "secret_id_key").write_text("identity")
        os.chmod(tor / "keys", 0o700)
        (self.new / "var" / "lib" / "tor").mkdir()
        (self.new / "var" / "lib" / "tor" / "image-default").write_text("default")
        archive = self.folder / "carry.tar"
        self.assertEqual(carry.save(self.old, ["/var/lib/tor", "/etc/nginx/ssl"], archive), ["/var/lib/tor"])
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        carry.restore(self.new, archive, ["/var/lib/tor"])
        result = self.new / "var" / "lib" / "tor"
        self.assertEqual((result / "keys" / "secret_id_key").read_text(), "identity")
        self.assertEqual((result / "keys").stat().st_mode & 0o777, 0o700)
        self.assertFalse((result / "image-default").exists())

    @unittest.skipUnless(gnu_tar(), "GNU tar")
    def test_a_missing_parent_in_the_new_image_is_created(self):
        (self.old / "etc" / "nginx" / "ssl").mkdir(parents=True)
        (self.old / "etc" / "nginx" / "ssl" / "server.crt").write_text("cert")
        archive = self.folder / "carry.tar"
        carry.save(self.old, ["/etc/nginx/ssl"], archive)
        carry.restore(self.new, archive, ["/etc/nginx/ssl"])
        self.assertEqual((self.new / "etc" / "nginx" / "ssl" / "server.crt").read_text(), "cert")


class Installer(unittest.TestCase):
    def test_the_content_is_put_back_before_anything_is_prepared_or_started(self):
        script = (ROOT / "remote" / "install_oci.sh").read_text()
        restored = script.index("\nrestore_carried_rootfs\n")
        self.assertLess(restored, script.index('\nprepare_managed_format_directories "/var/lib/lxc/'))
        self.assertLess(restored, script.index("\napply_own_address\n"))
        self.assertLess(restored, script.index('translate "Starting the container..."'))


if __name__ == "__main__":
    unittest.main()
