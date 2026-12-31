"""An operation is not cut short by the terminal that shows it.

An installation interrupted by Ctrl-C, a closed terminal or a stop request
rolls back to its end, with its front end following it; a lifecycle program
runs in a session of its own that only Ctrl-C reaches; what a killed run left
is swept later; a mark left by a killed operation is not taken for a running
one."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_image_cache as cache  # noqa: E402
import oci_operation_notice as notice  # noqa: E402
import oci_halt_relay as relay  # noqa: E402
from proxmenux_oci import detached, management  # noqa: E402

INSTALL = ROOT / "remote" / "install_oci.sh"
UI = ROOT / "remote" / "oci_ui.sh"


def wait_for(path, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if Path(path).exists():
            return True
        time.sleep(0.05)
    return False


class InstallerFrontEnd(unittest.TestCase):
    """The installer is a bash script that rolls back on TERM."""

    def run_front_end(self, folder, stdout):
        script = Path(folder) / "installer.sh"
        script.write_text(textwrap.dedent(f"""\
            trap 'sleep 0.5; echo rolled-back; touch {folder}/rolled; exit 143' TERM
            touch {folder}/started
            for i in $(seq 100); do sleep 0.1; done
            """))
        code = textwrap.dedent(f"""\
            import sys
            sys.path.insert(0, {str(ROOT / 'src')!r})
            from proxmenux_oci import installer
            try:
                installer._stream_process(['bash', {str(script)!r}])
            except installer.InstallError:
                sys.exit(1)
            """)
        return subprocess.Popen([sys.executable, "-c", code], stdout=stdout, stderr=subprocess.STDOUT)

    def test_a_stop_request_reaches_the_installer_and_its_rollback_is_followed(self):
        with tempfile.TemporaryDirectory() as folder:
            front = self.run_front_end(folder, subprocess.PIPE)
            self.assertTrue(wait_for(Path(folder) / "started"))
            front.send_signal(signal.SIGTERM)
            output, _ = front.communicate(timeout=20)
            self.assertTrue((Path(folder) / "rolled").exists())
            self.assertIn(b"rolled-back", output)
            self.assertEqual(front.returncode, 1)

    def test_a_terminal_that_is_gone_does_not_stop_following_the_installer(self):
        with tempfile.TemporaryDirectory() as folder:
            reader, writer = os.pipe()
            front = self.run_front_end(folder, writer)
            os.close(writer)
            self.assertTrue(wait_for(Path(folder) / "started"))
            os.close(reader)
            front.send_signal(signal.SIGTERM)
            front.wait(timeout=20)
            self.assertTrue((Path(folder) / "rolled").exists())


class InstallerSignals(unittest.TestCase):
    def traps(self):
        text = INSTALL.read_text()
        return [line for line in text.splitlines() if re.fullmatch(r"trap '[^']*' (INT|HUP|TERM)", line)]

    def test_a_signal_reaches_the_rollback_as_a_failure(self):
        traps = self.traps()
        self.assertEqual(len(traps), 3)
        for number, status in ((signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            with tempfile.TemporaryDirectory() as folder:
                script = Path(folder) / "run.sh"
                script.write_text("cleanup() { echo $? >" + f"{folder}/status" + "; }\n"
                                  "trap cleanup EXIT\n" + "\n".join(traps)
                                  + f"\ntouch {folder}/started\nfor i in $(seq 100); do sleep 0.1; done\n")
                # A signal ignored when bash starts cannot be trapped: under
                # nohup SIGHUP arrives ignored, so give the script the defaults.
                process = subprocess.Popen(["bash", str(script)], start_new_session=True,
                                           preexec_fn=lambda: [signal.signal(s, signal.SIG_DFL)
                                                               for s in (signal.SIGHUP, signal.SIGTERM)])
                self.assertTrue(wait_for(Path(folder) / "started"))
                os.killpg(process.pid, number)
                process.wait(timeout=20)
                self.assertEqual((Path(folder) / "status").read_text().strip(), str(status))

    def test_the_rollback_ignores_further_signals(self):
        body = INSTALL.read_text().split("cleanup_failed_install() {\n", 1)[1]
        first = body.split("stop_spinner", 1)[0]
        self.assertIn("trap '' PIPE INT HUP TERM", first)
        self.assertIn("set +e", first)
        self.assertIn("stop_image_download", body.split("\n}\n", 1)[0])

    def test_a_spinner_started_by_the_rollback_still_stops(self):
        body = INSTALL.read_text().split("cleanup_failed_install() {\n", 1)[1]
        ignore = next(line.strip() for line in body.splitlines() if line.strip().startswith("trap ''"))
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "run.sh"
            script.write_text(textwrap.dedent(f"""\
                set -Eeuo pipefail
                PMX_BASE_DIR={folder}
                source {str(UI)!r}
                OCI_SPINNER=1
                cleanup() {{
                  {ignore}
                  set +e
                  stop_spinner
                  msg_info "Rolling back"
                  sleep 0.3
                  msg_ok "Rolled back"
                  touch {folder}/done
                }}
                trap cleanup EXIT
                false
                """))
            process = subprocess.Popen(["bash", str(script)], stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                self.fail("the rollback did not end")
            self.assertTrue((Path(folder) / "done").exists())

    def test_the_background_download_is_stopped_and_its_files_removed(self):
        text = INSTALL.read_text()
        function = re.search(r"\nDOWNLOAD_PID=\"\"\nDOWNLOAD_PARTIAL=\"\"\nDOWNLOAD_TMPDIR=\"\"\n"
                             r"stop_image_download\(\) \{\n.*?\n\}\n", text, re.S).group(0)
        with tempfile.TemporaryDirectory() as folder:
            partial = Path(folder) / "app_amd64_0123456789abcdef.tar.partial.42"
            log = Path(f"{partial}.log")
            work = Path(folder) / "proxmenux-oci-download-120.Ab12Cd"
            (work / "oci123").mkdir(parents=True)
            script = Path(folder) / "run.sh"
            script.write_text(function + textwrap.dedent(f"""\
                sleep 60 &
                DOWNLOAD_PID=$!
                DOWNLOAD_PARTIAL={partial}
                DOWNLOAD_TMPDIR={work}
                touch "$DOWNLOAD_PARTIAL" "$DOWNLOAD_PARTIAL.log"
                pid=$DOWNLOAD_PID
                stop_image_download
                kill -0 "$pid" 2>/dev/null && exit 9
                exit 0
                """))
            result = subprocess.run(["bash", str(script)], timeout=30)
            self.assertEqual(result.returncode, 0)
            self.assertFalse(partial.exists())
            self.assertFalse(log.exists())
            self.assertFalse(work.exists())

    def test_skopeo_assembles_the_archive_in_a_directory_removed_after_it(self):
        text = INSTALL.read_text()
        function = text.split("download_and_verify_archive() {\n", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('DOWNLOAD_TMPDIR=$(mktemp -d "/var/tmp/proxmenux-oci-download-${VMID}.XXXXXX")', function)
        self.assertIn("TMPDIR=$DOWNLOAD_TMPDIR skopeo copy", function)
        after = function.split('wait "$copy_pid" || copy_status=$?', 1)[1]
        self.assertIn('rm -rf -- "$DOWNLOAD_TMPDIR"', after.split("if (( copy_status != 0 ))", 1)[0])


class Leftovers(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.archives = self.folder / "template" / "cache"
        self.staging = self.folder / "var-tmp"
        self.proc = self.folder / "proc"
        for path in (self.archives, self.staging, self.proc / "77"):
            path.mkdir(parents=True)

    def make(self, path, old=True, directory=False):
        if directory:
            path.mkdir()
        else:
            path.write_text("x")
        if old:
            stamp = time.time() - 2 * cache.MIN_AGE_SECONDS
            os.utime(path, (stamp, stamp))
        return path

    def test_what_a_killed_run_left_is_removed_and_nothing_else(self):
        a = self.archives
        gone = [self.make(a / "image-app_amd64_0123456789abcdef.tar.partial.55"),
                self.make(a / "image-app_amd64_0123456789abcdef.tar.partial.55.log"),
                self.make(a / "image-app_amd64_0123456789abcdef.user-databases.56.tar"),
                self.make(a / "image-app_amd64_0123456789abcdef.user-databases.56.tar.partial"),
                self.make(self.staging / "proxmenux-oci-inputs-120.Ab12Cd", directory=True),
                self.make(self.staging / "proxmenux-oci-seed-120.Zx98Yw", directory=True),
                self.make(self.staging / "proxmenux-oci-download-120.Pq34Rs", directory=True),
                self.make(self.staging / "proxmenux-oci-import-k2j3h4g5", directory=True)]
        kept = [self.make(a / "image-app_amd64_0123456789abcdef.tar"),
                self.make(a / "image-app_amd64_0123456789abcdef.tar.partial.77"),
                self.make(a / "image-app_amd64_fedcba9876543210.tar.partial.58", old=False),
                self.make(a / "notes.partial.59"),
                self.make(self.staging / "proxmenux-oci-inputs-121.Qw12Er", old=False, directory=True),
                self.make(self.staging / "other-dir", directory=True)]
        with patch.object(cache, "PROC", self.proc):
            removed = cache.remove_leftovers([a], staging=self.staging)
        self.assertEqual(sorted(removed), sorted(gone))
        for path in gone:
            self.assertFalse(path.exists(), path)
        for path in kept:
            self.assertTrue(path.exists(), path)

    def test_the_prune_after_an_installation_sweeps_them(self):
        with patch.object(cache, "recorded_archives", return_value=[({}, self.archives / "x.tar")]), \
                patch.object(cache, "remove_leftovers") as sweep, \
                patch.object(cache, "note_installed_references"), \
                patch.object(cache, "unused_archives", return_value=[]), \
                patch.object(cache, "forget_stale_references"):
            cache.prune(self.folder, lock=False)
        sweep.assert_called_once_with({self.archives})

    def test_an_installation_sweeps_them_once_it_holds_the_registry(self):
        text = INSTALL.read_text()
        locked = text.index('flock -n 9 || die')
        self.assertLess(locked, text.index('oci_image_cache.py" leftovers'))
        self.assertLess(text.index('oci_image_cache.py" leftovers'), text.index('CANONICAL_INPUT_DIR=$(mktemp'))

    def test_an_installation_also_sweeps_the_folder_of_its_archive(self):
        text = INSTALL.read_text()
        sweep = text.index('oci_image_cache.py" leftovers "$(dirname "$ARCHIVE_PATH")"')
        self.assertLess(text.index('ARCHIVE_PATH=$(pvesm path "$ARCHIVE_VOLUME")'), sweep)
        self.assertLess(sweep, text.index("download_and_verify_archive() {"))
        self.assertLess(text.index("SWEEP_LEFTOVERS=1"), text.index("skopeo_transport_reference() {"))

    def test_a_folder_named_by_no_record_is_swept_alone(self):
        partial = self.make(self.archives / "image-app_amd64_0123456789abcdef.tar.partial.55")
        staged = self.make(self.staging / "proxmenux-oci-inputs-120.Ab12Cd", directory=True)
        root = self.folder / "instances"
        root.mkdir()
        with patch.object(cache, "PROC", self.proc), patch.object(cache, "STAGING", self.staging), \
                patch.object(cache.instances, "ROOT", root), \
                patch.object(cache, "recorded_archives", return_value=[]), \
                patch("builtins.print"):
            self.assertEqual(cache.main(["leftovers", str(self.archives)]), 0)
            self.assertFalse(partial.exists())
            self.assertTrue(staged.exists())
            self.assertEqual(cache.main(["leftovers"]), 0)
            self.assertFalse(staged.exists())


class DetachedLifecycle(unittest.TestCase):
    """The lifecycle program writes a file when it reaches its end."""

    def front_end(self, folder, program, stdout=subprocess.PIPE):
        code = textwrap.dedent(f"""\
            import os, sys
            sys.path.insert(0, {str(ROOT / 'src')!r})
            from proxmenux_oci import detached
            detached.LOGS = __import__('pathlib').Path({str(folder)!r}) / 'logs'
            sys.exit(detached.run(['bash', '-c', {program!r}], dict(os.environ)))
            """)
        return subprocess.Popen([sys.executable, "-c", code], stdout=stdout, stderr=subprocess.STDOUT,
                                start_new_session=True)

    def test_a_closed_terminal_only_stops_the_relay(self):
        with tempfile.TemporaryDirectory() as folder:
            program = (f"touch {folder}/started; for i in $(seq 15); do echo step $i; sleep 0.1; done; "
                       f"touch {folder}/finished")
            front = self.front_end(folder, program)
            self.assertTrue(wait_for(Path(folder) / "started"))
            # A hang-up reaches the whole group of the terminal.
            os.killpg(front.pid, signal.SIGHUP)
            front.communicate(timeout=20)
            self.assertTrue(wait_for(Path(folder) / "finished"))
            self.assertEqual(front.returncode, 0)
            log = next((Path(folder) / "logs").glob("*.log"))
            self.assertIn("step 15", log.read_text())
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_output_is_relayed_and_ctrl_c_asks_the_program_to_stop(self):
        with tempfile.TemporaryDirectory() as folder:
            program = (f"trap 'echo stopping; touch {folder}/stopped; exit 3' INT; "
                       f"echo ready; touch {folder}/started; for i in $(seq 100); do sleep 0.1; done")
            front = self.front_end(folder, program)
            self.assertTrue(wait_for(Path(folder) / "started"))
            front.send_signal(signal.SIGINT)
            output, _ = front.communicate(timeout=20)
            self.assertTrue((Path(folder) / "stopped").exists())
            self.assertIn(b"ready", output)
            self.assertIn(b"stopping", output)
            self.assertEqual(front.returncode, 3)

    def test_the_program_follows_the_width_of_the_terminal_that_shows_it(self):
        import fcntl
        import oci_ui
        import pty
        import struct
        import termios
        main, terminal = pty.openpty()
        self.addCleanup(os.close, main)
        self.addCleanup(os.close, terminal)
        with patch.object(detached.sys, 'stdout', Mock(fileno=lambda: terminal)):
            environment = detached._shown_on({'A': '1'})
        self.assertEqual(environment, {'A': '1', 'OCI_TERMINAL': os.ttyname(terminal)})
        with patch.dict(os.environ, environment):
            for columns in (120, 48):
                fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack('HHHH', 20, columns, 0, 0))
                text = oci_ui.fit('x' * 200, ' 37%')
                self.assertEqual(len(text), columns - 8)
                self.assertTrue(text.endswith('… 37%'))
        with patch.object(detached.sys, 'stdout', Mock(fileno=Mock(side_effect=OSError))):
            self.assertEqual(detached._shown_on({'A': '1'}), {'A': '1'})
        with patch.dict(os.environ, {'OCI_TERMINAL': '/nonexistent', 'COLUMNS': '60'}):
            self.assertEqual(len(oci_ui.fit('x' * 200)), 52)

    def test_a_hang_up_is_reported_to_the_caller(self):
        with tempfile.TemporaryDirectory() as folder:
            code = textwrap.dedent(f"""\
                import os, sys
                sys.path.insert(0, {str(ROOT / 'src')!r})
                from proxmenux_oci import detached
                detached.LOGS = __import__('pathlib').Path({folder!r}) / 'logs'
                stops = []
                program = 'touch {folder}/started; for i in $(seq 10); do sleep 0.1; done; touch {folder}/finished'
                code = detached.run(['bash', '-c', program], dict(os.environ), interruptions=stops)
                open({folder!r} + '/stops', 'w').write(repr([int(number) for number in stops]))
                sys.exit(code)
                """)
            front = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, start_new_session=True)
            self.assertTrue(wait_for(Path(folder) / "started"))
            front.send_signal(signal.SIGHUP)
            front.communicate(timeout=20)
            self.assertEqual(front.returncode, 0)
            self.assertTrue((Path(folder) / "finished").exists())
            self.assertEqual((Path(folder) / "stops").read_text(), repr([int(signal.SIGHUP)]))

    def test_the_automatic_recovery_is_waited_for_but_never_killed(self):
        process = Mock()
        process.wait.side_effect = subprocess.TimeoutExpired("recover", 600)
        with patch.object(management, "restored_applications", return_value=[{"vmid": 120}]), \
                patch.object(detached, "start", return_value=process) as start, \
                patch.object(subprocess, "run") as run:
            management.recover_automatically(ROOT)
        self.assertIn("--automatic", start.call_args.args[0])
        process.wait.assert_called_once_with(timeout=600)
        process.kill.assert_not_called()
        process.terminate.assert_not_called()
        run.assert_not_called()

    def test_a_program_started_detached_has_a_session_of_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            process = detached.start([sys.executable, "-c", "import os; print(os.getsid(0) == os.getpid())"],
                                     dict(os.environ), logs=Path(folder))
            self.assertEqual(process.wait(timeout=20), 0)
            self.assertEqual(next(Path(folder).glob("*.log")).read_text().strip(), "True")

    def test_the_menu_runs_its_lifecycle_programs_detached(self):
        with patch.object(detached, "run", return_value=0) as run, \
                patch.object(management, "carry_records"), \
                patch("proxmenux_oci.console.show_logo"), patch("proxmenux_oci.console.msg_title"), \
                patch.object(sys.stdin, "isatty", return_value=False):
            self.assertTrue(management._run_lifecycle(["true"], "Update OCI"))
        run.assert_called_once()

    def test_old_logs_are_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            for index in range(detached.KEEP + 5):
                path = logs / f"old-{index:02d}.log"
                path.write_text("x")
                os.utime(path, (index, index))
            os.close(detached._open_log(logs))
            self.assertEqual(len(list(logs.glob("*.log"))), detached.KEEP)
            self.assertFalse((logs / "old-00.log").exists())


class StaleMarks(unittest.TestCase):
    def test_a_mark_of_a_killed_operation_is_not_a_running_one(self):
        with tempfile.TemporaryDirectory() as folder:
            markers, proc = Path(folder) / "marks", Path(folder) / "proc"
            markers.mkdir()
            (proc / "4242").mkdir(parents=True)
            fields = ["S"] + ["0"] * 18 + ["777"]
            (proc / "4242" / "stat").write_text("4242 (python3) " + " ".join(fields))
            (markers / "120").write_text(json.dumps(
                {"started": time.time(), "ended": None, "process": {"pid": 4242, "start": 777}}))
            (markers / "121").write_text(json.dumps(
                {"started": time.time(), "ended": None, "process": {"pid": 4343, "start": 778}}))
            with patch.object(notice, "PROC", proc), patch.object(notice, "MARKERS", markers):
                self.assertTrue(notice.running(120))
                self.assertFalse(notice.running(121))
                self.assertTrue(relay.operation_marked(120))
                self.assertFalse(relay.operation_marked(121))


if __name__ == "__main__":
    unittest.main()
