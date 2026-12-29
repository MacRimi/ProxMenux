"""A stack is checked the way its applications answered before the operation,
and a recovery that brought every member back closes even when one of them does
not answer. The checks of the dependencies, part of the native hook contract,
are never adapted, and nothing learned is saved in the records."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_stack_native as native  # noqa: E402
import oci_stack_transaction as stack_tx  # noqa: E402

WEB = "https://10.77.20.30:9200/"


def services(web_check=None, database_check=None, deferred=None):
    result = [{"vmid": 4802, "name": "database", "kind": "postgres",
               "healthcheck": database_check or {"type": "http", "url": "https://10.77.20.32:5432/",
                                                 "timeout_seconds": 120}},
              {"vmid": 4800, "name": "web", "frontend": True,
               "healthcheck": web_check or {"type": "http", "url": WEB, "timeout_seconds": 300}}]
    if deferred:
        result.insert(1, {"vmid": 4801, "name": "setup", "deferred_setup": True, "healthcheck": deferred})
    return result


def adapter(journal=Path("/nonexistent/journal.json"), **kwargs):
    members = [{"vmid": s["vmid"], "installation_id": str(s["vmid"]), "deployment": {}}
               for s in services(**kwargs)]
    primary = next(m for m in members if m["vmid"] == 4800)
    primary["stack"] = {"deployment": {"services": services(**kwargs)}}
    return native.NativeAdapter(Path("/nonexistent"), journal, {"primary_vmid": 4800, "members": members})


def answering(rule):
    """A probe_http that answers each request as rule(url, any_status) says."""
    calls = []

    def probe(args):
        calls.append(args)
        return rule(args[-1], "-w" in args)
    probe.calls = calls
    return probe


class Learning(unittest.TestCase):
    def learn(self, rule, running=None, uptime=86400, **kwargs):
        stack = adapter(**kwargs)
        before = copy.deepcopy(stack.services)
        probe = answering(rule)
        self.said = {"ok": [], "warn": []}
        with patch.object(native, "container_curl", return_value=["curl"]), \
                patch.object(native.member_tx, "probe_http", side_effect=probe), \
                patch.object(native.member_tx, "LEARN_SECONDS", 0), \
                patch.object(native.member_tx, "container_uptime", return_value=uptime), \
                patch.object(native.member_tx, "log"), patch.object(native, "msg_info"), \
                patch.object(native, "msg_ok", side_effect=self.said["ok"].append), \
                patch.object(native, "msg_warn", side_effect=self.said["warn"].append):
            learned = stack.learn_healthchecks(running or {"4800": True, "4801": True, "4802": True})
        # What the hook contract and the saved records are built from is untouched.
        self.assertEqual(stack.services, before)
        return stack, learned, probe.calls

    def test_tls_ended_in_front_of_the_application_gives_its_plain_address(self):
        stack, learned, _ = self.learn(lambda url, any_status: (b"", 0 if url.startswith("http://") else 35))
        self.assertEqual(learned, {"4800": {"type": "http", "url": "http://10.77.20.30:9200/", "timeout_seconds": 300}})
        self.assertEqual(stack.service_check(4800), learned["4800"])
        self.assertIn("http://10.77.20.30:9200/", self.said["ok"][0])

    def test_an_implicit_port_stays_the_port_that_answered(self):
        check = {"type": "http", "url": "https://10.77.20.30/login?next=/", "timeout_seconds": 300}
        _, learned, calls = self.learn(lambda url, any_status: (b"", 0 if url.startswith("http://") else 35),
                                       web_check=check)
        self.assertEqual(calls[0][-1], "https://10.77.20.30:443/login?next=/")
        self.assertEqual(learned["4800"]["url"], "http://10.77.20.30:443/login?next=/")

    def test_a_refused_request_gives_any_status(self):
        def rule(url, any_status):
            return (b"403", 0) if any_status else (b"", 22)
        _, learned, _ = self.learn(rule)
        self.assertEqual(learned, {"4800": {"type": "http", "url": WEB, "timeout_seconds": 300,
                                            "accept_any_status": True}})

    def test_the_same_answer_stores_nothing(self):
        stack, learned, calls = self.learn(lambda url, any_status: (b"", 0))
        self.assertEqual(learned, {})
        self.assertEqual(len(calls), 1)
        self.assertEqual(stack.service_check(4800), stack.services[4800]["healthcheck"])

    def test_no_answer_leaves_the_web_member_running(self):
        _, learned, _ = self.learn(lambda url, any_status: (b"", 7))
        self.assertEqual(learned, {"4800": dict(native.member_tx.RUNNING_CHECK)})
        self.assertEqual(len(self.said["warn"]), 1)

    def test_a_member_started_recently_keeps_its_own_check(self):
        stack, learned, _ = self.learn(lambda url, any_status: (b"", 7), uptime=60)
        self.assertEqual(learned, {})
        self.assertEqual(stack.service_check(4800), stack.services[4800]["healthcheck"])
        self.assertIn("own check", self.said["warn"][0])

    def test_no_answer_keeps_the_own_command_of_an_exec_check(self):
        check = {"type": "exec", "argv": ["healthy"], "url": WEB, "timeout_seconds": 300}
        _, learned, _ = self.learn(lambda url, any_status: (b"", 7), web_check=check)
        self.assertEqual(learned, {"4800": {"type": "exec", "argv": ["healthy"], "timeout_seconds": 300}})

    def test_dependencies_of_the_hook_contract_are_never_asked(self):
        _, learned, calls = self.learn(lambda url, any_status: (b"", 7))
        self.assertNotIn("4802", learned)
        self.assertFalse(any("10.77.20.32" in call[-1] for call in calls))

    def test_a_member_outside_the_hook_contract_is_asked(self):
        deferred = {"type": "http", "url": "http://10.77.20.31:8080/", "timeout_seconds": 120}
        _, learned, _ = self.learn(lambda url, any_status: (b"401", 0) if "10.77.20.31" in url and any_status else (b"", 22),
                                   deferred=deferred)
        self.assertTrue(learned["4801"]["accept_any_status"])

    def test_a_stopped_member_or_a_check_without_address_is_not_asked(self):
        _, learned, calls = self.learn(lambda url, any_status: (b"", 7), running={"4800": False, "4802": True})
        self.assertEqual((learned, calls), ({}, []))
        check = {"type": "exec", "argv": ["healthy"], "timeout_seconds": 300}
        _, learned, calls = self.learn(lambda url, any_status: (b"", 7), web_check=check)
        self.assertEqual((learned, calls), ({}, []))


class Checking(unittest.TestCase):
    def test_a_recovery_reads_what_was_learned_from_the_journal(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = Path(folder) / "transaction.json"
            learned = {"type": "http", "url": "http://10.77.20.30:9200/", "timeout_seconds": 300}
            journal.write_text(json.dumps({"phase": "recovering", "learned_checks": {"4800": learned}}))
            self.assertEqual(adapter(journal).service_check(4800), learned)

    def test_a_learned_check_cannot_change_what_a_member_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = Path(folder) / "transaction.json"
            check = {"type": "exec", "argv": ["healthy"], "url": WEB, "timeout_seconds": 300}
            for learned in ({"type": "exec", "argv": ["rm", "-rf", "/"], "timeout_seconds": 300},
                            {"type": "http", "url": "file:///etc/shadow", "timeout_seconds": 300},
                            {"type": "running", "timeout_seconds": 90, "argv": ["x"]}, "running"):
                journal.write_text(json.dumps({"learned_checks": {"4800": learned}}))
                with self.subTest(learned=learned):
                    self.assertEqual(adapter(journal, web_check=check).service_check(4800), check)

    def test_a_dependency_of_the_hook_contract_keeps_its_own_check(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = Path(folder) / "transaction.json"
            journal.write_text(json.dumps({"learned_checks": {"4802": dict(native.member_tx.RUNNING_CHECK)}}))
            stack = adapter(journal)
            self.assertEqual(stack.service_check(4802), stack.services[4802]["healthcheck"])

    def test_the_update_checks_the_learned_address_and_status(self):
        stack = adapter()
        stack.learned = {"4800": {"type": "http", "url": "http://10.77.20.30:9200/", "timeout_seconds": 300,
                                  "accept_any_status": True}}
        probe = answering(lambda url, any_status: (b"401", 0) if any_status and url.startswith("http://") else (b"", 35))
        with patch.object(stack, "is_running", return_value=True), \
                patch.object(native, "container_curl", return_value=["curl"]), \
                patch.object(native.member_tx, "probe_http", side_effect=probe), \
                patch.object(native.member_tx.gpu_devices, "validate_runtime"):
            stack.healthcheck(4800)
        self.assertEqual(probe.calls[-1][-1], "http://10.77.20.30:9200/")

    def test_running_member_does_not_pass_while_lxc_is_stopping(self):
        stack = adapter()
        stack.learned = {"4800": dict(native.member_tx.RUNNING_CHECK, stability_seconds=0)}
        with patch.object(stack, "is_running", return_value=True), \
                patch.object(native.member_tx, "init_ended", return_value=True), \
                patch.object(native.member_tx, "space_note", return_value=""), \
                patch.object(native.member_tx.gpu_devices, "validate_runtime"), \
                self.assertRaisesRegex(native.NotReady, "stopped"):
            stack.service_ready(4800)

    def test_a_running_check_waits_for_the_member_to_keep_running(self):
        stack = adapter()
        stack.learned = {"4800": dict(native.member_tx.RUNNING_CHECK)}
        ended = patch.object(native.member_tx, "init_ended", return_value=False)
        ended.start()
        self.addCleanup(ended.stop)
        clock = iter(range(0, 1000, 5))
        with patch.object(stack, "is_running", side_effect=[True, True, False]), \
                patch.object(native.time, "monotonic", side_effect=lambda: next(clock)), \
                patch.object(native.time, "sleep"), \
                patch.object(native.member_tx, "space_note", return_value=""), \
                self.assertRaisesRegex(ValueError, "stopped"):
            stack.healthcheck(4800)
        with patch.object(stack, "is_running", return_value=True), \
                patch.object(native.time, "monotonic", side_effect=lambda: next(clock)), \
                patch.object(native.time, "sleep"), \
                patch.object(native.member_tx.gpu_devices, "validate_runtime"), \
                patch.object(native.member_tx, "run") as run:
            stack.healthcheck(4800)
        run.assert_not_called()


class RecoveryCloses(unittest.TestCase):
    def restore(self, phase, failing=(4800,), start_error=None):
        stack = adapter()
        events, warned = [], []

        def healthcheck(vmid):
            events.append(("health", vmid))
            if vmid in failing:
                raise ValueError(f"A member did not pass its service check: {stack.describe(vmid)}")

        def start(vmid):
            if start_error:
                raise start_error
            events.append(("start", vmid))
        with patch.object(stack, "state", return_value={"phase": phase, "replacement_intent": True}), \
                patch.object(stack, "start", side_effect=start), \
                patch.object(stack, "healthcheck", side_effect=healthcheck), \
                patch.object(stack, "stop", side_effect=lambda vmid: events.append(("stop", vmid))), \
                patch.object(native.member_tx, "log"), \
                patch.object(native, "msg_warn", side_effect=warned.append):
            stack.restore_running_state({"4800": True, "4802": True}, [4802, 4800])
        return events, warned

    def test_a_restored_member_that_does_not_answer_is_reported_and_the_others_checked(self):
        events, warned = self.restore("recovering", failing=(4802,))
        self.assertEqual([e for e in events if e[0] == "health"], [("health", 4802), ("health", 4800)])
        self.assertEqual(len(warned), 1)
        self.assertIn("database (CT 4802)", warned[0])

    def test_outside_a_recovery_a_failed_check_still_stops_the_operation(self):
        with self.assertRaisesRegex(ValueError, "service check"):
            self.restore("checking")

    def test_a_member_that_cannot_start_still_fails_the_recovery(self):
        with self.assertRaisesRegex(RuntimeError, "start failed"):
            self.restore("recovering", start_error=RuntimeError("pct start failed"))

    def test_a_dependency_a_rollback_job_runs_after_must_still_answer(self):
        stack = adapter()
        stack.services[4801] = {"vmid": 4801, "name": "migrate", "healthcheck": {"type": "completed"}}
        jobs = []

        def healthcheck(vmid):
            raise ValueError(f"A member did not pass its service check: {stack.describe(vmid)}")
        with patch.object(stack, "state", return_value={"phase": "recovering", "replacement_intent": True}), \
                patch.object(stack, "start"), patch.object(stack, "stop"), \
                patch.object(stack, "healthcheck", side_effect=healthcheck), \
                patch.object(stack, "_ensure_job", side_effect=lambda vmid, force: jobs.append(vmid)), \
                patch.object(native.member_tx, "log"), patch.object(native, "msg_warn") as warning:
            with self.assertRaisesRegex(ValueError, "database"):
                stack.restore_running_state({"4800": True, "4801": True, "4802": True}, [4802, 4801, 4800])
            self.assertEqual(jobs, [])
            # A member after the last job is only reported.
            stack.restore_running_state({"4800": True, "4801": True, "4802": False}, [4802, 4801, 4800])
        self.assertEqual(jobs, [4801])
        self.assertIn("web (CT 4800)", warning.call_args.args[0])

    def test_the_stack_recovery_ends_rolled_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "transaction.json"
            stack = adapter(path)
            plan = {"operation": "update", "primary_vmid": 4800, "members": stack.plan["members"],
                    "start_order": [4802, 4800], "stop_order": [4800, 4802]}
            state = {"schema_version": 1, "id": "operation", "phase": "starting", "plan": plan,
                     "running": {"4800": True, "4802": True}, "stop_intent": True, "replacement_intent": True,
                     "backups": {"4800": {"archive": "a"}, "4802": {"archive": "b"}}}
            path.write_text(json.dumps(state))
            stubs = [patch.object(stack, name) for name in
                     ("validate", "verify_backups", "stop", "restore", "restore_contracts", "start", "finalize")]
            for stub in stubs:
                stub.start()
                self.addCleanup(stub.stop)
            warned = []
            # Each read of the clock moves past any timeout.
            clock = iter(range(0, 10 ** 6, 400))
            with patch.object(stack, "is_running", return_value=True), \
                    patch.object(native, "container_curl", return_value=["curl"]), \
                    patch.object(native.member_tx, "probe_http", return_value=(b"", 7)), \
                    patch.object(native.member_tx, "space_note", return_value=""), \
                    patch.object(native.member_tx.gpu_devices, "validate_runtime"), \
                    patch.object(native.time, "monotonic", side_effect=lambda: next(clock)), \
                    patch.object(native.time, "sleep"), \
                    patch.object(native, "msg_warn", side_effect=warned.append), \
                    patch.object(stack_tx, "msg_info"), patch.object(stack_tx, "msg_ok"):
                stack_tx.recover_state(path, state, stack)
            self.assertEqual(json.loads(path.read_text())["phase"], "rolled-back")
            self.assertEqual(len(warned), 2)


if __name__ == "__main__":
    unittest.main()
