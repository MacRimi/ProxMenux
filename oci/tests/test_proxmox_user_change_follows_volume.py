"""A user or group changed in Proxmox (PUID/PGID, lxc.init.uid/gid) and then
an update: the adoption saves the new user in the record before the operation
reads it, and the reused data volume must still follow it."""
import contextlib
import copy
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'src')]

import oci_instance_reconcile as reconcile  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_update_current as update_current  # noqa: E402
from oci_installation_state import sha  # noqa: E402

MARKER = '11111111-1111-4111-8111-111111111111'
BASE = (f'description: proxmenux-instance={MARKER}\n'
        'rootfs: local-lvm:vm-200-disk-0,size=8G\n'
        'unprivileged: 1\ncores: 2\nmemory: 512\n'
        'net0: name=eth0,bridge=vmbr0,hwaddr=02:00:00:00:00:01,ip=dhcp\n'
        'mp0: local-lvm:vm-200-disk-1,mp=/config,backup=1,size=8G\n')


def variables(uid, gid):
    return f'lxc.environment.runtime: PUID={uid}\nlxc.environment.runtime: PGID={gid}\n'


def init_user(uid, gid):
    return f'lxc.init.uid: {uid}\nlxc.init.gid: {gid}\n'


def record(kind):
    before = (BASE + (variables(1000, 1000) if kind == 'variables' else init_user(1000, 1000))).encode()
    deployment = {'vmid': 200, 'rootfs': {'storage': 'local-lvm', 'size_gb': 8},
                  'network': {}, 'resources': {'cores': 2, 'memory_mb': 512}, 'devices': [],
                  'mounts': [{'type': 'managed-volume', 'container_path': '/config', 'source': 'local-lvm',
                              'size_gb': 8, 'backup': True, 'read_only': False}]}
    if kind == 'variables':
        deployment['environment'] = [{'name': 'PUID', 'value': '1000', 'sensitive': False},
                                     {'name': 'PGID', 'value': '1000', 'sensitive': False}]
    else:
        deployment['custom_lxc'] = ['lxc.init.uid: 1000', 'lxc.init.gid: 1000']
    return {
        'schema_version': 1, 'vmid': 200, 'status': 'installed', 'installation_id': MARKER,
        'template': {'id': 'test-app', 'container_contract': {
            'volumes': [{'container_path': '/config', 'required': True}]}},
        'deployment': deployment,
        'observed': {'config': before.decode(), 'config_sha256': sha(before), 'archive_path': '/unused.tar',
                     'resolved_registry_digest': 'sha256:old',
                     'image': {'architecture': 'amd64', 'manifest_digest': 'sha256:old',
                               'defaults': {'Volumes': {}}}},
    }


def changed(kind, uid):
    return (BASE + (variables(uid, uid) if kind == 'variables' else init_user(uid, uid))).encode()


class Prepared(Exception):
    """Stop the operation before it stops or changes the container."""


