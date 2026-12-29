"""An application whose PID 1 does not handle the stop signal of Proxmox runs
behind a minimal init written in its `entrypoint:` line. The need is read from
/proc, the line is the only record, and nothing that reads the start command
takes the init for a command of the user."""

import contextlib
from contextlib import redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import ANY, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src"), str(Path(__file__).resolve().parent)]

import oci_halt_relay as relay  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_instance_reconcile as reconcile  # noqa: E402
import oci_stack_native as native  # noqa: E402
import oci_stack_replay as replay  # noqa: E402
from oci_installation_state import parse_config  # noqa: E402
from test_start_command_check import BASE, SSHD, build, candidate  # noqa: E402

INSTALLER = ROOT / "remote" / "install_oci.sh"
ANYTHINGLLM = "/bin/bash /usr/local/bin/docker-entrypoint.sh"
TRICKY = """/usr/bin/app 'it"s' "a b" $HOME;`id` * ''"""


@contextlib.contextmanager
def running_init(command):
    """The init under test, with the signals it is sent at their default even
    when the suite runs with them ignored, as under nohup; it and its child
    never outlive the test."""
    def defaults():
        for number in (signal.SIGHUP, signal.SIGTERM, signal.SIGWINCH):
            signal.signal(number, signal.SIG_DFL)
    process = subprocess.Popen(command, preexec_fn=defaults, start_new_session=True)
    try:
        yield process
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def lxc_split(text):
    """How LXC splits lxc.init.cmd: bare words, or words wrapped whole in one
    kind of quote, with no escapes."""
    words, state, start = [], " ", 0
    for index, char in enumerate(text):
        if state == " ":
            if char.isspace():
                continue
            start, state = index, char if char in "'\"" else "a"
        elif state == "a":
            if char.isspace():
                words.append(text[start:index])
                state = " "
        elif char == state:
            words.append(text[start + 1:index])
            state = " "
    if state == "a":
        words.append(text[start:])
    return words


def status(cgt=0, blk=0, ign=0):
    return f"Name:\tx\nSigQ:\t0/1\nSigPnd:\t0\nShdPnd:\t0\nSigBlk:\t{blk:016x}\nSigIgn:\t{ign:016x}\nSigCgt:\t{cgt:016x}\n"


class WrapperLine(unittest.TestCase):
    def test_the_script_is_one_single_quoted_word_for_lxc(self):
        self.assertNotIn("'", relay.SCRIPT)
        for text in (ANYTHINGLLM, "/usr/local/bin/wealthfolio-server", TRICKY):
            with self.subTest(text=text):
                line = relay.wrap(text, 15)
                self.assertEqual(lxc_split(line), ["/bin/sh", "-c", relay.SCRIPT, relay.NAME, "15", *lxc_split(text)])

    def test_the_original_command_is_kept_byte_for_byte_and_unwrap_is_idempotent(self):
        for text in (ANYTHINGLLM, TRICKY, "  /x  --a"):
            with self.subTest(text=text):
                line = relay.wrap(text, 15)
                self.assertTrue(line.endswith(" 15 " + text))
                self.assertTrue(relay.is_wrapped(line))
                self.assertEqual(relay.unwrap(line), text)
                self.assertEqual(relay.unwrap(relay.wrap(line, 15)), text)
                self.assertEqual(relay.unwrap(text), text)
                self.assertFalse(relay.is_wrapped(text))
        self.assertIsNone(relay.unwrap(None))

    @unittest.skipUnless(os.path.exists("/bin/sh"), "needs /bin/sh")
    def test_the_init_passes_arguments_stdin_and_the_exit_status(self):
        # Never signalled here: outside a PID namespace its relay would reach the host.
        def run(*argv, stdin=b""):
            return subprocess.run(["/bin/sh", "-c", relay.SCRIPT, relay.NAME, "15", *argv], input=stdin,
                                  capture_output=True, timeout=30)
        args = ["a b", "it's", "$HOME;`id`", '"dq"', "", "*"]
        result = run("/bin/sh", "-c", 'for a; do printf "[%s]" "$a"; done', "sh", *args)
        self.assertEqual(result.stdout.decode(), "".join(f"[{a}]" for a in args))
        self.assertEqual(run("/bin/sh", "-c", "exit 7").returncode, 7)
        self.assertEqual(run("/bin/sh", "-c", "cat", stdin=b"kept\n").stdout, b"kept\n")
        self.assertEqual(run("/nonexistent/program").returncode, 127)

    def test_outside_a_pid_namespace_the_signal_goes_to_the_application_only(self):
        # Not PID 1 here: the init must signal its child, never `kill -1`.
        self.assertIn("if [ $$ = 1 ]; then kill -$1 -1; elif", relay.SCRIPT)
        for shell in ("/bin/sh", "/bin/dash", "/bin/bash"):
            if not os.path.exists(shell):
                continue
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as folder:
                ready = Path(folder, "ready")
                child = f'trap "exit 3" TERM; : > {ready}; while :; do sleep 0.1; done'
                with running_init([shell, "-c", relay.SCRIPT, relay.NAME, "15", shell, "-c", child]) as init:
                    for _ in range(100):
                        if ready.exists():
                            break
                        time.sleep(0.05)
                    init.send_signal(signal.SIGTERM)
                    self.assertEqual(init.wait(timeout=20), 3)

    def test_the_init_passes_on_any_halt_signal_proxmox_may_send(self):
        # lxc.signal.halt may be changed in Proxmox after the line was written.
        # HUP, WINCH and TERM have the same numbers on every platform.
        self.assertIn("for g in 1 10 12 28 15 30 $s; do case $g in ($s|15|30) trap", relay.SCRIPT)
        self.assertEqual(relay.PASSED_ON, {1, 10, 12, 15, 28, 30})
        child = 'trap "exit 3" TERM; trap "exit 4" HUP; trap "exit 5" WINCH; : > {ready}; while :; do sleep 0.1; done'
        for shell in ("/bin/sh", "/bin/dash", "/bin/bash"):
            if not os.path.exists(shell):
                continue
            for written, sent, code in (("28", signal.SIGTERM, 3), ("15", signal.SIGHUP, 4),
                                        ("15", signal.SIGWINCH, 5), ("1", signal.SIGHUP, 4)):
                with self.subTest(shell=shell, written=written, sent=sent), tempfile.TemporaryDirectory() as folder:
                    ready = Path(folder, "ready")
                    with running_init([shell, "-c", relay.SCRIPT, relay.NAME, written, shell, "-c",
                                       child.format(ready=ready)]) as init:
                        for _ in range(100):
                            if ready.exists():
                                break
                            time.sleep(0.05)
                        init.send_signal(sent)
                        self.assertEqual(init.wait(timeout=20), code)

    def test_the_drain_waits_only_for_processes_left_to_the_init(self):
        # An attached session has its parent outside the namespace (PPid 0)
        # and ignores the signal: it never holds the stop.
        self.assertIn("(PPid:) echo", relay.SCRIPT)
        self.assertIn('= 1 ] && return 0', relay.SCRIPT)
        self.assertIn('(State:) [ "$b" = Z ] && break', relay.SCRIPT)
        self.assertIn("if [ $t = 1 ] && [ $$ = 1 ]; then", relay.SCRIPT)


