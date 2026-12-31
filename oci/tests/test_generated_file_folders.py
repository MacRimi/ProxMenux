"""A generated file may need folders the image does not have. They belong to the
owner of the file: folders of the root of the host are seen as nobody inside an
unprivileged container, which cannot write to them."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

INSTALLER = (Path(__file__).resolve().parents[1] / "remote/install_oci.sh").read_text()
FUNCTION = re.search(r"^prepare_generated_parents\(\) \{\n.*?^\}\n", INSTALLER, re.S | re.M).group(0)
PATH = "/etc/traefik/dynamic/routes.yml"
VOLUME = {"container_path": "/etc/traefik", "type": "managed-volume"}


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq are needed")
class GeneratedFileFolderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "rootfs"
        (self.root / "etc/traefik").mkdir(parents=True)
        self.deployment = Path(folder.name) / "deployment.json"

    def prepare(self, *mounts, path=PATH, root_uid="100000", owner="100000:100000", found="0:0"):
        """The folders given a new owner. chown and stat are replaced: a test
        does not run as root."""
        self.deployment.write_text(json.dumps({"mounts": list(mounts)}))
        script = f'''set -u
chown() {{ shift; local owner=$1; shift; printf '%s\\n' "${{@/#/$owner }}"; }}
stat() {{ printf '%s\\n' "$FOUND"; }}
oci_log() {{ :; }}
{FUNCTION}
prepare_generated_parents "$1" "$2" "$1$2" "$3"'''
        done = subprocess.run(["bash", "-c", script, "bash", str(self.root), path, owner], text=True,
                              capture_output=True, check=False, env={
                                  **os.environ, "HOST_ROOT_UID": root_uid, "FOUND": found,
                                  "DEPLOYMENT_FILE": str(self.deployment)})
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return [line.replace(str(self.root), "") for line in done.stdout.splitlines()]

    def test_new_folders_belong_to_the_owner_of_the_file(self):
        self.assertEqual(self.prepare(VOLUME), ["100000:100000 /etc/traefik/dynamic"])
        self.assertTrue((self.root / "etc/traefik/dynamic").is_dir())
        self.assertEqual(self.prepare(path="/opt/app/conf/a.yml", owner="101000:101000"),
                         ["101000:101000 /opt", "101000:101000 /opt/app", "101000:101000 /opt/app/conf"])

    def test_a_folder_left_to_the_root_of_the_host_is_corrected_in_a_managed_volume(self):
        (self.root / "etc/traefik/dynamic").mkdir()
        self.assertEqual(self.prepare(VOLUME), ["100000:100000 /etc/traefik/dynamic"])

    def test_any_other_folder_keeps_its_owner(self):
        (self.root / "etc/traefik/dynamic").mkdir()
        self.assertEqual(self.prepare(VOLUME, found="101000:101000"), [])
        self.assertEqual(self.prepare(VOLUME, root_uid="0", owner="0:0"), [])
        self.assertEqual(self.prepare(), [])
        for other in ({"type": "host-bind"}, {"idmap": "u:0:0:1"}, {"read_only": True}):
            with self.subTest(other):
                self.assertEqual(self.prepare({**VOLUME, **other}), [])
        # The most specific mount decides.
        self.assertEqual(self.prepare(VOLUME, {"container_path": "/etc/traefik/dynamic", "type": "host-bind"}), [])

    def test_the_folders_are_prepared_before_the_file_is_kept_or_written(self):
        step = INSTALLER[INSTALLER.index("generated_count=$(jq"):INSTALLER.index("generated_created=$((generated_created + 1))")]
        self.assertLess(step.index("prepare_generated_parents"), step.index("Keeping the existing persistent file"))
        self.assertNotIn("install -D", step)


if __name__ == "__main__":
    unittest.main()
