"""A stack keeps what the user set in Proxmox on its members: USB lines
written by hand on a member an adapter installed are the user's, as in any
container, and the variables of a member built from the fixed address of a
frontend follow a new one, unless the user changed them by hand."""

import copy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import install_generic_stack as generic  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_stack_native as native  # noqa: E402
import oci_stack_replay as replay  # noqa: E402
import oci_usb_passthrough as usb  # noqa: E402
from test_stack_image_cache import archive_fixture  # noqa: E402

HAND_SERIAL = "lxc.cgroup2.devices.allow: c 188:* rwm"


def member(extra="", custom=()):
    config = ("arch: amd64\ncores: 1\nhostname: broker\nmemory: 256\n"
              "net0: name=eth0,bridge=vmbr0,ip=dhcp,hwaddr=AA:BB:CC:DD:EE:01\n"
              "rootfs: local-lvm:vm-120-disk-0,size=4G\nunprivileged: 1\n" + extra)
    recipe = {"schema_version": 1, "adapter": "install_paperless_stack.sh", "role": "broker", "files": []}
    deployment = {"rootfs_replay": recipe, "replay_profile": {"adapter": recipe["adapter"], "role": recipe["role"]}}
    if custom:
        deployment["custom_lxc"] = list(custom)
    return {"vmid": 120, "deployment": deployment, "template": {"container_contract": {}},
            "observed": {"config": config, "config_sha256": hashlib.sha256(config.encode()).hexdigest(),
                         "image": {"architecture": "amd64", "manifest_digest": "sha256:" + "0" * 64}}}


class MemberEnvironment(unittest.TestCase):
    def test_an_archive_without_env_keeps_the_containers_variables_on_replay(self):
        record = member("env: TOKEN=a=b\0EMPTY=\n")
        with tempfile.TemporaryDirectory() as folder:
            record["observed"]["image"] = archive_fixture(Path(folder) / "image.tar", "one")
        original = copy.deepcopy(record["observed"])
        expected = [{"name": "TOKEN", "value": "a=b"}, {"name": "EMPTY", "value": ""}]
        saved = replay.normalize(record)
        self.assertEqual(saved["deployment"]["environment"], expected)
        record["deployment"]["member_replay_projection"] = saved
        portable = replay.portable_record(record, {"runtime": {}})
        self.assertEqual(portable["deployment"]["environment"], expected)
        self.assertEqual(record["observed"], original)

    def test_replay_omits_only_values_supplied_by_the_image(self):
        record = member("env: A=one=two\0B=custom\0C=\n")
        record["observed"]["image"]["defaults"] = {"Env": ["A=old", "A=one=two", "B=base", "C="]}
        self.assertEqual(replay.normalize(record)["deployment"]["environment"],
                         [{"name": "B", "value": "custom"}])


class UpdateProtection(unittest.TestCase):
    def test_first_recreation_preserves_protection_with_an_older_saved_projection(self):
        record = member()
        record['deployment']['member_replay_projection'] = replay.normalize(record)
        record['deployment']['updates_blocked'] = True
        self.assertTrue(instances.updates_blocked(replay.portable_record(record, {"runtime": {}})))


