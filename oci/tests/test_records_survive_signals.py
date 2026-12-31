"""Once an application runs, only its records are left to save: Ctrl-C, a
closed terminal or a stop request do not leave it without them."""
from pathlib import Path
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

REMOTE = Path(__file__).resolve().parents[1] / "remote"
SIGNALS = (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)
STACKS = ("immich", "nextcloud", "paperless", "tandoor")
# Stands for the program that saves the records.
SAVING = """\
import pathlib, sys, time
folder = pathlib.Path({folder!r})
(folder / "started").touch()
time.sleep(1)
(folder / "saved").write_text(" ".join(sys.argv[1:]))
"""


def default_signals():
    for number in SIGNALS:
        signal.signal(number, signal.SIG_DFL)


class RecordsSurviveSignals(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def interrupted(self, command, *numbers, **environment):
        """The output of a command whose whole group receives the signals
        while it saves the records, the way a terminal sends them."""
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   start_new_session=True, preexec_fn=default_signals,
                                   env={**os.environ, "PMX_BASE_DIR": str(self.folder), **environment})
        try:
            deadline = time.monotonic() + 20
            while not (self.folder / "started").exists() and time.monotonic() < deadline:
                time.sleep(.02)
            for number in numbers:
                os.killpg(process.pid, number)
            output, _ = process.communicate(timeout=20)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
        return process.returncode, output

    def shell(self, *lines):
        script = self.folder / "run.sh"
        script.write_text("\n".join(("set -Eeuo pipefail", f"source {str(REMOTE / 'oci_ui.sh')!r}",
                                     f"SCRIPT_DIR={self.folder}", *lines)) + "\n")
        return ["bash", str(script)]

    def test_a_stack_says_that_it_saves_its_records_and_ends_it(self):
        (self.folder / "oci_native_stack.py").write_text(SAVING.format(folder=str(self.folder)))
        command = self.shell(f"source {str(REMOTE / 'oci_native_stack.sh')!r}", "OCI_NATIVE_PRIMARY=110",
                             "trap 'echo rollback $?' EXIT", "oci_native_finalize", "echo result")
        for spinner in ("0", "1"):
            with self.subTest(spinner=spinner):
                for name in ("started", "saved"):
                    (self.folder / name).unlink(missing_ok=True)
                status, output = self.interrupted(command, *SIGNALS, OCI_SPINNER=spinner)
                self.assertEqual(status, 0, output)
                self.assertEqual((self.folder / "saved").read_text(), "finalize 110")
                order = [output.index(text) for text in ("Saving the stack records...", "Stack records saved", "result")]
                self.assertEqual(order, sorted(order))

    def test_records_that_cannot_be_saved_are_an_error(self):
        (self.folder / "oci_native_stack.py").write_text("raise SystemExit(1)\n")
        command = self.shell(f"source {str(REMOTE / 'oci_native_stack.sh')!r}", "OCI_NATIVE_PRIMARY=110",
                             "oci_native_finalize", "echo result")
        result = subprocess.run(command, capture_output=True, text=True, timeout=20,
                                env={**os.environ, "PMX_BASE_DIR": str(self.folder)})
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Stack records saved", result.stdout)
        self.assertNotIn("result", result.stdout)

    def test_the_four_dedicated_stacks_end_with_it(self):
        for name in STACKS:
            source = (REMOTE / f"install_{name}_stack.sh").read_text()
            self.assertIn("\nINSTALL_COMPLETE=1\noci_native_finalize\nprintf 'PROXMENUX_RESULT=", source, name)

    def test_a_single_container_keeps_its_record_and_can_be_stopped_afterwards(self):
        source = (REMOTE / "install_oci.sh").read_text()
        traps = source[source.index("trap 'exit 130' INT"):source.index("trap 'exit 143' TERM")] + "trap 'exit 143' TERM"
        start = source.index("SIGNAL_TRAPS=")
        # Before the signals are ignored, a stop still undoes the installation.
        self.assertNotIn("\nINSTALL_COMPLETE=1\n", source[:start])
        step = source[start:source.index('eval "$SIGNAL_TRAPS"', start)] + 'eval "$SIGNAL_TRAPS"'
        (self.folder / "oci_instances.py").write_text(SAVING.format(folder=str(self.folder)))
        command = self.shell("VMID=120 ARCHIVE_PATH=/a.tar DIGEST=sha256:1 OWN_ADDRESS= RESUME_STATE=",
                             traps, step, "trap -p INT HUP TERM", "kill -TERM $$")
        status, output = self.interrupted(command, *SIGNALS)
        self.assertEqual((self.folder / "saved").read_text(), "complete 120 --archive /a.tar --digest sha256:1")
        self.assertNotIn("without a verifiable record", output)
        for number in ("130", "129", "143"):
            self.assertIn(f"exit {number}", output)
        self.assertEqual(status, 143)

    def test_a_multi_container_application_says_it_and_ends_it(self):
        script = self.folder / "run.py"
        script.write_text(textwrap.dedent(f"""\
            import subprocess, sys
            sys.path.insert(0, {str(REMOTE)!r})
            import install_generic_stack as generic
            generic.begin_records()
            subprocess.run([sys.executable, "-c", {SAVING.format(folder=str(self.folder))!r}, "records"], check=True)
            generic.msg_ok("result")
            """))
        status, output = self.interrupted([sys.executable, "-B", str(script)], *SIGNALS)
        self.assertEqual(status, 0, output)
        self.assertEqual((self.folder / "saved").read_text(), "records")
        self.assertLess(output.index("Saving the stack records..."), output.index("result"))

    def test_the_general_installer_protects_everything_from_the_first_record(self):
        source = (REMOTE / "install_generic_stack.py").read_text()
        steps = ["report_halt_relay(services)", "persist_instances(", "refresh_notes(services)",
                 "msg_ok(translate('Stack records saved'))"]
        pieces = source.split(" begin_records()\n")[1:]
        self.assertEqual(len(pieces), 2)
        for piece in pieces:
            lines = [line.strip() for line in piece.splitlines()[:4]]
            for line, step in zip(lines, steps):
                self.assertTrue(line.startswith(step), line)


if __name__ == "__main__":
    unittest.main()
