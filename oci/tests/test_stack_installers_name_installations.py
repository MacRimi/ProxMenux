"""The dedicated stack installers name the installation of each member: the
udev rule of the USB devices of the application container, and every
dependency of the start hook contract. A rolled back install takes the udev
rule of each container it destroys with it."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
REMOTE = ROOT / "remote"
INSTALLERS = {"install_nextcloud_stack.sh": "APPLICATION", "install_paperless_stack.sh": "APPLICATION",
              "install_tandoor_stack.sh": "APPLICATION", "install_immich_stack.sh": "SERVER"}
INSTANCE = "0f8e7d6c-5b4a-4321-9876-0123456789ab"


class InstallersNameTheirMembers(unittest.TestCase):
    def test_every_dependency_of_the_contract_names_its_installation(self):
        for name in INSTALLERS:
            with self.subTest(name=name):
                script = (REMOTE / name).read_text()
                block = script[script.index('LIFECYCLE_SPEC=$(mktemp'):script.index('>"$LIFECYCLE_SPEC"')]
                entries = re.findall(r'\{vmid: \$(\w+), label: "[^"]+", installation_id: \$(\w+)_instance,', block)
                self.assertEqual(len(entries), block.count('{vmid: $'))
                for vmid, instance in entries:
                    self.assertEqual(vmid, instance)
                    self.assertRegex(block, rf'--arg {instance}_instance "\$\w+_INSTANCE"')

    def test_the_usb_devices_of_the_application_name_its_installation(self):
        for name, prefix in INSTALLERS.items():
            with self.subTest(name=name):
                script = (REMOTE / name).read_text()
                self.assertIn(f'oci_apply_extra_devices "${prefix}_ID" "${prefix}_INSTANCE"\n', script)
                self.assertIn(f'{prefix}_INSTANCE=$(oci_native_instance "${prefix}_ID")\n', script)
                self.assertLess(script.index('oci_native_begin '), script.index(f'{prefix}_INSTANCE=$('))


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class ExtraDevicesPassTheInstallation(unittest.TestCase):
    def apply(self, *arguments):
        source = (REMOTE / "oci_ui.sh").read_text()
        function = source[source.index("oci_apply_extra_devices() {"):source.index("\n# Last lines of the log")]
        with tempfile.TemporaryDirectory() as temp:
            calls = Path(temp) / "calls"
            deployment = Path(temp) / "deployment.json"
            deployment.write_text(json.dumps({"extra_devices": [{"kind": "usb", "id": "zigbee"}]}))
            body = f"""
die() {{ echo "die $*" >>"{calls}"; exit 1; }}; translate() {{ printf '%s' "$1"; }}; msg_ok() {{ :; }}
oci_quiet() {{ "$@"; }}
python3() {{ echo "python3 $*" >>"{calls}"; }}
SCRIPT_DIR=/engine DEPLOYMENT_FILE={deployment}
{function}
oci_apply_extra_devices {' '.join(arguments)}
"""
            subprocess.run(["bash", "-c", body], check=True, capture_output=True, text=True,
                           env=dict(os.environ, TMPDIR=temp))
            return [line for line in calls.read_text().splitlines() if line.startswith("python3")]

    def test_the_rule_names_the_installation_given(self):
        [call] = self.apply("140", INSTANCE)
        self.assertTrue(call.startswith("python3 /engine/oci_usb_passthrough.py apply 140 "))
        self.assertTrue(call.endswith(f" --instance {INSTANCE}"))

    def test_without_an_installation_the_rule_names_none(self):
        [call] = self.apply("140")
        self.assertNotIn("--instance", call)


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class NativeInstanceReadsTheRegistry(unittest.TestCase):
    def read(self, record):
        source = (REMOTE / "oci_native_stack.sh").read_text()
        function = source[source.index("oci_native_instance() {"):source.index("\noci_native_finalize()")]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "instances"
            if record is not None:
                (root / "140").mkdir(parents=True)
                (root / "140" / "oci-compose.json").write_text(json.dumps(record))
            function = function.replace("/usr/local/share/proxmenux/oci/instances", str(root))
            body = f"""
set -Eeuo pipefail
die() {{ echo "die $*" >&2; exit 1; }}; translate() {{ printf '%s' "$1"; }}
{function}
value=$(oci_native_instance 140)
printf '%s' "$value"
"""
            return subprocess.run(["bash", "-c", body], capture_output=True, text=True)

    def test_the_prepared_installation_is_read(self):
        result = self.read({"installation_id": INSTANCE})
        self.assertEqual((result.returncode, result.stdout), (0, INSTANCE))

    def test_a_missing_or_invalid_record_stops_the_install(self):
        for record in (None, {"installation_id": "../x"}):
            with self.subTest(record=record):
                result = self.read(record)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("The stack registry is incomplete", result.stderr)


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class RollbackRemovesTheRules(unittest.TestCase):
    def rollback(self, name, destroyed):
        script = (REMOTE / name).read_text()
        function = script[script.index("rollback() {"):script.index("\ntrap rollback EXIT")]
        with tempfile.TemporaryDirectory() as temp:
            calls = Path(temp) / "calls"
            body = f"""
stop_spinner() {{ :; }}; msg_info() {{ :; }}; msg_ok() {{ :; }}; msg_error() {{ :; }}; oci_log() {{ :; }}
translate() {{ printf '%s' "$1"; }}; oci_quiet() {{ "$@"; }}
pct() {{ echo "pct $*" >>"{calls}"; [[ $1 != destroy || $2 == {destroyed} ]]; }}
python3() {{ echo "python3 $*" >>"{calls}"; }}
{function}
SCRIPT_DIR=/engine INSTALL_COMPLETE=0 PRIVATE_BRIDGE_CREATED=0 LIFECYCLE_CONFIG_PATH= UNEXPECTED_FAILURE=0
created_ids=(150 151)
(exit 3) || rollback
"""
            subprocess.run(["bash", "-c", body], capture_output=True, text=True)
            return [line for line in calls.read_text().splitlines() if line.startswith("python3")]

    def test_each_destroyed_container_takes_its_udev_rule_with_it(self):
        for name in INSTALLERS:
            with self.subTest(name=name):
                self.assertEqual(self.rollback(name, 151), ["python3 /engine/oci_usb_passthrough.py remove 151"])


if __name__ == "__main__":
    unittest.main()
