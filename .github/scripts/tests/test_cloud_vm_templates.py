"""Templates with cloud-init in the engine of cloud virtual machines: which
templates and prepared Windows machines it lists, how a clone is checked and
configured, and how a prepared Windows machine becomes a template."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "vm"))

import cloud_vm  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEz0aGVyZS1pcy1uby1zZWNyZXQtaGVyZQ test@lab"
LINUX = {"name": "tpl-debian-13", "ostype": "l26", "ciuser": "debian", "cores": 2, "memory": "2048",
         "scsi0": "local-lvm:base-9000-disk-0,discard=on,iothread=1,size=3G",
         "ide2": "local-lvm:vm-9000-cloudinit,media=cdrom", "boot": "order=scsi0",
         "net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0", "template": 1, "digest": "1" * 40}
WINDOWS = {"name": "tpl-win2022", "ostype": "win11", "ciuser": "Admin", "cores": 4, "memory": "8192",
           "sata0": "local-lvm:base-9001-disk-1,size=64G", "ide2": "local-lvm:vm-9001-cloudinit,media=cdrom",
           "efidisk0": "local-lvm:base-9001-disk-0,size=4M", "boot": "order=sata0",
           "net0": "virtio=BC:24:11:00:00:02,bridge=vmbr0,tag=20", "template": 1, "digest": "2" * 40}
PREPARED = {"name": "win2022", "ostype": "win11", "ciuser": "Admin", "tags": "proxmenux;windows;cloudbase-init",
            "sata0": "local-lvm:vm-130-disk-1,size=64G", "efidisk0": "local-lvm:vm-130-disk-0,size=4M",
            "ide2": "local:iso/SERVER_EVAL.iso,media=cdrom", "ide3": "local:iso/virtio-win.iso,media=cdrom",
            "ide0": "local:iso/proxmenux-windows-template-130.iso,media=cdrom", "boot": "order=sata0;ide2",
            "net0": "virtio=BC:24:11:00:00:03,bridge=vmbr0", "digest": "3" * 40}


def clone_spec(**changes):
    value = {"node": "pve", "vmid": 140, "template": 9000, "name": "web-1", "cores": 2, "memory_mib": 2048,
             "disk_gib": 20, "storage": "local-lvm", "bridge": "vmbr0", "vlan": None, "network": {"mode": "dhcp"},
             "user": "debian", "access": "ssh_key", "ssh_keys": [KEY], "start": True, "onboot": False}
    value.update(changes)
    return value


class FakePVE:
    def __init__(self, prepared_status="stopped"):
        self.calls = []
        self.configs = {9000: dict(LINUX), 9001: dict(WINDOWS), 130: dict(PREPARED)}
        self.status = {130: prepared_status}

    def read(self, path, **params):
        if path == "/cluster/status":
            return [{"type": "node", "name": "pve", "local": 1}]
        if path == "/nodes/pve/storage":
            return [{"storage": "local", "type": "dir", "content": "iso,import,snippets", "active": 1, "enabled": 1,
                     "avail": 10 ** 12},
                    {"storage": "local-lvm", "type": "lvmthin", "content": "images,rootdir", "active": 1, "enabled": 1,
                     "avail": 10 ** 12}]
        if path == "/nodes/pve/network":
            return [{"type": "bridge", "iface": "vmbr0", "active": 1, "bridge_vlan_aware": 1}]
        if path == "/cluster/resources":
            return [{"vmid": vmid, "type": "qemu", "node": "pve", "template": config.get("template", 0),
                     "tags": config.get("tags", ""), "name": config["name"], "status": self.status.get(vmid, "stopped")}
                    for vmid, config in self.configs.items()]
        if path.startswith("/nodes/pve/qemu/") and path.endswith("/config"):
            return dict(self.configs[int(path.split("/")[4])])
        if path.endswith("/status"):
            return {"upid": path.split("/tasks/")[1][:-len("/status")], "status": "stopped", "exitstatus": "OK"}
        raise AssertionError(path)

    def dispatch(self, action, node, params):
        self.calls.append((action, params))
        kinds = {"clone": "qmclone", "start": "qmstart", "template_prepared": "qmtemplate"}
        if action == "clone":
            self.configs[params["vmid"]] = {**self.configs[params["template"]], "name": params["name"],
                                            "template": 0}
        if action in kinds:
            return f"UPID:pve:0000ABCD:0001ABCD:6000ABCD:{kinds[action]}:{params.get('vmid', '')}:root@pam:"
        return 1


class Templates(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "state").mkdir(mode=0o700)
        self.store = cloud_vm.Operations(self.folder / "state")
        for item in (patch.object(cloud_vm, "RUNTIME", self.folder / "run"),
                     patch.object(cloud_vm, "hashed_password", return_value="$6$salt$" + "x" * 86),
                     patch.object(cloud_vm.time, "sleep")):
            item.start()
            self.addCleanup(item.stop)

    def run_action(self, api, action, kind_spec, request_id="b" * 32, **extra):
        checked = cloud_vm.execute({"schema_version": 1, "action": action + "_plan", "spec": kind_spec}, api, self.store)
        return checked, cloud_vm.execute({
            "schema_version": 1, "action": action, "request_id": request_id, "plan": checked["plan"],
            "plan_hash": checked["plan_hash"], "accepted_warnings": checked["plan"]["warnings"], "confirmed": True,
            **extra}, api, self.store)

    def test_templates_with_cloud_init_and_prepared_machines_are_listed(self):
        api = FakePVE()
        found = cloud_vm.templates(api, "pve")
        self.assertEqual([(t["vmid"], t["os"], t["user"], t["disk"], t["disk_gib"]) for t in found],
                         [(9000, "linux", "debian", "scsi0", 3), (9001, "windows", "Admin", "sata0", 64)])
        self.assertEqual(found[1]["vlan"], 20)
        self.assertEqual(cloud_vm.prepared(api, "pve"), [{"vmid": 130, "name": "win2022", "status": "stopped"}])

    def test_a_linux_clone_is_configured_resized_and_started(self):
        api = FakePVE()
        _, result = self.run_action(api, "clone", clone_spec(access="both"), secret={"password": "secret1"})
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["steps"], ["clone", "configure", "resize", "start"])
        calls = dict(api.calls)
        self.assertEqual([action for action, _ in api.calls], ["clone", "configure", "resize", "start", "notes"])
        self.assertEqual((calls["clone"]["template"], calls["clone"]["storage"]), (9000, "local-lvm"))
        self.assertEqual(calls["configure"]["cipassword"], "$6$salt$" + "x" * 86)
        self.assertEqual((calls["configure"]["ciuser"], calls["configure"]["ipconfig0"]), ("debian", "ip=dhcp"))
        self.assertEqual((calls["resize"]["disk"], calls["resize"]["size"]), ("scsi0", "20G"))
        self.assertNotIn("password", self.store.get("b" * 32))

    def test_a_windows_clone_keeps_the_template_user_and_takes_the_password_itself(self):
        api = FakePVE()
        spec = clone_spec(template=9001, user="Admin", disk_gib=64, access="password", ssh_keys=[], vlan=30,
                          network={"mode": "static", "cidr": "192.0.2.40/24", "gateway": "192.0.2.1"})
        checked, result = self.run_action(api, "clone", spec, secret={"password": "Proxmenux-2026"})
        self.assertEqual(checked["plan"]["warnings"], ["password_kept_in_config"])
        self.assertEqual(result["steps"], ["clone", "configure", "start"])
        configure = dict(api.calls)["configure"]
        self.assertEqual(configure["cipassword"], "Proxmenux-2026")
        self.assertEqual((configure["vlan"], configure["ipconfig0"]), (30, "ip=192.0.2.40/24,gw=192.0.2.1"))
        self.assertEqual(configure["sshkeys"], "")
        self.assertNotIn("password", self.store.get("b" * 32))

    def test_a_windows_clone_refuses_another_user_or_a_weak_password(self):
        api = FakePVE()
        with self.assertRaises(cloud_vm.CloudError) as refused:
            cloud_vm.execute({"schema_version": 1, "action": "clone_plan",
                              "spec": clone_spec(template=9001, user="pedro", disk_gib=64)}, api, self.store)
        self.assertEqual((refused.exception.code, refused.exception.field), ("invalid_field", "spec.user"))
        with self.assertRaises(cloud_vm.CloudError) as refused:
            self.run_action(api, "clone", clone_spec(template=9001, user="Admin", disk_gib=64, access="password",
                                                     ssh_keys=[]), secret={"password": "password"})
        self.assertEqual(refused.exception.code, "password_too_weak")
        self.assertEqual(api.calls, [])

    def test_a_clone_plan_checks_the_template_and_its_disk(self):
        api = FakePVE()
        for changes, code in (({"template": 130}, "template_unavailable"), ({"disk_gib": 2}, "disk_too_small"),
                              ({"vmid": 9001}, "vmid_in_use"), ({"user": "root"}, "invalid_field")):
            with self.subTest(code=code), self.assertRaises(cloud_vm.CloudError) as refused:
                cloud_vm.execute({"schema_version": 1, "action": "clone_plan", "spec": clone_spec(**changes)},
                                 api, self.store)
            self.assertEqual(refused.exception.code, code)

    def test_a_prepared_windows_machine_becomes_a_template_without_its_discs(self):
        api = FakePVE()
        checked, result = self.run_action(api, "convert", {"node": "pve", "vmid": 130})
        plan = checked["plan"]
        self.assertEqual((plan["disk"], plan["storage"], plan["cloudinit"]), ("sata0", "local-lvm", "ide2"))
        self.assertEqual(plan["remove"], ["ide0", "ide2", "ide3"])
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(plan["tools_iso"], "local:iso/proxmenux-windows-template-130.iso")
        self.assertEqual([action for action, _ in api.calls],
                         ["prepare_template", "template_prepared", "untag_prepared", "remove_tools_iso"])
        self.assertEqual(dict(api.calls)["prepare_template"]["digest"], "3" * 40)

    def test_a_cloud_init_drive_already_there_is_kept(self):
        api = FakePVE()
        api.configs[130]["ide2"] = "local-lvm:vm-130-cloudinit,media=cdrom"
        checked = cloud_vm.execute({"schema_version": 1, "action": "convert_plan",
                                    "spec": {"node": "pve", "vmid": 130}}, api, self.store)
        self.assertEqual((checked["plan"]["cloudinit"], checked["plan"]["remove"]), ("ide2", ["ide0", "ide3"]))

    def test_a_running_or_unprepared_machine_is_not_converted(self):
        with self.assertRaises(cloud_vm.CloudError) as refused:
            cloud_vm.execute({"schema_version": 1, "action": "convert_plan", "spec": {"node": "pve", "vmid": 130}},
                             FakePVE(prepared_status="running"), self.store)
        self.assertEqual(refused.exception.code, "vm_running")
        with self.assertRaises(cloud_vm.CloudError) as refused:
            cloud_vm.execute({"schema_version": 1, "action": "convert_plan", "spec": {"node": "pve", "vmid": 9001}},
                             FakePVE(), self.store)
        self.assertEqual(refused.exception.code, "vm_not_prepared")

    def test_a_changed_machine_is_refused_before_anything_changes(self):
        api = FakePVE()
        checked = cloud_vm.execute({"schema_version": 1, "action": "convert_plan",
                                    "spec": {"node": "pve", "vmid": 130}}, api, self.store)
        api.configs[130]["digest"] = "4" * 40
        with self.assertRaises(cloud_vm.CloudError) as refused:
            cloud_vm.execute({"schema_version": 1, "action": "convert", "request_id": "c" * 32,
                              "plan": checked["plan"], "plan_hash": checked["plan_hash"], "accepted_warnings": [],
                              "confirmed": True}, api, self.store)
        self.assertEqual(refused.exception.code, "plan_changed")
        self.assertEqual(api.calls, [])


if __name__ == "__main__":
    unittest.main()