class HandWrittenUsbLines(unittest.TestCase):
    def test_a_line_adopted_as_the_users_is_not_lost_nor_refused(self):
        record = member(HAND_SERIAL + "\n", custom=[HAND_SERIAL])
        self.assertEqual(replay.normalize(record)["preserved_raw_runtime"], [])
        result = replay.portable_record(record, {"runtime": {}})
        self.assertEqual(result["deployment"]["custom_lxc"], [HAND_SERIAL])

    def test_a_line_that_is_not_the_engines_is_never_dropped_in_silence(self):
        self.assertEqual(replay.normalize(member(HAND_SERIAL + "\n"))["preserved_raw_runtime"], [HAND_SERIAL])

    def test_the_lines_of_a_recorded_usb_device_are_the_engines(self):
        record = member(f"{usb.USB_ALLOW}\n{usb.USB_MOUNT}\n")
        device = {"kind": "usb", "id": "usb:1", "vendor_id": "0463", "product_id": "ffff", "bus_port": "3-3"}
        with patch.object(usb, "lines", return_value=[usb.USB_ALLOW, usb.USB_MOUNT]):
            record["deployment"]["devices"] = [device]
            self.assertEqual(replay.normalize(record)["preserved_raw_runtime"], [])

    def test_a_projection_saved_when_those_lines_were_left_out_still_matches(self):
        record = member(HAND_SERIAL + "\n")
        saved = replay.normalize(record)
        saved["preserved_raw_runtime"] = []
        record["deployment"]["member_replay_projection"] = saved
        replay.portable_record(record, {"runtime": {}})

    def test_a_projection_saved_when_the_users_lines_were_listed_still_matches(self):
        record = member(HAND_SERIAL + "\n", custom=[HAND_SERIAL])
        saved = replay.normalize(record)
        saved["preserved_raw_runtime"] = [HAND_SERIAL]
        record["deployment"]["member_replay_projection"] = saved
        result = replay.portable_record(record, {"runtime": {}})
        self.assertEqual(result["deployment"]["custom_lxc"], [HAND_SERIAL])
        saved["preserved_raw_runtime"] = ["lxc.cgroup2.devices.allow: c 10:200 rwm"]
        with self.assertRaisesRegex(ValueError, "saved projection"):
            replay.portable_record(record, {"runtime": {}})


SERVICES = [
    {"name": "web", "vmid": 4900, "frontend": True, "frontend_ipv4": "192.168.1.50/24"},
    {"name": "worker", "vmid": 4901,
     "public_environment_bindings": {"PUBLIC_URL": {"target_service": "web", "container_port": 8080,
                                                    "value": "http://@STACK_LAN_IP@:8080/"}}},
]


def worker(value, **fields):
    return {"vmid": 4901, "deployment": {"environment": [{"name": "PUBLIC_URL", "value": value, **fields}]}}


class FrontendAddress(unittest.TestCase):
    def follow(self, record, address):
        records = {4901: record}
        return instances.follow_stack_addresses(SERVICES, records, lambda vmid: address), record

    def test_the_installation_records_the_address_the_value_was_built_from(self):
        services = copy.deepcopy(SERVICES)
        services[0]["deployment"] = {"environment": []}
        services[1]["deployment"] = {"environment": [{"name": "PUBLIC_URL", "value": "http://@STACK_LAN_IP@:8080/"}]}
        generic.prepare_public_environment(services)
        self.assertEqual(services[1]["deployment"]["environment"][0],
                         {"name": "PUBLIC_URL", "value": "http://192.168.1.50:8080/", "frontend_address": "192.168.1.50"})

    def test_a_new_fixed_address_of_the_frontend_is_followed(self):
        changed, record = self.follow(worker("http://192.168.1.50:8080/", frontend_address="192.168.1.50"), "192.168.1.60")
        self.assertEqual(changed, {4901: ["PUBLIC_URL"]})
        self.assertEqual(record["deployment"]["environment"][0],
                         {"name": "PUBLIC_URL", "value": "http://192.168.1.60:8080/", "frontend_address": "192.168.1.60"})

    def test_an_installation_made_before_follows_too(self):
        changed, record = self.follow(worker("http://192.168.1.50:8080/"), "192.168.1.60")
        self.assertEqual(changed, {4901: ["PUBLIC_URL"]})
        self.assertEqual(record["deployment"]["environment"][0]["value"], "http://192.168.1.60:8080/")

    def test_a_value_changed_by_hand_or_a_frontend_without_a_fixed_address_changes_nothing(self):
        for value, address in (("https://app.example.org/", "192.168.1.60"), ("http://192.168.1.50:8080/", None)):
            with self.subTest(value=value, address=address):
                original = worker(value, frontend_address="192.168.1.50")
                changed, record = self.follow(copy.deepcopy(original), address)
                self.assertEqual(changed, {})
                self.assertEqual(record, original)

    def test_a_value_set_to_the_new_address_by_hand_goes_on_following(self):
        changed, record = self.follow(worker("http://192.168.1.60:8080/", frontend_address="192.168.1.50"), "192.168.1.60")
        self.assertEqual(changed, {})
        self.assertEqual(record["deployment"]["environment"][0]["frontend_address"], "192.168.1.60")

    def test_the_stack_follows_it_before_its_plan_and_keeps_the_copy_of_the_main_container(self):
        records = {4900: {"vmid": 4900, "stack": {"deployment": {"services": copy.deepcopy(SERVICES)},
                                                  "members": [{"vmid": 4900}, {"vmid": 4901}]},
                          "deployment": {"environment": []}},
                   4901: worker("http://192.168.1.50:8080/", frontend_address="192.168.1.50")}
        written = {}
        configs = {4900: b"net1: name=eth1,bridge=vmbr0,ip=192.168.1.60/24,type=veth\n",
                   4901: b"lxc.environment.runtime: PUBLIC_URL=http://192.168.1.50:8080/\n"}
        with patch.object(native.instances, "read", side_effect=lambda root, vmid: copy.deepcopy(records[vmid])), \
                patch.object(native.instances, "write", side_effect=lambda path, value: written.update({path: value})), \
                patch.object(native.instances, "location", side_effect=lambda root, vmid: vmid), \
                patch.object(native.instances, "command", side_effect=lambda *args: configs[int(args[2])]), \
                patch("oci_stack_modify.snapshot") as snapshot, \
                patch.object(native, "msg_info2"), patch.object(native.member_tx, "log"):
            rebuilt = native.follow_frontend_addresses(Path("/registry"), 4900)
        # Its container still runs with the old value: the update rebuilds it.
        self.assertEqual(rebuilt, {4901})
        self.assertEqual(list(written), [4901])
        self.assertEqual(written[4901]["deployment"]["environment"][0]["value"], "http://192.168.1.60:8080/")
        snapshot.assert_called_once_with(Path("/registry"), 4901)


