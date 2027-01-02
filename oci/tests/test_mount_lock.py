"""A container mounted with `pct mount` is never left locked as `mounted` once
nothing is mounted under its root filesystem; with anything still mounted the
lock stays."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_carried_record as carried
import oci_console as console
import oci_instance_reconcile as reconcile
import oci_instance_transaction as transaction
import oci_instances as instances
import oci_mount_lock as lock


class Runner:
    """Answers `pct unmount` with the given results in order, like a runner
    that raises on failure."""

    def __init__(self, *unmount_results):
        self.results = list(unmount_results)
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if args[1] == 'unmount' and not self.results.pop(0):
            raise subprocess.CalledProcessError(32, args)
        return ''


class MountLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.mountinfo = self.dir / 'mountinfo'
        self.configs = self.dir / 'lxc'
        self.configs.mkdir()
        for name, value in (('MOUNTINFO', self.mountinfo), ('CONFIGS', self.configs), ('RETRY_SECONDS', 0)):
            patcher = mock.patch.object(lock, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.mounts()
        self.config('lock: mounted\n')

    def mounts(self, *points):
        lines = ['22 1 0:21 / /proc rw - proc proc rw']
        lines += [f'{30 + i} 1 253:4 / {p} rw - ext4 /dev/mapper/pve-vm--188--disk--0 rw' for i, p in enumerate(points)]
        self.mountinfo.write_text('\n'.join(lines) + '\n')

    def config(self, head, snapshot=''):
        (self.configs / '188.conf').write_text('arch: amd64\n' + head + 'hostname: immich\n' + snapshot)

    def test_a_clean_unmount_does_nothing_else(self):
        run = Runner(True)
        self.assertTrue(lock.unmount(188, run))
        self.assertEqual(run.calls, [('pct', 'unmount', '188')])

    def test_a_busy_unmount_is_tried_again(self):
        run = Runner(False, True)
        self.assertTrue(lock.unmount(188, run))
        self.assertEqual([c[1] for c in run.calls], ['unmount', 'unmount'])

    def test_the_lock_left_behind_is_removed_when_nothing_is_mounted(self):
        run = Runner(False, False)
        self.assertTrue(lock.unmount(188, run))
        self.assertEqual(run.calls[-1], ('pct', 'unlock', '188'))

    def test_the_lock_stays_while_something_is_mounted(self):
        for point in ('/var/lib/lxc/188/rootfs', '/var/lib/lxc/188/rootfs/data'):
            with self.subTest(point=point):
                self.mounts(point)
                run = Runner(False, False)
                self.assertFalse(lock.unmount(188, run))
                self.assertNotIn('unlock', [c[1] for c in run.calls])
                with self.assertRaisesRegex(ValueError, 'Could not unmount the container filesystem'):
                    lock.release(188, Runner(False, False))

    def test_another_container_mounted_does_not_count(self):
        self.mounts('/var/lib/lxc/1880/rootfs')
        self.assertTrue(lock.unmount(188, Runner(False, False)))

    def test_only_a_mounted_lock_of_the_container_itself_is_removed(self):
        # Another lock (a backup, a migration) is never touched, nor the lock
        # of a snapshot section.
        for head, snapshot in (('lock: backup\n', ''), ('', '[before]\nlock: mounted\n')):
            with self.subTest(head=head, snapshot=snapshot):
                self.config(head, snapshot)
                run = Runner(False, False)
                self.assertFalse(lock.unmount(188, run))
                self.assertNotIn('unlock', [c[1] for c in run.calls])

    def test_a_runner_that_returns_its_result(self):
        failed = subprocess.CompletedProcess(['pct'], 32)
        done = subprocess.CompletedProcess(['pct'], 0)
        answers = iter([failed, failed, done])
        self.assertTrue(lock.unmount(188, lambda *args: next(answers)))

    def test_without_the_list_of_mounts_nothing_is_assumed_free(self):
        self.mountinfo.unlink()
        self.assertFalse(lock.unmount(188, Runner(False, False)))


class StaleLockTests(unittest.TestCase):
    mounts, config = MountLockTests.mounts, MountLockTests.config

    def setUp(self):
        MountLockTests.setUp(self)
        self.holder = False
        patcher = mock.patch.object(transaction, 'lock_holder_alive', lambda vmid: self.holder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []

    def run_ok(self, *args):
        self.calls.append(args)

    def test_a_lock_that_protects_nothing_is_removed(self):
        self.assertTrue(lock.clear_stale(188, self.run_ok))
        self.assertEqual(self.calls, [('pct', 'unlock', '188')])

    def test_any_other_lock_and_any_lock_in_use_stay(self):
        def mounted():
            self.mounts('/var/lib/lxc/188/rootfs')

        def held():
            self.holder = True
        for name, change in (('mounted', mounted), ('held', held),
                             ('backup', lambda: self.config('lock: backup\n')),
                             ('none', lambda: self.config('')),
                             ('unknown mounts', self.mountinfo.unlink)):
            with self.subTest(name):
                self.mounts()
                self.holder = False
                self.config('lock: mounted\n')
                change()
                self.assertFalse(lock.clear_stale(188, self.run_ok))
                self.assertEqual(self.calls, [])

    def test_a_mount_that_fails_or_is_interrupted_leaves_no_lock(self):
        for error in (subprocess.TimeoutExpired('pct', 1), subprocess.CalledProcessError(1, 'pct'), KeyboardInterrupt()):
            with self.subTest(error=error):
                self.calls.clear()

                def run(*args):
                    self.calls.append(args)
                    if args[1] == 'mount':
                        raise error
                if isinstance(error, KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        lock.mount(188, run)
                else:
                    self.assertFalse(lock.mount(188, run))
                self.assertEqual([c[1] for c in self.calls], ['mount', 'unlock'])

    def test_a_mount_has_time_for_disks_closed_uncleanly(self):
        self.assertGreaterEqual(lock.timeout(('pct', 'mount', '188'), 60), 600)
        self.assertEqual(lock.timeout(('pct', 'config', '188'), 60), 60)

    def test_the_message_says_what_holds_the_container(self):
        cases = (('mounted', True, False, 'pct unmount 188'), ('mounted', False, True, 'another task (mounted)'),
                 ('backup', False, False, 'another task (backup)'))
        with mock.patch.object(transaction.instances, 'command', self.run_ok):
            for value, mounted, holder, expected in cases:
                with self.subTest(value=value, holder=holder):
                    self.config(f'lock: {value}\n')
                    self.mounts(*(['/var/lib/lxc/188/rootfs'] if mounted else []))
                    self.holder = holder
                    with self.assertRaises(ValueError) as refused:
                        transaction.refuse_locked(188)
                    self.assertIn(expected, str(refused.exception))
            self.assertEqual(self.calls, [])
            self.config('lock: mounted\n')
            self.mounts()
            self.holder = False
            transaction.refuse_locked(188)
        self.assertEqual(self.calls, [('pct', 'unlock', '188')])

    def test_every_operation_frees_the_container_before_reading_it(self):
        with mock.patch.object(instances, 'command', self.run_ok), \
                mock.patch.object(instances, 'watchdog_start', return_value=None):
            instances.await_watchdog_start([188])
            self.assertEqual(self.calls, [('pct', 'unlock', '188')])
            reconcile.refuse_pending(188)
            self.assertEqual(len(self.calls), 2)
            self.mounts('/var/lib/lxc/188/rootfs')
            with self.assertRaisesRegex(ValueError, 'pct unmount 188'):
                reconcile.refuse_pending(188)

    def test_the_check_before_an_operation_frees_the_container_first(self):
        record = {'status': 'installed', 'installation_id': 'id'}

        def configuration(*args):
            self.assertEqual(self.calls, [('pct', 'unlock', '188')])
            return None
        with mock.patch.object(carried.instances, 'read', return_value=record), \
                mock.patch.object(carried, '_run', self.run_ok), \
                mock.patch.object(carried, 'configuration', configuration):
            self.assertEqual(carried.carry(self.dir, 188, verify=True), 'skipped')
        self.assertEqual(len(self.calls), 1)

    def test_only_a_mount_gets_the_long_limit(self):
        for module, limit in ((carried, 120), (console, 60)):
            with self.subTest(module=module.__name__), mock.patch.object(module.subprocess, 'run') as run:
                module._run('pct', 'mount', '188')
                module._run('pct', 'config', '188')
                self.assertEqual([call.kwargs['timeout'] for call in run.call_args_list], [lock.MOUNT_TIMEOUT, limit])

    def test_a_backup_step_cut_short_while_mounted_can_be_recovered(self):
        # The copy of the record is written in the container before its backup.
        config = b'description: marker\nlock: mounted\n'
        with mock.patch.object(transaction, 'run', return_value=config), \
                mock.patch.object(transaction, 'log'), \
                mock.patch.object(lock, 'unmount', return_value=True) as unmount:
            self.assertIsNone(transaction.release_stale_lock(188, {'backing-up'}, 'marker'))
            unmount.assert_called_once()
            self.holder = True
            self.assertEqual(transaction.release_stale_lock(188, {'backing-up'}, 'marker'), 'mounted')

    def test_a_lock_is_never_listed_as_a_change_of_the_user(self):
        config = 'arch: amd64\nhostname: immich\n'
        record = {'vmid': 188, 'installation_id': 'id', 'deployment': {},
                  'observed': {'config': config + 'lock: mounted\n', 'config_sha256': ''}}
        # Recorded while the container was mounted for a moment.
        self.assertEqual(transaction.external_changes(record, config.encode()), {})
        record['observed']['config'] = config
        self.mounts('/var/lib/lxc/188/rootfs')
        with self.assertRaisesRegex(ValueError, 'pct unmount 188'):
            transaction.external_changes(record, config.encode() + b'lock: mounted\n')

    def test_a_setting_that_cannot_be_kept_says_what_changed(self):
        with self.assertRaises(ValueError) as refused:
            transaction.refuse_unsupported(188, ['cmode', 'lxc.environment'], {'cmode': 'tty'},
                                           {'cmode': 'shell', 'lxc.environment': 'KEY=secret'})
        message = str(refused.exception)
        self.assertIn('cmode: tty → shell', message)
        self.assertIn('lxc.environment: (not set) → ***', message)
        self.assertNotIn('secret', message)


if __name__ == '__main__':
    unittest.main()
