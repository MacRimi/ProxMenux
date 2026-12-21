"""Every network device the user adds in Proxmox past net1 (net2, net3...)
goes back to the rebuilt container exactly as it was written, the same way
net1 does: an update, a Modify, a stack member and an adoption keep it."""
import copy
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))

import oci_instance_reconcile as reconcile  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
from oci_installation_state import sha  # noqa: E402

MARKER = '11111111-1111-4111-8111-111111111111'
BASE = (f'description: proxmenux-instance={MARKER}\n'
        'rootfs: local-lvm:vm-200-disk-0,size=8G\n'
        'unprivileged: 1\ncores: 2\nmemory: 512\n'
        'net0: name=eth0,bridge=vmbr0,hwaddr=02:00:00:00:00:01,ip=dhcp\n'
        'tags: oci\n').encode()
NET2 = 'name=eth2,bridge=vmbr2,hwaddr=02:00:00:00:00:02,ip=10.2.0.5/24,tag=20,type=veth'
NET3 = 'name=eth3,bridge=vmbr3,hwaddr=02:00:00:00:00:03,ip=dhcp,firewall=1,type=veth'
NET15 = 'name=storage,bridge=vmbr15,hwaddr=02:00:00:00:00:0F,ip=manual,mtu=9000,type=veth'
EXTRA = (f'net2: {NET2}\nnet3: {NET3}\nnet15: {NET15}\n').encode()


def record(config=BASE):
    return {
        'schema_version': 1, 'vmid': 200, 'status': 'installed',
        'installation_id': MARKER,
        'template': {'id': 'test-app', 'container_contract': {'volumes': []}},
        'deployment': {
            'vmid': 200, 'rootfs': {'storage': 'local-lvm', 'size_gb': 8},
            'network': {}, 'resources': {'cores': 2, 'memory_mb': 512},
            'mounts': [], 'devices': [],
        },
        'observed': {
            'config': config.decode(), 'config_sha256': sha(config),
            'image': {'architecture': 'amd64', 'manifest_digest': 'sha256:old',
                      'defaults': {'Volumes': {}}},
        },
    }


class Prepared(Exception):
    """Stop a mocked transaction before it can stop or modify any container."""


class AddedDevicesAreAccepted(unittest.TestCase):
    def test_devices_added_in_proxmox_are_not_refused(self):
        for added in (EXTRA, f'net2: {NET2}\n'.encode(), f'net31: {NET3}\n'.encode()):
            with self.subTest(added=added):
                self.assertEqual(transaction.external_changes(record(), BASE + added), {})
                self.assertEqual(transaction.external_changes(record(), BASE + added, adopt=False), {})

    def test_devices_changed_or_removed_in_proxmox_are_not_refused(self):
        saved = record(BASE + EXTRA)
        changed = (BASE + EXTRA).replace(b'bridge=vmbr2', b'bridge=vmbr9')
        self.assertEqual(transaction.external_changes(saved, changed), {})
        self.assertEqual(transaction.external_changes(saved, BASE), {})

    def test_adoption_needs_no_review_for_them(self):
        self.assertIsNone(reconcile.propose(record(), BASE + EXTRA))
        self.assertIsNone(reconcile.propose(record(BASE + EXTRA), BASE))

    def test_the_rebuild_check_accepts_them(self):
        saved = record(BASE + EXTRA)
        with patch.object(transaction, 'refuse_high_availability'):
            for kept in ({}, {'in_place': True}, {'adopting': True}, {'coordinated': {'stack': 'test'}}):
                with self.subTest(**kept):
                    transaction.preflight(saved, copy.deepcopy(saved), BASE + EXTRA, **kept)

    def test_only_network_device_numbers_are_taken(self):
        for key in ('net2', 'net3', 'net15', 'net31', 'net99'):
            self.assertTrue(transaction.kept_as_is(key), key)
        for key in ('net', 'net02', 'net100', 'net2a', 'xnet2', 'netx', 'mp2', 'dev2'):
            self.assertFalse(transaction.kept_as_is(key), key)
        saved = record()
        with self.assertRaisesRegex(ValueError, 'net02'):
            transaction.external_changes(saved, BASE + f'net02: {NET2}\n'.encode())

    def test_net0_is_still_taken_into_the_record(self):
        saved = record(BASE + EXTRA)
        current = (BASE + EXTRA).replace(b'bridge=vmbr0', b'bridge=vmbr7')
        self.assertEqual(transaction.external_changes(saved, current), {'bridge': 'vmbr7'})


