"""Removing an OCI application removes the cluster copy of its App tab
registration with the registration itself. The Monitor removes that copy when
it sees the container destroyed, but not within a short while after an OCI
operation, which recreates its own container: an application removed right
after an update kept it. The sweep removes such a copy once its VMID is free
and no registration on this node could still be its own."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_operation_notice as operation_notice  # noqa: E402
import oci_remove  # noqa: E402
import oci_runtime_settings as runtime_settings  # noqa: E402
import host_isolation  # noqa: E402

NODE = "pve1"
WATCH = "0123456789abcdef0123456789abcdef"
OCI_APP = {"id": "a1", "name": "Hermes", "installed_via": "oci_image", "update_method": "none"}
OWN_APP = {"id": "b2", "name": "Manual", "installed_via": "manual", "update_method": "none"}


class AppCopyTests(unittest.TestCase):
    def setUp(self):
        host_isolation.isolate(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.registry = self.base / "instances"
        self.apps = self.base / "etc-apps"
        self.priv = self.base / "priv-proxmenux"
        self.copies = self.priv / "apps"
        self.nodes = self.base / "nodes"
        for path in (self.registry, self.apps, self.priv / "oci", self.copies, self.nodes / NODE,
                     self.base / "local", self.base / "cluster", self.base / "snippets", self.base / "logs",
                     self.base / "rules", self.base / "contracts"):
            path.mkdir(parents=True)
        self.guests = {}
        patches = [
            patch.object(oci_remove, "CLUSTER_NODES", self.nodes),
            patch.object(oci_remove, "SNIPPETS", self.base / "snippets"),
            patch.object(oci_remove, "MONITOR_APPS", self.apps),
            patch.object(oci_remove, "CLUSTER_RECORDS", self.priv / "oci"),
            patch.object(oci_remove, "STACK_CONTRACTS", self.base / "contracts"),
            patch.object(oci_remove, "SYS_NET", self.base / "net"),
            patch.object(oci_remove, "this_node", return_value=NODE),
            patch.object(oci_remove.public_routes, "DIRECTORY", self.base / "public-routes"),
            patch.object(oci_remove.oci_console, "LOG_DIR", self.base / "logs"),
            patch.object(oci_remove.usb_passthrough, "RULES", self.base / "rules"),
            patch.object(runtime_settings, "include_path", lambda vmid: self.base / "cluster" / f"{vmid}.sysctls"),
            patch.object(runtime_settings, "legacy_include_path", lambda vmid: self.base / "local" / f"{vmid}.s"),
            patch.object(runtime_settings, "seccomp_path", lambda vmid: self.base / "local" / f"{vmid}.seccomp"),
            patch.object(oci_remove.instances, "cluster_guests", side_effect=lambda: self.guests),
            patch.object(oci_remove.instances, "guest_exists", side_effect=lambda vmid: vmid in self.guests),
            patch.object(oci_remove, "guest_config", return_value=None),
            patch.object(oci_remove, "release_shared_host_files"),
            patch.object(oci_remove.subprocess, "run"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def registration(self, vmid=181, apps=(OCI_APP,), watch_id=WATCH):
        value = {"vmid": vmid, "apps": list(apps)}
        if watch_id:
            value["watch_id"] = watch_id
        (self.apps / f"{vmid}.json").write_text(json.dumps(value))

    def copy(self, vmid=181, apps=(OCI_APP,), watch_id=WATCH):
        path = self.copies / f"{vmid}.json"
        path.write_text(json.dumps({"kind": "proxmenux.app-watch", "schema_version": 1, "vmid": vmid,
                                    "watch_id": watch_id, "identity": {"machine_id": "f" * 32},
                                    "apps": list(apps), "dismissed_slugs": []}))
        return path

    def test_the_copies_live_beside_those_of_the_records(self):
        with patch.object(oci_remove, "CLUSTER_RECORDS", Path("/etc/pve/priv/proxmenux/oci")):
            self.assertEqual(oci_remove.app_copies(), Path("/etc/pve/priv/proxmenux/apps"))

    # A removal.

    def test_the_removal_takes_the_copy_of_the_registration_it_removes(self):
        self.registration(apps=(OCI_APP, OWN_APP))
        copy = self.copy(apps=(OCI_APP, OWN_APP))
        oci_remove.remove_host_state(181)
        self.assertFalse((self.apps / "181.json").exists())
        self.assertFalse(copy.exists())

    def test_the_copy_of_other_registrations_is_kept(self):
        self.registration()
        copy = self.copy(watch_id="f" * 32)
        oci_remove.remove_host_state(181)
        self.assertFalse((self.apps / "181.json").exists())
        self.assertTrue(copy.exists())

    def test_without_the_registration_only_a_copy_of_oci_applications_goes(self):
        copy = self.copy()
        oci_remove.remove_host_state(181)
        self.assertFalse(copy.exists())
        copy = self.copy(apps=(OCI_APP, OWN_APP))
        oci_remove.remove_host_state(181)
        self.assertTrue(copy.exists())
        copy = self.copy(apps=())
        oci_remove.remove_host_state(181)
        self.assertTrue(copy.exists())

    def test_what_every_node_reads_is_kept_when_another_node_may_own_it(self):
        self.registration()
        copy = self.copy()
        oci_remove.remove_host_state(181, shared=False)
        self.assertFalse((self.apps / "181.json").exists())
        self.assertTrue(copy.exists())

    def test_a_registration_the_removal_keeps_keeps_its_copy(self):
        self.registration()
        copy = self.copy()
        oci_remove.remove_host_state(181, apps=False)
        self.assertTrue((self.apps / "181.json").exists() and copy.exists())

    def test_a_link_or_an_unexpected_file_is_left_alone(self):
        target = self.base / "elsewhere.json"
        target.write_text(json.dumps({"kind": "proxmenux.app-watch", "watch_id": WATCH, "apps": [OCI_APP]}))
        (self.copies / "181.json").symlink_to(target)
        oci_remove.remove_host_state(181)
        self.assertTrue((self.copies / "181.json").is_symlink() and target.exists())
        (self.copies / "181.json").unlink()
        (self.copies / "181.json").write_text(json.dumps({"apps": [OCI_APP], "watch_id": WATCH}))
        oci_remove.remove_host_state(181)
        self.assertTrue((self.copies / "181.json").exists())

    def test_removing_an_updated_application_takes_its_copy(self):
        self.registration()
        copy = self.copy()
        # The update just ended: the Monitor still counts it as running and
        # leaves the copy of a container it does not see.
        marks = patch.object(operation_notice, "MARKERS", self.base / "operations")
        marks.start()
        self.addCleanup(marks.stop)
        operation_notice.begin([181])
        operation_notice.end([181])
        self.assertTrue(operation_notice.active(181, grace=180, instances=self.registry))
        record = {"schema_version": 1, "vmid": 181, "installation_id": "0f8e7d6c-5b4a-4321-9876-0123456789ab",
                  "status": "installed", "deployment": {}, "observed": {"config": ""}}
        config = b"arch: amd64\ndescription: proxmenux-instance=0f8e7d6c-5b4a-4321-9876-0123456789ab\n"
        plan = (181, record, [(181, record, config, "destroy")])
        with patch.object(oci_remove, "removal_plan", return_value=plan), \
                patch.object(oci_remove, "_high_availability", return_value=set()), \
                patch.object(oci_remove, "_destroy"), patch.object(oci_remove, "remove_owned_host_firewall", return_value=True), \
                patch.object(oci_remove.image_cache, "keep_for_reinstall"), \
                patch.object(oci_remove.image_cache, "prune", return_value=[]), \
                patch.object(oci_remove.compose_jobs, "forget_completed"), \
                patch.object(oci_remove.work_backup, "forget", return_value=True), \
                patch.object(oci_remove.public_routes, "remove"), \
                patch.object(oci_remove, "msg_info"), patch.object(oci_remove, "msg_ok"), patch.object(oci_remove, "msg_warn"):
            oci_remove.remove(self.registry, 181)
        self.assertFalse((self.apps / "181.json").exists() or copy.exists())

    # The sweep.

    def test_the_sweep_removes_a_copy_left_after_its_registration(self):
        copy = self.copy()
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [181])
        self.assertFalse(copy.exists())
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])

    def test_the_sweep_keeps_a_copy_whose_vmid_a_guest_holds(self):
        self.guests = {181: "lxc"}
        copy = self.copy()
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertTrue(copy.exists())

    def test_the_sweep_keeps_the_copy_of_an_operation_in_progress(self):
        directory = self.registry / "181"
        directory.mkdir()
        (directory / "oci-compose.json").write_text(json.dumps(
            {"schema_version": 1, "vmid": 181, "installation_id": "0f8e7d6c-5b4a-4321-9876-0123456789ab",
             "status": "updating", "pending_transaction": "/x/journal.json", "deployment": {}}))
        copy = self.copy()
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertTrue(copy.exists())

    def test_the_sweep_leaves_it_to_the_monitor_when_other_nodes_exist(self):
        (self.nodes / "pve2").mkdir()
        copy = self.copy()
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertTrue(copy.exists())

    def test_the_sweep_keeps_copies_of_other_registrations(self):
        copy = self.copy(apps=(OWN_APP,))
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertTrue(copy.exists())
        # One that a registration on this node still has.
        copy = self.copy(vmid=182)
        self.registration(vmid=182, apps=(OWN_APP,))
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertTrue(copy.exists() and (self.apps / "182.json").exists())


if __name__ == "__main__":
    unittest.main()
