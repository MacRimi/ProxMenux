"""Audit regression fixtures. No host probes, daemon or production database."""
import json
import copy
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage/scripts"))
import audit_checks as engine
import audit_checks_pve as checks
import audit_store as store
import audit_policy


def evaluate(fn, ctx):
    result = fn(ctx)
    if result is not None:
        check = next(c for c in engine.registered_checks() if c.evaluate == fn)
        result = {**result, "classification": engine._classification_of(result, check)}
    return result


HEADER = "Volid Format Type Size VMID\n"


class Context:
    node = "fixture"
    lxc_configs = {101: "hostname: one\nunprivileged: 1\n", 102: "hostname: two\nunprivileged: 1\n"}
    qemu_configs = {}
    cluster_configs = {}
    vzdump_jobs = "vzdump: daily\n all 1\n schedule daily\n storage backups\n"
    pve_user_cfg = ""
    storages = [{"id": "backups", "type": "dir", "content": "backup"}]
    apt_sources = {}
    monitor_snapshot = {}
    storage_snapshot = {"rows": [], "source": "fixture", "collected_at": 123, "units": "bytes"}
    firewall_backend = {"backend": "iptables-nft", "usable": True, "issue": None, "tools": [], "modules": []}

    def __init__(self, **values):
        for key, value in type(self).__dict__.items():
            if not key.startswith("_") and not callable(value):
                setattr(self, key, copy.deepcopy(value))
        self.policy = audit_policy.Policy()
        self.responses = {}
        self.files = {}
        self.__dict__.update(values)

    def run(self, argv, **kwargs):
        if tuple(argv) in self.responses:
            return self.responses[tuple(argv)]
        if argv[:2] == ["pvesm", "list"]:
            return (0, HEADER)
        if argv == ["pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json"]:
            return (0, "[]")
        raise AssertionError(f"Unmocked probe: {argv}")

    def read(self, path, **kwargs):
        return self.files.get(str(path), "")


