"""A marked container whose data volumes are missing is not registered as a
restored application: its copies stay as they are and the reason is shown
instead of the offer."""

from contextlib import nullcontext
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))
sys.path.insert(0, str(ROOT / "src"))

import oci_carried_record as carried
import oci_instances as instances
import oci_restore_recovery as recovery
from proxmenux_oci import management

APP = "63857f28-f4bb-409c-a506-c9495d6f9c15"
MEMBER = "488ed3cb-1145-477a-b90f-c46777d69fb2"
VOLUMES = ("mp0: local-lvm:vm-116-disk-1,mp=/etc/opencloud,backup=1,size=2G\n"
           "mp1: local-lvm:vm-116-disk-2,mp=/var/lib/opencloud,backup=1,size=32G\n")
BIND = "mp2: /mnt/users,mp=/mnt/opencloud-users\n"


def live(extra="", identity=APP, vmid=116, hostname="opencloud"):
    """`pct config` of the container as it is now."""
    return (f"arch: amd64\ndescription: <!-- proxmenux-instance={identity} -->\nhostname: {hostname}\n"
            f"rootfs: local-lvm:vm-{vmid}-disk-0,size=20G\nunprivileged: 1\n{extra}")


def saved(extra="", identity=APP, vmid=116, hostname="opencloud"):
    """The same configuration as Proxmox keeps it in its file."""
    return (f"#<!-- proxmenux-instance={identity} -->\narch: amd64\nhostname: {hostname}\n"
            f"rootfs: local-lvm:vm-{vmid}-disk-0,size=20G\nunprivileged: 1\n{extra}")


def holder(vmid, targets=("/transaction-retained/a", "/transaction-retained/b"), sizes=("2G", "32G")):
    lines = "".join(f"mp{i}: local-lvm:vm-{vmid}-disk-{i + 1},mp={target},backup=1,size={size}\n"
                    for i, (target, size) in enumerate(zip(targets, sizes)))
    return (f"arch: amd64\n#proxmenux-transaction=2e18eda18b0b4ca596fd30dfbe6fe890\nhostname: oci-data-holder\n"
            f"rootfs: local-lvm:vm-{vmid}-disk-0,size=1G\n{lines}")


def record(extra_config=VOLUMES):
    mounts = [{"type": "managed-volume", "source": "local-lvm", "container_path": "/etc/opencloud", "backup": True},
              {"type": "managed-volume", "source": "local-lvm", "container_path": "/var/lib/opencloud", "backup": True},
              {"type": "host-bind", "source": "/mnt/users", "container_path": "/mnt/opencloud-users"}]
    return {"schema_version": 1, "vmid": 116, "installation_id": APP, "status": "installed",
            "template": {"catalog_ui": {"title": {"en_US": "OpenCloud"}}},
            "deployment": {"vmid": 116, "hostname": "opencloud", "rootfs": {"storage": "local-lvm", "size_gb": 8},
                           "mounts": mounts},
            "observed": {"config": live(extra_config + BIND).replace("size=20G", "size=8G"),
                         "config_sha256": "old", "image": {"manifest_digest": "sha256:1"}}}


def shared(value, generation="g1"):
    return {"schema_version": 1, "kind": carried.KIND, "node": "pve", "vmid": value["vmid"],
            "generation": generation, "saved_at": "2026-12-02T10:00:00+00:00", "record": value}


def stack():
    """OpenCloud as the main container of an application with a second one."""
    main = record()
    member = {"schema_version": 1, "vmid": 117, "installation_id": MEMBER, "status": "installed",
              "template": {}, "deployment": {"vmid": 117, "hostname": "collabora", "mounts": []},
              "observed": {"config": live(identity=MEMBER, vmid=117, hostname="collabora"),
                           "config_sha256": "old", "image": {"manifest_digest": "sha256:2"}},
              "stack_member": {"stack_id": APP, "primary_vmid": 116, "name": "collabora"}}
    main["stack_member"] = {"stack_id": APP, "primary_vmid": 116, "name": "opencloud"}
    main["stack"] = {"id": APP, "template": {"catalog_ui": {"title": {"en_US": "OpenCloud"}}},
                     "members": [json.loads(json.dumps(main)), json.loads(json.dumps(member))]}
    return main, member


class Root:
    def __enter__(self):
        return Path("/rootfs")

    def __exit__(self, *_):
        return False


