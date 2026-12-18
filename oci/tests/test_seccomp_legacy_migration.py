"""A relaxed seccomp profile kept in the folder of one node moves to the folder every node reads."""

import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_carried_record
import oci_instances as instances
import oci_runtime_settings as runtime_settings

VMID = 120
IDENTITY = "11111111-1111-4111-8111-111111111111"


class LegacySeccompMigration(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.registry = base / "instances"
        self.nodes = base / "nodes"
        self.configs = self.nodes / "pve1" / "lxc"
        self.shared = base / "proxmenux"
        self.locks = base / "lock"
        self.configs.mkdir(parents=True)
        self.starting = None
        self.legacy = self.configs / f"{VMID}.proxmenux-seccomp"
        self.cluster = self.shared / f"{VMID}.seccomp"
        self.api = {"lxc": [["lxc.seccomp.profile", str(self.legacy)]]}
        for target, name, value in (
                (runtime_settings, "LOCAL_CONFIGS", self.configs),
                (runtime_settings, "GUEST_CONFIGS", self.nodes),
                (runtime_settings, "PVE_LOCKS", self.locks),
                (runtime_settings, "PVE_LOCK_WAIT", 0.2),
                (instances, "watchdog_start", lambda vmids: self.starting),
                (runtime_settings, "seccomp_path", lambda vmid: self.configs / f"{int(vmid)}.proxmenux-seccomp"),
                (runtime_settings, "cluster_seccomp_path", lambda vmid: self.shared / f"{int(vmid)}.seccomp"),
                (instances, "command", self.command),
                (instances, "local_node", lambda: "pve1")):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(oci_carried_record, "carry")
        self.carry = patcher.start()
        self.addCleanup(patcher.stop)
        self.legacy.write_text(runtime_settings.SECCOMP_CONTENT)

    def live(self, path):
        return (f"arch: amd64\ndescription: proxmenux-instance={IDENTITY}\nhostname: app\n"
                f"lxc.seccomp.profile: {path}\nmemory: 512\n")

    def command(self, *args):
        if self.timeout:
            raise subprocess.TimeoutExpired(args, 300)
        if args[:2] == ("pct", "config"):
            text = (self.configs / f"{VMID}.conf").read_text().split("\n[", 1)[0]
            path = text.split("lxc.seccomp.profile: ", 1)[1].split("\n", 1)[0]
            return self.live(path).replace(IDENTITY, self.identity).encode()
        if args[:2] == ("pvesh", "get"):
            text = (self.configs / f"{VMID}.conf").read_text().split("\n[", 1)[0]
            path = text.split("lxc.seccomp.profile: ", 1)[1].split("\n", 1)[0]
            return json.dumps({"lxc": [["lxc.seccomp.profile", path]]}).encode()
        raise AssertionError(args)

    def install(self, snapshot=False, observed_path=None, profile="unconfined", api_matches=True, lock=""):
        self.identity = IDENTITY
        self.timeout = False
        snapshots = f"\n[before]\nlxc.seccomp.profile: {self.legacy}\nmemory: 512\n" if snapshot else ""
        (self.configs / f"{VMID}.conf").write_text(
            f"#proxmenux-instance={IDENTITY}\narch: amd64\nhostname: app\n{lock}"
            f"lxc.seccomp.profile: {self.legacy}\nmemory: 512\n" + snapshots)
        config = self.live(observed_path or self.legacy)
        api = json.dumps(self.api).encode() if api_matches else b'{"lxc": []}'
        record = {"schema_version": 1, "vmid": VMID, "installation_id": IDENTITY, "status": "installed",
                  "deployment": {"security": {"options": {"seccomp_profile": profile}}},
                  "observed": {"config": config, "config_sha256": hashlib.sha256(config.encode()).hexdigest(),
                               "api_config_sha256": instances.api_hash(api)}}
        instances.write(instances.location(self.registry, VMID), record)
        return record

    def record(self):
        return instances.read(self.registry, VMID)

    def conf(self):
        return (self.configs / f"{VMID}.conf").read_text()

    def test_the_configuration_and_the_record_move_together(self):
        self.install()
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [VMID])
        self.assertIn(f"lxc.seccomp.profile: {self.cluster}\n", self.conf())
        self.assertNotIn(str(self.legacy), self.conf())
        self.assertEqual(self.cluster.read_text(), runtime_settings.SECCOMP_CONTENT)
        self.assertFalse(self.legacy.exists())
        observed = self.record()["observed"]
        live = self.command("pct", "config", str(VMID))
        self.assertEqual(observed["config"].encode(), live)
        self.assertEqual(observed["config_sha256"], hashlib.sha256(live).hexdigest())
        self.assertEqual(observed["api_config_sha256"],
                         instances.api_hash(self.command("pvesh", "get", "/nodes/pve1/lxc/120/config")))
        # An edit in place: a restored container is still recognised as one.
        self.carry.assert_called_once_with(self.registry, VMID, mount_stopped=False)
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [])

    def test_a_snapshot_that_names_the_old_profile_keeps_it(self):
        self.install(snapshot=True)
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [VMID])
        current, snapshots = self.conf().split("\n[", 1)
        self.assertIn(str(self.cluster), current)
        self.assertIn(f"lxc.seccomp.profile: {self.legacy}", snapshots)
        self.assertTrue(self.legacy.exists())

    def test_a_configuration_changed_since_keeps_its_difference(self):
        self.install(api_matches=False)
        before = self.record()["observed"]["api_config_sha256"]
        runtime_settings.migrate_legacy_seccomp(self.registry)
        self.assertEqual(self.record()["observed"]["api_config_sha256"], before)

    def test_what_does_not_match_is_left_as_it_is(self):
        for options in ({"observed_path": "/elsewhere.seccomp"}, {"profile": None}):
            with self.subTest(options=options):
                record = self.install(**options)
                text = self.conf()
                self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [])
                self.assertEqual(self.conf(), text)
                self.assertEqual(self.record(), record)
                self.assertFalse(self.cluster.exists())
        record = self.install()
        self.identity = "22222222-2222-4222-8222-222222222222"
        text = self.conf()
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [])
        self.assertEqual(self.conf(), text)
        self.assertEqual(self.record(), record)

    def test_a_record_that_cannot_be_saved_leaves_the_configuration_as_it_was(self):
        record = self.install()
        text = self.conf()
        with patch.object(instances, "write", side_effect=OSError("read-only")):
            self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [])
        self.assertEqual(self.conf(), text)
        self.assertEqual(self.record(), record)
        self.assertTrue(self.legacy.exists())

    def assert_left_alone(self, record, text):
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [])
        self.assertEqual(self.conf(), text)
        self.assertEqual(self.record(), record)
        self.assertTrue(self.legacy.exists())

    def test_a_configuration_proxmox_has_locked_is_left_alone(self):
        record = self.install(lock="lock: backup\n")
        self.assert_left_alone(record, self.conf())

    def test_a_configuration_proxmox_is_changing_is_left_alone(self):
        record = self.install()
        self.locks.mkdir()
        with open(self.locks / f"pve-config-{VMID}.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assert_left_alone(record, self.conf())
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [VMID])

    def test_a_change_proxmox_wrote_meanwhile_is_kept(self):
        self.install()
        command = self.command

        def change_then_answer(*args):
            if args[:2] == ("pct", "config"):
                path = self.configs / f"{VMID}.conf"
                path.write_text(path.read_text().replace("memory: 512\n", "memory: 1024\n", 1))
            return command(*args)

        with patch.object(instances, "command", change_then_answer):
            self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [VMID])
        self.assertIn("memory: 1024\n", self.conf())
        self.assertIn(str(self.cluster), self.conf())

    def test_a_container_the_watchdog_is_starting_is_left_alone(self):
        record = self.install()
        self.starting = VMID
        self.assert_left_alone(record, self.conf())

    def test_a_copy_that_still_names_the_old_profile_keeps_it(self):
        self.install()
        other = self.nodes / "pve1" / "lxc" / "121.conf"
        other.write_text(f"arch: amd64\nlxc.seccomp.profile: {self.legacy}\n")
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [VMID])
        self.assertIn(str(self.cluster), self.conf())
        self.assertTrue(self.legacy.exists())

    def test_the_old_profile_goes_once_the_last_copy_is_gone(self):
        self.install()
        other = self.nodes / "pve1" / "lxc" / "121.conf"
        other.write_text(f"arch: amd64\nlxc.seccomp.profile: {self.legacy}\n")
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [VMID])
        self.assertTrue(self.legacy.exists())
        other.unlink()
        self.assertEqual(runtime_settings.migrate_legacy_seccomp(self.registry), [])
        self.assertFalse(self.legacy.exists())
        self.assertIn(str(self.cluster), self.conf())

    def test_an_old_profile_with_other_content_is_never_removed(self):
        self.install()
        other = self.nodes / "pve1" / "lxc" / "121.conf"
        other.write_text(f"arch: amd64\nlxc.seccomp.profile: {self.legacy}\n")
        runtime_settings.migrate_legacy_seccomp(self.registry)
        other.unlink()
        self.legacy.write_text("2\nallowlist\n")
        runtime_settings.migrate_legacy_seccomp(self.registry)
        self.assertTrue(self.legacy.exists())

    def test_a_command_that_times_out_is_tried_on_a_later_visit(self):
        record = self.install()
        self.timeout = True
        self.assert_left_alone(record, self.conf())

    def test_an_operation_in_progress_holds_it_back(self):
        self.install()
        with instances.locked(self.registry), self.assertRaises(BlockingIOError):
            runtime_settings.migrate_legacy_seccomp(self.registry)


class MigrationNeverBlocksTheOperation(unittest.TestCase):
    def test_a_failure_of_the_migration_is_not_the_operations(self):
        sys.path.insert(0, str(ROOT / "src"))
        from proxmenux_oci import management
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(instances, "ROOT", Path(folder)), \
                patch.object(runtime_settings, "migrate_legacy_seccomp",
                             side_effect=subprocess.TimeoutExpired(["pvesh"], 300)) as migrate:
            management._move_legacy_seccomp(ROOT)
        migrate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
