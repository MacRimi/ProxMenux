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
        self.live = {}
        self.members = []
        for vmid in (120, 121):
            marker = f'00000000-0000-4000-8000-{vmid:012d}'
            config = (f'description: proxmenux-instance={marker}\nunprivileged: 1\n'
                      f'rootfs: local:vm-{vmid}-disk-0,size=8G\n')
            deployment = {'vmid': vmid, 'rootfs': {'storage': 'local', 'size_gb': 8}, 'mounts': []}
            if vmid == 121:
                config += 'mp0: local:vm-121-disk-1,mp=/data,backup=1,size=8G\n'
                deployment['mounts'].append({'type': 'managed-volume', 'container_path': '/data',
                    'source': 'local', 'size_gb': 8, 'backup': True, 'read_only': False})
            self.live[vmid] = config.encode()
            self.members.append({'schema_version': 1, 'vmid': vmid, 'installation_id': marker,
                'deployment': deployment, 'status': 'installed',
                'observed': {'archive_path': 'old.tar', 'resolved_registry_digest': 'sha256:a',
                             'image': {}, 'config': config, 'config_sha256': native.sha(config.encode())}})
        services = [{'vmid': row['vmid'], 'deployment': copy.deepcopy(row['deployment'])} for row in self.members]
        self.members[0]['stack'] = {'deployment': {'services': services}}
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

    def test_native_member_keeps_the_complete_volume_id(self):
        mount = self.members[1]['deployment']['mounts'][0]
        mount.update(existing_volume=True, source='local:vm-121-disk-1')
        self.restore()
        disk, = native.instances.read(self.root, 121)['deployment']['mounts']
        self.assertEqual(disk['source'], 'pool:subvol-121-disk-1')
        self.assertEqual(mount['source'], 'local:vm-121-disk-1')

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