class Host(unittest.TestCase):
    """A node with the container, its cluster copy and, optionally, a holder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "instances"
        self.root.mkdir()
        self.guests = {116: saved(), 100: "arch: amd64\nhostname: plain\n"}
        self.configs = {116: live()}
        for target, name, value in [
                (carried, "CLUSTER", dict(new=Path(tmp.name) / "cluster")),
                (carried, "container_root", dict(side_effect=lambda *_, **__: Root())),
                (carried, "read_copy", dict(return_value=None)),
                (recovery, "local_guests", dict(side_effect=lambda: dict(self.guests))),
                (recovery, "run", dict(side_effect=self.pct)),
                (instances, "private_directory", dict(new=lambda path: path.mkdir(parents=True, exist_ok=True)))]:
            patcher = patch.object(target, name, **value)
            patcher.start()
            self.addCleanup(patcher.stop)
        carried.write_cluster(116, shared(record()))
        self.cluster = (carried.CLUSTER / "116.json").read_bytes()

    @property
    def config(self):
        return self.configs[116]

    @config.setter
    def config(self, value):
        self.configs[116] = value

    def pct(self, *args):
        if args[:2] == ("pct", "config") and int(args[2]) in self.configs:
            return type("Done", (), {"returncode": 0, "stdout": self.configs[int(args[2])], "stderr": ""})()
        raise AssertionError(f"unexpected command: {args}")

    def examine(self):
        return recovery.examine({"vmid": 116, "installation_id": APP, "hostname": "opencloud"})

    def main(self, *arguments):
        output = []
        with patch.object(sys, "argv", ["oci_restore_recovery.py", *arguments, "--root", str(self.root)]), \
                patch.object(recovery.os, "geteuid", return_value=0), \
                patch.object(instances, "locked", return_value=nullcontext()), \
                patch.object(recovery, "recover") as recover, patch.object(recovery, "register") as register, \
                patch.object(carried, "carry") as carry, \
                patch.object(recovery, "msg_error", side_effect=output.append), \
                patch.object(recovery, "msg_info2", side_effect=output.append), \
                patch.object(recovery, "msg_ok", side_effect=output.append):
            code = recovery.main()
        for effect in (recover, register, carry):
            effect.assert_not_called()
        return code, "\n".join(output)


class RefusalTests(Host):
    def test_missing_volumes_with_a_holder_on_the_node_are_refused_and_named(self):
        self.guests[178] = holder(178)
        result = self.examine()
        self.assertEqual(result["refused"]["missing"], ["/etc/opencloud", "/var/lib/opencloud"])
        self.assertEqual(result["refused"]["holders"], [178])
        self.assertIn("CT 178", result["problem"])
        self.assertIn("/etc/opencloud", result["problem"])
        # The application is still known by its title.
        self.assertIsNotNone(result["copy"])

    def test_the_volumes_of_a_holder_are_listed_to_match_them_by_size(self):
        self.guests[178] = holder(178)
        reason = self.examine()["refused"]["reason"]
        self.assertIn("/etc/opencloud (2G), /var/lib/opencloud (32G)", reason)
        self.assertIn("CT 178: mp0 local-lvm:vm-178-disk-1 (2G), mp1 local-lvm:vm-178-disk-2 (32G)", reason)
        self.assertNotIn("transaction-retained", reason)
        self.assertIn("mount it at the path it is missing from", reason)

    def test_a_holder_that_keeps_the_same_paths_is_the_one_named(self):
        self.guests[178] = holder(178)
        self.guests[179] = holder(179, ("/var/lib/opencloud",))
        result = self.examine()["refused"]
        self.assertEqual(result["holders"], [179])
        self.assertIn("CT 179: mp0 local-lvm:vm-179-disk-1 (2G) /var/lib/opencloud", result["reason"])

    def test_paths_of_the_copy_are_shown_only_when_plain_and_never_too_many(self):
        value = record()
        value["deployment"]["mounts"] += [
            {"type": "managed-volume", "container_path": "/data\x1b[31m"},
            *({"type": "managed-volume", "container_path": f"/data/{index}"} for index in range(20))]
        carried.write_cluster(116, shared(value))
        result = self.examine()["refused"]
        self.assertNotIn("\x1b", result["reason"])
        self.assertNotIn("\x1b", json.dumps(result["missing"]))
        self.assertEqual(len(result["missing"]), recovery.LISTED)
        self.assertIn("15 more", result["reason"])

    def test_an_older_copy_inside_the_container_without_the_volumes_is_not_refused(self):
        older = record("")
        older["deployment"]["mounts"] = [m for m in older["deployment"]["mounts"] if m["type"] != "managed-volume"]
        with patch.object(carried, "read_copy", return_value=shared(older, "g0")):
            result = self.examine()
        self.assertIsNone(result["refused"])
        self.assertEqual(result["copy"]["generation"], "g0")

    def test_a_copy_inside_the_container_that_lists_missing_volumes_is_refused(self):
        (carried.CLUSTER / "116.json").unlink()
        with patch.object(carried, "read_copy", return_value=shared(record(), "g0")):
            result = self.examine()
        self.assertEqual(result["refused"]["missing"], ["/etc/opencloud", "/var/lib/opencloud"])

    def test_without_a_holder_the_container_is_still_refused(self):
        result = self.examine()
        self.assertEqual(result["refused"]["holders"], [])
        self.assertIn("backup", result["problem"])

    def test_a_holder_with_no_volumes_is_not_named(self):
        self.guests[178] = holder(178, ())
        self.assertEqual(self.examine()["refused"]["holders"], [])

    def test_a_restore_with_its_volumes_is_not_refused_even_beside_a_holder(self):
        self.guests[178] = holder(178)
        self.config = live(VOLUMES)
        result = self.examine()
        self.assertIsNone(result["refused"])
        self.assertIsNone(result["problem"])

    def test_a_missing_host_directory_alone_is_not_a_refusal(self):
        self.config = live(VOLUMES)
        self.assertIsNone(self.examine()["refused"])

    def test_a_host_directory_of_this_host_not_mounted_is_refused(self):
        # The data directory exists here, but the container lost its mount.
        self.config = live(VOLUMES)
        with patch.object(recovery.os.path, "isdir", side_effect=lambda path: path == "/mnt/users"):
            result = self.examine()
        self.assertEqual(result["refused"]["missing"], ["/mnt/opencloud-users"])
        self.assertIn("/mnt/opencloud-users (/mnt/users)", result["refused"]["reason"])
        self.assertIn("Mount each host directory again", result["refused"]["reason"])

    def test_a_host_directory_mounted_again_lifts_the_refusal(self):
        self.config = live(VOLUMES + BIND)
        with patch.object(recovery.os.path, "isdir", return_value=True):
            self.assertIsNone(self.examine()["refused"])

    def test_missing_volumes_and_host_directory_are_named_together(self):
        with patch.object(recovery.os.path, "isdir", side_effect=lambda path: path == "/mnt/users"):
            result = self.examine()
        self.assertEqual(result["refused"]["missing"], ["/etc/opencloud", "/var/lib/opencloud", "/mnt/opencloud-users"])
        self.assertIn("host directories must be mounted again too", result["refused"]["reason"])

    def test_a_volume_left_unused_in_the_container_is_named_to_mount_again(self):
        self.guests[178] = holder(178)
        self.config = live(VOLUMES.splitlines()[0] + "\nunused0: local-lvm:vm-116-disk-2\n")
        reason = self.examine()["refused"]["reason"]
        self.assertIn("unused0 local-lvm:vm-116-disk-2", reason)
        self.assertIn("Mount each disk again", reason)
        self.assertNotIn("Keep the temporary container", reason)

    def test_a_volume_replaced_by_a_host_directory_at_the_same_path_is_kept(self):
        self.config = live(VOLUMES.splitlines()[0] + "\nmp1: /srv/data,mp=/var/lib/opencloud\n")
        self.assertIsNone(self.examine()["refused"])


class RegistrationTests(Host):
    def test_recover_refuses_and_leaves_every_copy_untouched(self):
        self.guests[178] = holder(178)
        code, output = self.main("recover")
        self.assertEqual(code, 1)
        self.assertIn("CT 178", output)
        self.assertFalse(instances.location(self.root, 116).exists())
        self.assertEqual((carried.CLUSTER / "116.json").read_bytes(), self.cluster)
        # Not set aside for good: it is offered again once the volumes are back.
        self.assertEqual(recovery.unrecoverable(self.root), {})
        [row] = recovery.pending(self.root)
        self.assertIn("CT 178", row["refused"])
        self.guests[116] = saved(VOLUMES)
        [row] = recovery.pending(self.root)
        self.assertNotIn("refused", row)

    def test_the_automatic_registration_skips_it(self):
        self.guests[178] = holder(178)
        code, _ = self.main("recover", "--automatic")
        self.assertEqual(code, 0)
        self.assertFalse(instances.location(self.root, 116).exists())
        self.assertEqual((carried.CLUSTER / "116.json").read_bytes(), self.cluster)

    def test_the_plan_reports_the_refusal(self):
        self.guests[178] = holder(178)
        with patch("builtins.print") as printed:
            code, _ = self.main("plan")
        self.assertEqual(code, 0)
        [plan] = json.loads(printed.call_args.args[0])
        self.assertEqual([item["vmid"] for item in plan["refused"]], [116])
        self.assertFalse(plan["automatic"])

    def test_the_refusal_is_dropped_when_it_no_longer_applies(self):
        self.main("recover")
        self.assertIn("116", recovery.refusals(self.root))
        self.config = live(VOLUMES)
        self.guests[116] = saved(VOLUMES)
        with patch.object(recovery, "check_networks"), patch.object(recovery, "check_host_resources"):
            recovery.prepare(self.root)
        self.assertEqual(recovery.refusals(self.root), {})

    def test_another_installation_on_the_same_id_is_not_marked_refused(self):
        self.main("recover")
        other = "488ed3cb-1145-477a-b90f-c46777d69fb2"
        self.guests[116] = saved().replace(APP, other)
        [row] = recovery.pending(self.root)
        self.assertNotIn("refused", row)


class StackTests(Host):
    def setUp(self):
        super().setUp()
        main, member = stack()
        carried.write_cluster(116, shared(main))
        carried.write_cluster(117, shared(member))
        self.copies = {vmid: (carried.CLUSTER / f"{vmid}.json").read_bytes() for vmid in (116, 117)}
        self.guests[117] = saved(identity=MEMBER, vmid=117, hostname="collabora")
        self.configs[117] = live(identity=MEMBER, vmid=117, hostname="collabora")
        self.guests[178] = holder(178)

    def test_one_container_refused_keeps_the_whole_application_unregistered(self):
        code, output = self.main("recover")
        self.assertEqual(code, 1)
        self.assertIn("CT 178", output)
        for vmid in (116, 117):
            self.assertFalse(instances.location(self.root, vmid).exists())
            self.assertEqual((carried.CLUSTER / f"{vmid}.json").read_bytes(), self.copies[vmid])
        rows = {row["vmid"]: row for row in recovery.pending(self.root)}
        self.assertIn("CT 178", rows[116]["refused"])
        self.assertIn("CT 116", rows[117]["refused"])
        # Once the volumes are back neither is held back.
        self.guests[116] = saved(VOLUMES)
        self.assertEqual([row.get("refused") for row in recovery.pending(self.root)], [None, None])


class MenuTests(unittest.TestCase):
    REFUSED = {"vmid": 116, "hostname": "opencloud", "refused": "its data volumes are not in the container"}

    def offer(self, found):
        ui = Mock()
        ui.confirm.return_value = False
        with patch.object(management, "restored_applications", return_value=found), \
                patch.object(management, "_restored_firewall_rules", return_value=[]) as rules, \
                patch.object(management, "_run_lifecycle") as lifecycle:
            result = management.offer_recovery(ROOT, ui)
        lifecycle.assert_not_called()
        return result, ui, rules

    def test_a_refused_container_is_explained_and_not_offered(self):
        result, ui, rules = self.offer([dict(self.REFUSED)])
        self.assertIsNone(result)
        text = ui.message.call_args.args[0]
        self.assertIn("CT 116", text)
        self.assertIn("its data volumes are not in the container", text)
        ui.confirm.assert_not_called()
        rules.assert_not_called()

    def test_the_others_are_still_offered(self):
        result, ui, _ = self.offer([dict(self.REFUSED), {"vmid": 120, "hostname": "glances"}])
        self.assertIs(result, management.CANCELLED)
        ui.message.assert_called_once()
        offered = ui.confirm.call_args.args[0]
        self.assertIn("CT 120", offered)
        self.assertNotIn("CT 116", offered)

    def test_the_monitor_entry_reports_failure_without_registering(self):
        ui = Mock()
        with patch.object(management.os, "geteuid", return_value=0), \
                patch.object(management.shutil, "which", return_value="/usr/sbin/pct"), \
                patch("proxmenux_oci.ui.interactive_ui", return_value=ui), \
                patch.object(management, "recover_automatically"), \
                patch.object(management, "restored_applications", return_value=[dict(self.REFUSED)]), \
                patch.object(management, "_run_lifecycle") as lifecycle:
            self.assertEqual(management.direct_recovery(ROOT), management.EXIT_FAILED)
        lifecycle.assert_not_called()
        ui.confirm.assert_not_called()
        ui.message.assert_called_once()
        self.assertIn("CT 116 (opencloud): its data volumes", ui.message.call_args.args[0])

    def test_the_monitor_entry_refreshes_the_verdicts_before_listing(self):
        calls = Mock()
        calls.restored_applications.return_value = []
        with patch.object(management.os, "geteuid", return_value=0), \
                patch.object(management.shutil, "which", return_value="/usr/sbin/pct"), \
                patch("proxmenux_oci.ui.interactive_ui", return_value=Mock()), \
                patch.object(management, "recover_automatically", calls.recover_automatically), \
                patch.object(management, "restored_applications", calls.restored_applications):
            self.assertEqual(management.direct_recovery(ROOT), management.EXIT_DONE)
        self.assertEqual([name for name, *_ in calls.mock_calls][:2], ["recover_automatically", "restored_applications"])


if __name__ == "__main__":
    unittest.main()
