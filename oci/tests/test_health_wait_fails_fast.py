"""A container whose application ends while its check waits stops the wait at
once with a clear error: Proxmox may still list it as running while LXC is
stopping it. An application that is only slow keeps the whole time of its
check."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402
import oci_stack_native  # noqa: E402

INSTALLER = (ROOT / "remote/install_oci.sh").read_text()
HTTP = {"scheme": "http", "port": 4001, "path": "/", "timeout_seconds": 180, "stability_seconds": 4}


def fake_run(state, calls):
    def run(*args):
        calls.append(args)
        if args[:2] == ("pct", "status"):
            return b"status: running\n"
        if args[0] == "lxc-info":
            if state is None:
                raise RuntimeError("lxc-info failed")
            return state.encode() + b"\n"
        return b""
    return run


class PythonChecks(unittest.TestCase):
    def setUp(self):
        for item in (patch.object(transaction.time, "sleep"), patch.object(transaction, "log"),
                     patch.object(transaction, "space_note", return_value="")):
            item.start()
            self.addCleanup(item.stop)

    def test_lxc_stopping_the_container_is_the_end_of_the_application(self):
        for state, ended in (("STOPPING", True), ("STOPPED", True), ("ABORTING", True),
                             ("RUNNING", False), ("STARTING", False), (None, False)):
            with self.subTest(state=state), patch.object(transaction, "run", fake_run(state, [])):
                self.assertIs(transaction.init_ended(900), ended)

    def test_the_http_check_stops_waiting_at_once(self):
        with patch.object(transaction, "run", fake_run("STOPPED", [])), \
                patch.object(transaction, "probe_once", return_value=None) as probe:
            with self.assertRaisesRegex(ValueError, "stopped"):
                transaction.healthcheck(900, {}, check=dict(HTTP))
        probe.assert_called_once()

    def test_running_check_samples_the_end_of_the_wait_after_modify_and_restore(self):
        for modified, message in ((True, "after the change"), (False, "restored service stopped")):
            for seconds in (0, 1, 4):
                with self.subTest(modified=modified, seconds=seconds):
                    elapsed = 0

                    def sleep(delay):
                        nonlocal elapsed
                        elapsed += delay

                    def status(*args):
                        self.assertEqual(args, ("pct", "status", "900"))
                        return b"status: running" if elapsed < seconds else b"status: stopped"

                    with patch.object(transaction, "run", status), patch.object(transaction, "init_ended", return_value=False), \
                            patch.object(transaction.time, "sleep", sleep), patch.object(transaction.time, "monotonic", lambda: elapsed):
                        with self.assertRaisesRegex(ValueError, message):
                            transaction.healthcheck(900, {}, check={"type": "running", "stability_seconds": seconds},
                                                    modified=modified)
                    self.assertEqual(elapsed, seconds)

    def test_running_check_confirms_lxc_state_when_pct_still_says_running(self):
        for state in ("STOPPING", "RUNNING", None):
            with self.subTest(state=state), patch.object(transaction, "run", fake_run(state, [])):
                check = {"type": "running", "stability_seconds": 0}
                if state == "STOPPING":
                    with self.assertRaisesRegex(ValueError, "restored service stopped"):
                        transaction.healthcheck(900, {}, check=check)
                else:
                    self.assertIsNone(transaction.healthcheck(900, {}, check=check))

    def test_a_modified_container_is_not_called_restored(self):
        clock = iter(range(0, 10000))
        for check, run, expected in (
                (dict(HTTP), fake_run("STOPPED", []), "The application stopped after the change"),
                ({"type": "running", "stability_seconds": 20}, lambda *args: b"status: stopped",
                 "The application stopped after the change"),
                (dict(HTTP), fake_run("RUNNING", []), "The application did not pass its health check after the change")):
            with self.subTest(expected=expected), patch.object(transaction, "run", run), \
                    patch.object(transaction.time, "monotonic", lambda: next(clock)), \
                    patch.object(transaction, "probe_once", return_value=None):
                with self.assertRaises(ValueError) as failed:
                    transaction.healthcheck(900, {}, check=check, modified=True)
                self.assertEqual(str(failed.exception), expected)
                self.assertNotIn("restored", str(failed.exception))
        # A recovery still says so.
        with patch.object(transaction, "run", fake_run("STOPPED", [])), \
                patch.object(transaction, "probe_once", return_value=None), self.assertRaisesRegex(ValueError, "restored"):
            transaction.healthcheck(900, {}, check=dict(HTTP))

    def test_native_modify_checks_the_modified_container_as_such(self):
        source = (ROOT / "remote/oci_native_modify.py").read_text()
        check = source[source.index("            transaction.healthcheck(vmid, candidate['template'],"):]
        self.assertIn("modified=True)", check[:check.index("\n        observed = ")])

    def test_an_application_that_answers_is_not_asked_about(self):
        calls = []
        with patch.object(transaction, "run", fake_run("STOPPED", calls)), \
                patch.object(transaction, "probe_once", return_value="http://10.0.0.2:4001/"):
            self.assertEqual(transaction.healthcheck(900, {}, check=dict(HTTP, stability_seconds=0)),
                             "http://10.0.0.2:4001/")
        self.assertFalse([call for call in calls if call[0] == "lxc-info"])

    def test_a_slow_application_keeps_the_time_of_its_check(self):
        clock = iter(range(0, 10000))
        with patch.object(transaction, "run", fake_run("RUNNING", [])), \
                patch.object(transaction.time, "monotonic", lambda: next(clock)), \
                patch.object(transaction, "probe_once", return_value=None) as probe:
            with self.assertRaisesRegex(ValueError, "did not pass"):
                transaction.healthcheck(900, {}, check=dict(HTTP))
        self.assertGreater(probe.call_count, 50)

    def test_a_stack_member_stops_waiting_at_once(self):
        adapter = oci_stack_native.NativeAdapter.__new__(oci_stack_native.NativeAdapter)
        adapter.records = {900: {}}
        check = {"type": "http", "url": "http://10.0.0.2:8080/", "timeout_seconds": 360}
        with patch.object(adapter, "is_job", return_value=False, create=True), \
                patch.object(adapter, "service_check", return_value=check, create=True), \
                patch.object(adapter, "is_running", return_value=True, create=True), \
                patch.object(adapter, "describe", return_value="CT 900", create=True), \
                patch.object(adapter, "web_answers", side_effect=RuntimeError("no answer"), create=True) as answers, \
                patch.object(oci_stack_native.member_tx, "run", fake_run("STOPPED", [])), \
                patch.object(oci_stack_native.time, "sleep"), \
                patch.object(oci_stack_native.member_tx, "space_note", return_value=""):
            with self.assertRaisesRegex(ValueError, "A member stopped: CT 900"):
                adapter.healthcheck(900)
        answers.assert_called_once()


def shell(lxc_state):
    functions = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER, re.M | re.S).group(0)
                        for name in ("container_init_ended", "container_is_running"))
    lxc = f"printf '%s\\n' {lxc_state}" if lxc_state else "return 1"
    script = (f"VMID=900\noci_log() {{ :; }}\nsleep() {{ :; }}\npct() {{ echo 'status: running'; }}\n"
              f"lxc-info() {{ {lxc}; }}\n{functions}\n"
              "if container_is_running; then echo running; else echo stopped; fi\n")
    with tempfile.NamedTemporaryFile("w", suffix=".sh") as handle:
        handle.write(script)
        handle.flush()
        return subprocess.run(["bash", handle.name], capture_output=True, text=True, check=True).stdout.strip()


class InstallerChecks(unittest.TestCase):
    def test_startup_checks_observe_a_stop_during_the_last_sleep(self):
        for name, duration in (("first_start_steady", 5), ("running_check", 0), ("running_check", 3)):
            function = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER, re.M | re.S).group(0)
            for stop in (duration, duration + 1):
                with self.subTest(name=name, duration=duration, stop=stop):
                    script = function + """
