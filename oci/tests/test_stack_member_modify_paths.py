"""Modify of a stack member: a path replaced at the same container path, a
failure partway undone, the record following the paths Modify changed, the
extra mark of a path added after the installation, and the binding of a
completed job following the configuration of its container."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'tests')]

import oci_compose_jobs as compose_jobs  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_stack_modify as stack_modify  # noqa: E402
import oci_stack_native as stack_native  # noqa: E402

MARKER = '11111111-1111-1111-1111-111111111111'
DIGEST = 'sha256:' + 'a' * 64


class FakePct:
    """`pct config` and `pct set` on one container, as Proxmox answers them:
    a new volume is allocated, a detached volume becomes unused, deleting an
    unused volume destroys it, and an unused entry of a volume attached again
    is dropped."""

    def __init__(self, vmid, values, fail_on=None):
        self.vmid, self.values, self.fail_on = vmid, dict(values), fail_on
        self.destroyed, self.disk = [], 10

    def text(self):
        return ''.join(f'{key}: {value}\n' for key, value in sorted(self.values.items()))

    def unused_key(self):
        return next(f'unused{index}' for index in range(256) if f'unused{index}' not in self.values)

    def __call__(self, *command):
        if command[:2] == ('pct', 'config'):
            return self.text()
        assert command[:3] == ('pct', 'set', str(self.vmid)), command
        option, value = command[3], (command[4] if len(command) > 4 else None)
        if self.fail_on and self.fail_on(option, value):
            raise RuntimeError('pct set: failed')
        if option == '--delete':
            old = self.values.pop(value)
            volume = old.split(',', 1)[0]
            if value.startswith('unused'):
                self.destroyed.append(volume)
            elif value.startswith('mp') and not volume.startswith('/'):
                self.values[self.unused_key()] = volume
            return ''
        key = option[2:]
        volume, _, rest = value.partition(',')
        if not volume.startswith('/') and ':' in volume and volume.split(':', 1)[1].isdigit():
            storage, size = volume.split(':', 1)
            self.disk += 1
            volume = f'{storage}:vm-{self.vmid}-disk-{self.disk}'
            rest = f'{rest},size={size}G'
        old = self.values.get(key)
        self.values[key] = f'{volume},{rest}'
        if old and not old.startswith('/') and old.split(',', 1)[0] != volume:
            self.values[self.unused_key()] = old.split(',', 1)[0]
        used = {v.split(',', 1)[0] for k, v in self.values.items() if k.startswith('mp')}
        for unused in [k for k, v in self.values.items() if k.startswith('unused') and v in used]:
            del self.values[unused]
        return ''


def changes(**values):
    return {'remove_mounts': [], 'add_mounts': [], 'change_mounts': {}, 'remove_devices': [],
            'add_devices': [], 'resources': {}, 'environment': {'set': {}, 'unset': []}, **values}


def volume(storage='local-lvm', size=4, path='/data'):
    return {'type': 'managed-volume', 'container_path': path, 'source': storage, 'size_gb': size,
            'read_only': False, 'custom': True}


BEFORE = {'mp0': 'local-lvm:vm-130-disk-1,mp=/other,backup=1,size=2G',
          'mp3': 'local-lvm:vm-130-disk-2,mp=/data,backup=1,size=8G',
          'rootfs': 'local-lvm:vm-130-disk-0,size=8G'}


class ReplacedPathTests(unittest.TestCase):
    def run_change(self, pct, wanted):
        with patch.object(stack_modify, 'run', pct), \
                patch.object(stack_modify.oci_nested_mounts, 'follow'), \
                patch.object(stack_modify, 'msg_ok'), \
                patch.object(stack_modify.transaction, 'storages_free',
                             return_value={'local-lvm': ('lvmthin', 1 << 40)}):
            targets = stack_modify.validate(130, wanted, {})
            progress = stack_modify.apply(130, wanted, (100000, 100000), targets)
            stack_modify.delete_detached(130, progress['detached'])
        return progress

    def test_a_path_removed_and_added_again_keeps_the_new_volume(self):
        pct = FakePct(130, BEFORE)
        progress = self.run_change(pct, changes(remove_mounts=['/data'], add_mounts=[volume()]))
        mounted = {stack_modify.options(v)['mp']: v.split(',', 1)[0]
                   for k, v in pct.values.items() if k.startswith('mp')}
        self.assertEqual(mounted, {'/other': 'local-lvm:vm-130-disk-1', '/data': 'local-lvm:vm-130-disk-11'})
        # Only the volume of the removed path is deleted, and only at the end.
        self.assertEqual(pct.destroyed, ['local-lvm:vm-130-disk-2'])
        self.assertEqual(progress['created'], ['local-lvm:vm-130-disk-11'])
        self.assertFalse([k for k in pct.values if k.startswith('unused')])

    def test_the_volume_of_a_removed_path_is_only_detached_until_the_end(self):
        pct = FakePct(130, BEFORE)
        wanted = changes(remove_mounts=['/data'])
        with patch.object(stack_modify, 'run', pct), \
                patch.object(stack_modify.oci_nested_mounts, 'follow'), \
                patch.object(stack_modify, 'msg_ok'):
            progress = stack_modify.apply(130, wanted, (100000, 100000), stack_modify.validate(130, wanted, {}))
        self.assertEqual(pct.destroyed, [])
        self.assertEqual(progress['detached'], ['local-lvm:vm-130-disk-2'])
        self.assertIn('local-lvm:vm-130-disk-2', pct.values.values())


class RoomBeforeStoppingTests(unittest.TestCase):
    def test_a_new_volume_needs_an_active_storage_and_room_on_a_thick_lvm(self):
        with patch.object(stack_modify.transaction, 'storages_free',
                          return_value={'thick': ('lvm', 2 * 1024 ** 3), 'thin': ('lvmthin', 1024 ** 3)}):
            with self.assertRaisesRegex(ValueError, 'Not enough free space on thick'):
                stack_modify.check_room(changes(add_mounts=[volume('thick', 4)]))
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                stack_modify.check_room(changes(add_mounts=[volume('elsewhere', 4)]))
            # Thin storage can hold more than it has free, as Proxmox allows.
            stack_modify.check_room(changes(add_mounts=[volume('thin', 4)]))
            stack_modify.check_room(changes(add_mounts=[volume('thick', 1)]))

    def test_a_storage_that_cannot_be_read_is_not_checked(self):
        with patch.object(stack_modify.transaction, 'storages_free', side_effect=RuntimeError('pvesm')), \
                patch.object(stack_modify.transaction, 'log'):
            stack_modify.check_room(changes(add_mounts=[volume('any', 4)]))

    @unittest.skipIf(os.geteuid() == 0, 'root can write to any directory')
    def test_a_host_directory_that_cannot_be_created_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            locked = Path(folder) / 'locked'
            locked.mkdir(mode=0o500)
            try:
                bind = {'type': 'host-bind', 'container_path': '/media', 'source': str(locked / 'new' / 'media')}
                with self.assertRaisesRegex(ValueError, 'host directory is not available'):
                    stack_modify.check_room(changes(add_mounts=[bind]))
                with self.assertRaisesRegex(ValueError, 'host directory is not available'):
                    stack_modify.check_room(changes(change_mounts={'/media': {'source': str(locked / 'x')}}))
                stack_modify.check_room(changes(add_mounts=[dict(bind, source=str(Path(folder) / 'a' / 'b'))]))
            finally:
                locked.chmod(0o700)


class FailureUndoneTests(unittest.TestCase):
    def setUp(self):
        self.record = {'vmid': 130, 'installation_id': MARKER, 'stack_member': {'primary_vmid': 129},
                       'deployment': {'mounts': [], 'devices': []}, 'observed': {'image': {}}}
        self.primary = {'vmid': 129, 'installation_id': MARKER, 'stack': {'members': []}}
        self.written = {}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for value in (self.record, self.primary):
            self.path(value['vmid']).write_text(json.dumps(value))

    def path(self, vmid):
        return self.root / str(vmid)

    def store(self, path, value):
        path.write_text(json.dumps(value))
        self.written[path.name] = value

    def changed(self, *vmids):
        """What the forward path of Modify writes into these records."""
        for vmid in vmids:
            value = copy.deepcopy(self.record if vmid == 130 else self.primary)
            value['changed'] = True
            self.path(vmid).write_text(json.dumps(value))

    def failing(self, *vmids):
        """A failure of Modify after it changed these records."""
        def failure(*args):
            self.changed(*vmids)
            self.failed = True
            raise ValueError('adoption refused')
        self.failed = False
        return failure

    def modify(self, pct, wanted, failure, write=None):
        def read(root, vmid):
            return copy.deepcopy(self.record if vmid == 130 else self.primary)

        with patch.object(stack_modify, 'run', pct), \
                patch.object(stack_modify.instances, 'command', side_effect=lambda *c: pct(*c).encode()), \
                patch.object(stack_modify.instances, 'read', side_effect=read), \
                patch.object(stack_modify.instances, 'location', side_effect=lambda root, vmid: self.path(vmid)), \
                patch.object(stack_modify.instances, 'write', side_effect=write or self.store), \
                patch.object(stack_modify.oci_nested_mounts, 'follow'), \
                patch.object(stack_modify, 'is_running', return_value=False), \
                patch.object(stack_modify, 'directory_owner', return_value=(100000, 100000)), \
                patch.object(stack_modify, 'record_member', side_effect=failure), \
                patch.object(stack_modify, 'msg_ok') as self.ok, patch.object(stack_modify, 'msg_info'), \
                patch.object(stack_modify, 'msg_warn') as warn, patch.object(stack_modify, 'msg_error') as error, \
                patch.object(stack_modify.transaction, 'storages_free',
                             return_value={'local-lvm': ('lvmthin', 1 << 40)}):
            targets = stack_modify.validate(130, wanted, self.record)
            with self.assertRaises(ValueError):
                stack_modify._modify(Path('/r'), 130, wanted, targets, Path('/r/config-before.conf'))
        return warn, error

    def test_removing_the_last_variable_deletes_env_and_a_failed_save_restores_it(self):
        pct = FakePct(130, dict(BEFORE, env='ONLY='))
        wanted = changes(environment={'set': {}, 'unset': ['ONLY']})

        def update(vmid, installation_id, expected, values, delete=()):
            self.assertEqual(expected, pct.text().encode())
            for key in delete:
                del pct.values[key]
            pct.values.update(values)

        def refuse(*args):
            self.assertNotIn('env', pct.values)
            raise ValueError('adoption refused')

        with patch.object(stack_modify.native_modify, 'set_config', side_effect=update) as apply:
            warn, error = self.modify(pct, wanted, refuse)
        self.assertEqual(apply.call_count, 2)
        self.assertEqual(pct.values, dict(BEFORE, env='ONLY='))
        error.assert_not_called()
        warn.assert_called_once()

    def test_a_failure_after_the_paths_changed_puts_every_key_back(self):
        pct = FakePct(130, BEFORE)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'new' / 'media'
            wanted = changes(remove_mounts=['/data'],
                             add_mounts=[volume(path='/data'),
                                         {'type': 'host-bind', 'container_path': '/media', 'source': str(source),
                                          'read_only': False}])
            with patch.object(stack_modify.host_mounts, 'give', return_value=True):
                warn, error = self.modify(pct, wanted, self.failing(130, 129))
            # The directory this run created is gone with it.
            self.assertFalse((Path(folder) / 'new').exists())
        self.assertEqual(pct.values, BEFORE)
        # The volume it created is deleted; the one of the removed path never is.
        self.assertEqual(pct.destroyed, ['local-lvm:vm-130-disk-11'])
        self.assertEqual(self.written['130'], self.record)
        self.assertEqual(self.written['129'], self.primary)
        warn.assert_called_once()
        error.assert_not_called()

    def test_the_volume_of_a_removed_path_is_deleted_once_the_record_is_saved(self):
        pct = FakePct(130, BEFORE)
        order = []
        wanted = changes(remove_mounts=['/data'])
        with patch.object(stack_modify, 'run', pct), \
                patch.object(stack_modify.instances, 'command', side_effect=lambda *c: pct(*c).encode()), \
                patch.object(stack_modify.instances, 'read', return_value=copy.deepcopy(self.record)), \
                patch.object(stack_modify.oci_nested_mounts, 'follow'), \
                patch.object(stack_modify, 'is_running', return_value=False), \
                patch.object(stack_modify, 'directory_owner', return_value=(100000, 100000)), \
                patch.object(stack_modify, 'record_member',
                             side_effect=lambda *a: order.append(('record', list(pct.destroyed)))), \
                patch.object(stack_modify, 'rebind_job'), \
                patch.object(stack_modify, 'register',
                             side_effect=lambda *a: order.append(('register', list(pct.destroyed)))), \
                patch.object(stack_modify, 'msg_ok'), patch.object(stack_modify, 'msg_info'):
            stack_modify._modify(Path('/r'), 130, wanted, stack_modify.validate(130, wanted, self.record))
        self.assertEqual(order, [('record', []), ('register', ['local-lvm:vm-130-disk-2'])])
        self.assertFalse([k for k in pct.values if k.startswith('unused')])

    def test_what_cannot_be_put_back_is_named_with_the_saved_configuration(self):
        pct = FakePct(130, BEFORE)
        wanted = changes(remove_mounts=['/data'])
        pct.fail_on = lambda option, value: option == '--mp3'
        warn, error = self.modify(pct, wanted, ValueError('adoption refused'))
        text = error.call_args[0][0]
        self.assertIn('mp3', text)
        self.assertIn('/r/config-before.conf', text)
        # The detached volume is still there, never destroyed.
        self.assertIn('local-lvm:vm-130-disk-2', pct.values.values())
        self.assertEqual(pct.destroyed, [])

    def test_a_record_that_cannot_be_written_does_not_stop_the_rest_of_the_undo(self):
        def write(path, value):
            if self.failed and path.name == '130':
                raise OSError(28, 'No space left on device')
            self.store(path, value)

        pct = FakePct(130, BEFORE)
        wanted = changes(remove_mounts=['/data'], add_mounts=[volume(path='/data')])
        # The failure of Modify itself is the one raised, not the one of the undo.
        warn, error = self.modify(pct, wanted, self.failing(130), write)
        self.assertEqual(pct.values, BEFORE)
        self.assertEqual(pct.destroyed, ['local-lvm:vm-130-disk-11'])
        # The record of the main container was never changed, so it is not written.
        self.assertEqual(self.written, {})
        warn.assert_not_called()
        text = error.call_args[0][0]
        self.assertIn('still describe the change', text)
        self.assertIn(str(self.path(130)), text)
        self.assertIn('No space left on device', text)
        self.assertNotIn(str(self.path(129)), text)
        self.assertIn('The container keeps its previous configuration.', [c[0][0] for c in self.ok.call_args_list])

    def test_a_record_never_changed_that_cannot_be_written_is_a_clean_undo(self):
        def write(path, value):
            raise PermissionError(1, 'Operation not permitted')

        pct = FakePct(130, BEFORE)
        warn, error = self.modify(pct, changes(remove_mounts=['/data']), self.failing(), write)
        self.assertEqual(pct.values, BEFORE)
        warn.assert_called_once()
        error.assert_not_called()

    def test_a_write_that_fails_after_the_record_is_back_counts_as_put_back(self):
        def write(path, value):
            self.store(path, value)
            if self.failed:
                raise OSError(5, 'Input/output error')

        pct = FakePct(130, BEFORE)
        warn, error = self.modify(pct, changes(remove_mounts=['/data']), self.failing(130, 129), write)
        self.assertEqual(json.loads(self.path(130).read_text()), self.record)
        self.assertEqual(json.loads(self.path(129).read_text()), self.primary)
        warn.assert_called_once()
        error.assert_not_called()

    def test_a_record_that_cannot_be_read_is_not_said_to_describe_the_change(self):
        def write(path, value):
            if self.failed and path.name == '130':
                path.unlink()
                raise PermissionError(13, 'Permission denied')
            self.store(path, value)

        pct = FakePct(130, BEFORE)
        warn, error = self.modify(pct, changes(remove_mounts=['/data']), self.failing(130), write)
        text = error.call_args[0][0]
        self.assertIn('could not be put back or read', text)
        self.assertIn(str(self.path(130)), text)
        self.assertNotIn('still describe the change', text)
        warn.assert_not_called()

    def test_settings_and_records_that_cannot_be_put_back_are_both_named(self):
        def write(path, value):
            raise PermissionError(1, 'Operation not permitted')

        pct = FakePct(130, BEFORE)
        pct.fail_on = lambda option, value: option == '--mp3'
        warn, error = self.modify(pct, changes(remove_mounts=['/data']), self.failing(130, 129), write)
        texts = [c[0][0] for c in error.call_args_list]
        self.assertEqual(len(texts), 2)
        self.assertIn('mp3', texts[0])
        self.assertIn('/r/config-before.conf', texts[0])
        self.assertIn(str(self.path(130)), texts[1])
        self.assertIn(str(self.path(129)), texts[1])
        warn.assert_not_called()
        self.assertNotIn('The records of the application were put back.', [c[0][0] for c in self.ok.call_args_list])

    def test_the_records_are_put_back_before_the_container(self):
        order = []
        pct = FakePct(130, BEFORE)

        def run(*command):
            if command[:2] == ('pct', 'set') and self.failed:
                order.append('container')
            return pct(*command)

        def write(path, value):
            if self.failed:
                order.append(path.name)
            self.store(path, value)

        self.modify(run, changes(remove_mounts=['/data']), self.failing(130, 129), write)
        self.assertEqual(order[:2], ['130', '129'])
        self.assertIn('container', order)
        self.assertEqual(pct.values, BEFORE)


def stack_record(mounts, config, template_volumes=()):
    return {'schema_version': 1, 'vmid': 130, 'installation_id': MARKER, 'status': 'installed',
            'stack_member': {'primary_vmid': 129},
            'template': {'container_contract': {'volumes': [{'container_path': p} for p in template_volumes]}},
            'deployment': {'mounts': mounts, 'devices': []},
            'observed': {'config': config, 'archive_path': '/a', 'resolved_registry_digest': DIGEST, 'image': {}}}


class RecordFollowsPathsTests(unittest.TestCase):
    def register(self, saved, live):
        written = {}
        entries = {'mp': {k: v for k, v in live.items() if k.startswith('mp')}, 'dev': {}}
        live_text = ''.join(f'{k}: {v}\n' for k, v in live.items())
        with patch.object(stack_modify.instances, 'read', return_value=copy.deepcopy(saved)), \
                patch.object(stack_modify.instances, 'observe',
                             return_value={'config': live_text, 'archive_path': '/a',
                                           'resolved_registry_digest': DIGEST, 'image': {}}), \
                patch.object(stack_modify.instances, 'write', side_effect=lambda path, data: written.update(data)), \
                patch.object(stack_modify.instances, 'location', return_value=Path('/x')), \
                patch.object(stack_modify, 'entries', side_effect=lambda vmid, kind: entries[kind]), \
                patch.object(stack_modify, 'snapshot'):
            stack_modify.register(Path('/root'), 130)
        return written

    def test_a_changed_directory_and_read_only_flag_reach_the_record(self):
        with tempfile.TemporaryDirectory() as folder:
            old, new = Path(folder) / 'old', Path(folder) / 'new'
            old.mkdir()
            new.mkdir()
            saved_config = f'unprivileged: 1\nmp0: {old},mp=/media,backup=0\n'
            mount = {'type': 'host-bind', 'container_path': '/media', 'source': str(old), 'size_gb': None,
                     'backup': False, 'read_only': False, 'create_if_missing': True, 'custom': True,
                     'host_owner': {'uid': 101000}}
            written = self.register(stack_record([mount], saved_config),
                                    {'unprivileged': '1', 'mp0': f'{new},mp=/media,backup=0,ro=1'})
        recorded, = written['deployment']['mounts']
        self.assertEqual((recorded['source'], recorded['read_only']), (str(new), True))
        # What only the record knows of the path stays.
        self.assertEqual((recorded['custom'], recorded['create_if_missing'], recorded['host_owner']),
                         (True, True, {'uid': 101000}))
        # The update preflight compares the record with the mount points.
        actual = transaction.mounts(f'mp0: {new},mp=/media,backup=0,ro=1\n'.encode())['/media']
        self.assertTrue(transaction.same_directory(actual['volume'], recorded['source']))
        self.assertEqual(actual.get('ro'), '1')

    def test_after_a_changed_path_the_update_preflight_passes(self):
        from test_modify_review import installation
        saved, config = installation()
        with tempfile.TemporaryDirectory() as folder:
            old, new = Path(folder) / 'old', Path(folder) / 'new'
            old.mkdir()
            new.mkdir()
            saved['deployment']['mounts'] = [{'type': 'host-bind', 'container_path': '/media', 'source': str(old),
                                              'size_gb': None, 'backup': False, 'read_only': False}]
            config += f'mp0: {old},mp=/media,backup=0\n'.encode()
            saved['observed'].update(config=config.decode(), config_sha256=transaction.sha(config))
            live = config.replace(f'{old},mp=/media,backup=0'.encode(), f'{new},mp=/media,backup=0,ro=1'.encode())
            observed = dict(saved['observed'], config=live.decode(), config_sha256=transaction.sha(live))
            with patch.object(stack_modify.instances, 'read', return_value=copy.deepcopy(saved)), \
                    patch.object(stack_modify.instances, 'observe', return_value=observed), \
                    patch.object(stack_modify.instances, 'write',
                                 side_effect=lambda path, data: saved.update(copy.deepcopy(data))), \
                    patch.object(stack_modify.instances, 'location', return_value=Path('/x')), \
                    patch.object(stack_modify, 'entries', side_effect=lambda vmid, kind: {
                        'mp': {'mp0': f'{new},mp=/media,backup=0,ro=1'}, 'dev': {}}[kind]), \
                    patch.object(stack_modify, 'snapshot'):
                stack_modify.register(Path('/root'), saved['vmid'])
            with patch.object(transaction, 'external_changes', return_value={}):
                transaction.preflight(saved, copy.deepcopy(saved), live, coordinated=True)

    def test_a_record_left_behind_by_an_earlier_modify_is_brought_up_to_date(self):
        with tempfile.TemporaryDirectory() as folder:
            old, new = Path(folder) / 'old', Path(folder) / 'new'
            new.mkdir()
            live = f'{new},mp=/media,backup=0'
            mount = {'type': 'host-bind', 'container_path': '/media', 'source': str(old), 'size_gb': None,
                     'backup': False, 'read_only': False}
            written = self.register(stack_record([mount], f'mp0: {live}\n'), {'mp0': live})
        self.assertEqual(written['deployment']['mounts'][0]['source'], str(new))

    def test_an_unchanged_mount_is_kept_as_recorded(self):
        mount = {'type': 'host-bind', 'container_path': '/sys/class', 'source': '/sys/class', 'size_gb': None,
                 'backup': False, 'read_only': True}
        line = '/sys/class,mp=/sys/class,backup=0,ro=1'
        written = self.register(stack_record([mount], f'mp0: {line}\n'), {'mp0': line})
        self.assertEqual(written['deployment']['mounts'], [mount])

    def test_a_new_path_is_an_extra_one_unless_the_recipe_declares_it(self):
        with tempfile.TemporaryDirectory() as folder:
            live = {'mp0': f'{folder},mp=/extra,backup=0', 'mp1': f'{folder},mp=/config,backup=0'}
            written = self.register(stack_record([], '', template_volumes=['/config']), live)
        marks = {m['container_path']: m.get('custom', False) for m in written['deployment']['mounts']}
        self.assertEqual(marks, {'/extra': True, '/config': False})


class AdoptedPathIsExtraTests(unittest.TestCase):
    def test_a_path_added_in_proxmox_is_an_extra_one(self):
        from test_proxmox_disk_device_changes import SAVED, propose, record
        with tempfile.TemporaryDirectory() as folder:
            added = SAVED + f'mp2: {folder},mp=/extra,backup=0\n'.encode()
            proposal = propose(record(), added)
        marks = {m['container_path']: m.get('custom', False) for m in proposal['candidate']['deployment']['mounts']}
        self.assertEqual(marks, {'/data': False, '/cache': False, '/extra': True})


CONFIG = (f'description: proxmenux-instance={MARKER}\n'
          'rootfs: local-lvm:vm-131-disk-0,size=8G\n'
          'env: MODE=migrate\n')


class CompletedJobBindingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name) / 'instances'
        priv = Path(self.folder.name) / 'priv'
        priv.mkdir(mode=0o700)
        self.contract = priv / 'proxmenux-stack-129.json'
        job = {'record': {'vmid': 131, 'installation_id': MARKER,
                          'observed': {'resolved_registry_digest': DIGEST}}}
        old = compose_jobs.job_spec_from_record(job['record'], CONFIG.replace('migrate', 'old'), 300)
        self.old_check = {'type': 'completed', 'timeout_seconds': 300, 'job': old}
        self.contract.write_text(json.dumps({'schema': 1, 'stack': 'app', 'dependencies': [
            {'vmid': 130, 'label': 'db', 'healthcheck': {'type': 'running'}},
            {'vmid': 131, 'label': 'migrate', 'healthcheck': self.old_check, 'installation_id': MARKER}]}))
        self.contract.chmod(0o600)
        member = {'schema_version': 1, 'vmid': 131, 'installation_id': MARKER, 'status': 'installed',
                  'stack_member': {'primary_vmid': 129}, 'deployment': {},
                  'observed': {'resolved_registry_digest': DIGEST, 'config': CONFIG}}
        primary = {'schema_version': 1, 'vmid': 129, 'installation_id': '22222222-2222-2222-2222-222222222222',
                   'stack': {'deployment': {'services': [
                       {'vmid': 130, 'name': 'db', 'healthcheck': {'type': 'running'}},
                       {'vmid': 131, 'name': 'migrate', 'healthcheck': self.old_check}]}, 'members': []}}
        instances.write(instances.location(self.root, 131), member)
        instances.write(instances.location(self.root, 129), primary)

    def rebind(self):
        with patch.object(stack_modify.instances, 'command', return_value=CONFIG.encode()), \
                patch.object(stack_native, 'hook_contract_path', return_value=self.contract), \
                patch.object(compose_jobs, 'forget_completed') as forget, \
                patch.object(stack_modify, 'msg_info2'), patch.object(stack_modify.transaction, 'log'):
            changed = stack_modify.rebind_job(self.root, 131)
        return changed, forget

    def test_the_job_follows_the_configuration_of_its_container(self):
        changed, forget = self.rebind()
        self.assertTrue(changed)
        expected = compose_jobs.config_fingerprint(CONFIG)
        contract = json.loads(self.contract.read_text())
        job = contract['dependencies'][1]['healthcheck']['job']
        self.assertEqual(job['expected_config_fingerprint'], expected)
        self.assertEqual(contract['dependencies'][0]['healthcheck'], {'type': 'running'})
        service = instances.read(self.root, 129)['stack']['deployment']['services'][1]
        self.assertEqual(service['healthcheck'], contract['dependencies'][1]['healthcheck'])
        # The start hook accepts the contract the stack checks.
        self.assertTrue(stack_native.hook_contract_matches(
            contract['dependencies'],
            stack_native.hook_dependencies(instances.read(self.root, 129)['stack']['deployment']['services'],
                                           129, {130: None, 131: MARKER})))
        forget.assert_called_once_with(131, MARKER)

    def test_a_binding_that_already_matches_is_left_alone(self):
        self.rebind()
        before = self.contract.read_text()
        changed, forget = self.rebind()
        self.assertFalse(changed)
        forget.assert_not_called()
        self.assertEqual(self.contract.read_text(), before)

    def test_the_contract_is_put_back_when_the_record_cannot_be_written(self):
        before = self.contract.read_text()
        with patch.object(stack_modify.instances, 'write', side_effect=OSError('read-only')), \
                self.assertRaises(OSError):
            self.rebind()
        self.assertEqual(json.loads(self.contract.read_text()), json.loads(before))

    def test_a_stack_operation_rebinds_a_member_left_stale_by_an_earlier_change(self):
        record = instances.read(self.root, 131)
        with patch.object(stack_modify.instances, 'read', return_value=record), \
                patch.object(stack_modify.instances, 'command', return_value=CONFIG.encode()), \
                patch.object(stack_modify.instances, 'same_config_except_notes', return_value=True), \
                patch.object(stack_modify, 'rebind_job') as rebind:
            stack_modify.adopt(self.root, 131)
        rebind.assert_called_once_with(self.root, 131)


if __name__ == '__main__':
    unittest.main()
