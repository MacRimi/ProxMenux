"""A recovery that brought the installation back from its verified backup is
confirmed even when the application does not answer: it is as it was before
the operation, and a recovery left pending would only block the container."""

from contextlib import ExitStack
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402

RECORD = {"vmid": 135, "installation_id": "x", "template": {}, "deployment": {},
          "observed": {"archive_path": "/a.tar", "resolved_registry_digest": "sha256:a", "image": {}}}


def recover(check, run=None, **extra):
    state = {"vmid": 135, "id": "op", "record": RECORD, "was_running": True, "backup": "/b.tar.zst", **extra}
    with ExitStack() as stack:
        mocks = {name: stack.enter_context(patch.object(transaction, name, **options)) for name, options in {
            "msg_info": {}, "msg_ok": {}, "msg_warn": {}, "log": {}, "checkpoint": {},
            "translate": {"side_effect": lambda text: text},
            "owned": {"return_value": b""}, "restored_record": {"return_value": RECORD},
            "cleanup_restored_format_dirs": {}, "check_runtime_mounts": {},
            "run": run or {"return_value": b"status: running"}, "healthcheck": check, "stop": {},
            "discard_stage": {"return_value": True}, "release_local_recovery": {}}.items()}
        for module, names in ((transaction.host_mounts, ("verify_sources", "verify_observation")),
                              (transaction.gpu_devices, ("verify", "check", "validate_runtime", "verify_observation")),
                              (transaction.runtime_settings, ("restore",)), (transaction.public_routes, ("restore",)),
                              (transaction.usb_passthrough, ("write_rules",))):
            for name in names:
                mocks[name] = stack.enter_context(patch.object(module, name))
        mocks["observe"] = stack.enter_context(patch.object(transaction.instances, "observe", return_value={}))
        mocks["write"] = stack.enter_context(patch.object(transaction.instances, "write"))
        stack.enter_context(patch.object(transaction.instances, "location", return_value=Path("/r/135/x.json")))
        stack.enter_context(patch.object(transaction.zfs_recovery, "is_fast", return_value=False))
        transaction.complete_recovery(Path("/r"), Path("/r/135/transactions/op/transaction.json"), state)
    return mocks


class RecoveryWithoutAnswer(unittest.TestCase):
    def test_an_application_that_does_not_answer_is_confirmed_with_a_warning(self):
        mocks = recover({"side_effect": ValueError("The restored service stopped; the recovery is not confirmed")})
        mocks["msg_warn"].assert_called_once()
        self.assertIn("does not respond", mocks["msg_warn"].call_args.args[0])
        mocks["validate_runtime"].assert_not_called()
        written = mocks["write"].call_args.args[1]
        self.assertEqual(written["recovered_transaction"], "op")
        mocks["checkpoint"].assert_called_with(Path("/r/135/transactions/op/transaction.json"),
                                               unittest.mock.ANY, "rolled-back")

    def test_an_application_that_answers_is_confirmed_as_before(self):
        mocks = recover({"return_value": "http://192.168.0.99:4040/"})
        mocks["msg_warn"].assert_not_called()
        mocks["validate_runtime"].assert_called_once()
        mocks["checkpoint"].assert_called_with(unittest.mock.ANY, unittest.mock.ANY, "rolled-back")

    def test_the_check_learned_before_the_operation_is_used(self):
        learned = {"scheme": "http", "port": 9200, "path": "/", "timeout_seconds": 240}
        mocks = recover({"return_value": "http://192.168.0.99:9200/"}, probed_healthcheck=learned)
        self.assertEqual(mocks["healthcheck"].call_args.kwargs["check"], learned)
        mocks = recover({"return_value": "http://192.168.0.99:4040/"})
        self.assertIsNone(mocks["healthcheck"].call_args.kwargs["check"])

    def test_a_container_that_only_has_to_keep_running_is_reported_so(self):
        mocks = recover({"return_value": None}, probed_healthcheck={"type": "running", "timeout_seconds": 90,
                                                                     "stability_seconds": 20})
        self.assertIn(unittest.mock.call("Container running steadily"), mocks["msg_ok"].call_args_list)
        mocks["checkpoint"].assert_called_with(unittest.mock.ANY, unittest.mock.ANY, "rolled-back")


def failed_start(*args):
    """A restored container whose configuration does not start."""
    if args[:2] == ("pct", "status"):
        return b"status: stopped"
    if args[:2] == ("pct", "start"):
        error = RuntimeError("pct failed with exit code 255")
        error.stderr = b"startup for container '135' failed\nunable to get PID for CT 135 (not running?)\n\n"
        raise error
    return b""


class RecoveryWithoutStart(unittest.TestCase):
    def test_a_restored_container_that_does_not_start_is_confirmed_with_a_warning(self):
        mocks = recover({}, run={"side_effect": failed_start})
        mocks["healthcheck"].assert_not_called()
        mocks["validate_runtime"].assert_not_called()
        mocks["msg_warn"].assert_called_once()
        warning = mocks["msg_warn"].call_args.args[0]
        self.assertIn("the container does not start:", warning)
        self.assertIn("unable to get PID for CT 135 (not running?)", warning)
        self.assertNotIn(unittest.mock.call("Container started"), mocks["msg_ok"].call_args_list)
        self.assertEqual(mocks["write"].call_args.args[1]["recovered_transaction"], "op")
        mocks["checkpoint"].assert_called_with(unittest.mock.ANY, unittest.mock.ANY, "rolled-back")
        mocks["release_local_recovery"].assert_called_once()

    def test_the_reason_falls_back_to_the_error(self):
        self.assertEqual(transaction.start_failure(RuntimeError("pct failed with exit code 255")),
                         "pct failed with exit code 255")


if __name__ == "__main__":
    unittest.main()
