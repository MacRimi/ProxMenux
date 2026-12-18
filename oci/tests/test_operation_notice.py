"""An update or a recreation marks its containers for the Monitor and reports
its result once, whether it works or fails."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_operation_notice as notice


class OperationNoticeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.markers = Path(tmp.name)
        patcher = patch.object(notice, "MARKERS", self.markers)
        patcher.start()
        self.addCleanup(patcher.stop)

    def mark(self, vmid):
        return json.loads((self.markers / str(vmid)).read_text())

    def test_the_containers_are_marked_while_it_runs_and_the_result_is_sent(self):
        with patch.object(notice, "notify") as notify:
            with notice.operation([115, 116], "update", "Immich", 115):
                self.assertIsNone(self.mark(115)["ended"])
                self.assertIsNone(self.mark(116)["ended"])
                notify.assert_not_called()
            self.assertIsNotNone(self.mark(115)["ended"])
        notify.assert_called_once_with("oci_update_completed",
                                       {"app_name": "Immich", "vmid": 115, "containers": "CT 115, CT 116"})

    def test_a_failure_is_reported_with_its_reason_and_raised(self):
        with patch.object(notice, "notify") as notify:
            with self.assertRaises(RuntimeError):
                with notice.operation([120], "recreate", "Jellyfin"):
                    raise RuntimeError("the new image did not answer")
        event, data = notify.call_args.args
        self.assertEqual(event, "oci_recreate_failed")
        self.assertEqual(data["reason"], "the new image did not answer")
        self.assertIsNotNone(self.mark(120)["ended"])

    def test_a_monitor_that_does_not_answer_never_stops_the_operation(self):
        with patch.object(notice.urllib.request, "urlopen", side_effect=OSError("refused")):
            self.assertFalse(notice.notify("oci_update_completed", {"app_name": "x"}))
            with notice.operation([120], "update", "Jellyfin"):
                pass

    def test_the_event_carries_the_token_the_monitor_gave_root(self):
        token = self.markers / "token"
        token.write_text("a" * 64 + "\n")
        sent = []

        class Answer:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(request, **kwargs):
            sent.append(request)
            return Answer()

        with patch.object(notice, "TOKEN", token), patch.object(notice.urllib.request, "urlopen", urlopen):
            self.assertTrue(notice.notify("oci_update_completed", {"app_name": "x"}))
        self.assertEqual(sent[0].get_header(notice.TOKEN_HEADER.capitalize()), "a" * 64)

    def test_both_engines_report_through_it(self):
        self.assertIn("oci_operation_notice.operation", (ROOT / "remote/oci_update_current.py").read_text())
        self.assertIn("oci_operation_notice.operation", (ROOT / "remote/oci_stack_native.py").read_text())
        self.assertIn("oci_operation_notice.operation", (ROOT / "remote/oci_stack_modify.py").read_text())



def stat_line(pid, start, state="S"):
    return f"{pid} (oci update) {state} " + " ".join(str(field) for field in range(1, 19)) + f" {start} 0 0\n"


class MarkReaderTests(unittest.TestCase):
    """A mark is live while the process that wrote it runs, or while the
    transaction it left waits for its recovery."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.markers, self.instances, self.proc = base / "markers", base / "instances", base / "proc"
        for path in (self.markers, self.instances, self.proc):
            path.mkdir()
        for name, value in (("MARKERS", self.markers), ("INSTANCES", self.instances), ("PROC", self.proc)):
            patcher = patch.object(notice, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def process(self, pid, start, state="S"):
        (self.proc / str(pid)).mkdir(exist_ok=True)
        (self.proc / str(pid) / "stat").write_text(stat_line(pid, start, state))

    def kill(self, pid):
        (self.proc / str(pid) / "stat").unlink()
        (self.proc / str(pid)).rmdir()

    def record(self, vmid, **fields):
        (self.instances / str(vmid)).mkdir()
        (self.instances / str(vmid) / "oci-compose.json").write_text(json.dumps({"vmid": vmid, **fields}))

    def test_the_mark_names_the_process_of_the_operation(self):
        self.process(os.getpid(), 555)
        notice.begin([120])
        mark = json.loads((self.markers / "120").read_text())
        self.assertEqual(mark["process"], {"pid": os.getpid(), "start": 555})
        self.assertIsNone(mark["ended"])
        self.assertTrue(notice.active(120))

    def test_a_killed_process_leaves_no_live_mark(self):
        self.process(os.getpid(), 555)
        notice.begin([120])
        self.kill(os.getpid())
        self.assertFalse(notice.active(120))

    def test_a_killed_process_not_reaped_yet_leaves_no_live_mark(self):
        self.process(os.getpid(), 555)
        notice.begin([120])
        for state in ("Z", "X"):
            with self.subTest(state=state):
                self.process(os.getpid(), 555, state)
                self.assertFalse(notice.active(120))

    def test_a_pid_that_another_process_took_again_leaves_no_live_mark(self):
        self.process(os.getpid(), 555)
        notice.begin([120])
        self.process(os.getpid(), 556)
        self.assertFalse(notice.active(120))

    def test_a_killed_operation_that_waits_for_its_recovery_stays_live(self):
        self.process(os.getpid(), 555)
        notice.begin([120, 121, 122])
        self.kill(os.getpid())
        self.record(120, pending_transaction="/journal/transaction.json")
        self.record(121, stack_member={"primary_vmid": 122})
        self.record(122, pending_stack_transaction="/journal/stack.json")
        self.assertTrue(notice.active(120))
        self.assertTrue(notice.active(121))
        self.assertTrue(notice.active(122))
        self.record(123, status="installed")
        self.assertFalse(notice.active(123))

    def test_no_mark_is_trusted_past_the_limit(self):
        self.process(os.getpid(), 555)
        self.record(120, pending_transaction="/journal/transaction.json")
        notice.begin([120])
        self.assertFalse(notice.active(120, now=time.time() + notice.LIMIT + 1))

    def test_an_ended_mark_counts_only_for_its_grace(self):
        notice.end([120])
        self.assertFalse(notice.active(120))
        self.assertTrue(notice.active(120, grace=120))
        self.assertFalse(notice.active(120, grace=120, now=time.time() + 121))

    def test_an_ended_mark_stays_live_while_its_recovery_is_pending(self):
        self.process(os.getpid(), 555)
        notice.end([120, 121])
        self.record(120, pending_transaction="/journal/transaction.json")
        self.record(121, status="installed")
        self.assertTrue(notice.active(120))
        self.assertTrue(notice.active(120, grace=120, now=time.time() + 121))
        self.assertFalse(notice.active(120, now=time.time() + notice.LIMIT + 1))
        self.assertFalse(notice.active(121, grace=120, now=time.time() + 121))

    def test_a_mark_of_an_older_engine_without_its_process_is_not_live(self):
        (self.markers / "120").write_text(json.dumps({"started": time.time(), "ended": None}))
        self.assertFalse(notice.active(120))
        (self.markers / "121").write_text("not json")
        self.assertFalse(notice.active(121))
        self.assertFalse(notice.active(130))

    def test_a_recovery_takes_over_the_marks_and_ends_them_however_it_goes(self):
        self.process(4242, 1)
        (self.markers / "120").write_text(json.dumps(
            {"started": time.time(), "ended": None, "process": {"pid": 4242, "start": 1}}))
        self.kill(4242)
        self.process(os.getpid(), 555)
        with self.assertRaises(RuntimeError):
            with notice.resumed([120]):
                self.assertEqual(json.loads((self.markers / "120").read_text())["process"]["pid"], os.getpid())
                self.assertTrue(notice.active(120))
                raise RuntimeError("recovery failed")
        self.assertIsNotNone(json.loads((self.markers / "120").read_text())["ended"])
        self.assertFalse(notice.active(120))

    def test_a_failed_recovery_that_leaves_the_transaction_pending_stays_live(self):
        self.process(os.getpid(), 555)
        self.record(120, pending_transaction="/journal/transaction.json")
        with self.assertRaises(RuntimeError):
            with notice.resumed([120]):
                raise RuntimeError("There are extra disks or bind mounts outside the journal")
        self.assertIsNotNone(json.loads((self.markers / "120").read_text())["ended"])
        self.assertTrue(notice.active(120, grace=120, now=time.time() + 121))

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "needs /proc")
    def test_a_real_process_killed_with_sigkill(self):
        patcher = patch.object(notice, "PROC", Path("/proc"))
        patcher.start()
        self.addCleanup(patcher.stop)
        child = subprocess.Popen([sys.executable, "-c",
                                  "import sys; sys.path.insert(0, sys.argv[1]); import oci_operation_notice as n; "
                                  "from pathlib import Path; n.MARKERS = Path(sys.argv[2]); n.begin([120]); "
                                  "print('ready', flush=True); import time; time.sleep(60)",
                                  str(ROOT / "remote"), str(self.markers)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline().strip(), "ready")
        self.assertTrue(notice.active(120))
        os.kill(child.pid, signal.SIGKILL)
        child.wait()
        self.assertFalse(notice.active(120))


if __name__ == "__main__":
    unittest.main()
