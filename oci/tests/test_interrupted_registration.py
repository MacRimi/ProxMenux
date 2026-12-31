"""A stack whose installation ended before its records were saved keeps
running, and its registration can be finished later: without the downloaded
images, without touching a container, and with what was changed in Proxmox
since then still seen as a change made in Proxmox."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

import oci_instances as instances  # noqa: E402
from proxmenux_oci import management  # noqa: E402

MAIN, CHILD = 160, 161
IDS = {MAIN: "11111111-1111-4111-8111-111111111111", CHILD: "22222222-2222-4222-8222-222222222222"}
FOREIGN = "33333333-3333-4333-8333-333333333333"
DIGEST = "sha256:" + "a" * 64
IMAGE = {"manifest_digest": "sha256:" + "b" * 64, "architecture": "amd64"}


def config(vmid, memory=512, extra="", identity=None):
    return (f"arch: amd64\ndescription: <!-- proxmenux-instance={identity or IDS[vmid]} -->\nhostname: app-{vmid}\n"
            f"memory: {memory}\nrootfs: local-lvm:vm-{vmid}-disk-0,size=8G\n{extra}").encode()


class InterruptedRegistration(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "instances"
        self.live = {vmid: config(vmid) for vmid in IDS}
        self.commands = []
        self.process_start_times = {}
        for vmid in IDS:
            instances.write(instances.location(self.root, vmid), {
                "schema_version": 1, "vmid": vmid, "installation_id": IDS[vmid], "status": "assembling",
                "template": {"id": f"image-{vmid}"}, "deployment": {"vmid": vmid, "stack_managed": True},
                "observed": {"config": self.live[vmid].decode(), "image": IMAGE,
                             "archive_path": f"/absent/{vmid}.tar", "resolved_registry_digest": DIGEST}})
        for stub in (patch("oci_operation_notice._start_time", side_effect=self.process_start_times.get),
                     patch.object(instances, "command", side_effect=self.command),
                     patch.object(instances, "ROOT", self.root),
                     patch.object(instances, "capture_sources", return_value=None),
                     patch.object(instances, "capture_gpu_devices", return_value=None),
                     patch.object(management, "carry_records", return_value={})):
            stub.start()
            self.addCleanup(stub.stop)

    def command(self, *args):
        self.commands.append(args)
        if args[:2] == ("pct", "config"):
            return self.live[int(args[2])]
        if args[:3] == ("pvesh", "get", "/cluster/resources"):
            return json.dumps([{"type": "lxc", "vmid": vmid, "node": "pve"} for vmid in self.live]).encode()
        if args[:2] == ("pvesh", "get") and args[2].endswith("/config"):
            return b"{}"
        raise AssertionError(args)

    def save_assembly(self, native=False, configs=True, *, installer_running=False):
        services = [{"name": f"s{vmid}", "vmid": vmid,
                     "deployment": {"vmid": vmid, **({"native_config": self.live[vmid].decode()} if native else {})}}
                    for vmid in IDS]
        self.process_start_times[os.getpid()] = 12345
        instances.save_assembly(self.root, MAIN, {"id": "image-stack"}, {"hostname": "app"}, services)
        if not installer_running:
            self.process_start_times.clear()
        path = self.journal
        if not configs:
            value = json.loads(path.read_text())
            del value["configs"]
            path.write_text(json.dumps(value))

    @property
    def journal(self):
        return self.root / str(MAIN) / "stack-assembly.json"

    def test_it_is_finished_without_the_images_and_without_touching_a_container(self):
        self.save_assembly()
        self.commands.clear()
        self.assertEqual(sorted(management.finish_registrations(ROOT)), [MAIN, CHILD])
        self.assertFalse(self.journal.exists())
        for vmid in IDS:
            record = instances.read(self.root, vmid)
            self.assertEqual(record["status"], "installed")
            self.assertEqual(record["stack_member"]["primary_vmid"], MAIN)
            self.assertEqual(record["observed"]["image"], IMAGE)
        self.assertEqual([m["vmid"] for m in instances.read(self.root, MAIN)["stack"]["members"]], [MAIN, CHILD])
        self.assertLessEqual({c[:2] for c in self.commands}, {("pct", "config"), ("pvesh", "get")})
        self.assertEqual(management.finish_registrations(ROOT), [])

    def test_a_setting_changed_in_proxmox_since_then_is_not_taken_as_installed(self):
        for options in ({}, {"native": True, "configs": False}):
            with self.subTest(**options):
                self.setUp()
                self.save_assembly(**options)
                self.live[MAIN] = config(MAIN, memory=4096, extra="mp0: /srv/photos,mp=/photos\n")
                management.finish_registrations(ROOT)
                record = instances.read(self.root, MAIN)
                self.assertEqual(instances.changed_settings(record, self.live[MAIN]), ["memory", "mp0"])
                self.assertEqual(instances.changed_settings(instances.read(self.root, CHILD), self.live[CHILD]), [])

    def test_an_older_journal_without_configurations_keeps_the_changes_too(self):
        self.save_assembly(configs=False)
        # The address leg is of the installer; the rest came later in Proxmox.
        self.live[MAIN] = config(MAIN, memory=4096, extra="net1: name=lan0,bridge=vmbr0\nmp0: /srv/photos,mp=/photos\n")
        management.finish_registrations(ROOT)
        self.assertEqual(instances.changed_settings(instances.read(self.root, MAIN), self.live[MAIN]), ["memory", "mp0"])

    def test_a_journal_left_after_the_last_record_is_only_removed(self):
        self.save_assembly()
        journal = self.journal.read_text()
        management.finish_registrations(ROOT)
        record = instances.read(self.root, MAIN)
        record["deployment"]["updates_blocked"] = True
        record["status"] = "updating"
        instances.write(instances.location(self.root, MAIN), record)
        self.journal.write_text(journal)
        management.finish_registrations(ROOT)
        self.assertFalse(self.journal.exists())
        self.assertEqual(instances.read(self.root, MAIN), record)

    def test_one_its_installer_is_still_saving_is_not_interrupted(self):
        self.save_assembly(installer_running=True)
        self.assertIsNone(instances.interrupted_assembly(self.root, CHILD))
        self.process_start_times.clear()
        self.assertEqual(instances.interrupted_assembly(self.root, CHILD), MAIN)

    def test_one_finished_while_waiting_for_the_registry_is_done(self):
        self.save_assembly()
        with patch.object(instances, "interrupted_assembly", side_effect=[MAIN, None]), \
                patch.object(instances, "resume_assembly") as resume:
            self.assertIs(management._finish_registration(ROOT, Mock(), CHILD), True)
        resume.assert_not_called()

    def test_an_image_of_another_archive_is_never_reused(self):
        record = instances.read(self.root, MAIN)
        self.assertEqual(instances._saved_image(record, f"/absent/{MAIN}.tar", DIGEST), IMAGE)
        self.assertIsNone(instances._saved_image(record, "/absent/other.tar", DIGEST))
        self.assertIsNone(instances._saved_image(record, f"/absent/{MAIN}.tar", "sha256:" + "c" * 64))

    def test_a_replaced_container_keeps_the_registration_pending(self):
        self.save_assembly()
        self.live[CHILD] = config(CHILD, identity=FOREIGN)
        self.assertEqual(management.finish_registrations(ROOT), [])
        self.assertTrue(self.journal.exists())
        self.assertEqual(instances.read(self.root, MAIN)["status"], "assembling")
        ui = Mock(unattended=False)
        self.assertIs(management._finish_registration(ROOT, ui, CHILD), False)
        self.assertIn("could not be finished", ui.message.call_args.args[0])

    def test_the_action_of_the_monitor_finishes_it_from_any_member(self):
        self.save_assembly()
        self.assertEqual(instances.interrupted_assembly(self.root, CHILD), MAIN)
        ui = Mock(unattended=False)
        with patch("proxmenux_oci.ui.interactive_ui", return_value=ui), \
                patch.object(management.os, "geteuid", return_value=0), \
                patch.object(instances, "private_directory"), \
                patch.object(management.shutil, "which", return_value="/usr/sbin/pct"), \
                patch.object(management, "recover_automatically"):
            self.assertEqual(management.direct_management(ROOT, CHILD, "check"), management.EXIT_DONE)
        self.assertEqual(instances.read(self.root, MAIN)["status"], "installed")
        self.assertIsNone(instances.interrupted_assembly(self.root, CHILD))
        self.assertIsNone(management._finish_registration(ROOT, ui, CHILD))


if __name__ == "__main__":
    unittest.main()
