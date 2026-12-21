"""The engine that creates virtual machines from official cloud images, for
the console menu and the Monitor: what it accepts, what a plan checks, and
how a confirmed plan runs as native tasks without being replayed."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "vm"))

import cloud_vm  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEz0aGVyZS1pcy1uby1zZWNyZXQtaGVyZQ test@lab"
IMAGE = {"id": "debian-13", "name": "Debian 13 (Trixie)", "user": "debian", "packages": "apt",
         "url": "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2",
         "file": "debian-13-genericcloud-amd64.qcow2", "algo": "sha512", "hash": "a" * 128, "firmware": "bios"}


def spec(**changes):
    value = {"node": "pve", "vmid": 120, "image": "debian-13", "mode": "vm", "name": "debian-13", "cores": 2,
             "memory_mib": 2048, "disk_gib": 16, "cpu": "x86-64-v2-AES", "storage": "local-lvm", "bridge": "vmbr0",
             "vlan": None, "network": {"mode": "dhcp"}, "user": "debian", "access": "ssh_key", "ssh_keys": [KEY],
             "agent": True, "start": True, "onboot": False, "add_content": []}
    value.update(changes)
    return value


class FakePVE:
    def __init__(self, fail=None, storages=None):
        self.fail, self.calls, self.guests = fail, [], {101}
        self.storages = storages or [
            {"storage": "local", "type": "dir", "content": "iso,vztmpl,import,snippets", "active": 1, "enabled": 1, "avail": 10 ** 12},
            {"storage": "local-lvm", "type": "lvmthin", "content": "images,rootdir", "active": 1, "enabled": 1, "avail": 10 ** 12}]

    def read(self, path, **params):
        if path == "/cluster/status":
            return [{"type": "node", "name": "pve", "local": 1}]
        if path == "/nodes/pve/storage":
            return self.storages
        if path == "/nodes/pve/network":
            return [{"type": "bridge", "iface": "vmbr0", "active": 1, "bridge_vlan_aware": 1}]
        if path == "/cluster/resources":
            return [{"vmid": vmid, "type": "qemu"} for vmid in self.guests]
        if path == "/cluster/nextid":
            return "120"
        if path.endswith("/status"):
            kind = path.split(":")[5]
            exit_status = "fail" if self.fail == kind else "OK"
            return {"upid": path.split("/tasks/")[1][:-len("/status")], "status": "stopped", "exitstatus": exit_status}
        if path.endswith("/log"):
            return [{"n": 1, "t": "calculating checksum...OK, checksum verified"}]
        raise AssertionError(path)

    def dispatch(self, action, node, params):
        self.calls.append((action, params))
        kinds = {"download": "download", "create": "qmcreate", "template": "qmtemplate", "start": "qmstart"}
        if action == "create":
            self.guests.add(params["vmid"])
        if action in kinds:
            return f"UPID:pve:0000ABCD:0001ABCD:6000ABCD:{kinds[action]}:{params.get('vmid', '')}:root@pam:"
        return 1

    def path(self, volume):
        return self.snippets / volume.split("/", 1)[1]


class Store(cloud_vm.Operations):
    def __init__(self, directory):
        super().__init__(Path(directory))


class Engine(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "state").mkdir(mode=0o700)
        self.store = Store(self.folder / "state")
        patches = [patch.object(cloud_vm, "host_arch", return_value="amd64"),
                   patch.object(cloud_vm.cloud_images, "resolve", return_value=dict(IMAGE)),
                   patch.object(cloud_vm, "RUNTIME", self.folder / "run"),
                   patch.object(cloud_vm, "hashed_password", return_value="$6$salt$" + "x" * 86),
                   patch.object(cloud_vm.time, "sleep")]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def api(self, **options):
        api = FakePVE(**options)
        api.snippets = self.folder / "snippets"
        return api

    def plan(self, api, **changes):
        return cloud_vm.execute({"schema_version": 1, "action": "plan", "spec": spec(**changes)}, api, self.store)

    def create(self, api, checked, request_id="a" * 32, **extra):
        return cloud_vm.execute({"schema_version": 1, "action": "create", "request_id": request_id,
                                 "plan": checked["plan"], "plan_hash": checked["plan_hash"],
                                 "accepted_warnings": checked["plan"]["warnings"], "confirmed": True, **extra},
                                api, self.store)

    def test_a_request_is_refused_unless_every_value_is_valid(self):
        for changes in ({"user": "root"}, {"name": "bad_name"}, {"cpu": "host-model"}, {"vlan": 5000},
                        {"access": "ssh_key", "ssh_keys": []}, {"mode": "template", "start": True},
                        {"network": {"mode": "static", "cidr": "10.0.0.5"}}, {"image": "windows"},
                        {"ssh_keys": ["-----BEGIN OPENSSH PRIVATE KEY-----"]}):
            with self.subTest(changes=changes), self.assertRaises(cloud_vm.CloudError):
                cloud_vm.normalize(spec(**changes), "amd64")

    def test_rhel_10_rebuilds_need_the_newer_cpu_model(self):
        with self.assertRaises(cloud_vm.CloudError) as refused:
            cloud_vm.normalize(spec(image="rocky-10"), "amd64")
        self.assertEqual(refused.exception.code, "cpu_too_old_for_image")
        self.assertEqual(cloud_vm.normalize(spec(image="rocky-10", cpu="x86-64-v3"), "amd64")["cpu"], "x86-64-v3")

    def test_the_plan_checks_the_node_and_pins_the_image_checksum(self):
        checked = self.plan(self.api())
        self.assertEqual(checked["plan"]["image"]["hash"], "a" * 128)
        self.assertEqual((checked["plan"]["import_storage"], checked["plan"]["snippet_storage"]), ("local", "local"))
        for changes, code in (({"vmid": 101}, "vmid_in_use"), ({"storage": "local"}, "storage_unavailable"),
                              ({"bridge": "vmbr9"}, "bridge_unavailable"), ({"node": "other"}, "node_not_local")):
            with self.subTest(code=code), self.assertRaises(cloud_vm.CloudError) as refused:
                self.plan(self.api(), **changes)
            self.assertEqual(refused.exception.code, code)

    def test_without_import_or_snippets_the_plan_adds_them_only_when_asked(self):
        bare = [{"storage": "local", "type": "dir", "content": "iso,vztmpl", "active": 1, "enabled": 1, "avail": 10 ** 12},
                {"storage": "local-lvm", "type": "lvmthin", "content": "images", "active": 1, "enabled": 1, "avail": 10 ** 12}]
        with self.assertRaises(cloud_vm.CloudError) as refused:
            self.plan(self.api(storages=bare))
        self.assertEqual(refused.exception.code, "import_storage_unavailable")
        checked = self.plan(self.api(storages=bare), add_content=["import"])
        self.assertEqual(checked["plan"]["warnings"], ["agent_not_installed"])
        self.assertIsNone(checked["plan"]["snippet_storage"])
        checked = self.plan(self.api(storages=bare), add_content=["import", "snippets"])
        self.assertEqual(checked["plan"]["add_content"], ["import", "snippets"])

    def test_a_confirmed_plan_runs_as_native_tasks_and_ends_with_the_notes(self):
        api = self.api()
        checked = self.plan(api)
        result = self.create(api, checked)
        self.assertEqual((result["status"], result["created"]), ("succeeded", True))
        self.assertEqual(result["steps"], ["download", "create", "start"])
        actions = [action for action, _ in api.calls]
        self.assertEqual(actions, ["download", "create", "resize", "start", "remove_import", "notes"])
        create = dict(api.calls)["create"]
        self.assertEqual(create["description"], "ProxMenux request " + "a" * 32)
        self.assertIn("import-from=local:import/proxmenux-aaaaaaaaaaaa-debian-13.qcow2", create["scsi0"])
        self.assertEqual((create["cpu"], create["ide2"], create["tags"]), ("x86-64-v2-AES", "local-lvm:cloudinit", "proxmenux;linux;debian"))
        self.assertNotIn("vga", create)
        self.assertIn("debian-13 VM", dict(api.calls)["notes"]["notes"])
        self.assertTrue((self.folder / "snippets" / cloud_vm.SNIPPET_NAME).read_text().startswith("#cloud-config"))
        self.assertNotIn("plan", result)

    def test_a_template_is_not_started(self):
        api = self.api()
        result = self.create(api, self.plan(api, mode="template", start=False, name="tpl-debian"))
        self.assertEqual(result["steps"], ["download", "create", "template"])
        self.assertIn("template", [action for action, _ in api.calls])
        self.assertNotIn("start", [action for action, _ in api.calls])

    def test_a_failure_says_whether_the_machine_exists_and_the_image_is_removed(self):
        for number, (kind, status, reason) in enumerate((("download", "failed", "download_failed"),
                                                        ("qmcreate", "failed", "create_failed"),
                                                        ("qmstart", "partial", "start_failed"))):
            with self.subTest(kind=kind):
                api = self.api(fail=kind)
                if kind == "qmcreate":
                    api.dispatch = self.failing_create(api)
                result = self.create(api, self.plan(api, vmid=130 + number), request_id=str(number).rjust(32, "b"))
                self.assertEqual((result["status"], result["reason"]), (status, reason))
                self.assertIn("remove_import", [action for action, _ in api.calls])

    def failing_create(self, api):
        original = api.dispatch

        def dispatch(action, node, params):
            if action == "create":
                api.calls.append((action, params))
                return "UPID:pve:0000ABCD:0001ABCD:6000ABCD:qmcreate:120:root@pam:"
            return original(action, node, params)
        return dispatch

    def test_a_changed_plan_or_a_reused_request_is_refused(self):
        api = self.api()
        checked = self.plan(api)
        tampered = {**checked, "plan": {**checked["plan"], "spec": {**checked["plan"]["spec"], "cores": 64}}}
        with self.assertRaises(cloud_vm.CloudError) as refused:
            self.create(api, tampered)
        self.assertEqual(refused.exception.code, "plan_changed")
        self.create(api, checked)
        other = self.plan(self.api(), vmid=121)
        with self.assertRaises(cloud_vm.CloudError) as refused:
            self.create(self.api(), other)
        self.assertEqual(refused.exception.code, "request_conflict")

    def test_a_password_travels_only_as_its_hash(self):
        api = self.api()
        checked = self.plan(api, access="both")
        self.create(api, checked, secret={"password": "PmxTest-0123"})
        create = dict(api.calls)["create"]
        self.assertTrue(create["cipassword"].startswith("$6$"))
        self.assertNotIn("PmxTest-0123", str(self.store.get("a" * 32)))


    def test_a_password_also_allows_ssh_sign_in_with_it(self):
        # Cloud images keep SSH password sign-in off; the vendor file turns it
        # on only when the user has a password.
        api = self.api()
        self.create(api, self.plan(api, access="both"), secret={"password": "PmxTest-0123"})
        name = "proxmenux-qemu-guest-agent-ssh-password.yaml"
        self.assertEqual(dict(api.calls)["create"]["cicustom"], f"vendor=local:snippets/{name}")
        written = (self.folder / "snippets" / name).read_text()
        self.assertIn("ssh_pwauth: true", written)
        self.assertIn("qemu-guest-agent", written)
        api = self.api()
        self.create(api, self.plan(api, vmid=125, agent=False, access="password", ssh_keys=[]),
                    request_id="c" * 32, secret={"password": "PmxTest-0123"})
        self.assertEqual(dict(api.calls)["create"]["cicustom"], "vendor=local:snippets/proxmenux-ssh-password.yaml")
        self.assertNotIn("qemu-guest-agent", (self.folder / "snippets" / "proxmenux-ssh-password.yaml").read_text())

    def test_a_key_only_machine_keeps_password_sign_in_off(self):
        api = self.api()
        self.create(api, self.plan(api))
        self.assertEqual(dict(api.calls)["create"]["cicustom"], f"vendor=local:snippets/{cloud_vm.SNIPPET_NAME}")
        self.assertNotIn("ssh_pwauth", (self.folder / "snippets" / cloud_vm.SNIPPET_NAME).read_text())
        api = self.api()
        self.create(api, self.plan(api, vmid=126, agent=False), request_id="d" * 32)
        self.assertNotIn("cicustom", dict(api.calls)["create"])

    def test_without_snippets_the_plan_says_what_stays_off(self):
        bare = [{"storage": "local", "type": "dir", "content": "iso,import", "active": 1, "enabled": 1, "avail": 10 ** 12},
                {"storage": "local-lvm", "type": "lvmthin", "content": "images", "active": 1, "enabled": 1, "avail": 10 ** 12}]
        checked = self.plan(self.api(storages=bare), access="both")
        self.assertEqual(checked["plan"]["warnings"], ["agent_not_installed", "ssh_password_off"])

if __name__ == "__main__":
    unittest.main()
