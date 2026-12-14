"""A first start that fails keeps what an s6-overlay image wrote inside the
container: with a terminal as console its services print nothing there, and
a recovery destroys the container. The log is read from the host without
leaving the root filesystem of the container."""

import os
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
import oci_uncaught_log as uncaught  # noqa: E402

REMOTE = ROOT / "remote"
INSTALLER = (REMOTE / "install_oci.sh").read_text()
HTTP = {"scheme": "http", "port": 9119, "path": "/", "timeout_seconds": 600, "stability_seconds": 4}


def function(source, name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", source, re.M | re.S).group(0)


class ReadTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "rootfs"
        self.logs = self.root / "run/uncaught-logs"
        self.logs.mkdir(parents=True)

    def test_the_last_lines_are_read_clean(self):
        lines = [f"2026-12-14T08:00:{i:02d} line {i}" for i in range(100)]
        (self.logs / "current").write_text("\n".join(lines) + "\n\x1b[31mred\x1b[0m\r\nbell\x07\n\n")
        found = uncaught.read_tail(str(self.root), 5)
        self.assertEqual(found, ["2026-12-14T08:00:97 line 97", "2026-12-14T08:00:98 line 98",
                                 "2026-12-14T08:00:99 line 99", "red", "bell"])
        self.assertEqual(len(uncaught.read_tail(str(self.root))), uncaught.LINES)

    def test_a_large_log_is_read_from_its_end_only(self):
        with open(self.logs / "current", "w") as output:
            output.write("x" * (uncaught.LIMIT * 4) + "\n")
            output.write("last\n")
        self.assertEqual(uncaught.read_tail(str(self.root)), ["last"])

    def test_a_long_line_is_cut(self):
        (self.logs / "current").write_text("y" * 5000 + "\n")
        self.assertEqual(uncaught.read_tail(str(self.root)), ["y" * uncaught.LINE_LIMIT])

    def test_an_image_without_s6_overlay_gives_nothing(self):
        self.assertEqual(uncaught.read_tail(str(self.root)), [])
        self.assertEqual(uncaught.read_tail(str(self.base / "missing")), [])

    def test_a_link_never_leaves_the_root_filesystem(self):
        secret = self.base / "host-secret"
        secret.write_text("host secret\n")
        (self.logs / "current").symlink_to(secret)
        self.assertEqual(uncaught.read_tail(str(self.root)), [])
        (self.logs / "current").unlink()
        (self.logs / "current").symlink_to("../../../host-secret")
        self.assertEqual(uncaught.read_tail(str(self.root)), [])

    def test_a_link_at_any_part_gives_nothing_even_inside_the_container(self):
        inside = self.root / "var/log/s6"
        inside.mkdir(parents=True)
        (inside / "current").write_text("inside\n")
        (self.logs / "current").symlink_to("/var/log/s6/current")
        self.assertEqual(uncaught.read_tail(str(self.root)), [])
        (self.logs / "current").unlink()
        (self.logs / "current").symlink_to("../../var/log/s6/current")
        self.assertEqual(uncaught.read_tail(str(self.root)), [])
        (self.logs / "current").unlink()
        self.logs.rmdir()
        self.logs.symlink_to("/var/log/s6")
        self.assertEqual(uncaught.read_tail(str(self.root)), [])
        self.logs.unlink()
        (self.root / "run").rmdir()
        (self.root / "var/log/s6/uncaught-logs").mkdir()
        (self.root / "var/log/s6/uncaught-logs/current").write_text("inside\n")
        (self.root / "run").symlink_to("var/log/s6")
        self.assertEqual(uncaught.read_tail(str(self.root)), [])

    def test_an_empty_file_or_one_on_another_filesystem_gives_nothing(self):
        # Kernel files of procfs report no size; a mount below /run is not the log.
        (self.logs / "current").write_text("")
        self.assertEqual(uncaught.read_tail(str(self.root)), [])
        (self.logs / "current").write_text("line\n")
        self.assertEqual(uncaught.read_tail(str(self.root)), ["line"])
        real = os.fstat
        for moved in (self.logs / "current", self.logs):
            inode = moved.stat().st_ino

            def fstat(fd, inode=inode):
                found = real(fd)
                if found.st_ino != inode:
                    return found
                return os.stat_result((found.st_mode, found.st_ino, found.st_dev + 1, *found[3:]))
            with self.subTest(moved=moved.name), patch.object(uncaught.os, "fstat", fstat):
                self.assertEqual(uncaught.read_tail(str(self.root)), [])
        with patch.object(uncaught.os, "fstat", real):
            self.assertEqual(uncaught.read_tail(str(self.root)), ["line"])

    def test_a_file_that_is_not_regular_is_not_opened(self):
        os.mkfifo(self.logs / "current")
        self.assertEqual(uncaught.read_tail(str(self.root)), [])
        (self.logs / "current").unlink()
        (self.logs / "current").mkdir()
        self.assertEqual(uncaught.read_tail(str(self.root)), [])

    def test_a_stopped_container_gives_nothing(self):
        with patch.object(uncaught, "running_pid", return_value=None), \
                patch.object(uncaught, "read_tail") as read:
            self.assertEqual(uncaught.tail(900), [])
        read.assert_not_called()

    def test_a_running_container_is_read_through_its_init(self):
        with patch.object(uncaught, "running_pid", return_value=4321), \
                patch.object(uncaught, "read_tail", return_value=["a"]) as read:
            self.assertEqual(uncaught.tail(900), ["a"])
        read.assert_called_once_with("/proc/4321/root", uncaught.LINES)

    def test_the_report_has_a_header_only_with_lines(self):
        written = []
        with patch.object(uncaught, "tail", return_value=[]):
            uncaught.report(900, written.append)
        self.assertEqual(written, [])
        with patch.object(uncaught, "tail", return_value=["first", "second"]):
            uncaught.report(900, written.append)
        self.assertEqual(written, [uncaught.HEADER, "  first", "  second"])

    def test_no_lxc_info_is_no_container(self):
        with patch.object(uncaught.subprocess, "run", side_effect=FileNotFoundError("lxc-info")):
            self.assertIsNone(uncaught.running_pid(900))


class FailedStartTests(unittest.TestCase):
    def test_the_installer_logs_it_on_every_failed_first_start(self):
        helper = function((REMOTE / "oci_ui.sh").read_text(), "oci_uncaught_output")
        self.assertIn('"${SCRIPT_DIR}/oci_uncaught_log.py" "$1"', helper)
        self.assertIn('>>"${OCI_LOG:-/dev/stderr}"', helper)
        self.assertIn("|| true", helper)
        for name, error in (("die_container_stopped", 'die "$1"'),
                            ("startup_healthcheck", 'READY_ERROR="$(translate "The application did not respond in time:")'),
                            ("running_check", 'READY_ERROR="$(translate "The container stopped after starting:")')):
            body = function(INSTALLER, name)
            with self.subTest(name=name):
                # After the console messages and before the error, which shows the end of the log.
                self.assertLess(body.index("RUNTIME_CONSOLE_LOG"), body.index('oci_uncaught_output "$VMID"'))
                self.assertLess(body.index('oci_uncaught_output "$VMID"'), body.index(error))

    def test_an_update_shows_it_with_the_error_of_its_candidate(self):
        # The candidate of an update runs install_oci.sh with its output and
        # its log in one file, which the update reads when it fails.
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            log = folder / "installer.log"
            (folder / "oci_uncaught_log.py").write_text(
                f"print({uncaught.HEADER!r})\nprint('  hermes: default_plugins ensure --timeout 300')\n")
            (folder / "console.log").write_text("s6-rc: info: service legacy-services successfully started\r\n")
            stubs = ('container_is_running() { return 0; }\nhealthcheck_probe() { return 1; }\n'
                     'sleep() { :; }\n')
            script = ("set -Eeuo pipefail\n" + f'source "{REMOTE}/oci_ui.sh"\n'
                      + function(INSTALLER, "die") + function(INSTALLER, "die_container_stopped")
                      + function(INSTALLER, "ready_failed") + function(INSTALLER, "startup_healthcheck") + stubs
                      + f'SCRIPT_DIR="{folder}"\nVMID=900\nHC_URL=http://10.0.0.2:9119/\nHC_TIMEOUT=4\n'
                      + f'HC_STABILITY=0\nRUNTIME_CONSOLE_LOG="{folder}/console.log"\n'
                      + "startup_healthcheck || ready_failed\n")
            env = {**os.environ, "OCI_LOG": str(log), "OCI_SPINNER": "0", "PMX_BASE_DIR": str(folder)}
            with open(log, "a") as output:
                done = subprocess.run(["bash", "-c", script], env=env, stdin=subprocess.DEVNULL,
                                      stdout=output, stderr=subprocess.STDOUT)
            self.assertEqual(done.returncode, 1)
            detail, lines = transaction.installer_failure(log)
        self.assertEqual(detail, "The application did not respond in time: http://10.0.0.2:9119/")
        self.assertIn(uncaught.HEADER, lines)
        self.assertIn("hermes: default_plugins ensure --timeout 300", lines)

    def test_a_modified_or_restored_application_that_does_not_answer_logs_it(self):
        clock = iter(range(0, 10000))
        logged = []
        with patch.object(transaction, "run", lambda *args: b"status: running\n" if args[:2] == ("pct", "status") else b""), \
                patch.object(transaction.time, "monotonic", lambda: next(clock)), \
                patch.object(transaction.time, "sleep"), \
                patch.object(transaction, "space_note", return_value=""), \
                patch.object(transaction, "init_ended", return_value=False), \
                patch.object(transaction, "log", logged.append), \
                patch.object(transaction, "probe_once", return_value=None), \
                patch.object(uncaught, "tail", return_value=["s6-rc: fatal: timed out"]) as read:
            with self.assertRaisesRegex(ValueError, "did not pass"):
                transaction.healthcheck(900, {}, check=dict(HTTP), modified=True)
        read.assert_called_once_with(900, uncaught.LINES)
        self.assertEqual(logged[-2:], [uncaught.HEADER, "  s6-rc: fatal: timed out"])

    def test_a_stopped_application_is_not_read(self):
        with patch.object(transaction, "run", lambda *args: b"status: stopped\n"), \
                patch.object(transaction, "log"), patch.object(transaction, "space_note", return_value=""), \
                patch.object(uncaught, "tail") as read:
            with self.assertRaisesRegex(ValueError, "stopped"):
                transaction.healthcheck(900, {}, check=dict(HTTP))
        read.assert_not_called()

    def test_a_stack_member_that_does_not_answer_logs_it(self):
        adapter = oci_stack_native.NativeAdapter.__new__(oci_stack_native.NativeAdapter)
        adapter.records = {900: {}}
        check = {"type": "http", "url": "http://10.0.0.2:8080/", "timeout_seconds": 4}
        clock = iter(range(0, 10000))
        logged = []
        with patch.object(adapter, "is_job", return_value=False, create=True), \
                patch.object(adapter, "service_check", return_value=check, create=True), \
                patch.object(adapter, "is_running", return_value=True, create=True), \
                patch.object(adapter, "describe", return_value="CT 900", create=True), \
                patch.object(adapter, "leave_init", return_value=False, create=True), \
                patch.object(adapter, "web_answers", side_effect=RuntimeError("no answer"), create=True), \
                patch.object(oci_stack_native.member_tx, "init_ended", return_value=False), \
                patch.object(oci_stack_native.member_tx, "log", logged.append), \
                patch.object(oci_stack_native.member_tx, "space_note", return_value=""), \
                patch.object(oci_stack_native.time, "monotonic", lambda: next(clock)), \
                patch.object(oci_stack_native.time, "sleep"), \
                patch.object(uncaught, "tail", return_value=["[migrations] done"]):
            with self.assertRaisesRegex(ValueError, "A member did not pass its service check: CT 900"):
                adapter.healthcheck(900)
        self.assertEqual(logged[-2:], [uncaught.HEADER, "  [migrations] done"])

    def test_the_stack_installers_log_it_too(self):
        generic = (REMOTE / "install_generic_stack.py").read_text()
        wait = generic[generic.index("def wait_web("):generic.index("def qbittorrent_password_hash(")]
        self.assertLess(wait.index("oci_uncaught_log.report(primary['vmid']"),
                        wait.index("The application did not pass its HTTP check:"))
        paperless = (REMOTE / "install_paperless_stack.sh").read_text()
        self.assertIn('|| { oci_uncaught_output "$APPLICATION_ID"; die "$(translate "The application did not pass '
                      'its HTTP check:") Paperless-ngx"; }', paperless)


if __name__ == "__main__":
    unittest.main()
