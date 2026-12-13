"""A start command changed in Proxmox survives the update, but a file added
inside the old container does not: the new rootfs is the image. The update
refuses before stopping anything when the program is not in the new image,
and never refuses on a doubt."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]
import oci_runtime as runtime  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402


def _layer(entries):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as layer:
        for name, kind, target in entries:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                layer.addfile(info)
            elif kind == "link":
                info.type, info.linkname = tarfile.SYMTYPE, target
                layer.addfile(info)
            else:
                body = b"#!/bin/sh\n"
                info.size, info.mode = len(body), 0o755
                layer.addfile(info, io.BytesIO(body))
    return data.getvalue()


def _blob(archive, data):
    digest = hashlib.sha256(data).hexdigest()
    info = tarfile.TarInfo(f"blobs/sha256/{digest}")
    info.size = len(data)
    archive.addfile(info, io.BytesIO(data))
    return f"sha256:{digest}", len(data)


def build(path, layers, cmd=("bash", "start.sh"), compression="plain"):
    with tarfile.open(path, "w") as archive:
        descriptors, diff_ids = [], []
        for entries in layers:
            raw = _layer(entries)
            diff_ids.append("sha256:" + hashlib.sha256(raw).hexdigest())
            if compression == "zstd":
                data = subprocess.run(["zstd", "-q", "-c"], input=raw, capture_output=True, check=True).stdout
                media = "application/vnd.oci.image.layer.v1.tar+zstd"
            else:
                data, media = raw, "application/vnd.oci.image.layer.v1.tar"
            digest, size = _blob(archive, data)
            descriptors.append({"mediaType": media, "digest": digest, "size": size})
        config = {"architecture": "amd64", "os": "linux", "config": {"Cmd": list(cmd), "WorkingDir": "/app/backend"},
                  "rootfs": {"type": "layers", "diff_ids": diff_ids}}
        config_digest, config_size = _blob(archive, json.dumps(config).encode())
        manifest = {"schemaVersion": 2, "config": {"digest": config_digest, "size": config_size}, "layers": descriptors}
        manifest_digest, manifest_size = _blob(archive, json.dumps(manifest).encode())
        index = json.dumps({"schemaVersion": 2, "manifests": [{"digest": manifest_digest, "size": manifest_size}]}).encode()
        info = tarfile.TarInfo("index.json")
        info.size = len(index)
        archive.addfile(info, io.BytesIO(index))


# A merged-/usr image like Open WebUI's: /bin is a link to usr/bin.
BASE = [("bin", "link", "usr/bin"), ("usr/bin", "dir", ""), ("usr/bin/bash", "file", ""),
        ("app/backend/start.sh", "file", ""), ("usr/local/bin/tool", "file", ""),
        ("./etc/alternatives/sh", "link", "/usr/bin/bash")]
REMOVE_TOOL = [("usr/local/bin/.wh.tool", "file", "")]
SSHD = "/usr/local/bin/sshd-entrypoint.sh"


def candidate(mounts=()):
    return {"deployment": {"mounts": [{"container_path": path} for path in mounts]}}


class StartCommandCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = Path(self.tmp.name, "image.tar")
        build(self.archive, [BASE, REMOVE_TOOL])

    def test_a_file_added_inside_the_old_container_is_reported(self):
        self.assertEqual(runtime.missing_start_file(self.archive, SSHD), SSHD)

    def test_programs_of_the_image_are_found_through_its_links(self):
        for command in ("/bin/bash start.sh", "/usr/bin/bash", "/etc/alternatives/sh -c true",
                        "/app/backend/start.sh", "/bin/../bin/bash"):
            with self.subTest(command=command):
                self.assertIsNone(runtime.missing_start_file(self.archive, command))

    def test_a_file_removed_by_a_later_layer_is_missing(self):
        self.assertEqual(runtime.missing_start_file(self.archive, "/usr/local/bin/tool"), "/usr/local/bin/tool")

    def test_relative_or_unreadable_commands_never_block(self):
        for command in ("bash start.sh", "tini -- /bin/sh -c x", "", "/broken 'quote"):
            with self.subTest(command=command):
                self.assertIsNone(runtime.missing_start_file(self.archive, command))

    def test_a_loop_of_links_is_undecided(self):
        tree = {"a": ("link", "/b"), "b": ("link", "/a")}
        self.assertIsNone(runtime.image_has_file(tree, "/a/x"))

    def test_the_update_refuses_before_stopping_and_says_how_to_fix_it(self):
        record = {"template": {}, "observed": {"archive_path": str(self.archive)}}
        with self.assertRaises(ValueError) as refused:
            transaction.refuse_missing_start_file(4021, self.archive, candidate(), SSHD, record)
        message = str(refused.exception)
        self.assertIn(SSHD, message)
        # The image's own command, which the next operation recognises as
        # following the image; without one the container would boot /sbin/init.
        self.assertIn("pct set 4021 --entrypoint 'bash start.sh'", message)
        self.assertNotIn('--delete entrypoint', message)
        self.assertTrue(transaction.follows_image(record, "bash start.sh"))

    def test_without_the_image_command_no_command_is_guessed(self):
        with self.assertRaises(ValueError) as refused:
            transaction.refuse_missing_start_file(4021, self.archive, candidate(), SSHD,
                                                  {"template": {}, "observed": {"archive_path": None}})
        self.assertNotIn('pct set', str(refused.exception))

    def test_a_file_in_a_kept_volume_or_no_custom_command_passes(self):
        transaction.refuse_missing_start_file(4021, self.archive, candidate(["/usr/local/bin"]), SSHD)
        transaction.refuse_missing_start_file(4021, self.archive, candidate(), None)
        transaction.refuse_missing_start_file(4021, self.archive, candidate(), "/bin/bash start.sh")

    @unittest.skipUnless(shutil.which("zstd"), "zstd not installed")
    def test_zstd_layers_are_read_too(self):
        archive = Path(self.tmp.name, "zstd.tar")
        build(archive, [BASE], compression="zstd")
        self.assertEqual(runtime.missing_start_file(archive, SSHD), SSHD)
        self.assertIsNone(runtime.missing_start_file(archive, "/bin/bash"))


if __name__ == "__main__":
    unittest.main()