class SignalAndEligibility(unittest.TestCase):
    def test_the_halt_signal_is_read_from_the_live_configuration(self):
        self.assertEqual(relay.signal_number("lxc.signal.halt: SIGTERM\n"), 15)
        self.assertEqual(relay.signal_number("lxc.signal.halt: TERM\n"), 15)
        self.assertEqual(relay.signal_number("lxc.signal.halt: 15\n"), 15)
        self.assertEqual(relay.signal_number("lxc.signal.halt: SIGTERM\nlxc.signal.halt: SIGUSR1\n"), 10)
        self.assertEqual(relay.signal_number("lxc.signal.halt: SIGTERM\n[snap]\nlxc.signal.halt: SIGINT\n"), 15)
        self.assertEqual(relay.signal_number("arch: amd64\n"), relay.SIGNALS["PWR"])
        self.assertIsNone(relay.signal_number("lxc.signal.halt: SIGRTMIN+3\n"))

    def test_signals_sh_cannot_relay_and_system_inits_are_left_alone(self):
        for line in ("lxc.signal.halt: SIGINT", "lxc.signal.halt: SIGQUIT", "lxc.signal.halt: SIGKILL"):
            with self.subTest(line=line):
                self.assertTrue(relay.wrappable(f"entrypoint: /app\n{line}\n"))
        for init in ("/sbin/init", "/usr/sbin/init", "/lib/systemd/systemd", "/usr/lib/systemd/systemd"):
            with self.subTest(init=init):
                self.assertEqual(relay.wrappable(f"entrypoint: {init}\nlxc.signal.halt: SIGTERM\n"), "system init")
        self.assertTrue(relay.wrappable("lxc.signal.halt: SIGTERM\n"))
        self.assertIsNone(relay.wrappable(f"entrypoint: {ANYTHINGLLM}\nlxc.signal.halt: SIGTERM\n"))

    def test_variables_a_shell_would_drop_keep_the_command_as_it_is(self):
        base = f"entrypoint: {ANYTHINGLLM}\nlxc.signal.halt: SIGTERM\n"
        self.assertIsNone(relay.wrappable(base + "lxc.environment.runtime: DB_URL=x=y.z\nenv: A_1=1\0_B=2\n"))
        for line in ("lxc.environment.runtime: spring.datasource.url=jdbc:x", "lxc.environment: discovery-type=single",
                     "env: A=1\0discovery.type=single-node"):
            with self.subTest(line=line):
                self.assertTrue(relay.wrappable(base + line + "\n"))
                self.assertEqual(relay.choose(base + line + "\n", True, True), (ANYTHINGLLM, "not-applicable"))

    def test_a_container_in_the_pid_namespace_of_the_host_is_never_wrapped(self):
        base = f"entrypoint: {ANYTHINGLLM}\nlxc.signal.halt: SIGTERM\n"
        with tempfile.TemporaryDirectory() as folder:
            include = Path(folder, "host-monitor")
            include.write_text("lxc.namespace.share.pid = 1\nlxc.namespace.share.net = 1\n")
            other = Path(folder, "sysctl")
            other.write_text("lxc.sysctl.net.ipv4.ip_forward = 1\n")
            self.assertTrue(relay.wrappable(base + f"lxc.include: {include}\n"))
            self.assertIsNone(relay.wrappable(base + f"lxc.include: {other}\n"))
            self.assertIsNone(relay.wrappable(base + f"lxc.include: {folder}/missing\n"))
        self.assertTrue(relay.wrappable(base + "lxc.namespace.share.pid: 1\n"))


class Choice(unittest.TestCase):
    CONFIG = "arch: amd64\nentrypoint: {}\nlxc.signal.halt: SIGTERM\n"

    def config(self, command):
        return self.CONFIG.format(command)

    def test_an_application_found_to_drop_the_signal_starts_behind_the_init_once(self):
        wrapped = relay.wrap(ANYTHINGLLM, 15)
        self.assertEqual(relay.choose(self.config(ANYTHINGLLM), True, True), (wrapped, "wrapped"))
        # Rebuilt again: never two inits.
        self.assertEqual(relay.choose(self.config(wrapped), True, True), (wrapped, "wrapped"))

    def test_without_the_need_it_starts_with_its_own_command(self):
        wrapped = relay.wrap(ANYTHINGLLM, 15)
        self.assertEqual(relay.choose(self.config(wrapped), False, True), (ANYTHINGLLM, "unwrapped"))
        self.assertEqual(relay.choose(self.config(ANYTHINGLLM), False, True), (ANYTHINGLLM, "unwrapped"))

    def test_an_image_without_a_shell_is_kept_as_it_is(self):
        self.assertEqual(relay.choose(self.config(ANYTHINGLLM), True, False), (ANYTHINGLLM, "no-shell"))
        self.assertEqual(relay.choose("lxc.signal.halt: SIGTERM\n", True, True), (None, "not-applicable"))
        line = "arch: amd64\nentrypoint: /app\nlxc.signal.halt: SIGINT\n"
        self.assertEqual(relay.choose(line, True, True), ("/app", "not-applicable"))

    def test_a_start_command_of_the_user_is_wrapped_like_any_other(self):
        self.assertEqual(relay.choose(self.config("/opt/mine --flag"), True, True)[0],
                         relay.wrap("/opt/mine --flag", 15))

    def test_prepare_writes_the_line_only_when_it_changes(self):
        def fake(config):
            calls = []

            def run(argv, **kwargs):
                calls.append(list(argv))
                return subprocess.CompletedProcess(argv, 0, stdout=config if argv[:2] == ["pct", "config"] else "")
            return calls, run
        wrapped = relay.wrap(ANYTHINGLLM, 15)
        calls, run = fake(self.config(ANYTHINGLLM))
        with patch.object(relay.subprocess, "run", side_effect=run):
            self.assertEqual(relay.prepare(101, {"halt_relay": True}, True), "wrapped")
        self.assertEqual(calls[-1], ["pct", "set", "101", "--entrypoint", wrapped])
        calls, run = fake(self.config(wrapped))
        with patch.object(relay.subprocess, "run", side_effect=run):
            self.assertEqual(relay.prepare(101, {"halt_relay": True}, True), "wrapped")
        self.assertEqual(calls, [["pct", "config", "101"]])
        # The rebuilt container no longer needs it.
        calls, run = fake(self.config(wrapped))
        with patch.object(relay.subprocess, "run", side_effect=run):
            self.assertEqual(relay.prepare(101, {"halt_relay": False}, True), "unwrapped")
        self.assertEqual(calls[-1], ["pct", "set", "101", "--entrypoint", ANYTHINGLLM])
        # A host monitor, even before its include is in the configuration.
        calls, run = fake(self.config(wrapped))
        with patch.object(relay.subprocess, "run", side_effect=run):
            self.assertEqual(relay.prepare(101, {"halt_relay": True, "host_monitor": "glances"}, True), "not-applicable")
        self.assertEqual(calls[-1], ["pct", "set", "101", "--entrypoint", ANYTHINGLLM])


class Reading(unittest.TestCase):
    def test_verdicts_of_the_processes_seen_on_the_lab_hosts(self):
        # bash running a script in the background: INT and CHLD only.
        self.assertEqual(relay.verdict(status(cgt=0x10002), "do_wait", "61 0x0", 15, "x86_64"), "drops")
        # A Rust server with handlers for BUS and SEGV only.
        self.assertEqual(relay.verdict(status(cgt=0x440), "futex_wait_queue", "202", 15, "x86_64"), "drops")
        # tini waits in rt_sigtimedwait with nothing handled nor blocked.
        self.assertEqual(relay.verdict(status(), "do_sigtimedwait", "", 15, "x86_64"), "handles")
        self.assertEqual(relay.verdict(status(), "0", "128 0x7ffd", 15, "x86_64"), "handles")
        self.assertEqual(relay.verdict(status(), "0", "137 0x1", 15, "aarch64"), "handles")
        self.assertEqual(relay.verdict(status(), "0", "137 0x1", 15, "x86_64"), "drops")
        # A handler, or a blocked signal read through signalfd.
        self.assertEqual(relay.verdict(status(cgt=1 << 14), "", "", 15, "x86_64"), "handles")
        self.assertEqual(relay.verdict(status(blk=1 << 14), "", "", 15, "x86_64"), "handles")
        self.assertEqual(relay.verdict(status(cgt=1 << 14, ign=1 << 14), "", "", 15, "x86_64"), "drops")
        self.assertIsNone(relay.verdict("Name:\tx\n", "", "", 15, "x86_64"))


