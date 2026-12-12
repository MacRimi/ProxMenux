"""Monitor SMART status using synthetic smartctl and nvme-cli output only."""
import ast
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "AppImage/scripts"
sys.path.insert(0, str(SCRIPTS))
import smartctl_resolver


def load_status():
    # Importing the complete server would start background collectors.
    source = SCRIPTS / "flask_server.py"
    tree = ast.parse(source.read_text())
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef)
             and node.name in ("api_smart_status", "_scsi_self_tests")]
    for node in nodes:
        node.decorator_list = []
    env = dict(json=json, re=re, jsonify=lambda value: value,
               os=SimpleNamespace(path=SimpleNamespace(exists=lambda _: True)),
               _ensure_smart_tools=lambda: {"smartctl": True, "nvme": True},
               _is_nvme=lambda name: name.startswith("nvme"),
               _get_latest_smart_json=lambda _: None,
               disk_identity=SimpleNamespace(rotation_rate=lambda *args: 10000),
               smartctl_type_args=smartctl_resolver.smartctl_type_args)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), env)
    return env


# scsiprint.cpp (smartmontools 7.4 and 7.5) numbers entries from zero.
ACTIVE = {"code": {"value": 1, "string": "Background short"},
          "result": {"value": 15, "string": "Self test in progress ..."},
          "self_test_in_progress": True}
DONE = {"code": {"value": 2, "string": "Background long"},
        "result": {"value": 0, "string": "Completed"}, "power_on_time": {"hours": 811}}
FAILED = {"code": {"value": 1, "string": "Background short"},
          "result": {"value": 5, "string": "Failed in first segment"},
          "power_on_time": {"hours": 485}}


class SmartStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = load_status()

    def status(self, report, *, name="sda", output="", probe="scsi"):
        self.run = Mock(return_value=SimpleNamespace(stdout=output, returncode=0))
        self.env.update(subprocess=SimpleNamespace(run=self.run, TimeoutExpired=subprocess.TimeoutExpired),
                        probe_smartctl_json=lambda *a, **kw: {"probe": probe, "data": report})
        result = self.env["api_smart_status"](name)
        self.assertIsInstance(result, dict)
        self.assertNotIn("error", result)
        return result

    def sas(self, **fields):
        return self.status({"device": {"protocol": "SCSI"}, **fields})

    def test_scsi_probe_with_live_log_and_no_percentage(self):
        report = {"device": {"protocol": "SCSI"}, "temperature": {"current": 35},
                  "scsi_self_test_0": ACTIVE}
        probe = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(report), ""))
        self.env.update(subprocess=subprocess, probe_smartctl_json=smartctl_resolver.probe_smartctl_json)
        with patch.object(smartctl_resolver, "disk_fingerprint", return_value=("fake",)), \
                patch.object(smartctl_resolver, "smartctl_probe_types", return_value=("scsi",)), \
                patch.object(smartctl_resolver, "_probe_cache", {}), patch.object(subprocess, "run", probe):
            result = self.env["api_smart_status"]("sda")
        self.assertEqual(result["status"], "running")
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(probe.call_args.args[0], ["smartctl", "-a", "--json=c", "-d", "scsi", "/dev/sda"])

    def test_running_sas_keeps_the_last_finished_test_and_orders_rows_numerically(self):
        result = self.sas(scsi_self_test_10=FAILED, scsi_self_test_1=DONE, scsi_self_test_0=ACTIVE)
        self.assertEqual(result["status"], "running")
        self.assertEqual(result["test_type"], "short")
        self.assertNotIn("progress", result)
        self.assertEqual(result["last_test"], {"status": "passed", "type": "long",
                                              "lifetime_hours": 811, "timestamp": "Completed"})
        rows = result["smart_data"]["self_test_history"]
        self.assertEqual([row["status"] for row in rows], ["passed", "failed"])
        self.assertEqual(rows[1]["status_str"], "Failed in first segment")

    def test_active_first_row_even_when_request_sense_gives_no_progress(self):
        result = self.sas(scsi_self_test_status={"in_progress": False},
                          scsi_self_test_0={"result": {"value": 15}})
        self.assertEqual(result["status"], "running")
        self.assertNotIn("progress", result)
        self.assertNotIn("last_test", result)
        self.assertEqual(result["smart_data"]["self_test_history"], [])

    def test_newer_completion_percentage_is_already_the_completed_fraction(self):
        for percent in (0, 42, 100):
            with self.subTest(percent=percent):
                result = self.sas(scsi_self_test_status={"in_progress": True, "completion_percent": percent},
                                  scsi_self_test_0=DONE)
                self.assertEqual((result["status"], result["progress"]), ("running", percent))
                self.assertNotIn("test_type", result)
                self.run.assert_not_called()

    def test_old_in_progress_row_cannot_keep_a_finished_test_running(self):
        result = self.sas(scsi_self_test_0=FAILED, scsi_self_test_1=ACTIVE)
        self.assertEqual(result["status"], "idle")
        self.assertEqual(result["last_test"]["status"], "failed")
        self.assertEqual(len(result["smart_data"]["self_test_history"]), 1)

    def test_abort_reset_or_reserved_result_cannot_replace_the_last_completed_test(self):
        for value in (1, 2, *range(8, 15)):
            with self.subTest(value=value):
                result = self.sas(scsi_self_test_0={"result": {"value": value}}, scsi_self_test_1=DONE)
                self.assertEqual(result["status"], "idle")
                self.assertEqual(result["last_test"]["status"], "passed")
                self.assertEqual(len(result["smart_data"]["self_test_history"]), 1)

    def test_only_aborted_tests_have_no_verdict(self):
        result = self.sas(scsi_self_test_log={"table": [{"result": {"value": 1}},
                                                       {"result": {"value": 2}}]})
        self.assertNotIn("last_test", result)
        self.assertEqual(result["smart_data"]["self_test_history"], [])

    def test_scsi_errors_and_failed_segments_still_fail(self):
        for value in range(3, 8):
            with self.subTest(value=value):
                result = self.sas(scsi_self_test_0={"result": {"value": value}}, scsi_self_test_1=DONE)
                self.assertEqual(result["last_test"]["status"], "failed")
                self.assertEqual(len(result["smart_data"]["self_test_history"]), 2)

    def test_incomplete_entries_and_invalid_percentages_are_not_invented(self):
        result = self.sas(scsi_self_test_status={"in_progress": True, "completion_percent": 255},
                          scsi_self_test_0={"code": {"value": 2}}, scsi_self_test_1=None)
        self.assertEqual(result["status"], "running")
        self.assertNotIn("progress", result)
        self.assertNotIn("last_test", result)

    def test_table_form_and_remaining_percentage_still_work(self):
        result = self.sas(scsi_self_test={"status": {"value": 15, "remaining_percent": 58}},
                          scsi_self_test_log={"table": [DONE]})
        self.assertEqual(result["progress"], 42)
        self.assertEqual(result["last_test"]["lifetime_hours"], 811)
        self.run.assert_not_called()

    def test_text_fallback_reads_only_the_first_row_and_preserves_probe_type(self):
        report = {"device": {"protocol": "SCSI"}}
        line = "# 1  Background short  Self test in progress ...   6     NOW"
        result = self.status(report, output=line)
        self.assertEqual(result["status"], "running")
        self.assertEqual(self.run.call_args.args[0], ["smartctl", "-l", "selftest", "-d", "scsi", "/dev/sda"])
        result = self.status(report, output="# 1  Background long  Completed\n" + line.replace("# 1", "#10"))
        self.assertEqual(result["status"], "idle")
        result = self.status(report, output="Self-test execution status:\t58% of test remaining\n" + line)
        self.assertEqual(result["progress"], 42)

    def test_ata_progress_and_history_are_unchanged(self):
        result = self.status({"device": {"protocol": "ATA"},
                              "ata_smart_data": {"self_test": {"status": {"value": 241, "remaining_percent": 70}}},
                              "ata_smart_self_test_log": {"standard": {"table": [
                                  {"type": {"string": "Short offline"}, "status": {"passed": True}}]}}},
                             probe="sat")
        self.assertEqual((result["status"], result["progress"]), ("running", 30))
        self.assertEqual(result["last_test"]["status"], "passed")

    def test_nvme_still_uses_its_own_self_test_log(self):
        result = self.status({}, name="nvme0n1", probe=None, output=json.dumps({
            "Current Device Self-Test Operation": 2, "Current Device Self-Test Completion": 37}))
        self.assertEqual((result["status"], result["progress"], result["test_type"]), ("running", 37, "long"))


if __name__ == "__main__":
    unittest.main()
