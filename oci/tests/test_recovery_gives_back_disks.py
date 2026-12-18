"""A recovery never leaves the container split from its disks.

Before the container is changed, what can refuse the restore is checked.
When `pct restore` still fails without writing the container, the disks,
detached disks and host mounts the recovery moved aside go back to it with
their keys and options, and the recovery can run again.
"""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))
import oci_instances as instances  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import test_modify_review_transaction as harness  # noqa: E402

BIND = 'mp5: /srv/opencloud-users,mp=/mnt/opencloud-users'


class RecoveryGivesBackDisksTests(unittest.TestCase):
    setUp = harness.UpdateRetainedDiskTests.setUp
    apply = harness.UpdateRetainedDiskTests.apply
    journal = harness.UpdateRetainedDiskTests.journal
    with_spread_volumes = harness.UpdateRetainedDiskTests.with_spread_volumes
    SPREAD = harness.UpdateRetainedDiskTests.SPREAD

    def failed_update(self):
        """An update that failed once the candidate had its disks back, with a
        host directory mounted and data written on its volumes."""
        self.with_spread_volumes()
        config = self.configs[115] + b'unused0: local-zfs:subvol-115-disk-1\nunused2: local-zfs:subvol-115-disk-2\n'
        self.configs[115] = config
        self.saved['observed'].update(config=config.decode(), config_sha256=transaction.sha(config))
        instances.write(instances.location(self.root, 115), self.saved)
        pve = transaction.run.side_effect

        def run(*args):
            if args[:2] == ('pct', 'set') and args[3] == '--delete':
                # Proxmox drops a host mount from the configuration.
                self.commands.append(args)
                vmid = int(args[2])
                self.configs[vmid] = b''.join(line for line in self.configs[vmid].splitlines(keepends=True)
                                              if not line.startswith((args[4] + ': ').encode()))
                return b''
            return pve(*args)

        transaction.run.side_effect = run
        with patch.object(transaction.gpu_devices, 'validate_runtime', side_effect=RuntimeError('invalid runtime')):
            with self.assertRaisesRegex(RuntimeError, 'invalid runtime'):
                self.apply()
        journal = self.journal()
        state = json.loads(journal.read_text())
        state['candidate_contract']['deployment']['mounts'].append(
            {'type': 'host-bind', 'source': '/srv/opencloud-users', 'container_path': '/mnt/opencloud-users'})
        instances.write(journal, state)
        self.configs[115] += (BIND + '\n').encode()
        candidate = transaction.mounts(self.configs[115])
        self.data[candidate['/data']['volume']] = 'live data'
        self.candidate = self.configs[115]
        self.phase = state['phase']
        self.commands.clear()
        return journal

    def refuse_restore(self, error='pct failed with exit code 255'):
        pve = transaction.run.side_effect

        def run(*args):
            if args[:2] == ('pct', 'restore') and self.refusals:
                self.refusals -= 1
                self.commands.append(args)
                raise RuntimeError(error)
            return pve(*args)

        self.refusals = 1
        transaction.run.side_effect = run

    def assert_candidate_whole(self):
        now, then = transaction.parse_config(self.configs[115]), transaction.parse_config(self.candidate)
        self.assertEqual(sorted(now), sorted(then))
        for key, value in then.items():
            if key.startswith('mp') and not value.startswith('/'):
                self.assertEqual(now[key].split(',', 1)[1], value.split(',', 1)[1], key)
            else:
                self.assertEqual(now[key], value, key)
        self.assertEqual(self.data[transaction.mounts(self.configs[115])['/data']['volume']], 'live data')
        self.assertEqual(self.data[transaction.mounts(self.configs[115])['/scratch']['volume']], 'scratch data')
        holder = self.configs[900]
        self.assertEqual(transaction.mounts(holder), {})
        self.assertEqual(transaction.unused_volumes(holder), {})
        self.assertFalse([volume for volume in self.destroyed if self.data.get(volume)])

    def assert_still_recoverable(self, journal, phase='restoring-backup'):
        state = json.loads(journal.read_text())
        self.assertEqual(state['phase'], phase)
        self.assertNotIn('recovery_moves', state)
        record = instances.read(self.root, 115)
        self.assertEqual(record['status'], 'updating')
        self.assertEqual(record['pending_transaction'], str(journal))
        self.assertTrue(self.backup.is_file())

    def recover_completely(self, journal):
        # The disks of the failed attempt, and those of a restore that is
        # repeated, are removed once the backup is back.
        for volume in [volume for volume, content in self.data.items() if content in ('live data', 'backed up data')]:
            del self.data[volume]
        transaction.recover(self.root, journal)
        self.assertEqual(json.loads(journal.read_text())['phase'], 'rolled-back')
        self.assertEqual(instances.read(self.root, 115)['status'], 'installed')
        self.assertNotIn(900, self.configs)
        restored = transaction.mounts(self.configs[115])
        self.assertEqual(self.data[restored['/data']['volume']], 'backed up data')
        self.assertEqual(self.data[restored['/scratch']['volume']], 'scratch data')

    def test_a_refused_restore_gives_the_container_back_its_disks_and_mounts(self):
        journal = self.failed_update()
        self.refuse_restore()
        self.status = b'status: stopped'
        with patch.object(transaction, 'msg_warn') as warning:
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal)
        said = [call.args[0] for call in warning.call_args_list]
        self.assertIn('got back its disks', said[0])
        # The recovery stopped it; the user is told it stays stopped.
        self.assertIn('The container is stopped', said[1])
        # The disks went aside first; the restore was then tried and refused.
        actions = [args[:2] for args in self.commands if args[:2] != ('pct', 'config')]
        self.assertLess(actions.index(('pct', 'move-volume')), actions.index(('pct', 'restore')))
        self.recover_completely(journal)

    def test_the_automatic_recovery_of_a_failed_update_gives_them_back_too(self):
        journal = self.failed_update()
        self.refuse_restore()
        with patch.object(transaction, 'msg_warn'):
            self.assertFalse(transaction.recover_failed_update(self.root, journal))
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal)
        self.refuse_restore()
        with patch.object(transaction, 'msg_warn'):
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        self.assert_candidate_whole()
        self.recover_completely(journal)

    def assert_nothing_moved(self, journal, before):
        self.assertEqual(self.configs[115], self.candidate)
        self.assertEqual(self.configs, before)
        self.assertFalse([args for args in self.commands
                          if args[:2] in (('pct', 'set'), ('pct', 'move-volume'), ('pct', 'restore'))])
        transaction.stop.assert_not_called()
        self.assertEqual(json.loads(journal.read_text())['phase'], self.phase)

    def test_a_storage_that_is_offline_stops_the_recovery_before_anything_moves(self):
        journal = self.failed_update()
        self.pvesm += b'tank zfspool inactive 0 0 0 0.00%\n'
        before = copy.deepcopy(self.configs)
        transaction.stop.reset_mock()
        with self.assertRaisesRegex(ValueError, 'not available on this node.*tank'):
            transaction.recover(self.root, journal)
        self.assert_nothing_moved(journal, before)
        self.pvesm = self.pvesm.replace(b'tank zfspool inactive', b'tank zfspool active 10000000 0 10000000')
        self.recover_completely(journal)

    def test_a_storage_without_room_for_the_restore_stops_the_recovery_before_anything_moves(self):
        journal = self.failed_update()
        # A thick LVM takes the full size of each restored disk.
        self.pvesm += b'tank lvm active 10000000 9000000 1000000 90.00%\n'
        before = copy.deepcopy(self.configs)
        transaction.stop.reset_mock()
        with self.assertRaisesRegex(ValueError, 'restore the backup; nothing was changed: tank. Needed: 2.0 GB'):
            transaction.recover(self.root, journal)
        self.assert_nothing_moved(journal, before)

    def test_the_room_counts_the_data_in_use_on_the_container_now(self):
        journal = self.failed_update()
        data = transaction.mounts(self.configs[115])['/data']
        self.df += f"{data['key']} {data['volume']} 2.0G 1.5G 0.5G 75.0 /data\n".encode()
        self.pvesm += b'tank zfspool active 10000000 9000000 1000000 90.00%\n'
        before = copy.deepcopy(self.configs)
        transaction.stop.reset_mock()
        with self.assertRaisesRegex(ValueError, 'no room on this storage.*tank. Needed: 1.5 GB'):
            transaction.recover(self.root, journal)
        self.assert_nothing_moved(journal, before)

    def test_a_protected_container_stops_the_recovery_before_anything_moves(self):
        journal = self.failed_update()
        self.configs[115] += b'protection: 1\n'
        self.candidate = self.configs[115]
        before = copy.deepcopy(self.configs)
        transaction.stop.reset_mock()
        with self.assertRaisesRegex(ValueError, 'protected in Proxmox'):
            transaction.recover(self.root, journal)
        self.assert_nothing_moved(journal, before)

    def test_a_failure_while_moving_the_disks_aside_gives_back_those_already_moved(self):
        journal = self.failed_update()
        moves = []
        self.interrupt = lambda args: args[:3] == ('pct', 'move-volume', '115') and len(moves.append(args) or moves) == 3
        with patch.object(transaction, 'msg_warn'):
            with self.assertRaisesRegex(RuntimeError, 'interrupted after'):
                transaction.recover(self.root, journal)
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal, phase='recovering')
        self.assertFalse([args for args in self.commands if args[:2] == ('pct', 'restore')])
        self.recover_completely(journal)

    def test_a_recovery_killed_after_moving_the_disks_aside_gives_back_all_of_them_later(self):
        journal = self.failed_update()
        pve = transaction.run.side_effect

        def killed(*args):
            if args[:2] == ('pct', 'restore'):
                raise SystemExit('killed')
            return pve(*args)

        transaction.run.side_effect = killed
        with self.assertRaises(SystemExit):
            transaction.recover(self.root, journal)
        moved = json.loads(journal.read_text())['recovery_moves']
        self.assertEqual({move['kind'] for move in moved['moves']}, {'unused', 'bind', 'volume'})
        self.assertNotIn('/data', transaction.mounts(self.configs[115]))
        transaction.run.side_effect = pve
        self.refuse_restore()
        with patch.object(transaction, 'msg_warn'):
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal)
        self.recover_completely(journal)

    def test_an_interrupted_give_back_is_finished_by_the_next_recovery(self):
        journal = self.failed_update()
        self.refuse_restore()
        self.interrupt = lambda args: args[:3] == ('pct', 'move-volume', '900') and args[3].startswith('mp')
        with patch.object(transaction, 'msg_warn') as warning:
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        self.assertIn('CT 900', warning.call_args.args[0])
        self.assertTrue(json.loads(journal.read_text())['recovery_moves']['giving_back'])
        # A predictable refusal on the next run still finishes giving them back.
        self.pvesm += b'tank zfspool disabled 0 0 0 0.00%\n'
        with patch.object(transaction, 'msg_warn'):
            with self.assertRaisesRegex(ValueError, 'not available on this node'):
                transaction.recover(self.root, journal)
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal)
        self.pvesm = self.pvesm.replace(b'tank zfspool disabled 0 0 0', b'tank zfspool active 10000000 0 10000000')
        self.recover_completely(journal)

    def test_a_restore_that_wrote_the_container_is_not_undone(self):
        journal = self.failed_update()
        self.interrupt = lambda args: args[:2] == ('pct', 'restore')
        with patch.object(transaction, 'msg_warn') as warning:
            with self.assertRaisesRegex(RuntimeError, 'interrupted after'):
                transaction.recover(self.root, journal)
        # The restored container stays as Proxmox wrote it; the disks of the
        # failed attempt stay in the temporary container, and the user is told.
        self.assertIn('stay in the temporary container: CT 900', warning.call_args.args[0])
        self.assertEqual(self.data[transaction.mounts(self.configs[115])['/data']['volume']], 'backed up data')
        self.assertIn('live data', [self.data.get(m['volume']) for m in transaction.mounts(self.configs[900]).values()])
        self.recover_completely(journal)

    def with_locks(self):
        """Proxmox locks: `pct unlock` frees one, and no process holds them."""
        pve = transaction.run.side_effect

        def run(*args):
            if args[:2] == ('pct', 'unlock'):
                self.commands.append(args)
                self.set_line(int(args[2]), 'lock', None)
                return b''
            return pve(*args)

        transaction.run.side_effect = run
        alive = patch.object(transaction, 'lock_holder_alive', return_value=False)
        alive.start()
        self.addCleanup(alive.stop)
        return alive

    def set_line(self, vmid, key, value, config=None):
        lines = [line for line in (config if config is not None else self.configs[vmid]).splitlines(keepends=True)
                 if not line.startswith((key + ': ').encode())]
        result = b''.join(lines) + ((key + ': ' + value + '\n').encode() if value is not None else b'')
        if config is None:
            self.configs[vmid] = result
        return result

    def test_a_refused_restore_that_leaves_its_lock_still_gives_the_disks_back(self):
        journal = self.failed_update()
        self.with_locks()
        self.refuse_restore()
        pve = transaction.run.side_effect

        def leaves_lock(*args):
            if args[:2] == ('pct', 'restore') and self.refusals:
                self.set_line(115, 'lock', 'create')
            return pve(*args)

        transaction.run.side_effect = leaves_lock
        with patch.object(transaction, 'msg_warn') as warning:
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        self.assertIn(('pct', 'unlock', '115'), self.commands)
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal)
        self.assertIn('got back its disks', warning.call_args_list[0].args[0])
        self.recover_completely(journal)

    def test_a_lock_still_held_keeps_the_disks_aside_and_says_where_they_are(self):
        journal = self.failed_update()
        alive = self.with_locks()
        alive.stop()
        held = patch.object(transaction, 'lock_holder_alive', return_value=True)
        held.start()
        self.refuse_restore()
        pve = transaction.run.side_effect

        def leaves_lock(*args):
            if args[:2] == ('pct', 'restore') and self.refusals:
                self.set_line(115, 'lock', 'create')
            return pve(*args)

        transaction.run.side_effect = leaves_lock
        with patch.object(transaction, 'msg_warn') as warning:
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        held.stop()
        self.assertIn('stay in the temporary container: CT 900', warning.call_args.args[0])
        self.assertTrue(json.loads(journal.read_text())['recovery_moves']['moves'])
        self.assertNotIn('/data', transaction.mounts(self.configs[115]))
        # Once the lock is free, the next recovery gives them back.
        alive.start()
        self.refuse_restore()
        with patch.object(transaction, 'msg_warn') as warning:
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        self.assertIn('got back its disks', warning.call_args_list[0].args[0])
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal)
        self.recover_completely(journal)

    def test_settings_changed_after_a_killed_recovery_do_not_strand_the_disks(self):
        journal = self.failed_update()
        pve = transaction.run.side_effect

        def killed(*args):
            if args[:2] == ('pct', 'restore'):
                raise SystemExit('killed')
            return pve(*args)

        transaction.run.side_effect = killed
        with self.assertRaises(SystemExit):
            transaction.recover(self.root, journal)
        transaction.run.side_effect = pve
        # The user or Proxmox changes something a restore does not decide alone.
        for key, value in (('memory', '4096'), ('tags', 'changed'), ('onboot', '1')):
            self.set_line(115, key, value)
            self.candidate = self.set_line(115, key, value, self.candidate)
        self.refuse_restore()
        with patch.object(transaction, 'msg_warn'):
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal)

    def test_a_mount_lock_left_by_measuring_the_data_is_released_by_the_next_recovery(self):
        journal = self.failed_update()
        # An update whose new image did not pass its checks: that step leaves no lock.
        state = json.loads(journal.read_text())
        state['phase'] = 'candidate-installed'
        instances.write(journal, state)
        self.with_locks()
        pve = transaction.run.side_effect

        def killed(*args):
            if args[:2] == ('pct', 'df'):
                # `pct df` mounts a stopped container and is killed meanwhile.
                self.set_line(115, 'lock', 'mounted')
                raise SystemExit('killed')
            return pve(*args)

        transaction.run.side_effect = killed
        with self.assertRaises(SystemExit):
            transaction.recover(self.root, journal)
        transaction.run.side_effect = pve
        self.assertEqual(transaction.main_settings(self.configs[115]).get('lock'), 'mounted')

        def unmount(vmid, run):
            self.set_line(int(vmid), 'lock', None)
            return True

        with patch.object(transaction.oci_mount_lock, 'unmount', side_effect=unmount) as released:
            self.recover_completely(journal)
        released.assert_called_once()

    def fast_zfs(self, storage='tank'):
        data = {'config': f'mp0: {storage}:subvol-115-disk-5,mp=/data\n',
                'volumes': [{'key': 'rootfs', 'storage': 'local-zfs'}, {'key': 'mp0', 'storage': storage}]}
        args = ['--rootfs', 'local-zfs:subvol-115-oci-restored-rootfs,size=8G',
                '--mp0', f'{storage}:subvol-115-oci-restored-mp0,mp=/data,backup=1']
        patches = [patch.object(transaction.zfs_recovery, 'is_fast', return_value=True),
                   patch.object(transaction.zfs_recovery, 'verify', return_value=data),
                   patch.object(transaction.zfs_recovery, 'restore', return_value=(self.backup, args))]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return transaction.zfs_recovery.restore

    def test_a_fast_zfs_recovery_checks_the_storages_before_cloning_or_moving_anything(self):
        journal = self.failed_update()
        clones = self.fast_zfs()
        self.pvesm += b'tank zfspool inactive 0 0 0 0.00%\n'
        before = copy.deepcopy(self.configs)
        transaction.stop.reset_mock()
        with self.assertRaisesRegex(ValueError, 'not available on this node.*tank'):
            transaction.recover(self.root, journal)
        clones.assert_not_called()
        self.assert_nothing_moved(journal, before)

    def test_a_refused_fast_zfs_restore_gives_the_disks_back_too(self):
        journal = self.failed_update()
        clones = self.fast_zfs()
        self.refuse_restore()
        with patch.object(transaction, 'msg_warn') as warning:
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                transaction.recover(self.root, journal)
        clones.assert_called_once()
        self.assert_candidate_whole()
        self.assert_still_recoverable(journal)
        self.assertIn('got back its disks', warning.call_args_list[0].args[0])

    def test_a_stack_member_whose_restore_is_refused_keeps_its_disks_and_recovers_later(self):
        import oci_stack_native as native
        journal = self.failed_update()
        state = json.loads(journal.read_text())
        stack_journal = self.root.parent / 'stack' / 'transaction.json'
        stack_journal.parent.mkdir()
        state['coordinated'] = {'id': 'op', 'journal': str(stack_journal)}
        instances.write(journal, state)
        member = copy.deepcopy(instances.read(self.root, 115))
        member['stack'] = {'deployment': {'services': [{'vmid': 115, 'name': 'app'}]}}
        adapter = native.NativeAdapter(self.root, stack_journal, {'primary_vmid': 115, 'members': [member]})
        backup = {'archive': state['backup'], 'sha256': state['backup_sha256']}
        self.refuse_restore()
        with patch.object(adapter, 'validate'), patch.object(transaction, 'msg_warn') as warning:
            with self.assertRaisesRegex(RuntimeError, 'exit code 255'):
                adapter.restore(115, backup, 'op')
            # A member says nothing of its own; the stack reports the failure.
            warning.assert_not_called()
            self.assert_candidate_whole()
            self.assert_still_recoverable(journal)
            for volume in [volume for volume, content in self.data.items() if content in ('live data', 'backed up data')]:
                del self.data[volume]
            adapter.restore(115, backup, 'op')
        self.assertEqual(json.loads(journal.read_text())['phase'], 'rolled-back')
        restored = transaction.mounts(self.configs[115])
        self.assertEqual(self.data[restored['/data']['volume']], 'backed up data')


if __name__ == '__main__':
    unittest.main()
