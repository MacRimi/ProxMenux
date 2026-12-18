"""The ProxMenux mark in the Notes of an OCI container, as the Monitor sees
it: Notes saved from the Monitor keep it, a container whose Notes lost it is
reported as such and not as a plain LXC, and a clone or a backup restored
beside the original is a copy, never a restored application to recover."""
import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import oci_instance_info  # noqa: E402

ENGINE = SCRIPTS.parents[1] / "oci" / "remote"
INSTALLATION = "0f8fad5b-d9cb-469f-a165-70867728950e"
OTHER = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
MARK = f"<!-- proxmenux-instance={INSTALLATION} -->"


def functions(path, *names, **scope):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in nodes:
        node.decorator_list = []
    namespace = dict(scope)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


def config(rootfs="local:120/vm-120-disk-0.raw,size=8G", mark=None):
    lines = ["arch: amd64", "hostname: app"]
    if mark:
        lines.insert(0, f"#{mark.replace('<', '%3C').replace('>', '%3E')}")
    lines += ["ostype: debian", f"rootfs: {rootfs}"]
    return "\n".join(lines) + "\n"


class KeepMark(unittest.TestCase):
    def test_notes_saved_without_the_mark_get_it_back(self):
        self.assertEqual(oci_instance_info.keep_mark(f"My app\n{MARK}", "My notes"), f"My notes\n{MARK}")
        self.assertEqual(oci_instance_info.keep_mark(MARK, ""), MARK)

    def test_notes_that_keep_the_mark_are_saved_as_written(self):
        written = f"{MARK}\nMoved the mark to the top"
        self.assertEqual(oci_instance_info.keep_mark(f"text\n{MARK}", written), written)

    def test_another_mark_typed_in_its_place_is_not_taken(self):
        saved = oci_instance_info.keep_mark(f"text\n{MARK}", f"text\n<!-- proxmenux-instance={OTHER} -->")
        self.assertNotIn(OTHER, saved)
        self.assertEqual(saved, f"text\n{MARK}")

    def test_the_notes_of_a_copy_are_the_users_to_edit(self):
        self.assertEqual(oci_instance_info.keep_mark(f"Clone\n{MARK}", "Clone", copy=True), "Clone")

    def test_notes_of_any_other_guest_are_saved_as_written(self):
        self.assertEqual(oci_instance_info.keep_mark("plain", "new text"), "new text")
        self.assertEqual(oci_instance_info.keep_mark("", f"added {MARK}"), f"added {MARK}")


class Response:
    def __init__(self, body):
        self.body = body


class DescriptionRoute(unittest.TestCase):
    def call(self, previous, description, kind="lxc", readable=True, copy=False):
        calls = []

        def run(command, **_kwargs):
            calls.append(command)
            if command[1] == "get":
                payload = json.dumps({"description": previous}) if readable else ""
                return subprocess.CompletedProcess(command, 0 if readable else 2, payload, "")
            return subprocess.CompletedProcess(command, 0, "", "")

        request = mock.Mock()
        request.get_json.return_value = {"description": description}
        scope = dict(jsonify=Response, request=request, json=json,
                     subprocess=mock.Mock(run=run), _vm_cache_invalidate=lambda *a: None,
                     _vm_details_cache={}, _vm_mounts_cache={}, _invalidate_vm_list_search_notes=lambda: None,
                     get_cached_pvesh_cluster_resources_vm=lambda: [{"vmid": 120, "type": kind, "node": "pve", "name": "app"}])
        route = functions(SCRIPTS / "flask_server.py", "api_vm_config_update", **scope)["api_vm_config_update"]
        with mock.patch.object(oci_instance_info, "notes_of_copy", return_value=copy):
            return route(120), calls

    def test_the_mark_of_an_oci_container_survives_a_notes_edit(self):
        response, calls = self.call(f"Old\n{MARK}", "New notes")
        written = calls[-1][calls[-1].index("-description") + 1]
        self.assertEqual(written, f"New notes\n{MARK}")
        self.assertEqual(response.body["description"], written)

    def test_a_copy_can_have_the_mark_taken_out_of_its_notes(self):
        response, calls = self.call(f"Clone\n{MARK}", "Clone", copy=True)
        self.assertEqual(calls[-1][calls[-1].index("-description") + 1], "Clone")

    def test_unread_notes_of_a_container_are_not_overwritten(self):
        result, calls = self.call(MARK, "New notes", readable=False)
        response, status = result
        self.assertEqual(status, 502)
        self.assertFalse(any(command[1] == "set" for command in calls))

    def test_a_virtual_machine_is_saved_as_written(self):
        response, calls = self.call("", "VM notes", kind="qemu")
        self.assertEqual([command[1] for command in calls], ["set"])
        self.assertEqual(calls[0][calls[0].index("-description") + 1], "VM notes")


