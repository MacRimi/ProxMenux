"""The orphan sweep trusts only a cluster that lists its guests, leaves to
another node what that node may be recreating, releases on the host what a
removal would, and retires a record whose VMID another guest holds now."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_image_cache as image_cache  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_remove  # noqa: E402
import oci_runtime_settings as runtime_settings  # noqa: E402
import host_isolation  # noqa: E402

OWNER = "0f8e7d6c-5b4a-4321-9876-0123456789ab"
OTHER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
MEMBER = "cccccccc-dddd-4eee-8fff-000000000000"
NODE = "pve1"
FIREWALL = {"source": "10.77.0.0/24", "port": 9100}


OWN_MAC, OTHER_MAC = "BC:24:11:00:00:01", "BC:24:11:00:00:02"


def config(identity=None, hostname="app", mac=OWN_MAC):
    text = (f"arch: amd64\nhostname: {hostname}\nrootfs: local-lvm:vm-150-disk-0,size=4G\n"
            f"net0: name=eth0,bridge=vmbr0,hwaddr={mac},type=veth\n")
    if identity:
        text += f"description: proxmenux-instance={identity}\n"
    return text.encode()


class SweepTests(unittest.TestCase):
    def setUp(self):
        host_isolation.isolate(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.registry = self.base / "instances"
        self.registry.mkdir()
        self.nodes = self.base / "nodes"
        self.cluster = self.base / "cluster"
        self.local = self.base / "local"
        self.records = self.base / "cluster-records"
        self.contracts = self.base / "priv"
        self.net = self.base / "net"
        self.apps = self.base / "apps"
        for path in (self.cluster, self.local, self.records, self.contracts, self.net, self.apps,
                     self.base / "snippets", self.base / "logs", self.base / "rules"):
            path.mkdir()
        # A cluster of two nodes unless a test removes the other one.
        for name in (NODE, "pve2"):
            (self.nodes / name).mkdir(parents=True)
        self.guests = {}
        self.live = {}
        self.firewall = []
        self.firewall_result = True
        self.released_hooks = []
        patches = [
            patch.object(oci_remove, "CLUSTER_NODES", self.nodes),
            patch.object(oci_remove, "SNIPPETS", self.base / "snippets"),
            patch.object(oci_remove, "MONITOR_APPS", self.apps),
            patch.object(oci_remove, "CLUSTER_RECORDS", self.records),
            patch.object(oci_remove, "STACK_CONTRACTS", self.contracts),
            patch.object(oci_remove, "SYS_NET", self.net),
            patch.object(oci_remove, "foreign_bridge", return_value=False),
            patch.object(oci_remove, "this_node", return_value=NODE),
            patch.object(oci_remove.public_routes, "DIRECTORY", self.base / "public-routes"),
            patch.object(oci_remove.oci_console, "LOG_DIR", self.base / "logs"),
            patch.object(oci_remove.usb_passthrough, "RULES", self.base / "rules"),
            patch.object(runtime_settings, "include_path", lambda vmid: self.cluster / f"{vmid}.sysctls"),
            patch.object(runtime_settings, "legacy_include_path", lambda vmid: self.local / f"{vmid}.proxmenux-sysctls"),
            patch.object(runtime_settings, "seccomp_path", lambda vmid: self.local / f"{vmid}.proxmenux-seccomp"),
            patch.object(oci_remove.instances, "cluster_guests", side_effect=lambda: self.guests),
            patch.object(oci_remove.instances, "guest_exists", side_effect=lambda vmid: False),
            patch.object(oci_remove, "guest_config", side_effect=lambda vmid: self.live.get(vmid)),
            patch.object(oci_remove, "remove_owned_host_firewall", side_effect=self.remove_firewall),
            patch.object(oci_remove, "release_shared_host_files", side_effect=self.released_hooks.extend),
            patch.object(oci_remove.subprocess, "run"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def remove_firewall(self, record, quiet=False):
        self.firewall.append((record["installation_id"], quiet))
        return self.firewall_result

    def record(self, vmid=150, identity=OWNER, **extra):
        directory = self.registry / str(vmid)
        directory.mkdir(exist_ok=True)
        value = {"schema_version": 1, "vmid": vmid, "installation_id": identity, "status": "installed",
                 "deployment": {"host_firewall": FIREWALL},
                 "observed": {"config": config(identity).decode()
                              + "hookscript: local:snippets/proxmenux-stack-dependencies.sh\n"}}
        value.update(extra)
        (directory / "oci-compose.json").write_text(json.dumps(value))
        return directory

    def cluster_copy(self, vmid=150, node=NODE, identity=OWNER):
        (self.records / f"{vmid}.json").write_text(json.dumps(
            {"kind": "proxmenux.oci-carried-record", "schema_version": 1, "node": node,
             "record": {"vmid": vmid, "installation_id": identity}}))

    def retired(self, vmid=150, identity=OWNER):
        return (self.registry / str(vmid) / f"retired-{identity}.json").exists()

    def test_absent_member_held_by_coordinator_or_pending_publication_is_kept(self):
        coordinator = {'pid': 22, 'start': 42}
        self.record(status='assembling', deployment={'stack_managed': True, 'stack_installer': coordinator})
        with patch('oci_operation_notice.alive', side_effect=lambda owner: owner == coordinator):
            self.assertFalse(oci_remove.sweep_orphans(self.registry))
        self.record(151, MEMBER)
        instances.save_assembly(self.registry, 151, {}, {}, [{'vmid': 150}, {'vmid': 151}])
        self.assertEqual(instances.pending_assembly_members(self.registry), {150, 151})
        self.assertFalse(oci_remove.sweep_orphans(self.registry))
        self.assertFalse(self.retired())
        self.assertFalse(self.firewall)

    # The cluster cannot list its guests.

    def test_nothing_is_swept_when_the_cluster_cannot_list_its_guests(self):
        self.guests = None
        self.record()
        (self.cluster / "150.sysctls").write_text("x\n")
        (self.apps / "150.json").write_text(json.dumps({"apps": [{"installed_via": "oci_image"}]}))
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertFalse(self.retired())
        self.assertTrue((self.cluster / "150.sysctls").exists() and (self.apps / "150.json").exists())
        self.assertEqual(self.firewall, [])

    def test_a_guest_proxmox_lists_is_not_taken_for_deleted(self):
        self.guests = {150: "lxc"}
        self.live[150] = config(OWNER)
        self.record()
        (self.cluster / "150.sysctls").write_text("x\n")
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertFalse(self.retired())
        self.assertTrue((self.cluster / "150.sysctls").exists())

    # Another node of the cluster.

    def test_a_container_the_cluster_copy_gives_to_another_node_is_left_to_it(self):
        self.record()
        self.cluster_copy(node="pve2")
        (self.cluster / "150.sysctls").write_text("x\n")
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertFalse(self.retired())
        self.assertTrue((self.records / "150.json").exists() and (self.cluster / "150.sysctls").exists())

    def test_files_of_an_installation_of_this_node_are_removed_everywhere(self):
        self.cluster_copy(vmid=160)
        (self.cluster / "160.sysctls").write_text("x\n")
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [160])
        self.assertFalse((self.records / "160.json").exists() or (self.cluster / "160.sysctls").exists())

    def test_without_evidence_of_this_node_only_its_own_files_are_removed(self):
        # No record of this node and no cluster copy: the files every node
        # reads may be those of an installation another node is making.
        (self.cluster / "170.sysctls").write_text("x\n")
        (self.local / "170.proxmenux-seccomp").write_text("x\n")
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [170])
        self.assertTrue((self.cluster / "170.sysctls").exists())
        self.assertFalse((self.local / "170.proxmenux-seccomp").exists())
        # Only shared files left: nothing more is reported.
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])

    def test_a_folder_with_only_retired_history_is_no_evidence_of_this_node(self):
        # Another node may be recreating a new installation at this VMID.
        directory = self.registry / "180"
        directory.mkdir()
        (directory / f"retired-{OWNER}.json").write_text("{}")
        (self.cluster / "180.sysctls").write_text("x\n")
        (self.local / "180.proxmenux-seccomp").write_text("x\n")
        with patch.object(oci_remove.public_routes, "remove") as routes:
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [180])
        routes.assert_not_called()
        self.assertTrue((self.cluster / "180.sysctls").exists())
        self.assertFalse((self.local / "180.proxmenux-seccomp").exists())

    def test_a_live_record_without_the_cluster_copy_leaves_the_files_every_node_reads(self):
        # Its container may have moved to another node that is recreating it.
        self.record()
        (self.cluster / "150.sysctls").write_text("x\n")
        (self.local / "150.proxmenux-seccomp").write_text("x\n")
        contract = self.contracts / "proxmenux-stack-150.json"
        contract.write_text("{}")
        with patch.object(oci_remove.public_routes, "remove") as routes:
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        routes.assert_not_called()
        self.assertTrue(self.retired())
        self.assertTrue((self.cluster / "150.sysctls").exists() and contract.exists())
        self.assertFalse((self.local / "150.proxmenux-seccomp").exists())
        self.assertEqual(self.released_hooks, [])

    def test_a_node_alone_removes_the_files_every_node_reads(self):
        (self.nodes / "pve2").rmdir()
        self.record()
        (self.cluster / "150.sysctls").write_text("x\n")
        contract = self.contracts / "proxmenux-stack-150.json"
        contract.write_text("{}")
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        self.assertTrue(self.retired())
        self.assertFalse((self.cluster / "150.sysctls").exists() or contract.exists())

    # A new installation takes the VMID of a deleted container.

    def test_a_new_installation_releases_what_the_deleted_one_added(self):
        self.record()
        self.cluster_copy()
        (self.cluster / "150.sysctls").write_text("x\n")
        created = instances.prepare(self.registry, 150, {"id": "new"}, {"network": {}})
        self.assertTrue(self.retired())
        self.assertEqual(self.firewall, [(OWNER, True)])
        self.assertFalse((self.cluster / "150.sysctls").exists())
        self.assertEqual(self.released_hooks, ["local:snippets/proxmenux-stack-dependencies.sh"])
        self.assertEqual(instances.read(self.registry, 150)["installation_id"], created["installation_id"])

    def test_a_new_installation_is_refused_while_the_old_record_cannot_be_released(self):
        self.record()
        self.firewall_result = False
        with self.assertRaises(ValueError):
            instances.prepare(self.registry, 150, {"id": "new"}, {"network": {}})
        self.assertFalse(self.retired())
        self.assertEqual(instances.read(self.registry, 150)["installation_id"], OWNER)
        self.firewall_result = True
        self.guests = None
        with self.assertRaises(ValueError):
            instances.prepare(self.registry, 150, {"id": "new"}, {"network": {}})
        self.assertFalse(self.retired())

    # What a removal releases on the host.

    def test_the_host_firewall_rule_bridge_contract_and_hookscript_are_released(self):
        stack = {"deployment": {"network": {"private_bridge": "vmbr10", "private_subnet": "10.77.0.0/24"}}}
        self.record(stack=stack)
        self.cluster_copy()
        (self.net / "vmbr10" / "brif").mkdir(parents=True)
        contract = self.contracts / "proxmenux-stack-150.json"
        contract.write_text("{}")
        released = []

        def release(bridge):
            released.append(bridge)
            (self.net / bridge / "brif").rmdir()
            (self.net / bridge).rmdir()
            return True

        with patch.object(oci_remove, "bridge_in_use", return_value=False), \
                patch.object(oci_remove, "release_bridge", side_effect=release):
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        self.assertTrue(self.retired())
        self.assertEqual(self.firewall, [(OWNER, True)])
        self.assertEqual(released, ["vmbr10"])
        self.assertFalse(contract.exists())
        self.assertEqual(self.released_hooks, ["local:snippets/proxmenux-stack-dependencies.sh"])

    def test_a_bridge_in_use_or_with_something_attached_keeps_the_record_until_it_is_free(self):
        # The primary of a stack deleted while its members still use the
        # private network: the record that names it waits for them.
        stack = {"deployment": {"network": {"private_bridge": "vmbr10", "private_subnet": "10.77.0.0/24"}}}
        for case in ("in-use", "attached"):
            with self.subTest(case=case):
                self.record(stack=stack)
                brif = self.net / "vmbr10" / "brif"
                brif.mkdir(parents=True, exist_ok=True)
                if case == "attached":
                    (brif / "veth201i0").write_text("")
                with patch.object(oci_remove, "bridge_in_use", return_value=case == "in-use"), \
                        patch.object(oci_remove, "release_bridge") as release:
                    self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
                release.assert_not_called()
                self.assertFalse(self.retired())
                (brif / "veth201i0").unlink(missing_ok=True)

                def free(bridge):
                    brif.rmdir()
                    (self.net / bridge).rmdir()
                    return True

                with patch.object(oci_remove, "bridge_in_use", return_value=False), \
                        patch.object(oci_remove, "release_bridge", side_effect=free) as release:
                    self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
                release.assert_called_once_with("vmbr10")
                self.assertTrue(self.retired())
                (self.registry / "150" / f"retired-{OWNER}.json").unlink()

    def test_the_main_container_of_a_stack_names_itself_and_still_releases_its_network(self):
        # publish_stack gives the main container a stack_member entry of its own.
        stack = {"deployment": {"network": {"private_bridge": "vmbr10", "private_subnet": "10.77.0.0/24"}}}
        self.record(stack=stack, stack_member={"stack_id": OWNER, "primary_vmid": 150, "name": "app"})
        (self.net / "vmbr10" / "brif").mkdir(parents=True)
        with patch.object(oci_remove, "bridge_in_use", return_value=True), \
                patch.object(oci_remove, "release_bridge") as release:
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        release.assert_not_called()
        self.assertFalse(self.retired())

        def free(bridge):
            (self.net / bridge / "brif").rmdir()
            (self.net / bridge).rmdir()
            return True

        with patch.object(oci_remove, "bridge_in_use", return_value=False), \
                patch.object(oci_remove, "release_bridge", side_effect=free) as release:
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        release.assert_called_once_with("vmbr10")

    def test_a_bridge_that_is_more_than_the_private_network_is_left_and_the_record_retired(self):
        stack = {"deployment": {"network": {"private_bridge": "vmbr10", "private_subnet": "10.77.0.0/24"}}}
        self.record(stack=stack)
        (self.net / "vmbr10" / "brif").mkdir(parents=True)
        with patch.object(oci_remove, "foreign_bridge", return_value=True), \
                patch.object(oci_remove, "release_bridge") as release:
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        release.assert_not_called()
        self.assertTrue(self.retired())

    def test_a_new_installation_takes_the_vmid_of_a_main_container_whose_member_still_runs(self):
        stack = {"deployment": {"network": {"private_bridge": "vmbr10", "private_subnet": "10.77.0.0/24"}},
                 "members": [{"vmid": 151}, {"vmid": 150}]}
        self.record(stack=stack, stack_member={"stack_id": OWNER, "primary_vmid": 150, "name": "app"})
        self.record(vmid=151, identity=MEMBER, stack_member={"stack_id": OWNER, "primary_vmid": 150, "name": "db"},
                    deployment={"network": {"bridge": "vmbr10", "ipv4": "10.77.0.31/24"}, "stack_managed": True})
        self.guests = {151: "lxc"}
        self.live[151] = config(MEMBER)
        self.cluster_copy()
        (self.net / "vmbr10" / "brif").mkdir(parents=True)
        contract = self.contracts / "proxmenux-stack-150.json"
        contract.write_text("{}")
        with patch.object(oci_remove, "bridge_in_use", return_value=True), \
                patch.object(oci_remove, "release_bridge") as release:
            # The sweep keeps the record so that it releases the network later.
            self.assertNotIn(150, oci_remove.sweep_orphans(self.registry))
            self.assertFalse(self.retired())
            created = instances.prepare(self.registry, 150, {"id": "new"}, {"network": {}})
        release.assert_not_called()
        self.assertTrue(self.retired())
        self.assertFalse(contract.exists())
        self.assertEqual(instances.read(self.registry, 150)["installation_id"], created["installation_id"])
        # The member left on the network releases it once its container is gone.
        self.guests, self.live = {150: "lxc"}, {150: config(created["installation_id"])}

        def free(bridge):
            (self.net / bridge / "brif").rmdir()
            (self.net / bridge).rmdir()
            return True

        with patch.object(oci_remove, "bridge_in_use", return_value=False), \
                patch.object(oci_remove, "release_bridge", side_effect=free) as release:
            self.assertIn(151, oci_remove.sweep_orphans(self.registry))
        release.assert_called_once_with("vmbr10")
        self.assertTrue(self.retired(151, MEMBER))

    def test_the_network_of_the_arr_suite_is_left_to_its_last_application(self):
        self.record(deployment={"host_firewall": FIREWALL,
                                "network": {"bridge": "vmbr20", "ipv4": "10.77.5.2/24"}, "stack_managed": False})
        (self.net / "vmbr20" / "brif").mkdir(parents=True)
        with patch.object(oci_remove, "bridge_in_use", return_value=True), \
                patch.object(oci_remove, "release_bridge") as release:
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        release.assert_not_called()
        self.assertTrue(self.retired())
        (self.registry / "150" / f"retired-{OWNER}.json").unlink()
        self.record(deployment={"host_firewall": FIREWALL,
                                "network": {"bridge": "vmbr20", "ipv4": "10.77.5.2/24"}, "stack_managed": False})

        def free(bridge):
            (self.net / bridge / "brif").rmdir()
            (self.net / bridge).rmdir()
            return True

        with patch.object(oci_remove, "bridge_in_use", return_value=False), \
                patch.object(oci_remove, "release_bridge", side_effect=free) as release:
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        release.assert_called_once_with("vmbr20")

    def test_a_step_that_fails_keeps_the_record_for_the_next_sweep(self):
        self.record()
        self.firewall_result = False
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertFalse(self.retired())
        self.firewall_result = True
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        self.assertTrue(self.retired())

    def test_a_bridge_that_cannot_be_released_keeps_the_record(self):
        stack = {"deployment": {"network": {"private_bridge": "vmbr10", "private_subnet": "10.77.0.0/24"}}}
        self.record(stack=stack)
        (self.net / "vmbr10" / "brif").mkdir(parents=True)
        with patch.object(oci_remove, "bridge_in_use", return_value=False), \
                patch.object(oci_remove, "release_bridge", return_value=False):
            self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertFalse(self.retired())

    def test_the_contract_of_a_stack_member_vmid_is_not_touched(self):
        self.record(stack_member={"primary_vmid": 149})
        contract = self.contracts / "proxmenux-stack-150.json"
        contract.write_text("{}")
        oci_remove.sweep_orphans(self.registry)
        self.assertTrue(contract.exists())

    # The VMID is held by another guest now.

    def test_a_record_whose_vmid_another_installation_holds_is_retired(self):
        self.guests = {150: "lxc"}
        self.live[150] = config(OTHER)
        self.record()
        self.cluster_copy()
        (self.cluster / "150.sysctls").write_text("x\n")
        (self.apps / "150.json").write_text("{}")
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        self.assertTrue(self.retired())
        self.assertEqual(self.firewall, [(OWNER, True)])
        self.assertFalse((self.records / "150.json").exists())
        # What the VMID alone names may be the new guest's.
        self.assertTrue((self.cluster / "150.sysctls").exists() and (self.apps / "150.json").exists())

    def test_the_cluster_copy_of_the_guest_there_now_is_kept(self):
        self.guests = {150: "lxc"}
        self.live[150] = config(OTHER)
        self.record()
        self.cluster_copy(identity=OTHER)
        oci_remove.sweep_orphans(self.registry)
        self.assertTrue(self.retired())
        self.assertTrue((self.records / "150.json").exists())

    def test_forgetting_a_replaced_record_releases_what_the_sweep_would(self):
        self.live[150] = config(OTHER)
        self.record()
        self.cluster_copy()
        self.assertTrue(oci_remove.retire_replaced(self.registry, 150))
        self.assertTrue(self.retired())
        self.assertEqual(self.firewall, [(OWNER, True)])
        self.assertFalse((self.records / "150.json").exists())
        self.assertEqual(self.released_hooks, ["local:snippets/proxmenux-stack-dependencies.sh"])

    def test_forgetting_a_replaced_record_keeps_it_when_a_step_fails(self):
        self.live[150] = config(OTHER)
        self.record()
        self.firewall_result = False
        self.assertFalse(oci_remove.retire_replaced(self.registry, 150))
        self.assertFalse(self.retired())

    def test_a_vm_at_the_vmid_retires_the_record(self):
        self.guests = {150: "qemu"}
        self.record()
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        self.assertTrue(self.retired())

    def test_a_vm_at_the_vmid_owns_nothing_the_container_left(self):
        for apps, kept in (([{"installed_via": "oci_image"}], False),
                           ([{"installed_via": "oci_image"}, {"installed_via": "file"}], True)):
            with self.subTest(kept=kept):
                self.guests = {150: "qemu"}
                self.record()
                (self.cluster / "150.sysctls").write_text("x\n")
                (self.local / "150.proxmenux-seccomp").write_text("x\n")
                (self.base / "logs" / "150.console.log").write_text("x\n")
                (self.apps / "150.json").write_text(json.dumps({"apps": apps}))
                self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
                self.assertTrue(self.retired())
                self.assertFalse((self.cluster / "150.sysctls").exists()
                                 or (self.local / "150.proxmenux-seccomp").exists()
                                 or (self.base / "logs" / "150.console.log").exists())
                self.assertEqual((self.apps / "150.json").exists(), kept)
                (self.registry / "150" / f"retired-{OWNER}.json").unlink()

    def test_a_record_other_records_of_its_stack_name_is_kept_with_them(self):
        # Removing the stack reads the record of every member it lists.
        self.guests = {150: "qemu", 151: "qemu"}
        self.record(stack={"members": [{"vmid": 150}, {"vmid": 151}]},
                    stack_member={"stack_id": OWNER, "primary_vmid": 150})
        self.record(vmid=151, identity=MEMBER, stack_member={"stack_id": OWNER, "primary_vmid": 150})
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertFalse(self.retired() or self.retired(151, MEMBER))
        self.assertEqual(self.firewall, [])

    def test_records_of_other_installations_at_the_vmids_of_the_stack_bind_nothing(self):
        # Another installation took the main container's VMID; then the
        # member's container was replaced by a VM.
        self.guests = {150: "lxc", 151: "qemu"}
        self.live[150] = config(OTHER)
        self.record(identity=OTHER)
        self.record(vmid=151, identity=MEMBER, stack_member={"stack_id": OWNER, "primary_vmid": 150})
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [151])
        self.assertTrue(self.retired(151, MEMBER))
        self.assertFalse(self.retired(150, OTHER))

    def test_a_main_container_is_bound_only_by_members_of_its_own_stack(self):
        self.guests = {150: "lxc", 151: "lxc"}
        self.live = {150: config(OTHER), 151: config(MEMBER)}
        self.record(stack={"members": [{"vmid": 150}, {"vmid": 151}]},
                    stack_member={"stack_id": OWNER, "primary_vmid": 150})
        self.record(vmid=151, identity=MEMBER, stack_member={"stack_id": OWNER, "primary_vmid": 150})
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertFalse(self.retired())
        # The record at the member's VMID is another installation's now.
        self.record(vmid=151, identity=MEMBER)
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [150])
        self.assertTrue(self.retired())

    def test_a_member_whose_primary_record_is_gone_is_retired(self):
        self.guests = {151: "qemu"}
        self.record(vmid=151, stack_member={"primary_vmid": 150})
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [151])
        self.assertTrue(self.retired(151))

    def test_forgetting_a_record_whose_container_is_provably_another_releases_it(self):
        # The unmarked container has another network device than the one the record saw.
        self.guests = {150: "lxc"}
        self.record()
        self.live[150] = config(None, "debian", OTHER_MAC)
        self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
        self.assertTrue(oci_remove.retire_replaced(self.registry, 150))
        self.assertTrue(self.retired())
        self.assertEqual(self.firewall, [(OWNER, True)])

    def test_forgetting_keeps_a_record_whose_container_only_lost_its_mark(self):
        self.guests = {150: "lxc"}
        self.record()
        for hostname in ("app", "renamed"):
            with self.subTest(hostname=hostname):
                self.live[150] = config(None, hostname)
                self.assertFalse(oci_remove.retire_replaced(self.registry, 150))
                self.assertFalse(self.retired())
                self.assertEqual(self.firewall, [])

    def test_a_container_without_the_mark_or_with_its_own_keeps_the_record(self):
        self.guests = {150: "lxc"}
        self.record()
        for live in (config(None, "debian", OTHER_MAC), config(OWNER), None):
            with self.subTest(live=live):
                self.live[150] = live
                self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
                self.assertFalse(self.retired())

    def test_an_operation_left_halfway_keeps_the_record(self):
        self.guests = {150: "lxc"}
        self.live[150] = config(OTHER)
        for extra in ({"pending_transaction": "/x"}, {"status": "updating"}, {"status": "installing"}):
            with self.subTest(extra=extra):
                self.record(**extra)
                self.assertEqual(oci_remove.sweep_orphans(self.registry), [])
                self.assertFalse(self.retired())
        self.assertEqual(self.firewall, [])


class ClusterGuestsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pve = Path(folder.name)
        (self.pve / "nodes" / NODE).mkdir(parents=True)
        for item in (patch.object(instances, "PVE", self.pve),
                     patch.object(instances.socket, "gethostname", return_value=f"{NODE}.lan")):
            item.start()
            self.addCleanup(item.stop)
        self.rows = [{"vmid": 101, "type": "lxc"}, {"vmid": 200, "type": "qemu"}, {"type": "storage"}]

    def guests(self, mounted=True, result=None, error=None):
        def command(*args):
            self.assertEqual(args[:3], ("pvesh", "get", "/cluster/resources"))
            if error:
                raise error
            return json.dumps(self.rows if result is None else result).encode()
        with patch.object(instances.os.path, "ismount", return_value=mounted), \
                patch.object(instances, "command", side_effect=command):
            return instances.cluster_guests()

    def test_the_guests_proxmox_lists(self):
        self.assertEqual(self.guests(), {101: "lxc", 200: "qemu"})

    def test_untrusted_lists_are_none(self):
        self.assertIsNone(self.guests(mounted=False))
        self.assertIsNone(self.guests(error=RuntimeError("pvesh failed")))
        self.assertIsNone(self.guests(error=subprocess.TimeoutExpired("pvesh", 300)))
        self.assertIsNone(self.guests(result={"data": []}))
        (self.pve / "nodes" / NODE).rmdir()
        self.assertIsNone(self.guests())


class ImageCacheTests(unittest.TestCase):
    def test_no_archive_is_unused_when_the_cluster_cannot_list_its_guests(self):
        with tempfile.TemporaryDirectory() as folder:
            root, cache = Path(folder) / "instances", Path(folder) / "cache"
            (root / "150").mkdir(parents=True)
            cache.mkdir()
            archive = cache / "image-app_amd64_0123456789abcdef.tar"
            archive.write_bytes(b"x")
            (root / "150" / "oci-compose.json").write_text(json.dumps(
                {"vmid": 150, "status": "installed", "observed": {"archive_path": str(archive)}}))
            with patch.object(image_cache.instances, "cluster_guests", return_value=None), \
                    patch.object(image_cache.instances, "guest_exists", return_value=False):
                self.assertEqual(image_cache.unused_archives(root), [])


if __name__ == "__main__":
    unittest.main()
