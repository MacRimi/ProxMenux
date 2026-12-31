"""The Monitor side of two OCI changes: a scheduled update of an application
with snapshots in Proxmox is skipped with its own reason and a notice, never
failed; and an installation kept when its start check ran out of time is shown
as such, with Check again for a person to run."""
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
REPOSITORY = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append(str(REPOSITORY / "oci/remote"))
import lxc_apps  # noqa: E402
import oci_instance_info  # noqa: E402
import permissions  # noqa: E402
import test_oci_operation_guards as guards  # noqa: E402
import importlib.util  # noqa: E402

# The terminal routes need Flask, which some CI jobs that run these tests do not install.
HAS_FLASK = importlib.util.find_spec("flask") is not None
if HAS_FLASK:
    from test_script_socket_and_readers import terminal  # noqa: E402

APP = "83e373f2-5ccc-4548-9b89-22d0956d1c77"
CONFIG = (f"#<!-- proxmenux-instance={APP} -->\narch: amd64\nparent: second\n"
          "\n[first]\narch: amd64\nsnaptime: 1700000000\n"
          "\n[second]\narch: amd64\nparent: first\nsnaptime: 1700000100\n")


class ScheduledSkip(unittest.TestCase):
    run_update = guards.ScheduledRunResult.run_update

    def setUp(self):
        self.queued = set()

    def test_snapshots_skip_the_application_with_their_own_reason_and_a_notice(self):
        result, finished = self.run_update(14)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(finished["status"], "skipped")
        self.assertEqual(result["reason"], "has Proxmox snapshots; update it from the menu or the Monitor")
        self.assertEqual(result["reason_code"], "oci_snapshots")
        self.assertNotIn("notify", finished)
        self.assertEqual(result["executed_targets"], [])
        # The scheduled run never agrees to lose them.
        self.assertNotIn("--acknowledge-snapshots", self.calls[-1])

    def test_the_reason_is_kept_with_the_run(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(lxc_apps, "_APPS_DIR", folder):
            self.assertTrue(lxc_apps._write_sidecar(9912, {"vmid": 9912, "apps": [],
                                                          "schedule": {"enabled": True, "cron": "0 3 * * *"}}))
            self.assertTrue(lxc_apps.record_schedule_run(
                9912, "skipped", "app", reason="has Proxmox snapshots; update it from the menu or the Monitor",
                reason_code="oci_snapshots"))
            self.assertEqual(lxc_apps._read_sidecar(9912)["schedule"]["last_run_reason_code"], "oci_snapshots")


class InstanceInfo(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "instances"
        self.configs = Path(folder.name) / "lxc"
        self.configs.mkdir()
        (self.configs / "119.conf").write_text(CONFIG)
        for target, value in (("ROOT", str(self.root)), ("ENGINE_REMOTE", str(REPOSITORY / "oci/remote"))):
            patcher = patch.object(oci_instance_info, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in (("_conf_dir", self.configs), ("_installation", APP)):
            patcher = patch.object(oci_instance_info, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(oci_instance_info.oci_console_logs, "configured_log", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, status, resume=False):
        folder = self.root / "119"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "oci-compose.json").write_text(json.dumps(
            {"schema_version": 1, "vmid": 119, "installation_id": APP, "status": status, "deployment": {}}))
        if resume:
            (folder / "install-resume").mkdir(mode=0o700, exist_ok=True)
            for name, value in (("template.json", {}), ("deployment.json", {}),
                                ("state.json", {"installation_id": APP})):
                (folder / "install-resume" / name).write_text(json.dumps(value))

    def test_an_unpublished_stack_member_can_be_reviewed_but_not_checked_as_a_single_app(self):
        for status in ("assembling", "installing", "failed"):
            self.record(status, resume=True)
            path = self.root / "119" / "oci-compose.json"
            record = json.loads(path.read_text())
            record["deployment"]["stack_managed"] = True
            path.write_text(json.dumps(record))
            result = oci_instance_info.info(119)
            self.assertTrue(result["incomplete"])
            self.assertFalse(result["check_again"])

    def test_a_stack_whose_registration_was_interrupted_offers_to_finish_it(self):
        self.record("assembling")
        path = self.root / "119" / "oci-compose.json"
        record = json.loads(path.read_text())
        record["deployment"]["stack_managed"] = True
        path.write_text(json.dumps(record))
        self.assertFalse(oci_instance_info.info(119)["registration_interrupted"])
        (self.root / "119" / "stack-assembly.json").write_text(json.dumps({
            "schema_version": 1, "primary_vmid": 119, "expected_installation_ids": {"119": APP},
            "template": {}, "deployment": {}, "services": [{"vmid": 119}]}))
        result = oci_instance_info.info(119)
        self.assertTrue(result["registration_interrupted"])
        self.assertTrue(result["incomplete"])
        self.assertFalse(result["check_again"])

    def test_the_snapshots_that_replacing_the_container_deletes_are_listed(self):
        self.record("installed")
        result = oci_instance_info.info(119)
        self.assertEqual([item["name"] for item in result["snapshots"]], ["second", "first"])
        self.assertFalse(result["incomplete"])
        self.assertFalse(result["check_again"])

    def immich(self, major, role="database"):
        """Immich in 119 with its database in 120, as an update leaves it."""
        members = {119: "server", 120: role}
        for vmid, name in members.items():
            folder = self.root / str(vmid)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "oci-compose.json").write_text(json.dumps({
                "schema_version": 1, "vmid": vmid, "installation_id": APP, "status": "installed",
                **({"stack": {"members": [{"vmid": member, "deployment": {"replay_profile": {
                    "adapter": "install_immich_stack.sh"}}} for member in members]}} if vmid == 119 else
                   {"stack_member": {"primary_vmid": 119, "stack_id": APP}}),
                "deployment": {"replay_profile": {"adapter": "install_immich_stack.sh", "role": name}},
                "observed": {"image": {"defaults": {"Env": [f"PG_MAJOR={major}"]}}}}))

    def test_a_newer_version_of_the_database_is_offered_in_the_main_container(self):
        self.immich(14)
        self.assertEqual(oci_instance_info.info(119)["database_upgrade"], {"from": "14", "to": "19"})
        self.assertNotIn("database_upgrade", oci_instance_info.info(120))
        self.immich(19)
        self.assertNotIn("database_upgrade", oci_instance_info.info(119))
        self.immich(14, role="valkey")
        self.assertNotIn("database_upgrade", oci_instance_info.info(119))

    def test_an_engine_without_the_upgrade_offers_nothing(self):
        self.immich(14)
        with patch.dict(sys.modules, {"oci_stack_adapters": object()}):
            self.assertNotIn("database_upgrade", oci_instance_info.info(119))

    def test_a_kept_installation_is_shown_and_can_be_checked_again(self):
        self.record("failed", resume=True)
        result = oci_instance_info.info(119)
        self.assertTrue(result["incomplete"])
        self.assertTrue(result["check_again"])
        self.record("failed")
        (self.root / "119" / "install-resume" / "state.json").unlink()
        self.assertFalse(oci_instance_info.info(119)["check_again"])


class Controls(unittest.TestCase):
    @unittest.skipUnless(HAS_FLASK, "Flask is required for the terminal routes")
    def test_check_again_needs_what_installing_needs(self):
        need = terminal()["_script_need"]
        self.assertEqual(need("oci/manage_instance.sh", {"ACTION": "check"}), "execute")
        operator = permissions.permissions_of("operator_no_terminal")
        self.assertIn(need("oci/manage_instance.sh", {"ACTION": "check"}), operator)

    def test_the_modal_offers_check_again_and_explains_the_snapshots(self):
        source = (REPOSITORY / "AppImage/components/virtual-machines.tsx").read_text()
        self.assertIn('action: "update" | "modify" | "recover" | "remove" | "check"', source)
        self.assertIn('onClick={() => setOciAction({ vmid: selectedVM.vmid, action: "check", registration: ociInstance.registration_interrupted })}', source)
        self.assertIn('t("vmLxc.ociUpdates.snapshotsNote"', source)
        self.assertIn('scheduleLastRunReasonCode === "oci_snapshots"', source)
        for locale in sorted((REPOSITORY / "AppImage/messages").glob("*/common.json")):
            with self.subTest(locale=locale.parent.name):
                messages = json.loads(locale.read_text())["vmLxc"]
                for key in ("snapshotsNote", "incompleteNote", "incompleteCheckNote", "checkAgain", "remove",
                            "registrationNote", "finishRegistration",
                            "terminalTitleCheck"):
                    self.assertTrue(messages["ociUpdates"].get(key), key)
                self.assertTrue(messages["scheduled"].get("reasonOciSnapshots"))
                self.assertEqual(set(re.findall(r"\{(\w+)\}", messages["ociUpdates"]["snapshotsNote"])), {"names"})

    def test_the_wrapper_accepts_check(self):
        wrapper = (REPOSITORY / "scripts/oci/manage_instance.sh").read_text()
        self.assertIn('&& ${ACTION:-} != "check" ]]', wrapper)


if __name__ == "__main__":
    unittest.main()