class FakeProc(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.proc = Path(self.tmp.name, "proc")
        self.conf = Path(self.tmp.name, "lxc")
        self.conf.mkdir()
        for item in (patch.object(relay, "PROC", self.proc), patch.object(relay, "CONFIG_DIR", self.conf),
                     patch.object(relay.time, "sleep")):
            item.start()
            self.addCleanup(item.stop)

    def process(self, pid, text, cmdline=(b"/app",), started=100, children=(), wchan="do_wait", state="S"):
        base = self.proc / str(pid)
        (base / "task" / str(pid)).mkdir(parents=True, exist_ok=True)
        (base / "status").write_text(f"State:\t{state} (x)\n" + text)
        (base / "wchan").write_text(wchan)
        (base / "syscall").write_text("61 0x0")
        (base / "cmdline").write_bytes(b"\0".join(cmdline) + b"\0")
        (base / "stat").write_text(f"{pid} (x) S " + " ".join(["0"] * 18) + f" {started} 0 0")
        (base / "task" / str(pid) / "children").write_text(" ".join(map(str, children)))

    def config(self, command, signal="SIGTERM"):
        (self.conf / "101.conf").write_text(f"entrypoint: {command}\nlxc.signal.halt: {signal}\n")

    def test_a_pid_1_that_drops_the_signal_is_seen_over_three_readings(self):
        self.config(ANYTHINGLLM)
        self.process(4000, status(cgt=0x10002))
        with patch.object(relay, "init_pid", return_value=4000) as pid:
            self.assertEqual(relay.probe(101), "drops")
        self.assertEqual(pid.call_count, 3)

    def test_one_reading_that_handles_it_is_enough(self):
        self.config("/usr/bin/tini -- app")
        self.process(4000, status(), wchan="do_sigtimedwait")
        with patch.object(relay, "init_pid", return_value=4000) as pid:
            self.assertEqual(relay.probe(101), "handles")
        self.assertEqual(pid.call_count, 1)

    def test_behind_the_init_the_application_it_started_is_read(self):
        wrapped = relay.wrap(ANYTHINGLLM, 15)
        self.config(wrapped)
        argv = [word.encode() for word in lxc_split(wrapped)]
        self.process(4000, status(cgt=1 << 14), cmdline=argv, children=(4010, 4002))
        self.process(4002, status(cgt=1 << 14), started=150)
        self.process(4010, status(cgt=0x10002), started=120)
        with patch.object(relay, "init_pid", return_value=4000):
            self.assertEqual(relay.probe(101), "drops")
        self.process(4010, status(cgt=1 << 14), started=120)
        with patch.object(relay, "init_pid", return_value=4000):
            self.assertEqual(relay.probe(101), "handles")

    def test_a_container_in_the_pid_namespace_of_the_host_answers_as_any_process(self):
        self.config(ANYTHINGLLM)
        self.process(4000, status(cgt=0x10002) + "NSpid:\t4000\n")
        with patch.object(relay, "init_pid", return_value=4000):
            self.assertEqual(relay.probe(101), "handles")
        self.process(4000, status(cgt=0x10002) + "NSpid:\t4000\t1\n")
        with patch.object(relay, "init_pid", return_value=4000):
            self.assertEqual(relay.probe(101), "drops")

    def test_an_exec_between_readings_is_a_doubt(self):
        self.config(ANYTHINGLLM)
        self.process(4000, status(cgt=0x10002), cmdline=(b"/bin/bash", b"/entrypoint.sh"))
        readings = iter([(b"/bin/bash", b"/entrypoint.sh"), (b"/usr/bin/node", b"server.js")])

        def pid(vmid):
            self.process(4000, status(cgt=0x10002), cmdline=next(readings))
            return 4000
        with patch.object(relay, "init_pid", side_effect=pid):
            self.assertEqual(relay.probe(101), "unknown")

    def test_the_process_read_for_drops_is_named_so_a_later_reading_can_be_compared(self):
        self.config(ANYTHINGLLM)
        self.process(4000, status(cgt=0x10002), cmdline=(b"/bin/bash", b"/entrypoint.sh"))

        def printed():
            output = io.StringIO()
            with patch.object(relay, "init_pid", return_value=4000), redirect_stdout(output):
                self.assertEqual(relay.main(["probe", "101", "--identity"]), 0)
            return output.getvalue().strip()
        first = printed()
        self.assertRegex(first, r"^drops [0-9a-f]{16}$")
        self.assertEqual(printed(), first)
        # After an exec, or in another process, the name differs.
        self.process(4000, status(cgt=0x10002), cmdline=(b"/usr/sbin/mysqld",))
        self.assertNotEqual(printed(), first)
        self.process(4000, status(cgt=0x10002), cmdline=(b"/bin/bash", b"/entrypoint.sh"), started=900)
        self.assertNotEqual(printed(), first)
        self.process(4000, status(cgt=1 << 14))
        self.assertEqual(printed(), "handles")
        with patch.object(relay, "init_pid", return_value=4000):
            self.assertEqual(relay.examine(101), ("handles", None))
            self.assertEqual(relay.probe(101), "handles")

    def test_a_process_that_changed_or_cannot_be_read_is_a_doubt(self):
        self.config(ANYTHINGLLM)
        self.process(4000, status(cgt=0x10002))
        self.process(4001, status(cgt=0x10002))
        with patch.object(relay, "init_pid", side_effect=[4000, 4001, 4001]):
            self.assertEqual(relay.probe(101), "unknown")
        with patch.object(relay, "init_pid", return_value=None):
            self.assertEqual(relay.probe(101), "unknown")
        (self.conf / "101.conf").unlink()
        self.assertEqual(relay.probe(101), "unknown")
        with patch.object(relay, "init_pid", return_value=None):
            self.assertEqual(relay.stop_verdict(101), "unknown")

    def test_what_the_rebuilt_container_is_told(self):
        plain, wrapped = f"entrypoint: {ANYTHINGLLM}\n", f"entrypoint: {relay.wrap(ANYTHINGLLM, 15)}\n"
        self.assertIs(relay.hint(plain, "drops", True), True)
        self.assertIs(relay.hint(wrapped, "handles", True), False)
        self.assertIs(relay.hint(wrapped, "unknown", True), True)
        self.assertIs(relay.hint(wrapped.encode(), None, False), True)
        self.assertIsNone(relay.hint(plain, None, False))
        self.assertIsNone(relay.hint(plain, "unknown", True))

    def relay(self, procs, on_kill):
        cgroup = Path(self.tmp.name, "cgroup")
        (cgroup / "lxc" / "101" / "ns" / "inner").mkdir(parents=True, exist_ok=True)
        (cgroup / "lxc" / "101" / "ns" / "cgroup.procs").write_text("4000\n4010\n")
        (cgroup / "lxc" / "101" / "ns" / "inner" / "cgroup.procs").write_text("4020\n")
        for pid in procs:
            self.process(pid, status())
        killed, stopped = [], []

        def kill(pid, number):
            killed.append((pid, number))
            on_kill(pid, number, killed)
        with patch.object(relay, "CGROUP_ROOT", cgroup), patch.object(relay, "init_pid", return_value=4000), \
                patch.object(relay, "start_time", return_value=100), patch.object(relay.os, "kill", side_effect=kill), \
                patch.object(relay, "is_running", return_value=True):
            relay.relay_stop(101, 30, 15, runner=lambda *argv: stopped.append(argv))
        return killed, stopped

    def test_the_relay_stop_freezes_pid_1_and_signals_every_other_process(self):
        def exit_on_signal(pid, number, killed):
            if number == 15:
                # A zombie still listed in its cgroup has closed.
                self.process(pid, status(), state="Z")
        killed, stopped = self.relay((4000, 4010, 4020), exit_on_signal)
        self.assertEqual(killed[0], (4000, signal.SIGSTOP))
        self.assertEqual(sorted(killed[1:]), [(4010, 15), (4020, 15)])
        self.assertEqual(stopped, [("pct", "stop", "101")])

    def test_a_pid_1_that_exits_after_its_first_child_cannot_kill_the_others(self):
        # bash running `wait -n`: when a child exits, it would exit and the
        # kernel would kill whatever is left, unless it is frozen.
        lost = []

        def wait_n(pid, number, killed):
            if number != 15:
                return
            self.process(pid, status(), state="Z")
            if (4000, signal.SIGSTOP) not in killed:
                lost.extend(other for other in (4010, 4020) if other != pid)
        killed, stopped = self.relay((4000, 4010, 4020), wait_n)
        self.assertEqual(lost, [])
        self.assertEqual(stopped, [("pct", "stop", "101")])

    def test_a_failed_stop_lets_pid_1_run_again(self):
        def exit_on_signal(pid, number, killed):
            if number == 15:
                self.process(pid, status(), state="Z")
        cgroup = Path(self.tmp.name, "cgroup")
        (cgroup / "lxc" / "101").mkdir(parents=True)
        (cgroup / "lxc" / "101" / "cgroup.procs").write_text("4000\n4010\n")
        self.process(4000, status())
        self.process(4010, status())
        killed = []

        def refuse(*argv):
            raise subprocess.CalledProcessError(1, argv)
        with patch.object(relay, "CGROUP_ROOT", cgroup), patch.object(relay, "init_pid", return_value=4000), \
                patch.object(relay, "start_time", return_value=100), \
                patch.object(relay.os, "kill", side_effect=lambda pid, number: (killed.append((pid, number)),
                                                                               exit_on_signal(pid, number, killed))), \
                patch.object(relay, "is_running", return_value=True):
            with self.assertRaises(subprocess.CalledProcessError):
                relay.relay_stop(101, 30, 15, runner=refuse)
        self.assertEqual(killed[-1], (4000, signal.SIGCONT))

    def test_a_session_attached_from_the_host_is_signalled_but_not_waited_for(self):
        cgroup = Path(self.tmp.name, "cgroup")
        (cgroup / "lxc" / "101").mkdir(parents=True)
        (cgroup / "lxc" / "101" / "cgroup.procs").write_text("4000\n4010\n4011\n4050\n4051\n")
        self.process(4000, status() + "PPid:\t3990\n")
        # The application and its child, then `pct enter` and a command run in it.
        for pid, parent in ((4010, 4000), (4011, 4010), (4050, 3000), (4051, 4050)):
            self.process(pid, status() + f"PPid:\t{parent}\n")
        with patch.object(relay, "CGROUP_ROOT", cgroup):
            self.assertEqual(relay.owned_by_init(101, 4000), {4010, 4011})
        killed, slept = [], []

        def kill(pid, number):
            killed.append((pid, number))
            if number == 15 and pid in (4010, 4011):
                self.process(pid, status() + "PPid:\t4000\n", state="Z")
        with patch.object(relay, "CGROUP_ROOT", cgroup), patch.object(relay, "init_pid", return_value=4000), \
                patch.object(relay, "start_time", return_value=100), patch.object(relay.os, "kill", side_effect=kill), \
                patch.object(relay, "is_running", return_value=True), \
                patch.object(relay.time, "sleep", side_effect=slept.append):
            relay.relay_stop(101, 30, 15, runner=lambda *argv: None)
        self.assertEqual(sorted(killed[1:]), [(4010, 15), (4011, 15), (4050, 15), (4051, 15)])
        self.assertEqual(slept, [])

    def test_a_changed_halt_signal_the_init_does_not_pass_on_is_not_taken_as_handled(self):
        wrapped = relay.wrap(ANYTHINGLLM, 15)
        init = [word.encode() for word in lxc_split(wrapped)]
        with patch.object(relay, "init_pid", return_value=4000), patch.object(relay, "cmdline", return_value=init):
            for configured, expected in (("SIGTERM", True), ("SIGPWR", True), ("SIGHUP", True),
                                         ("SIGUSR1", True), ("SIGINT", False), ("SIGQUIT", False)):
                with self.subTest(configured=configured):
                    self.config(wrapped, configured)
                    self.assertIs(relay.behind_init(101), expected)
        init = [word.encode() for word in lxc_split(relay.wrap(ANYTHINGLLM, 3))]
        with patch.object(relay, "init_pid", return_value=4000), patch.object(relay, "cmdline", return_value=init):
            self.config(wrapped, "SIGQUIT")
            self.assertTrue(relay.behind_init(101))

    def test_a_stop_within_an_operation_follows_the_running_pid_1(self):
        with patch.object(relay, "is_running", side_effect=[True, False]), \
                patch.object(relay, "stop_verdict", return_value="drops"), \
                patch.object(relay, "relay_stop") as relayed, patch.object(relay, "graceful_stop") as graceful:
            relay.stop(101, 180)
        relayed.assert_called_once_with(101, 180)
        graceful.assert_not_called()
        with patch.object(relay, "is_running", side_effect=[True, False]), \
                patch.object(relay, "stop_verdict", return_value="handles"), \
                patch.object(relay, "relay_stop") as relayed, patch.object(relay, "graceful_stop") as graceful:
            relay.stop(101, 180)
        graceful.assert_called_once_with(101, 180)
        relayed.assert_not_called()
        with patch.object(relay, "is_running", return_value=True), \
                patch.object(relay, "stop_verdict", return_value="handles"), patch.object(relay, "graceful_stop"):
            with self.assertRaises(ValueError):
                relay.stop(101, 180)

    def test_a_switch_belongs_to_the_operation_and_never_doubles_the_init(self):
        wrapped = relay.wrap(ANYTHINGLLM, 15)
        self.config(wrapped)
        calls = []
        behind = patch.object(relay, "behind_init", return_value=True)
        with patch.object(relay, "command", side_effect=lambda *argv: calls.append(argv)), \
                patch.object(relay, "is_running", return_value=True), \
                patch.object(relay, "graceful_stop") as graceful, patch.object(relay, "relay_stop") as relayed, \
                patch("oci_operation_notice.MARKERS", Path(self.tmp.name, "marks")):
            with behind:
                relay.switch(101, True, 60)
            graceful.assert_called_once()
            relayed.assert_not_called()
            self.assertEqual(calls, [("pct", "start", "101")])
            self.config(ANYTHINGLLM)
            calls.clear()
            with patch.object(relay, "behind_init", return_value=False):
                relay.switch(101, True, 60)
            relayed.assert_called_once()
            self.assertEqual(calls, [("pct", "set", "101", "--entrypoint", wrapped), ("pct", "start", "101")])
        mark = json.loads(Path(self.tmp.name, "marks", "101").read_text())
        self.assertIsNotNone(mark["ended"])


class TheInitIsNotACommandOfTheUser(unittest.TestCase):
    CONFIG = ("arch: amd64\nhostname: app\nmemory: 1024\n"
              "net0: name=eth0,bridge=vmbr0,hwaddr=BC:24:11:00:00:01,ip=192.168.1.50/24,gw=192.168.1.1,type=veth\n"
              "ostype: debian\nrootfs: local-lvm:vm-900-disk-0,size=8G\nunprivileged: 1\n"
              "lxc.signal.halt: SIGTERM\n")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = Path(self.tmp.name, "image.tar")
        build(self.archive, [BASE])

    def record(self, command, deployment=None):
        config = self.CONFIG + f"entrypoint: {command}\n"
        return {"vmid": 900, "installation_id": "id", "status": "installed",
                "template": {"proxmox": {"installer_profile": {}}},
                "deployment": deployment if deployment is not None else {},
                "observed": {"config": config, "config_sha256": transaction.sha(config.encode()),
                             "archive_path": str(self.archive)}}

    def now(self, command):
        return (self.CONFIG + f"entrypoint: {command}\n").encode()

    def test_wrapping_or_unwrapping_is_no_change_to_adopt(self):
        saved = self.record("bash start.sh")
        self.assertEqual(transaction.settings(self.now(relay.wrap("bash start.sh", 15)))["entrypoint"], "bash start.sh")
        self.assertEqual(transaction.external_changes(saved, self.now(relay.wrap("bash start.sh", 15))), {})
        saved = self.record(relay.wrap("bash start.sh", 15))
        self.assertEqual(transaction.external_changes(saved, self.now("bash start.sh")), {})

    def test_a_command_the_user_set_in_proxmox_is_taken_without_the_init(self):
        saved = self.record(relay.wrap("bash start.sh", 15))
        # Edited after the init, or the whole line replaced.
        self.assertEqual(transaction.external_changes(saved, self.now(relay.wrap("/opt/mine --x", 15))),
                         {"entrypoint": "/opt/mine --x"})
        self.assertEqual(transaction.external_changes(saved, self.now("/opt/mine --x")),
                         {"entrypoint": "/opt/mine --x"})
        # The command of the image behind the init follows the image.
        saved = self.record(relay.wrap("/opt/mine --x", 15), {"custom_entrypoint": "/opt/mine --x"})
        self.assertEqual(transaction.external_changes(saved, self.now(relay.wrap("bash start.sh", 15))),
                         {"entrypoint": None})
        self.assertTrue(transaction.follows_image(saved, relay.wrap("bash start.sh", 15)))

    def test_the_adoption_review_has_nothing_to_propose(self):
        from test_update_adopts_proxmox_changes import MARKER
        saved = self.record("bash start.sh")
        saved["installation_id"] = MARKER
        with patch.object(reconcile.instances, "identity", return_value=MARKER), \
                patch.object(reconcile.instances, "location", return_value=Path(__file__)), \
                patch.object(reconcile.accelerators, "capture", return_value={}), \
                patch.object(reconcile.host_mounts, "capture_sources", return_value={}), \
                patch.object(reconcile.transaction, "preflight"):
            self.assertIsNone(reconcile.propose(saved, self.now(relay.wrap("bash start.sh", 15))))

    def test_the_kept_command_of_the_user_is_the_one_without_the_init(self):
        custom = {"deployment": {"custom_entrypoint": "/opt/mine --x"}}
        config = parse_config(f"entrypoint: {relay.wrap('/opt/mine --x', 15)}\n".encode())
        self.assertEqual(transaction.kept_settings(custom, custom, config)["entrypoint"], "/opt/mine --x")
        plain = {"deployment": {}}
        self.assertNotIn("entrypoint", transaction.kept_settings(plain, plain, config))

    def test_the_missing_file_check_tests_the_program_and_not_sh(self):
        with self.assertRaises(ValueError) as refused:
            transaction.refuse_missing_start_file(4021, self.archive, candidate(), relay.wrap(SSHD, 15))
        self.assertIn(SSHD, str(refused.exception))
        transaction.refuse_missing_start_file(4021, self.archive, candidate(), relay.wrap("/bin/bash start.sh", 15))

    def test_replayed_members_never_see_the_init(self):
        from test_stack_members_keep_proxmox_changes import member
        startup = "tini -- docker-entrypoint.sh valkey-server"
        record = member(f"entrypoint: {relay.wrap(startup, 15)}\n")
        self.assertEqual(replay.normalize(record)["runtime"]["entrypoint"], startup)


class StandaloneJobHelper(unittest.TestCase):
    def test_the_job_helper_runs_alone_as_the_dependency_hook_runs_it(self):
        with tempfile.TemporaryDirectory() as folder:
            helper = Path(folder, "proxmenux-compose-jobs.py")
            shutil.copy2(ROOT / "remote" / "oci_compose_jobs.py", helper)
            done = subprocess.run([sys.executable, "-I", str(helper), "--help"], capture_output=True, text=True,
                                  cwd=folder, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)


class Stopping(unittest.TestCase):
    def test_a_pid_1_that_drops_the_signal_is_not_waited_for(self):
        calls = []

        def run(*argv):
            calls.append(argv)
            return b"status: running" if len(calls) == 1 else b"status: stopped"
        with patch.object(transaction, "run", side_effect=run), \
                patch.object(transaction.halt_relay, "behind_init", return_value=False), \
                patch.object(transaction.halt_relay, "relay_stop") as relayed:
            transaction.stop(101, 60, "drops")
        relayed.assert_called_once_with(101, 60, runner=ANY)
        self.assertNotIn("shutdown", [word for call in calls for word in call])

    def test_others_get_the_shutdown_of_proxmox(self):
        calls = []

        def run(*argv):
            calls.append(argv)
            return b"status: running" if len(calls) == 1 else b""
        with patch.object(transaction, "run", side_effect=run), \
                patch.object(transaction.halt_relay, "stop_verdict", return_value="handles"), \
                patch.object(transaction.halt_relay, "relay_stop") as relayed:
            with self.assertRaises(ValueError):
                transaction.stop(101, 60)
        relayed.assert_not_called()
        self.assertIn(("pct", "shutdown", "101", "--timeout", "60"), calls)

    def test_a_shutdown_that_runs_out_of_time_is_a_drop_only_when_the_handler_is_gone(self):
        # Node.js handles TERM once by raising it again: the kernel drops that
        # for PID 1, and its handler is gone. A slow application keeps it.
        def stopping(before, after, timed_out=True, behind=False):
            calls = []

            def run(*argv):
                calls.append(argv)
                if argv[1] == "shutdown" and timed_out:
                    raise RuntimeError("timeout")
                if argv[1] == "status":
                    return b"status: running" if len(calls) == 1 else b"status: stopped"
                return b""
            with patch.object(transaction, "run", side_effect=run), \
                    patch.object(transaction.halt_relay, "behind_init", return_value=behind), \
                    patch.object(transaction.halt_relay, "probe", return_value=after) as probe, \
                    patch.object(transaction.halt_relay, "relay_stop") as relayed:
                result = transaction.stop(101, 60, before)
            relayed.assert_not_called()
            return result, calls, probe
        result, calls, probe = stopping("handles", "drops")
        self.assertEqual(result, "drops")
        probe.assert_called_once_with(101, samples=1)
        self.assertLess(calls.index(("pct", "shutdown", "101", "--timeout", "60")), calls.index(("pct", "stop", "101")))
        result, calls, probe = stopping("handles", "handles")
        self.assertIsNone(result)
        self.assertIn(("pct", "stop", "101"), calls)
        result, calls, probe = stopping("unknown", "drops")
        self.assertIsNone(result)
        probe.assert_not_called()
        self.assertIsNone(stopping("handles", "drops", behind=True)[0])
        result, calls, probe = stopping("handles", "drops", timed_out=False)
        self.assertIsNone(result)
        probe.assert_not_called()
        with patch.object(transaction, "run", return_value=b"status: stopped"):
            self.assertIsNone(transaction.stop(101, 60))
        source = (ROOT / "remote" / "oci_instance_transaction.py").read_text()
        self.assertIn("halt_found) == 'drops' and not coordinated:\n        state['runtime_deployment']['halt_relay'] = True",
                      source)
        apply = source[source.index("\ndef apply("):]
        self.assertLess(apply.index("state['runtime_deployment']['halt_relay'] = True"),
                        apply.index("checkpoint(journal, state, 'backing-up')"))

    def test_behind_the_init_the_shutdown_of_proxmox_is_used(self):
        wrapped = relay.wrap(ANYTHINGLLM, 15)
        init = [word.encode() for word in lxc_split(wrapped)]
        with patch.object(relay, "init_pid", return_value=4000), patch.object(relay, "probe") as probe:
            with patch.object(relay, "cmdline", return_value=init):
                self.assertEqual(relay.stop_verdict(101, "drops"), "handles")
                self.assertEqual(relay.stop_verdict(101), "handles")
            probe.assert_not_called()
            # Written for the next start only: the running PID 1 is still the application.
            with patch.object(relay, "cmdline", return_value=[b"/bin/bash", b"/usr/local/bin/docker-entrypoint.sh", b""]):
                self.assertEqual(relay.stop_verdict(101, "drops"), "drops")
        with patch.object(relay, "init_pid", return_value=None), \
                patch.object(relay, "probe", return_value="drops") as probe:
            self.assertEqual(relay.stop_verdict(101, "unknown"), "unknown")
            probe.assert_not_called()
            self.assertEqual(relay.stop_verdict(101), "drops")

    def test_a_stack_reads_each_member_before_its_first_stop(self):
        stack = native.NativeAdapter.__new__(native.NativeAdapter)
        stack.validate = lambda *args, **kwargs: None
        stack.plan = {}
        stack.records = {120: {"deployment": {"shutdown_timeout_seconds": 30}}}
        stack.services = {120: {"healthcheck": {"type": "http"}}}
        stack.is_running = lambda vmid: True
        with patch.object(native.Path, "exists", return_value=True), \
                patch.object(native.halt_relay, "probe", return_value="drops"), \
                patch.object(native.halt_relay, "running_hint", return_value=True), \
                patch.object(native.member_tx, "stop") as stopped:
            stack.stop(120)
        stopped.assert_called_once_with(120, 30, "drops")
        self.assertEqual(stack.halt_hints, {120: True})

    def stack(self, check="http"):
        stack = native.NativeAdapter.__new__(native.NativeAdapter)
        stack.validate = lambda *args, **kwargs: None
        stack.plan = {}
        stack.records = {120: {"deployment": {"shutdown_timeout_seconds": 30}}}
        stack.services = {120: {"healthcheck": {"type": check}}}
        stack.is_running = lambda vmid: True
        return stack

    def test_a_member_whose_stop_showed_a_drop_starts_behind_the_init(self):
        stack = self.stack()
        with patch.object(native.Path, "exists", return_value=True), \
                patch.object(native.halt_relay, "probe", return_value="handles"), \
                patch.object(native.member_tx, "stop", return_value="drops"):
            stack.stop(120)
            self.assertEqual(stack.halt_hints, {120: True})
            # Stops after the first one leave what was learned as it is.
            stack.halt_hints[120] = False
            stack.stop(120)
        self.assertEqual(stack.halt_hints, {120: False})

    def test_a_one_shot_job_is_never_read_and_keeps_the_shutdown(self):
        stack = self.stack("completed")
        with patch.object(native.Path, "exists", return_value=True), \
                patch.object(native.halt_relay, "probe") as probe, \
                patch.object(native.member_tx, "stop", return_value="drops") as stopped:
            stack.stop(120)
        probe.assert_not_called()
        stopped.assert_called_once_with(120, 30, "unknown")
        self.assertFalse(getattr(stack, "halt_hints", {}))
        # 'unknown' never reads the job nor passes the signal to it.
        with patch.object(relay, "behind_init", return_value=False), patch.object(relay, "probe") as probe:
            self.assertEqual(relay.stop_verdict(120, "unknown"), "unknown")
        probe.assert_not_called()

    def test_a_member_that_does_not_come_up_behind_the_init_starts_with_its_own_command(self):
        wrapped = relay.wrap("/app", 15)
        with tempfile.TemporaryDirectory() as folder:
            journal = Path(folder, "member.json")
            journal.write_text(json.dumps({"staged_config_sha256": "old"}))
            configs = iter([f"entrypoint: {wrapped}\n".encode(), b"entrypoint: /app\n"])
            for phase, hint, expected in (("checking", True, False), ("starting", None, False),
                                          ("starting", True, True)):
                stack = self.stack()
                stack.describe = lambda vmid: f"CT {vmid}"
                stack.root = Path(folder)
                stack.state = lambda phase=phase: {"phase": phase}
                stack.halt_hints = {} if hint is None else {120: hint}
                attempts = []

                def ready(vmid):
                    attempts.append(vmid)
                    if len(attempts) == 1:
                        raise native.NotReady("A member did not pass its service check: CT 120")
                stack.service_ready = ready
                with self.subTest(phase=phase, hint=hint), \
                        patch.object(native.instances, "command", side_effect=lambda *argv: next(configs)), \
                        patch.object(native.instances, "read", return_value={"pending_transaction": str(journal)}), \
                        patch.object(native.halt_relay, "switch") as switch, patch.object(native, "msg_warn"):
                    if expected:
                        stack.healthcheck(120)
                        switch.assert_called_once_with(120, False, 30)
                        self.assertEqual(attempts, [120, 120])
                        self.assertEqual(json.loads(journal.read_text())["staged_config_sha256"],
                                         transaction.sha(b"entrypoint: /app\n"))
                        self.assertEqual(stack.halt_hints, {120: False})
                    else:
                        with self.assertRaises(native.NotReady):
                            stack.healthcheck(120)
                        switch.assert_not_called()


class StackMembers(unittest.TestCase):
    def test_a_kept_command_of_a_member_stays_behind_the_init(self):
        wrapped = relay.wrap("/opt/mine --x", 15)
        for installed, expected in ((wrapped, wrapped), ("/opt/mine --x", "/opt/mine --x")):
            calls = []

            def run(*argv):
                calls.append(argv)
                return f"arch: amd64\nentrypoint: {installed}\n".encode() if argv[:2] == ("pct", "config") else b""
            with self.subTest(installed=installed), patch.object(transaction, "run", side_effect=run):
                transaction.apply_preserved_stack_config(120, {"entrypoint": "/opt/mine --x", "tags": ""})
                self.assertIn(("pct", "set", "120", "--entrypoint", expected), calls)
                self.assertIn(("pct", "set", "120", "--delete", "tags"), calls)

    def test_fresh_stacks_are_read_and_never_changed_unchecked(self):
        generic = (ROOT / "remote" / "install_generic_stack.py").read_text()
        self.assertEqual(generic.count("report_halt_relay(services)\n"), 2)
        report = generic[generic.index("def report_halt_relay("):generic.index("def refresh_notes(")]
        self.assertIn("if service['healthcheck'].get('type') == 'completed':\n            continue", report)
        self.assertIn("oci_halt_relay.probe(", report)
        native_source = (ROOT / "remote" / "oci_native_stack.py").read_text()
        finalize = native_source[native_source.index("def finalize("):]
        self.assertLess(finalize.index("oci_halt_relay.probe(vmid)"), finalize.index("instances.finish("))
        self.assertNotIn("oci_halt_relay.arm(", generic + native_source)
        self.assertNotIn('oci_halt_relay.py" arm', INSTALLER.read_text())
        self.assertFalse(hasattr(relay, "arm"))
        # Stopping the main container to give it its LAN address follows its PID 1.
        self.assertIn("oci_halt_relay.stop(int(primary_id), 180)", generic)
        self.assertNotIn("'pct','shutdown',primary_id", generic)

    def test_a_member_that_cannot_start_with_its_own_command_reports_it_translated(self):
        stack = Stopping.stack(Stopping())
        stack.describe = lambda vmid: f"CT {vmid}"
        stack.state = lambda: {"phase": "starting"}
        stack.halt_hints = {120: True}
        failed = subprocess.CalledProcessError(255, ("pct", "start", "120"))
        with patch.object(native.instances, "command", return_value=f"entrypoint: {relay.wrap('/app', 15)}\n".encode()), \
                patch.object(native.halt_relay, "switch", side_effect=failed), \
                patch.object(native.member_tx, "log") as logged, \
                patch.object(native, "translate", side_effect=lambda text: f"<{text}>"):
            with self.assertRaises(ValueError) as raised:
                stack.leave_init(120)
        self.assertEqual(str(raised.exception), "<The container could not be started:> CT 120")
        self.assertIn("255", logged.call_args[0][0])


class InstallerOrder(unittest.TestCase):
    def test_the_init_is_chosen_before_the_first_start_and_checked_after_readiness(self):
        text = INSTALLER.read_text()
        main = text[text.index("\napply_own_address\n"):]
        self.assertLess(main.index("\napply_halt_relay\n"), main.index('oci_quiet pct start "$VMID"'))
        self.assertLess(text.index("\napply_kept_settings\n"), text.index("\napply_halt_relay\n"))
        haos = main.index("haos_healthcheck.py")
        self.assertLess(haos, main.index("\nsettle_halt_relay\n"))
        self.assertLess(main.index("\nsettle_halt_relay\n"), main.index("\ncleanup_runtime_console_log\n"))
        self.assertLess(main.index("\nsettle_halt_relay\n"), main.index("oci_instances.py\" complete"))

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq are needed")
    def test_the_settle_restarts_only_after_a_check_and_falls_back_to_the_own_command(self):
        import re
        text = INSTALLER.read_text()
        functions = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S).group(0)
                            for name in ("healthcheck_url", "prepare_startup_healthcheck",
                                         "halt_relay_fallback", "ready_step", "halt_relay_retry",
                                         "halt_relay_unwrap", "settle_readiness", "settle_halt_relay"))
        stubs = """
READY_PASSED=()
READY_ERROR=""
HC_LEARN=0
python3() { shift; echo "${1} ${2}" >> "$CALLS"; case "$1" in
  probe) [[ $3 == --identity ]] || return 1
         if grep -q '^probe' "$CALLS.seen" 2>/dev/null; then echo "$AGAIN"; else echo "drops a1b2"; fi
         echo probe >> "$CALLS.seen" ;;
  readiness) [[ $READINESS == fail ]] && return 1; echo "$READINESS" ;;
  switch) [[ $3 == --wrap && $WRAP_FAILS == 1 ]] && return 1; return 0 ;; esac; }
oci_quiet() { "$@"; }
oci_log() { :; }
translate() { printf '%s' "$1"; }
require_command() { :; }
lxc-info() { return 1; }
msg_info() { :; }
msg_ok() { echo "ok: $1" >> "$CALLS"; }
msg_warn() { echo "warn: $1" >> "$CALLS"; }
startup_healthcheck() { echo "http ${HC_URLS[*]} $HC_TIMEOUT learn=$HC_LEARN" >> "$CALLS"; READY_STOPPED=$HTTP_STOPPED; return $HTTP_FAILS; }
wait_until_ready() { echo "ready $HAS_STARTUP_HEALTHCHECK $HAS_RUNNING_CHECK" >> "$CALLS"; }
ready_failed() { echo failed >> "$CALLS"; exit 9; }
die() { echo "die: $1" >> "$CALLS"; exit 1; }
"""
        web = json.dumps(transaction.planned_healthcheck(
            {"id": "image-anythingllm",
             "first_run": {"endpoints": [{"scheme": "http", "port": 3001, "path": "/"}]}}, {}))
        bare = json.dumps(transaction.planned_healthcheck({"id": "image-worker"}, {}))
        with tempfile.TemporaryDirectory() as folder:
            deployment = Path(folder, "deployment.json")
            deployment.write_text("{}")

            def settle(check=0, running=0, fails=0, readiness=web, http_fails=0, http_stopped=0,
                       state="unwrapped", again="drops a1b2"):
                calls = Path(folder, "calls")
                calls.write_text("")
                Path(folder, "calls.seen").unlink(missing_ok=True)
                done = subprocess.run(["bash", "-euc", stubs + functions + "settle_halt_relay"], capture_output=True,
                                      text=True, env=dict(os.environ, CALLS=str(calls), VMID="101", START_AFTER="1",
                                                          HAOS_HEALTHCHECK="0", DEPLOYMENT_FILE=str(deployment),
                                                          TEMPLATE_FILE=str(deployment), IP="10.0.0.5",
                                                          HALT_RELAY_STATE=state, SHUTDOWN_TIMEOUT="60",
                                                          HAS_STARTUP_HEALTHCHECK=str(check),
                                                          HAS_RUNNING_CHECK=str(running), SCRIPT_DIR=folder,
                                                          WRAP_FAILS=str(fails), READINESS=readiness,
                                                          HTTP_FAILS=str(http_fails), HTTP_STOPPED=str(http_stopped),
                                                          READY_STOPPED="0", AGAIN=again))
                return done.returncode, calls.read_text().splitlines()
            # With the check of its recipe: restarted behind the init at once.
            code, calls = settle(check=1)
            self.assertEqual((code, calls[:3]), (0, ["probe 101", "switch 101", "ready 1 0"]))
            # Without one, the check an update derives from its web address,
            # asked the ways an update learns, tells first that it is ready,
            # and PID 1 is read again.
            code, calls = settle()
            self.assertEqual((code, calls[:5]), (0, ["probe 101", "readiness --template",
                                                     "http http://10.0.0.5:3001/ 300 learn=1",
                                                     "ok: Application responding: http://10.0.0.5:3001/",
                                                     "probe 101"]))
            self.assertEqual(calls[5:7], ["switch 101", "ready 1 0"])
            self.assertTrue(calls[-1].startswith("ok: The application now stops"))
            # A PID 1 that handles the signal once ready needs no init and
            # gets no warning.
            code, calls = settle(again="handles")
            self.assertEqual(code, 0)
            self.assertEqual(calls[-2:], ["ok: Application responding: http://10.0.0.5:3001/", "probe 101"])
            # Keeping running tells nothing of its first-start work, whether
            # the recipe or the derivation gives that check; nor does an
            # answer once PID 1 changed; nor an application up but not
            # answering, or no check to read: left as it started, with the
            # warning.
            for kwargs in ({"running": 1}, {"readiness": bare}, {"again": "drops c3d4"},
                           {"again": "unknown"}, {"http_fails": 1}, {"readiness": "fail"}):
                code, calls = settle(**kwargs)
                self.assertEqual(code, 0, kwargs)
                self.assertTrue(calls[-1].startswith("warn: The application does not answer the stop request of Proxmox yet"),
                                kwargs)
                self.assertFalse(any(call.startswith(("switch", "ready", "running")) for call in calls), kwargs)
            self.assertNotIn("readiness --template", settle(running=1)[1])
            # An application that stops meanwhile fails the installation as any check does.
            self.assertEqual(settle(http_fails=1, http_stopped=1)[0], 9)
            # An image without a shell is never waited for.
            code, calls = settle(state="no-shell")
            self.assertEqual(calls[0], "probe 101")
            self.assertTrue(calls[-1].startswith("warn: "))
            self.assertFalse(any(call.startswith(("readiness", "switch")) for call in calls))
            # A restart behind the init that fails goes back to the own command.
            code, calls = settle(fails=1)
            self.assertEqual(calls[5:8], ["switch 101", "switch 101", "ready 1 0"])
            self.assertTrue(calls[-1].startswith("warn: "))
            self.assertFalse(any(call.startswith("die") for call in calls))

    def test_a_new_installation_is_checked_as_its_update_would_be(self):
        template = {"id": "image-anythingllm",
                    "first_run": {"endpoints": [{"scheme": "http", "port": 3001, "path": "/"}]},
                    "proxmox": {"installer_profile": {}}}
        deployment = {"environment": []}
        planned = relay.readiness(copy.deepcopy(template), deployment)
        updated = transaction.with_default_healthcheck({"template": copy.deepcopy(template),
                                                        "deployment": deployment})
        saved = dict(updated["template"]["proxmox"]["installer_profile"]["startup_healthcheck"])
        self.assertTrue(saved.pop("derived"))
        self.assertEqual(planned, saved)
        self.assertEqual(planned["port"], 3001)
        self.assertEqual(relay.readiness({"id": "image-worker"}, {}), transaction.RUNNING_CHECK)
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "t.json").write_text(json.dumps(template))
            Path(folder, "d.json").write_text(json.dumps(deployment))
            done = subprocess.run([sys.executable, str(ROOT / "remote" / "oci_halt_relay.py"), "readiness",
                                   "--template", str(Path(folder, "t.json")),
                                   "--deployment", str(Path(folder, "d.json"))],
                                  capture_output=True, text=True, cwd=folder)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout), planned)
        text = INSTALLER.read_text()
        main = text[text.index("\napply_own_address\n"):]
        self.assertIn("then\n  prepare_startup_healthcheck\n  ready_step startup_healthcheck\n", main)
        self.assertIn("then\n  prepare_running_check\n  ready_step running_check\n", main)
        self.assertNotIn("HC_SCHEME=", main)

    def test_a_new_installation_is_asked_the_ways_its_update_learns(self):
        check = transaction.planned_healthcheck(
            {"id": "image-anythingllm", "first_run": {"endpoints": [{"scheme": "http", "port": 3001, "path": "/"}]}}, {})
        asked = []

        def probe(args):
            asked.append(args[-1])
            # The port speaks only TLS and resets plain HTTP.
            return (b"200", 0) if args[-1].startswith("https://") else (b"", 56)
        with patch.object(transaction, "run", return_value=b"arch: amd64\n"), \
                patch.object(transaction, "probe_address", return_value=(["curl"], "192.0.2.15")), \
                patch.object(transaction, "probe_http", side_effect=probe), patch.object(transaction, "log"):
            self.assertEqual(relay.answer(101, dict(check)), dict(check, scheme="https"))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(relay.main(["answer", "101", "--check", json.dumps(check)]), 0)
            self.assertEqual(json.loads(out.getvalue()), dict(check, scheme="https"))
        self.assertEqual(asked[:2], ["http://192.0.2.15:3001/", "https://192.0.2.15:3001/"])
        with patch.object(transaction, "run", return_value=b"arch: amd64\n"), \
                patch.object(transaction, "probe_address", return_value=(["curl"], "192.0.2.15")), \
                patch.object(transaction, "probe_http", return_value=(b"", 7)), patch.object(transaction, "log"):
            self.assertIsNone(relay.answer(101, dict(check)))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(relay.main(["answer", "101", "--check", json.dumps(check)]), 0)
            self.assertEqual(out.getvalue(), "")
        with patch.object(transaction, "run", side_effect=RuntimeError("pct failed")), \
                patch("sys.stderr", io.StringIO()):
            self.assertEqual(relay.main(["answer", "101", "--check", json.dumps(check)]), 1)

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq are needed")
    def test_the_learned_way_becomes_the_check(self):
        import re
        text = INSTALLER.read_text()
        functions = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S).group(0)
                            for name in ("healthcheck_probe_url", "healthcheck_url", "prepare_startup_healthcheck",
                                         "healthcheck_learn", "healthcheck_probe"))
        stubs = """
python3() { echo "python $2" >> "$CALLS"; [[ $2 == answer ]] || return 1; [[ $ANSWER == none ]] || echo "$ANSWER"; }
oci_curl() { local url=${!#}; echo "curl $url" >> "$CALLS"; [[ $url == https://* ]] && echo 200; }
oci_log() { :; }
translate() { printf '%s' "$1"; }
require_command() { :; }
lxc-info() { return 1; }
die() { echo "die: $1" >> "$CALLS"; exit 1; }
"""
        check = transaction.planned_healthcheck(
            {"id": "image-anythingllm", "first_run": {"endpoints": [{"scheme": "http", "port": 3001, "path": "/"}]}}, {})
        with tempfile.TemporaryDirectory() as folder:
            calls = Path(folder, "calls")

            def probe(learn, answer):
                calls.write_text("")
                script = (stubs + functions + 'prepare_startup_healthcheck; HC_LEARN=$LEARN; status=0; '
                          'healthcheck_probe || status=$?; echo "$status $HC_LEARN $HC_URL $STARTUP_HEALTHCHECK"')
                done = subprocess.run(["bash", "-euc", script], capture_output=True, text=True,
                                      env=dict(os.environ, CALLS=str(calls), VMID="101", IP="10.0.0.5",
                                               SCRIPT_DIR=folder, STARTUP_HEALTHCHECK=json.dumps(check),
                                               LEARN=str(learn), ANSWER=answer))
                self.assertEqual(done.returncode, 0, done.stderr)
                status, learning, url, found = done.stdout.strip().split(" ", 3)
                return int(status), learning, url, json.loads(found), calls.read_text().splitlines()
            learned = json.dumps(dict(check, scheme="https"))
            # The way that answered is the check from then on.
            status, learning, url, found, seen = probe(1, learned)
            self.assertEqual((status, learning, url), (0, "0", "https://10.0.0.5:3001/"))
            self.assertEqual(found, dict(check, scheme="https"))
            self.assertEqual(seen, ["python answer", "curl https://10.0.0.5:3001/"])
            # Nothing answers yet: asked again on the next pass.
            status, learning, _, found, seen = probe(1, "none")
            self.assertEqual((status, learning, found, seen), (1, "1", check, ["python answer"]))
            # Not learning: only the check as it is.
            status, learning, _, _, seen = probe(0, learned)
            self.assertEqual((status, seen), (1, ["curl http://10.0.0.5:3001/"]))

    @unittest.skipUnless(shutil.which("bash"), "bash is needed")
    def test_a_first_start_behind_the_init_that_fails_goes_back_to_the_own_command(self):
        import re
        text = INSTALLER.read_text()
        functions = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S).group(0)
                            for name in ("halt_relay_fallback", "ready_step", "halt_relay_retry"))
        stubs = """
READY_PASSED=()
READY_ERROR=""
python3() { shift; echo "$*" >> "$CALLS"; }
oci_quiet() { "$@"; }
oci_log() { :; }
translate() { printf '%s' "$1"; }
msg_info() { :; }
ready_failed() { echo failed >> "$CALLS"; exit 9; }
die() { echo "die: $1" >> "$CALLS"; exit 1; }
check_a() { echo a >> "$CALLS"; }
check_b() { echo b >> "$CALLS"; [[ $(grep -c '^b$' "$CALLS") -gt $B_FAILS ]]; }
"""
        with tempfile.TemporaryDirectory() as folder:
            def steps(state, fails):
                calls = Path(folder, "calls")
                calls.write_text("")
                done = subprocess.run(["bash", "-euc", stubs + functions
                                       + 'ready_step check_a; ready_step check_b; echo "state $HALT_RELAY_STATE" >> "$CALLS"'],
                                      capture_output=True, text=True,
                                      env=dict(os.environ, CALLS=str(calls), VMID="101", SHUTDOWN_TIMEOUT="60",
                                               SCRIPT_DIR=folder, HALT_RELAY_STATE=state, B_FAILS=str(fails)))
                return done.returncode, calls.read_text().splitlines()
            self.assertEqual(steps("wrapped", 0), (0, ["a", "b", "state wrapped"]))
            # Behind the init the check fails: the own command, and every check again.
            self.assertEqual(steps("wrapped", 1),
                             (0, ["a", "b", "switch 101 --unwrap --timeout 60", "a", "b", "state fallback"]))
            self.assertEqual(steps("wrapped", 2)[0], 9)
            self.assertEqual(steps("unwrapped", 1), (9, ["a", "b", "failed"]))
        main = text[text.index("\napply_own_address\n"):]
        start = main[main.index('msg_info "$(translate "Starting the container...")"'):]
        self.assertIn('[[ $HALT_RELAY_STATE == wrapped ]] || die', start[:400])
        self.assertIn("halt_relay_fallback", start[:400])
        for step in ("first_start_steady", "startup_healthcheck", "running_check"):
            self.assertIn(f"ready_step {step}\n", main)
            self.assertNotIn(f"{step} || ready_failed", main)
        settle = text[text.index("\nsettle_halt_relay() {"):]
        self.assertLess(settle.index("== fallback"), settle.index("probe \"$VMID\""))
        jellyfin = text[text.index("jellyfin-encoding-xml)"):text.index("Jellyfin configuration applied:")]
        self.assertIn('oci_halt_relay.py" stop "$VMID" --timeout "$SHUTDOWN_TIMEOUT"', jellyfin)
        self.assertNotIn("pct shutdown", jellyfin)

    @unittest.skipUnless(shutil.which("bash"), "bash is needed")
    def test_a_start_behind_the_init_that_stops_before_its_address_goes_back_to_the_own_command(self):
        import re
        text = INSTALLER.read_text()
        functions = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S).group(0)
                            for name in ("first_start_steady", "halt_relay_fallback", "ready_step", "ready_passed",
                                         "halt_relay_retry", "detect_container_ipv4"))
        stubs = """
READY_PASSED=()
READY_ERROR=""
READY_STOPPED=0
python3() { shift; echo "$*" >> "$CALLS"; }
oci_quiet() { "$@"; }
oci_log() { :; }
translate() { printf '%s' "$1"; }
msg_info() { :; }
msg_ok() { :; }
msg_progress() { :; }
msg_warn() { :; }
sleep() { :; }
own_ipv4() { echo 10.0.0.5; }
container_is_running() { echo running >> "$CALLS"; [[ $(grep -c '^running$' "$CALLS") != "$STOP_AT" ]]; }
ready_failed() { echo "failed $READY_STOPPED" >> "$CALLS"; exit 9; }
die() { echo "die: $1" >> "$CALLS"; exit 1; }
"""
        with tempfile.TemporaryDirectory() as folder:
            def start(state, stop_at, script):
                calls = Path(folder, "calls")
                calls.write_text("")
                done = subprocess.run(["bash", "-euc", stubs + functions + script + '; echo "state $HALT_RELAY_STATE $IP" >> "$CALLS"'],
                                      capture_output=True, text=True,
                                      env=dict(os.environ, CALLS=str(calls), VMID="101", SHUTDOWN_TIMEOUT="60",
                                               SCRIPT_DIR=folder, HALT_RELAY_STATE=state, STOP_AT=str(stop_at)))
                return done.returncode, [line for line in calls.read_text().splitlines() if line != "running"]
            # Stopped before its address was found: its own command, then the address.
            self.assertEqual(start("wrapped", 1, "detect_container_ipv4 x"),
                             (0, ["switch 101 --unwrap --timeout 60", "state fallback 10.0.0.5"]))
            # The last sample of the initial wait can still trigger the fallback.
            self.assertEqual(start("wrapped", 6, "IP=; ready_step first_start_steady"),
                             (0, ["switch 101 --unwrap --timeout 60", "state fallback "]))
            # A check passed behind the init is run again with the own command.
            self.assertEqual(start("wrapped", 7, "ready_step first_start_steady; detect_container_ipv4 x"),
                             (0, ["switch 101 --unwrap --timeout 60", "state fallback 10.0.0.5"]))
            self.assertEqual(start("unwrapped", 1, "detect_container_ipv4 x"), (9, ["failed 1"]))
            self.assertEqual(start("fallback", 1, "detect_container_ipv4 x"), (9, ["failed 1"]))
        main = text[text.index("\napply_own_address\n"):]
        start_block = main[main.index('msg_info "$(translate "Starting the container...")"'):]
        self.assertLess(start_block.index("|| ready_step first_start_steady"), start_block.index("verify_host_monitor"))
        self.assertIn("! ready_passed first_start_steady; then\n    ready_step first_start_steady", main)

    def test_the_installer_ships_the_helper(self):
        source = (ROOT / "src" / "proxmenux_oci" / "installer.py").read_text()
        self.assertEqual(source.count("'oci_halt_relay.py', 'oci_operation_notice.py'"), 2)


if __name__ == "__main__":
    unittest.main()
