"""Every wait of the engine is measured with the clock: a probe that takes
longer than the step between probes still ends the wait at its timeout, and
no single probe runs past the time the wait has left."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import install_generic_stack as generic  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_stack_native as native  # noqa: E402

REMOTE = ROOT / "remote"
INSTALLER = (REMOTE / "install_oci.sh").read_text()
HOOK = REMOTE / "stack_dependency_hook.sh"
STACKS = ("immich", "nextcloud", "paperless", "tandoor")
MAPFILE = bool(shutil.which("bash")) and subprocess.run(
    ["bash", "-c", "type mapfile"], capture_output=True).returncode == 0

UI = """
oci_log() { :; }; msg_info() { :; }; msg_ok() { :; }; msg_warn() { echo "WARN $*"; }
translate() { printf '%s' "$1"; }
oci_uncaught_output() { :; }; msg_progress() { echo "PROGRESS $*"; }
die() { echo "DIE $*"; exit 1; }
"""
# A sleep that moves the clock of bash instead of waiting.
FAKE_SLEEP = 'sleep() { echo "SLEEP $1"; SECONDS=$((SECONDS + $1)); }\n'
# A step that also counts a slow probe, for probes run in a subshell, whose
# clock does not come back. A wait that never ends stops the test.
SLOW_STEP = """STEPS=0
sleep() {
  STEPS=$((STEPS + 1)); (( STEPS < 500 )) || { echo RUNAWAY; exit 3; }
  SECONDS=$((SECONDS + $1 + SLOW))
}
"""


def function(text, name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S).group(0)


def bash(body):
    return subprocess.run(["bash", "-c", body], capture_output=True, text=True)


def shown(lines, label):
    """The elapsed seconds of each progress line of a wait."""
    return [int(re.fullmatch(rf"PROGRESS {re.escape(label)} (\d+)/\d+ s", line).group(1))
            for line in lines if line.startswith(f"PROGRESS {label} ")]


class Clock:
    """time.monotonic and time.sleep of a test: only probes and sleeps move it."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class InstallerCheck(unittest.TestCase):
    def healthcheck(self, settings, probe):
        body = UI + FAKE_SLEEP + function(INSTALLER, "startup_healthcheck") + f"""
RUNTIME_CONSOLE_LOG= VMID=150 HC_URL=http://x/ READY_TIMED_OUT=0 {settings}
container_is_running() {{ return 0; }}
healthcheck_probe() {{ echo PROBE; {probe}; }}
startup_healthcheck; echo "status=$? timed_out=$READY_TIMED_OUT ok=$HC_OK deadline=[$HC_DEADLINE]"
"""
        return bash(body).stdout.splitlines()

    def test_a_probe_slower_than_the_step_still_ends_at_the_timeout(self):
        # Each probe takes 15 s, as a request timeout of 15 s does: the check
        # ends after its 240 s, not after 120 probes.
        lines = self.healthcheck("HC_TIMEOUT=240 HC_STABILITY=0", "SECONDS=$((SECONDS + 15)); return 1")
        self.assertEqual(lines[-1], "status=1 timed_out=1 ok=0 deadline=[]")
        self.assertEqual(lines.count("PROBE"), 15)
        progress = [line for line in lines if line.startswith("PROGRESS")]
        # The clock of bash also counts the real second that may tick meanwhile.
        self.assertRegex(progress[0], r"^PROGRESS Waiting for the application to respond\.\.\. 1[78]/240 s$")
        self.assertRegex(progress[-1], r"^PROGRESS Waiting for the application to respond\.\.\. 2(3[89]|40)/240 s$")

    def test_the_last_step_waits_only_the_time_left(self):
        lines = self.healthcheck("HC_TIMEOUT=9 HC_STABILITY=0", "SECONDS=$((SECONDS + 3)); return 1")
        self.assertIn([line for line in lines if line.startswith("SLEEP")], (["SLEEP 2", "SLEEP 1"], ["SLEEP 2"]))
        self.assertEqual(lines.count("PROBE"), 2)

    def test_the_stability_window_is_measured_with_the_clock(self):
        lines = self.healthcheck("HC_TIMEOUT=100 HC_STABILITY=10", "SECONDS=$((SECONDS + 3)); return 0")
        self.assertEqual(lines[-1], "status=0 timed_out=0 ok=1 deadline=[]")
        self.assertEqual(lines.count("PROBE"), 3)
        self.assertTrue(any(re.fullmatch(r"PROGRESS Application responding; checking its stability\.\.\. [56]/10 s", line)
                            for line in lines))

    def test_a_real_slow_probe_ends_at_a_small_timeout(self):
        body = UI + function(INSTALLER, "startup_healthcheck") + """
RUNTIME_CONSOLE_LOG= VMID=150 HC_URL=http://x/ READY_TIMED_OUT=0 HC_TIMEOUT=3 HC_STABILITY=0
container_is_running() { return 0; }
healthcheck_probe() { command sleep 2; return 1; }
startup_healthcheck; echo "status=$? timed_out=$READY_TIMED_OUT"
"""
        started = time.monotonic()
        lines = bash(body).stdout.splitlines()
        self.assertEqual(lines[-1], "status=1 timed_out=1")
        # Counted in steps of 2 s, two probes of 2 s and two steps: 8 s.
        self.assertLess(time.monotonic() - started, 6)

    def test_no_request_runs_past_the_time_left(self):
        body = "exec 3>&1\n" + function(INSTALLER, "healthcheck_probe_url") + """
VMID=150 HC_REQUEST_TIMEOUT=15 CURL_ARGS=(-fsS --max-time 15)
oci_curl() { shift; echo "CURL $*" >&3; return 7; }
HC_DEADLINE=""; healthcheck_probe_url http://x/
SECONDS=100; HC_DEADLINE=300; healthcheck_probe_url http://x/
SECONDS=100; HC_DEADLINE=99; healthcheck_probe_url http://x/
SECONDS=100; HC_DEADLINE=104; healthcheck_probe_url http://x/
HC_ANY_STATUS=true; CURL_ARGS=(-sS --max-time 15); SECONDS=100; HC_DEADLINE=104; healthcheck_probe_url http://x/
"""
        lines = bash(body).stdout.splitlines()
        self.assertEqual(lines[:3], ["CURL -fsS --max-time 15 http://x/", "CURL -fsS --max-time 15 http://x/",
                                     "CURL -fsS --max-time 15 --max-time 1 http://x/"])
        self.assertIn(lines[3], ("CURL -fsS --max-time 15 --max-time 4 http://x/",
                                 "CURL -fsS --max-time 15 --max-time 3 http://x/"))
        self.assertRegex(lines[4], r"^CURL -sS --max-time 15 --max-time [34] http://x/$")

    def assert_ends_at(self, seen, timeout, step):
        # The wait stops at the first look after its timeout; the clock of
        # bash may add the real second that ticks meanwhile.
        self.assertTrue(seen, "no progress shown")
        self.assertGreaterEqual(seen[-1], timeout)
        self.assertLessEqual(seen[-1], timeout + step + 1)
        self.assertEqual(seen, sorted(seen))

    def test_the_address_wait_ends_at_its_30_seconds_with_a_slow_probe(self):
        body = UI + SLOW_STEP + function(INSTALLER, "detect_container_ipv4") + """
SLOW=3 VMID=150 PROBES=0
container_is_running() { PROBES=$((PROBES + 1)); return 0; }
own_ipv4() { return 1; }; lxc-info() { :; }; pct() { :; }
SECONDS=0; detect_container_ipv4; echo "probes=$PROBES ip=[$IP] end=$SECONDS"
"""
        lines = bash(body).stdout.splitlines()
        seen = shown(lines, "Waiting for the network address...")
        # Each pass takes 5 s: 7 probes, not the 15 of a count of steps.
        self.assertRegex(lines[-1], r"^probes=[67] ip=\[\] end=3[0-5]$")
        self.assertIn("WARN No IPv4 address was detected after 30 seconds.", lines)
        self.assertRegex(" ".join(map(str, seen[:2])), r"^[56] 1[01]")
        self.assert_ends_at(seen, 30, 5)

    def test_the_address_wait_does_not_count_the_retry_behind_the_init(self):
        body = UI + SLOW_STEP + function(INSTALLER, "detect_container_ipv4") + """
SLOW=0 VMID=150 RETRIED=0
container_is_running() { (( RETRIED == 1 )); }
halt_relay_retry() { RETRIED=1; SECONDS=$((SECONDS + 100)); }
own_ipv4() { return 1; }; lxc-info() { :; }; pct() { :; }
SECONDS=0; detect_container_ipv4; echo "end=$SECONDS"
"""
        lines = bash(body).stdout.splitlines()
        self.assertRegex(lines[-1], r"^end=13[0-2]$")
        self.assert_ends_at(shown(lines, "Waiting for the network address..."), 30, 2)

    def test_the_password_waits_end_at_their_timeout_with_a_slow_probe(self):
        for name, call, label, step in (
                ("capture_console_credential", 'capture_console_credential "$EMPTY" "pw=(.*)" 10',
                 "Waiting for the temporary password...", 1),
                ("capture_container_file_credential", 'capture_container_file_credential 150 /pw "" 20',
                 "Waiting for the password of the application...", 3)):
            with self.subTest(name=name):
                body = UI + SLOW_STEP + function(INSTALLER, name) + f"""
SLOW=4 EMPTY=$(mktemp); pct() {{ :; }}
SECONDS=0; {call} 2>&1; echo "status=$? end=$SECONDS"; rm -f "$EMPTY"
"""
                lines = bash(body).stdout.splitlines()
                seen = shown(lines, label)
                self.assertRegex(lines[-1], r"^status=[01] end=\d+$")
                # One pass is the step and a probe of 4 s, not the step alone.
                self.assertLessEqual(len(seen), -(-int(call.split()[-1]) // (step + 4)))
                self.assertRegex(str(seen[0]), rf"^{step + 4}|{step + 5}$")
                self.assert_ends_at(seen, int(call.split()[-1]), step + 4)

    @unittest.skipUnless(shutil.which("jq"), "needs jq")
    def test_the_jellyfin_wait_ends_at_its_timeout_with_a_slow_probe(self):
        configuration = json.dumps({"id": "encoding", "type": "jellyfin-encoding-xml", "timeout_seconds": 30,
                                    "candidate_paths": ["/config/encoding.xml"]})
        body = UI + SLOW_STEP + function(INSTALLER, "apply_post_start_configuration") + f"""
SLOW=0 VMID=150 PROBES=0
die() {{ echo "DIE $* probes=$PROBES"; exit 1; }}
pct() {{ PROBES=$((PROBES + 1)); SECONDS=$((SECONDS + 10)); return 1; }}
SECONDS=0; apply_post_start_configuration '{configuration}'
"""
        lines = bash(body).stdout.splitlines()
        # A probe of 10 s and the step of 2 s: 3 probes, not 15.
        self.assertEqual(lines[-1], "DIE Jellyfin did not create encoding.xml before the timeout probes=3")
        seen = shown(lines, "Waiting for the initial Jellyfin configuration...")
        self.assertRegex(" ".join(map(str, seen)), r"^1[23] 2[45] 3[67]$")


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class StackInstallerWaits(unittest.TestCase):
    def test_a_command_check_ends_at_its_time_and_never_runs_past_it(self):
        with tempfile.TemporaryDirectory() as folder:
            tool = Path(folder) / "timeout"
            tool.write_text('#!/bin/bash\necho "LIMIT $1" >&3\nexit 1\n')
            tool.chmod(0o755)
            for name in STACKS:
                with self.subTest(stack=name):
                    text = (REMOTE / f"install_{name}_stack.sh").read_text()
                    # Each failed attempt takes 10 s: a budget of 5 attempts of
                    # 3 s ends after three, each cut to the time left.
                    body = (f'exec 3>&1\nPATH="{folder}:$PATH"\n' + UI + 'sleep() { SECONDS=$((SECONDS + 10)); }\n'
                            + function(text, "wait_command") + "wait_command PostgreSQL 5 pg_isready\n")
                    # The clock of bash also counts the real second that may tick meanwhile.
                    self.assertIn(bash(body).stdout.splitlines(),
                                  [["LIMIT 15", f"LIMIT {left}", "LIMIT 1", "DIE Health check failed: PostgreSQL"]
                                   for left in (5, 4)])

    def test_every_attempt_of_a_pct_exec_probe_still_fits(self):
        with tempfile.TemporaryDirectory() as folder:
            tool = Path(folder) / "timeout"
            tool.write_text('#!/bin/bash\necho TRY >&3\nexit 1\n')
            tool.chmod(0o755)
            for name in STACKS:
                with self.subTest(stack=name):
                    text = (REMOTE / f"install_{name}_stack.sh").read_text()
                    # A probe of 1 s and the step of 2 s: the 60 attempts of
                    # the database wait all run before it gives up.
                    body = (f'exec 3>&1\nPATH="{folder}:$PATH"\n' + UI + SLOW_STEP + "SLOW=1\n"
                            + function(text, "wait_command") + "wait_command PostgreSQL 60 pg_isready\n")
                    lines = bash(body).stdout.splitlines()
                    self.assertEqual(lines[-1], "DIE Health check failed: PostgreSQL")
                    self.assertGreaterEqual(lines.count("TRY"), 60)

    def ready_loop(self, name, address):
        text = (REMOTE / f"install_{name}_stack.sh").read_text()
        start = text.index("  READY_DEADLINE=")
        loop = text[start:text.index("\n  done\n", start) + 8]
        # The request hangs until its --max-time, up to 25 s.
        body = UI + SLOW_STEP + f"""
SLOW=0 APPLICATION_ID=150 APPLICATION_IP=10.0.0.9
lxc-info() {{ printf '%s\\n' 10.0.0.9 {address}; }}
pct() {{ echo "status: running"; }}; print_first_boot_diagnostics() {{ :; }}
oci_curl() {{
  local limit
  while [[ $1 != --max-time ]]; do shift; done
  limit=$2
  echo "ASKED $limit LEFT $((READY_DEADLINE - SECONDS))" >&3
  SECONDS=$((SECONDS + (limit < 25 ? limit : 25)))
  return 7
}}
# Unset Bash's special timer so only the simulated probes and sleeps
# advance SECONDS, even if address discovery crosses a real second.
unset SECONDS
exec 3>&1; SECONDS=0
{loop}echo "end=$SECONDS"
"""
        return bash(body).stdout.splitlines()

    def test_the_first_answer_of_the_application_is_waited_for_with_the_clock(self):
        for name, seconds in (("nextcloud", 240), ("paperless", 360), ("tandoor", 360)):
            with self.subTest(stack=name):
                lines = self.ready_loop(name, "10.0.0.5")
                asked = [line.split() for line in lines if line.startswith("ASKED")]
                # Requests of up to 25 s and a step of 2 s: about one request
                # every 27 s, not one every 2 s.
                self.assertLessEqual(len(asked), -(-seconds // 27) + 1)
                self.assertGreaterEqual(len(asked), seconds // 27)
                for _, limit, _, left in asked:
                    self.assertLessEqual(int(limit), max(int(left), 1))
                self.assertEqual(asked[0][1], str(seconds))
                end = int(lines[-1].removeprefix("end="))
                self.assertGreaterEqual(end, seconds)
                self.assertLessEqual(end, seconds + 1)

    def test_a_missing_address_still_ends_at_the_timeout(self):
        for name, seconds in (("nextcloud", 240), ("paperless", 360), ("tandoor", 360)):
            with self.subTest(stack=name):
                lines = self.ready_loop(name, "")
                self.assertFalse([line for line in lines if line.startswith("ASKED")])
                end = int(lines[-1].removeprefix("end="))
                self.assertGreaterEqual(end, seconds)
                self.assertLessEqual(end, seconds + 3)


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class RcloneMountWaits(unittest.TestCase):
    def test_the_mount_wait_shows_and_ends_at_its_120_seconds(self):
        text = (REMOTE / "configure_rclone_mount.sh").read_text()
        start = text.index("STARTED=$SECONDS\nwhile (( SECONDS - STARTED < 120 ))")
        loop = text[start:text.index("\ndone\n", start) + 6]
        # Each pass also waits 2 s for pct status.
        body = UI + SLOW_STEP + f"""
SLOW=2 VMID=150 PUBLISHED_RW=/rw PUBLISHED_RO=/ro
mountpoint() {{ return 1; }}; pct() {{ echo "status: running"; }}
SECONDS=0
{loop}echo "end=$SECONDS"
"""
        lines = bash(body).stdout.splitlines()
        seen = shown(lines, "Waiting for the FUSE mount:")
        self.assertRegex(" ".join(map(str, seen[:2])), r"^[34] [67]")
        self.assertLessEqual(len(seen), 40)
        self.assertGreaterEqual(seen[-1], 120)
        self.assertLessEqual(seen[-1], 124)

    def test_the_remote_check_waits_60_seconds_for_rclone(self):
        text = (REMOTE / "configure_rclone_mount.sh").read_text()
        start = text.index("  STARTED=$SECONDS\n  while (( SECONDS - STARTED < 60 ))")
        loop = text[start:text.index("\n  done\n", start) + 8]
        body = UI + SLOW_STEP + f"""
SLOW=0 VMID=150 TRIES=0
pct() {{ TRIES=$((TRIES + 1)); SECONDS=$((SECONDS + 1)); return 1; }}
SECONDS=0
{loop}echo "tries=$TRIES end=$SECONDS"
"""
        self.assertRegex(bash(body).stdout.splitlines()[-1], r"^tries=(29|30) end=6[01]$")


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq") and shutil.which("python3"), "needs bash, jq and python3")
class DependencyHook(unittest.TestCase):
    def probe(self, check, left):
        text = HOOK.read_text()
        functions = text[text.index("# $3: the seconds the check has left"):text.index("\nstart_dependencies()")]
        body = ("exec 3>&1\n" + functions + 'in_member_network() { shift; echo "$*" >&3; }\n'
                'timeout() { echo "timeout $1" >&3; }\n'
                f"dependency_is_healthy 4801 '{json.dumps(check)}' {left}\n")
        return bash(body).stdout.splitlines()

    def test_no_probe_runs_past_the_time_left(self):
        http = {"type": "http", "url": "http://10.77.5.31:8080/"}
        self.assertEqual(self.probe(http, ""), ["curl -fsS --max-time 3 http://10.77.5.31:8080/"])
        self.assertEqual(self.probe(http, 40), ["curl -fsS --max-time 3 http://10.77.5.31:8080/"])
        self.assertEqual(self.probe(http, 2), ["curl -fsS --max-time 2 http://10.77.5.31:8080/"])
        self.assertEqual(self.probe(http, -5), ["curl -fsS --max-time 1 http://10.77.5.31:8080/"])
        if MAPFILE:
            self.assertEqual(self.probe({"type": "exec", "argv": ["pg_isready"]}, 7), ["timeout 7"])
        tcp = self.probe({"type": "tcp", "host": "10.77.5.31", "port": 5432}, 2)
        self.assertEqual(tcp[0].split()[-3:], ["10.77.5.31", "5432", "2"])

    def test_the_wait_ends_at_its_timeout_with_a_slow_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state, tools = root / "state", root / "bin"
            for directory in (state, tools, root / "priv", root / "lock", root / "lxc"):
                directory.mkdir()
            tools_text = {
                "pct": '#!/bin/bash\ncase $1 in status) echo "status: running" ;; config) echo "arch: amd64" ;; esac\n',
                "sleep": "#!/bin/bash\nexit 0\n",
                "flock": "#!/bin/bash\nexit 0\n",
                # The request takes up to 3 s and never answers.
                "curl": ('#!/bin/bash\nwhile [[ $1 != --max-time ]]; do shift; done\n'
                         'echo "$2" >>"$STUB_STATE/limits"\n/bin/sleep $(( $2 < 3 ? $2 : 3 ))\nexit 28\n'),
            }
            for name, content in tools_text.items():
                (tools / name).write_text(content)
                (tools / name).chmod(0o755)
            script = HOOK.read_text()
            for old, new in (("PATH=/usr/sbin:/usr/bin:/sbin:/bin", f"PATH={tools}:{os.environ['PATH']}"),
                             ("/etc/pve/priv/", f"{root}/priv/"), ("/run/lock/", f"{root}/lock/"),
                             ("LXC_CONFIGS=/etc/pve/lxc", f"LXC_CONFIGS={root}/lxc")):
                script = script.replace(old, new)
            hook = root / "hook.sh"
            hook.write_text(script)
            (root / "priv" / "proxmenux-stack-110.json").write_text(json.dumps({"schema": 1, "dependencies": [
                {"vmid": 112, "label": "PostgreSQL",
                 "healthcheck": {"type": "http", "url": "http://10.77.5.31:8080/", "timeout_seconds": 4}}]}))
            started = time.monotonic()
            result = subprocess.run(["bash", str(hook), "110", "pre-start"], capture_output=True, text=True,
                                    env=dict(os.environ, STUB_STATE=str(state)))
            spent = time.monotonic() - started
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("PostgreSQL (CT 112) did not pass its health check within 4s", result.stderr)
            limits = [int(value) for value in (state / "limits").read_text().split()]
            self.assertEqual(limits[0], 3)
            self.assertLessEqual(len(limits), 2)
            self.assertTrue(all(limit <= 3 for limit in limits))
            self.assertIn(limits[1:], ([], [1]))
            # Counted in steps of 2 s, three probes of 3 s: 9 s.
            self.assertLess(spent, 7)


class TransactionCheck(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        for item in (patch.object(transaction.time, "monotonic", self.clock.monotonic),
                     patch.object(transaction.time, "sleep", self.clock.sleep),
                     patch.object(transaction, "log"), patch.object(transaction, "space_note", return_value=""),
                     patch.object(transaction, "init_ended", return_value=False),
                     patch.object(transaction.uncaught_log, "report"),
                     patch.object(transaction, "run", return_value=b"status: running\n")):
            item.start()
            self.addCleanup(item.stop)

    def test_a_probe_slower_than_the_step_still_ends_at_the_timeout(self):
        deadlines = []

        def probe(vmid, check, config, deadline=None):
            deadlines.append(deadline)
            self.clock.now += 15
        check = {"scheme": "http", "port": 4001, "path": "/", "timeout_seconds": 60, "request_timeout_seconds": 15}
        with patch.object(transaction, "probe_once", side_effect=probe), \
                self.assertRaisesRegex(ValueError, "did not pass"):
            transaction.healthcheck(900, {}, check=check)
        self.assertEqual(len(deadlines), 4)
        self.assertEqual(set(deadlines), {1060.0})
        self.assertLessEqual(self.clock.now, 1060 + 15 + 2)

    def test_each_request_is_cut_to_the_time_left(self):
        asked = []

        def curl(args):
            asked.append(args[args.index("--max-time") + 1])
            self.clock.now += 2.5
            return b"", 7
        check = {"scheme": "http", "port": 4001, "alternative_ports": [8080], "path": "/",
                 "timeout_seconds": 60, "request_timeout_seconds": 15}
        with patch.object(transaction, "probe_http", side_effect=curl):
            self.assertIsNone(transaction.probe_urls(check, ["curl"], "10.0.0.2"))
            self.assertIsNone(transaction.probe_urls(check, ["curl"], "10.0.0.2", deadline=self.clock.now + 4))
            self.assertIsNone(transaction.probe_urls(check, ["curl"], "10.0.0.2", deadline=self.clock.now - 3))
        self.assertEqual(asked, ["15", "15", "4", "1", "1", "1"])


class StackMemberCheck(unittest.TestCase):
    def adapter(self, check):
        adapter = native.NativeAdapter.__new__(native.NativeAdapter)
        adapter.records = {900: {"deployment": {}}}
        adapter.services = {900: {}}
        for name, value in (("is_job", False), ("service_check", check), ("is_running", True),
                            ("describe", "CT 900")):
            item = patch.object(adapter, name, return_value=value, create=True)
            item.start()
            self.addCleanup(item.stop)
        return adapter

    def setUp(self):
        self.clock = Clock()
        for item in (patch.object(native.time, "monotonic", self.clock.monotonic),
                     patch.object(native.time, "sleep", self.clock.sleep),
                     patch.object(native.member_tx, "init_ended", return_value=False),
                     patch.object(native.member_tx, "space_note", return_value=""),
                     patch.object(native.uncaught_log, "report")):
            item.start()
            self.addCleanup(item.stop)

    def test_a_probe_slower_than_the_step_still_ends_at_the_timeout(self):
        left = []

        def slow(vmid, check, seconds):
            left.append(seconds)
            self.clock.now += 15
            raise RuntimeError("no answer")
        adapter = self.adapter({"type": "http", "url": "http://10.77.5.31:8080/", "timeout_seconds": 60})
        with patch.object(adapter, "web_answers", side_effect=slow, create=True), \
                self.assertRaisesRegex(ValueError, "did not pass its service check"):
            adapter.service_ready(900)
        self.assertEqual(left, [60, 43, 26, 9])

    def test_each_probe_gets_the_time_left_after_the_container_check(self):
        left = []

        def slow_status(vmid):
            self.clock.now += 2.5
            return True

        def probe(vmid, check, seconds):
            left.append(seconds)
            self.clock.now += 20
            raise RuntimeError("no answer")
        adapter = self.adapter({"type": "tcp", "host": "10.77.5.31", "port": 5432, "timeout_seconds": 30})
        with patch.object(adapter, "is_running", side_effect=slow_status), \
                patch.object(adapter, "tcp_answers", side_effect=probe, create=True), \
                self.assertRaisesRegex(ValueError, "did not pass its service check"):
            adapter.service_ready(900)
        self.assertEqual(left, [27.5, 3.0])

    def test_a_tcp_probe_is_cut_to_the_time_left(self):
        calls = []
        adapter = self.adapter({"type": "tcp", "host": "10.77.5.31", "port": 5432, "timeout_seconds": 60})
        with patch.object(native, "container_namespace", return_value=["nsenter", "--net=/proc/1/ns/net"]), \
                patch.object(native.member_tx, "run", side_effect=lambda *args: calls.append(args) or b""):
            adapter.tcp_answers(900, {"host": "10.77.5.31", "port": 5432}, 2.5)
            adapter.tcp_answers(900, {"host": "10.77.5.31", "port": 5432})
        self.assertEqual([call[-3:] for call in calls], [("2", "10.77.5.31", "5432"), ("5", "10.77.5.31", "5432")])

    def test_a_web_probe_is_cut_to_the_time_left(self):
        asked = []
        adapter = self.adapter({})
        with patch.object(native, "container_curl", return_value=["curl"]), \
                patch.object(native.member_tx, "probe_http",
                             side_effect=lambda args: asked.append(args[args.index("--max-time") + 1]) or (b"", 7)):
            for left in (2.5, None):
                with self.assertRaises(RuntimeError):
                    adapter.web_answers(900, {"url": "http://10.77.5.31:8080/", "request_timeout_seconds": 10}, left)
        self.assertEqual(asked, ["2", "10"])


class GenericStackCheck(unittest.TestCase):
    def test_a_probe_slower_than_the_step_still_ends_at_the_timeout(self):
        clock, limits = Clock(), []

        def slow(vmid, url, opener, verify_tls=False, limit=4):
            limits.append(limit)
            clock.now += 15
            raise RuntimeError("no answer")
        service = {"vmid": 900, "name": "app", "healthcheck": {"type": "http", "timeout_seconds": 20}}
        with patch.object(generic.time, "monotonic", clock.monotonic), patch.object(generic.time, "sleep", clock.sleep), \
                patch.object(generic, "run", return_value="status: running"), \
                patch.object(generic, "web_answers", side_effect=slow), \
                patch.object(generic.oci_uncaught_log, "report"), \
                self.assertRaisesRegex(RuntimeError, "HTTP check"):
            generic.wait_web(service, "http://10.0.0.2:8080/")
        self.assertEqual(limits, [4, 2])


if __name__ == "__main__":
    unittest.main()
