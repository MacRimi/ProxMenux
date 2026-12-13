"""A Proxmox volume the user left out of backups (backup=0) is adopted, checked
and replayed with that choice, never turned into backup=1."""
import copy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'tests')]

import oci_instance_reconcile as reconcile  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_stack_replay  # noqa: E402
import oci_zfs_recovery  # noqa: E402
from oci_installation_state import sha  # noqa: E402
from test_modify_review import installation  # noqa: E402

MARKER = '11111111-1111-1111-1111-111111111111'
SAVED = (f'description: proxmenux-instance={MARKER}\n'
         'rootfs: local-lvm:vm-106-disk-0,size=8G\n'
         'mp0: local-lvm:vm-106-disk-1,mp=/data,backup=1,size=16G\n').encode()


def record(config=SAVED, backup=True):
    return {
        'vmid': 106, 'status': 'installed', 'installation_id': MARKER,
        'deployment': {'rootfs': {'storage': 'local-lvm', 'size_gb': 8}, 'devices': [],
                       'mounts': [{'type': 'managed-volume', 'container_path': '/data', 'source': 'local-lvm',
                                   'size_gb': 16, 'backup': backup, 'read_only': False}]},
        'observed': {'config': config.decode(), 'config_sha256': sha(config), 'archive_path': '/unused.tar',
                     'resolved_registry_digest': 'sha256:test', 'image': {'manifest_digest': 'sha256:test'}},
    }


def propose(saved, config):
    with (patch.object(reconcile.instances, 'identity', return_value=MARKER),
          patch.object(reconcile.instances, 'location', return_value=Path(__file__)),
          patch.object(reconcile.accelerators, 'capture', return_value={}),
          patch.object(reconcile.host_mounts, 'capture_sources', return_value={}),
          patch.object(reconcile.transaction, 'preflight')):
        return reconcile.propose(saved, config)


class AdoptionTests(unittest.TestCase):
    def test_a_new_volume_left_out_of_backups_is_reviewed_and_kept_out(self):
        added = SAVED + b'mp1: local-lvm:vm-106-disk-2,mp=/cache,size=4G\n'
        proposal = propose(record(), added)
        mount = proposal['candidate']['deployment']['mounts'][1]
        self.assertEqual((mount['container_path'], mount['backup'], mount['size_gb']), ('/cache', False, 4))
        self.assertTrue(proposal['review'])
        self.assertEqual(proposal['details'], ['mp1: /cache <- local-lvm:vm-106-disk-2 (managed-volume, backup=0)'])

    def test_the_backup_flag_changed_in_proxmox_is_adopted_both_ways(self):
        unbacked = SAVED.replace(b'backup=1', b'backup=0')
        proposal = propose(record(), unbacked)
        self.assertIs(proposal['candidate']['deployment']['mounts'][0]['backup'], False)
        self.assertEqual(proposal['details'], ['mp0: local-lvm:vm-106-disk-1 (16G, backup=0)'])
        back = propose(record(unbacked, backup=False), SAVED)
        self.assertIs(back['candidate']['deployment']['mounts'][0]['backup'], True)
        self.assertEqual(back['details'], ['mp0: local-lvm:vm-106-disk-1 (16G, backup=1)'])


class PreflightTests(unittest.TestCase):
    def check(self, recorded, line):
        saved, config = installation()
        saved['deployment']['mounts'] = [{'type': 'managed-volume', 'source': 'local-zfs', 'size_gb': 1,
                                          'container_path': '/data', 'backup': recorded, 'read_only': False}]
        config += line
        saved['observed'].update(config=config.decode(), config_sha256=transaction.sha(config))
        return transaction.preflight(saved, copy.deepcopy(saved), config)

    def test_the_live_flag_must_match_the_record(self):
        for recorded, line in ((False, b'mp0: local-zfs:subvol-115-disk-1,mp=/data,backup=0,size=1G\n'),
                               (False, b'mp0: local-zfs:subvol-115-disk-1,mp=/data,size=1G\n'),
                               (True, b'mp0: local-zfs:subvol-115-disk-1,mp=/data,backup=1,size=1G\n')):
            with self.subTest(recorded=recorded, line=line):
                self.check(recorded, line)
        for recorded, line in ((False, b'mp0: local-zfs:subvol-115-disk-1,mp=/data,backup=1,size=1G\n'),
                               (True, b'mp0: local-zfs:subvol-115-disk-1,mp=/data,backup=0,size=1G\n'),
                               (True, b'mp0: local-zfs:subvol-115-disk-1,mp=/data,size=1G\n')):
            with self.subTest(recorded=recorded, line=line), \
                    self.assertRaisesRegex(ValueError, 'source, backup or permission'):
                self.check(recorded, line)

    def test_the_recorded_flag_must_be_a_boolean(self):
        for recorded in (None, 0, '0'):
            with self.subTest(recorded=recorded), \
                    self.assertRaisesRegex(ValueError, 'valid backup setting and size'):
                self.check(recorded, b'mp0: local-zfs:subvol-115-disk-1,mp=/data,backup=0,size=1G\n')

    def test_unbacked_paths_come_from_the_record_and_the_backed_up_configuration(self):
        saved, _ = installation()
        saved['deployment']['mounts'] = [
            {'type': 'managed-volume', 'container_path': '/data', 'backup': False},
            {'type': 'managed-volume', 'container_path': '/config', 'backup': True},
            {'type': 'host-bind', 'container_path': '/media', 'backup': False}]
        before = ('mp0: local-zfs:subvol-115-disk-1,mp=/data,backup=0\n'
                  'mp1: local-zfs:subvol-115-disk-2,mp=/config,backup=1\n'
                  'mp2: /mnt/media,mp=/media,backup=0\n'
                  'mp3: local-zfs:subvol-115-disk-3,mp=/cache\n')
        self.assertEqual(transaction.unbacked_paths({'record': saved, 'before_config': before}),
                         {'/data', '/cache'})