class CheckTests(unittest.TestCase):
    def backup(self, vmid=101, age=0):
        stamp = time.strftime("%Y_%m_%d-%H_%M_%S", time.localtime(time.time() - age))
        return f"backups:backup/vzdump-lxc-{vmid}-{stamp}.tar.zst zst backup 1024 {vmid}\n"

    def test_missing_second_backup_is_not_pass(self):
        ctx = Context(responses={("pvesm", "list", "backups"): (0, HEADER + self.backup())})
        result = evaluate(checks._last_backup_age, ctx)
        self.assertEqual(result["classification"], "warning")
        self.assertEqual(result["affected"][0]["vmid"], 102)

    def test_no_backups_is_not_not_applicable(self):
        self.assertEqual(evaluate(checks._last_backup_age, Context())["classification"], "warning")

    def test_no_storage_is_missing_backup(self):
        self.assertEqual(evaluate(checks._last_backup_age, Context(storages=[]))["classification"], "warning")

    def test_unreadable_destination_is_unknown_not_missing(self):
        ctx = Context(responses={("pvesm", "list", "backups"): (1, "offline")})
        result = evaluate(checks._last_backup_age, ctx)
        self.assertEqual(result["classification"], "unverified")
        self.assertEqual(result.get("affected", []), [])

    def test_bad_inventory_is_unknown(self):
        ctx = Context(responses={("pvesm", "list", "backups"): (0, "unexpected")})
        self.assertEqual(evaluate(checks._last_backup_age, ctx)["classification"], "unverified")

    def test_mixed_storage_host_archives_and_isos_not_guest_copies(self):
        ctx = Context(lxc_configs={101: ""}, responses={
            ("pvesm", "list", "backups"): (0, HEADER + self.backup() +
                "backups:iso/install.iso iso iso 100\n" +
                "backups:backup/hostcfg-daily-20260905_000000.tar.zst tar.zst backup 200\n")})
        result = evaluate(checks._last_backup_age, ctx)
        self.assertEqual(result["classification"], "conformant")
        self.assertFalse(result["incomplete"])
        self.assertIn("not counted", result["evidence"])

    def test_host_archive_listed_under_a_guest_number_is_not_a_copy(self):
        host = "backups:backup/hostcfg-pve-101-20260905_000000.tar.zst tar.zst backup 1024 101\n"
        ctx = Context(lxc_configs={101: ""}, responses={("pvesm", "list", "backups"): (0, HEADER + host)})
        result = evaluate(checks._last_backup_age, ctx)
        self.assertEqual(result["affected"][0]["reason_key"], "noStoredBackup")
        self.assertFalse(result["incomplete"])
        ctx.responses[("pvesm", "list", "backups")] = (0, HEADER + self.backup() + host)
        result = evaluate(checks._last_backup_age, ctx)
        self.assertEqual(result["classification"], "conformant")
        self.assertFalse(result["incomplete"])
        self.assertIn("hostcfg-pve-101", result["evidence"])

    def test_unknown_plugin_row_with_guest_number_is_not_a_missing_copy(self):
        row = "backups:backup/custom-101-20260905_000000.img img backup 1024 101\n"
        ctx = Context(lxc_configs={101: ""}, storages=[{"id": "backups", "type": "thirdparty", "content": "backup"}],
                      responses={("pvesm", "list", "backups"): (0, HEADER + row)})
        result = evaluate(checks._last_backup_age, ctx)
        self.assertEqual(result["classification"], "unverified")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result.get("affected", []), [])

    def test_backup_without_vmid_column_can_use_vzdump_identity(self):
        ctx = Context(lxc_configs={101: ""}, responses={
            ("pvesm", "list", "backups"): (0, HEADER + self.backup().rsplit(" ", 1)[0] + "\n")})
        self.assertEqual(evaluate(checks._last_backup_age, ctx)["classification"], "conformant")

    def test_daily_job_older_than_two_days_is_stale(self):
        ctx = Context(lxc_configs={101: ""}, responses={
            ("pvesm", "list", "backups"): (0, HEADER + self.backup(age=2 * 86400))})
        self.assertEqual(evaluate(checks._last_backup_age, ctx)["classification"], "warning")

    def test_unsupported_schedule_is_explicit(self):
        self.assertIsNone(checks._schedule_age_limit("mon..fri */2:00"))
        self.assertIsNone(checks._schedule_age_limit("99:99"))

    def test_job_on_other_node_does_not_cover_local_guest(self):
        ctx = Context(vzdump_jobs="vzdump: remote\n all 1\n node other\n")
        self.assertEqual(evaluate(checks._guest_coverage, ctx)["classification"], "observation")

    def test_disabled_destination_is_not_probed(self):
        ctx = Context(storages=[{"id": "disabled", "type": "dir", "content": "backup", "disable": "1"}])
        self.assertIsNone(evaluate(checks._destination_reachable, ctx))

    def test_all_storage_types_and_dependencies(self):
        storages = [{"id": t, "type": t, "content": "images"} for t in
                    ("dir", "zfspool", "lvmthin", "nfs", "cifs", "iscsi", "pbs")]
        ctx = Context(storages=storages, lxc_configs={101: "rootfs: nfs:101/disk.raw\n"},
                      qemu_configs={200: "scsi0: iscsi:volume\n[old]\nscsi1: cifs:old\n"},
                      storage_snapshot={"rows": [{"name": s["id"], "node": "fixture",
                          "status": "available", "total": 100, "used": 20} for s in storages]})
        ctx.run = lambda argv, **kw: (0, "[]") if argv == ["pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json"] else self.fail("storage check must not probe remote storage")
        result = evaluate(checks._destination_reachable, ctx)
        self.assertEqual(result["classification"], "conformant")
        self.assertEqual(result["summary_params"]["total"], 7)
        rows = {r["storage"]: r for r in result["observations"]}
        self.assertEqual(rows["nfs"]["dependencies"][0]["vmid"], 101)
        self.assertEqual(rows["iscsi"]["dependencies"][0]["vmid"], 200)
        self.assertEqual(rows["cifs"]["dependencies"], [])

    def test_storage_missing_metadata_is_unknown(self):
        self.assertEqual(evaluate(checks._destination_reachable, Context())["classification"], "unverified")

    def test_cached_missing_resource_is_not_confirmed_outage(self):
        ctx = Context(storage_snapshot={"rows": [{"name": "backups", "node": "fixture",
                       "status": "error", "status_detail": "not_found"}]})
        self.assertEqual(evaluate(checks._destination_reachable, ctx)["classification"], "unverified")

    def test_pbs_unknown_capacity_not_full_or_failed(self):
        ctx = Context(storage_snapshot={"rows": [{"name": "backups", "node": "fixture",
                       "status": "namespace_restricted", "total": 0, "used": 0}]})
        result = evaluate(checks._destination_reachable, ctx)
        self.assertEqual(result["classification"], "conformant")
        self.assertFalse(result["observations"][0]["capacity_known"])

    def test_unavailable_and_full_network_storage(self):
        ctx = Context(storages=[{"id": "nas", "type": "nfs", "content": "images"}],
                      storage_snapshot={"rows": [{"name": "nas", "node": "fixture",
                           "status": "available", "total": 100, "used": 95}]})
        self.assertEqual(evaluate(checks._destination_reachable, ctx)["classification"], "warning")
        ctx.storage_snapshot["rows"][0]["status"] = "unavailable"
        self.assertEqual(evaluate(checks._destination_reachable, ctx)["classification"], "warning")

    def test_storage_credentials_not_in_evidence(self):
        ctx = Context(storages=[{"id": "nas", "type": "cifs", "password": "SECRET",
                                "username": "PRIVATE", "content": "images"}])
        result = evaluate(checks._destination_reachable, ctx)
        self.assertNotIn("SECRET", result["evidence"])
        self.assertNotIn("PRIVATE", result["evidence"])

    def test_other_node_storage_never_assessed(self):
        ctx = Context(storages=[{"id": "remote", "type": "pbs", "nodes": "other"}])
        self.assertIsNone(evaluate(checks._destination_reachable, ctx))

    def pbs_snapshot(self, storage, age=0):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age))
        return f"{storage}:backup/ct/101/{stamp} pbs-ct backup 1024 101\n"

    def two_destinations(self):
        return Context(lxc_configs={101: ""}, storages=[
            {"id": name, "type": "pbs", "content": "backup"} for name in ("backups", "second")],
            vzdump_jobs="vzdump: first\n all 1\n storage backups\n schedule daily\nvzdump: second\n all 1\n storage second\n schedule weekly\n",
            responses={("pvesm", "list", "backups"): (0, HEADER + self.pbs_snapshot("backups"))})

    def test_recent_pbs_cannot_mask_missing_second_destination(self):
        result = evaluate(checks._last_backup_age, self.two_destinations())
        self.assertEqual(result["classification"], "warning")
        self.assertEqual(result["affected"][0]["storage"], "second")
        self.assertEqual(result["summary_params"]["total"], 2)

    def test_second_pbs_failure_does_not_claim_missing_copy(self):
        ctx = self.two_destinations()
        ctx.responses[("pvesm", "list", "second")] = (1, "offline")
        result = evaluate(checks._last_backup_age, ctx)
        self.assertEqual(result["classification"], "unverified")
        self.assertEqual(result.get("affected", []), [])

    def test_each_destination_has_own_schedule(self):
        ctx = self.two_destinations()
        ctx.responses[("pvesm", "list", "second")] = (0, HEADER + self.pbs_snapshot("second", age=3 * 86400))
        self.assertEqual(evaluate(checks._last_backup_age, ctx)["classification"], "conformant")
        ctx.responses[("pvesm", "list", "second")] = (0, HEADER + self.pbs_snapshot("second", age=11 * 86400))
        self.assertEqual(evaluate(checks._last_backup_age, ctx)["affected"][0]["storage"], "second")

    def test_missing_target_configuration_is_reported(self):
        ctx = self.two_destinations()
        ctx.storages = ctx.storages[:1]
        self.assertEqual(evaluate(checks._last_backup_age, ctx)["affected"][0]["storage"], "second")

    def test_failure_elsewhere_does_not_hide_missing_expected_copy(self):
        ctx = self.two_destinations()
        ctx.responses[("pvesm", "list", "backups")] = (1, "offline")
        result = evaluate(checks._last_backup_age, ctx)
        self.assertEqual(result["classification"], "warning")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["affected"][0]["storage"], "second")

    def test_templates_are_not_missing_backups(self):
        ctx = Context(lxc_configs={101: "template: 1\n"})
        self.assertIsNone(evaluate(checks._guest_coverage, ctx))
        self.assertIsNone(evaluate(checks._last_backup_age, ctx))

    def test_bind_mount_and_backup_zero_are_reported(self):
        ctx = Context(lxc_configs={101: "rootfs: local:vm-101-disk-0\nmp0: /data,mp=/data,backup=1\nmp1: local:vm-101-disk-1,mp=/x,backup=0\n"})
        result = evaluate(checks._guest_coverage, ctx)
        self.assertEqual(result["summary_key"], "excludedData")
        self.assertEqual(len(result["affected"]), 2)

    def test_backup_flags_follow_pve_booleans_and_volume_defaults(self):
        for flag, included in (("1", True), ("YES", True), ("true", True), ("On", True),
                               ("0", False), ("no", False), ("False", False), ("OFF", False)):
            with self.subTest(flag=flag):
                result = evaluate(checks._guest_coverage, Context(
                    lxc_configs={101: f"mp0: local:data,mp=/demo,backup={flag}\n"},
                    qemu_configs={102: f"scsi0: local:vm,backup={flag}\n"}))
                self.assertEqual(result["summary_key"], "covered" if included else "excludedData")
                self.assertEqual([row["volume"] for row in result.get("affected", [])],
                                 [] if included else ["mp0", "scsi0"])
        ctx = Context(lxc_configs={101: "rootfs: local:root\nmp0: local:data,mp=/demo\n"},
                      qemu_configs={102: "virtio0: local:vm\nide2: local:cd,media=cdrom,backup=no\n"})
        self.assertEqual([row["volume"] for row in checks._backup_exclusions(ctx)], ["mp0"])

    def test_mount_sources_and_efi_exclusions_use_active_configuration(self):
        ctx = Context(lxc_configs={101: "mp0: volume=/srv/bind,mp=/data,backup=1\n"
                                         "mp1: mp=/disk,volume=/dev/demo,backup=yes\n"
                                         "mp2: mp=/docs,backup=1,volume=local:docs\n"
                                         "mp3: mp=/test,/srv/test,backup=1\n"},
                      qemu_configs={102: "bios: seabios\nefidisk0: local:efi\n"
                                          "scsi1: backup=no,volume=local:data\n[snapshot]\nbios: ovmf\n",
                                    103: "efidisk0: local:efi2\n",
                                    104: "bios: ovmf\nefidisk0: local:efi3\n[PENDING]\nbios: seabios\n"})
        result = evaluate(checks._guest_coverage, ctx)
        self.assertEqual([(row["vmid"], row["volume"], row["source"]) for row in result["affected"]],
                         [(101, "mp0", "/srv/bind"), (101, "mp1", "/dev/demo"), (101, "mp3", "/srv/test"),
                          (102, "efidisk0", "local:efi"), (102, "scsi1", "local:data"), (103, "efidisk0", "local:efi2")])

    def test_old_snapshot_cannot_override_current_privileged_state(self):
        ctx = Context(lxc_configs={101: "unprivileged: 0\n[old]\nunprivileged: 1\n"})
        self.assertEqual(evaluate(checks._privileged_containers, ctx)["classification"], "observation")

    def test_agent_options_order(self):
        ctx = Context(qemu_configs={101: "agent: fstrim_cloned_disks=1,enabled=1\n"})
        self.assertEqual(evaluate(checks._qemu_without_agent, ctx)["classification"], "conformant")

    def test_disabled_deb822_is_not_enterprise_enabled(self):
        ctx = Context(apt_sources={"pve.sources": "Types: deb\nURIs: https://enterprise.proxmox.com/debian/pve\nEnabled: no\n"})
        self.assertEqual(evaluate(checks._enterprise_repo, ctx)["classification"], "observation")

    def test_orphan_inventory_failure_cannot_pass(self):
        ctx = Context(storages=[{"id": "local", "type": "dir", "content": "images"}],
                      responses={("pvesm", "list", "local"): (1, "offline")})
        self.assertEqual(evaluate(checks._orphaned_volumes, ctx)["classification"], "unverified")

    def test_unreferenced_volume_with_existing_vmid_is_candidate(self):
        ctx = Context(storages=[{"id": "local", "type": "dir", "content": "images"}],
                      responses={("pvesm", "list", "local"): (0, HEADER + "local:101/vm-101-disk-9.raw raw images 1 101\n")})
        self.assertEqual(evaluate(checks._orphaned_volumes, ctx)["classification"], "observation")

    def test_unused_snapshot_and_template_base_are_protected(self):
        ctx = Context(lxc_configs={}, qemu_configs={101: "unused0: local:vm-101-disk-0\n[old]\nscsi0: local:vm-101-disk-1\n"},
                      storages=[{"id": "local", "type": "lvmthin", "content": "images"}], responses={
                          ("pvesm", "list", "local"): (0, HEADER +
                              "local:vm-101-disk-0 raw images 1 101\nlocal:vm-101-disk-1 raw images 1 101\nlocal:base-999-disk-0 raw images 1 999\n")})
        self.assertEqual(evaluate(checks._orphaned_volumes, ctx)["classification"], "conformant")

    def test_orphan_on_guestless_host(self):
        ctx = Context(lxc_configs={}, storages=[{"id": "local", "type": "dir", "content": "images"}],
                      responses={("pvesm", "list", "local"): (0, HEADER + "local:101/vm-101-disk-0.raw raw images 1 101\n")})
        self.assertEqual(evaluate(checks._orphaned_volumes, ctx)["classification"], "observation")

    def scrub_context(self, scan):
        ctx = Context(responses={("zpool", "list", "-H", "-o", "name"): (0, "tank\n"),
                                  ("zpool", "status", "tank"): (0, "  scan: " + scan)})
        return ctx

    @patch.object(Path, "exists", return_value=True)
    def test_resilver_is_not_scrub(self, _):
        ctx = self.scrub_context("resilvered 1G in 1h on " + time.ctime())
        self.assertEqual(evaluate(checks._zfs_scrub_age, ctx)["classification"], "unverified")

    @patch.object(Path, "exists", return_value=True)
    def test_one_never_scrubbed_pool_is_not_hidden(self, _):
        ctx = self.scrub_context("scrub repaired 0B in 1h with 0 errors on " + time.ctime())
        ctx.responses[("zpool", "list", "-H", "-o", "name")] = (0, "tank\nother\n")
        ctx.responses[("zpool", "status", "other")] = (0, "scan: none requested")
        self.assertEqual(evaluate(checks._zfs_scrub_age, ctx)["classification"], "warning")

    def test_storage_inherited_retention(self):
        ctx = Context(storages=[{"id": "backups", "type": "dir", "content": "backup", "prune-backups": "keep-last=7"}])
        self.assertEqual(evaluate(checks._retention_defined, ctx)["classification"], "conformant")

    def test_pbs_remote_retention_is_not_declared_absent(self):
        ctx = Context(storages=[{"id": "backups", "type": "pbs", "content": "backup"}])
        self.assertEqual(evaluate(checks._retention_defined, ctx)["classification"], "observation")

    def test_firewall_default_host_enable(self):
        ctx = Context(files={"/etc/pve/firewall/cluster.fw": "[OPTIONS]\nenable: 1\n"})
        self.assertEqual(evaluate(checks._host_firewall, ctx)["classification"], "conformant")

    def test_firewall_timed_preview_and_node_override(self):
        ctx = Context(files={"/etc/pve/firewall/cluster.fw": "[OPTIONS]\nenable: 940\n"})
        with patch("time.time", return_value=1000.9):
            self.assertEqual(evaluate(checks._host_firewall, ctx)["summary_key"], "bothEnabled")
            ctx.files["/etc/pve/nodes/fixture/host.fw"] = "[OPTIONS]\nenable: 1\nENABLE: 0\n"
            self.assertEqual(evaluate(checks._host_firewall, ctx)["summary_key"], "nodeOff")
        with patch("time.time", return_value=1001):
            self.assertEqual(evaluate(checks._host_firewall, ctx)["summary_key"], "datacenterOff")

    def test_firewall_that_cannot_apply_rules_is_not_conformant(self):
        backend = {"backend": "iptables-legacy", "usable": False, "issue": "missing_kernel_modules",
                   "tools": ["iptables", "ip6tables"], "modules": ["ip_tables", "ip6_tables"]}
        ctx = Context(files={"/etc/pve/firewall/cluster.fw": "[OPTIONS]\nenable: 1\n"}, firewall_backend=backend)
        result = evaluate(checks._host_firewall, ctx)
        self.assertEqual((result["classification"], result["summary_key"]), ("warning", "backendCannotApply"))
        self.assertIn("ip6tables (ip6_tables)", result["evidence"])
        # A firewall switched off is judged as before, whatever the kernel.
        ctx = Context(firewall_backend=backend)
        self.assertEqual(evaluate(checks._host_firewall, ctx)["summary_key"], "datacenterOff")

    def test_firewall_other_section_not_an_enable_option(self):
        ctx = Context(files={"/etc/pve/firewall/cluster.fw": "[RULES]\nenable: 1\n"})
        self.assertEqual(evaluate(checks._host_firewall, ctx)["classification"], "observation")

    def test_no_smart_cache_does_not_start_smartctl(self):
        ctx = Context()
        ctx.run = lambda *a, **kw: self.fail("must not run any disk command")
        self.assertEqual(evaluate(checks._disk_service_life, ctx)["classification"], "unverified")

    def test_ha_managed_guest_does_not_need_onboot(self):
        ctx = Context(lxc_configs={101: "onboot: 0\n"}, files={"/etc/pve/ha/resources.cfg": "ct: 101\n state started\n"})
        self.assertEqual(evaluate(checks._autostart, ctx)["classification"], "conformant")

    def test_legacy_jobs_parse_without_execution(self):
        jobs = checks._parse_vzdump_jobs("0 2 * * * root /usr/sbin/vzdump 101 102 --storage backups --all 0\n")
        self.assertEqual(jobs[0]["vmid"], "101 102")
        self.assertEqual(jobs[0]["storage"], "backups")

    def test_another_job_type_ends_vzdump_section(self):
        jobs = checks._parse_vzdump_jobs("vzdump: a\n all 1\nother: b\n enabled 0\n")
        self.assertNotIn("enabled", jobs[0])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(store, "DB_PATH", Path(self.temp.name) / "audit.db")
        self.db_patch.start()
        pve = patch.object(engine.audit_vm.pve_mirror, "PVE_DIR", self.temp.name)
        pve.start()
        self.addCleanup(pve.stop)
        store._schema_ready = False
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(lambda: setattr(store, "_schema_ready", False))

    def finding(self, objects=None, state="warn"):
        f = {"check_id": "guests.test", "area": "guests", "severity": "WARNING", "state": state,
             "raw_state": state, "classification": store.classification_of(state, "WARNING"),
             "raw_classification": store.classification_of(state, "WARNING"), "affected": objects or [{"vmid": 101}], "check_version": 2, "host": "fixture"}
        f["scope"] = store.finding_scope(f)
        return f

    def recorded(self, f):
        run = store.start_run("full")
        store.record_findings(run, [f])
        store.finish_run(run, checks_total=1)
        return run

    def test_backup_comparison_surfaces_new_exclusions_even_if_the_count_does_not_change(self):
        def record(ct="", vm="", **override):
            result = evaluate(checks._guest_coverage, Context(
                lxc_configs={101: "rootfs: local:root\n" + ct},
                qemu_configs={102: "scsi0: local:os\n" + vm}))
            return self.recorded({**self.finding(), "check_id": "backup.guest_coverage",
                                  "area": "backup", "affected": [], **result, **override})

        def delta(a, b):
            return engine.compare_runs(a, b).get("backup_exclusions", [])

        base = record()
        old = record("mp1: local:data,mp=/demo,backup=0\n")
        ct = "mp0: /private/test,mp=/demo,backup=1\n"
        vm = "scsi1: local:data,backup=0\nide2: local:cd,media=cdrom,backup=0\n"
        current = record(ct, vm)
        expected = [{"type": "lxc", "vmid": 101, "volume": "mp0"},
                    {"type": "qemu", "vmid": 102, "volume": "scsi1"}]
        self.assertEqual(delta(base, current), expected)
        self.assertEqual(delta(old, record(ct)), expected[:1])
        self.assertEqual(delta(current, record(ct, vm)), [])
        self.assertEqual(delta(current, record(ct.replace("test", "new"), vm)), expected[:1])
        included = record("mp0: local:data,mp=/demo,backup=1\n[old]\n" + ct, "scsi1: local:data\n")
        self.assertEqual(delta(current, included), [])
        self.assertEqual(delta(included, current), expected)
        reordered = record("mp0: mp=/demo,volume=/private/test,backup=yes\n",
                           "scsi1: backup=off,file=local:data\n")
        self.assertEqual(delta(current, reordered), [])
        previous = record(ct, vm, affected=[
            dict(expected[0], reason_key="dataExcludedFromBackup", source="volume=/private/test"),
            dict(expected[1], reason_key="dataExcludedFromBackup", source="file=local:data")])
        self.assertEqual(delta(previous, reordered), [])
        efi = record(vm="efidisk0: local:efi\n")
        firmware = record(vm="efidisk0: local:efi\nbios: ovmf\n")
        self.assertEqual(delta(firmware, efi), [{"type": "qemu", "vmid": 102, "volume": "efidisk0"}])
        self.assertEqual(delta(efi, firmware), [])
        self.assertEqual(delta(efi, current), expected)
        for kwargs in ({"incomplete": True}, {"host": "different"}, {"summary_key": "noJobs"},
                       {"summary_key": "evaluationFailed"}, {"affected": ["bad"]},
                       {"affected": []}, {"summary_params": {"count": 2}}, {"summary_key": "covered"},
                       {"affected": [{"reason_key": "dataExcludedFromBackup", "volume": "bad"}]}):
            unknown = record(ct, **kwargs)
            self.assertEqual(delta(unknown, current), [])
            self.assertEqual(delta(base, unknown), [])

    def test_accept_and_revoke_immediate_without_mutating_history(self):
        f = self.finding()
        run = self.recorded(f)
        store.accept_risk(f["check_id"], "lab", "operator", scope=f["scope"])
        self.assertEqual(store.effective_findings(run)[0]["state"], "accepted")
        self.assertEqual(store.get_findings(run)[0]["state"], "warn")
        store.revoke_risk(f["check_id"], "operator")
        self.assertEqual(store.effective_findings(run)[0]["state"], "warn")
        self.assertEqual(len(store.exception_history()), 2)

    def test_acceptance_does_not_extend_to_new_guest(self):
        f = self.finding()
        self.recorded(f)
        store.accept_risk(f["check_id"], "lab", "operator", scope=f["scope"])
        newer = self.recorded(self.finding([{"vmid": 101}, {"vmid": 102}]))
        self.assertEqual(store.effective_findings(newer)[0]["state"], "warn")

    def test_expiry_is_effective_without_new_scan(self):
        f = self.finding()
        run = self.recorded(f)
        expiry = int(time.time()) + 60
        store.accept_risk(f["check_id"], "lab", "operator", expiry, scope=f["scope"])
        with patch.object(store.time, "time", return_value=expiry + 1):
            self.assertEqual(store.effective_findings(run)[0]["state"], "warn")

    def test_accepted_snapshot_survives_revocation(self):
        f = self.finding()
        store.accept_risk(f["check_id"], "lab", "operator", scope=f["scope"])
        f.update(decision=store.DECISION_ACCEPTED, exception=store.active_exceptions()[f["check_id"]])
        run = self.recorded(f)
        store.revoke_risk(f["check_id"])
        self.assertEqual(store.get_findings(run)[0]["exception"]["reason"], "lab")
        self.assertEqual(store.effective_findings(run)[0]["state"], "warn")

    def test_scope_ignores_age_but_not_rule_or_severity(self):
        a = self.finding([{"vmid": 101, "days": 40}])
        b = self.finding([{"vmid": 101, "days": 41}])
        self.assertEqual(a["scope"], b["scope"])
        b["check_version"] = 3
        self.assertNotEqual(a["scope"], store.finding_scope(b))

    def test_new_failure_visible_instead_of_old_complete_run(self):
        self.recorded(self.finding())
        run = store.start_run("full")
        store.finish_run(run, checks_total=0, error="interrupted")
        self.assertEqual(store.latest_run()["run_id"], run)

    def test_no_false_resolved_when_collection_failed(self):
        before = self.recorded(self.finding())
        after = self.recorded(self.finding(state="unknown"))
        result = engine.compare_runs(before, after)
        self.assertEqual(result["resolved"], [])
        self.assertEqual(len(result["unverified"]), 1)

    def test_acceptance_is_not_resolution_and_class_changes_are_visible(self):
        before = self.recorded(self.finding())
        accepted = self.finding()
        accepted['decision'] = store.DECISION_ACCEPTED
        after = self.recorded(accepted)
        result = engine.compare_runs(before, after)
        self.assertEqual(len(result['accepted']), 1)
        self.assertFalse(result['resolved'])
        critical = self.finding()
        critical.update(classification='critical', raw_classification='critical')
        changed = self.recorded(critical)
        worse = engine.compare_runs(before, changed)
        self.assertEqual(worse['new'], [])
        self.assertEqual(worse['resolved'], [])
        self.assertEqual(len(worse['worse']), 1)
        self.assertEqual(worse['worse'][0]['classification'], 'critical')
        self.assertEqual(worse['worse'][0]['previous_classification'], 'warning')
        self.assertEqual(worse['worse'][0]['previous_affected'], 1)
        self.assertEqual(worse['worse'][0]['affected_count'], 1)
        self.assertEqual(worse['better'], [])
        better = engine.compare_runs(changed, before)
        self.assertEqual(better['new'], [])
        self.assertEqual(better['resolved'], [])
        self.assertEqual(len(better['better']), 1)
        self.assertEqual(better['better'][0]['classification'], 'warning')
        self.assertEqual(better['better'][0]['previous_classification'], 'critical')
        self.assertEqual(better['better'][0]['previous_affected'], 1)
        self.assertEqual(better['better'][0]['affected_count'], 1)
        self.assertEqual(better['worse'], [])

    def test_new_failure_and_verified_resolution_stay_distinct(self):
        conformant = self.recorded(self.finding(state='pass'))
        warning = self.recorded(self.finding())
        new = engine.compare_runs(conformant, warning)
        self.assertEqual(len(new['new']), 1)
        self.assertEqual(new['new'][0]['classification'], 'warning')
        self.assertEqual(new['resolved'], [])
        self.assertEqual(new['unverified'], [])
        resolved = engine.compare_runs(warning, conformant)
        self.assertEqual(len(resolved['resolved']), 1)
        self.assertEqual(resolved['resolved'][0]['classification'], 'conformant')
        self.assertEqual(resolved['new'], [])
        self.assertEqual(resolved['unverified'], [])

    def test_activity_is_scoped_to_the_selected_assessment(self):
        audit = engine.audit_lxc
        selected = [c for c in engine.registered_checks() if c.check_id in audit.CHECKS]
        targets = [{"vmid": 101, "identity": "a" * 64, "tls": True},
                   {"vmid": 102, "identity": "b" * 64}]

        def inspect(ctx, vmid, identity, observations):
            self.assertEqual(ctx.lxc_tls, {101})
            if vmid == 101:
                observations["101"] = {"kills": 1, "tls": None}
            return {}

        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                audit, "_inspect", side_effect=inspect) as probe:
            run = engine.run_assessment("full", lxc_targets=targets)
            metadata = store.get_run(run)["metadata"]
            self.assertEqual(metadata["lxc_activity"], {"101": {"kills": 1, "tls": None}, "102": None})
            self.assertIn("TLS", metadata["scope"])
            without = engine.run_assessment("full")
            self.assertNotIn("lxc_activity", store.get_run(without)["metadata"])
            self.assertEqual(probe.call_count, 2)

    def test_vm_ssh_policy_only_returns_a_category_and_agrees_with_lxc(self):
        import subprocess
        *command, script = engine.audit_vm._SSH_ROOT
        with tempfile.TemporaryDirectory() as root:
            for name in ("/usr/bin/dpkg-query", "/usr/sbin/sshd"):
                self.assertIn(name, script)
                tool = Path(root) / Path(name).name
                tool.write_text("#!/bin/sh\necho 'private diagnostic' >&2\ncat " + tool.name
                                + ".out || exit 1\ntest ! -f " + tool.name + ".failed\n")
                tool.chmod(0o700)
                script = script.replace(name, "./" + tool.name)

            def probe(packages, config="", expected=None):
                (Path(root) / "dpkg-query.out").write_text(packages)
                (Path(root) / "sshd.out").write_text("banner private\n" + config)
                result = subprocess.run([*command, script], cwd=root, capture_output=True, text=True, timeout=3)
                self.assertFalse(result.stderr)
                self.assertEqual(result.returncode == 0, expected is not None)
                self.assertEqual(result.stdout, expected + "\n" if expected else "")

            dpkg = "installed dpkg\n"
            installed = dpkg + "installed openssh-server\n"
            for value in ("yes", "no", "without-password", "prohibit-password", "forced-commands-only"):
                text = "permitrootlogin " + value + "\n"
                state = engine.audit_lxc._ssh_root(text)
                probe(installed, text, "enabled" if state == "lxcSshRootYes" else state)
            for text in ("", "permitrootlogin yes", "permitrootlogin invalid\n", "permitrootlogin no\n" * 2):
                probe(installed, text)
            (Path(root) / "sshd.failed").touch()
            probe(installed, "permitrootlogin no\n")
            probe(dpkg, expected="absent")
            probe(dpkg + "config-files openssh-server\n", expected="absent")
            for packages in ("", "broken\n", dpkg + "half-installed openssh-server\n", dpkg + "invalid apt\n"):
                probe(packages)
            (Path(root) / "dpkg-query.failed").touch()
            probe(dpkg)

    def test_guest_ssh_summary_counts_only_openssh_failure_records(self):
        import subprocess
        *command, script = engine.audit_lxc._SSH_FAILURES
        self.assertIn("'/usr/bin/journalctl'", script)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "journalctl"
            path.write_text("""#!/bin/sh
echo "private diagnostic" >&2
case " $* " in
    *" --boot=0 "*) ;;
    *) exit 1 ;;
esac
case "$*" in
    *--output-fields=_BOOT_ID*) exec cat boot ;;
    *--since=-24h*--reverse*--lines=201*--output=export*--output-fields=MESSAGE*"-t sshd -t sshd-session -t sshd-auth"*)
        cat journal
        test ! -f failed ;;
    *) exit 1 ;;
esac
""")
            path.chmod(0o700)

            def read(data, ok=True):
                (Path(root) / "journal").write_text(data)
                result = subprocess.run([*command, script.replace("'/usr/bin/journalctl'", "'./journalctl'")],
                                        cwd=root, capture_output=True, text=True, timeout=3)
                self.assertEqual(result.returncode == 0, ok)
                self.assertFalse(result.stderr)
                if not ok:
                    self.assertFalse(result.stdout)
                return result.stdout

            def record(message):
                return f"__CURSOR=test\n_MESSAGE_ID=123\nMESSAGE={message}\n\n"

            read("", ok=False)  # No readable journal.
            (Path(root) / "boot").write_text("a" * 32 + "\n")
            self.assertEqual(read(""), "0 0\n")
            failed = record("Failed password for invalid user private from 192.0.2.1 port 42 ssh2")
            accepted = record("Accepted publickey for private from 192.0.2.1 port 42 ssh2")
            related = record("Invalid user private") + record("pam_unix(sshd:auth): authentication failure")
            self.assertEqual(read(related + failed + accepted), "1 4\n")
            self.assertEqual(read(accepted * 200 + failed), "0 201\n")
            self.assertEqual(read(failed + accepted * 200), "1 201\n")
            for bad in (failed[:-1], failed.replace("MESSAGE=", "MESSAGE\n"), "private\n",
                        accepted * 202, record("failure\nMESSAGE=Failed password for X")):
                read(bad, ok=False)
            (Path(root) / "failed").touch()
            read(accepted, ok=False)

    def test_persisted_ssh_counts_never_turn_partial_logs_into_a_complete_result(self):
        from io import StringIO

        audit = engine.audit_lxc
        selected = [c for c in engine.registered_checks() if c.check_id == audit.SSH_FAILURES]
        targets = [{"vmid": i, "identity": "a" * 64} for i in (101, 102)]
        absent = {audit.SSH_FAILURES: "absent"}
        sample = {audit.SSH_FAILURES: (1, 201)}
        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                audit, "_inspect", side_effect=[sample, absent, absent, absent,
                                               audit.native.ProbeError("PRIVATE"), absent]):
            with self.assertNoLogs(), patch("sys.stdout", new_callable=StringIO) as out, patch(
                    "sys.stderr", new_callable=StringIO) as err:
                partial, missing, failed = [engine.run_assessment("full", lxc_targets=targets) for _ in range(3)]
        self.assertNotIn("PRIVATE", out.getvalue() + err.getvalue())
        finding, = store.get_findings(partial)
        self.assertTrue(finding["incomplete"])
        self.assertEqual(finding["classification"], "unverified")
        self.assertEqual(finding["affected"][0]["classification"], "observation")
        self.assertEqual(finding["affected"][0]["reason_key"], "lxcSshFailures")
        self.assertEqual(finding["summary_params"], {"selected": "101", "found": 1,
                         "counts": "101 (1/200)", "unread": 1})
        self.assertEqual(store.get_findings(missing)[0]["classification"], "not_applicable")
        self.assertEqual(store.get_findings(failed)[0]["classification"], "unverified")
        self.assertNotIn("PRIVATE", json.dumps(store.get_findings(failed)))
        self.assertNotIn("PRIVATE", json.dumps(store.get_run(failed)))

    def test_optional_access_files_never_export_names_or_lines(self):
        import subprocess
        *command, script = engine.audit_lxc._ACCESS
        script = script.replace("'/root", "'fixture/root").replace("'/etc", "'fixture/etc")
        with tempfile.TemporaryDirectory() as root:
            keys = Path(root) / "fixture/root/.ssh/authorized_keys"
            drop = Path(root) / "fixture/etc/sudoers.d"
            keys.parent.mkdir(parents=True)
            drop.mkdir(parents=True)
            def run():
                result = subprocess.run([*command, script], cwd=root, capture_output=True, text=True, timeout=4)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                return result.stdout
            self.assertEqual(run(), "0\n0\n")
            keys.write_text("   # private\n\n")
            (drop / "ignored.bak").write_text("private NOPASSWD: ALL\n")
            (drop.parent / "sudoers").write_text("# NOPASSWD: ALL\n")
            self.assertEqual(run(), "0\n0\n")
            keys.write_text("ssh-ed25519 private\n")
            rule = drop / "demo"
            rule.write_text("private ALL=(ALL) NOPASSWD: ALL\n")
            self.assertEqual(run(), "1\n1\n")
            # In sudoers "#" followed by digits is a numeric ID.
            for text, found in (("#1000 ALL=(ALL) NOPASSWD: ALL", 1), ("%#100 ALL=(ALL:ALL) NOPASSWD:ALL", 1),
                                ("bob ALL=(#0) NOPASSWD: ALL", 1), ("# 1000 ALL=(ALL) NOPASSWD: ALL", 0),
                                ("bob ALL=(ALL) ALL # NOPASSWD: ALL", 0)):
                rule.write_text(text + "\n")
                self.assertEqual(run(), f"1\n{found}\n", text)
            rule.write_text("private ALL=(ALL) NOPASSWD: ALL\n")
            keys.unlink()
            keys.symlink_to(rule)
            self.assertEqual(run(), "?\n1\n")
            rule.write_bytes(b"\0")
            self.assertEqual(run(), "?\n?\n")
            rule.write_bytes(b"0" * 524289)
            self.assertEqual(run(), "?\n?\n")
            rule.unlink()
            for index in range(256):
                (drop / f"{index}.bak").touch()
            self.assertEqual(run(), "?\n?\n")

    def test_access_file_selection_and_compare_are_bound_to_this_run(self):
        selected = [c for c in engine.registered_checks()
                    if c.check_id in ("guests.vm_root_keys", "guests.vm_sudo_tags")]
        self.assertEqual(len(selected), 2)
        def run(opted_in, identity="a"):
            return engine.run_assessment("diagnostic", vm_targets=[
                {"vmid": i, "identity": identity * 64, "access": i == opted_in} for i in (200, 201)])
        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "node", "fixture"), patch.object(Path, "read_text", return_value="{}"), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                engine.AuditContext, "policy", audit_policy.Policy()), patch.object(
                engine.audit_vm, "_read", return_value="0\n1\n") as read:
            self.assertEqual(store.get_findings(run(None)), [])
            read.assert_not_called()
            observed, different, replaced = run(200), run(201), run(200, "b")
        self.assertEqual([call.args[1] for call in read.call_args_list], [200, 201, 200])
        self.assertEqual({f["classification"] for f in store.get_findings(observed)}, {"conformant", "observation"})
        for other in (different, replaced):
            self.assertEqual(len(engine.compare_runs(observed, other)["unverified"]), 2)

    def test_guest_lynis_summary_does_not_export_warning_text(self):
        import subprocess
        *command, script = engine.audit_lxc._LYNIS
        self.assertIn("'/var/log/lynis-report.dat'", script)
        script = script.replace("'/var", "'fixture")
        with tempfile.TemporaryDirectory() as root:
            report = Path(root) / "fixture/log/lynis-report.dat"
            report.parent.mkdir(parents=True)
            def run():
                return subprocess.run([*command, script], cwd=root, capture_output=True,
                                      text=True, timeout=3)
            self.assertEqual(run().stdout, "absent\n")
            body = "lynis_tests_done=249\nhardening_index=64\nwarning[]=TEST|private|\n"
            valid = body + "finish=true\n"
            report.write_text(valid)
            result = run()
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, f"{int(report.stat().st_mtime)} 64 1\n")
            self.assertFalse(result.stderr)
            for invalid in (body, valid + valid, valid.replace("249", "0"),
                            valid.replace("private", "\x00"), valid[:-1]):
                report.write_text(invalid)
                self.assertNotEqual(run().returncode, 0)
            target = report.with_suffix(".orig")
            report.rename(target)
            target.write_text(valid)
            report.symlink_to(target)
            self.assertNotEqual(run().returncode, 0)

    def test_new_cgroup_without_kills_is_not_proof_of_recovery(self):
        audit = engine.audit_lxc
        selected = [c for c in engine.registered_checks() if c.check_id == audit.OOM]
        targets = [{"vmid": 101, "identity": "a" * 64}]
        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                audit, "_inspect", side_effect=[{}, {audit.OOM: "lxcOomKilled"}, {}]):
            clean, killed, restarted = [engine.run_assessment("full", lxc_targets=targets) for _ in range(3)]
        self.assertEqual(len(engine.compare_runs(clean, killed)["new"]), 1)
        comparison = engine.compare_runs(killed, restarted)
        self.assertFalse(comparison["resolved"])
        self.assertEqual(len(comparison["unverified"]), 1)

    def test_vm_services_compare_only_the_same_instance(self):
        audit = engine.audit_vm
        selected = [c for c in engine.registered_checks() if c.check_id in (audit.FAILED, audit.RESTART)]
        def run(identity):
            return engine.run_assessment("full", vm_targets=[{"vmid": 200, "identity": identity * 64}])
        failed = {engine.audit_lxc.FAILED: "lxcServiceFailed", engine.audit_lxc.RESTART: "lxcRestartAttempts"}
        healthy = {engine.audit_lxc.FAILED: None, engine.audit_lxc.RESTART: None}
        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                audit, "_service_states", side_effect=[failed, healthy, healthy, None]) as probe:
            self.assertEqual(store.get_findings(engine.run_assessment("full")), [])
            probe.assert_not_called()
            before, after, replacement, missing = run("a"), run("a"), run("b"), run("a")
            self.assertEqual(probe.call_count, 4)
            self.assertEqual(len(engine.compare_runs(before, after)["resolved"]), 2)
            for other in (replacement, missing):
                diff = engine.compare_runs(before, other)
                self.assertFalse(diff["resolved"])
                self.assertEqual(len(diff["unverified"]), 2)

    def test_vm_lynis_comparison_requires_the_same_opted_in_instances(self):
        audit = engine.audit_vm
        selected = [c for c in engine.registered_checks() if c.check_id == audit.LYNIS]

        def run(opted_in, identity="a"):
            return engine.run_assessment("full", vm_targets=[
                {"vmid": i, "identity": identity * 64, "lynis_report": i == opted_in} for i in (200, 201)])

        now = int(time.time())
        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                engine.AuditContext, "policy", audit_policy.Policy()), patch.object(
                audit, "_read", side_effect=[f"{now} 80 {n}\n" for n in (1, 0, 0, 0)]) as read:
            self.assertEqual(store.get_findings(run(None)), [])
            read.assert_not_called()
            warning, clean, replacement, different = run(200), run(200), run(200, "b"), run(201)
            self.assertEqual([call.args[1] for call in read.call_args_list], [200, 200, 200, 201])
            self.assertEqual(len(engine.compare_runs(warning, clean)["resolved"]), 1)
            for other in (replacement, different):
                diff = engine.compare_runs(warning, other)
                self.assertFalse(diff["resolved"])
                self.assertEqual(len(diff["unverified"]), 1)

    def test_vm_ssh_policy_opt_in_and_comparisons_are_bound_to_the_run_and_vm(self):
        audit = engine.audit_vm
        selected = [c for c in engine.registered_checks() if c.check_id == "guests.vm_ssh_root"]
        self.assertEqual([(c.severity, c.budget) for c in selected], [("INFO", engine.audit_lxc.BUDGET)])

        def run(opted_in, identity="a"):
            return engine.run_assessment("diagnostic", vm_targets=[
                {"vmid": i, "identity": identity * 64, "ssh_root": i == opted_in} for i in (200, 201)])

        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "node", "fixture"), patch.object(Path, "read_text", return_value="{}"), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                engine.AuditContext, "policy", audit_policy.Policy()), patch.object(
                audit, "_release", return_value=("debian", "13")), patch.object(
                audit, "_read", side_effect=["enabled\n", "private\n", "restricted\n", "absent\n", "disabled\n"]) as read:
            self.assertEqual(store.get_findings(run(None)), [])
            read.assert_not_called()
            observed = run(200)
            omitted = engine.run_assessment("full", vm_targets=[{"vmid": 200, "identity": "a" * 64}])
            self.assertEqual(store.get_findings(omitted), [])
            self.assertNotIn("vm_ssh_root_targets", store.get_run(omitted)["metadata"])
            bad, clean, different, replaced = run(200), run(200), run(201), run(200, "b")
        self.assertEqual([call.args[1] for call in read.call_args_list], [200, 200, 200, 201, 200])
        self.assertEqual(store.get_findings(observed)[0]["classification"], "observation")
        self.assertNotIn("private", json.dumps(store.get_findings(bad)) + json.dumps(store.get_run(bad)))
        for key, target, run_id in (("restricted", "200", clean), ("absent", "201", different), ("disabled", "200", replaced)):
            self.assertEqual(store.get_findings(run_id)[0]["summary_params"][key], target)
        for other in (bad, different, replaced):
            self.assertEqual(len(engine.compare_runs(clean, other)["unverified"]), 1)

    def test_vm_ssh_counts_are_single_run_and_only_comparable_for_the_same_opt_in(self):
        audit = engine.audit_vm
        selected = [c for c in engine.registered_checks() if c.check_id == "guests.vm_ssh_failures"]
        self.assertEqual([(c.severity, c.budget) for c in selected], [("INFO", engine.audit_lxc.BUDGET)])

        def run(opted_in, identity="a"):
            return engine.run_assessment("full", vm_targets=[
                {"vmid": i, "identity": identity * 64, "ssh_failures": i == opted_in} for i in (200, 201)])

        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "node", "fixture"), patch.object(Path, "read_text", return_value="{}"), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                engine.AuditContext, "policy", audit_policy.Policy()), patch.object(
                audit, "_release", return_value=("ubuntu", "24.04")) as release, patch.object(
                audit, "_read", side_effect=["1 201\n", "0 1\nprivate\n", "0 3\n", "0 3\n", "0 3\n", "0 3\n"]) as read:
            self.assertEqual(store.get_findings(run(None)), [])
            release.assert_not_called()
            partial, malformed = run(200), run(200)
            omitted = engine.run_assessment("full", vm_targets=[{"vmid": 200, "identity": "a" * 64}])
            self.assertNotIn("vm_ssh_failures_targets", store.get_run(omitted)["metadata"])
            self.assertEqual(store.get_findings(omitted), [])
            clean, same, replaced, different = run(200), run(200), run(200, "b"), run(201)
        self.assertEqual([call.args[1] for call in read.call_args_list], [200] * 5 + [201])
        self.assertEqual(release.call_count, 6)
        finding, = store.get_findings(partial)
        self.assertEqual(finding["classification"], "unverified")
        self.assertEqual(finding["affected"][0]["classification"], "observation")
        self.assertEqual(finding["summary_params"]["counts"], "200 (1/200)")
        self.assertNotIn("private", json.dumps(store.get_findings(malformed)) + json.dumps(store.get_run(malformed)))
        self.assertEqual(store.get_findings(clean)[0]["classification"], "conformant")
        self.assertEqual(len(engine.compare_runs(clean, same)["unchanged"]), 1)
        for other in (malformed, replaced, different):
            self.assertEqual(len(engine.compare_runs(clean, other)["unverified"]), 1)

    def test_vm_tls_comparison_requires_the_same_opted_in_instances(self):
        audit = engine.audit_vm
        selected = [c for c in engine.registered_checks() if c.check_id == audit.TLS]

        def run(opted_in, identity="a"):
            return engine.run_assessment("full", vm_targets=[
                {"vmid": i, "identity": identity * 64, "tls": i == opted_in} for i in (200, 201)])

        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                engine.AuditContext, "policy", audit_policy.Policy()), patch.object(
                audit, "_read", side_effect=[f"notAfter=Feb  1 00:00:00 {year} GMT\n"
                                          for year in (2001, 2099, 2099, 2099)]) as read:
            self.assertEqual(store.get_findings(run(None)), [])
            read.assert_not_called()
            warning, clean, replacement, different = run(200), run(200), run(200, "b"), run(201)
            self.assertEqual([call.args[1] for call in read.call_args_list], [200, 200, 200, 201])
            self.assertEqual(len(engine.compare_runs(warning, clean)["resolved"]), 1)
            for other in (replacement, different):
                diff = engine.compare_runs(warning, other)
                self.assertFalse(diff["resolved"])
                self.assertEqual(len(diff["unverified"]), 1)

    def test_vm_selection_is_ephemeral_and_reused_id_is_not_a_fix(self):
        audit = engine.audit_vm
        selected = [c for c in engine.registered_checks() if c.check_id == audit.SUPPORT]
        def run(identity):
            return engine.run_assessment("full", vm_targets=[{"vmid": 200, "identity": identity * 64}])
        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                engine.AuditContext, "read", return_value="version,release,eol\n10,2019-01-01,2020-01-01\n13,2025-01-01,2099-01-01\n"), patch.object(
                audit, "_release", side_effect=[("debian", "10"), ("debian", "13"), ("debian", "13")]) as probe:
            before, after, replacement = run("a"), run("a"), run("b")
            plain = engine.run_assessment("full")
            self.assertEqual(probe.call_count, 3)
            self.assertNotIn("vm_targets", store.get_run(plain)["metadata"])
            self.assertNotIn("vm_activity", store.get_run(plain)["metadata"])
            self.assertEqual(store.get_run(before, for_comparison=True)["metadata"]["vm_activity"], {"200": None})
            self.assertEqual(len(engine.compare_runs(before, after)["resolved"]), 1)
            diff = engine.compare_runs(before, replacement)
            self.assertFalse(diff["resolved"])
            self.assertEqual(len(diff["unverified"]), 1)

    def test_guest_selection_is_persisted_and_different_targets_are_not_a_fix(self):
        audit = engine.audit_lxc
        selected = [c for c in engine.registered_checks() if c.check_id in audit.CHECKS]
        absent = {audit.FAIL2BAN: "absent"}
        affected = {**absent, audit.CHECK: "lxcKernelImage", audit.PARTIAL: "lxcPartialPackages"}
        def run(*ids):
            targets = [{"vmid": i, "identity": "a" * 64} for i in ids]
            return engine.run_assessment("full", lxc_targets=targets or None)
        with patch.object(engine, "registered_checks", return_value=selected), patch.object(
                engine.AuditContext, "run", return_value=(0, "")), patch.object(
                engine.AuditContext, "monitor_snapshot", {}), patch.object(
                audit, "_inspect", side_effect=[affected, absent, absent, affected, absent, absent, absent]) as probe:
            self.assertEqual(store.get_findings(run()), [])
            probe.assert_not_called()
            warning, swapped, different, fixed = run(101, 102), run(101, 102), run(102), run(101, 102)
            self.assertEqual(store.get_run(warning)["metadata"]["lxc_kernel_targets"],
                             {"101": "a" * 64, "102": "a" * 64})
            self.assertEqual(probe.call_count, 7)
            self.assertEqual({f["check_id"] for f in engine.compare_runs(warning, swapped)["new"]},
                             {audit.CHECK, audit.PARTIAL})
            self.assertFalse(engine.compare_runs(warning, different)["resolved"])
            self.assertEqual({f["check_id"] for f in engine.compare_runs(warning, different)["unverified"]},
                             audit.CHECKS - {audit.SUDO, audit.KEYS})
            self.assertEqual({f["check_id"] for f in engine.compare_runs(warning, fixed)["resolved"]},
                             {audit.CHECK, audit.PARTIAL})

    def test_malformed_result_does_not_abort_remaining_checks(self):
        for bad in (False, [], {'affected': [None]}, {'affected': 'invalid'}):
            with self.subTest(result=bad), patch.object(engine.AuditContext, 'metadata', return_value={}), patch.object(
                    engine, 'registered_checks', return_value=[
                        engine.Check('guests.bad', 'guests', 'WARNING', lambda ctx: bad),
                        engine.Check('guests.good', 'guests', 'WARNING', lambda ctx: {'classification':'conformant'})]):
                run = engine.run_assessment()
                results = {f['check_id']: f['classification'] for f in store.get_findings(run)}
                self.assertEqual(results, {'guests.bad':'unverified', 'guests.good':'conformant'})
                self.assertEqual(store.get_run(run)['status'], 'partial')

    def test_interrupted_run_marked_failed(self):
        run = store.start_run("full")
        store.recover_interrupted_runs()
        self.assertEqual(store.get_run(run)["status"], "failed")

    def test_secrets_are_redacted_before_persistence(self):
        f = self.finding()
        f["evidence"] = "https://alice:secret@example.com/x?token=abc\nAuthorization: Bearer xyz"
        run = self.recorded(f)
        evidence = store.get_findings(run)[0]["evidence"]
        self.assertNotIn("alice", evidence)
        self.assertNotIn("abc", evidence)
        self.assertNotIn("xyz", evidence)

    def test_raising_check_is_unknown_and_run_partial(self):
        def bad(ctx):
            raise OSError("fixture source offline")
        with patch.object(engine.AuditContext, "metadata", return_value={}), patch.object(engine, "registered_checks", return_value=[
            engine.Check("guests.test", "guests", "WARNING", bad)]):
            run = engine.run_assessment()
        self.assertEqual(store.get_findings(run)[0]["state"], "unknown")
        self.assertEqual(store.get_run(run)["status"], "partial")

    def test_failed_command_cannot_become_pass(self):
        def bad(ctx):
            ctx.run(["fixture-command"])
            return {"state": "pass"}
        with patch.object(engine.AuditContext, "metadata", return_value={}), patch.object(engine.subprocess, "run", return_value=SimpleNamespace(
                returncode=1, stdout="", stderr="failed")), patch.object(engine, "registered_checks", return_value=[
            engine.Check("guests.test", "guests", "WARNING", bad)]):
            run = engine.run_assessment()
        self.assertEqual(store.get_findings(run)[0]["state"], "unknown")

    def test_v1_migration_preserves_legacy_decisions_without_reusing_scope(self):
        connection = sqlite3.connect(store.DB_PATH)
        connection.executescript("""
            CREATE TABLE audit_runs (run_id TEXT PRIMARY KEY, profile TEXT, started_at INTEGER,
                finished_at INTEGER, status TEXT, error TEXT, is_baseline INTEGER DEFAULT 0,
                checks_total INTEGER DEFAULT 0, schema_version INTEGER DEFAULT 1);
            CREATE TABLE audit_findings (id INTEGER PRIMARY KEY, run_id TEXT, check_id TEXT,
                area TEXT, severity TEXT, state TEXT, summary_key TEXT, summary_params TEXT,
                affected TEXT, evidence TEXT, remediable_by TEXT);
            CREATE TABLE audit_exceptions (check_id TEXT PRIMARY KEY, reason TEXT,
                accepted_by TEXT, accepted_at INTEGER, expires_at INTEGER);
            INSERT INTO audit_runs (run_id, profile, started_at, status) VALUES ('old', 'full', 1, 'complete');
            INSERT INTO audit_findings (run_id, check_id, area, severity, state)
                VALUES ('old', 'guests.test', 'guests', 'WARNING', 'accepted');
            INSERT INTO audit_exceptions VALUES ('guests.test', 'original reason', 'original author', 1, NULL);
        """)
        connection.commit()
        connection.close()
        store.init_db()
        self.assertEqual(store.get_findings("old")[0]["state"], "accepted")
        self.assertEqual(store.effective_findings("old")[0]["state"], "unknown")
        event = store.exception_history()[0]
        self.assertEqual(json.loads(event["decision"])["reason"], "original reason")
        self.assertEqual(event["action"], "legacy-unscoped")

    def test_baseline_and_running_run_survive_retention(self):
        baseline = self.recorded(self.finding())
        store.set_baseline(baseline)
        running = store.start_run("full")
        store.prune_runs(keep=0)
        self.assertIsNotNone(store.get_run(baseline))
        self.assertIsNotNone(store.get_run(running))

    def test_incomplete_warning_cannot_be_accepted(self):
        f = self.finding()
        f["incomplete"] = True
        run = self.recorded(f)
        store.accept_risk(f["check_id"], "lab", "operator", scope=f["scope"])
        self.assertEqual(store.effective_findings(run)[0]["state"], "warn")