class Registry(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "instances"
        self.root.mkdir()
        self.conf = Path(temp.name) / "lxc"
        self.conf.mkdir()
        for item in (mock.patch.object(oci_instance_info, "ROOT", str(self.root)),
                     mock.patch.object(oci_instance_info, "_conf_dir", return_value=self.conf),
                     mock.patch.object(oci_instance_info, "ENGINE_REMOTE", str(ENGINE)),
                     mock.patch.object(oci_instance_info.oci_console_logs, "configured_log", return_value=None)):
            item.start()
            self.addCleanup(item.stop)

    def record(self, vmid, installation=INSTALLATION, observed=None, **fields):
        directory = self.root / str(vmid)
        directory.mkdir()
        observed = observed or config(f"local:{vmid}/vm-{vmid}-disk-0.raw,size=8G").replace(
            "arch: amd64\n", f"arch: amd64\ndescription: %3C!-- proxmenux-instance={installation} --%3E\n")
        (directory / "oci-compose.json").write_text(json.dumps({
            "schema_version": 1, "vmid": vmid, "installation_id": installation, "status": "installed",
            "deployment": {}, "observed": {"config": observed}, **fields}))

    def guest(self, vmid, text):
        (self.conf / f"{vmid}.conf").write_text(text)


class InstanceInfo(Registry):
    def engine_pending(self):
        """What the engine's recovery of restored applications offers."""
        if str(ENGINE) not in sys.path:
            sys.path.insert(0, str(ENGINE))
        import oci_restore_recovery as recovery
        guests = {int(path.stem): path.read_text() for path in self.conf.glob("*.conf")}
        with mock.patch.object(recovery, "local_guests", return_value=guests):
            return [row["vmid"] for row in recovery.pending(self.root)]

    def test_a_clone_beside_its_original_is_a_copy_and_not_restored(self):
        self.record(120)
        self.guest(120, config("local:120/vm-120-disk-0.raw,size=8G", MARK))
        self.guest(121, config("local:121/vm-121-disk-0.raw,size=8G", MARK))
        result = oci_instance_info.info(121)
        self.assertEqual(result["copy_of"], 120)
        self.assertFalse(result["restored"])
        self.assertFalse(result["oci_instance"])
        self.assertEqual(self.engine_pending(), [])

    def test_only_the_notes_of_a_copy_can_lose_the_mark(self):
        self.record(120)
        self.guest(120, config("local:120/vm-120-disk-0.raw,size=8G", MARK))
        self.guest(121, config("local:121/vm-121-disk-0.raw,size=8G", MARK))
        self.assertTrue(oci_instance_info.notes_of_copy(121, f"Clone\n{MARK}"))
        self.assertFalse(oci_instance_info.notes_of_copy(120, f"App\n{MARK}"))
        self.assertFalse(oci_instance_info.notes_of_copy(121, "Clone"))
        # Without the original on this node the mark is kept.
        self.guest(120, config("local:120/vm-120-disk-0.raw,size=8G"))
        self.assertFalse(oci_instance_info.notes_of_copy(121, f"Clone\n{MARK}"))

    def test_a_guest_of_another_node_keeps_the_mark(self):
        self.record(120)
        self.guest(120, config("local:120/vm-120-disk-0.raw,size=8G", MARK))
        # Restored on another node, which may have registered it.
        self.assertFalse(oci_instance_info.notes_of_copy(121, f"Restored\n{MARK}"))

    def test_a_restore_with_no_original_on_this_node_is_still_restored(self):
        self.record(120)
        self.guest(120, config("local:120/vm-120-disk-0.raw,size=8G"))
        self.guest(121, config("local:121/vm-121-disk-0.raw,size=8G", MARK))
        result = oci_instance_info.info(121)
        self.assertNotIn("copy_of", result)
        self.assertTrue(result["restored"])
        self.assertEqual(self.engine_pending(), [121])

    def test_notes_edited_away_from_the_same_container_report_a_confirmed_missing_mark(self):
        self.record(120)
        self.guest(120, config("local:120/vm-120-disk-0.raw,size=8G"))
        result = oci_instance_info.info(120)
        self.assertFalse(result["oci_instance"])
        self.assertTrue(result["mark_missing"])
        self.assertTrue(result["mark_confirmed"])
        self.assertFalse(result["mark_other_guest"])
        self.assertEqual(result["installation_id"], INSTALLATION)

    def test_another_container_without_the_mark_is_not_confirmed(self):
        self.record(120)
        self.guest(120, config("local:120/vm-120-disk-9.raw,size=8G"))
        result = oci_instance_info.info(120)
        self.assertTrue(result["mark_missing"])
        self.assertFalse(result["mark_confirmed"])
        self.assertTrue(result["mark_other_guest"])

    def test_an_operation_under_way_is_not_a_missing_mark(self):
        self.record(120, status="installing")
        self.guest(120, config("local:120/vm-120-disk-0.raw,size=8G"))
        self.assertNotIn("mark_missing", oci_instance_info.info(120))


class RestoreMark(Registry):
    """The mark goes back only to the container the live configuration
    confirms as the application's, with the Notes it has now."""

    def restore(self, live):
        engine = oci_instance_info._engine()
        restored = []
        with mock.patch.object(engine, "command", return_value=live.encode()) as command, \
                mock.patch.object(engine, "restore_mark",
                                  side_effect=lambda *args: restored.append(args)):
            result = oci_instance_info.restore_mark(120)
        return result, restored, command

    def test_the_confirmed_container_gets_the_mark_of_its_own_installation(self):
        self.record(120)
        live = config("local:120/vm-120-disk-0.raw,size=8G").replace(
            "arch: amd64\n", "arch: amd64\ndescription: Edited in Proxmox\n")
        result, restored, _ = self.restore(live)
        self.assertTrue(result)
        self.assertEqual(restored, [(120, INSTALLATION, live.encode())])

    def test_another_container_at_the_vmid_is_not_written(self):
        self.record(120)
        result, restored, _ = self.restore(config("local:120/vm-120-disk-9.raw,size=8G"))
        self.assertFalse(result)
        self.assertEqual(restored, [])

    def test_a_container_that_carries_a_mark_is_not_written(self):
        self.record(120)
        live = config("local:120/vm-120-disk-0.raw,size=8G").replace(
            "arch: amd64\n", f"arch: amd64\ndescription: %3C!-- proxmenux-instance={OTHER} --%3E\n")
        result, restored, _ = self.restore(live)
        self.assertFalse(result)
        self.assertEqual(restored, [])

    def test_an_operation_under_way_or_no_record_writes_nothing(self):
        result, restored, command = self.restore(config("local:120/vm-120-disk-0.raw,size=8G"))
        self.assertFalse(result)
        command.assert_not_called()
        self.record(120, pending_transaction={"id": "x"})
        result, restored, _ = self.restore(config("local:120/vm-120-disk-0.raw,size=8G"))
        self.assertFalse(result)
        self.assertEqual(restored, [])


class RestoreMarkRoute(unittest.TestCase):
    def call(self, outcome):
        invalidated = []
        scope = dict(jsonify=Response, _vm_cache_invalidate=lambda *a: invalidated.append(a[0]),
                     _vm_details_cache={}, _vm_mounts_cache={}, _invalidate_vm_list_search_notes=lambda: None)
        route = functions(SCRIPTS / "flask_server.py", "api_lxc_oci_restore_mark", **scope)["api_lxc_oci_restore_mark"]
        with mock.patch.object(oci_instance_info, "restore_mark", **outcome):
            return route(120), invalidated

    def test_a_restored_mark_refreshes_the_notes(self):
        response, invalidated = self.call({"return_value": True})
        self.assertTrue(response.body["ok"])
        self.assertEqual(invalidated, [120])

    def test_an_unconfirmed_or_busy_container_is_refused(self):
        for outcome in ({"return_value": False}, {"side_effect": BlockingIOError()}):
            (response, status), invalidated = self.call(outcome)
            self.assertEqual(status, 409)
            self.assertEqual(invalidated, [])


if __name__ == "__main__":
    unittest.main()