class TheVolumeFollowsAUserChangedInProxmox(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.current = None
        patches = [patch.object(transaction.instances, 'ROOT', self.root),
                   patch.object(transaction.instances, 'command', side_effect=self.command),
                   patch.object(transaction, 'run', side_effect=self.command)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def command(self, *args):
        if args[:2] == ('pct', 'config'):
            return self.current
        if args[:3] == ('pvesh', 'get', '/cluster/resources'):
            return json.dumps([{'type': 'lxc', 'vmid': 200, 'node': 'pve'}]).encode()
        if args[:2] == ('pvesh', 'get') and args[2].endswith('/config'):
            return b'{}'
        if args[:3] in (('pvesh', 'get', '/cluster/ha/resources'), ('pvesh', 'get', '/cluster/replication')):
            return b'[]'
        if args[:2] == ('pct', 'status'):
            return b'status: running'
        self.fail(f'Unexpected host command: {args}')

    def install(self, kind):
        saved = record(kind)
        path = transaction.instances.location(self.root, 200)
        transaction.instances.write(path, saved)
        return saved

    def change_in_proxmox(self, kind, uid):
        self.current = changed(kind, uid)

    def adopt_from_menu(self):
        # OCI Manage reviews and saves the changes, then starts the update.
        saved = transaction.instances.read(self.root, 200)
        reconcile.commit(self.root, 200, reconcile.propose(saved, self.current))

    def adopt_in_update(self):
        # The Monitor button and the scheduled update adopt in the update itself.
        saved = transaction.instances.read(self.root, 200)
        with transaction.instances.locked(self.root), patch.object(update_current, 'msg_ok'), \
                patch.object(update_current, 'msg_info2'), patch.object(update_current.transaction, 'log'):
            update_current.adopt_proxmox_changes(saved, self.current, 200)

    def prepare(self, operation='update', proposal=None, start=None, refused=None):
        archive = self.root / 'image.tar'
        archive.write_bytes(b'fixture')
        states = []
        start = start or (lambda: transaction.apply(self.root, 200, archive, operation, proposal=proposal))

        def checkpoint(_path, state, phase):
            states.append(copy.deepcopy(state))
            raise Prepared()

        image = {'architecture': 'amd64', 'os': 'linux', 'manifest_digest': 'sha256:new', 'defaults': {}}
        with (patch.object(transaction, 'check_archive'),
              patch.object(transaction.layer_paths, 'prepare', return_value=None),
              patch.object(transaction, 'image_from_archive', return_value=image),
              patch.object(transaction, 'refuse_missing_start_file'),
              patch.object(transaction, 'operation_healthchecks', return_value=(None, {})),
              patch.object(transaction.work_backup, 'locate', side_effect=lambda directory, *_: directory),
              patch.object(transaction, 'rootfs_carry_room', return_value=0),
              patch.object(transaction, 'check_restore_room'),
              patch.object(transaction, 'check_host_network'),
              patch.object(transaction, 'open_log'),
              patch.object(transaction, 'checkpoint', side_effect=checkpoint),
              redirect_stdout(io.StringIO()),
              self.assertRaisesRegex(ValueError, refused) if refused else self.assertRaises(Prepared)):
            start()
        return states[0] if states else None

    def update(self):
        # The update itself, as the menu, the Monitor and a scheduled update run it.
        archive = self.root / 'image.tar'
        with (patch.object(update_current.native_reads, 'session', lambda **_: contextlib.nullcontext()),
              patch('oci_operation_notice.operation', lambda *_: contextlib.nullcontext()),
              patch.object(update_current.transaction, 'warn_nearly_full'),
              patch.object(update_current.layer_cache, 'enabled', return_value=False),
              patch.object(update_current, 'resolve_archive', return_value=(archive, 'sha256:new'))):
            update_current.update(200)

    def test_update_after_the_adoption_passes_the_user_the_volume_still_has(self):
        for kind in ('variables', 'init'):
            for adopt in (self.adopt_from_menu, self.adopt_in_update):
                with self.subTest(kind=kind, entry=adopt.__name__):
                    self.install(kind)
                    self.change_in_proxmox(kind, 2000)
                    adopt()
                    adopted = transaction.instances.read(self.root, 200)
                    self.assertEqual(transaction.mount_idmap.application_ids(
                        adopted['deployment'], adopted['template'], adopted['observed']['config']), (2000, 2000))
                    state = self.prepare()
                    self.assertEqual(state['runtime_deployment']['transaction_application_ids'], [1000, 1000])

    def test_the_update_adopts_and_passes_the_user_the_volume_still_has(self):
        for kind in ('variables', 'init'):
            with self.subTest(kind=kind):
                self.install(kind)
                self.change_in_proxmox(kind, 2000)
                state = self.prepare(start=self.update)
                self.assertEqual(state['record']['deployment'], transaction.instances.read(
                    self.root, 200)['deployment'])
                self.assertEqual(state['runtime_deployment']['transaction_application_ids'], [1000, 1000])

    def test_modify_after_the_adoption_passes_the_user_the_volume_still_has(self):
        self.install('variables')
        self.change_in_proxmox('variables', 2000)
        self.adopt_from_menu()
        adopted = transaction.instances.read(self.root, 200)
        proposal = {'operation': 'recreate', 'candidate': copy.deepcopy(adopted),
                    'base_config_sha256': adopted['observed']['config_sha256']}
        state = self.prepare('recreate', proposal)
        self.assertEqual(state['runtime_deployment']['transaction_application_ids'], [1000, 1000])

    def test_two_adoptions_before_an_operation_keep_the_first_user(self):
        self.install('variables')
        self.change_in_proxmox('variables', 2000)
        self.adopt_from_menu()
        self.change_in_proxmox('variables', 3000)
        self.adopt_from_menu()
        state = self.prepare()
        self.assertEqual(state['runtime_deployment']['transaction_application_ids'], [1000, 1000])

    def test_a_stack_member_keeps_the_user_its_volumes_have(self):
        import oci_stack_modify
        for adopt in (oci_stack_modify.adopt, oci_stack_modify.record_member):
            with self.subTest(entry=adopt.__name__):
                self.install('variables')
                self.change_in_proxmox('variables', 2000)
                with transaction.instances.locked(self.root), \
                        patch.object(oci_stack_modify, 'register'), patch.object(oci_stack_modify, 'snapshot'), \
                        patch.object(reconcile.transaction, 'preflight'):
                    adopt(self.root, 200)
                saved = transaction.instances.read(self.root, 200)
                self.assertEqual(saved['deployment']['environment'][0]['value'], '2000')
                self.assertEqual(transaction.previous_application_ids(saved), [1000, 1000])

    def test_an_invalid_user_is_refused_before_anything_stops(self):
        # The fixture fails on any command that would stop or back up the container.
        for kind, value in (('variables', 'abc'), ('variables', '70000'), ('init', '70000')):
            name = 'PUID=' if kind == 'variables' else 'lxc.init.uid: '
            reason = 'is not numeric' if not value.isdigit() else 'is outside the supported range'
            refused = f'The application user or group {reason}: {name}{value}'
            with self.subTest(entry='update', kind=kind, value=value):
                self.install(kind)
                self.change_in_proxmox(kind, value)
                self.assertIsNone(self.prepare(start=self.update, refused=refused))
            with self.subTest(entry='modify', kind=kind, value=value):
                saved = self.install(kind)
                self.current = saved['observed']['config'].encode()
                candidate = copy.deepcopy(saved)
                if kind == 'variables':
                    candidate['deployment']['environment'][0]['value'] = value
                else:
                    candidate['deployment']['custom_lxc'][0] = f'lxc.init.uid: {value}'
                proposal = {'operation': 'recreate', 'candidate': candidate,
                            'base_config_sha256': saved['observed']['config_sha256']}
                self.assertIsNone(self.prepare('recreate', proposal, refused=refused))
                with self.subTest(entry='native modify'), self.assertRaisesRegex(ValueError, refused):
                    transaction.preflight(saved, candidate, self.current, in_place=True)

    def test_without_an_adoption_the_record_tells_the_user(self):
        self.install('variables')
        self.current = record('variables')['observed']['config'].encode()
        state = self.prepare()
        self.assertEqual(state['runtime_deployment']['transaction_application_ids'], [1000, 1000])

    def test_a_completed_operation_forgets_the_user_it_replaced(self):
        self.install('variables')
        self.change_in_proxmox('variables', 2000)
        self.adopt_from_menu()
        adopted = transaction.instances.read(self.root, 200)
        journal = self.root / 'transaction.json'
        pending = dict(copy.deepcopy(adopted), status='updating', pending_transaction=str(journal),
                       transaction_id='t1')
        transaction.instances.write(transaction.instances.location(self.root, 200), pending)
        state = {'id': 't1', 'vmid': 200, 'phase': 'health-passed', 'record': adopted,
                 'candidate_contract': copy.deepcopy(adopted), 'archive': '/unused.tar',
                 'registry_digest': 'sha256:new', 'validated_config_sha256': sha(self.current)}
        with (patch.object(transaction, 'owned', return_value=self.current),
              patch.object(transaction.gpu_devices, 'check'),
              patch.object(transaction.instances, 'image_from_archive', return_value={}),
              patch.object(transaction, 'checkpoint')):
            transaction.commit(self.root, journal, state)
        committed = transaction.instances.read(self.root, 200)
        self.assertNotIn(transaction.instances.ADOPTED_FROM_IDS, committed)
        self.assertEqual(transaction.previous_application_ids(committed), [2000, 2000])


if __name__ == '__main__':
    unittest.main()
