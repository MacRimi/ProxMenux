"""A Proxmox lock or a half-created container left by a step killed with a
power loss does not block the recovery; a stack whose update stopped while
it was still preparing closes and keeps what was changed in Proxmox; and an
image probe whose VMID another guest took never blocks the stack."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'tests')]

import oci_instance_transaction as transaction  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_stack_native as native  # noqa: E402
import oci_stack_transaction as stack_tx  # noqa: E402

from test_update_repeated_work import Adapter  # noqa: E402

VMID = 4870
STAGE = 4871
IDENTITY = '7c1f0a52-3b8e-4d6a-9f21-5e0b7d4c8a13'
CONFIG = ('arch: amd64\ndescription: <!-- proxmenux-instance=' + IDENTITY + ' -->\n'
          'hostname: whoogle\nmemory: 512\nnet0: name=eth0,bridge=vmbr0\n')


def write_proc(root, pid, *argv):
    folder = root / str(pid)
    folder.mkdir()
    (folder / 'cmdline').write_bytes(b'\0'.join(arg.encode() for arg in argv) + b'\0')


class LockHolderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.proc = Path(temp.name)
        patcher = mock.patch.object(transaction, 'PROC', self.proc)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_nothing_at_work_on_the_guest_holds_its_lock(self):
        write_proc(self.proc, 10, '/usr/bin/perl', '-T', '/usr/sbin/pct', 'start', '4999')
        write_proc(self.proc, 11, 'task UPID:pve:0000ABCD:00000001:00000002:vzstart:4999:root@pam:')
        # The shell of the node, where the menu may run, names no guest.
        write_proc(self.proc, 12, 'task UPID:pve:0000ABCE:00000001:00000002:termproxy::root@pam:')
        self.assertFalse(transaction.lock_holder_alive(VMID))

    def test_a_task_a_pct_command_or_any_backup_holds_it(self):
        cases = (('task UPID:pve:0000ABCD:00000001:00000002:vzdump:%s:root@pam:' % VMID,),
                 ('task UPID:pve:0000ABCD:00000001:00000002:vzdump::root@pam:',),
                 ('/usr/bin/perl', '-T', '/usr/sbin/pct', 'mount', str(VMID)),
                 ('/usr/bin/perl', '-T', '/usr/bin/vzdump', '--all'))
        for pid, argv in enumerate(cases, 20):
            with self.subTest(argv=argv):
                for entry in self.proc.iterdir():
                    (entry / 'cmdline').unlink()
                    entry.rmdir()
                write_proc(self.proc, pid, *argv)
                self.assertTrue(transaction.lock_holder_alive(VMID))

    def test_without_the_list_of_processes_the_lock_is_kept(self):
        with mock.patch.object(transaction, 'PROC', self.proc / 'missing'):
            self.assertTrue(transaction.lock_holder_alive(VMID))


class Guest:
    """A fake `run` over the configurations of a few guests."""

    def __init__(self, configs):
        self.configs = dict(configs)
        self.calls = []

    def __call__(self, *args):
        args = tuple(str(arg) for arg in args)
        self.calls.append(args)
        if args[:2] == ('pct', 'config'):
            return self.configs[int(args[2])].encode()
        if args[:2] in (('pct', 'unlock'), ('pct', 'unmount')):
            vmid = int(args[2])
            self.configs[vmid] = ''.join(line for line in self.configs[vmid].splitlines(keepends=True)
                                         if not line.startswith('lock: '))
            return b''
        if args[:2] == ('pct', 'destroy'):
            if 'lock: ' in self.configs[int(args[2])]:
                raise RuntimeError('pct failed with exit code 25: CT is locked')
            del self.configs[int(args[2])]
            return b''
        if args[:2] == ('pct', 'status'):
            return b'status: stopped\n'
        if args[:2] == ('pvesh', 'get'):
            return json.dumps([{'vmid': vmid, 'type': 'lxc', 'node': 'pve'} for vmid in self.configs]).encode()
        return b''


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.guest = Guest({VMID: CONFIG + 'lock: backup\n'})
        for name, value in (('run', self.guest), ('log', lambda *_: None),
                            ('lock_holder_alive', lambda vmid: False)):
            patcher = mock.patch.object(transaction, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_lock_of_a_killed_backup_is_released(self):
        self.assertIsNone(transaction.release_stale_lock(VMID, {'backing-up'}, IDENTITY))
        self.assertIn(('pct', 'unlock', str(VMID)), self.guest.calls)
        self.assertEqual(self.guest.configs[VMID], CONFIG)

    def test_a_lock_still_held_or_not_left_by_that_step_or_on_another_guest_stays(self):
        for steps, identity, alive in (({'backing-up'}, IDENTITY, True), ({'parking-data'}, IDENTITY, False),
                                       ({'backing-up'}, 'another-installation', False)):
            with self.subTest(steps=steps, identity=identity, alive=alive), \
                    mock.patch.object(transaction, 'lock_holder_alive', lambda vmid: alive):
                self.assertEqual(transaction.release_stale_lock(VMID, steps, identity), 'backup')
                self.assertNotIn(('pct', 'unlock', str(VMID)), self.guest.calls)

    def test_the_moves_after_a_restore_leave_a_lock_that_is_released(self):
        self.guest.configs[VMID] = CONFIG + 'lock: disk\n'
        self.assertIsNone(transaction.release_stale_lock(VMID, {'restoring-backup'}, IDENTITY))
        self.assertEqual(self.guest.configs[VMID], CONFIG)

    def test_a_mount_left_behind_is_unmounted(self):
        self.guest.configs[VMID] = CONFIG + 'lock: mounted\n'
        with mock.patch.object(transaction.oci_mount_lock, 'unmount', return_value=True) as unmount:
            self.assertIsNone(transaction.release_stale_lock(VMID, {'checking-recovery'}, IDENTITY))
        unmount.assert_called_once_with(VMID, self.guest)

    def test_the_settings_that_differ_name_the_lock(self):
        changed = CONFIG.replace('memory: 512', 'memory: 1024') + 'lock: backup\n'
        self.assertEqual(transaction.config_differences(CONFIG, changed.encode()), ['lock (backup)', 'memory'])

    def test_a_failed_command_names_the_lock_proxmox_reports(self):
        failed = subprocess.CompletedProcess([], 25, b'', b'CT is locked (disk)\n')
        with mock.patch.object(transaction.native_reads, 'read', return_value=None), \
                mock.patch.object(transaction.subprocess, 'run', return_value=failed):
            with self.assertRaisesRegex(RuntimeError, r'exit code 25: CT is locked \(disk\)'):
                REAL_RUN('pct', 'set', str(VMID), '--memory', '1024')


REAL_RUN = transaction.run


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'registry'
        self.journal = Path(temp.name) / 'transaction.json'
        record = {'schema_version': 1, 'vmid': VMID, 'installation_id': IDENTITY, 'status': 'installed',
                  'deployment': {'rootfs': {'storage': 'local-lvm'}}, 'observed': {'config': CONFIG}}
        self.record = record
        pending = dict(record, status='updating', pending_transaction=str(self.journal), transaction_id='tx')
        instances.write(instances.location(self.root, VMID), pending)
        self.guest = Guest({VMID: CONFIG + 'lock: backup\n'})
        real_exists = Path.exists
        guest = self.guest

        def exists(path):
            text = str(path)
            if text.startswith('/etc/pve/lxc/'):
                return int(Path(text).stem) in guest.configs
            return real_exists(path)

        patches = [mock.patch.object(transaction, 'run', self.guest), mock.patch.object(Path, 'exists', exists),
                   mock.patch.object(transaction, 'lock_holder_alive', lambda vmid: False),
                   mock.patch.object(transaction.socket, 'gethostname', return_value='pve'),
                   mock.patch.object(transaction.host_mounts, 'verify_sources'),
                   mock.patch.object(transaction.gpu_devices, 'verify'),
                   mock.patch.object(transaction, 'release_local_recovery'),
                   mock.patch.object(transaction, 'report_replication')]
        for name in ('log', 'msg_info', 'msg_ok', 'msg_warn', 'msg_info2'):
            patches.append(mock.patch.object(transaction, name))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_state(self, phase, **values):
        state = {'id': 'tx', 'vmid': VMID, 'phase': phase, 'record': self.record, 'before_config': CONFIG,
                 'was_running': False, 'candidate_contract': self.record}
        state.update(values)
        instances.write(self.journal, state)

    def test_a_backup_killed_by_a_power_loss_closes_as_untouched(self):
        self.write_state('backing-up')
        transaction.recover(self.root, self.journal)
        self.assertEqual(json.loads(self.journal.read_text())['phase'], 'rolled-back')
        self.assertEqual(self.guest.configs[VMID], CONFIG)
        self.assertEqual(instances.read(self.root, VMID)['status'], 'installed')

    def test_a_lock_still_held_is_named(self):
        self.write_state('backing-up')
        with mock.patch.object(transaction, 'lock_holder_alive', lambda vmid: True):
            with self.assertRaisesRegex(ValueError, r'lock \(backup\)'):
                transaction.recover(self.root, self.journal)
        self.assertIn('lock: backup', self.guest.configs[VMID])

    def candidate_recovery(self, phase, left='lock: create\n'):
        backup = self.journal.parent / 'vzdump-lxc-4870.tar.zst'
        backup.write_bytes(b'backup')
        self.guest.configs[VMID] = left
        self.write_state(phase, backup=str(backup), backup_sha256=transaction.filehash(backup))
        restored = []

        def restore(*args):
            restored.append(args)
            self.guest.configs[VMID] = CONFIG
            return b''
        original = self.guest.__call__

        def run(*args):
            if tuple(str(arg) for arg in args[:2]) == ('pct', 'restore'):
                return restore(*args)
            return original(*args)
        with mock.patch.object(transaction, 'run', run), \
                mock.patch.object(transaction, 'verify_recovery_archive'), \
                mock.patch.object(transaction, 'complete_recovery') as complete:
            transaction.recover(self.root, self.journal)
        return restored, complete

    def test_the_candidate_a_killed_creation_left_is_removed_and_the_backup_restored(self):
        restored, complete = self.candidate_recovery('installing-candidate')
        self.assertIn(('pct', 'destroy', str(VMID)), self.guest.calls)
        self.assertEqual(len(restored), 1)
        complete.assert_called_once()

    def test_a_removal_of_the_original_killed_midway_is_completed_and_the_backup_restored(self):
        restored, complete = self.candidate_recovery('replacing-root', 'lock: destroyed\n')
        self.assertIn(('pct', 'destroy', str(VMID)), self.guest.calls)
        self.assertEqual(len(restored), 1)
        complete.assert_called_once()

    def test_a_removal_or_creation_is_not_completed_outside_the_steps_that_do_it(self):
        backup = self.journal.parent / 'vzdump-lxc-4870.tar.zst'
        backup.write_bytes(b'backup')
        for phase, left in (('parking-data', 'lock: destroyed\n'), ('replacing-root', 'lock: create\n')):
            with self.subTest(phase=phase, left=left):
                self.guest.configs[VMID] = left
                self.write_state(phase, backup=str(backup), backup_sha256=transaction.filehash(backup))
                with self.assertRaisesRegex(ValueError, 'VMID was reused'):
                    transaction.recover(self.root, self.journal)
                self.assertIn(VMID, self.guest.configs)
                self.assertNotIn(('pct', 'destroy', str(VMID)), self.guest.calls)

    def test_a_container_ha_manages_is_not_restored_under_the_ha_manager(self):
        backup = self.journal.parent / 'vzdump-lxc-4870.tar.zst'
        backup.write_bytes(b'backup')
        self.guest.configs[VMID] = CONFIG + 'memory: 1024\n'
        self.write_state('replacing-root', backup=str(backup), backup_sha256=transaction.filehash(backup))
        guest = self.guest

        def run(*args):
            if tuple(str(arg) for arg in args[:3]) == ('pvesh', 'get', '/cluster/ha/resources'):
                guest.calls.append(tuple(str(arg) for arg in args))
                return json.dumps([{'sid': f'ct:{VMID}', 'state': 'started'}]).encode()
            return guest(*args)
        with mock.patch.object(transaction, 'run', run), \
                mock.patch.object(transaction, 'verify_recovery_archive'), \
                self.assertRaisesRegex(ValueError, f'ha-manager remove ct:{VMID}'):
            transaction.recover(self.root, self.journal)
        self.assertFalse([call for call in self.guest.calls
                          if call[:2] in (('pct', 'stop'), ('pct', 'shutdown'), ('pct', 'restore'), ('pct', 'destroy'))])
        self.assertEqual(json.loads(self.journal.read_text())['phase'], 'replacing-root')
        self.assertIn('memory: 1024', self.guest.configs[VMID])

    def test_a_creation_is_not_removed_outside_the_steps_that_create_it(self):
        backup = self.journal.parent / 'vzdump-lxc-4870.tar.zst'
        backup.write_bytes(b'backup')
        self.guest.configs[VMID] = 'lock: create\n'
        self.write_state('parking-data', backup=str(backup), backup_sha256=transaction.filehash(backup))
        with self.assertRaisesRegex(ValueError, 'VMID was reused'):
            transaction.recover(self.root, self.journal)
        self.assertIn(VMID, self.guest.configs)
        self.assertNotIn(('pct', 'destroy', str(VMID)), self.guest.calls)


class Members(Adapter):
    """A stack adapter whose members were changed in Proxmox while it prepared."""

    def validate(self, plan):
        raise ValueError('A member configuration changed during the preparation (CT 9601: memory)')

    def check_untouched(self, plan):
        self.events.append(('identified', None))


class PreparingStackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'transaction.json'
        self.plan = {'operation': 'update', 'primary_vmid': 9600,
                     'members': [{'vmid': 9600}, {'vmid': 9601}],
                     'start_order': [9601, 9600], 'stop_order': [9600, 9601]}

    def test_a_stack_still_preparing_closes_without_comparing_its_members(self):
        state = {'schema_version': 1, 'id': 'x', 'phase': 'preparing', 'plan': self.plan,
                 'running': {'9600': True, '9601': True}, 'prepared': {}, 'backups': {},
                 'stop_intent': False, 'replacement_intent': False}
        adapter = Members()
        stack_tx.recover_state(self.path, state, adapter)
        self.assertEqual(state['phase'], 'rolled-back')
        self.assertEqual(adapter.events, [('identified', None), ('finalize', 'rolled-back')])

    def test_a_change_during_the_download_does_not_leave_it_pending(self):
        class Changed(Members):
            calls = 0

            def validate(self, plan):
                Changed.calls += 1
                if Changed.calls > 1:
                    super().validate(plan)
        with mock.patch.object(stack_tx.member_tx, 'report_error'):
            with self.assertRaisesRegex(ValueError, 'changed during the preparation'):
                stack_tx.execute(self.path, Changed(), self.plan)
        self.assertEqual(json.loads(self.path.read_text())['phase'], 'rolled-back')

    def test_the_summary_of_a_stop_while_preparing(self):
        self.path.write_text(json.dumps({'phase': 'preparing', 'stop_intent': False}))
        with mock.patch.dict(native._current, journal=self.path, primary=9600), \
                mock.patch.object(native.instances, 'read', return_value={}), \
                mock.patch.object(native, 'msg_warn') as warn:
            native.failure_summary(False)
        self.assertEqual(warn.call_args_list[0].args[0], 'No container of the stack was modified.')

    def test_the_summary_of_a_recovery_that_closed_a_stop_while_preparing(self):
        self.path.write_text(json.dumps({'phase': 'rolled-back', 'stop_intent': False}))
        with mock.patch.dict(native._current, journal=self.path, primary=9600), \
                mock.patch.object(native.instances, 'read', return_value={'pending_stack_transaction': str(self.path)}), \
                mock.patch.object(native, 'msg_warn') as warn:
            native.failure_summary(True)
        self.assertEqual(warn.call_args_list[0].args[0], 'No container of the stack was modified.')


MEMBER_ID = '11111111-2222-3333-4444-555555555555'
PRIMARY_ID = '66666666-7777-4888-8999-aaaaaaaaaaaa'


class NativeStackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'registry'
        self.journal = Path(temp.name) / 'stack' / 'transaction.json'
        self.journal.parent.mkdir()
        member = {'schema_version': 1, 'vmid': 9601, 'installation_id': MEMBER_ID,
                  'observed': {'config': ''}, 'deployment': {}}
        primary = {'schema_version': 1, 'vmid': 9600, 'installation_id': PRIMARY_ID,
                   'observed': {'config': ''}, 'deployment': {},
                   'stack': {'deployment': {'services': [{'vmid': 9600}, {'vmid': 9601}]}}}
        for record in (primary, member):
            instances.write(instances.location(self.root, record['vmid']),
                            dict(record, pending_stack_transaction=str(self.journal)))
        plan = {'primary_vmid': 9600, 'members': [primary, member], 'start_order': [9601, 9600]}
        self.adapter = native.NativeAdapter(self.root, self.journal, plan)
        for name in ('release_stages', 'prune_backups'):
            patcher = mock.patch.object(self.adapter, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (mock.patch.object(native.member_tx, 'release_local_recovery'),
                        mock.patch.object(native.image_cache, 'prune', return_value=[]),
                        mock.patch.object(native.member_tx, 'log')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_close_that_stopped_nothing_adopts_the_changes_made_meanwhile(self):
        with mock.patch.object(self.adapter, 'validate') as validate, \
                mock.patch.object(native.modify, 'adopt') as adopt:
            self.adapter.finalize({'phase': 'rolled-back', 'stop_intent': False})
        validate.assert_called_once_with(self.adapter.plan, compare=False)
        self.assertEqual([call.args[1] for call in adopt.call_args_list], [9601, 9600])
        for vmid in (9600, 9601):
            self.assertNotIn('pending_stack_transaction', instances.read(self.root, vmid))

    def test_a_close_that_stopped_the_stack_still_compares_and_adopts_nothing(self):
        with mock.patch.object(self.adapter, 'validate') as validate, \
                mock.patch.object(native.modify, 'adopt') as adopt:
            self.adapter.finalize({'phase': 'rolled-back', 'stop_intent': True})
        validate.assert_called_once_with(self.adapter.plan, compare=True)
        adopt.assert_not_called()

    def finalize_with_probe(self, config):
        probes = self.journal.parent / 'image-probes'
        probes.mkdir()
        descriptor = probes / '4990.json'
        descriptor.write_text(json.dumps({'vmid': 4990, 'marker': 'proxmenux-image-probe=abc'}))
        guest = Guest({4990: config})
        real_exists = Path.exists
        with mock.patch.object(self.adapter, 'validate'), mock.patch.object(native.modify, 'adopt'), \
                mock.patch.object(native.member_tx, 'run', guest), \
                mock.patch.object(native.instances, 'command', guest), \
                mock.patch.object(native.member_tx, 'lock_holder_alive', lambda vmid: False), \
                mock.patch.object(native.oci_mount_lock, 'RETRY_SECONDS', 0), \
                mock.patch.object(native, 'msg_warn') as warn, \
                mock.patch.object(native.Path, 'exists',
                                  lambda path: 4990 in guest.configs if str(path).startswith('/etc/pve/lxc/')
                                  else real_exists(path)):
            self.adapter.finalize({'phase': 'committed', 'stop_intent': True})
        self.assertFalse(descriptor.exists())
        return guest, warn

    def test_a_probe_whose_vmid_another_guest_took_is_left_alone(self):
        guest, warn = self.finalize_with_probe('description: my own container\nhostname: web\n')
        self.assertIn(4990, guest.configs)
        self.assertNotIn(('pct', 'destroy', '4990'), guest.calls)
        self.assertTrue(warn.call_args.args[0].endswith('CT 4990'))

    def test_a_probe_left_locked_mounted_by_a_power_loss_is_removed(self):
        guest, warn = self.finalize_with_probe(
            'description: proxmenux-image-probe=abc\nhostname: oci-image-probe\nlock: mounted\n')
        self.assertNotIn(4990, guest.configs)
        self.assertIn(('pct', 'unmount', '4990'), guest.calls)
        warn.assert_not_called()

    def test_a_probe_whose_creation_was_killed_is_removed(self):
        guest, warn = self.finalize_with_probe('lock: create\n')
        self.assertNotIn(4990, guest.configs)
        warn.assert_not_called()

    def test_the_lock_of_a_member_backup_killed_by_a_power_loss_is_released(self):
        guest = Guest({9600: 'description: proxmenux-instance=%s\n' % PRIMARY_ID,
                       9601: 'description: proxmenux-instance=%s\nlock: backup\n' % MEMBER_ID})
        real_exists = Path.exists
        with mock.patch.object(native.member_tx, 'run', guest), \
                mock.patch.object(native.member_tx, 'lock_holder_alive', lambda vmid: False), \
                mock.patch.object(native.Path, 'exists',
                                  lambda path: int(Path(str(path)).stem) in guest.configs
                                  if str(path).startswith('/etc/pve/lxc/') else real_exists(path)):
            self.adapter.release_stale_locks({'id': 'x', 'phase': 'backing-up', 'replacement_intent': False})
        self.assertEqual(guest.configs[9601], 'description: proxmenux-instance=%s\n' % MEMBER_ID)

    def test_a_member_whose_new_container_was_being_created_is_cleared(self):
        guest = Guest({9600: 'description: proxmenux-instance=%s\n' % PRIMARY_ID, 9601: 'lock: create\n'})
        real_exists = Path.exists
        child = {'phase': 'backup-ready', 'interrupted_phases': ['installing-candidate']}
        with mock.patch.object(native.member_tx, 'run', guest), \
                mock.patch.object(native.member_tx, 'lock_holder_alive', lambda vmid: False), \
                mock.patch.object(self.adapter, 'member_journal',
                                  lambda vmid, identity: (Path('j'), child) if vmid == 9601 else (None, None)), \
                mock.patch.object(native.Path, 'exists',
                                  lambda path: int(Path(str(path)).stem) in guest.configs
                                  if str(path).startswith('/etc/pve/lxc/') else real_exists(path)):
            self.adapter.release_stale_locks({'id': 'x', 'phase': 'recovering', 'replacement_intent': True})
        self.assertNotIn(9601, guest.configs)
        self.assertIn(9600, guest.configs)

    def test_a_member_whose_old_container_was_being_removed_is_cleared(self):
        guest = Guest({9600: 'description: proxmenux-instance=%s\n' % PRIMARY_ID, 9601: 'lock: destroyed\n'})
        real_exists = Path.exists
        child = {'phase': 'replacing-root'}
        with mock.patch.object(native.member_tx, 'run', guest), \
                mock.patch.object(native.member_tx, 'lock_holder_alive', lambda vmid: False), \
                mock.patch.object(self.adapter, 'member_journal',
                                  lambda vmid, identity: (Path('j'), child) if vmid == 9601 else (None, None)), \
                mock.patch.object(native.Path, 'exists',
                                  lambda path: int(Path(str(path)).stem) in guest.configs
                                  if str(path).startswith('/etc/pve/lxc/') else real_exists(path)):
            self.adapter.release_stale_locks({'id': 'x', 'phase': 'recovering', 'replacement_intent': True})
        self.assertNotIn(9601, guest.configs)
        self.assertIn(9600, guest.configs)


if __name__ == '__main__':
    unittest.main()
