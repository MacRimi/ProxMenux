"""The next operation must use the disks kept at the end of stack recovery."""
import copy
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))

import oci_stack_modify as modify
import oci_stack_native as native


class KeptDisks(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name)
        self.journal = self.root / '120/stack-transactions/op/transaction.json'
        self.enterContext(patch.object(native.instances, "ROOT", self.root))
        self.live = {}
        self.members = []
        for vmid in (120, 121):
            marker = f'00000000-0000-4000-8000-{vmid:012d}'
            config = (f'description: proxmenux-instance={marker}\nunprivileged: 1\n'
                      f'net0: name=eth0,bridge=vmbr0,hwaddr=02:00:00:00:00:{vmid-100},ip=dhcp\nrootfs: local:vm-{vmid}-disk-0,size=8G\n')
            deployment = {'vmid': vmid, 'rootfs': {'storage': 'local', 'size_gb': 8}, 'mounts': []}
            if vmid == 121:
                config += 'mp0: local:vm-121-disk-1,mp=/data,backup=1,size=8G\n'
                deployment['mounts'].append({'type': 'managed-volume', 'container_path': '/data',
                    'source': 'local', 'size_gb': 8, 'backup': True, 'read_only': False})
            self.live[vmid] = config.encode()
            self.members.append({'schema_version': 1, 'vmid': vmid, 'installation_id': marker,
                'deployment': deployment, 'status': 'installed', 'template': {'defaults': {}, 'container_contract': {'volumes': [{'container_path': '/data', 'required': True}] if vmid == 121 else []}},
                'observed': {'archive_path': 'old.tar', 'resolved_registry_digest': 'sha256:a',
                             'image': {'defaults': {}}, 'config': config, 'config_sha256': native.sha(config.encode())}})
        services = [{'vmid': row['vmid'], 'deployment': copy.deepcopy(row['deployment'])} for row in self.members]
        stack_id = self.members[0]['installation_id']
        for member in self.members:
            member['stack_member'] = {'primary_vmid': 120, 'stack_id': stack_id}
        self.members[0]['stack'] = {'id': stack_id, 'deployment': {'services': services}}
        self.plan = {'primary_vmid': 120, 'members': self.members, 'start_order': [121, 120]}
        native.instances.write(self.journal, {'id': 'op', 'phase': 'recovering', 'replacement_intent': True})
        for record in self.members:
            path = native.instances.location(self.root, record['vmid'])
            native.instances.write(path, dict(record, pending_stack_transaction=str(self.journal)))
        self.live[121] = self.live[121].replace(b'local:vm-121-', b'pool:subvol-121-').replace(
            b'disk-0,size=8G', b'disk-0,size=8704M').replace(b'size=8G', b'size=24G')
        for module, name in ((native.instances, 'command'), (native.member_tx, 'run')):
            stub = patch.object(module, name, side_effect=self.command)
            stub.start()
            self.addCleanup(stub.stop)

    def command(self, *args):
        if args[:2] == ('pct', 'config'):
            return self.live[int(args[2])]
        if args[:3] == ('pvesh', 'get', '/cluster/resources'):
            node = socket.gethostname().split('.')[0]
            return json.dumps([{'vmid': n, 'type': 'lxc', 'node': node} for n in self.live]).encode()
        self.assertEqual(args[:2], ('pvesh', 'get'))
        self.assertTrue(args[2].endswith('/config'))
        return b'{}'

    def restore(self):
        adapter = native.NativeAdapter(self.root, self.journal, self.plan)
        adapter.keep_current = True
        adapter.restore_contracts(self.plan, 'op')

    def removed_host_folder(self):
        record = self.members[1]
        mount = 'mp1: /mnt/files,mp=/files,ro=1\n'
        nested = native.member_tx.nested_mounts
        lines = ''.join(line + '\n' for group in nested.groups(mount.encode()) for line in group)
        self.assertIn('lxc.mount.entry:', lines)
        record['deployment']['mounts'].append({'type': 'host-bind', 'container_path': '/files',
            'source': '/mnt/files', 'backup': False, 'read_only': True})
        record['observed']['config'] += mount + lines
        record['observed']['config_sha256'] = native.sha(record['observed']['config'].encode())
        self.live[121] += lines.encode()
        return nested

    def test_follow_removed_host_folder_before_adoption(self):
        nested = self.removed_host_folder()
        conf = self.root / '121.conf'
        snapshot = b'\n[before]\n' + self.live[121]
        conf.write_bytes(self.live[121] + snapshot)
        follow = nested.follow

        def repair(vmid):
            self.assertEqual(vmid, 121)
            with patch.object(nested, 'Path', return_value=conf):
                follow(vmid)
            self.live[vmid] = conf.read_bytes().split(b'\n[')[0]

        with patch.object(nested, 'follow', side_effect=repair) as called:
            self.restore()
            called.assert_called_once_with(121)
        self.assertTrue(conf.read_bytes().endswith(snapshot))
        self.assertFalse(nested.stale(self.live[121]))
        member = native.instances.read(self.root, 121)
        self.assertEqual(member['observed']['config'], self.live[121].decode())
        self.assertEqual([m['container_path'] for m in member['deployment']['mounts']], ['/data'])
        modify.adopt(self.root, 121)

    def test_follow_cannot_hide_a_concurrent_change(self):
        nested = self.removed_host_folder()

        def change(vmid):
            self.live[vmid] = nested.without(self.live[vmid]) + b'memory: 4096\n'

        with patch.object(nested, 'follow', side_effect=change), patch.object(native.instances, 'write') as write:
            with self.assertRaisesRegex(ValueError, 'evidence'):
                self.restore()
            write.assert_not_called()

    def test_move_and_resize_survive_the_next_adoption(self):
        self.restore()
        modify.adopt(self.root, 121)
        primary = native.instances.read(self.root, 120)['stack']
        member = native.instances.read(self.root, 121)
        self.assertEqual(member['observed']['config'], self.live[121].decode())
        self.assertEqual(member['deployment']['rootfs'], {'storage': 'pool', 'size_gb': 8.5})
        disk, = member['deployment']['mounts']
        self.assertEqual((disk['source'], disk['size_gb']), ('pool', 24))
        self.assertEqual(primary['members'][0]['deployment'], member['deployment'])
        self.assertEqual(primary['deployment']['services'][1]['deployment'], member['deployment'])
        native.member_tx.check_runtime_mounts(self.live[121], member['deployment'])

    def test_resources_and_extra_volume_survive_next_adoption(self):
        self.live[121] += (b'memory: 4096\ncores: 4\nonboot: 1\n'
                           b'mp1: pool:subvol-121-disk-2,mp=/extra,size=12G,backup=1\n')
        self.restore()
        modify.adopt(self.root, 121)
        deployment = native.instances.read(self.root, 121)['deployment']
        self.assertEqual(deployment['resources']['memory_mb'], 4096)
        self.assertEqual(deployment['resources']['cores'], 4)
        self.assertTrue(deployment['onboot'])
        self.assertEqual(deployment['mounts'][1]['container_path'], '/extra')
        stack = native.instances.read(self.root, 120)['stack']
        self.assertEqual(stack['members'][0]['deployment'], deployment)
        self.assertEqual(stack['deployment']['services'][1]['deployment'], deployment)
        native.member_tx.check_runtime_mounts(self.live[121], deployment)
        records = {n: native.instances.read(self.root, n) for n in self.live}
        inventory = {n: r['installation_id'] for n, r in records.items()}
        update = native.oci_stack_plan.build(records[120], records, inventory, 'update')
        self.assertEqual(update['members'][0]['deployment'], deployment)

    def test_host_folder_replaces_managed_disk(self):
        self.live[121] = self.live[121].split(b'mp0:')[0] + (
            b'mp0: /mnt/files,mp=/data,ro=1\nunused0: pool:subvol-121-disk-1\n')
        with patch.object(native.reconcile.host_mounts, 'validate_source'), \
                patch.object(native.reconcile.host_mounts, 'snapshot', return_value={}):
            self.restore()
            modify.adopt(self.root, 121)
        disk, = native.instances.read(self.root, 121)['deployment']['mounts']
        self.assertEqual((disk['source'], disk['type'], disk['read_only']), ('/mnt/files', 'host-bind', True))
        self.assertFalse(disk['backup'])

    def test_native_member_keeps_the_complete_volume_id(self):
        plan = self.members[1]['deployment']
        plan.update(replay_profile={'adapter': 'test'}, native_config=self.members[1]['observed']['config'])
        self.enterContext(patch.dict(modify.CONVERTERS, {'test': lambda record: record}))
        mount = plan['mounts'][0]
        mount.update(existing_volume=True, source='local:vm-121-disk-1')
        self.restore()
        disk, = native.instances.read(self.root, 121)['deployment']['mounts']
        self.assertEqual(disk['source'], 'pool:subvol-121-disk-1')
        self.assertEqual(mount['source'], 'local:vm-121-disk-1')

    def test_adapter_member_settings_waiting_for_a_restart_are_refused(self):
        plan = self.members[1]['deployment']
        plan.update(replay_profile={'adapter': 'test'}, native_config=self.members[1]['observed']['config'])
        self.enterContext(patch.dict(modify.CONVERTERS, {'test': lambda record: record}))
        (self.root / '121.conf').write_bytes(self.live[121] + b'\n[pve:pending]\nmemory: 4096\n')
        original = [native.instances.read(self.root, n) for n in self.live]
        with patch.object(native.reconcile, 'CONFIGS', self.root), \
                patch.object(modify, 'adopt_member_settings') as adopt:
            with self.assertRaisesRegex(ValueError, 'wait for the container to restart'):
                self.restore()
            adopt.assert_not_called()
        self.assertEqual([native.instances.read(self.root, n) for n in self.live], original)

    def test_a_change_during_observation_leaves_both_records_pending(self):
        observe = native.instances.observe

        def changed(vmid, *args):
            if vmid == 121:
                self.live[121] = self.live[121].replace(b'24G', b'32G')
            return observe(vmid, *args)

        with patch.object(native.instances, 'observe', side_effect=changed), \
                patch.object(native.instances, 'write') as write:
            with self.assertRaisesRegex(ValueError, 'evidence'):
                self.restore()
            write.assert_not_called()

    def test_unsafe_disks_do_not_publish_any_member(self):
        config = self.live[121]
        original = [native.instances.read(self.root, n) for n in self.live]
        for bad in (config.replace(b'121-disk-1', b'122-disk-1'), config.replace(b',size=24G', b''),
                    config.replace(b'121-disk-0', b'122-disk-0'), config.split(b'mp0:')[0],
                    config.replace(b'pool:subvol-121-disk-1', b'/host/data'),
                    config.replace(b'000000000121', b'000000000131')):
            with self.subTest(config=bad):
                self.live[121] = bad
                with self.assertRaises(ValueError):
                    self.restore()
                self.assertEqual([native.instances.read(self.root, n) for n in self.live], original)
