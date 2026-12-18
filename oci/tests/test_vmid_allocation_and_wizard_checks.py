"""A new installation takes a VMID that no guest of the cluster and no record
of the registry holds, checks it again before creating the container, and
gives the VMID up when another guest took it meanwhile; the stage and probe
containers of an update skip those records as well. The wizard checks what
is typed as soon as it is answered, a default installation does not pass a
serial node the host does not have nor, without asking, another adapter,
and a question is asked again only for an error that comes from its answer."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote"), str(ROOT / "tests")]

import oci_instances as instances  # noqa: E402
import oci_stack_vmids as allocator  # noqa: E402
import oci_usb_passthrough as usb  # noqa: E402
from proxmenux_oci import cli, installer  # noqa: E402
from proxmenux_oci.catalog import Catalog  # noqa: E402
from proxmenux_oci.host_paths import ask_host_path  # noqa: E402
from proxmenux_oci.installer import ADVANCED_MODE, DEFAULT_MODE, PlanError  # noqa: E402
from proxmenux_oci.stack import DefaultsUI  # noqa: E402
from proxmenux_oci.ui import AnswerError, BacktrackUI  # noqa: E402
from test_advanced_flow_order import RecordingUI, addresses, storages  # noqa: E402

INSTALLER = (ROOT / "remote" / "install_oci.sh").read_text()


def function(name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER, re.M | re.S).group(0)


def record(root, vmid, **extra):
    value = {"schema_version": 1, "vmid": vmid, "installation_id": str(uuid.uuid4()), "status": "installed",
             "template": {}, "deployment": {}, **extra}
    instances.write(instances.location(root, vmid), value)
    return value


class RegistryTempMixin:
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "instances"
        self.root.mkdir(mode=0o700)


class HeldVmidTests(RegistryTempMixin, unittest.TestCase):
    def test_a_halfway_operation_or_an_unreadable_record_holds_its_vmid(self):
        record(self.root, 120)
        record(self.root, 121, status="updating")
        record(self.root, 122, pending_transaction="/journal")
        (self.root / "123").mkdir()
        (self.root / "123" / "oci-compose.json").write_text("{broken")
        (self.root / "notes").mkdir()
        self.assertEqual(instances.held_vmids(self.root), {121, 122, 123})

    def test_a_missing_registry_holds_nothing(self):
        self.assertEqual(instances.held_vmids(self.root / "absent"), set())

    def test_next_free_steps_past_cluster_guests_and_held_records(self):
        record(self.root, 200, status="recovering")
        rows = json.dumps([{"vmid": 201, "type": "qemu", "node": "other"}]).encode()

        def command(*args):
            return b"200\n" if args[2] == "/cluster/nextid" else rows

        with patch.object(instances, "command", side_effect=command), \
                patch.object(instances, "guest_exists", return_value=False):
            self.assertEqual(instances.next_free(self.root), 202)

    def test_next_free_reads_through_the_reader_it_is_given(self):
        calls = []

        def read(*args):
            calls.append(args)
            return b"[]" if args[2] == "/cluster/resources" else b"150\n"

        record(self.root, 150, status="updating", pending_transaction="/journal")
        with patch.object(instances, "command", side_effect=AssertionError("default reader used")), \
                patch.object(instances, "guest_exists", return_value=False):
            self.assertEqual(instances.next_free(self.root, read), 151)
        self.assertEqual(len(calls), 2)

    def test_stage_and_probe_containers_skip_held_records(self):
        remote = ROOT / "remote"
        for name in ("oci_instance_transaction.py", "oci_stack_native.py"):
            with self.subTest(name=name):
                self.assertNotIn("/cluster/nextid", (remote / name).read_text())
        self.assertIn("stage = instances.next_free(root, run)", (remote / "oci_instance_transaction.py").read_text())
        self.assertEqual((remote / "oci_stack_native.py").read_text().count("instances.next_free(self.root)"), 2)

    def test_an_unreadable_cluster_list_gives_no_vmid(self):
        with patch.object(instances, "command", return_value=b"{}"), self.assertRaises(ValueError):
            instances.next_free(self.root)

    def test_stack_allocation_skips_a_held_record(self):
        record(self.root, 300, status="updating")
        services = [{"name": "web", "offset": 0}]
        with patch.dict(os.environ, {"PROXMENUX_OCI_INSTANCE_ROOT": str(self.root)}), \
                patch.object(allocator.subprocess, "run") as run:
            run.return_value.stdout = "[]"
            run.side_effect = [type("R", (), {"stdout": "[]"})(), type("R", (), {"stdout": "300\n"})()]
            self.assertEqual(allocator.allocate({}, services), {"web": 301})
            run.side_effect = None
            with self.assertRaisesRegex(ValueError, "300"):
                allocator.allocate({"service_vmids": {"web": 300}}, services)


class AbandonTests(RegistryTempMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.value = record(self.root, 400, status="installing")

    def abandon(self, created, config, instance=None):
        with patch.object(instances, "guest_config", return_value=config):
            instances.abandon(self.root, 400, instance or self.value["installation_id"], created)

    def test_a_guest_that_took_the_vmid_before_creation_retires_the_record(self):
        self.abandon(False, "arch: amd64\nhostname: someone-else\n")
        self.assertFalse(instances.location(self.root, 400).exists())
        self.assertTrue((self.root / "400" / f"retired-{self.value['installation_id']}.json").exists())

    def test_a_free_vmid_or_a_created_container_marks_the_record_failed(self):
        for created, config in ((False, None), (True, "hostname: x\n"),
                                (False, f"#<!-- proxmenux-instance={self.value['installation_id']} -->\n")):
            with self.subTest(created=created, config=config):
                self.abandon(created, config)
                self.assertEqual(instances.read(self.root, 400)["status"], "failed")

    def test_another_installation_record_is_not_touched(self):
        self.abandon(False, "hostname: x\n", instance=str(uuid.uuid4()))
        self.assertEqual(instances.read(self.root, 400)["status"], "installing")


STUBS = """
translate() { printf '%s' "$1"; }
die() { echo "DIE $*"; exit 1; }
"""


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class InstallerVmidTests(unittest.TestCase):
    def run_bash(self, body):
        return subprocess.run(["bash", "-c", body], capture_output=True, text=True)

    def python_stub(self, in_use, next_free="777"):
        return f"""
