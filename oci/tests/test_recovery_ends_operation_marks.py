"""A recovery takes over the marks of the operation it resumes and ends them,
whether it succeeds or fails."""

import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_instance_transaction as transaction  # noqa: E402
import oci_operation_notice as notice  # noqa: E402
import oci_stack_native as native  # noqa: E402


class RecoveryEndsMarks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.markers, proc = self.base / "markers", self.base / "proc"
        self.markers.mkdir()
        (proc / str(os.getpid())).mkdir(parents=True)
        (proc / str(os.getpid()) / "stat").write_text(
            f"{os.getpid()} (python3) S " + " ".join(["1"] * 18) + " 555 0\n")
        for name, value in (("MARKERS", self.markers), ("PROC", proc), ("INSTANCES", self.base / "instances")):
            patcher = patch.object(notice, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.seen = []

    def killed_mark(self, vmid):
        (self.markers / str(vmid)).write_text(json.dumps(
            {"started": time.time(), "ended": None, "process": {"pid": 999999, "start": 1}}))

    def mark(self, vmid):
        return json.loads((self.markers / str(vmid)).read_text())

    def watch(self, *vmids, error=None):
        def step(*args, **kwargs):
            self.seen.append([(self.mark(vmid)["process"]["pid"], notice.active(vmid)) for vmid in vmids])
            if error:
                raise error
            return {}
        return step

    def transaction_main(self, action, step):
        journal = self.base / "transaction.json"
        journal.write_text(json.dumps({"vmid": 120}))
        argv = ["oci_instance_transaction.py", action, "120", "--journal", str(journal)]
        with patch.object(sys, "argv", argv), patch.object(transaction.os, "geteuid", return_value=0), \
                patch.object(transaction.native_reads, "session", return_value=contextlib.nullcontext()), \
                patch.object(transaction.instances, "locked", return_value=contextlib.nullcontext()), \
                patch.object(transaction, "release_stale_marker", return_value=False), \
                patch.object(transaction, "open_log"), patch.object(transaction, "report_error"), \
                patch.object(transaction, "pending_journal", return_value=None), \
                patch.object(transaction, "recover", side_effect=step), \
                patch.object(transaction, "commit", side_effect=step), \
                patch.object(transaction, "show_status"):
            return transaction.main()

    def test_the_recovery_of_a_container_ends_the_mark_it_resumed(self):
        for action, error in (("recover", None), ("recover", RuntimeError("failed")), ("commit", None)):
            with self.subTest(action=action, error=error):
                self.seen.clear()
                self.killed_mark(120)
                result = self.transaction_main(action, self.watch(120, error=error))
                self.assertEqual(result, 1 if error else 0)
                self.assertEqual(self.seen, [[(os.getpid(), True)]])
                self.assertIsNotNone(self.mark(120)["ended"])
                self.assertFalse(notice.active(120))

    def test_its_status_leaves_the_mark_as_it_is(self):
        self.killed_mark(120)
        before = self.mark(120)
        self.assertEqual(self.transaction_main("status", self.watch(120)), 0)
        self.assertEqual(self.mark(120), before)

    def test_the_recovery_of_a_stack_ends_the_marks_of_every_member(self):
        for error in (None, RuntimeError("failed")):
            with self.subTest(error=error):
                self.seen.clear()
                for vmid in (130, 131):
                    self.killed_mark(vmid)
                registry = self.base / "registry" / "130"
                registry.mkdir(parents=True, exist_ok=True)
                journal = registry / "transaction.json"
                journal.write_text(json.dumps({"phase": "rolling-back", "plan": {
                    "primary_vmid": 130, "members": [{"vmid": 130}, {"vmid": 131}]}}))
                adapter = type("Adapter", (), {"recovered_members": lambda self: {}, "records": {},
                                               "release_stale_locks": lambda self, state: None})()
                records = {130: {"pending_stack_transaction": str(journal)}, 131: {"stack_member": {"primary_vmid": 130}}}
                with patch.object(native.native_reads, "session", return_value=contextlib.nullcontext()), \
                        patch.object(native.instances, "locked", return_value=contextlib.nullcontext()), \
                        patch.object(native.instances, "read", side_effect=lambda root, vmid: records[vmid]), \
                        patch.object(native.instances, "location", return_value=registry / "oci-compose.json"), \
                        patch.object(native.member_tx, "open_log"), \
                        patch.object(native, "NativeAdapter", return_value=adapter), \
                        patch.object(native, "msg_info"), patch.object(native, "msg_ok"), \
                        patch.object(native.stack_tx, "execute", side_effect=self.watch(130, 131, error=error)):
                    if error:
                        with self.assertRaises(RuntimeError):
                            native.run(130, recover=True)
                    else:
                        native.run(130, recover=True)
                self.assertEqual(self.seen, [[(os.getpid(), True), (os.getpid(), True)]])
                for vmid in (130, 131):
                    self.assertIsNotNone(self.mark(vmid)["ended"])
                    self.assertFalse(notice.active(vmid))


if __name__ == "__main__":
    unittest.main()
