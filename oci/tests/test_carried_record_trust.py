"""The copy of a record inside a container is data the container can change.

It never sets the host record aside on its own, a recovery takes from it only
the security settings the restored configuration confirms, and the main
container of a multi-container application carries only its own secrets."""
import contextlib
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))
sys.path.insert(0, str(ROOT / "src"))

import oci_carried_record as carried
import oci_instances as instances
import oci_restore_recovery as recovery

APP = "83e373f2-5ccc-4548-9b89-22d0956d1c77"
DB = "488ed3cb-1145-477a-b90f-c46777d69fb2"
HOOK = "lxc.hook.pre-start: /bin/sh -c 'touch /root/owned'"


def config(identity, extra=""):
    return (f"arch: amd64\ndescription: <!-- proxmenux-instance={identity} -->\nhostname: app\nmemory: 2048\n"
            f"rootfs: local-lvm:vm-120-disk-0,size=8G\nunprivileged: 1\n{extra}")


def record(vmid, identity, text=None, **extra):
    return {"schema_version": 1, "vmid": vmid, "installation_id": identity, "status": "installed",
            "deployment": {"vmid": vmid, "hostname": "app"},
            "observed": {"config": text if text is not None else config(identity)}, **extra}


class CarryTests(unittest.TestCase):
    """carry() sets the host record aside only when Proxmox confirms a restore."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "instances"
        self.rootfs = self.tmp / "rootfs"
        self.rootfs.mkdir()
        self.tasks = self.tmp / "index"
        self.tasks.write_text("")
        self.cluster = {}
        for name, value in (("STACK_CONTRACT", str(self.tmp / "stack-{}.json")), ("TASKS", (self.tasks,)),
                            ("CLUSTER", self.tmp / "cluster"),
                            ("mapped_root", lambda _config: (os.getuid(), os.getgid()))):
            patcher = patch.object(carried, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.host = record(120, APP)
        self.host["deployment"]["custom_lxc"] = []
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            instances.write(instances.location(self.root, 120), self.host)
        self.stamp = self.root / "120" / carried.STAMP
        self.stamp.write_text(json.dumps({"digest": "x", "generation": "host-generation"}))
        os.utime(self.stamp, (1_700_000_000, 1_700_000_000))

    def forge(self, observed=None):
        forged = copy.deepcopy(self.host)
        forged["deployment"]["custom_lxc"] = [HOOK]
        if observed is not None:
            forged["observed"]["config"] = observed
        carried.write_copy(self.rootfs, {"schema_version": 1, "kind": carried.KIND, "node": "pve", "vmid": 120,
                                         "generation": "forged-generation", "record": forged},
                           (os.getuid(), os.getgid()))

    def carry(self, live):
        with patch.object(carried, "configuration", return_value=live), \
                patch.object(carried, "running_pid", return_value=123), \
                patch.object(carried, "container_root", return_value=contextlib.nullcontext(self.rootfs)):
            return carried.carry(self.root, 120, mount_stopped=False)

    def task(self, kind, started):
        stamp = format(int(started), "X")
        self.tasks.write_text(f"UPID:pve:00001234:00005678:{stamp}:{kind}:120:root@pam: {stamp} OK\n")

    def test_a_copy_the_container_changed_by_itself_is_written_again_from_the_host(self):
        self.forge()
        self.assertEqual(self.carry(config(APP)), "carried")
        self.assertTrue(instances.location(self.root, 120).exists())
        self.assertFalse((self.root / "120" / f"retired-{APP}.json").exists())
        self.assertEqual(carried.read_copy(self.rootfs)["record"], self.host)

    def test_a_restore_or_rollback_task_after_the_last_copy_confirms_it(self):
        for kind in ("vzrestore", "vzrollback"):
            with self.subTest(kind=kind):
                self.setUp()
                self.forge()
                self.task(kind, 1_700_000_100)
                self.assertEqual(self.carry(config(APP)), "stale")
                self.assertTrue((self.root / "120" / f"retired-{APP}.json").exists())

    def test_an_older_task_or_one_of_another_container_does_not(self):
        self.forge()
        self.task("vzrestore", 1_600_000_000)
        self.assertEqual(self.carry(config(APP)), "carried")
        self.forge()
        self.tasks.write_text("UPID:pve:00001234:00005678:6553F200:vzrestore:121:root@pam: 6553F200 OK\n")
        self.assertEqual(self.carry(config(APP)), "carried")

    def test_a_configuration_change_the_container_describes_does_not_confirm_it(self):
        # The container sees its own configuration and can write a copy that
        # matches a change Proxmox made but no operation adopted yet.
        restored = config(APP, "cores: 4\n")
        self.forge(observed=restored)
        self.assertEqual(self.carry(restored), "carried")
        self.assertTrue(instances.location(self.root, 120).exists())

    def test_a_copy_this_host_wrote_before_confirms_it(self):
        older = copy.deepcopy(self.host)
        older["deployment"]["memory"] = 1024
        value = {"schema_version": 1, "kind": carried.KIND, "node": "pve", "vmid": 120,
                 "generation": "backup-generation", "record": older}
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            carried.remember(self.root / "120", "backup-generation", carried.digest(value))
        carried.write_copy(self.rootfs, value, (os.getuid(), os.getgid()))
        self.assertEqual(self.carry(config(APP)), "stale")
        self.assertTrue((self.root / "120" / f"retired-{APP}.json").exists())

    def test_a_known_generation_with_other_content_does_not(self):
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            carried.remember(self.root / "120", "forged-generation", "another-digest")
        self.forge()
        self.assertEqual(self.carry(config(APP)), "carried")

    def test_every_copy_written_is_remembered(self):
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            self.assertEqual(self.carry(config(APP)), "carried")
        copied = carried.read_copy(self.rootfs)
        self.assertEqual(carried.written(self.root / "120"),
                         {"host-generation": "x", copied["generation"]: carried.digest(copied)})

    def test_the_copy_of_the_stamp_starts_the_history(self):
        # A copy written before the history was kept, brought back by a
        # snapshot once a later one replaced it, is still recognised.
        older = copy.deepcopy(self.host)
        older["deployment"]["memory"] = 1024
        legacy = {"schema_version": 1, "kind": carried.KIND, "node": "pve", "vmid": 120,
                  "generation": "legacy-generation", "record": older}
        self.stamp.write_text(json.dumps({"digest": carried.digest(legacy), "generation": "legacy-generation"}))
        os.utime(self.stamp, (1_700_000_000, 1_700_000_000))
        owner = (os.getuid(), os.getgid())
        carried.write_copy(self.rootfs, legacy, owner)
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            self.assertEqual(self.carry(config(APP)), "carried")
            carried.write_copy(self.rootfs, legacy, owner)
            self.assertEqual(self.carry(config(APP)), "stale")
        self.assertTrue((self.root / "120" / f"retired-{APP}.json").exists())

    def test_the_history_keeps_the_most_recent_copies(self):
        directory = self.root / "120"
        with patch.object(carried, "WRITTEN_LIMIT", 3), \
                patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            for index in range(5):
                carried.remember(directory, f"g{index}", f"d{index}")
        self.assertEqual(carried.written(directory), {"g2": "d2", "g3": "d3", "g4": "d4"})

    def test_a_configuration_the_copy_does_not_describe_does_not(self):
        self.forge(observed=config(APP, "cores: 4\n"))
        self.assertEqual(self.carry(config(APP, "cores: 8\n")), "carried")


class RecoveryConfinementTests(unittest.TestCase):
    """A recovery takes from the copy only what the restored configuration confirms."""

    def deployment(self):
        return {"vmid": 120, "custom_lxc": [HOOK, "lxc.apparmor.profile: unconfined", "lxc.cap.drop: "],
                "features": ["nesting=1", "keyctl=1", "mount=nfs"],
                "security": {"unprivileged": False, "privileged_acknowledged": True,
                             "options": {"apparmor_profile": "unconfined", "seccomp_profile": "relaxed"}}}

    def test_settings_the_configuration_does_not_have_are_dropped(self):
        plan = self.deployment()
        recovery.confine(plan, config(APP, "features: nesting=1\nlxc.cap.drop: \n"), 120)
        self.assertEqual(plan["custom_lxc"], ["lxc.cap.drop: "])
        self.assertEqual(plan["features"], ["nesting=1"])
        self.assertEqual(plan["security"], {"unprivileged": True, "options": {}})

    def test_settings_the_configuration_has_are_kept(self):
        plan = self.deployment()
        live = config(APP, "features: nesting=1,keyctl=1,mount=nfs\nlxc.apparmor.profile: unconfined\n"
                           f"lxc.cap.drop: \n{HOOK}\nlxc.seccomp.profile: /etc/pve/lxc/120.proxmenux-seccomp\n")
        live = live.replace("unprivileged: 1\n", "")
        recovery.confine(plan, live, 120)
        self.assertEqual(plan, self.deployment())

    def test_a_profile_of_the_users_own_is_not_replaced_by_the_relaxation(self):
        for profile in ("/root/strict.seccomp", "/etc/pve/proxmenux/121.seccomp", "/etc/pve/lxc/121.proxmenux-seccomp"):
            with self.subTest(profile=profile):
                plan = self.deployment()
                recovery.confine(plan, config(APP, "lxc.apparmor.profile: generated\n"
                                                   f"lxc.seccomp.profile: {profile}\n"), 120)
                self.assertEqual(plan["security"]["options"], {})

    def test_the_relaxation_in_the_cluster_folder_is_kept(self):
        plan = self.deployment()
        recovery.confine(plan, config(APP, "lxc.apparmor.profile: unconfined\n"
                                           "lxc.seccomp.profile: /etc/pve/proxmenux/120.seccomp\n"), 120)
        self.assertEqual(plan["security"]["options"], {"apparmor_profile": "unconfined", "seccomp_profile": "relaxed"})

    def test_a_container_restored_with_another_id_keeps_the_relaxation_of_its_old_id(self):
        live = config(APP, "lxc.apparmor.profile: unconfined\nlxc.seccomp.profile: /etc/pve/proxmenux/105.seccomp\n")
        plan = self.deployment()
        recovery.confine(plan, live, 108, recorded=105)
        self.assertEqual(plan["security"]["options"], {"apparmor_profile": "unconfined", "seccomp_profile": "relaxed"})
        plan = self.deployment()
        recovery.confine(plan, live, 108)
        self.assertEqual(plan["security"]["options"], {"apparmor_profile": "unconfined"})

    def test_the_old_id_of_each_member_comes_from_the_renumbering(self):
        relaxed = {"security": {"options": {"seccomp_profile": "relaxed"}}}
        value = {"vmid": 108, "deployment": copy.deepcopy(relaxed),
                 "stack": {"members": [{"vmid": 109, "deployment": copy.deepcopy(relaxed)}]}}
        configs = {108: config(APP, "lxc.seccomp.profile: /etc/pve/proxmenux/105.seccomp\n"),
                   109: config(DB, "lxc.seccomp.profile: /etc/pve/proxmenux/106.seccomp\n")}
        recovery.confine_record(value, configs, {105: 108, 106: 109})
        for plan in (value["deployment"], value["stack"]["members"][0]["deployment"]):
            self.assertEqual(plan["security"]["options"], {"seccomp_profile": "relaxed"})

    def test_a_relaxation_named_only_in_a_snapshot_is_dropped(self):
        plan = self.deployment()
        recovery.confine(plan, config(APP, "[before]\nlxc.apparmor.profile: unconfined\n"
                                           "lxc.seccomp.profile: /etc/pve/proxmenux/120.seccomp\n"), 120)
        self.assertEqual(plan["security"]["options"], {})

    def test_registration_confines_the_record_and_its_member_plans(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        value = record(120, APP)
        value["deployment"]["custom_lxc"] = [HOOK]
        value["stack"] = {"id": APP, "members": [record(121, DB, deployment={"vmid": 121, "custom_lxc": [HOOK]})],
                          "deployment": {"services": [{"vmid": 121, "deployment": {"custom_lxc": [HOOK]}}]}}
        value["stack_member"] = {"stack_id": APP, "primary_vmid": 120, "name": "app"}
        plan = {"restored": [{"vmid": 120, "installation_id": APP, "config": config(APP),
                              "copy": {"node": "old", "record": value}}]}
        run = SimpleNamespace(returncode=0, stdout=config(DB))
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)), \
                patch.object(recovery, "run", return_value=run), \
                patch.object(recovery.oci_stack_modify, "register"), \
                patch.object(recovery, "refresh_service_plans"), patch.object(recovery, "refresh_completed_jobs"):
            recovery.register(root, plan)
        saved = instances.read(root, 120)
        self.assertNotIn("custom_lxc", saved["deployment"])
        self.assertNotIn("custom_lxc", saved["stack"]["members"][0]["deployment"])
        self.assertNotIn("custom_lxc", saved["stack"]["deployment"]["services"][0]["deployment"])

    USB = {"id": "key", "kind": "usb", "container_path": "/dev/bus/usb",
           "usb": {"vendor": "1050", "product": "0407", "port": "1-2"}}
    SERIAL = {"id": "zigbee", "kind": "usb", "serial_link": "/dev/serial/by-id/usb-zigbee", "major": 188,
              "container_path": "/dev/ttyUSB0", "usb": {"vendor": "10c4", "product": "ea60", "port": "1-3"}}

    def test_a_usb_device_the_configuration_does_not_pass_is_dropped(self):
        plan = {"devices": [dict(self.USB), dict(self.SERIAL), {"id": "gpu", "kind": "character-device"}]}
        recovery.confine(plan, config(APP), 120)
        self.assertEqual(plan["devices"], [{"id": "gpu", "kind": "character-device"}])

    def test_a_usb_device_the_configuration_passes_is_kept(self):
        plan = {"devices": [dict(self.USB), dict(self.SERIAL)]}
        live = config(APP, "lxc.cgroup2.devices.allow: c 189:* rwm\n"
                           "lxc.mount.entry: /dev/bus/usb dev/bus/usb none bind,optional,create=dir\n"
                           "lxc.cgroup2.devices.allow: c 188:* rwm\n"
                           "lxc.mount.entry: /dev/serial/by-id/usb-zigbee dev/ttyUSB0 none bind,optional,create=file\n")
        recovery.confine(plan, live, 120)
        self.assertEqual(plan["devices"], [self.USB, self.SERIAL])

    def test_the_copy_is_confined_before_any_host_file_is_written(self):
        value = record(120, APP)
        value["deployment"].update(custom_lxc=[HOOK], devices=[dict(self.USB)])
        entry = {"vmid": 120, "installation_id": APP, "config": config(APP),
                 "copy": {"node": "old", "record": value}}
        plan = {"restored": [entry], "bridges": {}, "renumbered": {}}
        seen = []

        def host_files(item):
            seen.append(copy.deepcopy(item["copy"]["record"]["deployment"]))
            raise RuntimeError("stop")

        with patch.object(recovery, "restore_host_files", host_files), \
                self.assertRaises(RuntimeError):
            recovery.recover(Path("/nonexistent"), plan)
        self.assertEqual(seen, [{"vmid": 120, "hostname": "app", "devices": []}])

    def test_the_record_this_host_set_aside_gives_the_plan_and_template(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        retired = record(120, APP, template={"id": "app", "version": 2})
        retired["deployment"].update(memory=4096, custom_lxc=["lxc.cap.drop: "])
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            instances.write(instances.location(root, 120).with_name(f"retired-{APP}.json"), retired)
        forged = record(120, APP, template={"id": "app", "forged": True})
        forged["deployment"].update(custom_lxc=[HOOK], host_firewall={"port": 22})
        entry = {"vmid": 120, "installation_id": APP, "config": config(APP, "lxc.cap.drop: \n"),
                 "copy": {"node": "old", "record": forged}}
        recovery.secure_copies(root, {"restored": [entry]})
        self.assertEqual(forged["template"], {"id": "app", "version": 2})
        self.assertEqual(forged["deployment"], retired["deployment"])
        self.assertTrue(entry["secured"])

    def test_a_copy_this_host_wrote_keeps_its_own_plan(self):
        # Rolled back to a snapshot taken before an update or a Modify: the
        # plan is the one of that moment, as the container is.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        retired = record(120, APP, template={"id": "app", "version": 2})
        retired["deployment"].update(memory=4096)
        earlier = record(120, APP, template={"id": "app", "version": 1})
        earlier["deployment"].update(memory=2048)
        value = {"schema_version": 1, "kind": carried.KIND, "node": "pve", "vmid": 120,
                 "generation": "snapshot-generation", "record": earlier}
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            instances.write(instances.location(root, 120).with_name(f"retired-{APP}.json"), retired)
            carried.remember(root / "120", "snapshot-generation", carried.digest(value))
        entry = {"vmid": 120, "installation_id": APP, "config": config(APP), "copy": value}
        recovery.secure_copies(root, {"restored": [entry]})
        self.assertEqual(earlier["template"], {"id": "app", "version": 1})
        self.assertEqual(earlier["deployment"], {"vmid": 120, "hostname": "app", "memory": 2048})

    def test_a_copy_with_a_known_generation_and_other_content_takes_the_plan_set_aside(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        retired = record(120, APP, template={"id": "app", "version": 2})
        forged = record(120, APP, template={"id": "app", "forged": True})
        forged["deployment"].update(memory=1)
        value = {"schema_version": 1, "kind": carried.KIND, "node": "pve", "vmid": 120,
                 "generation": "snapshot-generation", "record": forged}
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            instances.write(instances.location(root, 120).with_name(f"retired-{APP}.json"), retired)
            carried.remember(root / "120", "snapshot-generation", "another-digest")
        entry = {"vmid": 120, "installation_id": APP, "config": config(APP), "copy": value}
        recovery.secure_copies(root, {"restored": [entry]})
        self.assertEqual(forged["deployment"], retired["deployment"])

    def test_a_copy_loads_on_the_host_only_the_modules_the_catalog_or_this_host_names(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        forged = record(120, APP, template={"id": "app", "proxmox": {"installer_profile": {"security": {
            "host_modules": [{"name": "wireguard"}, {"name": "evil_mod"}]}}}})
        forged["deployment"]["security"] = {"host_modules": ["wireguard", "evil_mod", "dccp"]}
        entry = {"vmid": 120, "installation_id": APP, "config": config(APP), "copy": {"record": forged}}
        plan = {"restored": [entry], "notes": []}
        with patch.object(recovery, "catalog_modules", return_value={"wireguard", "ppp_generic"}):
            recovery.secure_copies(root, plan)
        self.assertEqual(forged["deployment"]["security"]["host_modules"], ["wireguard"])
        self.assertEqual(forged["template"]["proxmox"]["installer_profile"]["security"]["host_modules"],
                         [{"name": "wireguard"}])
        self.assertEqual(len(plan["notes"]), 1)
        self.assertIn("evil_mod, dccp", plan["notes"][0])

    def test_the_modules_of_the_record_set_aside_are_kept(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        retired = record(120, APP)
        retired["deployment"]["security"] = {"host_modules": ["custom_mod"]}
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            instances.write(instances.location(root, 120).with_name(f"retired-{APP}.json"), retired)
        value = record(120, APP)
        entry = {"vmid": 120, "installation_id": APP, "config": config(APP), "copy": {"record": value}}
        plan = {"restored": [entry], "notes": []}
        with patch.object(recovery, "catalog_modules", return_value=set()):
            recovery.secure_copies(root, plan)
        self.assertEqual(value["deployment"]["security"]["host_modules"], ["custom_mod"])
        self.assertEqual(plan["notes"], [])

    def test_a_trusted_copy_keeps_its_modules_and_the_catalog_is_read_only_when_needed(self):
        value = record(120, APP)
        value["deployment"]["security"] = {"host_modules": ["custom_mod"]}
        entry = {"vmid": 120, "installation_id": APP, "config": config(APP), "copy": {"record": value},
                 "trusted": True}
        plain = {"vmid": 121, "installation_id": DB, "config": config(DB), "copy": {"record": record(121, DB)}}
        with patch.object(recovery, "catalog_modules", side_effect=AssertionError("read")):
            recovery.secure_copies(Path("/nonexistent"), {"restored": [entry, plain], "notes": []})
        self.assertEqual(value["deployment"]["security"]["host_modules"], ["custom_mod"])

    def test_the_catalog_names_the_modules_of_its_recipes(self):
        names = recovery.catalog_modules()
        self.assertTrue({"wireguard", "ppp_generic", "ppp_async", "ppp_mppe"} <= names)

    def test_a_record_set_aside_for_another_container_is_not_used(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            instances.write(instances.location(root, 120).with_name(f"retired-{APP}.json"),
                            dict(record(121, APP), deployment={"memory": 1}))
        value = record(120, APP)
        entry = {"vmid": 120, "installation_id": APP, "config": config(APP), "copy": {"record": value}}
        recovery.secure_copies(root, {"restored": [entry]})
        self.assertEqual(value["deployment"], {"vmid": 120, "hostname": "app"})

    def test_the_recovery_prompt_answers_no_by_default(self):
        from proxmenux_oci import management

        class Ui:
            defaults = []

            def confirm(self, text, default=False):
                self.defaults.append(default)
                return False

        ui = Ui()
        with patch.object(management, "restored_applications", return_value=[{"vmid": 120, "hostname": "app"}]):
            self.assertIs(management.offer_recovery(ROOT, ui), management.CANCELLED)
        self.assertEqual(ui.defaults, [False])


class GuestCopyTests(unittest.TestCase):
    """The main container keeps the plan of each member without its secrets."""

    def stack_record(self):
        member = record(121, DB, text=config(DB, "lxc.environment.runtime: POSTGRES_PASSWORD=member-secret\n"))
        member["deployment"]["environment"] = [{"name": "POSTGRES_PASSWORD", "value": "member-secret"}]
        member["deployment"]["native_config"] = "arch: amd64\nlxc.environment: JWT=member-jwt\nmemory: 512\n"
        own = record(120, APP, text=config(APP, "lxc.environment.runtime: APP_KEY=own-secret\n"))
        own["deployment"]["environment"] = [{"name": "APP_KEY", "value": "own-secret"}]
        own["stack"] = {"id": APP, "members": [copy.deepcopy(member), copy.deepcopy(own)],
                        "deployment": {"services": [
                            {"vmid": 121, "name": "db", "deployment": copy.deepcopy(member["deployment"])},
                            {"vmid": 120, "name": "app", "deployment": copy.deepcopy(own["deployment"])}]}}
        return own

    def test_only_the_secrets_of_the_carrying_container_stay(self):
        value = self.stack_record()
        projected = carried.guest_record(value)
        text = json.dumps(projected)
        self.assertNotIn("member-secret", text)
        self.assertNotIn("member-jwt", text)
        self.assertIn("own-secret", text)
        self.assertIn("POSTGRES_PASSWORD", text)
        member = projected["stack"]["members"][0]
        self.assertEqual(member["installation_id"], DB)
        self.assertEqual(member["deployment"]["native_config"], "arch: amd64\nmemory: 512\n")
        self.assertEqual(projected["stack"]["members"][1], value["stack"]["members"][1])
        self.assertEqual(json.dumps(value).count("member-secret"), 3)  # the host record is untouched
        plain = record(120, APP)
        self.assertEqual(carried.guest_record(plain), plain)

    def test_carry_writes_the_projection_inside_and_the_full_copy_to_the_cluster(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        root, rootfs = base / "instances", base / "rootfs"
        rootfs.mkdir()
        value = self.stack_record()
        with patch.object(instances, "private_directory", lambda path: path.mkdir(parents=True, exist_ok=True)):
            instances.write(instances.location(root, 120), value)
        with patch.object(carried, "STACK_CONTRACT", str(base / "stack-{}.json")), \
                patch.object(carried, "CLUSTER", base / "cluster"), \
                patch.object(carried, "mapped_root", return_value=(os.getuid(), os.getgid())), \
                patch.object(carried, "configuration", return_value=config(APP)), \
                patch.object(carried, "running_pid", return_value=123), \
                patch.object(carried, "container_root", return_value=contextlib.nullcontext(rootfs)):
            self.assertEqual(carried.carry(root, 120, mount_stopped=False), "carried")
            self.assertNotIn("member-secret", json.dumps(carried.read_copy(rootfs)))
            self.assertIn("member-secret", json.dumps(carried.read_cluster(120)))
            # The projection it wrote is recognised as current afterwards.
            self.assertEqual(carried.carry(root, 120, mount_stopped=False), "current")


if __name__ == "__main__":
    unittest.main()