class AddedDevicesAreKept(unittest.TestCase):
    def prepare(self, folder, operation, coordinated=None):
        current = BASE + EXTRA
        saved = record(current)
        archive = folder / 'image.tar'
        archive.write_bytes(b'fixture')
        states = []

        def checkpoint(_path, state, phase):
            self.assertEqual(phase, 'prepared')
            states.append(copy.deepcopy(state))
            raise Prepared()

        def command(*args):
            if args[:2] == ('pct', 'config'):
                return current
            if args[:3] in (('pvesh', 'get', '/cluster/ha/resources'), ('pvesh', 'get', '/cluster/replication')):
                return b'[]'
            if args[:2] == ('pct', 'status'):
                return b'status: running'
            self.fail(f'Unexpected host command: {args}')

        proposal = {'operation': 'recreate', 'candidate': copy.deepcopy(saved)} if operation == 'recreate' else None
        image = {'architecture': 'amd64', 'os': 'linux', 'manifest_digest': 'sha256:new', 'defaults': {}}
        with (patch.object(transaction.instances, 'read', return_value=saved),
              patch.object(transaction, 'run', side_effect=command),
              patch.object(transaction, 'check_archive'),
              patch.object(transaction.layer_paths, 'prepare', return_value=None),
              patch.object(transaction, 'image_from_archive', return_value=image),
              patch.object(transaction.work_backup, 'locate', side_effect=lambda directory, *_: directory),
              patch.object(transaction, 'check_restore_room'),
              patch.object(transaction, 'check_host_network'),
              patch.object(transaction, 'open_log'),
              patch.object(transaction, 'checkpoint', side_effect=checkpoint),
              redirect_stdout(io.StringIO()), self.assertRaises(Prepared)):
            transaction.apply(folder, 200, archive, operation, proposal=proposal, coordinated=coordinated)
        return states[0]

    def test_update_and_modify_keep_them_exactly(self):
        for operation in ('update', 'recreate'):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as name:
                kept = self.prepare(Path(name), operation)['runtime_deployment']['kept_proxmox_settings']
                self.assertEqual({key: kept.get(key) for key in ('net2', 'net3', 'net15')},
                                 {'net2': NET2, 'net3': NET3, 'net15': NET15})

    def test_stack_members_keep_them_exactly(self):
        for operation in ('update', 'recreate'):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as name:
                preserved = self.prepare(Path(name), operation, coordinated={'stack': 'test'})['preserved_stack_config']
                self.assertEqual((preserved['net2'], preserved['net3'], preserved['net15']), (NET2, NET3, NET15))

    def test_the_stack_puts_them_back_as_arguments(self):
        calls = []
        with patch.object(transaction, 'run', side_effect=lambda *args: calls.append(args) or b'entrypoint: /init\n'):
            transaction.apply_preserved_stack_config(200, {'net2': NET2, 'net15': NET15})
        self.assertIn(('pct', 'set', '200', '--net2', NET2), calls)
        self.assertIn(('pct', 'set', '200', '--net15', NET15), calls)


@unittest.skipUnless(shutil.which('bash') and shutil.which('jq'), 'bash and jq are needed')
class InstallerPutsThemBack(unittest.TestCase):
    SHIMS = '''
pct() { printf '%s\\0' "$@" >> "$CALLS"; printf '\\n' >> "$CALLS"; }
oci_quiet() { "$@"; }
translate() { printf '%s' "$1"; }
die() { printf '%s\\n' "$*" >&2; exit 1; }
'''

    def run_kept(self, folder, kept):
        installer = (ROOT / 'remote/install_oci.sh').read_text()
        function = re.search(r'^apply_kept_settings\(\) \{\n.*?^\}\n', installer, re.M | re.S).group(0)
        deployment = folder / 'deployment.json'
        deployment.write_text(json.dumps({'kept_proxmox_settings': kept}))
        calls = folder / 'calls'
        calls.touch()
        done = subprocess.run(['bash', '-euc', self.SHIMS + function + '\napply_kept_settings'],
                              env=dict(os.environ, VMID='200', DEPLOYMENT_FILE=str(deployment), CALLS=str(calls)),
                              capture_output=True, text=True, cwd=folder)
        return done, [line.split(b'\0')[:-1] for line in calls.read_bytes().splitlines()]

    def test_each_device_is_set_with_its_value_as_one_argument(self):
        hostile = 'name=eth4,bridge=vmbr4;touch pwned,ip=$(touch pwned2)'
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            done, commands = self.run_kept(folder, {'net1': 'name=eth1,bridge=vmbr1,ip=dhcp', 'net2': NET2,
                                                    'net15': NET15, 'net31': hostile})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(commands, [[b'set', b'200', b'--net1', b'name=eth1,bridge=vmbr1,ip=dhcp'],
                                        [b'set', b'200', b'--net2', NET2.encode()],
                                        [b'set', b'200', b'--net15', NET15.encode()],
                                        [b'set', b'200', b'--net31', hostile.encode()]])
            self.assertFalse((folder / 'pwned').exists() or (folder / 'pwned2').exists())

    def test_anything_else_that_looks_like_a_device_is_refused(self):
        for key in ('net', 'net02', 'net100', 'net2a', 'net2 --delete rootfs', 'net2\nunprivileged'):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as name:
                done, commands = self.run_kept(Path(name), {key: 'name=eth2,bridge=vmbr2'})
                self.assertEqual(done.returncode, 1)
                self.assertIn('Unsupported kept setting', done.stderr)
                self.assertEqual(commands, [])


if __name__ == '__main__':
    unittest.main()
