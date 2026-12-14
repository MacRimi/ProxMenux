"""The members of a dedicated stack carry their installation in their Notes
from the moment they are created, so the start hook of the application
recognises its dependencies on the first start, before the installation
renders their full Notes at the end."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import test_stack_hook_dependency_identity as identity

ROOT = Path(__file__).resolve().parents[1]
REMOTE = ROOT / "remote"
INSTALLERS = ("install_nextcloud_stack.sh", "install_paperless_stack.sh",
              "install_tandoor_stack.sh", "install_immich_stack.sh")
APP = "aaaaaaaa-1111-4222-8333-444444444444"
MEMBERS = {110: (APP, "/archives/app.tar"), 111: (identity.CACHE, "/archives/valkey.tar"),
           112: (identity.DB, "/archives/postgres.tar")}

# Stands for oci_native_import.py: what pct create would leave.
IMPORT = r"""
python3() {
  shift
  printf '%s\n' "$@" >"$STUB_STATE/$1.create"
  local vmid=$1 notes=""
  while (($#)); do
    [[ $1 == --description ]] && notes=$2
    shift
  done
  printf '%s\n' "$notes" >"$STUB_STATE/$vmid.notes"
  echo stopped >"$STUB_STATE/$vmid.status"
}
"""


class InstallersCreateEveryMemberMarked(unittest.TestCase):
    def test_members_are_created_inside_the_native_installation_and_before_any_start(self):
        for name in INSTALLERS:
            with self.subTest(name=name):
                script = (REMOTE / name).read_text()
                begin = script.index("\noci_native_begin ")
                creates = [m.start() for m in re.finditer(r"^oci_create_container ", script, re.MULTILINE)]
                self.assertTrue(creates)
                self.assertLess(script.index('source "$SCRIPT_DIR/oci_native_stack.sh"'), begin)
                self.assertTrue(all(begin < position < script.index("pct start ") for position in creates))
                self.assertNotRegex(script, r"(?m)^\s*(oci_quiet )?pct create ")

    def test_every_member_is_set_up_once_created_and_before_any_start(self):
        for name in INSTALLERS:
            with self.subTest(name=name):
                script = (REMOTE / name).read_text()
                first_start = script.index("pct start ")
                for match in re.finditer(r'^oci_create_container "\$(\w+)"', script, re.MULTILINE):
                    member = match[1]
                    after = script[script.index("\n", script.index("--description", match.end())) + 1:]
                    self.assertTrue(after.startswith(f'created_ids+=("${member}")\noci_native_created "${member}"\n'),
                                    member)
                    self.assertLess(match.end(), first_start)

    def test_the_native_installation_is_active_once_begun(self):
        source = (REMOTE / "oci_native_stack.sh").read_text()
        begin = source[source.index("oci_native_begin() {"):source.index("\n}\n", source.index("oci_native_begin() {"))]
        self.assertTrue(begin.rstrip().endswith("OCI_NATIVE_ACTIVE=1"))
        self.assertNotIn("create", source[source.index("pct() {"):source.index("oci_native_instance() {")])


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class MemberIsMarkedBeforeTheFirstStart(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "state"
        self.instances = self.root / "instances"
        for directory in (self.state, self.root / "bin", self.root / "priv", self.root / "lock", self.root / "lxc"):
            directory.mkdir()
        for vmid, (installation, archive) in MEMBERS.items():
            self.record(vmid, installation_id=installation, deployment={"archive_volume": archive})

    def record(self, vmid, **values):
        directory = self.instances / str(vmid)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "oci-compose.json"
        record = json.loads(path.read_text()) if path.exists() else {
            "schema_version": 1, "vmid": vmid, "status": "installing", "observed": None}
        record.update(values)
        if vmid == 110:
            record["native_stack_intent"] = {"members": [{"name": "n", "vmid": v} for v in MEMBERS]}
        path.write_text(json.dumps(record))

    def create(self, *calls):
        ui = (REMOTE / "oci_ui.sh").read_text()
        function = ui[ui.index("oci_create_container() {"):ui.index("\n}\n", ui.index("oci_create_container() {")) + 3]
        native = (REMOTE / "oci_native_stack.sh").read_text().replace(
            "/usr/local/share/proxmenux/oci/instances", str(self.instances))
        body = "\n".join([
            "set -Eeuo pipefail",
            'die() { echo "die $*" >&2; exit 1; }; translate() { printf "%s" "$1"; }; msg_progress() { :; }',
            "SCRIPT_DIR=/engine OCI_LOG=",
            native, function, IMPORT, "OCI_NATIVE_ACTIVE=1", *calls])
        return subprocess.run(["bash", "-c", body], capture_output=True, text=True,
                              env=dict(os.environ, STUB_STATE=str(self.state)))

    def start_application(self):
        bin_dir = self.root / "bin"
        stubs = {"pct": identity.PCT, "flock": identity.FLOCK, "sleep": "#!/bin/bash\nexit 0\n",
                 "lxc-info": "#!/bin/bash\necho 4242\n"}
        for name, text in stubs.items():
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o755)
        script = identity.HOOK.read_text()
        for old, new in (("PATH=/usr/sbin:/usr/bin:/sbin:/bin", f"PATH={bin_dir}:{os.environ['PATH']}"),
                         ("/etc/pve/priv/", f"{self.root}/priv/"), ("/run/lock/", f"{self.root}/lock/"),
                         ("LXC_CONFIGS=/etc/pve/lxc", f"LXC_CONFIGS={self.root}/lxc")):
            script = script.replace(old, new)
        hook = self.root / "hook.sh"
        hook.write_text(script)
        contract = {"schema": 1, "dependencies": [
            {"vmid": 112, "label": "PostgreSQL", "installation_id": identity.DB,
             "healthcheck": {"type": "running", "timeout_seconds": 10}},
            {"vmid": 111, "label": "Valkey", "installation_id": identity.CACHE,
             "healthcheck": {"type": "running", "timeout_seconds": 10}}]}
        (self.root / "priv" / "proxmenux-stack-110.json").write_text(json.dumps(contract))
        env = dict(os.environ, STUB_STATE=str(self.state), PROXMENUX_OCI_INSTANCE_ROOT=str(self.instances))
        return subprocess.run(["bash", str(hook), "110", "pre-start"], capture_output=True, text=True, env=env)

    def test_the_first_start_finds_every_dependency_marked(self):
        result = self.create(
            "oci_create_container 112 /archives/postgres.tar --hostname db --description 'PostgreSQL native OCI'",
            "oci_create_container 111 /archives/valkey.tar --hostname cache --description 'Valkey native OCI' --tags oci",
            "oci_create_container 110 /archives/app.tar --hostname app --description='App native OCI'")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.state / "111.create").read_text().splitlines(), [
            "111", "/archives/valkey.tar", "/archives/valkey.tar", "--hostname", "cache", "--tags", "oci",
            "--description", f"proxmenux-instance={identity.CACHE}"])
        for vmid, (installation, _) in MEMBERS.items():
            self.assertEqual((self.state / f"{vmid}.notes").read_text(), f"proxmenux-instance={installation}\n")
        # The registry is not held here: the dependencies are recognised by their mark alone.
        result = self.start_application()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.state / "calls").read_text().splitlines(), ["start 112", "start 111"])

    def test_a_creation_the_registry_did_not_prepare_is_refused(self):
        for values in ({"deployment": {"archive_volume": "/archives/other.tar"}}, {"status": "installed"}):
            with self.subTest(values=values):
                self.record(111, **values)
                result = self.create("oci_create_container 111 /archives/valkey.tar --hostname cache")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("The container creation does not match the prepared instance (CT 111)", result.stderr)
                self.assertFalse((self.state / "111.create").exists())
                self.record(111, status="installing", deployment={"archive_volume": "/archives/valkey.tar"})

    def set_up(self, failing=""):
        native = (REMOTE / "oci_native_stack.sh").read_text()
        body = "\n".join([
            "set -Eeuo pipefail",
            'die() { echo "die $*" >&2; exit 1; }; translate() { printf "%s" "$1"; }',
            "SCRIPT_DIR=/engine OCI_LOG=",
            native,
            f'python3() {{ echo "$*" >>"$STUB_STATE/setup"; [[ $1 != */{failing} ]] || {{ echo "detail" >&2; return 1; }}; }}',
            'oci_native_created 111'])
        return subprocess.run(["bash", "-c", body], capture_output=True, text=True,
                              env=dict(os.environ, STUB_STATE=str(self.state)))

    def test_a_created_member_keeps_its_console_and_follows_its_host_mounts(self):
        result = self.set_up()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.state / "setup").read_text().splitlines(),
                         ["/engine/oci_nested_mounts.py follow 111", "/engine/oci_console.py configure 111"])

    def test_a_member_that_cannot_be_set_up_stops_the_installation(self):
        for failing, message in (("oci_nested_mounts.py", "die Could not add the mount point: CT 111"),
                                 ("oci_console.py", "die The console of the container could not be configured (CT 111)")):
            with self.subTest(failing=failing):
                (self.state / "setup").unlink(missing_ok=True)
                result = self.set_up(failing)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stderr.strip(), message)

    def test_outside_a_native_installation_the_options_are_kept(self):
        ui = (REMOTE / "oci_ui.sh").read_text()
        function = ui[ui.index("oci_create_container() {"):ui.index("\n}\n", ui.index("oci_create_container() {")) + 3]
        body = "\n".join(["set -Eeuo pipefail", "msg_progress() { :; }; translate() { printf '%s' \"$1\"; }",
                          "SCRIPT_DIR=/engine OCI_LOG=", function, IMPORT,
                          "oci_create_container 140 /archives/app.tar --description 'Own Notes'"])
        result = subprocess.run(["bash", "-c", body], capture_output=True, text=True,
                                env=dict(os.environ, STUB_STATE=str(self.state)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.state / "140.notes").read_text(), "Own Notes\n")


if __name__ == "__main__":
    unittest.main()
