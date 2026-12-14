"""What the Monitor does around OCI operations: power controls wait while an
operation works on a container or waits for its recovery, a scheduled run
names an interrupted operation, and an image that moves the data to another
PostgreSQL major version is not offered as an update."""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import lxc_apps  # noqa: E402
import oci_instance_info  # noqa: E402
import oci_operations  # noqa: E402
from oci_marks_fixture import Marks  # noqa: E402


def functions(path, *names, **scope):
    """Top-level functions of a module, by name, run in `scope`."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in nodes:
        node.decorator_list = []
    namespace = dict(scope)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace

INSTALLATION = "0f8fad5b-d9cb-469f-a165-70867728950e"


class OperationInProgress(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "instances"
        item = mock.patch.object(oci_instance_info, "ROOT", str(self.root))
        item.start()
        self.addCleanup(item.stop)
        self.marks = Marks(self, Path(temp.name) / "markers", self.root)
        item = mock.patch.object(oci_instance_info, "_installation", return_value=INSTALLATION)
        item.start()
        self.addCleanup(item.stop)

    def record(self, vmid, **fields):
        directory = self.root / str(vmid)
        directory.mkdir(parents=True)
        (directory / "oci-compose.json").write_text(json.dumps({"vmid": vmid, "installation_id": INSTALLATION,
                                                                "status": "installed", **fields}))

    def mark(self, vmid, started, ended, running=True):
        self.marks.write(vmid, started, ended, running)

    def test_a_running_operation_and_an_interrupted_one_hold_the_controls(self):
        self.record(120)
        self.assertFalse(oci_instance_info.operation_in_progress(120))
        self.mark(120, time.time(), None)
        self.assertTrue(oci_instance_info.operation_in_progress(120))
        self.mark(120, time.time(), time.time())
        self.assertFalse(oci_instance_info.operation_in_progress(120))
        self.record(121, pending_transaction="/fixture/transaction.json")
        self.assertTrue(oci_instance_info.operation_in_progress(121))

    def test_a_mark_left_by_an_operation_that_died_long_ago_does_not_hold_them(self):
        self.record(120)
        self.mark(120, time.time() - oci_operations._engine().LIMIT - 60, None)
        self.assertFalse(oci_instance_info.operation_in_progress(120))

    def test_a_mark_of_a_killed_operation_that_was_recovered_does_not_hold_them(self):
        self.record(120)
        self.mark(120, time.time(), None, running=False)
        self.assertFalse(oci_instance_info.operation_in_progress(120))

    def test_a_mark_of_a_killed_operation_holds_them_until_its_recovery(self):
        self.record(120, pending_transaction="/fixture/transaction.json")
        self.mark(120, time.time(), None, running=False)
        self.assertTrue(oci_operations.active(120, grace=0))
        self.assertTrue(oci_instance_info.operation_in_progress(120))

    def test_a_container_that_is_no_oci_application_is_never_held(self):
        self.assertFalse(oci_instance_info.operation_in_progress(130))


class Response:
    def __init__(self, body):
        self.body = body


class VmControlRoute(unittest.TestCase):
    def call(self, busy):
        request = mock.Mock()
        request.get_json.return_value = {"action": "start"}
        scope = dict(jsonify=Response, request=request,
                     get_cached_pvesh_cluster_resources_vm=lambda: [{"vmid": 120, "type": "lxc", "node": "pve"}])
        route = functions(SCRIPTS / "flask_server.py", "api_vm_control", **scope)["api_vm_control"]
        import lxc_check_job
        with mock.patch.object(oci_instance_info, "operation_in_progress", return_value=busy), \
                mock.patch.object(lxc_check_job, "acquire", side_effect=BlockingIOError()) as acquire:
            response, status = route(120)
        return response.body, status, acquire

    def test_an_oci_operation_answers_409_before_anything_runs(self):
        body, status, acquire = self.call(True)
        self.assertEqual(status, 409)
        self.assertIn("OCI", body["error"])
        acquire.assert_not_called()

    def test_without_one_the_control_goes_on_as_before(self):
        body, status, acquire = self.call(False)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "Another container operation is running")
        acquire.assert_called_once()


class ScheduledRunResult(unittest.TestCase):
    def run_update(self, returncode, calls=None):
        finished = {}

        def run(*a, **k):
            if calls is not None:
                calls.append(k)
            return subprocess.CompletedProcess(a, returncode, "", "")

        def finalize(vmid, **kwargs):
            finished.update(kwargs)
            return {}

        scope = dict(
            time=time, uuid=mock.Mock(uuid4=lambda: mock.Mock(hex="a" * 32)), os=os, re=__import__("re"),
            datetime=__import__("datetime").datetime,
            subprocess=mock.Mock(run=run,
                                 TimeoutExpired=subprocess.TimeoutExpired, DEVNULL=subprocess.DEVNULL),
            _create_lxc_update_log=lambda vmid, run_id: ("log", "/nonexistent/log"),
            _fast_guest_status=lambda vmid, kind: "running",
            _normalise_schedule_targets=lambda sched: ["oci_image"],
            _lxc_update_snapshot=lambda vmid: {},
            _lxc_update_target_labels=lambda *a: {},
            _append_lxc_update_log=lambda *a: None, _prune_lxc_update_logs=lambda *a: None,
            _finalize_lxc_update=finalize)
        run = functions(SCRIPTS / "flask_server.py", "_run_scheduled_update", **scope)["_run_scheduled_update"]
        return run(120, {"targets": ["oci_image"]}), finished

    def test_an_interrupted_operation_is_named_and_skipped(self):
        result, finished = self.run_update(7)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(finished["status"], "skipped")
        self.assertIn("interrupted OCI operation needs recovery", result["reason"])
        self.assertNotIn("restored", result["reason"])

    def test_a_long_update_is_waited_for_and_never_reported_while_it_runs(self):
        calls = []
        result, _ = self.run_update(0, calls)
        self.assertEqual(result["status"], "success")
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0].get("timeout"))


def image(major, digest):
    return {"manifest_digest": "sha256:" + digest * 64, "version": f"{major}.1",
            "defaults": {"Env": [f"PG_MAJOR={major}"]}}


class PostgresMajorInThePanel(unittest.TestCase):
    def versions(self, answers):
        module = mock.Mock()
        module.same_major_reference = lambda reference, current, latest: "postgres:18"
        module.postgres_major = lambda value: next((item.split("=", 1)[1] for item in
                                                    (value or {}).get("defaults", {}).get("Env", [])
                                                    if item.startswith("PG_MAJOR=")), None)
        module.same_image = lambda latest, installed: latest["manifest_digest"] == installed["manifest_digest"]
        meta = {"image_reference": "postgres:latest", "installed_digest": "sha256:" + "a" * 64,
                "architecture": "amd64", "installed_image": image(18, "a")}

        def resolve(module, reference, architecture, known=None):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(lxc_apps, "_oci_operation_running", return_value=False), \
                mock.patch.object(lxc_apps, "_oci_instance_meta", return_value=meta), \
                mock.patch.object(lxc_apps, "_oci_state_module", return_value=module), \
                mock.patch.object(lxc_apps, "_oci_resolve", side_effect=resolve):
            return lxc_apps._oci_image_versions(120, known={})

    def test_a_same_major_tag_that_does_not_answer_is_asked_again(self):
        result = self.versions([image(18, "a"), image(19, "b"), RuntimeError("unreachable")])
        self.assertEqual(result["error"], lxc_apps._OCI_REGISTRY_UNREACHABLE)
        self.assertTrue(result["registry_retry"])
        self.assertNotIn("update_available", result)
        self.assertNotIn("latest_reference", result)

    def test_a_same_major_tag_on_another_major_needs_a_migration(self):
        result = self.versions([image(18, "a"), image(19, "b"), image(19, "c")])
        self.assertFalse(result["update_available"])
        self.assertEqual(result["error"], lxc_apps._OCI_POSTGRES_MAJOR)
        self.assertNotIn("registry_retry", result)
        self.assertNotIn("latest_reference", result)

    def test_the_same_major_tag_is_followed_when_it_answers(self):
        result = self.versions([image(18, "a"), image(19, "b"), image(18, "c")])
        self.assertTrue(result["update_available"])
        self.assertEqual(result["latest_reference"], "postgres:18")
        self.assertIsNone(result.get("error"))


class ScheduleFields(unittest.TestCase):
    def test_the_schedule_keeps_no_acknowledgement_nobody_was_asked_for(self):
        ok, schedule = lxc_apps.validate_schedule({"enabled": True, "cron": "0 3 * * *", "targets": ["oci_image"],
                                                   "acknowledge_external_data": True})
        self.assertTrue(ok, schedule)
        self.assertNotIn("acknowledge_external_data", schedule)


if __name__ == "__main__":
    unittest.main()
