"""Granting an application access to a host directory on ZFS turns on POSIX
ACLs for the datasets under it that do not keep them, and only those."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from proxmenux_oci import host

LISTING = ("tank/media\t/tank/media\toff\n"
           "tank/media/photos\t/tank/media/share/photos\toff\n"
           "tank/media/movies\t/tank/media/movies\toff\n"
           "tank/media/share/acl\t/tank/media/share/acl\tposix\n")


def fake_run(fstype="zfs"):
    def run(command, **_):
        answer = {("findmnt", "FSTYPE"): fstype + "\n", ("findmnt", "SOURCE"): "tank/media\n"}.get(
            (command[0], command[3]) if command[0] == "findmnt" else None, LISTING if command[0] == "zfs" else "")
        return subprocess.CompletedProcess(command, 0, stdout=answer, stderr="")
    return run


class HostHelper(unittest.TestCase):
    def test_the_dataset_of_the_directory_and_those_mounted_inside_it(self):
        with patch.object(host.subprocess, "run", side_effect=fake_run()):
            self.assertEqual(host.zfs_datasets_without_acl("/tank/media/share"), ["tank/media", "tank/media/photos"])

    def test_nothing_off_zfs(self):
        with patch.object(host.subprocess, "run", side_effect=fake_run("ext4")):
            self.assertEqual(host.zfs_datasets_without_acl("/srv/share"), [])


class InstallerShell(unittest.TestCase):
    def test_the_installer_lists_the_same_datasets(self):
        script = (ROOT / "remote/install_oci.sh").read_text()
        start = script.index("zfs_datasets_without_acl() {")
        function = script[start:script.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as temporary:
            bin_dir = Path(temporary)
            (bin_dir / "findmnt").write_text('#!/bin/sh\ncase "$3" in FSTYPE) echo zfs;; SOURCE) echo tank/media;; esac\n')
            (bin_dir / "zfs").write_text("#!/bin/sh\nprintf '%s' '" + LISTING + "'\n")
            for name in ("findmnt", "zfs"):
                os.chmod(bin_dir / name, 0o755)
            result = subprocess.run(["bash", "-c", function + 'zfs_datasets_without_acl /tank/media/share/'],
                                    capture_output=True, text=True,
                                    env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["tank/media", "tank/media/photos"])


if __name__ == "__main__":
    unittest.main()
