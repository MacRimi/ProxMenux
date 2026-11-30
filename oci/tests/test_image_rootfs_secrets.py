"""A secret an image generated in its root filesystem, outside any volume,
reaches the rebuilt container as a variable, so sessions and data encrypted
with it survive the update (Open WebUI's WEBUI_SECRET_KEY)."""
import contextlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]
import oci_carried_record  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402

KEY = "/app/backend/.webui_secret_key"


def candidate(environment=(), mounts=("/app/backend/data",), reference="ghcr.io/open-webui/open-webui:main"):
    repository = reference.rsplit(":", 1)[0]
    return {"template": {"container_contract": {"image": {"reference": reference, "repository": repository}}},
            "deployment": {"environment": [dict(item) for item in environment],
                           "mounts": [{"container_path": path} for path in mounts]}}


class ImageRootfsSecrets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.rootfs = Path(self.tmp.name)
        (self.rootfs / "app/backend/data").mkdir(parents=True)
        (self.rootfs / "app/backend/.webui_secret_key").write_text("c2VjcmV0LWtleS0xMjM0\n")
        patcher = patch.object(oci_carried_record, "container_root",
                               side_effect=lambda vmid: contextlib.nullcontext(self.rootfs))
        patcher.start()
        self.addCleanup(patcher.stop)

    def carry(self, wanted, config="arch: amd64\n"):
        return transaction.carry_image_secrets(4021, wanted, config)

    def test_the_generated_key_becomes_a_secret_variable(self):
        wanted = candidate([{"name": "WEBUI_SECRET_KEY", "value": "", "sensitive": False}])
        self.assertEqual(self.carry(wanted), ["WEBUI_SECRET_KEY"])
        self.assertEqual(wanted["deployment"]["environment"],
                         [{"name": "WEBUI_SECRET_KEY", "value": "c2VjcmV0LWtleS0xMjM0", "sensitive": True}])

    def test_a_key_already_set_is_never_replaced(self):
        wanted = candidate([{"name": "WEBUI_SECRET_KEY", "value": "mine", "sensitive": True}])
        self.assertEqual(self.carry(wanted), [])
        self.assertEqual(wanted["deployment"]["environment"][0]["value"], "mine")
        wanted = candidate()
        self.assertEqual(self.carry(wanted, "lxc.environment.runtime: WEBUI_SECRET_KEY=set-in-proxmox\n"), [])
        self.assertEqual(self.carry(wanted, "env: PORT=8080\0WEBUI_SECRET_KEY=set-in-proxmox\n"), [])

    def test_an_empty_image_default_does_not_count_as_set(self):
        wanted = candidate()
        self.assertEqual(self.carry(wanted, "env: PORT=8080\0WEBUI_SECRET_KEY=\0DOCKER=true\n"), ["WEBUI_SECRET_KEY"])

    def test_missing_unsafe_or_odd_files_change_nothing(self):
        key = self.rootfs / "app/backend/.webui_secret_key"
        key.unlink()
        self.assertEqual(self.carry(candidate()), [])
        outside = self.rootfs / "outside"
        outside.write_text("leak")
        os.symlink(outside, key)
        self.assertEqual(self.carry(candidate()), [])
        key.unlink()
        key.write_text("two\nlines")
        self.assertEqual(self.carry(candidate()), [])

    def test_a_linked_parent_directory_is_not_followed(self):
        backend = self.rootfs / "app/backend"
        real = self.rootfs / "real-backend"
        backend.rename(real)
        os.symlink(real, backend)
        self.assertEqual(self.carry(candidate()), [])

    def test_other_images_and_kept_volumes_are_left_alone(self):
        self.assertEqual(self.carry(candidate(reference="ghcr.io/example/app:1")), [])
        self.assertEqual(self.carry(candidate(mounts=("/app/backend",))), [])

    def test_an_unreadable_container_changes_nothing(self):
        with patch.object(oci_carried_record, "container_root",
                          side_effect=lambda vmid: contextlib.nullcontext(None)):
            wanted = candidate()
            self.assertEqual(self.carry(wanted), [])
            self.assertEqual(wanted["deployment"]["environment"], [])

    def test_the_repository_is_read_from_a_digest_or_tag_reference(self):
        for reference in ("ghcr.io/open-webui/open-webui:latest", "ghcr.io/open-webui/open-webui@sha256:" + "a" * 64,
                          "GHCR.io/Open-WebUI/open-webui:cuda"):
            with self.subTest(reference=reference):
                template = {"container_contract": {"image": {"reference": reference}}}
                self.assertEqual(transaction.image_repository(template), "ghcr.io/open-webui/open-webui")


if __name__ == "__main__":
    unittest.main()
