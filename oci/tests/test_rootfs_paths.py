"""The installer writes into the root filesystem of an image from the host.

A link the image ships is followed inside that filesystem, never out of it."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import oci_rootfs_paths as paths
from test_readonly_volume_preparation import preparation_loop

INSTALLER = ROOT / "remote/install_oci.sh"


def function(name):
    source = INSTALLER.read_text()
    start = source.index(f"{name}() {{")
    return source[start:source.index("\n}\n", start) + 3]


class ResolveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.rootfs = self.base / "rootfs"
        (self.rootfs / "etc").mkdir(parents=True)
        (self.rootfs / "data").mkdir()

    def test_an_absolute_link_stays_inside_the_rootfs(self):
        (self.rootfs / "config").symlink_to("/etc")
        (self.rootfs / "etc" / "hosts").symlink_to("/etc/shadow")
        self.assertEqual(paths.resolve(str(self.rootfs), "/config/app.ini"), str(self.rootfs / "etc" / "app.ini"))
        self.assertEqual(paths.resolve(str(self.rootfs), "/etc/hosts"), str(self.rootfs / "etc" / "shadow"))

    def test_a_relative_link_cannot_climb_out(self):
        (self.rootfs / "data" / "up").symlink_to("../../../..")
        self.assertEqual(paths.resolve(str(self.rootfs), "/data/up/etc/passwd"), str(self.rootfs / "etc" / "passwd"))
        self.assertEqual(paths.resolve(str(self.rootfs), "/../../etc"), str(self.rootfs / "etc"))

    def test_the_last_link_can_be_left_for_the_caller_to_refuse(self):
        (self.rootfs / "config").symlink_to("/etc")
        (self.rootfs / "etc" / "app.ini").symlink_to("/etc/shadow")
        self.assertEqual(paths.resolve(str(self.rootfs), "/config/app.ini", follow_last=False),
                         str(self.rootfs / "etc" / "app.ini"))

    def test_missing_components_are_kept_and_files_and_loops_are_refused(self):
        self.assertEqual(paths.resolve(str(self.rootfs), "/new/dir/file"), str(self.rootfs / "new/dir/file"))
        (self.rootfs / "etc" / "file").write_text("x")
        (self.rootfs / "loop").symlink_to("/loop")
        for path in ("/etc/file/below", "/loop/x", "relative"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                paths.resolve(str(self.rootfs), path)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.rootfs = self.base / "rootfs"
        (self.rootfs / "etc").mkdir(parents=True)
        self.outside = self.base / "host-file"
        self.outside.write_text("host content\n")

    def run_script(self, body, deployment=None, template=None):
        (self.base / "deployment.json").write_text(json.dumps(deployment or {}))
        (self.base / "template.json").write_text(json.dumps(template or {}))
        script = r'''set -Eeuo pipefail
VMID=120; SCRIPT_DIR="$REMOTE"; BRIDGE=vmbr0
DEPLOYMENT_FILE="$BASE/deployment.json"; TEMPLATE_FILE="$BASE/template.json"
HOST_ROOT_UID=100000; HOST_ROOT_GID=100000; HOST_BIND_UID=100000; HOST_BIND_GID=100000
translate() { printf '%s' "$1"; }
die() { printf 'DIE %s\n' "$*"; exit 1; }
oci_log() { printf 'log %s\n' "$*"; }
oci_quiet() { "$@" >/dev/null 2>&1; }
pct() { return 0; }
mount_ct_rootfs() { :; }
host_gateway_address() { printf '10.0.0.1'; }
oci_valid_extra_hostname() { [[ $1 =~ ^[a-z.-]+$ ]]; }
chown() { printf 'CHOWN %s\n' "${!#}"; }
chmod() { printf 'CHMOD %s\n' "${!#}"; command chmod "$@"; }
''' + function("rootfs_path") + body
        script = script.replace('"/var/lib/lxc/${VMID}/rootfs"', '"$BASE/rootfs"')
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, BASE=str(self.base), REMOTE=str(ROOT / "remote")))

    def test_extra_hosts_never_write_through_a_link_of_the_image(self):
        (self.rootfs / "etc" / "hosts").symlink_to(self.outside)
        inside = self.rootfs / str(self.outside).lstrip("/")
        inside.parent.mkdir(parents=True)
        inside.write_text("127.0.0.1 localhost\n")
        result = self.run_script(function("apply_extra_hosts") + "apply_extra_hosts\n",
                                 deployment={"extra_hosts": [{"hostname": "db.local", "address": "10.0.0.5"}]})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outside.read_text(), "host content\n")
        self.assertIn("10.0.0.5 db.local", inside.read_text())
        self.assertIn(f"CHOWN {inside}", result.stdout)

    def test_a_volume_preparation_never_changes_a_host_directory(self):
        host = self.base / "host-dir"
        host.mkdir()
        host.chmod(0o700)
        (self.rootfs / "config").symlink_to(host)
        (self.rootfs / str(host).lstrip("/")).mkdir(parents=True)
        template = {"proxmox": {"installer_profile": {"volume_preparations": [
            {"container_path": "/config", "owner_strategy": "mapped-root", "mode": "0750"}]}}}
        result = self.run_script("rootfs=\"$BASE/rootfs\"; failed=0; volumes_prepared=0\n" + preparation_loop()
                                 + "\ntest \"$failed\" = 0\n", deployment={"mounts": []}, template=template)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(host.stat().st_mode & 0o777, 0o700)
        inside = self.rootfs / str(host).lstrip("/")
        self.assertIn(f"CHOWN {inside}", result.stdout)
        self.assertEqual(inside.stat().st_mode & 0o777, 0o750)

    def test_every_write_into_the_image_goes_through_the_resolver(self):
        source = INSTALLER.read_text()
        self.assertNotIn('destination="${rootfs}${path}"', source)
        self.assertNotIn('cert_destination="${rootfs}${cert_path}"', source)
        self.assertNotIn('chown "$HOST_ROOT_UID:$HOST_ROOT_GID" "${rootfs}${target}"', source)
        self.assertIn('destination=$(rootfs_path "$rootfs" "$path" --no-follow-last)', source)
        self.assertIn('key_destination=$(rootfs_path "$rootfs" "$key_path")', source)


if __name__ == "__main__":
    unittest.main()
