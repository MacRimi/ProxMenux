"""Blocking an OCI update keeps its schedule, checks and notifications."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lxc_apps  # noqa: E402
import oci_instance_info  # noqa: E402
import test_oci_operation_guards as guards  # noqa: E402


class UpdateProtection(unittest.TestCase):
    run_update = guards.ScheduledRunResult.run_update

    def setUp(self):
        self.queued = set()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(oci_instance_info, ROOT=str(self.root), ENGINE_REMOTE=str(self.root),
                                         _conf_dir=lambda: self.root, _snapshots=lambda _: []))
        self.enterContext(patch.multiple(lxc_apps, _APPS_DIR=str(self.root), _OCI_INSTANCE_ROOT=str(self.root)))
        self.record(120, guards.INSTALLATION, deployment={"updates_blocked": True})
        self.assertTrue(lxc_apps._write_sidecar(120, {
            "vmid": 120, "apps": [{"id": "app", "name": "App", "installed_via": "oci_image"}],
            "schedule": {"enabled": True, "targets": ["oci_image"]},
        }))

    def record(self, vmid, installation, **fields):
        (self.root / f"{vmid}.conf").write_text(f"# proxmenux-instance={installation}\n")
        directory = self.root / str(vmid)
        directory.mkdir(exist_ok=True)
        (directory / "oci-compose.json").write_text(json.dumps({
            "schema_version": 1, "vmid": vmid, "installation_id": installation, "status": "installed", **fields,
        }))

    def test_a_secondary_follows_only_its_own_primary(self):
        self.record(121, "1" * 36, stack_member={"primary_vmid": 120, "stack_id": guards.INSTALLATION})
        self.assertIs(oci_instance_info.info(121)["updates_blocked"], True)
        self.record(120, "2" * 36, deployment={"updates_blocked": True})
        self.assertIsNone(oci_instance_info.info(121)["updates_blocked"])

    def test_an_older_engine_and_an_invalid_flag_do_not_offer_an_unprotected_default(self):
        self.record(120, guards.INSTALLATION)
        self.assertIsNone(oci_instance_info.info(120)["updates_blocked"])
        self.record(120, guards.INSTALLATION, deployment={"updates_blocked": "false"})
        self.assertIs(oci_instance_info.info(120)["updates_blocked"], True)

    def test_restored_block_on_an_older_engine_is_read_only_and_skips_the_runner(self):
        info = oci_instance_info.info(120)
        self.assertIs(info["updates_blocked"], True)
        self.assertNotIn("installation_id", info)
        result, finished = self.run_update(0)
        self.assertEqual(self.calls, [])
        self.assertEqual(result["reason_code"], "oci_updates_blocked")
        self.assertFalse(finished["notify"])
        self.record(120, guards.INSTALLATION)
        self.assertEqual(self.run_update(0)[0]["status"], "success")

    def test_protection_skips_the_run_and_keeps_the_schedule_for_later(self):
        (self.root / "oci_update_protection.py").touch()
        result, finished = self.run_update(15)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason_code"], "oci_updates_blocked")
        self.assertEqual(result["executed_targets"], [])
        self.assertIs(finished["notify"], False)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("--unattended", self.calls[0])
        lxc_apps.record_schedule_run(120, result["status"], "oci_image", reason_code=result["reason_code"])
        schedule = lxc_apps._read_sidecar(120)["schedule"]
        self.assertEqual(schedule["last_run_reason_code"], "oci_updates_blocked")
        self.assertTrue(schedule["enabled"])
        self.assertEqual(schedule["targets"], ["oci_image"])
        lxc_apps.record_schedule_run(120, "success", "oci_image")
        self.assertNotIn("last_run_reason_code", lxc_apps._read_sidecar(120)["schedule"])

    def test_a_protected_app_still_reports_and_notifies_of_a_new_image(self):
        notifications = Mock()
        image = {"installed_digest": "sha256:" + "a" * 64, "latest_digest": "sha256:" + "b" * 64,
                 "update_available": True, "latest_version": "2.0"}
        with patch.object(lxc_apps, "_oci_image_versions", return_value=image) as check, \
                patch.dict(sys.modules, {"notification_manager": notifications}):
            app = lxc_apps.check_app(120, "app", force=True)["apps"][0]
            self.assertTrue(check.call_args.kwargs["with_latest"])
            self.assertTrue(app["state"]["update_available"])
            self.assertEqual(lxc_apps.emit_all_pending_updates(), 1)
            calls = notifications.notification_manager.emit_event.call_args_list
            self.assertEqual([call.kwargs["event_type"] for call in calls], ["app_update_available"] * 2)
            self.assertIn("2.0", calls[-1].kwargs["data"]["latest"])
