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
    def setUp(self):
        self.queued = set()

    def run_update(self, returncode, delay=0, queued=None):
        finished = {}
        codes = list(returncode) if isinstance(returncode, list) else [returncode]
        self.calls = []
        self.options = []

        def finalize(vmid, **kwargs):
            finished.update(kwargs)
            return {}

        def run(command, **kwargs):
            self.calls.append(command)
            self.options.append(kwargs)
            return subprocess.CompletedProcess(command, codes.pop(0) if len(codes) > 1 else codes[0], "", "")

        self.clock = mock.Mock(wraps=time)
        self.clock.sleep = mock.Mock()
        scope = dict(
            time=self.clock, uuid=mock.Mock(uuid4=lambda: mock.Mock(hex="a" * 32)), os=os, re=__import__("re"),
            datetime=__import__("datetime").datetime,
            subprocess=mock.Mock(run=run, TimeoutExpired=subprocess.TimeoutExpired, DEVNULL=subprocess.DEVNULL),
            _create_lxc_update_log=lambda vmid, run_id: ("log", "/nonexistent/log"),
            _fast_guest_status=lambda vmid, kind: "running",
            _normalise_schedule_targets=lambda sched: ["oci_image"],
            _lxc_update_snapshot=lambda vmid: {},
            _lxc_update_target_labels=lambda *a: {},
            _append_lxc_update_log=lambda *a: None, _prune_lxc_update_logs=lambda *a: None,
            _finalize_lxc_update=finalize, _SCHEDULED_OCI_LOCK=__import__("threading").Lock(),
            _SCHEDULED_OCI_BUSY_ATTEMPTS=3, _SCHEDULED_OCI_BUSY_WAIT=0,
            _SCHEDULED_OCI_QUEUED=self.queued if queued is None else queued,
            _SCHEDULED_OCI_QUEUED_LOCK=__import__("threading").Lock())
        run = functions(SCRIPTS / "flask_server.py", "_run_scheduled_update", **scope)["_run_scheduled_update"]
        return run(120, {"targets": ["oci_image"], "release_delay_days": delay}), finished

    def test_an_interrupted_operation_is_named_and_skipped(self):
        result, finished = self.run_update(7)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(finished["status"], "skipped")
        self.assertIn("interrupted OCI operation needs recovery", result["reason"])
        self.assertNotIn("restored", result["reason"])

    def test_a_long_update_is_waited_for_and_never_reported_while_it_runs(self):
        result, _ = self.run_update(0)
        self.assertEqual(result["status"], "success")
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.options[0].get("timeout"))

    def test_an_image_already_up_to_date_is_skipped_without_a_notice(self):
        result, finished = self.run_update(11)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["executed_targets"], [])
        self.assertIn("already up to date", result["reason"])
        self.assertIs(finished["notify"], False)
        result, finished = self.run_update(0)
        self.assertEqual(result["executed_targets"], ["oci_image"])
        self.assertNotIn("notify", finished)

    def test_a_restore_is_named_only_when_the_engine_reports_it(self):
        result, _ = self.run_update(12)
        self.assertEqual(result["status"], "failure")
        self.assertIn("previous installation was restored", result["reason"])
        for code in (1, 99):
            result, _ = self.run_update(code)
            self.assertEqual(result["status"], "failure")
            self.assertNotIn("restored", result["reason"])

    def test_a_failure_that_left_an_operation_to_recover_is_a_failure(self):
        result, finished = self.run_update(9)
        self.assertEqual(result["status"], "failure")
        self.assertIn("needs recovery", result["reason"])
        self.assertNotIn("restored", result["reason"])
        self.assertNotIn("notify", finished)

    def test_each_refusal_has_its_own_reason(self):
        reasons = {}
        for code in (2, 4, 10):
            result, _ = self.run_update(code)
            self.assertEqual(result["status"], "skipped")
            reasons[code] = result["reason"]
        self.assertNotIn("outside ProxMenux", reasons[4])
        self.assertIn("no longer matches its OCI record", reasons[10])
        self.assertIn("no longer a registered OCI application", reasons[2])
        self.assertEqual(len(set(reasons.values())), 3)

    def test_deferrals_name_why(self):
        for code, text in ((5, "first seen less than 7 days ago"), (8, "registry could not be read"),
                           (13, "keeps moving")):
            result, _ = self.run_update(code, delay=7)
            self.assertEqual(result["status"], "deferred")
            self.assertIn(text, result["reason"])
        self.assertIn("--min-image-age-days", self.calls[-1])

    def test_a_busy_registry_is_tried_again_in_the_same_run(self):
        result, _ = self.run_update([3, 3, 0])
        self.assertEqual(result["status"], "success")
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.clock.sleep.call_count, 2)
        result, _ = self.run_update([3])
        self.assertEqual(result["status"], "skipped")
        self.assertIn("another OCI operation was running", result["reason"])
        self.assertEqual(len(self.calls), 3)

    def test_scheduled_oci_updates_run_one_after_another(self):
        lock = __import__("threading").Lock()
        lock.acquire()
        original = functions
        with mock.patch.dict(globals(), functions=lambda path, *names, **scope: original(
                path, *names, **dict(scope, _SCHEDULED_OCI_LOCK=lock))):
            import threading
            outcome = {}
            self.calls = []
            worker = threading.Thread(target=lambda: outcome.update(result=self.run_update(0)[0]))
            worker.start()
            worker.join(0.3)
            self.assertTrue(worker.is_alive())
            self.assertEqual(self.calls, [])
            lock.release()
            worker.join(5)
        self.assertEqual(outcome["result"]["status"], "success")

    def test_the_end_of_a_long_queue_still_runs(self):
        class Queue:
            """A lock whose earlier holders outlast any bounded wait."""
            def acquire(self, blocking=True, timeout=-1):
                return timeout == -1

            def release(self):
                pass

        original = functions
        with mock.patch.dict(globals(), functions=lambda path, *names, **scope: original(
                path, *names, **dict(scope, _SCHEDULED_OCI_LOCK=Queue()))):
            result, finished = self.run_update(0)
        self.assertEqual(result["status"], "success")
        self.assertEqual(finished["status"], "success")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.queued, set())

    def test_a_container_whose_previous_run_is_still_queued_is_not_queued_again(self):
        result, _ = self.run_update(0, queued={120})
        self.assertEqual(result["status"], "skipped")
        self.assertIn("previous scheduled update of this container is still running", result["reason"])
        self.assertEqual(self.calls, [])
        result, _ = self.run_update(0)
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.queued, set())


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