class EngineTests(unittest.TestCase):
    def test_incomplete_and_invalid_classification_never_become_conformant(self):
        check = engine.Check('guests.test', 'guests', 'WARNING', lambda ctx: None)
        for result, expected in [
                ({'classification':'conformant', 'incomplete':True}, 'unverified'),
                ({'classification':'observation', 'affected':[{'classification':'unverified'}]}, 'unverified'),
                ({'classification':'invented'}, 'unverified'),
                ({'incomplete':True, 'affected':[{'classification':'warning'}]}, 'warning'),
                ({'classification':'unverified', 'affected':[{'classification':'critical'}]}, 'critical')]:
            self.assertEqual(engine._classification_of(result, check), expected)

    def test_cached_derived_source_keeps_transitive_failures(self):
        ctx = engine.AuditContext()
        with patch.object(engine.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout='', stderr='offline')) as probe:
            def collect():
                ctx.run(['fixture'])
                return {}
            ctx.begin_check()
            ctx._once('derived', lambda: ctx._once('inner', collect))
            ctx.begin_check()
            ctx._once('derived', lambda: self.fail('source must be reused'))
            self.assertIn('inner', ctx._sources_used)
            self.assertTrue(ctx._sources_used & ctx._errors.keys())
            self.assertEqual(probe.call_count, 1)

    def test_storage_snapshot_reuses_cache_without_probe(self):
        server = SimpleNamespace(_proxmox_storage_cache={"time": time.time(),
                                 "data": {"storage": [{"name": "nas"}]}})
        with patch.dict(sys.modules, {"flask_server": server}), patch.object(engine.subprocess, "run") as probe:
            ctx = engine.AuditContext()
            self.assertEqual(ctx.storage_snapshot["source"], "Monitor storage cache")
            ctx.storage_snapshot["rows"][0]["name"] = "modified copy"
            self.assertEqual(server._proxmox_storage_cache["data"]["storage"][0]["name"], "nas")
            probe.assert_not_called()

    def test_expired_storage_snapshot_reads_metadata_once(self):
        server = SimpleNamespace(_proxmox_storage_cache={"time": 1, "data": {"storage": []}})
        ctx = engine.AuditContext()
        rows = [{"node": ctx.node, "storage": "nas", "status": "available"},
                {"node": "another", "storage": "hidden", "status": "available"}]
        with patch.dict(sys.modules, {"flask_server": server}), patch.object(engine.subprocess, "run",
                return_value=SimpleNamespace(returncode=0, stdout=json.dumps(rows), stderr="")) as probe:
            self.assertEqual(len(ctx.storage_snapshot["rows"]), 1)
            self.assertEqual(ctx.storage_snapshot["rows"][0]["name"], "nas")
            self.assertEqual(probe.call_count, 1)
            self.assertIn("/cluster/resources", probe.call_args[0][0])

    def test_failed_storage_metadata_records_unknown_source(self):
        with patch.dict(sys.modules, {"flask_server": SimpleNamespace()}), patch.object(
                engine.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="offline")):
            ctx = engine.AuditContext()
            self.assertEqual(ctx.storage_snapshot, {})
            self.assertIn("storage_snapshot", ctx._errors)

    def test_shared_failed_source_remains_unknown_for_each_consumer(self):
        ctx = engine.AuditContext()
        with patch.object(engine.subprocess, "run", return_value=SimpleNamespace(
                returncode=1, stdout="", stderr="offline")) as command:
            ctx.begin_check()
            ctx.run(["fixture"])
            ctx.begin_check()
            ctx.run(["fixture"])
            self.assertTrue(ctx._sources_used & ctx._errors.keys())
            self.assertEqual(command.call_count, 1)

    def test_command_deadline_prevents_next_probe(self):
        ctx = engine.AuditContext()
        ctx._check_deadline = time.monotonic() - 1
        with patch.object(engine.subprocess, "run") as command:
            rc, _ = ctx.run(["fixture-probe"])
        command.assert_not_called()
        self.assertEqual(rc, -1)

    def test_invalid_scope_rejected_before_collection(self):
        with self.assertRaises(ValueError):
            engine.run_assessment(only_areas={"invented"})

    def test_catalog_has_distinct_checks(self):
        registered = engine.registered_checks()
        self.assertTrue(registered)
        self.assertEqual(len({c.check_id for c in registered}), len(registered))
        for c in registered:
            self.assertTrue(c.check_id.startswith(c.area + "."))

    def test_locales_have_new_states_and_matching_placeholders(self):
        root = Path(__file__).resolve().parents[1] / "AppImage/messages"
        for locale in ("en", "es", "de", "fr", "it", "pt", "ru", "sk", "sv"):
            audit = json.loads((root / locale / "common.json").read_text())["audit"]
            self.assertTrue(audit["lxc"]["title"])
            for check in engine.audit_lxc.CHECKS:
                message = audit["checks"]["guests"][check.split(".")[1]]["summary"]["result"]
                for field in ("{selected}", "{found}", "{unread}"):
                    self.assertIn(field, message)
            self.assertEqual({area+'.'+name for area, names in audit['checks'].items() for name in names},
                             {check.check_id for check in engine.registered_checks()})
            self.assertIn("unknown", audit["states"])
            self.assertIn("{completed}", audit["progress"])
            self.assertEqual(set(audit["areas"]), set(engine.AREAS) | {"all"})
            connected = audit["checks"]["storage"]["connected_storage"]
            self.assertIn("{total}", connected["summary"]["available"])
            self.assertIn("{count}", connected["summary"]["attention"])


if __name__ == "__main__":
    unittest.main()
