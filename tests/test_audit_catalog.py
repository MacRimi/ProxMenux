"""All checks against a declared fixture host, plus boundary/failure cases.

No subprocesses, network connections or real host paths are consulted.
"""
import json
from datetime import date
from pathlib import Path, PurePosixPath
import tempfile
from types import SimpleNamespace
import sys
import time
import unittest
from unittest.mock import patch

from test_audit_report import Context, evaluate, HEADER
import audit_checks as engine
import audit_checks_pve as checks
import audit_policy
import audit_profiles
import audit_lxc
import audit_vm
import audit_lxc_activity as activity
import audit_store

NOW = 1788700000
DUMP_FS_CMD = ("findmnt", "-rn", "-o", "FSTYPE", "--first-only", "--target", "/backups/dump")
VM_CMD = ("pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json")
TASK_CMD = ("pvesh", "get", "/nodes/fixture/tasks", "--typefilter", "vzdump", "--limit", "200", "--output-format", "json")
PBS_CMD = ("pvesh", "get", "/nodes/fixture/storage/pbs/content", "--output-format", "json")
DF_CMD = ("df", "--output=target,pcent,ipcent,size,avail", "/", "/var", "/var/log", "/var/lib/vz")
FINDMNT_CMD = ("findmnt", "-rno", "TARGET,OPTIONS")
LVS_CMD = ("lvs", "--noheadings", "--units", "b", "--nosuffix", "--separator", "|", "-o",
           "vg_name,lv_name,lv_size,pool_lv,lv_attr,data_percent,metadata_percent")

# Explicit identities, not just a count: swapping an old check for a new
# one must not let this contract pass accidentally.
EXPECTED = {
    "backup.unmatched_archives": "conformant",
    "backup.guest_coverage": "conformant", "backup.last_backup_age": "conformant",
    "backup.retention_defined": "conformant", "backup.verification_state": "conformant",
    "backup.job_results": "conformant", "storage.connected_storage": "conformant",
    "storage.orphaned_volumes": "conformant", "storage.thin_pool_overprovisioning": "conformant",
    "storage.zfs_arc_max": "conformant", "storage.zfs_scrub_age": "conformant",
    "storage.pool_integrity": "conformant", "system.pending_reboot": "conformant",
    "system.kernel_current": "conformant", "system.security_updates": "conformant",
    "system.enterprise_repo_without_subscription": "observation", "system.memory_overcommit": "conformant",
    "system.time_synchronisation": "conformant", "system.journal_size": "conformant",
    "system.swap_configured": "conformant", "system.filesystem_capacity": "conformant",
    "system.update_chain": "conformant", "system.notification_delivery": "conformant",
    "guests.lxc_fail2ban": "conformant",
    "guests.lxc_ssh_root": "conformant",
    "guests.lxc_ssh_failures": "conformant",
    "guests.lxc_wildcard_tcp": "unverified",
    "guests.lxc_empty_passwords": "unverified",
    "guests.lxc_root_keys": "unverified", "guests.lxc_sudo_tags": "unverified",
    "guests.vm_root_keys": "unverified", "guests.vm_sudo_tags": "unverified",
    "guests.lxc_nft_input": "unverified",
    "guests.lxc_failed_services": "unverified",
    "guests.lxc_restart_attempts": "unverified",
    "guests.lxc_lynis_report": "conformant",
    "guests.lxc_oom_kills": "conformant",
    "guests.lxc_kernel_images": "conformant",
    "guests.lxc_privileged_docker": "conformant", "guests.lxc_partial_packages": "conformant",
    "guests.lxc_release_support": "conformant",
    "guests.vm_empty_passwords": "unverified",
    "guests.vm_wildcard_tcp": "unverified",
    "guests.vm_nft_input": "unverified",
    "guests.vm_release_support": "conformant",
    "guests.vm_fail2ban": "unverified",
    "guests.vm_lynis_report": "conformant",
    "guests.vm_failed_services": "conformant",
    "guests.vm_ssh_failures": "unverified",
    "guests.vm_ssh_root": "unverified",
    "guests.vm_tls": "unverified",
    "guests.vm_previous_shutdown": "unverified",
    "guests.vm_oom_kills": "unverified",
    "guests.vm_restart_attempts": "conformant",
    "guests.privileged_containers": "conformant", "guests.qemu_without_agent": "conformant",
    "guests.autostart": "conformant", "guests.stuck_snapshots": "conformant",
    "guests.cpu_host_type": "conformant", "guests.replication_state": "conformant",
    "network.bond_members": "conformant", "network.bridge_without_ports": "conformant",
    "security.host_firewall_enabled": "conformant", "security.ssh_root_login": "conformant",
    "security.certificate_expiry": "conformant", "security.lynis_warnings": "conformant",
    "hardware.disk_service_life": "conformant",
    "backup.host_recovery": "conformant", "system.cluster_quorum": "conformant",
    "hardware.disk_errors": "warning", "system.boot_loader": "conformant",
    "system.failed_units": "conformant", "storage.ceph_health": "conformant",
    "storage.array_integrity": "conformant", "system.ha_state": "conformant",
}

# A three-node cluster over two corosync rings, so the check has both a
# membership to compare and a link count that is not the bare minimum.
COROSYNC_CONF = """totem {
  cluster_name: fixture-cluster
  interface { linknumber: 0 }
}
nodelist {
  node { name: fixture ring0_addr: 10.0.0.1 ring1_addr: 10.1.0.1 nodeid: 1 }
  node { name: second  ring0_addr: 10.0.0.2 ring1_addr: 10.1.0.2 nodeid: 2 }
  node { name: third   ring0_addr: 10.0.0.3 ring1_addr: 10.1.0.3 nodeid: 3 }
}
"""

PVECM_NODES = """Membership information
----------------------
    Nodeid      Votes Name
         1          1 fixture (local)
         2          1 second
         3          1 third
"""

TIMERS = ("NEXT LEFT LAST PASSED UNIT ACTIVATES\n"
          "Sun 2026-09-07 - - - proxmenux-backup-hostcfg-daily.timer "
          "proxmenux-backup-hostcfg-daily.service\n")