class StackReplayTests(unittest.TestCase):
    def member(self, line):
        config = ('arch: amd64\ncores: 1\nhostname: broker\nmemory: 256\n'
                  'net0: name=eth0,bridge=vmbr0,ip=dhcp,hwaddr=AA:BB:CC:DD:EE:01\n'
                  'rootfs: local-lvm:vm-120-disk-0,size=4G\nunprivileged: 1\n' + line)
        recipe = {'schema_version': 1, 'adapter': 'install_paperless_stack.sh', 'role': 'broker', 'files': []}
        return {'vmid': 120,
                'deployment': {'rootfs_replay': recipe,
                               'replay_profile': {'adapter': recipe['adapter'], 'role': recipe['role']}},
                'observed': {'config': config, 'config_sha256': hashlib.sha256(config.encode()).hexdigest()}}

    def test_a_member_volume_keeps_its_backup_flag(self):
        for line, expected in (('mp0: local-lvm:vm-120-disk-1,mp=/data,backup=1,size=2G\n', True),
                               ('mp0: local-lvm:vm-120-disk-1,mp=/data,backup=0,size=2G\n', False),
                               ('mp0: local-lvm:vm-120-disk-1,mp=/data,size=2G\n', False)):
            with self.subTest(line=line):
                mount, = oci_stack_replay.normalize(self.member(line))['deployment']['mounts']
                self.assertEqual((mount['type'], mount['backup']), ('managed-volume', expected))

    def test_an_unknown_backup_flag_or_a_volume_without_storage_stops(self):
        for line, message in (('mp0: local-lvm:vm-120-disk-1,mp=/data,backup=2,size=2G\n', 'Unsupported mount options'),
                              ('mp0: vm-120-disk-1,mp=/data,backup=1,size=2G\n', 'Invalid Proxmox volume ID')):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, message):
                oci_stack_replay.normalize(self.member(line))


class RecoveredOwnerTests(unittest.TestCase):
    def test_the_root_of_a_volume_left_out_of_backups_keeps_its_owner(self):
        deployment = {'security': {'unprivileged': True}, 'environment': [], 'mounts': [
            {'type': 'managed-volume', 'container_path': '/data', 'backup': True},
            {'type': 'managed-volume', 'container_path': '/pg', 'backup': False}]}
        template = {'proxmox': {'installer_profile': {'volume_preparations': [
            {'container_path': '/data', 'owner_strategy': 'mapped-root'},
            {'container_path': '/pg', 'owner_strategy': 'mapped-root', 'mode': '0755'}]}}}
        archived = {'/data': (999, 999, 0o700), '/pg': (0, 0, 0o755)}
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ('data', 'pg'):
                (base / '1000/rootfs' / name).mkdir(parents=True)
            with (patch.object(transaction, 'owned', return_value=b'arch: amd64\n'),
                  patch.object(transaction, 'run'),
                  patch.object(transaction, 'Path', side_effect=lambda p: base if p == '/var/lib/lxc' else Path(p)),
                  patch.object(transaction, 'remove_empty_format_directories'),
                  patch.object(transaction, 'archived_volume_owners',
                               side_effect=lambda archive, compression, d: {
                                   t: archived[t] for t in archived
                                   if any(m['container_path'] == t for m in d['mounts'])}),
                  patch.object(transaction.os, 'chown') as chown, patch.object(transaction.os, 'chmod') as chmod):
                transaction.cleanup_restored_format_dirs(1000, deployment, MARKER, template, 'backup.tar.zst')
            touched = {c.args[0].name for c in chown.call_args_list + chmod.call_args_list}
            self.assertEqual(touched, {'data'})


class ZfsRecoveryPlanTests(unittest.TestCase):
    def plan(self, line):
        config = (f'# proxmenux-installation={MARKER}\n' + line +
                  'rootfs: local-zfs:subvol-115-disk-0,size=4G\n').encode()
        api = type('Api', (), {'owned': staticmethod(lambda vmid, identity: config)})
        with (patch.object(oci_zfs_recovery, 'enabled', return_value=True),
              patch.object(oci_zfs_recovery, 'api', return_value=api),
              patch.object(oci_zfs_recovery.Path, 'read_bytes', return_value=config),
              patch.object(oci_zfs_recovery, 'run', side_effect=['[]', RuntimeError('storage read')]) as run):
            self.assertIsNone(oci_zfs_recovery.plan({115: {'installation_id': MARKER}}))
        return run.call_count

    def test_a_mount_point_without_the_flag_uses_the_conventional_backup(self):
        self.assertEqual(self.plan('mp0: local-zfs:subvol-115-disk-1,mp=/cache,size=4G\n'), 1)
        self.assertEqual(self.plan('mp0: local-zfs:subvol-115-disk-1,mp=/cache,backup=0,size=4G\n'), 1)
        # A volume in backups goes on to read its storage.
        self.assertEqual(self.plan('mp0: local-zfs:subvol-115-disk-1,mp=/cache,backup=1,size=4G\n'), 2)


if __name__ == '__main__':
    unittest.main()