class MembersRunningAnotherAddress(unittest.TestCase):
    def stale(self, record, live):
        return instances.stale_stack_addresses(SERVICES, {4901: record}, lambda vmid: live)

    def test_a_container_with_the_old_value_is_rebuilt_also_after_an_undone_update(self):
        record = worker("http://192.168.1.60:8080/", frontend_address="192.168.1.60")
        self.assertEqual(self.stale(record, {"PUBLIC_URL": "http://192.168.1.50:8080/"}), {4901})
        self.assertEqual(self.stale(record, {"PUBLIC_URL": "http://192.168.1.60:8080/"}), set())

    def test_a_value_that_does_not_follow_the_frontend_is_not_compared(self):
        record = worker("https://app.example.org/", frontend_address="192.168.1.60")
        self.assertEqual(self.stale(record, {"PUBLIC_URL": "http://192.168.1.50:8080/"}), set())
        self.assertEqual(self.stale(worker("http://192.168.1.60:8080/"), {}), set())

    def adapter(self, forced):
        adapter = object.__new__(native.NativeAdapter)
        adapter.records, adapter.forced, adapter._marked_pending = {4901: {}}, forced, True
        return adapter

    def test_a_forced_member_takes_the_same_image_again(self):
        digest = "sha256:" + "1" * 64
        record = {"vmid": 4901, "observed": {"image": {"manifest_digest": digest}, "archive_path": "/a.tar"}}
        calls = []

        def resolve(record, config, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return None, digest
            raise LookupError("rebuilt")
        with patch.object(native, "resolve_archive", side_effect=resolve), \
                patch.object(native.instances, "command", return_value=b"arch: amd64\n"):
            self.assertEqual(self.adapter(set()).prepare(record, "update"),
                             {"archive": None, "digest": digest, "unchanged": True})
            calls.clear()
            with self.assertRaisesRegex(LookupError, "rebuilt"):
                self.adapter({4901}).prepare(record, "update")
        self.assertIsNone(calls[1]["current"])
        self.assertEqual(calls[1]["required_digest"], digest)


if __name__ == "__main__":
    unittest.main()