VMID=900 RUNTIME_CONSOLE_LOG="" READY_STOPPED=0
translate() { printf '%s' "$1"; }
msg_info() { :; }; oci_uncaught_output() { :; }; oci_log() { :; }
container_is_running() { (( elapsed < stop )); }
date() { echo "$elapsed"; }
sleep() { elapsed=$((elapsed + $1)); SECONDS=$elapsed; }
unset SECONDS
RC_STABILITY=$1 stop=$2 elapsed=0 SECONDS=0
if "$3"; then echo "ok $elapsed"; else echo "failed $elapsed $READY_ERROR"; fi
"""
                    result = subprocess.run(["bash", "-euc", script, "_", str(duration), str(stop), name],
                                            capture_output=True, check=True, text=True, timeout=5)
                    if stop == duration:
                        self.assertIn(f"failed {duration} ", result.stdout)
                        self.assertIn("stopped", result.stdout)
                    else:
                        self.assertEqual(result.stdout.strip(), f"ok {duration}")

    def test_the_installer_sees_the_end_of_the_application(self):
        self.assertEqual(shell("STOPPING"), "stopped")
        self.assertEqual(shell("STOPPED"), "stopped")

    def test_a_running_or_unknown_state_is_not_an_end(self):
        self.assertEqual(shell("RUNNING"), "running")
        self.assertEqual(shell(""), "running")

    def test_every_wait_of_the_first_start_asks_it(self):
        address = re.search(r"^detect_container_ipv4\(\) \{\n.*?^\}\n", INSTALLER, re.M | re.S).group(0)
        # A stop ends the install, or behind the init goes back to the own command.
        self.assertIn("if ! container_is_running; then\n      READY_STOPPED=1\n", address)
        self.assertIn("      halt_relay_retry\n", address)
        failed = re.search(r"^ready_failed\(\) \{\n.*?^\}\n", INSTALLER, re.M | re.S).group(0)
        self.assertIn("die_container_stopped", failed)
        loop = INSTALLER[INSTALLER.index('msg_info "$(translate "Waiting for the application to respond...")"'):]
        self.assertLess(loop.index("container_is_running"), loop.index("healthcheck_probe"))


if __name__ == "__main__":
    unittest.main()
