"""Installations made with 1.2.8 that later checks refused (issue #758): a
host directory saved with a trailing slash, and the /transcode volume Plex's
image declares for its temporary files, which its saved recipe did not state."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_host_mounts as host_mounts  # noqa: E402
import oci_installation_state as state  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_stack_native  # noqa: E402
import oci_stack_replay  # noqa: E402

# What a 1.2.8 installation of Plex saved in its record: /transcode could be
# left out, and the user left it out.
PLEX_128 = {"container_contract": {"image": {"reference": "docker.io/plexinc/pms-docker:latest"}, "volumes": [
    {"container_path": "/config", "installation_choice": ["managed-volume", "host-bind"]},
    {"container_path": "/transcode", "installation_choice": ["managed-volume", "host-bind", "skip"]},
    {"container_path": "/data", "installation_choice": ["managed-volume", "host-bind"]}]},
    "proxmox": {"installer_profile": {"volume_preparations": []}}}


class TrailingSlash(unittest.TestCase):
    def test_a_saved_trailing_slash_names_the_same_directory(self):
        self.assertEqual(host_mounts.valid_path("/mnt/pve/Truenas-NFS-Multimedia/"), "/mnt/pve/Truenas-NFS-Multimedia")
        self.assertEqual(host_mounts.valid_path("/data//"), "/data")

    def test_record_and_container_match_with_or_without_the_slash(self):
        self.assertTrue(transaction.same_directory("/mnt/pve/nfs/", "/mnt/pve/nfs"))
        self.assertTrue(transaction.same_directory("/mnt/pve/nfs", "/mnt/pve/nfs/"))
        self.assertFalse(transaction.same_directory("/mnt/pve/nfs", "/mnt/pve/nfs2"))
        self.assertFalse(transaction.same_directory("/", "//"))

    def test_paths_that_were_invalid_still_are(self):
        for value in ("/", "//", "relative/", "/a/../b/", "/a//b", "/with space/", "/a,b/"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                host_mounts.valid_path(value)


class TransientImageVolumes(unittest.TestCase):
    def test_a_volume_the_user_could_leave_out_does_not_block_the_update(self):
        self.assertEqual(state.transient_image_volumes(PLEX_128), {"/transcode"})
        # Left out, it may still hold data: an update carries it (see
        # test_update_carries_rootfs_image_data).
        self.assertEqual(transaction.non_persistent_image_volumes(PLEX_128), set())
        self.assertEqual(transaction.skipped_image_volumes(PLEX_128), {"/transcode"})
        declared = {"/config", "/transcode", "/data"} - state.transient_image_volumes(PLEX_128)
        self.assertEqual(state.unmounted_image_volumes(declared, ["/config", "/data"]), [])

    def test_a_required_volume_left_in_the_rootfs_still_blocks(self):
        declared = {"/config", "/transcode", "/data"} - state.transient_image_volumes(PLEX_128)
        self.assertEqual(state.unmounted_image_volumes(declared, ["/data"]), ["/config"])

    def test_what_a_recipe_states_is_kept(self):
        stated = {"proxmox": {"installer_profile": {"non_persistent_image_volumes": ["/tmp/threadfin"]}}}
        self.assertEqual(state.transient_image_volumes(stated), {"/tmp/threadfin"})
        self.assertEqual(state.transient_image_volumes({}), set())
        self.assertEqual(state.transient_image_volumes(None), set())

    def test_every_update_path_uses_the_same_rule(self):
        for module in (oci_stack_native, oci_stack_replay):
            with self.subTest(module=module.__name__):
                self.assertIs(module.transient_image_volumes, state.transient_image_volumes)


if __name__ == "__main__":
    unittest.main()
