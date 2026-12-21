"""A record whose container cannot be confirmed as its own can be forgotten
from the menu: only the record is retired, and the container is never
touched. A container that only lacks the mark can also be removed."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "remote"))

from proxmenux_oci import management  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_remove  # noqa: E402

OWNER = "0f8e7d6c-5b4a-4321-9876-0123456789ab"
OTHER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


class FakeUI:
    def __init__(self, answer=True, unattended=False, choice="forget"):
        self.answer, self.unattended, self.choice = answer, unattended, choice
        self.confirms, self.messages, self.choices = [], [], []

    def choose(self, text, options, default=None, title=None):
        self.choices.append((text, [tag for tag, _ in options]))
        return self.choice

    def confirm(self, text, default=False):
        self.confirms.append((text, default))
        return self.answer

    def message(self, text, title=None):
        self.messages.append(text)


class ForgetRecordTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.live = f"hostname: debian\ndescription: notes\n".encode()
        self.commands = []

        def command(*args):
            self.commands.append(args)
            return self.live

        for item in (patch.object(instances, "ROOT", self.root),
                     patch.object(instances, "command", side_effect=command),
                     patch.object(management, "carry_records", side_effect=lambda *_, vmids=None, **__: dict.fromkeys(vmids or (), 'current')),
                     patch.object(management, "_selected_configuration", side_effect=lambda vmid: self.live)):
            item.start()
            self.addCleanup(item.stop)

    def record(self, **extra):
        (self.root / "150").mkdir(exist_ok=True)
        value = {"schema_version": 1, "vmid": 150, "installation_id": OWNER, "status": "installed",
                 "deployment": {}, "template": {}}
        value.update(extra)
        (self.root / "150" / "oci-compose.json").write_text(json.dumps(value))

    def retired(self):
        return (self.root / "150" / f"retired-{OWNER}.json").exists()

    def manage(self, ui, action=None, runner=None):
        row = {"vmid": 150, "pending": False, "stack_pending": False}
        return management.manage_instance(ROOT, ui, row, action=action, runner=runner)

    def test_a_container_of_a_stack_is_not_offered(self):
        # The other records of the stack still name it: only the removal of
        # the application is offered.
        for extra in ({"stack": {"members": [{"vmid": 151}]}}, {"stack_member": {"primary_vmid": 149}},
                      {"native_stack_intent": {"template": {}}}):
            with self.subTest(extra=list(extra)):
                self.record(**extra)
                ui = FakeUI(choice=None)
                self.assertIs(self.manage(ui), management.CANCELLED)
                self.assertEqual(ui.choices[0][1], ["remove"])
                self.assertEqual(ui.confirms, [])
                self.assertFalse(self.retired())
        self.live = f"hostname: other\ndescription: proxmenux-instance={OTHER}\n".encode()
        ui = FakeUI()
        self.assertFalse(self.manage(ui))
        self.assertEqual((ui.choices, ui.confirms, len(ui.messages)), ([], [], 1))

    def test_the_record_is_forgotten_after_asking(self):
        self.record()
        ui = FakeUI()
        with patch.object(oci_remove, "retire_replaced") as replaced:
            self.assertTrue(self.manage(ui))
        replaced.assert_not_called()
        self.assertTrue(self.retired())
        self.assertFalse((self.root / "150" / "oci-compose.json").exists())
        self.assertEqual(ui.choices[0][1], ["remove", "forget"])
        # Nothing tells whether it is still the application: the mark is
        # suggested only for that case.
        self.assertIn("If it is still the application and only its Notes were edited", ui.choices[0][0])
        self.assertIn(f"proxmenux-instance={OWNER}", ui.choices[0][0])
        text, default = ui.confirms[0]
        self.assertFalse(default)
        self.assertIn(f"proxmenux-instance={OWNER}", text)
        # Nothing but reading the container's configuration.
        self.assertTrue(all(args[:2] == ("pct", "config") for args in self.commands))

    def test_declining_keeps_the_record(self):
        self.record()
        self.assertIs(self.manage(FakeUI(answer=False)), management.CANCELLED)
        self.assertFalse(self.retired())

    def test_remove_goes_to_the_removal_and_other_actions_are_refused(self):
        # The removal decides from the configuration whether it is the
        # application's, and asks the user when that changed.
        self.record()
        for action, choice in (("remove", None), (None, "remove")):
            with self.subTest(action=action), patch.object(management, "_remove", return_value=True) as remove:
                ui = FakeUI(choice=choice)
                self.assertTrue(self.manage(ui, action=action))
                remove.assert_called_once_with(ROOT, ui, 150)
                self.assertEqual(ui.confirms, [])
                self.assertEqual(len(ui.choices), 0 if action else 1)
        for kwargs in ({"action": "update"}, {"action": "modify"}, {"runner": lambda *a: True}):
            with self.subTest(**{key: str(value) for key, value in kwargs.items()}):
                ui = FakeUI()
                self.assertFalse(self.manage(ui, **kwargs))
                self.assertEqual(ui.confirms, [])
        ui = FakeUI(unattended=True)
        self.assertFalse(self.manage(ui))
        self.assertEqual(ui.confirms, [])
        self.assertFalse(self.retired())

    def test_an_operation_under_way_or_the_mark_back_keeps_the_record(self):
        for extra in ({"pending_transaction": "/x"}, {"status": "recovering"}, {"status": "installing"}):
            with self.subTest(extra=extra):
                self.record(**extra)
                self.assertEqual(management.forget_record(ROOT, 150), "busy")
                self.assertFalse(self.retired())
        self.record()
        self.live = f"hostname: app\ndescription: proxmenux-instance={OWNER}\n".encode()
        self.assertEqual(management.forget_record(ROOT, 150), "marked")
        self.assertFalse(self.retired())

    def test_a_container_carrying_another_installation_is_forgotten_with_its_host_resources(self):
        self.record()
        self.live = f"hostname: other\ndescription: proxmenux-instance={OTHER}\n".encode()
        with patch.object(oci_remove, "retire_replaced", return_value=True) as replaced:
            ui = FakeUI()
            self.assertTrue(self.manage(ui))
        replaced.assert_called_once_with(self.root, 150)
        text, _ = ui.confirms[0]
        self.assertIn("host firewall rule", text)
        self.assertNotIn("proxmenux-instance=", text)
        with patch.object(oci_remove, "retire_replaced", return_value=False):
            self.assertEqual(management.forget_record(ROOT, 150), "unreleased")

    def test_an_unmarked_container_that_is_provably_another_is_forgotten_with_its_host_resources(self):
        observed = f"hostname: app\nrootfs: local-lvm:vm-150-disk-0\ndescription: proxmenux-instance={OWNER}\n"
        self.live = b"hostname: app\nrootfs: local-lvm:vm-151-disk-0\ndescription: notes\n"
        self.record(observed={"config": observed})
        with patch.object(oci_remove, "retire_replaced", return_value=True) as replaced:
            ui = FakeUI()
            self.assertTrue(self.manage(ui))
        replaced.assert_called_once_with(self.root, 150)
        text, _ = ui.confirms[0]
        self.assertIn("disks, mount points, network or image differ", text)
        self.assertIn("host firewall rule", text)
        self.assertNotIn("proxmenux-instance=", text)
        # The same container with its Notes and name edited is the application:
        # its mark goes back and every operation is offered.
        self.record(observed={"config": observed})
        self.live = b"hostname: renamed\nrootfs: local-lvm:vm-150-disk-0\ndescription: notes\n"
        with patch.object(instances, "restore_mark") as restore:
            ui = FakeUI(choice=None)
            self.assertFalse(self.manage(ui))
        restore.assert_called_once_with(150, OWNER, self.live)
        self.assertEqual(ui.choices[0][1], ["update", "modify", "protection", "watchdog", "remove"])
        self.assertFalse(self.retired())
        # When its mark cannot be put back, it can still be forgotten alone.
        with patch.object(instances, "restore_mark", side_effect=OSError("pct")), \
                patch.object(oci_remove, "retire_replaced") as replaced:
            ui = FakeUI()
            self.assertTrue(self.manage(ui))
        replaced.assert_not_called()
        self.assertIn(f"proxmenux-instance={OWNER}", ui.choices[0][0])
        self.assertIn(f"proxmenux-instance={OWNER}", ui.confirms[0][0])
        self.assertTrue(self.retired())

    def test_a_configuration_that_cannot_be_read_keeps_the_record(self):
        self.record()
        with patch.object(instances, "command", side_effect=RuntimeError("pct failed")):
            self.assertEqual(management.forget_record(ROOT, 150), "unreadable")
            ui = FakeUI()
            self.assertFalse(management._offer_forget(ROOT, ui, 150))
        self.assertFalse(self.retired())
        self.assertIn("could not be read on this node", ui.messages[0])


if __name__ == "__main__":
    unittest.main()