class FixturePath:
    def __init__(self, owner, value):
        self.owner, self.value = owner, str(value)
    def __str__(self): return self.value
    def __truediv__(self, name): return FixturePath(self.owner, self.value.rstrip('/') + '/' + name)
    @property
    def name(self): return PurePosixPath(self.value).name
    def exists(self): return self.value in self.owner.ctx.files or self.is_dir()
    def is_file(self): return self.value in self.owner.ctx.files
    def is_dir(self): return self.value in self.owner.directories
    def read_text(self, **kwargs):
        if self.value not in self.owner.ctx.files: raise FileNotFoundError(self.value)
        return self.owner.ctx.files[self.value]
    def stat(self):
        if not self.exists(): raise FileNotFoundError(self.value)
        return SimpleNamespace(st_mtime=self.owner.stamps.get(self.value, NOW))
    def glob(self, pattern):
        return [FixturePath(self.owner, p) for p in sorted(self.owner.ctx.files)
                if str(PurePosixPath(p).parent) == self.value and PurePosixPath(p).match(pattern)]
    def iterdir(self): return self.glob('*')


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.ctx = Context(lxc_configs={101: 'unprivileged: 1\nonboot: 1\nmemory: 512\n'},
                           qemu_configs={200: 'agent: 1\nonboot: 1\nmemory: 1024\ncpu: kvm64\n'},
                           storages=[{'id': 'backups', 'type': 'dir', 'path': '/backups', 'content': 'backup', 'prune-backups': 'keep-last=3'},
                                     {'id': 'pbs', 'type': 'pbs', 'content': 'backup'},
                                     {'id': 'local', 'type': 'dir', 'content': 'images'}])
        self.ctx.storage_snapshot = {'rows': [{'name': s['id'], 'node': 'fixture', 'status': 'available',
                                              'total': 100, 'used': 20} for s in self.ctx.storages]}
        self.ctx.lynis_report = {'complete': True, 'warnings': [], 'suggestions': [], 'hardening_index': 80, 'mtime': NOW}
        self.ctx.monitor_snapshot = {'smart': {'sda': (NOW, {'power_on_hours': 12})}}
        stamp = time.strftime('%Y_%m_%d-%H_%M_%S', time.localtime(NOW - 3600))
        self.ctx.files["/etc/pve/.vmlist"] = '{"ids":{"101":{},"200":{}}}'
        self.ctx.files["/etc/pve/.members"] = '{"nodename":"fixture","cluster":{"quorate":1}}'
        self.ctx.responses.update({
            VM_CMD: (0, '[{"vmid":101},{"vmid":200}]'),
            DUMP_FS_CMD[:-1] + ("/backups",): (0, "ext4"),
            DUMP_FS_CMD: (0, 'ext4\n'),
            ('pvesm', 'list', 'backups'): (0, HEADER + ''.join(
                f'backups:backup/vzdump-{kind}-{vmid}-{stamp}.{ext}.zst {ext}.zst backup 1024 {vmid}\n'
                for kind, vmid, ext in [('lxc', 101, 'tar'), ('qemu', 200, 'vma')])),
            ('uname', '-r'): (0, '6.8.12-1-pve'),
            ('dpkg-query', '-W', '-f=${db:Status-Status} ${Package}\n'): (0, 'installed proxmox-kernel-6.8.12-1-pve-signed\n'),
            ('proxmox-boot-tool', 'kernel', 'list'): (0, 'Automatically selected kernels:\n6.8.12-1-pve\nPinned kernel:\n6.8.12-1-pve\n'),
            ('cat', '/proc/meminfo'): (0, 'MemTotal: 16777216 kB\nMemAvailable: 10000000 kB\n'),
            ('timedatectl', 'show', '-p', 'NTP', '-p', 'NTPSynchronized'): (0, 'NTP=yes\nNTPSynchronized=yes\n'),
            ('apt-get', '-s', 'upgrade'): (0, 'Reading package lists...\n0 upgraded, 0 newly installed\n'),
            ('openssl', 'x509', '-enddate', '-noout', '-in', '/etc/pve/local/pve-ssl.pem'): (0, 'notAfter=fixture'),
            ('date', '-d', 'fixture', '+%s'): (0, str(NOW + 90 * 86400)),
            ('sshd', '-T'): (0, 'permitrootlogin prohibit-password\npasswordauthentication yes\nkbdinteractiveauthentication no\n'),
            ('journalctl', '--disk-usage'): (0, 'Archived and active journals take up 1.0M in the file system.'),
            ('swapon', '--show=NAME,SIZE,TYPE', '--bytes', '--noheadings'): (0, '/dev/swap 1048576 partition'),
            ('zpool', 'list', '-H', '-o', 'name'): (0, 'tank\n'),
            ('zpool', 'list', '-H', '-o', 'name,health'): (0, 'tank\tONLINE\n'),
            ('zpool', 'status', 'tank'): (0, '  state: ONLINE\n  scan: scrub repaired 0B in 1h with 0 errors on ' + time.ctime(NOW) + '\n  disk ONLINE 0 0 0\n'),
            ('pvesh', 'get', '/nodes/fixture/replication', '--output-format', 'json'): (0, json.dumps([{'id':'101-0', 'last_sync':NOW-60, 'schedule':'daily'}])),
            TASK_CMD: (0, json.dumps([{'type': 'vzdump', 'id': '101', 'status': 'OK'}])),
            PBS_CMD: (0, json.dumps([self.snapshot()])),
            DF_CMD: (0, 'Mounted on Use% IUse% 1K-blocks Avail\n/ 20% 10% 100 80\n/ 20% 10% 100 80\n'),
            FINDMNT_CMD: (0, '/ rw,relatime\n/var/log rw,relatime\n'),
            LVS_CMD: (0, 'pve|data|1000000000||twi-a-tz--|20|5\npve|vm-101-disk-0|100000000|data|Vwi-a-tz--||\n'),
            ('ceph', '-s', '--format', 'json'): (0, json.dumps(
                {'health': {'status': 'HEALTH_OK', 'checks': {}},
                 'quorum_names': ['a', 'b', 'c']})),

            ('ha-manager', 'status'): (0,
                'quorum OK\nmaster fixture (active, Mon Jan 1 00:00:00 2026)\n'
                'lrm fixture (active, Mon Jan 1 00:00:00 2026)\n'
                'service vm:100 (fixture, started)\n'),
            ('systemctl', 'list-units', '--state=failed', '--no-legend',
             '--no-pager', '--plain'): (0, ''),
            ('systemctl', 'is-active', 'pve-cluster', 'pvedaemon',
             'pveproxy', 'pvestatd'): (0, 'active\nactive\nactive\nactive\n'),
            ('proxmox-boot-tool', 'status'): (0,
                "System currently booted with uefi\n"
                "654E-D6BD is configured with: uefi (versions: 6.8.12-1-pve)\n"
                "6550-5CBE is configured with: uefi (versions: 6.8.12-1-pve)\n"),
            ('pvecm', 'status'): (0, 'Quorate: Yes\nExpected votes: 3\nTotal votes: 3\n'),
            ('pvecm', 'nodes'): (0, PVECM_NODES),
            ('systemctl', 'list-timers', '--all', '--no-pager'): (0, TIMERS),
        })
        archive = 'hostcfg-daily-20260906_000017.tar.zst'
        self.ctx.files.update({
            f'/var/lib/vz/dump/{archive}': 'fixture archive',
            f'/var/lib/vz/dump/{archive}.proxmenux.json': json.dumps({
                'schema_version': 1, 'kind': 'scheduled', 'job_id': 'hostcfg-daily',
                'hostname': 'fixture', 'archive': archive, 'archive_size': 4377756725,
                'created_at': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(NOW - 3600)),
            }),
        })
        self.ctx.files.update({
            '/etc/kernel/proxmox-boot-uuids':'654E-D6BD\n6550-5CBE\n',
            '/etc/pve/ceph.conf':'[global]\n',
            '/etc/pve/ha/resources.cfg':'vm: 100\n',
            '/proc/mdstat':('Personalities : [raid1]\n'
                            'md0 : active raid1 sda1[0] sdb1[1]\n'
                            '      976630464 blocks super 1.2 [2/2] [UU]\n'),
            '/etc/pve/firewall/cluster.fw':'[OPTIONS]\nenable: 1\n',
            '/etc/pve/local/pve-ssl.pem':'fixture certificate',
            '/etc/corosync/corosync.conf': COROSYNC_CONF,
            '/etc/systemd/journald.conf':'SystemMaxUse=1G\n',
            '/etc/network/interfaces':'iface vmbr0 inet static\n bridge-ports eth0\n',
            '/etc/pve/replication.cfg':'local: 101-0\n target other\n',
            '/proc/spl/kstat/zfs/arcstats':'c_min 4 1048576\nc_max 4 1073741824\nsize 4 5000000\n',
            '/sys/module/zfs/parameters/zfs_arc_max':'1073741824',
            '/var/lib/apt/periodic/update-success-stamp':'',
            '/proc/net/bonding/bond0':'Bonding Mode: active-backup\nSlave Interface: eth0\nMII Status: up\n',
        })
        self.directories = {'/sys/module/zfs', '/proc/net/bonding', '/etc/modprobe.d',
                            '/var/lib/vz/dump'}
        self.stamps = {}
        self.channels = {'telegram': {'enabled': True, 'configured': True}}
        self.histories = {'telegram': {'history': [{'channel':'telegram','success':1,'sent_at':NOW}]}}
        self.manager = SimpleNamespace(list_channels=lambda: {'channels': self.channels},
                                       get_history=lambda **kw: self.histories[kw['channel']])
        # A disk that reported something long ago and has been quiet since:
        # a record exists, and nothing in it is current.
        self.observations = [{'device_name': '/dev/sda', 'error_type': 'smart_error',
                              'severity': 'WARNING', 'occurrence_count': 2,
                              'first_occurrence': NOW - 90 * 86400,
                              'last_occurrence': NOW - 60 * 86400,
                              'raw_message': 'fixture'}]
        self.persistence = SimpleNamespace(
            get_disk_observations=lambda: self.observations)
        for p in (patch.object(checks, 'Path', side_effect=lambda v: FixturePath(self, v)),
                  patch.object(checks.time, 'time', return_value=NOW),
                  patch.dict(sys.modules, {'flask_server': SimpleNamespace(
                      notification_manager=self.manager,
                      health_persistence=self.persistence)})):
            p.start(); self.addCleanup(p.stop)

    def snapshot(self, state='ok', **kwargs):
        return {'vmid':101, 'content':'backup', 'ctime':NOW-100, 'volid':'pbs:backup/ct/101/date',
                'verification':{'state':state}, **kwargs}

    def result(self, fn): return evaluate(fn, self.ctx)

    @patch.object(audit_lxc, "_inspect", return_value={audit_lxc.FAIL2BAN: "absent", audit_lxc.LYNIS: (NOW, 80, 0),
                                                       audit_lxc.SSH_FAILURES: (0, 3)})
    @patch.object(audit_vm, "_release", return_value=("debian", "13"))
    @patch.object(audit_vm, "_service_states", return_value={audit_lxc.FAILED: None, audit_lxc.RESTART: None})
    @patch.object(audit_vm, "_read", return_value=f"{NOW} 82 0\n")
    def test_every_check_has_a_real_fixture(self, read, services, release, inspect):
        self.ctx.vm_tls = {200}
        self.ctx.vm_lynis = {200}
        self.ctx.vm_ssh_failures = {200}
        self.ctx.vm_ssh_root = {200}
        self.ctx.vm_targets = {200: "b" * 64}
        self.ctx.files["/usr/share/distro-info/debian.csv"] = "version,release,eol\n13,2025-08-09,2099-01-01\n"
        self.ctx.lxc_targets = {101: "a" * 64}
        self.ctx.lxc_activity = {}
        self.ctx.access_targets = {101, 200}
        self.ctx._once = engine.AuditContext()._once
        self.assertEqual({c.check_id for c in engine.registered_checks()}, set(EXPECTED))
        for c in engine.registered_checks():
            with self.subTest(check=c.check_id):
                result = self.result(c.evaluate)
                self.assertIsNotNone(result, 'This fixture must exercise the check, not skip it')
                self.assertEqual(result['classification'], EXPECTED[c.check_id])
        inspect.assert_called_once_with(self.ctx, 101, "a" * 64, {})

    def test_archive_review_follows_cluster_membership_without_touching_backups(self):
        self.ctx.responses[VM_CMD] = (0, '[{"vmid":200,"node":"other","template":1}]')
        self.ctx.files["/etc/pve/.vmlist"] = '{"ids":{"200":{}}}'
        self.ctx.lxc_configs.clear()
        cmd = ('pvesm', 'list', 'backups')
        original = self.ctx.responses[cmd]
        self.ctx.responses[cmd] = (0, original[1] + "backups:backup/host.tar tar backup 42\n"
                                  "backups:iso/install.iso iso iso 1024\n")
        for _ in range(2):
            result = self.result(checks._unmatched_archives)
            self.assertEqual(result["classification"], "observation")
            self.assertEqual([(o["vmid"], o["type"]) for o in result["affected"]], [(101, "lxc")])
        self.ctx.responses[VM_CMD] = (0, '[{"vmid":101,"type":"qemu"},{"vmid":200}]')
        self.ctx.files["/etc/pve/.vmlist"] = '{"ids":{"101":{},"200":{}}}'
        self.assertEqual(self.result(checks._unmatched_archives)["classification"], "conformant")

    def test_archive_review_skips_shared_remote_and_nonlocal_storage(self):
        store = self.ctx.storages[0]
        for extra in ({"type":"pbs"}, {"type":"nfs"}, {"shared":"1"}, {"nodes":"other"},
                      {"disable":"1"}):
            self.ctx.storages = [{**store, **extra}]
            self.assertIsNone(self.result(checks._unmatched_archives))
        self.ctx.storages = [store]
        self.ctx.responses[DUMP_FS_CMD] = (0, "nfs4")
        self.assertIsNone(self.result(checks._unmatched_archives))

    def test_archive_review_checks_the_configured_backup_directory(self):
        store = self.ctx.storages[0]
        store["path"] = "/backups/"
        self.ctx.responses[DUMP_FS_CMD[:-1] + ("/backups/",)] = (0, "ext4")
        custom = DUMP_FS_CMD[:-1] + ("/backups/local/archives",)
        self.ctx.responses[DUMP_FS_CMD] = (0, "nfs4")
        self.ctx.responses[custom] = (0, "zfs")
        self.ctx.responses[VM_CMD] = (0, '[{"vmid":200}]')
        self.ctx.files["/etc/pve/.vmlist"] = '{"ids":{"200":{}}}'
        for separator in (",", ";", " "):
            store["content-dirs"] = separator.join(("iso=images", "backup=local/archives"))
            result = self.result(checks._unmatched_archives)
            self.assertEqual([row["vmid"] for row in result["affected"]], [101])
        self.ctx.responses[DUMP_FS_CMD] = (0, "ext4")
        for remote in ("nfs4", "cifs"):
            self.ctx.responses[custom] = (0, remote)
            self.assertIsNone(self.result(checks._unmatched_archives))
        self.ctx.responses[custom] = (1, "")
        self.assertEqual(self.result(checks._unmatched_archives)["classification"], "unverified")
        store["content-dirs"] = "iso=images"
        self.assertEqual(self.result(checks._unmatched_archives)["classification"], "observation")

    def test_archive_review_accepts_surrounding_slashes_in_overrides(self):
        for value, subdir in (("iso=template/iso/", "dump"), ("backup=archives/", "archives"),
                              ("backup=/other", "other"), ("iso=/images/,backup=/a/b/", "a/b")):
            with self.subTest(value=value):
                self.assertEqual(checks._backup_subdir({"content-dirs": value}), subdir)
        self.ctx.storages[0]["content-dirs"] = "iso=template/iso/"
        self.assertEqual(self.result(checks._unmatched_archives)["classification"], "conformant")

    def test_archive_review_does_not_guess_bad_directory_overrides(self):
        for value in ("backup=", "backup=/", "backup=../other", "backup=local/../x",
                      "backup=dir,backup=other", "backup=two words", "backup"):
            with self.subTest(value=value):
                self.ctx.storages[0]["content-dirs"] = value
                self.assertEqual(self.result(checks._unmatched_archives)["classification"], "unverified")

    def test_empty_storage_before_first_dump(self):
        self.ctx.responses[DUMP_FS_CMD] = (1, "")
        self.ctx.responses[("pvesm", "list", "backups")] = (0, HEADER)
        self.assertEqual(self.result(checks._unmatched_archives)["classification"], "conformant")

    def test_archive_review_accepts_renamed_and_legacy_archives(self):
        self.ctx.responses[("pvesm", "list", "backups")] = (0, HEADER + "".join(
            f"backups:backup/{name} {fmt} backup 1024 {vmid}\n" for name, fmt, vmid in (
                ("vzdump-qemu-200-before-upgrade.vma.zst", "vma.zst", 200),
                ("vzdump-lxc-101-2020_01_01-00_00_00.tar.bz2", "tar.bz2", 101),
                ("vzdump-openvz-300-2015_01_01-00_00_00.tgz", "tgz", 300))))
        result = self.result(checks._unmatched_archives)
        self.assertEqual(result["classification"], "observation")
        self.assertEqual([(o["vmid"], o["type"]) for o in result["affected"]], [(300, "lxc")])

    def test_archive_review_never_guesses_with_incomplete_input(self):
        cmd = ('pvesm', 'list', 'backups')
        for key, value in ((cmd, (1, "offline")), (cmd, (0, "bad header")),
                           (cmd, (0, HEADER + "backups:backup/vzdump-lxc-101-2026_01_01-00_00_00.tar tar backup 44 777\n")),
                           (cmd, (0, HEADER + "backups:backup/vzdump-qemu-200-2026_01_01-00_00_00.tgz tgz backup 44 200\n")),
                           (VM_CMD, (0, '[]')), (VM_CMD, (1, "timeout")),
                           (DUMP_FS_CMD, (1, ""))):
            with patch.dict(self.ctx.responses, {key:value}):
                self.assertEqual(self.result(checks._unmatched_archives)["classification"], "unverified")
        self.ctx.files["/etc/pve/.members"] = '{"nodename":"fixture","cluster":{"quorate":0}}'
        self.assertEqual(self.result(checks._unmatched_archives)["classification"], "unverified")

    def test_reboot_marker_is_evidence_even_with_no_package_named(self):
        """Something wrote the marker and did not say what.

        Reporting that as unverified described the reading rather than
        the host, which had plainly asked for a restart.
        """
        self.ctx.files['/var/run/reboot-required'] = ''
        for pkgs in ('', None):
            if pkgs is None:
                self.ctx.files.pop('/var/run/reboot-required.pkgs', None)
            else:
                self.ctx.files['/var/run/reboot-required.pkgs'] = pkgs
            rows = self.result(checks._pending_reboot)['affected']
            self.assertEqual([(r['reason_key'], r['classification']) for r in rows],
                             [('rebootMarkerWithoutPackages', 'observation')])
        # A named package still describes itself.
        self.ctx.files['/var/run/reboot-required.pkgs'] = 'libc6\n'
        rows = self.result(checks._pending_reboot)['affected']
        self.assertEqual(rows[0]['reason_key'], 'packageAwaitingRestart')

    def test_essential_state_must_be_one_word_per_service(self):
        """`systemctl is-active` prints one word per unit; anything else
        is prose, and zipping prose onto the names made every word of it
        a critical finding."""
        active = ('systemctl', 'is-active', 'pve-cluster', 'pvedaemon',
                  'pveproxy', 'pvestatd')
        self.ctx.responses[('systemctl', 'list-units', '--state=failed',
                            '--no-legend', '--no-pager', '--plain')] = (0, '')
        for output in ('Unit pvedaemon.service could not be found.',
                       'active\nactive\n', ''):
            self.ctx.responses[active] = (1, output)
            result = self.result(checks._failed_units)
            self.assertEqual(result['classification'], 'unverified',
                             f'prose became a verdict: {output!r}')
        self.ctx.responses[active] = (0, 'active\nactive\nactive\nactive\n')
        self.assertEqual(self.result(checks._failed_units)['classification'],
                         'conformant')

    def test_verification_ignores_guests_that_are_not_on_this_node(self):
        """A shared backup server holds every node's copies, and keeps
        those of guests that no longer exist anywhere."""
        # 101 is local (see the fixture); 999 belongs to somebody else.
        self.ctx.responses[PBS_CMD] = (0, json.dumps([
            self.snapshot(state='failed', vmid=999, volid='pbs:backup/ct/999/date'),
            self.snapshot(state='ok', vmid=101)]))
        result = self.result(checks._backup_verification)
        self.assertEqual(result['classification'], 'conformant',
                         "another node's failed snapshot was graded here")

    def test_ceph_reports_its_own_verdict_and_the_checks_behind_it(self):
        """Ceph grades its own state better than anything outside could;
        what is added is putting that verdict where the host's is read."""
        cmd = ('ceph', '-s', '--format', 'json')
        self.ctx.responses[cmd] = (0, json.dumps({'health': {
            'status': 'HEALTH_ERR', 'checks': {
                'PG_DAMAGED': {'severity': 'HEALTH_ERR',
                               'summary': {'message': '1 pg inconsistent'}},
                'OSD_NEARFULL': {'severity': 'HEALTH_WARN',
                                 'summary': {'message': '1 osd nearfull'}}}}}))
        rows = self.result(checks._ceph_health)['affected']
        self.assertEqual({r['name']: r['classification'] for r in rows},
                         {'PG_DAMAGED': 'critical', 'OSD_NEARFULL': 'warning'})
        # A warning cluster is a warning even with no check named.
        self.ctx.responses[cmd] = (0, json.dumps(
            {'health': {'status': 'HEALTH_WARN', 'checks': {}}}))
        self.assertEqual(
            self.result(checks._ceph_health)['affected'][0]['classification'], 'warning')
        # The client binary ships with Proxmox; a node without a cluster
        # configuration has nothing to report.
        del self.ctx.files['/etc/pve/ceph.conf']
        self.assertIsNone(self.result(checks._ceph_health))

    def test_array_short_of_devices_is_not_an_array_that_stopped(self):
        """Both keep serving; only one has lost what it was built for."""
        def grade(mdstat):
            self.ctx.files['/proc/mdstat'] = mdstat
            r = self.result(checks._array_integrity)
            return [(a['name'], a['reason_key'], a['classification'])
                    for a in r.get('affected', [])] or [(r['summary_key'],)]
        self.assertEqual(grade('Personalities : [raid1]\n'
                               'md0 : active raid1 sda1[0] sdb1[1]\n'
                               '      976630464 blocks super 1.2 [2/1] [U_]\n'),
                         [('md0', 'arrayDegraded', 'warning')])
        # Rebuilding is the array doing what it should.
        self.assertEqual(grade('Personalities : [raid1]\n'
                               'md0 : active raid1 sda1[0] sdb1[1]\n'
                               '      976630464 blocks super 1.2 [2/1] [U_]\n'
                               '      [==>..]  recovery = 12.0% (1/9) finish=2min\n'),
                         [('md0', 'arrayRebuilding', 'warning')])
        self.assertEqual(grade('Personalities : [raid1]\n'
                               'md0 : inactive sda1[0]\n'), 
                         [('md0', 'arrayNotActive', 'critical')])
        # No array and no multipath tool is nothing to report on.
        self.ctx.files['/proc/mdstat'] = 'Personalities :\nunused devices: <none>\n'
        self.assertIsNone(self.result(checks._array_integrity))

    def test_ha_reads_what_quorum_does_not_answer(self):
        """Quorum has its own check; this is the half it cannot answer."""
        cmd = ('ha-manager', 'status')
        self.ctx.responses[cmd] = (0,
            'quorum OK\nmaster fixture (active, Mon Jan 1 00:00:00 2026)\n'
            'lrm fixture (wait_for_agent_lock, Mon Jan 1 00:00:00 2026)\n'
            'service vm:100 (fixture, error)\n')
        rows = {r['name']: (r['reason_key'], r['classification'])
                for r in self.result(checks._ha_state)['affected']}
        self.assertEqual(rows['vm:100'], ('haServiceError', 'critical'))
        self.assertEqual(rows['fixture'], ('haManagerNotReady', 'warning'))
        # Nothing decides where a service runs without a master.
        self.ctx.responses[cmd] = (0, 'quorum OK\nlrm fixture (idle, x)\n'
                                      'service vm:100 (fixture, started)\n')
        self.assertIn('haNoMaster',
                      {r['reason_key'] for r in self.result(checks._ha_state)['affected']})
        # No declared resources is nothing to move.
        del self.ctx.files['/etc/pve/ha/resources.cfg']
        self.assertIsNone(self.result(checks._ha_state))

    def test_essential_service_down_outranks_a_peripheral_unit(self):
        """A node that keeps its guests and refuses every management
        operation looks healthy from every other angle."""
        failed = ('systemctl', 'list-units', '--state=failed', '--no-legend',
                  '--no-pager', '--plain')
        active = ('systemctl', 'is-active', 'pve-cluster', 'pvedaemon',
                  'pveproxy', 'pvestatd')
        self.ctx.responses[failed] = (
            1, 'smartd.service loaded failed failed Self-Monitoring daemon\n')
        rows = self.result(checks._failed_units)['affected']
        self.assertEqual([(r['name'], r['classification']) for r in rows],
                         [('smartd.service', 'warning')])
        # An inactive essential service is not always a failed unit, and
        # the outcome is the same, so it is asked for by name.
        self.ctx.responses[failed] = (0, '')
        self.ctx.responses[active] = (3, 'active\ninactive\nactive\nactive\n')
        rows = self.result(checks._failed_units)['affected']
        self.assertEqual([(r['name'], r['classification']) for r in rows],
                         [('pvedaemon', 'critical')])

    def test_filesystem_critical_needs_exhaustion_not_a_high_percentage(self):
        """Ninety-one per cent is a risk; nothing left is the failure.

        A fixed high percentage would not prove an interruption either,
        so the critical result comes from zero bytes, no inodes, or a
        mount the kernel reports read-only.
        """
        def grade(df, mounts='/ rw,relatime\n'):
            self.ctx.responses[DF_CMD] = (0, 'Mounted on Use% IUse% 1K-blocks Avail\n' + df)
            self.ctx.responses[FINDMNT_CMD] = (0, mounts)
            r = self.result(checks._filesystem_capacity)
            return [(a['reason_key'], a['classification']) for a in r.get('affected', [])] \
                or [(r.get('summary_key'), r['classification'])]

        self.assertEqual(grade('/ 95% 10% 100 5\n'),
                         [('filesystemNearlyFull', 'warning')])
        # Full to the last byte, whatever the rounded percentage says.
        self.assertEqual(grade('/ 100% 10% 100 0\n'),
                         [('filesystemExhausted', 'critical')])
        self.assertEqual(grade('/ 40% 100% 100 60\n'),
                         [('inodesExhausted', 'critical')])
        # Already refusing writes, and no percentage says so.
        self.assertEqual(grade('/ 40% 10% 100 60\n', '/ ro,relatime\n'),
                         [('filesystemReadOnly', 'critical')])
        # `ro` inside another option must not be mistaken for read-only.
        self.assertEqual(grade('/ 40% 10% 100 60\n', '/ rw,errors=remount-ro\n'),
                         [('withinLimits', 'conformant')])

    def test_boot_partitions_out_of_step_are_not_redundancy(self):
        """Two partitions carrying different kernels is redundancy on paper.

        The surviving disk starts something other than what this one
        would, which is exactly the case the pair exists to cover. The
        kernel check reads which version boots and says it does not
        verify the loader's installation; this is that half.
        """
        cmd = ('proxmox-boot-tool', 'status')
        self.ctx.responses[cmd] = (0,
            "System currently booted with uefi\n"
            "654E-D6BD is configured with: uefi (versions: 6.8.12-1-pve)\n"
            "6550-5CBE is configured with: uefi (versions: 6.7.0-1-pve)\n")
        reasons = {r['reason_key'] for r in self.result(checks._boot_loader)['affected']}
        self.assertIn('bootEspOutOfSync', reasons)
        self.assertIn('bootEspMissingNewest', reasons)
        # One partition is a working boot with a single point of failure.
        self.ctx.responses[cmd] = (0,
            "System currently booted with uefi\n"
            "654E-D6BD is configured with: uefi (versions: 6.8.12-1-pve)\n")
        single = self.result(checks._boot_loader)['affected'][0]
        self.assertEqual(single['reason_key'], 'bootSingleEsp')
        self.assertEqual(single['classification'], 'observation')
        # A host that does not use the tool keeps its loader elsewhere.
        del self.ctx.files['/etc/kernel/proxmox-boot-uuids']
        self.assertIsNone(self.result(checks._boot_loader))

    def test_disk_errors_are_warnings_separate_from_current_smart_health(self):
        def grade(severity, days_ago):
            self.observations[:] = [{'device_name': '/dev/sdh', 'error_type': 'io_error',
                                     'severity': severity, 'occurrence_count': 284252,
                                     'first_occurrence': NOW - 110 * 86400,
                                     'last_occurrence': NOW - days_ago * 86400,
                                     'raw_message': 'ata8.00: error: { IDNF }'}]
            result = self.result(checks._disk_errors)
            return result['affected'][0]['classification'] if result.get('affected') \
                else result['classification']

        # A recorded event asks for attention, but it does not override
        # the separate current SMART/Proxmox health result or assert a
        # present disk failure.
        for severity, days in [('CRITICAL', 0), ('CRITICAL', 60),
                               ('WARNING', 0), ('WARNING', 60)]:
            self.assertEqual(grade(severity, days), 'warning',
                             f'{severity} {days}d was not reported as a warning')
        # The observation log writes ISO strings while other Monitor
        # tables write epoch seconds. Reading only one of them made an
        # error happening now look like one that stopped long ago.
        import datetime as _dt
        iso = _dt.datetime.fromtimestamp(NOW - 3600).isoformat()
        self.observations[:] = [{'device_name': '/dev/sdh', 'error_type': 'io_error',
                                 'severity': 'critical', 'occurrence_count': 284340,
                                 'first_occurrence': iso, 'last_occurrence': iso,
                                 'raw_message': 'ata8.00: error: { IDNF }'}]
        row = self.result(checks._disk_errors)['affected'][0]
        self.assertEqual(row['classification'], 'warning')
        self.assertEqual(row['reason_key'], 'diskErrorsActive')
        # An empty store and a store the reader emptied look the same,
        # and neither supports "no disk reported an error".
        self.observations[:] = []
        result = self.result(checks._disk_errors)
        self.assertEqual(result['classification'], 'not_applicable')
        self.assertEqual(result['summary_key'], 'noEvents')

    def test_thin_pool_unknown_usage_does_not_pass(self):
        for row, expected in [('vg|thin|100||twi|10|?', 'unverified'),
                              ('vg|thin|0||twi|10|10', 'unverified'),
                              ('vg|thin|100||twi|nan|10', 'unverified'),
                              ('vg|thin|100||twi|95|?', 'warning')]:
            self.ctx.responses[LVS_CMD] = (0, row)
            result = self.result(checks._thin_overprovisioning)
            self.assertEqual(result['classification'], expected)
            self.assertTrue(result['incomplete'])

    def test_replication_status_types_and_missing_error_text(self):
        cmd = ('pvesh','get','/nodes/fixture/replication','--output-format','json')
        for fields, expected in [({'disable':'0', 'fail_count':2}, 'warning'),
                                 ({'disable':'1', 'fail_count':2}, 'observation'),
                                 ({'last_sync':NOW+500}, 'unverified'),
                                 ({'disable':'unknown'}, 'unverified')]:
            self.ctx.responses[cmd]=(0,json.dumps([{'id':'101-0','last_sync':NOW-100, **fields}]))
            self.assertEqual(self.result(checks._replication_state)['classification'], expected)
        for body in ('{}', 'null', '[3]'):
            self.ctx.responses[cmd]=(0,body)
            self.assertEqual(self.result(checks._replication_state)['classification'], 'unverified')

    def test_old_snapshot_cpu_is_not_current_cpu(self):
        self.ctx.qemu_configs={200:'name: fixture\n[snapshot]\ncpu: host\n'}
        self.assertEqual(self.result(checks._cpu_host_type)['classification'], 'conformant')

    def test_lynis_report_age_qualifies_the_warnings_it_came_with(self):
        """The age describes the report, not the host, so it rides with
        the warnings it qualifies instead of standing as a check.

        Reading "no warnings" without knowing the audit ran in June is
        reading something else entirely.
        """
        with patch.dict(self.ctx.lynis_report, {'mtime': NOW - 90 * 86400}):
            result = self.result(checks._lynis_warnings)
            self.assertEqual(result['summary_key'], 'noneStale')
            self.assertEqual(result['affected'][0]['reason_key'], 'lynisReportStale')
            self.assertEqual(result['affected'][0]['classification'], 'observation')
        # A recent report with nothing to report is simply conformant.
        self.assertEqual(self.result(checks._lynis_warnings)['classification'],
                         'conformant')
        # An unusable date does not become an age, and does not stop the
        # warnings from being reported.
        for fields in ({'mtime': NOW + 86400}, {'complete': False}):
            with patch.dict(self.ctx.lynis_report, fields):
                result = self.result(checks._lynis_warnings)
                self.assertNotIn('Stale', str(result.get('summary_key')))

    def test_guests_profile_limits_checks_and_requires_one_run_selection(self):
        selected = audit_profiles.selected_checks("guests", engine.registered_checks())
        self.assertEqual({check.area for check in selected}, {"guests"})
        self.assertTrue({"guests.privileged_containers", "guests.qemu_without_agent",
                         engine.audit_lxc.CHECK, engine.audit_vm.SUPPORT} <= {c.check_id for c in selected})
        self.assertEqual(audit_profiles.sections("guests"), ("identity", "guests"))
        for guest in (engine.audit_lxc, engine.audit_vm):
            item = {"vmid": 101, "identity": "a" * 64}
            self.assertEqual(guest.selection([item], "guests", None), {101: "a" * 64})
            with self.assertRaises(ValueError):
                guest.selection([item], "guests", {"security"})

    def test_profiles_cover_their_declared_scope(self):
        all_checks = engine.registered_checks()
        for name, spec in audit_profiles.PROFILES.items():
            actual = {c.check_id for c in audit_profiles.selected_checks(name, all_checks)}
            expected = set(EXPECTED) if spec['areas'] is None else {
                c.check_id for c in all_checks if c.area in spec['areas'] or c.check_id in spec['include']}
            self.assertEqual(actual, expected, name)

    def test_backup_age_needs_the_current_kind_after_vmid_reuse(self):
        stamp = time.strftime("%Y_%m_%d-%H_%M_%S", time.localtime(NOW - 60))
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 60))
        for vmid, other, ext, pbs in ((101, "qemu", "vma", "vm"), (200, "lxc", "tar", "ct")):
            for storage_type, archive in (("dir", f"vzdump-{other}-{vmid}-{stamp}.{ext}.zst {ext}.zst"),
                                          ("pbs", f"{pbs}/{vmid}/{iso} pbs-{pbs}")):
                self.ctx.storages[0]["type"] = storage_type
                for column in ("", f" {vmid}"):
                    with self.subTest(archive=archive, column=column):
                        inventory = HEADER + f"backups:backup/{archive} backup 1024{column}\n"
                        self.ctx.responses[("pvesm", "list", "backups")] = (0, inventory)
                        result = self.result(checks._last_backup_age)
                        self.assertEqual({row["vmid"] for row in result["affected"]}, {101, 200})
                        self.assertFalse(result["incomplete"])

    def test_backup_age_rejects_disagreement_and_keeps_the_older_matching_copy(self):
        cmd = ("pvesm", "list", "backups")
        self.ctx.storages[0]["type"] = "pbs"
        self.ctx.qemu_configs = {}
        def line(group, vmid, age):
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - age))
            return f"backups:backup/{group}/{vmid}/{stamp} pbs-{group} backup 1024 101\n"
        for invalid in (line("ct", 102, 60), line("ct", 101, 60).split()[0] + "\n"):
            self.ctx.responses[cmd] = (0, HEADER + invalid)
            self.assertEqual(self.result(checks._last_backup_age)["classification"], "unverified")
        self.ctx.responses[cmd] = (0, HEADER + line("vm", 101, 60) + line("ct", 101, 7 * 86400))
        row = self.result(checks._last_backup_age)["affected"][0]
        self.assertEqual(row["reason_key"], "olderThanSchedule")
        self.ctx.responses[cmd] = (0, HEADER + line("ct", 101, 60))
        self.assertEqual(self.result(checks._last_backup_age)["classification"], "conformant")

    def test_backup_age_rejects_other_storage_or_incompatible_volume_type(self):
        self.ctx.qemu_configs = {}
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 60))
        stamp = time.strftime("%Y_%m_%d-%H_%M_%S", time.localtime(NOW - 60))
        local = f"vzdump-lxc-101-{stamp}.tar.zst tar.zst"
        snapshot = f"ct/101/{iso} pbs-ct"
        for kind, other, wrong_type in (("dir", local, snapshot), ("pbs", snapshot, local)):
            self.ctx.storages[0]["type"] = kind
            for row in (f"other:backup/{other}", f"backups:backup/{wrong_type}"):
                for column in ("", " 101"):
                    with self.subTest(row=row, column=column):
                        inventory = HEADER + f"{row} backup 1024{column}\n"
                        self.ctx.responses[("pvesm", "list", "backups")] = (0, inventory)
                        self.assertEqual(self.result(checks._last_backup_age)["classification"], "unverified")

    def test_pbs_verification_rejects_other_storage_and_local_archives(self):
        for volid in ("other:backup/ct/101/date", "pbs:backup/vzdump-lxc-101-date.tar.zst"):
            with self.subTest(volid=volid):
                other = self.snapshot(volid=volid)
                self.ctx.responses[PBS_CMD] = (0, json.dumps([other]))
                self.assertEqual(self.result(checks._backup_verification)["classification"], "unverified")
                self.ctx.responses[PBS_CMD] = (0, json.dumps([other, self.snapshot("failed", ctime=NOW-10)]))
                result = self.result(checks._backup_verification)
                self.assertTrue(result["incomplete"])
                self.assertEqual(result["affected"][0]["reason_key"], "verificationFailedOnly")

    def test_pbs_verification_and_fallback_stay_with_the_same_guest_kind(self):
        def grade(*entries):
            self.ctx.responses[PBS_CMD] = (0, json.dumps(entries))
            return self.result(checks._backup_verification)

        for vmid, own, other in ((101, "ct", "vm"), (200, "vm", "ct")):
            def sample(kind, state, age):
                return self.snapshot(state, vmid=vmid, ctime=NOW - age,
                                     volid=f"pbs:backup/{kind}/{vmid}/date-{age}")
            self.assertIsNone(grade(sample(other, "ok", 1)))
            failure = sample(own, "failed", 10)
            for old in (sample(other, "ok", 1), sample(other, "ok", 20)):
                self.assertEqual(grade(failure, old)["affected"][0]["reason_key"],
                                 "verificationFailedOnly")
            self.assertEqual(grade(failure, sample(own, "ok", 20))["affected"][0]["reason_key"],
                             "verificationFailedWithFallback")
            self.assertEqual(grade(sample(own, "ok", 20), sample(other, "failed", 1))["classification"],
                             "conformant")
        for bad in (self.snapshot(subtype="qemu"), self.snapshot(volid="pbs:backup/ct/200/date"),
                    self.snapshot(volid=None), self.snapshot(ctime=NOW+600)):
            self.assertEqual(grade(bad)["classification"], "unverified")
            result = grade(bad, self.snapshot("failed", ctime=NOW-10))
            self.assertEqual(result["affected"][0]["reason_key"], "verificationFailedOnly")
            self.assertTrue(result["incomplete"])

    def test_pbs_verification_does_not_skip_local_copies_with_an_unknown_owner(self):
        def grade(*entries):
            self.ctx.responses[PBS_CMD] = (0, json.dumps(entries))
            return self.result(checks._backup_verification)

        for vmid, kind, other in ((101, "ct", "vm"), (200, "vm", "ct")):
            verified = self.snapshot(vmid=vmid, volid=f"pbs:backup/{kind}/{vmid}/older")
            latest = self.snapshot("failed", ctime=NOW-10, vmid=vmid,
                                   volid=f"pbs:backup/{kind}/{vmid}/latest")
            for change in ({"vmid": None}, {"vmid": "?"}, {"vmid": 999}, {"content": None},
                           {"vmid": f"0{vmid}"}, {"vmid": str(vmid).replace("0", "０")},
                           {"vmid": 999, "subtype": other}):
                with self.subTest(vmid=vmid, change=change):
                    result = grade(verified, {**latest, **change})
                    self.assertEqual(result["classification"], "unverified")
                    self.assertTrue(result["incomplete"])
                    self.assertEqual(result["summary_key"], "evaluationFailed")

            # A shared server can retain a previous guest of the other kind.
            unrelated = {**latest, "vmid": None, "volid": f"pbs:backup/{other}/{vmid}/old"}
            self.assertEqual(grade(verified, unrelated)["classification"], "conformant")
            for subtype in (None, "", kind, "lxc" if kind == "ct" else "qemu"):
                with self.subTest(vmid=vmid, subtype=subtype):
                    result = grade(verified, {**latest, "vmid": str(vmid), "subtype": subtype})
                    self.assertFalse(result["incomplete"])
                    self.assertEqual(result["affected"][0]["reason_key"], "verificationFailedWithFallback")

    def test_backup_verification_newest_not_oldest_and_each_destination(self):
        """The newest copy is what is graded, and never as critical.

        The audit performs no restore, so it cannot demonstrate that
        recovery is impossible; what it can say is whether anything
        else verified.
        """
        for older, newest, expected in [('failed','ok','conformant'), ('ok','failed','warning')]:
            self.ctx.responses[PBS_CMD]=(0,json.dumps([self.snapshot(older,ctime=NOW-500), self.snapshot(newest)]))
            self.assertEqual(self.result(checks._backup_verification)['classification'], expected)
        self.ctx.storages.append({'id':'second','type':'pbs'})
        self.ctx.responses[tuple(x.replace('/pbs/', '/second/') for x in PBS_CMD)] = (1,'unavailable')
        result = self.result(checks._backup_verification)
        self.assertEqual(result['classification'], 'warning')
        self.assertTrue(result['incomplete'])

    def test_verified_copies_of_one_guest_are_not_counted_as_guests(self):
        self.ctx.storages.append({'id': 'second', 'type': 'pbs'})
        second = {**self.snapshot('ok'), 'volid': self.snapshot('ok')['volid'].replace('pbs:', 'second:', 1)}
        self.ctx.responses[PBS_CMD] = (0, json.dumps([self.snapshot('ok')]))
        self.ctx.responses[tuple(x.replace('/pbs/', '/second/') for x in PBS_CMD)] = (0, json.dumps([second]))
        result = self.result(checks._backup_verification)
        self.assertEqual((result['summary_key'], result['summary_params']), ('allVerified', {'total': '2'}))
        messages = Path(__file__).resolve().parents[1] / 'AppImage/messages'
        text = json.loads((messages / 'en/common.json').read_text())['audit']['checks']['backup']['verification_state']
        self.assertEqual(text['summary']['allVerified'].replace('{total}', '2'),
                         '2 of 2 newest copies have been verified intact')

    def test_verification_empty_missing_unknown_and_malformed(self):
        for body in ('{}', 'null', 'invalid', '[3]'):
            self.ctx.responses[PBS_CMD]=(0,body)
            self.assertEqual(self.result(checks._backup_verification)['classification'], 'unverified')
        for state, expected in [('none','observation'), ('unexpected','unverified')]:
            self.ctx.responses[PBS_CMD]=(0,json.dumps([self.snapshot(state)]))
            self.assertEqual(self.result(checks._backup_verification)['classification'], expected)
        self.ctx.responses[PBS_CMD]=(0,'[]')
        self.assertIsNone(self.result(checks._backup_verification))

    def test_backup_tasks_do_not_count_unknown_status_as_success(self):
        for status, expected in [('','unverified'),('running','unverified'),('job errors','warning'),('OK','conformant')]:
            self.ctx.responses[TASK_CMD]=(0,json.dumps([{'type':'vzdump','status':status}]))
            self.assertEqual(self.result(checks._backup_job_results)['classification'], expected)
        self.ctx.responses[TASK_CMD]=(1,'offline')
        self.assertEqual(self.result(checks._backup_job_results)['classification'], 'unverified')

    def test_backup_task_recovers_guest_from_upid(self):
        upid = 'UPID:fixture:001234:00ABCDEF:68BD1234:vzdump:106:root@pam:'
        self.ctx.responses[TASK_CMD] = (0, json.dumps([{
            'type': 'vzdump', 'status': 'job errors', 'upid': upid,
            'starttime': NOW - 60,
        }]))
        result = self.result(checks._backup_job_results)
        self.assertEqual(result['affected'][0]['vmid'], 106)
        self.assertEqual(result['affected'][0]['upid'], upid)

    def test_filesystem_partial_data_keeps_known_pressure(self):
        for row, expected in [('/ 91% 10% 100 9','warning'),('/ 20% 95% 100 80','warning'),('/ 20% - 100 80','unverified')]:
            self.ctx.responses[DF_CMD]=(0,'header\n'+row+'\n')
            self.assertEqual(self.result(checks._filesystem_capacity)['classification'], expected)
        self.ctx.responses[DF_CMD]=(1,'header\n/ 91% 10% 100 9\ndf: missing path\n')
        result=self.result(checks._filesystem_capacity)
        self.assertEqual(result['classification'],'warning'); self.assertTrue(result['incomplete'])
        self.ctx.responses[DF_CMD]=(1,'df: failure')
        self.assertEqual(self.result(checks._filesystem_capacity)['classification'],'unverified')

    def test_pool_status_failure_is_not_healthy(self):
        self.ctx.responses[('zpool','status','tank')]=(1,'unavailable')
        self.assertEqual(self.result(checks._pool_integrity)['classification'],'unverified')
        self.ctx.responses[('zpool','list','-H','-o','name,health')]=(0,'tank\tFAULTED\n')
        result=self.result(checks._pool_integrity)
        self.assertEqual(result['classification'],'critical'); self.assertTrue(result['incomplete'])

    def test_pool_counters_are_reported_without_claiming_current_failure(self):
        self.ctx.responses[('zpool','status','tank')]=(0,'state: ONLINE\n disk ONLINE 0 0 7\n')
        result=self.result(checks._pool_integrity)
        self.assertEqual(result['classification'],'warning')
        self.assertIn('not necessarily',result['evidence'])

    def test_cache_rebuild_is_not_a_repository_refresh(self):
        self.ctx.files.pop('/var/lib/apt/periodic/update-success-stamp')
        self.ctx.files['/var/cache/apt/pkgcache.bin']='rebuilt just now'
        self.assertEqual(self.result(checks._update_chain)['classification'],'unverified')
        self.ctx.files['/var/lib/apt/periodic/update-success-stamp']=''
        self.stamps['/var/lib/apt/periodic/update-success-stamp']=NOW-8*86400
        self.assertEqual(self.result(checks._update_chain)['classification'],'warning')
        self.stamps['/var/lib/apt/periodic/update-success-stamp']=NOW+86400
        self.assertEqual(self.result(checks._update_chain)['classification'],'unverified')

    def test_notification_no_history_or_error_does_not_prove_delivery(self):
        for payload in ({'history':[]}, {'history':[], 'error':'locked'}, {'history':[{'channel':'telegram','success':'0'}]}):
            self.histories['telegram']=payload
            self.assertEqual(self.result(checks._notification_delivery)['classification'],'unverified')

    def test_notification_recovery_and_disabled_channel(self):
        self.histories['telegram']['history'].append({'channel':'telegram','success':0,'sent_at':NOW-10})
        self.channels['email']={'enabled':False,'configured':True}
        self.assertEqual(self.result(checks._notification_delivery)['classification'],'conformant')
        self.histories['telegram']['history'].insert(0,{'channel':'telegram','success':0,'error_message':'fixture error'})
        result=self.result(checks._notification_delivery)
        self.assertEqual(result['classification'],'warning')
        self.assertEqual(result['affected'][0]['last_error'],'fixture error')

    def test_notification_misconfiguration_and_unknown_channel_results(self):
        self.channels['email']={'enabled':True,'configured':False}
        self.histories['telegram']={'history':[]}
        result=self.result(checks._notification_delivery)
        self.assertEqual(result['classification'],'warning'); self.assertTrue(result['incomplete'])
        self.channels={}
        self.assertEqual(self.result(checks._notification_delivery)['classification'],'observation')

    def test_certificate_just_expired_is_expired(self):
        self.ctx.responses[('date','-d','fixture','+%s')]=(0,str(NOW-1))
        result=self.result(checks._certificate_expiry)
        self.assertEqual(result['classification'],'warning')
        self.assertEqual(result['summary_key'],'expired')

    def test_kernel_next_boot_is_the_pin_or_the_newest_retained(self):
        """Without a pin the boot tool starts the newest kernel it keeps.

        Reading that as undetermined made the check unverifiable on every
        host that never pinned one, which is most of them.
        """
        cmd=('proxmox-boot-tool','kernel','list')
        # Retained across both lists; the newest of them is what boots.
        self.ctx.responses[cmd]=(0,'Manually selected kernels:\n6.9.0-1-pve\nAutomatically selected kernels:\n6.8.12-1-pve\n')
        result = self.result(checks._kernel_current)
        self.assertEqual(result['summary_key'],'newerSelected')
        self.assertIn('6.9.0-1-pve', result['evidence'])
        # The running kernel already being the newest retained is the
        # ordinary state of a host that rebooted after its last upgrade.
        self.ctx.responses[cmd]=(0,'Automatically selected kernels:\n6.8.12-1-pve\n6.7.0-1-pve\n')
        self.assertEqual(self.result(checks._kernel_current)['classification'],'conformant')
        # An explicit pin still wins over the retention lists.
        self.ctx.responses[cmd]=(0,'Pinned kernel:\n6.8.12-1-pve\nKernel pinned on next-boot:\n6.9.0-1-pve\n')
        self.assertEqual(self.result(checks._kernel_current)['summary_key'],'newerSelected')

    def test_empty_ntp_and_ssh_output_do_not_prove_configuration(self):
        self.ctx.responses[('timedatectl','show','-p','NTP','-p','NTPSynchronized')]=(0,'')
        self.assertEqual(self.result(checks._time_sync)['classification'],'unverified')
        self.ctx.responses[('sshd','-T')]=(0,'permitrootlogin yes\n')
        self.assertEqual(self.result(checks._ssh_root_login)['classification'],'unverified')

    def test_bond_unknown_member_not_claimed_as_link_failure(self):
        self.ctx.files['/proc/net/bonding/bond0']='Slave Interface: eth0\n'
        self.assertEqual(self.result(checks._bond_members)['classification'],'unverified')
        self.ctx.files['/proc/net/bonding/bond0']='Slave Interface: eth0\nMII Status: down\n'
        self.assertEqual(self.result(checks._bond_members)['classification'],'critical')

    def test_policy_exemption_and_unstated_backups(self):
        self.ctx.policy=audit_policy.Policy({'defaults':{'backup':'not_required'}})
        self.assertIsNone(self.result(checks._last_backup_age))
        self.ctx.policy=audit_policy.Policy()
        self.ctx.vzdump_jobs=''
        self.assertEqual(self.result(checks._guest_coverage)['classification'],'observation')
        self.ctx.policy=audit_policy.Policy({'defaults':{'backup':'required'}})
        self.assertEqual(self.result(checks._guest_coverage)['classification'],'warning')


class VmReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for key in ("PVE_DIR", "PROC_DIR", "QEMU_RUN_DIR"):
            p = patch.object(audit_vm.pve_mirror, key, str(root))
            p.start()
            self.addCleanup(p.stop)
        (root / "qemu-server").mkdir()
        (root / "123").mkdir()
        self.config = root / "qemu-server/200.conf"
        self.text = "ostype: l26\nagent: enabled=1\nname: qa\n# private\n"
        self.config.write_text(self.text)
        self.pid = root / "200.pid"
        self.pid.write_text("123\n")
        (root / "123/cmdline").write_bytes(b"kvm\0-pidfile\0" + bytes(self.pid) + b"\0")
        self.stat = root / "123/stat"
        self.stat.write_text("123 (kvm) S " + "0 " * 18 + "100")
        self.ctx = Context(qemu_configs={200: self.text}, _check_deadline=999, _run_deadline=888)
        self.ctx._once = lambda key, fn: date(2026, 12, 1)
        self.ctx.files["/usr/share/distro-info/debian.csv"] = (
            "version,release,eol\n12,2023-06-10,2026-06-10\n13,2025-08-09,2028-08-09\n")
        self.ctx.files["/usr/share/distro-info/ubuntu.csv"] = (
            "version,release,eol\n22.04 LTS,2022-04-21,2027-01-30\n")
        probe = patch.object(audit_vm.native, "bounded_run")
        self.run = probe.start()
        self.addCleanup(probe.stop)
        self.row, = audit_vm.choices(self.ctx)
        self.ctx.vm_targets = {200: self.row["identity"]}

    def test_selected_vm_config_changes_require_the_same_qemu_process_and_node_boot(self):
        def sample(extra, identity=None):
            self.ctx.qemu_configs[200] = self.text + extra
            self.config.write_text(self.ctx.qemu_configs[200])
            self.ctx.vm_targets = {200: identity or audit_vm.choices(self.ctx)[0]["identity"]}
            self.ctx.vm_activity = {"200": audit_vm.config_sample(self.ctx.node, 200, self.ctx.vm_targets[200])}
            return {"metadata": {"host": self.ctx.node, "boot_id": "boot",
                "vm_targets": {"200": self.ctx.vm_targets[200]}, "vm_activity": self.ctx.vm_activity}}

        before = sample("memory: 1024\nnet0: virtio,bridge=private\ncipassword: password\n")
        after = sample("memory: 2048\nscsi0: hidden:disk\n[PENDING]\nnet1: virtio\n[snap]\nusb0: host=1\n")
        self.run.assert_not_called()
        for value in ("private", "password", "1024", "2048", "hidden", "net1", "usb0"):
            self.assertNotIn(value, json.dumps([before, after]))
        compare = audit_vm.compare_config
        self.assertEqual(compare(before, after),
                         {"200": {"added": ["scsi0"], "removed": ["net0"], "modified": ["memory"]}})
        self.assertEqual(compare(after, before)["200"]["added"], ["net0"])
        self.assertFalse(compare(before, before))
        self.assertFalse(compare(None, after))
        for key in ("host", "boot_id", "vm_targets", "vm_activity"):
            old = {"metadata": {**before["metadata"], key: None}}
            self.assertEqual(compare(old, after), {"200": None} if key != "vm_targets" else {})
        invalid = sample("memory: 3072\n", identity=before["metadata"]["vm_targets"]["200"])
        self.assertEqual(invalid["metadata"]["vm_activity"], {"200": None})
        self.assertEqual(compare(before, invalid), {"200": None})
        self.stat.write_text("123 (kvm) S " + "0 " * 18 + "101")
        self.assertEqual(compare(before, sample("memory: 3072\n")), {"200": None})

    def check(self, data, **extra):
        self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": data, **extra})
        return audit_vm.release_support(self.ctx)

    def services(self, text, **extra):
        self.ctx._once = engine.AuditContext()._once
        self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": text, **extra})
        return audit_vm.services(self.ctx)

    def test_service_check_is_opt_in_and_caches_only_states(self):
        self.assertIsNone(audit_vm.services(Context()))
        self.run.assert_not_called()
        result = self.services("ActiveState=active\n\nActiveState=failed\nSubState=failed\nResult=timeout\nNRestarts=4\n")
        self.assertEqual(result["classification"], "warning")
        self.assertEqual(result["affected"][0]["reason_key"], "lxcServiceFailed")
        self.assertEqual(result["affected"][0]["type"], "qemu")
        self.assertNotIn("timeout", str(result))
        self.assertEqual(result, audit_vm.services(self.ctx))
        self.run.assert_called_once_with(
            ["/usr/sbin/qm", "guest", "exec", "200", "--timeout", "2", "--", "/usr/bin/systemctl",
             "show", "--no-pager", "--property=ActiveState,SubState,Result,NRestarts", "*.service"],
            888, output_bytes=131072)
        self.assertEqual(self.services("ActiveState=inactive\n")["classification"], "conformant")

    def test_service_failures_do_not_masquerade_as_healthy_guests(self):
        for text in ("", "ActiveState=active", "Name=private\n", "ActiveState=active\nActiveState=failed\n",
                     "ActiveState=unknown\n", "ActiveState=active\n\nSubState=private\n"):
            result = self.services(text)
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("private", str(result))
        for extra in ({"out-truncated": 1}, {"exitcode": 1}, {"err-data": "no systemd"}):
            self.assertTrue(self.services("ActiveState=active\n", **extra)["incomplete"])
        self.ctx.vm_targets[201] = "b" * 64
        mixed = self.services("ActiveState=failed\n")
        self.assertEqual(mixed["classification"], "warning")
        self.assertTrue(mixed["incomplete"])
        self.assertEqual(mixed["summary_params"], {"selected": "200, 201", "found": 1, "unread": 1})
        self.run.reset_mock()
        self.pid.unlink()
        self.assertEqual(self.services("ActiveState=active\n")["classification"], "unverified")
        self.run.assert_not_called()

    def test_vm_fail2ban_separates_package_service_and_counts(self):
        check = checks._vm_fail2ban
        self.assertIsNone(check(Context()))
        self.run.assert_not_called()
        def reply(data):
            return json.dumps({"exited": 1, "exitcode": 0, "out-data": data})
        release = reply("ID=debian\nVERSION_ID=13\n")
        active = "LoadState=loaded\nActiveState=active\nSubState=running\n"
        counts = "[{'private': ['192.0.2.3']}, {'other': ['192.0.2.3']}]\n"
        for state, bans, reason, classification in (
            ("absent\n", None, "lxcFail2banAbsent", "conformant"),
            (active.replace("active", "inactive").replace("running", "dead"), None,
             "lxcFail2banInactive", "observation"),
            (active.replace("active", "failed").replace("running", "failed"), None,
             "lxcFail2banFailed", "observation"),
            (active.replace("loaded", "not-found"), None, "lxcFail2banUnknown", "unverified"),
            ("absent\nprivate\n", None, "lxcFail2banUnknown", "unverified"),
            (active, counts, "lxcFail2banRunning", "conformant"),
            (active, counts[:-2] + "\n", "lxcFail2banCountsUnknown", "unverified"),
        ):
            self.run.reset_mock()
            self.run.side_effect = [release, reply(state)] + ([reply(bans)] if bans else [])
            result = check(self.ctx)
            self.assertEqual(self.run.call_count, 3 if bans else 2)
            self.assertEqual(result["classification"], classification)
            row, = json.loads(result["evidence"])
            self.assertEqual(row["reason_key"], reason)
            if result["affected"]:
                self.assertEqual(result["affected"][0]["type"], "qemu")
            if bans == counts:
                self.assertEqual((row["jails"], row["bans"]), (2, 2))
            self.assertNotIn("192.0.2", str(result))
            self.assertNotIn("private", str(result))
        self.run.side_effect = [reply("ID=fedora\n")]
        self.assertTrue(check(self.ctx)["incomplete"])
        self.pid.unlink()
        self.run.reset_mock()
        self.assertTrue(check(self.ctx)["incomplete"])
        self.run.assert_not_called()

    def test_vm_network_uses_fixed_reads_and_keeps_only_the_verdict(self):
        header = "State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
        rules = {"nftables": [{"metainfo": {"json_schema_version": 1}}]}
        for check in (checks._vm_wildcard_tcp, checks._vm_nft_input):
            self.assertIsNone(check(Context()))
        self.run.assert_not_called()
        for check, command, clean, issue in (
            (checks._vm_wildcard_tcp, audit_lxc._SS, header,
             header + "LISTEN 0 42 0.0.0.0:9001 0.0.0.0:*\n"),
            (checks._vm_nft_input, audit_lxc._NFT,
             json.dumps({"nftables": rules["nftables"] + [{"chain": {"family": "inet", "table": "filter",
                         "name": "in", "hook": "input", "policy": "drop", "type": "filter"}}]}) + "\n",
             json.dumps(rules) + "\n"),
        ):
            for payload, expected in ((None, "unverified"), ("broken\n", "unverified"),
                                      (clean, "conformant"), (issue, "observation")):
                with patch.object(audit_vm, "_read", return_value=payload) as read:
                    result = check(self.ctx)
                read.assert_called_once_with(self.ctx, 200, self.row["identity"], command, output_bytes=131072)
                self.assertEqual(result["classification"], expected)
                self.assertNotIn("9001", str(result))
                if result["affected"]:
                    self.assertEqual(result["affected"][0]["type"], "qemu")

    def test_access_checks_reject_malformed_agent_output_and_changed_vm(self):
        self.ctx.access_targets = {200}
        for data in ("1\n0", "1\n0\nprivate\n", "2\n0\n"):
            self.ctx._once = engine.AuditContext()._once
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": data})
            result = checks._vm_root_keys(self.ctx)
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("private", str(result))
        self.ctx._once = engine.AuditContext()._once
        self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": "1\n1\n"})
        def stopped(*args, **kwargs):
            self.pid.unlink()
            return self.run.return_value
        self.run.side_effect = stopped
        self.assertEqual(checks._vm_sudo_tags(self.ctx)["classification"], "unverified")

    def test_vm_empty_passwords_keeps_only_the_status(self):
        check = checks._vm_empty_passwords
        self.assertIsNone(check(Context()))
        self.run.assert_not_called()

        def run(text, **extra):
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": text, **extra})
            return check(self.ctx)

        self.assertEqual(run("0\n")["classification"], "conformant")
        self.run.assert_called_once_with(
            ["/usr/sbin/qm", "guest", "exec", "200", "--timeout", "2", "--", *audit_lxc._EMPTY],
            888, output_bytes=1024)
        result = run("12345\n")
        self.assertEqual(result["classification"], "observation")
        self.assertEqual(result["affected"][0]["reason_key"], "lxcEmptyPassword")
        self.assertEqual(result["affected"][0]["type"], "qemu")
        self.assertNotIn("12345", str(result))
        for text in ("", "0", "0\n0\n", "-1\n", "private NP\n"):
            result = run(text)
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcEmptyPasswordUnknown")
            self.assertNotIn("private", str(result))
        for extra in ({"out-truncated": 1}, {"exitcode": 1}, {"err-data": "unavailable"}):
            self.assertTrue(run("0\n", **extra)["incomplete"])
        self.ctx.vm_targets[201] = "b" * 64
        mixed = run("1\n")
        self.assertTrue(mixed["incomplete"])
        self.assertEqual(mixed["summary_params"], {"selected": "200, 201", "none": "—", "found": 1, "unread": 1})
        self.pid.unlink()
        self.run.reset_mock()
        self.assertEqual(run("0\n")["classification"], "unverified")
        self.run.assert_not_called()

    def test_vm_previous_shutdown_requires_a_known_marker(self):
        self.assertIsNone(checks._vm_previous_shutdown(Context()))
        self.run.assert_not_called()
        for data, expected in (("b07a249cd024414a82dd00cd181378ff\n", "warning"),
                               ("98268866d1d54a499c4e98921d93bc40\n", "conformant"),
                               ("39f53479d3a045ac8e11786248231fbf\n", "conformant"),
                               ("98268866d1d54a499c4e98921d93bc40\nprivate\n", "unverified"),
                               ("", "unverified")):
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": data})
            result = checks._vm_previous_shutdown(self.ctx)
            self.assertEqual(result["classification"], expected)
            self.assertNotIn("private", str(result))
        command = self.run.call_args.args[0]
        self.assertIn("--boot=-1", command)
        self.assertIn("--output-fields=MESSAGE_ID", command)
        # Each marker is matched together with the process that writes it.
        self.assertEqual(" ".join(command[command.index("_PID=1"):]).split(" + "), [
            "_PID=1 MESSAGE_ID=b07a249cd024414a82dd00cd181378ff",
            "_SYSTEMD_UNIT=systemd-logind.service MESSAGE_ID=98268866d1d54a499c4e98921d93bc40",
            "_PID=1 UNIT=shutdown.target MESSAGE_ID=39f53479d3a045ac8e11786248231fbf"])

    def test_vm_ssh_policy_shares_the_release_but_not_the_journal_opt_in(self):
        self.ctx.vm_ssh_failures = {200}
        self.assertIsNone(checks._vm_ssh_root(self.ctx))
        self.run.assert_not_called()
        self.ctx.vm_ssh_root = {200}
        self.ctx.vm_targets[201] = "b" * 64
        self.ctx._once = engine.AuditContext()._once
        self.run.side_effect = [json.dumps({"exited": 1, "exitcode": 0, "out-data": data})
                                for data in ('ID=ubuntu\nVERSION_ID="22.04"\n', "0 1\n", "enabled\n")]
        self.assertEqual(checks._vm_ssh_failures(self.ctx)["classification"], "conformant")
        result = checks._vm_ssh_root(self.ctx)
        self.assertEqual(result["summary_params"]["selected"], "200")
        self.assertEqual(result["affected"], [{"type": "qemu", "vmid": 200, "guest_identity": self.row["identity"],
                                               "reason_key": "lxcSshRootYes", "classification": "observation"}])
        self.assertEqual(self.run.call_count, 3)
        self.run.assert_called_with(
            ["/usr/sbin/qm", "guest", "exec", "200", "--timeout", "2", "--", "/usr/bin/timeout",
             "-k", "0.2", "1.5", *audit_vm._SSH_ROOT], 888, output_bytes=1024)

    def test_vm_ssh_policy_rejects_bad_or_stale_replies(self):
        self.ctx.vm_ssh_root = {200}
        def reply(data, **extra):
            return json.dumps({"exited": 1, "exitcode": 0, "out-data": data, **extra})

        self.ctx._once = engine.AuditContext()._once
        self.run.return_value = reply("ID=fedora\n")
        self.assertEqual(checks._vm_ssh_root(self.ctx)["classification"], "unverified")
        self.assertEqual(self.run.call_count, 1)
        self.ctx._once = engine.AuditContext()._once
        self.run.side_effect = [reply("ID=debian\n"), reply("disabled\nprivate\n"),
                                reply("disabled\n", exitcode=1), reply("absent\n", **{"err-truncated": 1}),
                                reply("restricted\n", **{"out-truncated": 1}), reply("enabled\n", signal=9)]
        for _ in range(5):
            result = checks._vm_ssh_root(self.ctx)
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcSshUnknown")
            self.assertNotIn("private", str(result))

        def replaced(*args, **kwargs):
            self.config.write_text(self.text + "# changed\n")
            return reply("disabled\n")

        self.run.side_effect = replaced
        self.assertEqual(checks._vm_ssh_root(self.ctx)["classification"], "unverified")
        self.run.reset_mock()
        self.assertEqual(checks._vm_ssh_root(self.ctx)["classification"], "unverified")
        self.run.assert_not_called()

    def test_vm_ssh_counts_share_the_release_read_and_only_query_opted_in_vms(self):
        check = checks._vm_ssh_failures
        self.assertIsNone(check(self.ctx))
        self.run.assert_not_called()
        self.ctx.vm_ssh_failures = {200}
        cache = engine.AuditContext()
        cache._cache["lxc:support-date"] = date(2026, 12, 1)
        self.ctx._once = cache._once
        self.run.side_effect = [json.dumps({"exited": 1, "exitcode": 0, "out-data": data})
                                for data in ('ID=debian\nVERSION_ID="13"\nNAME=private\n', "2 4\n")]
        self.assertEqual(audit_vm.release_support(self.ctx)["classification"], "conformant")
        self.ctx.vm_targets[201] = "b" * 64
        result = check(self.ctx)
        self.assertEqual(result["summary_params"], {"selected": "200", "counts": "200 (2/4)", "found": 1, "unread": 0})
        self.assertEqual(result["affected"], [{"type": "qemu", "vmid": 200, "guest_identity": self.row["identity"],
                                               "reason_key": "lxcSshFailures", "classification": "observation"}])
        self.assertNotIn("private", str(result) + str(cache._cache))
        self.assertEqual(self.run.call_count, 2)
        self.run.assert_called_with(
            ["/usr/sbin/qm", "guest", "exec", "200", "--timeout", "2", "--", "/usr/bin/timeout",
             "-k", "0.2", "1.5", *audit_lxc._SSH_FAILURES], 888, output_bytes=1024)

    def test_vm_ssh_no_evidence_or_invalid_reply_never_passes(self):
        self.ctx.vm_ssh_failures = {200}
        self.ctx._once = engine.AuditContext()._once
        self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": "ID=ubuntu\nVERSION_ID=22.04\n"})
        audit_vm.release_support(self.ctx)
        for data, reason in (("0 0\n", "lxcSshNoEntries"), ("0 201\n", "lxcSshLimited"),
                             ("1 201\n", "lxcSshFailures")):
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": data})
            result = checks._vm_ssh_failures(self.ctx)
            self.assertTrue(result["incomplete"])
            self.assertEqual(result["affected"][0]["reason_key"], reason)
        self.assertEqual(result["summary_params"]["counts"], "200 (1/200)")
        for extra in ({"out-truncated": 1}, {"err-truncated": 1}, {"exitcode": 124}, {"err-data": "private"},
                      {"out-data": "0 1\nprivate\n"}, {"out-data": "0 4"}, {"out-data": "6 5\n"}):
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": "0 1\n", **extra})
            result = checks._vm_ssh_failures(self.ctx)
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcSshJournalUnknown")
            self.assertNotIn("private", str(result))
        self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": "0 200\n"})
        self.assertEqual(checks._vm_ssh_failures(self.ctx)["classification"], "conformant")

    def test_vm_ssh_rejects_unsupported_or_replaced_guest(self):
        self.ctx.vm_ssh_failures = {200}
        for release in ("ID=alpine\n", "ID=ubuntu\nID=debian\n", ""):
            self.ctx._once = engine.AuditContext()._once
            self.run.reset_mock()
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": release})
            self.assertEqual(checks._vm_ssh_failures(self.ctx)["classification"], "unverified")
            self.run.assert_called_once()
            self.assertEqual(self.run.call_args.args[0][-2:], list(audit_lxc._RELEASE))

        def replaced(argv, *args, **kwargs):
            if argv[-1] == audit_lxc._SSH_FAILURES[-1]:
                self.stat.write_text("123 (kvm) S " + "0 " * 18 + "101")
                return json.dumps({"exited": 1, "exitcode": 0, "out-data": "0 1\n"})
            return json.dumps({"exited": 1, "exitcode": 0, "out-data": "ID=debian\nVERSION_ID=13\n"})

        self.ctx._once = engine.AuditContext()._once
        self.run.reset_mock()
        self.run.side_effect = replaced
        self.assertEqual(checks._vm_ssh_failures(self.ctx)["classification"], "unverified")
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(checks._vm_ssh_failures(self.ctx)["classification"], "unverified")
        self.assertEqual(self.run.call_count, 2)

    def test_vm_tls_is_separately_selected_and_bounded(self):
        self.assertIsNone(checks._vm_tls(self.ctx))
        self.run.assert_not_called()
        self.ctx.vm_tls = {200}
        self.ctx.vm_targets[201] = "b" * 64
        for data, expected in (("notAfter=Jan  1 00:00:00 2001 GMT\n", "warning"),
                               ("notAfter=Feb 30 00:00:00 2001 GMT\n", "unverified"),
                               ("notAfter=Jan  1 00:00:00 2099 GMT\n", "conformant"),
                               ("private\n", "unverified")):
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": data})
            result = checks._vm_tls(self.ctx)
            self.assertEqual(result["summary_params"]["selected"], "200")
            self.assertEqual(result["classification"], expected)
            self.assertNotIn("private", str(result))
        command = self.run.call_args.args[0]
        self.assertIn("/usr/bin/timeout", command)
        self.assertIn("127.0.0.1:443", command[-1])
        self.pid.unlink()
        self.run.reset_mock()
        self.assertTrue(checks._vm_tls(self.ctx)["incomplete"])
        self.assertTrue(checks._vm_previous_shutdown(self.ctx)["incomplete"])
        self.run.assert_not_called()

    def test_vm_tls_decision_does_not_survive_expiry_or_a_new_date(self):
        self.ctx.vm_tls = {200}

        def scope(state, date):
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": "data\n"})
            with patch.object(audit_vm.audit_lxc_activity, "certificate_expiry",
                              return_value={"state": state, "date": date}):
                result = checks._vm_tls(self.ctx)
            self.assertEqual(result["classification"], "warning")
            return audit_store.finding_scope(dict(result, check_id=audit_vm.TLS))

        soon = scope("soon", "2027-01-20")
        self.assertEqual(soon, scope("soon", "2027-01-20"))
        self.assertNotEqual(soon, scope("expired", "2027-01-20"))
        self.assertNotEqual(soon, scope("soon", "2027-01-21"))

    def test_vm_oom_is_opt_in_and_bound_to_the_running_guest(self):
        check = checks._vm_oom_kills
        self.assertIsNone(check(Context()))
        self.run.assert_not_called()

        def run(data, **extra):
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": data, **extra})
            return check(self.ctx)

        issue = run("oom_kill 43829\n")
        self.run.assert_called_once_with(
            ["/usr/sbin/qm", "guest", "exec", "200", "--timeout", "2", "--",
             "/bin/grep", "^oom_kill", "/proc/vmstat"], 888, output_bytes=16384)
        self.assertEqual(issue["classification"], "warning")
        self.assertEqual(issue["affected"][0]["reason_key"], "lxcOomKilled")
        self.assertEqual(issue["affected"][0]["type"], "qemu")
        self.assertNotIn("43829", str(issue))
        self.assertEqual(run("oom_kill 0\n")["classification"], "conformant")

        for data in ("", "oom_kill 0", "oom_kill 0\noom_kill 1\n", "oom_kill -1\n",
                     "oom_kill 18446744073709551616\n", "oom_kill private\n"):
            result = run(data)
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcOomUnknown")
            self.assertNotIn("private", str(result))
        for extra in ({"out-truncated": 1}, {"exitcode": 1}, {"err-data": "unavailable"}):
            self.assertTrue(run("oom_kill 0\n", **extra)["incomplete"])

        self.ctx.vm_targets[201] = "b" * 64
        mixed = run("oom_kill 1\n")
        self.assertTrue(mixed["incomplete"])
        self.assertEqual(mixed["summary_params"], {"selected": "200, 201", "found": 1, "unread": 1})
        self.run.reset_mock()
        self.pid.unlink()
        self.assertEqual(run("oom_kill 0\n")["classification"], "unverified")
        self.run.assert_not_called()

    def test_vm_restart_uses_the_same_service_snapshot(self):
        retry = "ActiveState=activating\nSubState=auto-restart\nResult=exit-code\nNRestarts=3\n"
        running = "ActiveState=active\nSubState=running\nResult=success\nNRestarts=900\n"
        self.assertEqual(self.services(retry)["classification"], "conformant")
        seen = checks._vm_restart_attempts(self.ctx)
        self.assertEqual(seen["classification"], "warning")
        self.assertEqual(seen["affected"][0]["reason_key"], "lxcRestartAttempts")
        self.assertNotIn("exit-code", str(seen))
        self.assertEqual(checks._vm_restart_attempts(self.ctx), seen)
        self.run.assert_called_once()

        # New assessment, new reading. Neither a historic counter nor a
        # counter from another unit proves the current retry is repeated.
        for data, expected in ((running, "conformant"),
                               (retry.replace("=3", "=2") + "\n" + running, "conformant"),
                               (retry.replace("exit-code", "success"), "conformant"),
                               (retry.replace("auto-restart", "auto-restart-queued"), "warning"),
                               ("ActiveState=failed\n", "unverified"),
                               ("ActiveState=private\n", "unverified")):
            with self.subTest(data=data):
                self.services(data)
                result = checks._vm_restart_attempts(self.ctx)
                self.assertEqual(result["classification"], expected)
                self.assertNotIn("private", str(result))
        self.services(retry, **{"out-truncated": 1})
        self.assertTrue(checks._vm_restart_attempts(self.ctx)["incomplete"])

    def test_vm_lynis_reads_only_opted_in_vm_and_uses_lxc_rules(self):
        self.assertIsNone(audit_vm.lynis(self.ctx))
        self.run.assert_not_called()
        self.ctx.vm_lynis = {200}
        self.ctx.vm_targets[201] = "b" * 64

        def check(data, **extra):
            self.run.return_value = json.dumps({"exited": 1, "exitcode": 0, "out-data": data, **extra})
            with patch.object(time, "time", return_value=NOW):
                return audit_vm.lynis(self.ctx)

        result = check(f"{NOW} 74 2\n")
        self.run.assert_called_once_with(
            ["/usr/sbin/qm", "guest", "exec", "200", "--timeout", "2", "--", *audit_lxc._LYNIS],
            888, output_bytes=16384)
        self.assertEqual(result["summary_params"], {"selected": "200", "reports": "200 (74/2/0)",
                                                    "found": 1, "unread": 0})
        self.assertEqual(result["affected"][0]["type"], "qemu")
        self.assertEqual(result["classification"], "warning")
        self.assertEqual(check(f"{NOW} 78 0\n")["classification"], "conformant")
        self.assertIsNone(check("absent\n"))
        stale = check(f"{NOW - 90 * 86400} 76 2\n")
        self.assertEqual(stale["affected"][0]["reason_key"], "lxcLynisOld")
        for text in ("", "warning[]=private\n", f"{NOW} 101 0\n", f"{NOW+301} 80 0\n"):
            invalid = check(text)
            self.assertEqual(invalid["classification"], "unverified")
            self.assertNotIn("private", str(invalid))
        for failure in ({"exitcode": 1}, {"out-truncated": 1}):
            self.assertTrue(check(f"{NOW} 74 0\n", **failure)["incomplete"])
        self.pid.unlink()
        self.run.reset_mock()
        self.assertEqual(check(f"{NOW} 78 0\n")["classification"], "unverified")
        self.run.assert_not_called()

    def test_inventory_and_command(self):
        self.run.assert_not_called()
        self.assertNotIn("private", str(self.row))
        for text in ("ostype: l26\n[PENDING]\nagent: 1", "ostype: win11\nagent: 1",
                     self.text + "lock: migrate", self.text + "template: 1"):
            self.ctx.qemu_configs = {200: text}
            self.assertEqual(audit_vm.choices(self.ctx), [])
        self.run.assert_not_called()
        self.assertEqual(self.check('ID=debian\nVERSION_ID="13"\n')["classification"], "conformant")
        self.run.assert_called_once_with(
            ["/usr/sbin/qm", "guest", "exec", "200", "--timeout", "2", "--", "/bin/cat", "/etc/os-release"],
            888, output_bytes=16384)
        warning = self.check("ID=debian\nVERSION_ID=12\nNAME=secret\n")
        self.assertEqual(warning["affected"][0]["reason_key"], "lxcSupportEnded")
        self.assertNotIn("secret", str(warning))
        result = self.check('ID="ubuntu"\nVERSION_ID=22.04\n')
        self.assertEqual(result["affected"][0]["reason_key"], "lxcSupportSoon")
        self.assertEqual(result["affected"][0]["type"], "qemu")

    def test_cannot_read_or_misreport_a_changed_vm(self):
        self.config.write_text(self.text + "cores: 2\n")
        self.assertEqual(self.check("")["classification"], "unverified")
        self.config.write_text(self.text)
        self.stat.write_text(self.stat.read_text().replace("100", "101"))
        self.assertEqual(self.check("")["classification"], "unverified")
        self.pid.unlink()
        self.assertEqual(self.check("")["classification"], "unverified")
        self.assertFalse(audit_vm.choices(self.ctx))
        self.run.assert_not_called()

    def test_config_with_invalid_bytes_keeps_its_identity(self):
        self.config.write_bytes(self.text.encode() + b"# \xff\n")
        self.ctx.qemu_configs = {200: self.config.read_text(errors="replace")}
        self.row, = audit_vm.choices(self.ctx)
        self.ctx.vm_targets = {200: self.row["identity"]}
        self.assertEqual(self.check('ID=debian\nVERSION_ID="13"\n')["classification"], "conformant")

    def test_stopped_during_read_and_failed_reads_do_not_pass(self):
        valid = "ID=debian\nVERSION_ID=13\n"
        for text in ("", "ID=arch\n", valid + "ID=ubuntu\n", valid + "VERSION_ID=13\n",
                     valid[:-1], "ID=debian\nVERSION_ID=$(id)\n", "ID=debian\nVERSION_ID=14\n"):
            self.assertEqual(self.check(text)["classification"], "unverified")
        for extra in ({"out-truncated": 1}, {"err-truncated": 1}, {"exitcode": 1}, {"exitcode": False},
                      {"err-data": "bad"}, {"exited": 0}, {"signal": 9}):
            self.assertTrue(self.check(valid, **extra)["incomplete"])
        self.run.side_effect = audit_vm.native.ProbeError("deadline")
        self.assertEqual(self.check(valid)["classification"], "unverified")
        def stop(*args, **kwargs):
            self.pid.unlink()
            return self.run.return_value
        self.run.side_effect = stop
        self.assertEqual(self.check(valid)["classification"], "unverified")


class LxcKernelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cgroup = patch.object(audit_lxc, "_CGROUP", root / "cgroups")
        cgroup.start()
        self.addCleanup(cgroup.stop)
        self.events = audit_lxc._CGROUP / "101" / "memory.events"
        self.events.parent.mkdir(parents=True)
        paths = patch.multiple(audit_lxc.native, LOCAL_CONFIG=root, UPDATE_LOCK_ROOT=root,
                               OCI_ROOT=root / "oci")
        paths.start()
        self.addCleanup(paths.stop)
        self.ctx = engine.AuditContext()
        self.ctx.begin_check()
        self.file = root / "101.conf"
        self.configure("debian")
        self.status = "status: running"
        self.packages = "installed dpkg\n"
        self.lynis = "absent\n"
        self.ssh_counts = "0 1\n"
        self.argv = []
        run = patch.object(audit_lxc.native, "bounded_run", side_effect=self.probe)
        run.start()
        self.addCleanup(run.stop)

    def configure(self, system, extra=""):
        config = f"ostype: {system}\nhostname: test\n{extra}[old]\nostype: alpine\nunprivileged: 1\n"
        self.file.write_text(config)
        self.ctx._cache["lxc_configs"] = {101: config}
        item, = audit_lxc.choices(self.ctx)
        self.ctx.lxc_targets = {101: item["identity"]}
        self.release = f'NAME="Never copied into a finding"\nID="{system}"\n'

    def probe(self, argv, deadline):
        self.assertLessEqual(deadline, self.ctx._check_deadline)
        self.argv.append(argv)
        if argv == ["pct", "status", "101"]:
            return self.status
        self.assertEqual(argv[:2], ["/usr/bin/env", "-i"])
        self.assertTrue(audit_lxc.guest_exec.is_command(argv[2:]))
        args = argv[argv.index("--") + 1:]
        if args == ["/usr/bin/systemctl", "show", "--no-pager",
                    "--property=ActiveState,SubState,Result,NRestarts", "*.service"]:
            if isinstance(self.services, Exception):
                raise self.services
            return self.services
        if args == list(activity._JOURNAL):
            self.assertIn("--output-fields=MESSAGE_ID", args[-1])
            return getattr(self, "journal", "")
        if args == list(audit_lxc._LYNIS):
            if isinstance(self.lynis, Exception):
                raise self.lynis
            return self.lynis
        if args == list(audit_lxc._SSH_FAILURES):
            if isinstance(self.ssh_counts, Exception):
                raise self.ssh_counts
            return self.ssh_counts
        if args == ["/usr/sbin/sshd", "-T"]:
            if isinstance(self.ssh, Exception):
                raise self.ssh
            return self.ssh
        if args == ["/usr/bin/ss", "-ltnO"]:
            if isinstance(self.ss, Exception):
                raise self.ss
            return self.ss
        if args == list(audit_lxc._ACCESS):
            return self.access
        if args == list(audit_lxc._EMPTY):
            self.assertIn("/usr/bin/passwd -Sa", args[1])
            if isinstance(self.count, Exception):
                raise self.count
            return self.count
        if args == ["/usr/sbin/nft", "-j", "list", "ruleset"]:
            if isinstance(self.nft, Exception):
                raise self.nft
            return self.nft
        if args == ["/bin/cat", "/etc/os-release"]:
            return self.release
        if args == ["/usr/bin/systemctl", "show", "--no-pager",
                    "--property=LoadState,ActiveState,SubState", "fail2ban.service"]:
            if isinstance(self.unit, Exception):
                raise self.unit
            return self.unit
        if args == ["/usr/bin/fail2ban-client", "banned"]:
            if isinstance(self.bans, Exception):
                raise self.bans
            return self.bans
        self.assertEqual(args, ["/usr/bin/dpkg-query", "-W", r"-f=${db:Status-Status} ${Package}\n"])
        if isinstance(self.packages, Exception):
            raise self.packages
        return self.packages

    def result(self, check=checks._lxc_kernel_images):
        # Each call represents a fresh assessment with the same selection.
        ctx = engine.AuditContext()
        ctx._check_deadline = self.ctx._check_deadline
        ctx.lxc_targets = self.ctx.lxc_targets
        return check(ctx)

    def test_access_observations_require_opt_in_and_share_one_attach(self):
        self.assertIsNone(checks._lxc_root_keys(self.ctx))
        self.assertIsNone(checks._lxc_sudo_tags(self.ctx))
        self.assertFalse(self.argv)
        self.ctx.access_targets = {101}
        self.access = "1\n?\n"
        self.assertEqual(checks._lxc_root_keys(self.ctx)["classification"], "observation")
        self.assertEqual(checks._lxc_sudo_tags(self.ctx)["classification"], "unverified")
        self.assertEqual(sum(cmd[-1] == audit_lxc._ACCESS[-1] for cmd in self.argv), 1)
        self.ctx._cache.pop("lxc:101:packages")
        self.status = "status: stopped"
        self.assertEqual(checks._lxc_sudo_tags(self.ctx)["affected"][0]["reason_key"], "lxcStopped")

    def test_systemd_failed_is_current_and_read_once_per_assessment(self):
        check = checks._lxc_failed_services
        self.assertEqual(self.result(check)["classification"], "unverified")
        self.packages += "installed systemd\n"
        self.services = "ActiveState=active\n\nActiveState=failed\n"
        result = check(self.ctx)
        self.assertEqual(result["classification"], "warning")
        self.assertEqual(result["affected"][0]["reason_key"], "lxcServiceFailed")
        self.services = "ActiveState=inactive\n"
        self.assertEqual(check(self.ctx), result)
        self.assertEqual(sum(cmd[-1] == "*.service" for cmd in self.argv), 1)
        self.assertEqual(self.result(check)["classification"], "conformant")
        self.status = "status: stopped"
        self.assertEqual(self.result(check)["affected"][0]["reason_key"], "lxcStopped")
        self.ctx.lxc_targets = {}
        self.assertIsNone(self.result(check))

    def test_empty_truncated_and_untrusted_service_output_is_not_a_pass(self):
        self.packages += "installed systemd\n"
        for self.services in ("", "ActiveState=active", "ActiveState=failed\n\n<script>\n",
                              audit_lxc.native.ProbeError("output_limit"), audit_lxc.native.ProbeError("timeout")):
            result = self.result(checks._lxc_failed_services)
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("<script>", str(result))
            self.assertTrue(result["incomplete"])
        checks._lxc_kernel_images(self.ctx)
        self.file.write_text("ostype: debian\nhostname: replaced\n")
        self.assertEqual(checks._lxc_failed_services(self.ctx)["classification"], "unverified")

    def test_restart_requires_current_failure_and_retries_for_the_same_service(self):
        check = checks._lxc_restart_attempts
        self.packages += "installed systemd\n"
        pending = "Result=exit-code\nNRestarts=3\nActiveState=activating\nSubState=auto-restart\n"
        healthy = "SubState=running\nActiveState=active\nNRestarts=900\nResult=success\n"
        self.services = pending + "\n" + healthy
        self.assertEqual(checks._lxc_failed_services(self.ctx)["classification"], "conformant")
        self.assertEqual(check(self.ctx)["affected"][0]["reason_key"], "lxcRestartAttempts")
        self.assertEqual(sum(cmd[-1] == "*.service" for cmd in self.argv), 1)
        for self.services in (pending + "\nActiveState=active\n", "ActiveState=active\n\n" + pending,
                              pending.replace("auto-restart", "auto-restart-queued")):
            self.assertEqual(self.result(check)["classification"], "warning")
        for self.services in (healthy, pending.replace("exit-code", "success"),
                              pending.replace("=3", "=2") + "\n" + healthy,
                              pending.replace("auto-restart", "start")):
            self.assertEqual(self.result(check)["classification"], "conformant")
        for self.services in ("ActiveState=failed\n", pending.replace("=3", "=-1"),
                              pending + "Result=signal\n", pending.replace("exit-code", "unknown"),
                              pending.replace("=3", "=" + "9" * 100)):
            self.assertEqual(self.result(check)["classification"], "unverified")
        self.status = "status: stopped"
        self.assertEqual(self.result(check)["affected"][0]["reason_key"], "lxcStopped")

    def test_existing_lynis_report_only_returns_bounded_numeric_results(self):
        self.ctx._cache["policy"] = audit_policy.Policy()
        now = int(time.time())
        self.lynis = f"{now} 64 3\n"
        report = checks._lxc_lynis_report(self.ctx)
        self.assertEqual(report["classification"], "warning")
        self.assertEqual(report["summary_params"]["reports"], "101 (64/3/0)")
        self.assertEqual(report["affected"][0]["reason_key"], "lxcLynisWarnings")
        self.assertEqual(checks._lxc_lynis_report(self.ctx), report)
        self.assertEqual(sum(a[-1] == audit_lxc._LYNIS[-1] for a in self.argv), 1)
        self.lynis = f"{now} 90 0\n"
        with patch.object(engine.AuditContext, "policy", audit_policy.Policy()):
            self.assertEqual(self.result(checks._lxc_lynis_report)["classification"], "conformant")
            self.lynis = f"{now - 29 * 86400} 95 0\n"
            self.assertEqual(self.result(checks._lxc_lynis_report)["classification"], "conformant")
            self.lynis = f"{now - 30 * 86400} 95 0\n"
            stale = self.result(checks._lxc_lynis_report)
            self.assertTrue(stale["incomplete"])
            self.assertEqual(stale["affected"][0]["reason_key"], "lxcLynisOld")

    def test_no_report_does_not_hide_another_guests_warnings(self):
        self.ctx._cache["policy"] = audit_policy.Policy()
        self.ctx.lxc_targets[102] = "b" * 64
        self.lynis = f"{int(time.time())} 78 1\n"
        self.ctx._cache["lxc:102:packages"] = {audit_lxc.LYNIS: "absent"}
        result = checks._lxc_lynis_report(self.ctx)
        self.assertEqual(result["classification"], "warning")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["summary_params"]["unread"], 1)
        self.assertEqual(result["affected"][1]["reason_key"], "lxcLynisMissing")

    def test_lynis_no_report_incomplete_stopped_and_hostile_output(self):
        self.lynis = "absent\n"
        self.assertIsNone(self.result(checks._lxc_lynis_report))
        for value in ("", "absent\nsecret", "1 101 0\n", "1 55 -1\n", "1 85 1",
                      "99999999999 90 0\n", "1 95 0\n1 95 0\n", audit_lxc.native.ProbeError("secret")):
            self.lynis = value
            result = self.result(checks._lxc_lynis_report)
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("secret", json.dumps(result))
        self.argv.clear()
        self.status = "status: stopped"
        self.assertEqual(self.result(checks._lxc_lynis_report)["affected"][0]["reason_key"], "lxcStopped")
        self.assertFalse(any(a[-1] == audit_lxc._LYNIS[-1] for a in self.argv))

    def test_selected_checks_share_one_read_and_keep_findings_independent(self):
        self.packages += "installed docker-ce\nhalf-configured test-pkg\ninstalled linux-image-amd64\n"
        docker = checks._lxc_privileged_docker(self.ctx)
        partial = checks._lxc_partial_packages(self.ctx)
        kernel = checks._lxc_kernel_images(self.ctx)
        self.assertEqual(len(self.argv), 5)
        self.assertEqual(docker["classification"], "observation")
        self.assertEqual(docker["affected"][0]["reason_key"], "lxcPrivilegedDocker")
        self.assertEqual(partial["classification"], "warning")
        self.assertEqual(partial["affected"][0]["reason_key"], "lxcPartialPackages")
        self.assertEqual(kernel["classification"], "warning")
        self.assertNotIn("test-pkg", json.dumps([docker, kernel, partial]))

    def test_fail2ban_rows_cover_the_selection_without_extra_probes(self):
        samples = ((2, 0), "absent", "lxcFail2banCountsUnknown", "lxcFail2banInactive",
                   "lxcFail2banFailed", "lxcStopped", "lxcUnreadable")
        for vmid, sample in enumerate(samples, 101):
            self.ctx.lxc_targets[vmid] = "a" * 64
            self.ctx._cache[f"lxc:{vmid}:packages"] = {audit_lxc.FAIL2BAN: sample}
        result = checks._lxc_fail2ban(self.ctx)
        self.assertEqual(result, checks._lxc_fail2ban(self.ctx))
        self.assertEqual(self.argv, [])
        self.assertEqual(result["summary_params"]["running"], "101 (2/0), 103 (?)")
        self.assertEqual([o["vmid"] for o in result["affected"]], list(range(103, 108)))
        rows = json.loads(result["evidence"])
        self.assertEqual(rows[:2], [
            {"vmid": 101, "classification": "conformant", "reason_key": "lxcFail2banRunning",
             "jails": 2, "bans": 0},
            {"vmid": 102, "classification": "conformant", "reason_key": "lxcFail2banAbsent"},
        ])
        self.assertEqual(rows[2:], [{k: item[k] for k in ("vmid", "classification", "reason_key")}
                                    for item in result["affected"]])
        self.ctx.lxc_targets = {}
        self.assertIsNone(checks._lxc_fail2ban(self.ctx))

    def test_fail2ban_only_reads_the_service_for_an_installed_package(self):
        for status in ("", "config-files fail2ban\n", "installed fail2ban-extra\n"):
            self.packages = "installed dpkg\n" + status
            result = self.result(checks._lxc_fail2ban)
            self.assertEqual(result["summary_params"]["absent"], "101")
            self.assertFalse(result["affected"])
        self.packages += "half-configured fail2ban\n"
        self.assertEqual(self.result(checks._lxc_fail2ban)["classification"], "unverified")
        self.status = "status: stopped"
        self.assertEqual(self.result(checks._lxc_fail2ban)["affected"][0]["reason_key"], "lxcStopped")
        self.assertFalse(any("/usr/bin/systemctl" in command for command in self.argv))

    def test_fail2ban_reads_once_and_does_not_conflate_package_and_service(self):
        self.packages += "installed fail2ban\n"
        self.unit = "LoadState=loaded\nActiveState=active\nSubState=running\n"
        self.bans = "[{'ssh': ['192.0.2.1', '2001:db8::1']}, {'other': ['192.0.2.1']}]\n"
        checks._lxc_kernel_images(self.ctx)
        report = checks._lxc_fail2ban(self.ctx)
        self.assertEqual(report["summary_params"]["running"], "101 (2/3)")
        self.assertNotIn("192.0.2.1", json.dumps(report))
        self.assertNotIn("ssh", json.dumps(report))
        self.assertEqual(checks._lxc_fail2ban(self.ctx)["classification"], "conformant")
        for binary in ("/usr/bin/dpkg-query", "/usr/bin/systemctl"):
            self.assertEqual(sum(binary in command for command in self.argv), 1)
        for active, sub, code in (("inactive", "dead", "lxcFail2banInactive"),
                                  ("failed", "failed", "lxcFail2banFailed")):
            self.unit = f"SubState={sub}\nLoadState=loaded\nActiveState={active}\n"
            result = self.result(checks._lxc_fail2ban)
            self.assertEqual(result["classification"], "observation")
            self.assertEqual(result["affected"][0]["reason_key"], code)

        self.assertEqual(sum("/usr/bin/fail2ban-client" in command for command in self.argv), 1)

    def test_ban_counts_are_not_assumed_zero_on_error(self):
        self.packages += "installed fail2ban\n"
        self.unit = "LoadState=loaded\nActiveState=active\nSubState=running\n"
        for self.bans, counts in (("[]\n", "0/0"), ("[{'sshd': []}]\n", "1/0")):
            report = self.result(checks._lxc_fail2ban)
            self.assertEqual(report["summary_params"]["running"], f"101 ({counts})")
        for self.bans in ("", "[]", "[{'a': []}, {'a': []}]\n", "[{'x': ['not-an-ip']}]\n",
                          "[{'a': ['192.0.2.1', '192.0.2.1']}]\n", "[{'<script>': []}]\n", audit_lxc.native.ProbeError("timeout")):
            report = self.result(checks._lxc_fail2ban)
            self.assertTrue(report["incomplete"])
            self.assertEqual(report["classification"], "unverified")
            self.assertEqual(report["summary_params"]["running"], "101 (?)")
            self.assertEqual(report["affected"][0]["reason_key"], "lxcFail2banCountsUnknown")
            self.assertNotIn("<script>", json.dumps(report))

    def test_fail2ban_invalid_service_read_never_leaks_output_or_masks_package_findings(self):
        self.packages += "installed fail2ban\ninstalled linux-image-amd64\n"
        for self.unit in ("", "ActiveState=active\n", "LoadState=loaded\nActiveState=active\nSubState=exited\n",
                          "LoadState=loaded\nActiveState=active\nSubState=running\n<script>\n",
                          "LoadState=not-found\nActiveState=inactive\nSubState=dead\n",
                          audit_lxc.native.ProbeError("timeout")):
            result = self.result(checks._lxc_fail2ban)
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcFail2banUnknown")
            self.assertNotIn("<script>", json.dumps(result))
        self.assertEqual(checks._lxc_fail2ban(self.ctx)["classification"], "unverified")
        self.assertEqual(checks._lxc_kernel_images(self.ctx)["classification"], "warning")

    def test_fail2ban_rejects_replaced_guest_between_reads(self):
        self.packages += "installed fail2ban\ninstalled linux-image-amd64\n"
        self.unit = "LoadState=loaded\nActiveState=active\nSubState=running\n"
        probe = self.probe
        def replace(argv, deadline):
            data = probe(argv, deadline)
            if argv[-1] == "fail2ban.service":
                self.file.write_text("ostype: debian\nhostname: another\n")
            return data
        with patch.object(audit_lxc.native, "bounded_run", side_effect=replace):
            self.assertEqual(checks._lxc_fail2ban(self.ctx)["classification"], "unverified")
            self.assertEqual(checks._lxc_kernel_images(self.ctx)["classification"], "unverified")
        self.assertFalse(any("/usr/bin/fail2ban-client" in command for command in self.argv))

    def test_extra_probes_share_the_inventory_guards(self):
        self.packages += ("installed systemd\ninstalled fail2ban\ninstalled openssh-server\n"
                          "installed iproute2\ninstalled passwd\ninstalled nftables\n")
        self.services = "ActiveState=active\n"
        self.unit = "LoadState=loaded\nActiveState=inactive\nSubState=dead\n"
        self.ssh = "permitrootlogin no\n"
        self.ss = "State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
        self.count = "0\n"
        self.nft = json.dumps({"nftables": [{"metainfo": {"json_schema_version": 1}}]})
        for check in engine.registered_checks():
            if check.check_id in audit_lxc.CHECKS:
                check.evaluate(self.ctx)
        self.assertEqual(self.argv.count(["pct", "status", "101"]), 2)
        self.assertEqual(len(self.argv), 12)
        self.status = "status: stopped"
        self.assertEqual(self.result(checks._lxc_nft_input)["affected"][0]["reason_key"], "lxcStopped")

    def test_global_root_policy_only_for_installed_server(self):
        check = checks._lxc_ssh_root
        self.packages += "installed openssh-client\nconfig-files openssh-server\n"
        self.assertEqual(self.result(check)["summary_params"]["absent"], "101")
        self.packages = "installed dpkg\nhalf-installed openssh-server\n"
        self.assertEqual(self.result(check)["classification"], "unverified")
        self.packages = "installed dpkg\ninstalled openssh-server\n"
        for value in ("no", "forced-commands-only", "without-password", "prohibit-password"):
            self.ssh = f"port 22\npermitrootlogin {value}\n"
            summary = self.result(check)["summary_params"]
            self.assertEqual(summary["disabled" if value == "no" else "restricted"], "101")
        self.ssh = "port 22\npermitrootlogin yes\n"
        self.argv.clear()
        checks._lxc_kernel_images(self.ctx)
        self.assertEqual(check(self.ctx)["affected"][0]["reason_key"], "lxcSshRootYes")
        self.assertEqual(check(self.ctx)["classification"], "observation")
        self.assertEqual(len(self.argv), 7)

    def test_invalid_ssh_policy_does_not_leak_or_pass(self):
        self.packages += "installed openssh-server\n"
        for self.ssh in ("", "permitrootlogin yes", "permitrootlogin no\npermitrootlogin yes\n",
                         "permitrootlogin <script>\n", audit_lxc.native.ProbeError("timeout"),
                         audit_lxc.native.ProbeError("output_limit")):
            result = self.result(checks._lxc_ssh_root)
            self.assertTrue(result["incomplete"])
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("<script>", json.dumps(result))
        self.status = "status: stopped"
        self.assertEqual(self.result(checks._lxc_ssh_root)["affected"][0]["reason_key"], "lxcStopped")
        self.status = "status: running"
        checks._lxc_kernel_images(self.ctx)
        self.file.write_text("ostype: debian\nhostname: replaced\n")
        self.argv.clear()
        self.assertEqual(checks._lxc_ssh_root(self.ctx)["classification"], "unverified")
        self.assertEqual(self.argv, [])

    def test_ssh_failure_observations_require_opt_in_and_share_the_guarded_inventory(self):
        check = checks._lxc_ssh_failures
        self.assertIsNone(self.result(check))
        self.assertFalse(any(args[-1] == audit_lxc._SSH_FAILURES[-1] for args in self.argv))
        self.packages += "installed openssh-server\n"
        self.ssh = "permitrootlogin no\n"
        self.ssh_counts = "2 4\n"
        checks._lxc_ssh_root(self.ctx)
        result = check(self.ctx)
        self.assertEqual(result["summary_params"]["counts"], "101 (2/4)")
        self.assertEqual(result["classification"], "observation")
        self.assertEqual(result["affected"][0]["reason_key"], "lxcSshFailures")
        self.assertEqual(sum(cmd[-1] == audit_lxc._SSH_FAILURES[-1] for cmd in self.argv), 1)
        self.ssh_counts = "0 200\n"
        self.assertEqual(self.result(check)["classification"], "conformant")
        self.status = "status: stopped"
        self.assertEqual(self.result(check)["affected"][0]["reason_key"], "lxcStopped")
        self.ctx.lxc_targets = {}
        self.argv.clear()
        self.assertIsNone(self.result(check))
        self.assertEqual(self.argv, [])

    def test_ssh_failure_empty_limited_and_unreadable_samples_cannot_pass(self):
        self.packages += "installed openssh-server\n"
        self.ssh = "permitrootlogin no\n"
        for self.ssh_counts, reason in (("0 0\n", "lxcSshNoEntries"), ("0 201\n", "lxcSshLimited"),
                                        ("1 201\n", "lxcSshFailures")):
            result = self.result(checks._lxc_ssh_failures)
            self.assertEqual(result["affected"][0]["reason_key"], reason)
            self.assertTrue(result["incomplete"])
            self.assertNotEqual(result["classification"], "conformant")
        self.assertEqual(result["summary_params"]["counts"], "101 (1/200)")
        for self.ssh_counts in ("", "1 0\n", "201 201\n", "1 202\n", "0 1", "0 1\nprivate\n",
                                audit_lxc.native.ProbeError("timeout"), audit_lxc.native.ProbeError("private")):
            result = self.result(checks._lxc_ssh_failures)
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcSshJournalUnknown")
            self.assertNotIn("private", str(result))
        self.file.write_text("ostype: debian\nhostname: replaced\n")
        self.argv.clear()
        self.assertEqual(self.result(checks._lxc_ssh_failures)["classification"], "unverified")
        self.assertEqual(self.argv, [])

    def test_ssh_failure_summary_reports_partial_guests_separately(self):
        samples = ((3, 201), (0, 9), (0, 0), "absent", "lxcStopped")
        for vmid, sample in enumerate(samples, 101):
            self.ctx.lxc_targets[vmid] = "a" * 64
            self.ctx._cache[f"lxc:{vmid}:packages"] = {audit_lxc.SSH_FAILURES: sample}
        result = checks._lxc_ssh_failures(self.ctx)
        self.assertEqual(result["summary_params"], {"selected": "101, 102, 103, 105",
                         "counts": "101 (3/200), 102 (0/9)", "found": 1, "unread": 3})
        self.assertEqual(result["classification"], "observation")
        self.assertEqual([(row["vmid"], row["classification"]) for row in result["affected"]],
                         [(101, "observation"), (103, "unverified"), (105, "unverified")])
        self.assertTrue(result["incomplete"])

    def test_tcp_listener_local_endpoints_only(self):
        check = checks._lxc_wildcard_tcp
        self.assertEqual(self.result(check)["classification"], "unverified")
        self.packages += "installed iproute2\n"
        header = "State  Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
        self.ss = header
        self.assertEqual(self.result(check)["classification"], "conformant")
        self.ss += "LISTEN 0 128 127.0.0.1:8080 0.0.0.0:*\nLISTEN 0 32 [::1]:8080 [::]:*\n"
        self.assertEqual(self.result(check)["summary_params"]["none"], "101")
        for host in ("*", "0.0.0.0", "[::]"):
            self.ss = header + f"LISTEN 0 128 {host}:8080 *:*\n"
            result = self.result(check)
            self.assertEqual(result["classification"], "observation")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcTcpWildcard")
            self.assertNotIn("8080", json.dumps(result))
        self.ss += "LISTEN 0 128 127.0.0.53%lo:53 0.0.0.0:*\n"
        self.assertEqual(self.result(check)["classification"], "observation")
        self.argv.clear()
        check(self.ctx)
        check(self.ctx)
        self.assertEqual(sum("/usr/bin/ss" in row for row in self.argv), 1)

    def test_tcp_listener_real_iproute2_headers_and_device_binds(self):
        self.packages += "installed iproute2\n"
        # iproute2 5.15-6.14 joins the last two header columns.
        header = "State  Recv-Q Send-Q    Local Address:Port  Peer Address:PortProcess\n"
        local = ("LISTEN 0      4096    127.0.0.53%lo:53         0.0.0.0:*          \n"
                 "LISTEN 0      30     192.168.0.7%eth0:51219      0.0.0.0:*          \n"
                 "LISTEN 0      30         [fe80::1]%eth0:22         [::]:*          \n"
                 "LISTEN 0      100        127.0.0.1:25        0.0.0.0:*          \n")
        self.ss = header + local
        self.assertEqual(self.result(checks._lxc_wildcard_tcp)["summary_params"]["none"], "101")
        self.ss = header + local + "LISTEN 0      4096         0.0.0.0:111        0.0.0.0:*          \n"
        self.assertEqual(self.result(checks._lxc_wildcard_tcp)["affected"][0]["reason_key"], "lxcTcpWildcard")
        for bound in ("0.0.0.0%eth0", "[::]%eth0", "*%eth0"):
            self.ss = header + local + f"LISTEN 0 1 {bound}:80 *:*\n"
            self.assertEqual(self.result(checks._lxc_wildcard_tcp)["classification"], "unverified")

    def test_tcp_listener_unavailable_does_not_pass(self):
        self.packages += "installed iproute2\n"
        header = "State Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n"
        for self.ss in ("", "noise\n", header + "LISTEN 0 1 *:80 *:*", header + "LISTEN 0 1 *:88888 *:*\n",
                        header + "LISTEN 0 1 0.0.0.0%eth0:80 *:*\n", header + "LISTEN 0 1 <b>:80 *:*\n",
                        audit_lxc.native.ProbeError("timeout"), audit_lxc.native.ProbeError("output_limit")):
            result = self.result(checks._lxc_wildcard_tcp)
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("<b>", json.dumps(result))
        self.status = "status: stopped"
        self.assertEqual(self.result(checks._lxc_wildcard_tcp)["affected"][0]["reason_key"], "lxcStopped")
        self.ctx.lxc_targets = {}
        self.assertIsNone(self.result(checks._lxc_wildcard_tcp))

    def test_empty_password_status_is_aggregated_and_checked_once(self):
        check = checks._lxc_empty_passwords
        self.assertEqual(self.result(check)["classification"], "unverified")
        self.packages += "installed passwd\n"
        self.count = "0\n"
        self.assertEqual(self.result(check)["classification"], "conformant")
        self.argv.clear()
        self.count = "2\n"
        result = check(self.ctx)
        self.assertEqual(result["classification"], "observation")
        self.assertEqual(result["affected"][0]["reason_key"], "lxcEmptyPassword")
        self.assertEqual(result["summary_params"]["found"], 1)
        self.count = "0\n"
        self.assertEqual(check(self.ctx), result)
        self.assertEqual(sum("/usr/bin/awk" in row for row in self.argv), 1)
        self.assertEqual(self.result(check)["summary_params"]["none"], "101")

    def test_empty_password_missing_or_invalid_count_stays_unverified(self):
        self.packages += "installed passwd\n"
        for self.count in ("", "1", "00\n", "0\n2\n", "sample NP\n", "-5\n", "1234567890\n",
                           audit_lxc.native.ProbeError("timeout"), audit_lxc.native.ProbeError("read_failed")):
            result = self.result(checks._lxc_empty_passwords)
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("sample", json.dumps(result))
        self.status = "status: stopped"
        self.assertEqual(self.result(checks._lxc_empty_passwords)["affected"][0]["reason_key"], "lxcStopped")
        self.ctx.lxc_targets = {}
        self.assertIsNone(self.result(checks._lxc_empty_passwords))

    def test_nft_input_evidence_is_scoped_to_hook_family_and_table(self):
        check = checks._lxc_nft_input
        self.assertEqual(self.result(check)["classification"], "unverified")
        self.packages += "installed nftables\n"
        chain = {"family": "inet", "table": "filter", "name": "local", "type": "filter", "hook": "input", "policy": "accept"}
        rule = {"family": "inet", "table": "filter", "chain": "local", "expr": [{"accept": None}]}
        def document(*rows):
            return json.dumps({"nftables": [{"metainfo": {"json_schema_version": 1}}, *rows]})
        for self.nft in (document(), document({"chain": chain}),
                         document({"chain": dict(chain, type="nat")}, {"rule": rule}),
                         document({"chain": dict(chain, hook="forward")}, {"rule": rule}),
                         document({"chain": chain}, {"rule": dict(rule, family="ip")}),
                         document({"chain": chain}, {"rule": dict(rule, table="other")})):
            result = self.result(check)
            self.assertEqual(result["classification"], "observation")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcNftEmpty")
        self.nft = document({"chain": dict(chain, policy="drop")})
        self.assertEqual(self.result(check)["summary_params"]["present"], "101")
        self.nft = document({"chain": chain}, {"rule": dict(rule, comment="<script>")})
        self.argv.clear()
        self.assertEqual(check(self.ctx)["classification"], "conformant")
        self.assertNotIn("<script>", json.dumps(check(self.ctx)))
        self.assertEqual(len(self.argv), 6)

    def test_nft_input_read_failures_are_not_empty_firewalls(self):
        self.packages += "installed nftables\n"
        for self.nft in ("", "{}", '{"nftables":[]}', '{"nftables":[{"metainfo":{}},{"chain":{}}]}',
                         "[" * 2000, audit_lxc.native.ProbeError("output_limit"),
                         audit_lxc.native.ProbeError("timeout")):
            result = self.result(checks._lxc_nft_input)
            self.assertTrue(result["incomplete"])
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcNftUnknown")
        self.status = "status: stopped"
        self.assertEqual(self.result(checks._lxc_nft_input)["affected"][0]["reason_key"], "lxcStopped")

    def test_engine_package_in_privileged_configuration_only(self):
        for extra, expected in (("", "observation"), ("unprivileged: 0\n", "observation"),
                                ("unprivileged: 1\n", "conformant"), ("unprivileged: yes\n", "conformant"),
                                ("unprivileged: 1\nunprivileged: 0\n", "unverified"), ("unprivileged: ?\n", "unverified")):
            with self.subTest(extra=extra):
                self.configure("ubuntu", extra)
                self.packages = "installed dpkg\ninstalled docker.io\n"
                self.assertEqual(self.result(checks._lxc_privileged_docker)["classification"], expected)
                if expected != "unverified":
                    self.assertEqual(evaluate(checks._privileged_containers, self.ctx)["classification"], expected)
        self.configure("debian")
        self.packages = ("installed dpkg\ninstalled docker-ce-cli\ninstalled docker-compose\n"
                         "installed docker\ninstalled containerd.io\nconfig-files docker-ce\n")
        self.assertEqual(self.result(checks._lxc_privileged_docker)["classification"], "conformant")

    def test_partial_packages_do_not_mask_unrelated_results(self):
        self.packages += "unpacked normal\ntriggers-pending trigger\nconfig-files removed\n"
        self.assertEqual(self.result(checks._lxc_partial_packages)["classification"], "conformant")
        self.packages += "half-installed linux-image-generic\n"
        self.assertEqual(self.result()["classification"], "unverified")
        self.assertEqual(self.result(checks._lxc_partial_packages)["classification"], "warning")
        self.assertEqual(self.result(checks._lxc_privileged_docker)["classification"], "conformant")

    def test_a_failed_probe_is_shared_without_retrying_or_copying_output(self):
        self.packages += "installed docker-ce\ninstalled <script>\n"
        for check in (checks._lxc_partial_packages, checks._lxc_kernel_images, checks._lxc_privileged_docker):
            result = check(self.ctx)
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("<script>", json.dumps(result))
        self.assertEqual(len(self.argv), 5)  # Final identity guard covers release data.

    def support(self, system, version, calendar, today):
        self.configure(system)
        self.release += version
        self.ctx._cache["lxc:support-date"] = date.fromisoformat(today)
        self.ctx._cache.pop("lxc:101:packages", None)
        with patch.object(self.ctx, "read", return_value=calendar) as read:
            result = checks._lxc_release_support(self.ctx)
        if read.called:
            read.assert_called_once_with(f"/usr/share/distro-info/{system}.csv", optional=True)
        return result

    def test_release_support_uses_eol_and_changes_scope_after_the_boundary(self):
        # Local fixture dates, independent of the test host and the wall clock.
        data = "version,release,eol,eol-lts\n12,2023-06-10,2026-07-11,2028-06-30\n"
        def result(today):
            return self.support("debian", 'VERSION_ID="12"\n', data, today)
        self.assertEqual(result("2026-04-11")["classification"], "conformant")
        soon = result("2026-04-12")
        self.assertEqual(soon["classification"], "warning")
        self.assertEqual(soon["affected"][0]["reason_key"], "lxcSupportSoon")
        self.assertEqual(soon["affected"][0]["support_end"], "2026-07-11")
        self.assertEqual(soon["affected"][0]["release"], "Debian 12")
        self.assertEqual(soon, result("2026-07-11"))
        ended = result("2026-07-12")
        self.assertEqual(ended["affected"][0]["reason_key"], "lxcSupportEnded")
        def scope(finding):
            return audit_store.finding_scope(dict(finding, check_id=audit_lxc.SUPPORT))
        self.assertNotEqual(scope(soon), scope(ended))
        self.assertEqual(scope(ended), scope(result("2026-07-13")))
        self.assertEqual(len(self.argv), 25)
        self.assertIsNotNone(checks._lxc_privileged_docker(self.ctx))
        self.assertEqual(len(self.argv), 25)

    def test_ubuntu_lts_and_interim_support_use_the_host_calendar(self):
        data = ("version,series,release,eol,eol-server,eol-esm\n"
                "22.04 LTS,jammy,2022-04-21,2027-06-01,2027-06-01,2032-04-21\n"
                "24.10,oracular,2024-10-10,2025-07-10\n")
        for value in ("22.04", "'22.04'", '"22.04"'):
            issue = self.support("ubuntu", f"VERSION_ID={value}\n", data, "2027-06-02")
            self.assertEqual(issue["affected"][0]["reason_key"], "lxcSupportEnded")
            self.assertEqual(issue["affected"][0]["release"], "Ubuntu 22.04")
        issue = self.support("ubuntu", "VERSION_ID=24.10\n", data, "2025-06-13")
        self.assertEqual(issue["affected"][0]["reason_key"], "lxcSupportSoon")

    def test_unknown_release_has_no_guest_output_and_does_not_hide_package_results(self):
        self.packages += "installed linux-image-amd64\n"
        data = "version,release,eol\n12,2023-06-10,2026-07-11\n"
        for version in ("", "VERSION_ID=<script>\n", 'VERSION_ID="12\n', "VERSION_ID=99\n",
                        "VERSION_ID=12\nVERSION_ID=12\n"):
            result = self.support("debian", version, data, "2025-01-01")
            self.assertEqual(result["classification"], "unverified")
            self.assertTrue(result["incomplete"])
            self.assertNotIn("<script>", json.dumps(result))
            self.assertEqual(checks._lxc_kernel_images(self.ctx)["classification"], "warning")
        for bad in ("", "version,release\n12,2010-01-01", data + data,
                    data.replace("2026-07-11", "unknown"), data.replace("2026", "2021"),
                    data.replace("2023", "2026")):
            result = self.support("debian", "VERSION_ID=12\n", bad, "2025-01-01")
            self.assertEqual(result["classification"], "unverified")
            self.assertNotIn("Never copied", json.dumps(result))
        self.packages = "broken\n"
        result = self.support("debian", "VERSION_ID=12\n", data, "2026-07-12")
        self.assertEqual(result["classification"], "warning")
        self.assertEqual(checks._lxc_kernel_images(self.ctx)["classification"], "unverified")

    def test_memory_events_need_a_kill_not_just_an_allocation_failure(self):
        self.events.write_text("max 90\noom 3\noom_kill 0\noom_group_kill 0\n")
        self.assertEqual(self.result(checks._lxc_oom_kills)["classification"], "conformant")
        self.events.write_text("oom 4\noom_kill 3\noom_group_kill 0\n")
        checks._lxc_kernel_images(self.ctx)
        previous = len(self.argv)
        result = checks._lxc_oom_kills(self.ctx)
        self.assertEqual(result["classification"], "warning")
        self.assertEqual(result["summary_params"]["found"], 1)
        self.assertEqual(result["affected"][0]["reason_key"], "lxcOomKilled")
        self.assertEqual(previous, len(self.argv))
        self.events.write_text("oom_kill 0\n")
        self.assertEqual(checks._lxc_oom_kills(self.ctx), result)
        self.assertEqual(self.result(checks._lxc_oom_kills)["classification"], "conformant")

    def test_unknown_oom_state_is_not_a_clean_guest_or_a_package_failure(self):
        for text in (None, "", "oom 1\n", "oom_kill -1\n", "oom_kill 0", "oom_kill 0\noom_kill 1\n",
                     "oom_kill 1\n" + "x" * 4096 + "\n"):
            if text is not None:
                self.events.write_text(text)
            result = self.result(checks._lxc_oom_kills)
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], "lxcOomUnknown")
        self.assertEqual(self.result()["classification"], "conformant")
        self.status = "status: stopped"
        self.assertEqual(self.result(checks._lxc_oom_kills)["affected"][0]["reason_key"], "lxcStopped")
        self.ctx.lxc_targets = {}
        self.assertIsNone(self.result(checks._lxc_oom_kills))

    def test_inventory_and_normal_runs_never_probe_guests(self):
        self.ctx.lxc_targets = {}
        self.assertIsNone(self.result())
        self.ctx._cache["lxc_configs"].update({
            102: "ostype: alpine\n[old]\nostype: debian\n",
            103: "ostype: debian\nlock: backup\n",
            104: "ostype: debian\ntemplate: 1\n",
            105: "ostype: ubuntu\nentrypoint: /app\n",
            106: "# proxmenux-instance=fixture\nostype: debian\n",
            107: "ostype: ubuntu\nhostname: <script>\n",
        })
        targets = audit_lxc.choices(self.ctx)
        self.assertEqual([o["vmid"] for o in targets], [101, 107])
        self.assertEqual(targets[-1]["name"], "")
        self.assertEqual(self.argv, [])

    def test_fixed_reads_match_only_installed_kernel_images(self):
        self.packages += ("config-files linux-image-old\ninstalled linux-image-6.1-dbg\n"
                          "installed linux-headers-6.1\ninstalled linux-image-6.1-dbgsym\n")
        self.assertEqual(self.result()["classification"], "conformant")
        self.configure("ubuntu")
        self.packages += "installed linux-image-generic\n"
        warning = self.result()
        self.assertEqual(warning["classification"], "warning")
        self.assertEqual(warning["affected"][0]["reason_key"], "lxcKernelImage")
        self.assertNotIn("linux-image-generic", json.dumps(warning))
        self.assertEqual(self.result(), warning)
        self.assertEqual(len(self.argv), 15)

    def test_stopped_or_unknown_status_never_attaches(self):
        for state, reason in (("stopped", "lxcStopped"), ("unknown", "lxcUnreadable")):
            self.status = "status: " + state
            result = self.result()
            self.assertEqual(result["classification"], "unverified")
            self.assertEqual(result["affected"][0]["reason_key"], reason)
        self.assertEqual(self.argv, [["pct", "status", "101"]] * 2)

    def test_changed_or_removed_local_config_never_attaches(self):
        self.file.write_text("ostype: debian\nhostname: replacement\n")
        self.assertEqual(self.result()["classification"], "unverified")
        self.file.unlink()
        self.assertEqual(self.result()["classification"], "unverified")
        self.assertEqual(self.argv, [])

    def test_identity_change_during_probe_discards_result(self):
        for change_at in (2, 3):
            self.configure("ubuntu")
            self.argv.clear()
            def change(argv, deadline):
                result = self.probe(argv, deadline)
                if len(self.argv) == change_at:
                    self.file.write_text("ostype: ubuntu\nhostname: replacement\n")
                return result
            with patch.object(audit_lxc.native, "bounded_run", side_effect=change):
                self.assertEqual(self.result()["classification"], "unverified")
            self.assertEqual(len(self.argv), 2 if change_at == 2 else 4)

    def test_mismatched_release_never_reads_packages(self):
        self.release = "ID=ubuntu\n"
        self.assertEqual(self.result()["classification"], "unverified")
        self.assertEqual(len(self.argv), 2)

    def test_control_reservation_and_unmarked_oci_are_left_alone(self):
        marker = self.file.parent / 'proxmenux-lxc-update-101.lock'
        marker.write_text("pending")
        with patch.object(audit_lxc.native, "check_control_task") as reconcile:
            self.assertEqual(self.result()["classification"], "unverified")
            reconcile.assert_not_called()
        self.assertEqual(marker.read_text(), "pending")
        marker.unlink()
        record = audit_lxc.native.OCI_ROOT / "101" / "oci-compose.json"
        record.parent.mkdir(parents=True)
        record.write_text("{}")
        self.assertEqual(self.result()["classification"], "unverified")
        self.assertEqual(self.argv, [])

    def test_bad_output_and_probe_failures_are_not_clean_or_reflected(self):
        for self.packages in ("", "installed dpkg", "installed linux-image-amd64\n",
                              "installed dpkg\nhalf-installed linux-image-generic\n",
                              "installed dpkg\ninstalled <script>\n",
                              audit_lxc.native.ProbeError("output_limit"),
                              audit_lxc.native.ProbeError("timeout"),
                              audit_lxc.native.ProbeError("read_failed")):
            with self.subTest(value=self.packages):
                result = self.result()
                self.assertEqual(result["classification"], "unverified")
                self.assertTrue(result["incomplete"])
                self.assertNotIn("<script>", json.dumps(result))

    def test_activity_discarded_if_an_oci_registration_appears_during_tls(self):
        self.ctx.lxc_activity = {"101": None}
        self.ctx.lxc_tls = {101}

        def register(*args):
            instance = audit_lxc.native.OCI_ROOT / "101"
            instance.mkdir(parents=True)
            (instance / "oci-compose.json").write_text("{}")
            return {"kills": 1}

        with patch.object(activity, "sample", side_effect=register):
            self.assertEqual(checks._lxc_kernel_images(self.ctx)["classification"], "unverified")
        self.assertIsNone(self.ctx.lxc_activity["101"])

    def test_activity_tls_is_optional_and_only_accepts_a_boolean(self):
        target = {"vmid": 101, "identity": self.ctx.lxc_targets[101]}
        for extra in ({"tls": 1}, {"tls": "443"}, {"tls": None}, {"address": "localhost"}):
            with self.assertRaises(ValueError):
                audit_lxc.selection([{**target, **extra}], "full", None)
        for flag in (True, False):
            self.assertEqual(audit_lxc.selection([{**target, "tls": flag}], "full", None),
                             self.ctx.lxc_targets)
        self.ctx.lxc_activity = {"101": None}
        self.ctx.lxc_tls = set()
        with patch.object(activity, "_instance", return_value=("instance", 456)), patch.object(
                activity, "_start_info", return_value={}), patch.object(
                activity, "_kills", return_value=0):
            checks._lxc_kernel_images(self.ctx)
            checks._lxc_partial_packages(self.ctx)
        self.assertNotIn("tls", self.ctx.lxc_activity["101"])
        self.assertEqual(self.ctx.lxc_activity["101"]["kills"], 0)
        self.assertEqual(len([v for v in self.argv if "/usr/bin/env" in v]), 4)
        self.assertEqual(sum(cmd[-1] == activity._JOURNAL[-1] for cmd in self.argv), 1)
        self.assertNotIn("journal_no_stop", self.ctx.lxc_activity["101"])

    def test_activity_needs_contiguous_boot_records_to_note_a_missing_stop(self):
        boot = "11111111-2222-3333-4444-555555555555"
        rows = [{"__SEQNUM_ID": "a" * 32, "__SEQNUM": str(i + 100), "_BOOT_ID": "b" * 32}
                for i in range(33)]
        rows[-1].update(_BOOT_ID=boot.replace("-", ""), MESSAGE_ID=activity._JOURNAL_START)

        def data(records):
            return boot + "\n" + "".join(json.dumps(row) + "\n" for row in records)

        def signal(text):
            return activity._missing_stop(101, lambda *args: text, self.ctx._check_deadline)

        self.journal = data(rows)
        self.ctx.lxc_activity = {"101": None}
        self.ctx.lxc_tls = set()
        with patch.object(activity, "_instance", return_value=("instance", 456)), patch.object(
                activity, "_start_info", return_value={}), patch.object(activity, "_kills", return_value=0):
            checks._lxc_kernel_images(self.ctx)
        self.assertIs(self.ctx.lxc_activity["101"]["journal_no_stop"], True)
        self.assertNotIn(boot, json.dumps(self.ctx.lxc_activity))
        for bad in (self.journal[:-1], data(rows[1:]), data(rows[:-1]), self.journal + "extra\n",
                    self.journal.replace('{', '{"__SEQNUM":"1",', 1),
                    self.journal.replace("__SEQNUM", "noSeqNum"),
                    self.journal.replace(boot, "0" * 36), self.journal.replace("11111111-", "11111112-"),
                    self.journal.replace(activity._JOURNAL_START, "c" * 32)):
            self.assertFalse(signal(bad))
        for change in ({"MESSAGE_ID": activity._JOURNAL_STOP}, {"__SEQNUM": "99"},
                       {"__SEQNUM_ID": "c" * 32}, {"_BOOT_ID": "d" * 32}, {"MESSAGE_ID": ["unknown"]}):
            self.assertFalse(signal(data([*rows[:20], {**rows[20], **change}, *rows[21:]])))
        with patch.object(audit_lxc.native, "bounded_run", side_effect=activity.ProbeError("timeout")):
            self.assertFalse(activity._missing_stop(101, audit_lxc._read, self.ctx._check_deadline))

    def test_activity_expiry_and_fixed_guest_command(self):
        deadline = self.ctx._check_deadline
        with patch.object(audit_lxc.native, "bounded_run") as call, patch.object(
                activity.time, "time", return_value=1735689600):
            for value, expected in (("Jan  1 00:00:00", "expired"), ("Jan 31 00:00:00", "soon"),
                                    ("Jan 31 00:00:01", "later")):
                call.return_value = f"notAfter={value} 2025 GMT\n"
                result = activity._certificate(101, audit_lxc._read, deadline)
                self.assertEqual(result["state"], expected)
                self.assertRegex(result["date"], "^2025-01-[0-9]{2}$")
            argv = call.call_args.args[0]
            self.assertEqual(argv[:2], ["/usr/bin/env", "-i"])
            self.assertTrue(audit_lxc.guest_exec.is_command(argv[2:]))
            self.assertIn("-connect 127.0.0.1:443 -noservername", argv[-1])
            for bad in ("notAfter=Feb 30 00:00:00 2025 GMT", "notAfter=Jan 31 00:00:00 2025 GMT\nsecret",
                        "<script>", "notAfter=Jan 31 00:00:00 2025 PST", ""):
                call.return_value = bad
                self.assertIsNone(activity._certificate(101, audit_lxc._read, deadline))
            call.side_effect = audit_lxc.native.ProbeError("timeout")
            self.assertIsNone(activity._certificate(101, audit_lxc._read, deadline))

    def test_activity_cgroup_and_instance_boundaries(self):
        with patch.object(Path, "read_text") as read:
            read.return_value = "oom 3\noom_kill 2\noom_group_kill 1\n"
            self.assertEqual(activity._kills(101), 2)
            for raw in ("oom 1", "oom_kill -1", "oom_kill 99x", "oom_kill 1\noom_kill 2"):
                read.return_value = raw
                self.assertIsNone(activity._kills(101))
            read.side_effect = OSError
            self.assertIsNone(activity._kills(101))
        with patch.object(activity, "_instance", side_effect=[("one", 123), ("two", 456), None]), patch.object(
                activity, "_start_info", return_value={}), patch.object(
                activity, "_kills", return_value=None):
            self.assertIsNone(activity.sample(101, "", audit_lxc._read, False, self.ctx._check_deadline))
            self.assertIsNone(activity.sample(101, "", self.fail, False, self.ctx._check_deadline))
        with patch.object(activity.guest_exec, "status", return_value=(True, "123")), patch.object(
                Path, "read_bytes", return_value=b"123 (a) b) S " + b"0 " * 18 + b"456 789"):
            self.assertEqual(activity._instance(101, self.ctx._check_deadline),
                             (activity._digest("101:123:456"), 456))

    def test_activity_start_time_and_local_task_context(self):
        def task(kind="vzstart", vmid=101, status="OK", begin=995, end=1002):
            return (f"UPID:private:00000001:00000002:{begin:08X}:{kind}:{vmid}:account@pam: "
                    f"{end:08X} {status}\n").encode()

        with tempfile.TemporaryDirectory() as tmp, patch.object(
                activity, "_TASK_INDEX", Path(tmp, "index")), patch.object(
                activity.time, "CLOCK_BOOTTIME", 7, create=True), patch.object(
                activity.time, "clock_gettime", return_value=200), patch.object(
                activity.time, "time", return_value=1100), patch.object(
                activity.os, "sysconf", return_value=100):
            expected = {"started": "1970-01-01 00:16:40 UTC"}
            self.assertEqual(activity._start_info(101, 10000), expected)
            self.assertEqual(activity._start_info(101, 30000), {})
            for invalid in (task(vmid=1010), task("qmstart"), task(status="ERROR"),
                            task(begin=1001), task(end=999), task()[:-1], b"bad\n",
                            task() + b"x" * 65536):
                activity._TASK_INDEX.write_bytes(invalid)
                self.assertEqual(activity._start_info(101, 10000), expected)
            for kind, status in (("vzstart", "WARNINGS: 1"), ("vzreboot", "OK")):
                activity._TASK_INDEX.write_bytes(b"x" * 65536 + b"\n" + task(kind, status=status))
                self.assertEqual(activity._start_info(101, 10000), {**expected, "task": kind})
            # A complete line at the exact tail boundary counts, a cut line does not.
            tail = task().ljust(65536, b"x")
            activity._TASK_INDEX.write_bytes(b"old\n" + tail)
            self.assertEqual(activity._start_info(101, 10000), {**expected, "task": "vzstart"})
            activity._TASK_INDEX.write_bytes(b"old" + tail)
            self.assertEqual(activity._start_info(101, 10000), expected)
            activity._TASK_INDEX.write_bytes(task() + task("vzreboot"))
            self.assertEqual(activity._start_info(101, 10000), expected)

    def test_activity_comparison_covers_only_the_same_node_and_readable_targets(self):
        def run(config, session="first", host="node", boot="one"):
            item = {"config": activity._config(audit_lxc._active(config)), "session": session}
            return {"metadata": {"host": host, "boot_id": boot, "lxc_activity": {"101": item, "102": None}}}

        def groups(base, other):
            return activity.compare(base, other)["lxc_changes"]

        base = run("memory: 256\nmp0: private-path\n[pending]\nnet0: ignored")
        self.assertNotIn("private-path", json.dumps(base))
        self.assertEqual(groups(base, run("mp0: private-path\nmemory: 256")), {})
        other = run("net0: new\ndev0: device\nunprivileged: 1", "second")
        self.assertEqual(groups(base, other),
                         {"101": ["storage", "devices", "network", "resources", "access", "session"]})
        self.assertEqual(groups(base, run("", host="other")), {})
        self.assertEqual(groups(base, run("memory: 256\nmp0: private-path", "second", boot="two")),
                         {"101": ["nodeBoot"]})
        for old in (None, {}, {"metadata": {"host": "node"}},
                    {"metadata": {"host": "node", "lxc_activity": {"101": {"session": "old"}}}}):
            self.assertEqual(groups(old, base), {})

    def test_oom_increase_needs_two_ordered_readings_of_the_same_running_instance(self):
        def run(count, start=120, host="node", boot="one", session="a" * 64):
            item = {"config": activity._config(""), "session": session, "kills": count}
            return {"started_at": start, "finished_at": start + 10, "metadata": {
                "host": host, "boot_id": boot, "lxc_activity": {"101": item, "102": None}}}

        def increases(base, other):
            return activity.compare(base, other).get("lxc_oom_increases", {})

        base = run(2, 100)
        self.assertEqual(increases(base, run(5)), {"101": 3})
        self.assertEqual(increases(run(0, 100), run(1)), {"101": 1})
        for other in (run(2), run(1), run(5, 90), run(5, 105), run(5, host="another"),
                      run(5, boot="two"), run(5, boot=None), run(5, session="b" * 64),
                      run(5, session=None), {}, None):
            self.assertEqual(increases(base, other), {})
        for bad in (None, True, False, "4", 3.5, -1, 10**15):
            self.assertEqual(increases(run(bad, 100), run(5)), {})
            self.assertEqual(increases(base, run(bad)), {})
        del base["metadata"]["lxc_activity"]["101"]["kills"]
        self.assertEqual(increases(base, run(5)), {})

    def test_activity_key_changes_disclose_only_tracked_keys_and_interface_flag(self):
        def run(config, host="node"):
            item = {"config": activity._config(audit_lxc._active(config)), "session": "same"}
            return {"metadata": {"host": host, "lxc_activity": {"101": item}}}

        original = "memory: 256\nnet0: name=eth0,firewall=1\nmp0: /private,mp=/data\n"
        current = "memory: 512\nnet0: name=eth0\ndev1: /dev/private\n"
        base = run(original + "description: ignored\n[PENDING]\nmp7: ignored")
        after = run(current)
        self.assertNotIn("private", json.dumps([base, after]))
        self.assertNotIn("eth0", json.dumps([base, after]))
        diff = activity.compare(base, after)
        self.assertEqual(diff["lxc_changes"], {"101": ["storage", "devices", "network", "resources"]})
        self.assertEqual(diff["lxc_keys"], {"101": {"added": ["dev1"], "removed": ["mp0"],
                         "modified": ["memory", "net0"], "firewallOff": ["net0"]}})
        inverse = activity.compare(after, base)["lxc_keys"]["101"]
        self.assertEqual(inverse["firewallOn"], ["net0"])
        self.assertEqual(inverse["added"], ["mp0"])
        self.assertEqual(inverse["removed"], ["dev1"])
        for other in (run(original), run(current, "elsewhere"), None):
            self.assertEqual(activity.compare(base, other)["lxc_keys"], {})
        self.assertEqual(activity.compare(run(""), after)["lxc_keys"],
                         {"101": {"added": ["dev1", "memory", "net0"]}})
        for flag in ("0", "bogus", "1,firewall=0"):
            changes = activity.compare(after, run(current.replace("eth0", "eth0,firewall=" + flag)))
            self.assertEqual(changes["lxc_keys"], {"101": {"modified": ["net0"]}})

        # Reports predating key-level comparison retain the group change only.
        data = base["metadata"]["lxc_activity"]["101"]["config"]
        data.pop("firewall")
        without_flags = activity.compare(base, after)
        self.assertNotIn("firewallOff", without_flags["lxc_keys"]["101"])
        self.assertEqual(without_flags["lxc_keys"]["101"]["modified"], ["memory", "net0"])
        data.pop("keys")
        self.assertEqual(activity.compare(base, after), {"lxc_changes": diff["lxc_changes"], "lxc_keys": {}})
        self.assertEqual(activity.compare(after, base), {"lxc_changes": diff["lxc_changes"], "lxc_keys": {}})

    def test_activity_detail_handles_repeated_entries_and_legacy_reports(self):
        first = activity._config("lxc.mount.entry: one\nlxc.mount.entry: two")
        reorder = activity._config("lxc.mount.entry: two\nlxc.mount.entry: one")
        self.assertEqual(first, reorder)
        second = activity._config("lxc.mount.entry: two")
        self.assertEqual(activity._key_changes(first, second), {"modified": ["lxc.mount.entry"]})
        for keys in (None, [], {"description": "a" * 64}, {"dev2": "broken"}):
            self.assertEqual(activity._key_changes(dict(first, keys=keys), second), {})
        first.pop("keys")
        self.assertEqual(activity._key_changes(first, second), {})

    def test_missing_second_guest_preserves_first_warning_and_marks_partial(self):
        self.ctx.lxc_targets[102] = "a" * 64
        self.packages += "installed linux-image-6.1\n"
        finding = self.result()
        self.assertTrue(finding["incomplete"])
        self.assertEqual(finding["classification"], "warning")
        self.assertEqual([o["classification"] for o in finding["affected"]], ["warning", "unverified"])
        finding["check_id"] = audit_lxc.CHECK
        scope = audit_store.finding_scope(finding)
        finding["affected"][0]["guest_identity"] = "b" * 64
        self.assertNotEqual(scope, audit_store.finding_scope(finding))


if __name__ == '__main__': unittest.main()
