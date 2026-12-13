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
import unittest.mock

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


def skipped(volumes, mounts=()):
    """An installation that left out a path its recipe let it skip."""
    result = record(volumes, mounts)
    result["template"]["container_contract"]["volumes"] = [
        {"container_path": "/transcode", "installation_choice": ["managed-volume", "skip"]}]
    return result


class PathsLeftOut(unittest.TestCase):
    def test_a_path_left_out_that_the_image_declares_is_carried(self):
        plex = skipped(["/config", "/transcode"], mounts=["/config"])
        self.assertEqual(transaction.carried_rootfs_paths(plex, plex["deployment"]), ["/transcode"])

    def test_a_path_stated_without_data_is_still_not_carried(self):
        plex = skipped(["/config", "/transcode"], mounts=["/config"])
        plex["template"]["proxmox"]["installer_profile"]["non_persistent_image_volumes"] = ["/transcode"]
        self.assertEqual(transaction.carried_rootfs_paths(plex, plex["deployment"]), [])

    def test_a_mount_added_on_it_is_not_refused_and_nothing_is_carried_under_it(self):
        plex = skipped(["/config", "/transcode"], mounts=["/config"])
        desired = {"mounts": [{"container_path": "/config"}, {"container_path": "/transcode"}]}
        self.assertEqual(transaction.carried_rootfs_paths(plex, desired), [])

    def test_a_stack_member_is_not_refused_here(self):
        plex = skipped(["/config", "/transcode"], mounts=["/config"])
        self.assertEqual(transaction.carried_rootfs_paths(plex, plex["deployment"], coordinated={"stack": 1}), [])

    def test_a_stack_refuses_only_a_path_left_out_that_holds_data(self):
        import contextlib
        plex = skipped(["/config", "/transcode"], mounts=["/config"])
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(Path(root, "transcode"))

            @contextlib.contextmanager
            def container_root(vmid, mount_stopped=True):
                yield Path(root)
            with unittest.mock.patch("oci_carried_record.container_root", container_root):
                self.assertEqual(transaction.skipped_paths_with_data(900, plex), [])
                Path(root, "transcode", "segment.ts").write_bytes(b"x")
                self.assertEqual(transaction.skipped_paths_with_data(900, plex), ["/transcode"])
                # A path the image does not declare is not asked.
                plex["observed"]["image"]["defaults"]["Volumes"] = {"/config": {}}
                self.assertEqual(transaction.skipped_paths_with_data(900, plex), [])


    def room(self, plex, desired, files=()):
        import contextlib
        with tempfile.TemporaryDirectory() as root:
            for name, content in files:
                Path(root, name).parent.mkdir(parents=True, exist_ok=True)
                if content is None:
                    Path(root, name).symlink_to(root)
                else:
                    Path(root, name).write_bytes(content)

            @contextlib.contextmanager
            def container_root(vmid, mount_stopped=True):
                yield Path(root)
            with unittest.mock.patch("oci_carried_record.container_root", container_root):
                carried = transaction.carried_rootfs_paths(plex, desired)
                return transaction.rootfs_carry_room(900, plex, desired, carried)

    def test_the_room_of_the_carried_content_is_measured_before_stopping(self):
        plex = skipped(["/config", "/transcode"], mounts=["/config"])
        self.assertEqual(self.room(plex, plex["deployment"]), 0)
        room = self.room(plex, plex["deployment"], [("transcode/segment.ts", b"x" * 5000)])
        self.assertGreaterEqual(room, 5000)
        self.assertLess(room, 5000 + 4096)

    def test_a_carried_path_behind_a_link_stops_before_anything_is_stopped(self):
        tor = record(["/var/run/tor"])
        with self.assertRaisesRegex(ValueError, "/var/run/tor"):
            self.room(tor, tor["deployment"], [("var/run", None)])

    def test_a_mount_added_on_a_path_left_out_that_holds_data_is_refused(self):
        plex = skipped(["/config", "/transcode"], mounts=["/config"])
        desired = {"mounts": [{"container_path": "/config"}, {"container_path": "/transcode"}]}
        self.assertEqual(self.room(plex, desired), 0)
        with self.assertRaisesRegex(ValueError, "/transcode"):
            self.room(plex, desired, [("transcode/segment.ts", b"x")])

    def test_the_update_counts_that_room_where_the_backup_goes(self):
        import inspect
        source = inspect.getsource(transaction.apply)
        self.assertLess(source.index("rootfs_carry_room("), source.index("work_backup.locate("))
        self.assertIn("work_backup.locate(directory, [vmid], record, vmid, carry_room)", source)
        self.assertLess(source.index("work_backup.locate("), source.index("stop(vmid, record['deployment']"))

    def test_the_stack_asks_before_stopping_anything(self):
        import inspect
        import oci_stack_native
        source = inspect.getsource(oci_stack_native.NativeAdapter.prepare)
        self.assertLess(source.index("skipped_paths_with_data"), source.index("layer_paths.prepare"))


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

    def test_the_size_counts_each_file_and_does_not_follow_links(self):
        tor = self.old / "var" / "lib" / "tor"
        (tor / "keys").mkdir(parents=True)
        (tor / "keys" / "secret_id_key").write_bytes(b"k" * 1000)
        outside = self.folder / "host"
        outside.mkdir()
        (outside / "big").write_bytes(b"h" * 100000)
        (tor / "host").symlink_to(outside)
        (tor / "file-link").symlink_to(outside / "big")
        size = carry.size(self.old, ["/var/lib/tor", "/var/lib/missing"])
        # tor, keys, the key file (a header and two blocks) and the two links.
        self.assertEqual(size, 512 * 7)
        (self.old / "etc").mkdir()
        (self.old / "etc" / "single").write_bytes(b"s")
        self.assertEqual(carry.size(self.old, ["/etc/single"]), 1024)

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
