"""A member of a stack that was stopped before the operation is treated as a
stopped single application: nothing is learned from it, after the operation it
only has to keep running, a warning says why, and it is stopped again
afterwards. A dependency keeps the check the native hook runs on it."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_stack_native as native  # noqa: E402

WEB = {"type": "http", "url": "https://10.77.20.30:9200/", "timeout_seconds": 300}
DATABASE = {"type": "tcp", "host": "10.77.20.32", "port": 5432, "timeout_seconds": 120}


def adapter(journal):
    services = [{"vmid": 4802, "name": "database", "healthcheck": DATABASE},
                {"vmid": 4800, "name": "web", "frontend": True, "healthcheck": WEB}]
    members = [{"vmid": s["vmid"], "installation_id": str(s["vmid"]), "deployment": {}} for s in services]
    members[1]["stack"] = {"deployment": {"services": services}}
    return native.NativeAdapter(Path("/nonexistent"), journal, {"primary_vmid": 4800, "members": members})


class StoppedMember(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = Path(folder.name) / "journal.json"

    def stack(self, running):
        self.journal.write_text(json.dumps({"running": running, "phase": "starting"}))
        return adapter(self.journal)

    def test_a_stopped_member_only_has_to_keep_running(self):
        stack = self.stack({"4800": False, "4802": False})
        self.assertEqual(stack.service_check(4800), native.member_tx.RUNNING_CHECK)

    def test_a_stopped_dependency_keeps_the_check_of_the_hook(self):
        stack = self.stack({"4800": False, "4802": False})
        self.assertEqual(stack.service_check(4802), DATABASE)
        warnings = []
        with patch.object(native.member_tx, "log"), patch.object(stack, "learn_check", return_value=None), \
                patch.object(native, "msg_warn", side_effect=warnings.append):
            stack.learn_healthchecks({"4800": True, "4802": False})
        self.assertEqual(warnings, [])

    def test_a_running_member_keeps_its_own_check(self):
        stack = self.stack({"4800": True, "4802": True})
        self.assertEqual(stack.service_check(4800), WEB)
        self.assertEqual(stack.service_check(4802), DATABASE)

    def test_without_a_journal_the_own_check_is_used(self):
        self.assertEqual(adapter(Path("/nonexistent/journal.json")).service_check(4800), WEB)

    def test_nothing_is_learned_from_a_stopped_member_and_a_warning_says_why(self):
        stack = self.stack({"4800": False, "4802": True})
        warnings = []
        with patch.object(native.member_tx, "probe_http", side_effect=AssertionError("asked")), \
                patch.object(native.member_tx, "log"), patch.object(native, "msg_info"), \
                patch.object(native, "msg_warn", side_effect=warnings.append):
            self.assertEqual(stack.learn_healthchecks({"4800": False, "4802": True}), {})
        self.assertEqual(len(warnings), 1)
        self.assertIn("web (CT 4800)", warnings[0])
        self.assertIn("only has to keep running", warnings[0])

    def test_a_stopped_member_is_stopped_again_afterwards(self):
        stack = self.stack({"4800": False, "4802": True})
        started, stopped, checked = [], [], []
        with patch.object(stack, "start", side_effect=started.append), \
                patch.object(stack, "stop", side_effect=stopped.append), \
                patch.object(stack, "healthcheck", side_effect=checked.append), \
                patch.object(stack, "restore_contracts"):
            self.journal.write_text(json.dumps({"running": {"4800": False, "4802": True}, "phase": "checking",
                                                "replacement_intent": True}))
            stack.restore_running_state({"4800": False, "4802": True}, [4802, 4800])
        self.assertEqual(started, [4802])
        self.assertEqual(stopped, [4800])


if __name__ == "__main__":
    unittest.main()