python3() {{
  case "$2" in
    in-use) return {in_use} ;;
  esac
  [[ $4 == next-free ]] && echo {next_free}
}}
"""

    def vmid_block(self):
        start = INSTALLER.index("INSTANCE_ROOT=${PROXMENUX_OCI_INSTANCE_ROOT")
        return INSTALLER[start:INSTALLER.index("\nHOSTNAME=", start)]

    def selection(self, vmid, in_use):
        deployment = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        self.addCleanup(os.unlink, deployment.name)
        json.dump({"vmid": vmid}, deployment)
        deployment.close()
        return self.run_bash(STUBS + self.python_stub(in_use) + function("vmid_taken") + f"""
SCRIPT_DIR=/engine DEPLOYMENT_FILE={deployment.name}
{self.vmid_block()}
echo "VMID=$VMID"
""")

    def test_an_empty_vmid_takes_the_next_free_one_of_the_registry(self):
        result = self.selection(None, 0)
        self.assertIn("VMID=777", result.stdout)

    def test_a_vmid_any_guest_of_the_cluster_holds_stops_before_the_download(self):
        result = self.selection(321, 3)
        self.assertIn("DIE This VMID is already in use in the cluster. 321", result.stdout)
        result = self.selection(321, 0)
        self.assertIn("VMID=321", result.stdout)

    def test_a_failed_cluster_check_is_not_taken_for_a_free_vmid(self):
        result = self.selection(321, 1)
        self.assertIn("DIE Could not read the cluster VMIDs", result.stdout)

    def test_the_vmid_is_checked_again_right_before_the_container_is_created(self):
        recheck = INSTALLER.index('"The VMID was taken during the installation:"')
        self.assertLess(recheck, INSTALLER.index('oci_create_container "${CREATE_ARGS[@]}" || create_status=$?'))
        self.assertLess(INSTALLER.index("ARCHIVE_PATH"), recheck)

    def test_a_record_whose_container_was_never_created_is_abandoned_not_failed(self):
        cleanup = function("cleanup_failed_install")
        self.assertIn("(( CT_CREATED == 1 )) || failed_args+=(--not-created)", cleanup)
        # The host changes of this run are undone even when another guest now holds the VMID.
        self.assertIn('! { (( CT_CREATED == 1 )) && [[ -n ${VMID:-} ]] && pct config', cleanup)

    def settings(self, transaction="", **values):
        current = dict(HOSTNAME="app", CORES="2", MEMORY="512", SWAP="0", ROOTFS_SIZE="4")
        current.update(values)
        assignments = " ".join(f"{key}='{value}'" for key, value in current.items())
        return self.run_bash(STUBS + function("validate_requested_settings") + f"""
{assignments} PROXMENUX_OCI_TRANSACTION='{transaction}'
validate_requested_settings && echo VALID
""").stdout

    def test_requested_settings_are_checked_before_the_download(self):
        self.assertIn("VALID", self.settings())
        self.assertIn("VALID", self.settings(HOSTNAME="media.home.arpa"))
        for key, value in (("HOSTNAME", "bad_name"), ("HOSTNAME", "-app"), ("CORES", "0"),
                           ("MEMORY", "8"), ("SWAP", "-1"), ("ROOTFS_SIZE", "0")):
            with self.subTest(key=key, value=value):
                self.assertIn("DIE", self.settings(**{key: value}))

    def test_an_update_keeps_the_settings_its_container_runs_with(self):
        self.assertIn("VALID", self.settings(transaction="/journal", HOSTNAME="bad_name"))


class WizardValueTests(unittest.TestCase):
    def test_a_typed_vmid_must_be_free_in_the_cluster_and_in_the_registry(self):
        self.assertIsNone(installer.checked_vmid(" "))
        with patch.object(instances, "guest_exists", return_value=True), \
                self.assertRaisesRegex(ValueError, "already in use"):
            installer.checked_vmid("150")
        with patch.object(instances, "guest_exists", return_value=False), \
                patch.object(instances, "held_vmids", return_value={150}), \
                self.assertRaisesRegex(ValueError, "belongs to another OCI installation"):
            installer.checked_vmid("150")
        with patch.object(instances, "guest_exists", return_value=False), \
                patch.object(instances, "held_vmids", return_value=set()):
            self.assertEqual(installer.checked_vmid("150"), 150)
            with self.assertRaises(ValueError):
                installer.checked_vmid("99")

    def test_a_hostname_is_one_or_more_rfc1123_labels(self):
        self.assertEqual(installer.checked_hostname("media-01"), "media-01")
        self.assertEqual(installer.checked_hostname("media.home.arpa"), "media.home.arpa")
        for value in ("", "my_app", "-app", "app-", "a" * 64, "two words"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                installer.checked_hostname(value)

    def test_whole_numbers_out_of_range_are_refused_at_their_question(self):
        ui = RecordingUI({"CPU cores": "64"})
        with self.assertRaisesRegex(ValueError, "CPU cores: 1-8"):
            installer.ask_whole_number(ui, "CPU cores", 2, 1, 8)
        ui = RecordingUI({"Swap in MB": "-1"})
        with self.assertRaisesRegex(ValueError, "minimum 0"):
            installer.ask_whole_number(ui, "Swap in MB", 512, 0)

    def test_a_host_path_that_is_not_absolute_is_asked_again(self):
        class PathUI(RecordingUI):
            def __init__(self):
                super().__init__()
                self.paths = iter(["data/media", "/srv/media"])
                self.messages = []

            def ask(self, text, default=None, required=True):
                self.asked.append(text)
                return next(self.paths)

            def message(self, text):
                self.messages.append(text)

        ui = PathUI()
        with patch("proxmenux_oci.host_paths.accept_host_path", return_value=True):
            self.assertEqual(ask_host_path(ui, "Host path for /media", "/srv/media"), "/srv/media")
        self.assertEqual(len(ui.asked), 2)
        self.assertEqual(len(ui.messages), 1)


SERIAL = {"id": "dev-ttyusb0", "purpose": "serial", "host_path_default": "/dev/ttyUSB-absent-node"}


class DefaultSerialTests(unittest.TestCase):
    def setUp(self):
        self.ui = RecordingUI()
        self.ui.messages = []
        self.ui.message = self.ui.messages.append

    def paths(self, item, devices, attached=(), used_by=()):
        with patch.object(installer.host, "usb_devices", return_value=devices), \
                patch.object(usb, "guests_using", return_value=list(used_by)):
            return installer.default_serial_paths(item, self.ui, attached)

    def test_the_declared_node_is_used_when_the_host_has_it(self):
        with tempfile.NamedTemporaryFile() as node:
            self.assertEqual(self.paths(dict(SERIAL, host_path_default=node.name), []), [node.name])

    def test_the_only_usb_serial_adapter_is_used_once_the_user_accepts_it(self):
        devices = [{"path": "/dev/ttyACM0", "name": "Sonoff Zigbee", "kind": "Serial"},
                   {"path": "/dev/bus/usb/001/004", "name": "Hub", "kind": "USB"}]
        self.ui.answers = {}
        self.ui.confirm = lambda text, default=False: (self.ui.asked.append(text), True)[1]
        self.assertEqual(self.paths(SERIAL, devices), ["/dev/ttyACM0"])
        self.assertIn("Sonoff Zigbee · /dev/ttyACM0", self.ui.asked[-1])

    def test_an_adapter_the_user_does_not_accept_is_not_passed(self):
        devices = [{"path": "/dev/ttyACM0", "name": "Sonoff Zigbee", "kind": "Serial"}]
        self.assertEqual(self.paths(SERIAL, devices), [])
        self.assertEqual(len(self.ui.messages), 1)
        with self.assertRaises(PlanError):
            self.paths(dict(SERIAL, required_for_runtime=True), devices)

    def test_an_adapter_another_guest_or_device_uses_is_never_proposed(self):
        devices = [{"path": "/dev/ttyACM0", "name": "Sonoff Zigbee", "kind": "Serial"}]
        self.ui.confirm = lambda *_: self.fail("an adapter in use was proposed")
        self.assertEqual(self.paths(SERIAL, devices, used_by=["105"]), [])
        self.assertEqual(self.paths(SERIAL, devices, attached={"/dev/ttyACM0"}), [])
        self.assertEqual(len(self.ui.messages), 2)

    def test_an_optional_device_that_is_missing_is_left_out_with_a_notice(self):
        devices = [{"path": "/dev/ttyACM0"}, {"path": "/dev/ttyUSB1"}]
        self.assertEqual(self.paths(SERIAL, devices), [])
        self.assertEqual(len(self.ui.messages), 1)
        self.assertIn("/dev/ttyUSB-absent-node", self.ui.messages[0])

    def test_a_required_device_that_is_missing_stops_the_plan(self):
        with self.assertRaises(PlanError):
            self.paths(dict(SERIAL, required_for_runtime=True), [])


class GuestsUsingTests(unittest.TestCase):
    def test_a_container_or_vm_that_names_the_adapter_is_found(self):
        with tempfile.TemporaryDirectory() as folder:
            lxc, qemu = Path(folder) / "lxc", Path(folder) / "qemu-server"
            lxc.mkdir()
            qemu.mkdir()
            (lxc / "105.conf").write_text("arch: amd64\ndev0: /dev/ttyACM0,gid=20\n")
            (lxc / "106.conf").write_text("lxc.mount.entry: /dev/serial/by-id/usb-Sonoff-if00 dev/ttyUSB0 none bind\n")
            (lxc / "107.conf").write_text("hostname: other\n[snap]\ndev0: /dev/ttyACM0\n")
            (qemu / "200.conf").write_text("usb0: host=10c4:ea60\n")
            names = {"/dev/ttyACM0", "/dev/serial/by-id/usb-Sonoff-if00", "10c4:ea60", "1-1.2"}
            with patch.object(usb, "names", return_value=names):
                self.assertEqual(usb.guests_using("/dev/ttyACM0", (lxc, qemu)), ["105", "106", "200"])


@patch("proxmenux_oci.i18n.language", return_value="en")
@patch("proxmenux_oci.installer.host.storages", side_effect=storages)
@patch("proxmenux_oci.installer.host.bridges", return_value=[{"iface": "vmbr0", "cidr": "192.0.2.10/24"}])
@patch("proxmenux_oci.installer.host.timezone", return_value="Europe/Madrid")
@patch("proxmenux_oci.installer.host.gpus", return_value={"intel": [], "amd": [], "nvidia": False})
@patch("proxmenux_oci.installer.host.usb_devices", return_value=[])
@patch("proxmenux_oci.installer.access.ask_ipv4", return_value=("dhcp", None))
@patch("proxmenux_oci.installer.access.ask_addresses", side_effect=addresses)
class DefaultPlanTests(unittest.TestCase):
    catalog = Catalog(ROOT)

    def test_a_default_oscam_without_its_adapter_installs_without_the_device(self, *_):
        ui = RecordingUI()
        ui.messages = []
        ui.message = ui.messages.append
        with patch("os.path.exists", side_effect=lambda path: path != "/dev/ttyUSB0" and os.path.lexists(path)):
            plan = installer.build_deployment(self.catalog.compose("oscam"), ui, DEFAULT_MODE)
        self.assertFalse([d for d in plan.get("devices", []) if d.get("id") == "dev-ttyusb0"])
        self.assertTrue(any("/dev/ttyUSB0" in text for text in ui.messages))


class RetryTests(unittest.TestCase):
    def test_a_plan_error_is_not_a_mistyped_answer(self):
        wizard = BacktrackUI(RecordingUI())
        wizard.ask("Storage", "local")
        self.assertFalse(wizard.retry_last(PlanError("The USB device is not connected")))

    def test_the_same_error_after_the_same_answer_is_not_asked_again(self):
        class QuietUI(RecordingUI):
            def message(self, text):
                pass

        wizard = BacktrackUI(QuietUI())
        wizard.ask("Storage", "local")
        self.assertTrue(wizard.retry_last(ValueError("unrelated")))
        wizard.ask("Storage", "local")
        self.assertFalse(wizard.retry_last(ValueError("unrelated")))

    def test_a_value_typed_wrong_twice_is_asked_again(self):
        class QuietUI(RecordingUI):
            def message(self, text):
                pass

        for error in (AnswerError("CPU cores: 1-4"), ValueError("invalid literal for int() with base 10: 'x'")):
            with self.subTest(error=str(error)):
                wizard = BacktrackUI(QuietUI())
                for _ in range(3):
                    wizard.ask("CPU cores", "0")
                    self.assertTrue(wizard.retry_last(error))

    def test_an_interface_that_answers_by_itself_is_not_asked_forever(self):
        wizard = BacktrackUI(DefaultsUI())
        wizard.ask("CPU cores", "0")
        self.assertTrue(wizard.retry_last(AnswerError("CPU cores: 1-4")))
        wizard.ask("CPU cores", "0")
        self.assertFalse(wizard.retry_last(AnswerError("CPU cores: 1-4")))

    def test_a_default_plan_error_offers_the_advanced_installation(self):
        class OfferUI(RecordingUI):
            back_enabled = False

            def __init__(self, accept):
                super().__init__()
                self.accept = accept
                self.offers = []

            def confirm(self, text, default=False, **kwargs):
                if "Continue with the advanced installation?" in text:
                    self.offers.append(text)
                    return self.accept
                return super().confirm(text, default)

            def message(self, text, title=None):
                pass

            def review(self, *args, **kwargs):
                return False

        modes = []

        def build(template, ui, mode):
            modes.append(mode)
            if mode == DEFAULT_MODE:
                ui.ask("Storage", "local")
                raise PlanError("The USB device is not connected: /dev/ttyUSB0")
            return {}

        with patch.object(cli, "build_deployment", side_effect=build), \
                patch.object(cli, "_deployment_summary_text", return_value="summary"):
            ui = OfferUI(False)
            self.assertIsNone(cli.install_template(ui, {"catalog_ui": {}}, "oscam", DEFAULT_MODE))
            self.assertEqual(modes, [DEFAULT_MODE])
            self.assertIn("/dev/ttyUSB0", ui.offers[0])
            modes.clear()
            ui = OfferUI(True)
            self.assertIsNone(cli.install_template(ui, {"catalog_ui": {}}, "oscam", DEFAULT_MODE))
            self.assertEqual(modes, [DEFAULT_MODE, ADVANCED_MODE])


if __name__ == "__main__":
    unittest.main()
