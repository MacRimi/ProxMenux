"""A backup, its check and its restore last as long as the data they copy:
they have no time limit, and the line of the step says how far they are."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))
import oci_copy_progress as progress  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402

GIB = 1024 ** 3
VZDUMP = ('vzdump', '115', '--mode', 'stop')
RESTORE = ('pct', 'restore', '115', '/backup.tar.zst', '--force', '1')


class Line(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(progress.oci_ui.shutil, 'get_terminal_size', return_value=os.terminal_size((80, 24))))

    def test_only_the_percentage_is_added(self):
        self.assertEqual(progress.line('Creating a backup of the container...', 12 * GIB, 80 * GIB),
                         'Creating a backup of the container... 15%')

    def test_more_data_than_expected_never_reads_as_finished(self):
        self.assertTrue(progress.line('Creating...', 90 * GIB, 80 * GIB).endswith(' 99%'))

    def test_a_long_name_never_takes_a_second_line(self):
        text = progress.line('Creando un backup de ' + 'Immich Machine Learning ' * 3, 12 * GIB, 80 * GIB)
        self.assertEqual(len(text), 72)
        self.assertTrue(text.endswith('… 15%'))


class Processes(unittest.TestCase):
    """The files of /proc of vzdump and what it starts."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.object(progress, 'PROC', self.root))
        self.process(10, 1, 'vzdump')
        self.process(11, 10, 'task (UPID) x')
        self.process(12, 11, 'tar', wchar=700)
        self.process(13, 11, 'zstd', wchar=300)
        self.process(20, 1, 'tar', wchar=99999)
        (self.root / 'self').mkdir()

    def process(self, pid, parent, name, wchar=0):
        folder = self.root / str(pid)
        (folder / 'fd').mkdir(parents=True)
        (folder / 'fdinfo').mkdir()
        (folder / 'stat').write_text(f'{pid} ({name}) S {parent} 1 1 0')
        (folder / 'io').write_text(f'rchar: 5\nwchar: {wchar}\n')

    def test_only_the_tar_of_this_backup_counts(self):
        self.assertEqual({pid for pid, _ in progress.family(10)}, {10, 11, 12, 13})
        self.assertEqual(progress.archived(10), 700)

    def test_the_position_in_the_archive_is_read(self):
        archive = self.root / 'backup.tar.zst'
        archive.write_text('x')
        os.symlink(os.path.realpath(archive), self.root / '12/fd/3')
        (self.root / '12/fdinfo/3').write_text('pos:\t4096\nflags:\t0100000\n')
        self.assertEqual(progress.position(10, archive), 4096)
        self.assertEqual(progress.position(20, archive), 0)

    def test_a_process_that_has_ended_is_no_error(self):
        self.assertEqual((progress.archived(999), progress.position(999, '/none')), (0, 0))


class Run(unittest.TestCase):
    def setUp(self):
        self.shown = []
        for target, name, value in ((progress.oci_ui, 'msg_step', self.shown.append),
                                    (progress.oci_ui, 'translate', lambda text: text),
                                    (progress, 'FROM_SECONDS', 0)):
            self.enterContext(patch.object(target, name, value))
        self.step = self.enterContext(patch.object(progress.oci_ui, 'current_step', return_value='Creating...'))

    def test_the_backup_shows_what_it_has_read_and_returns_its_output(self):
        with patch.object(progress, 'archived', return_value=GIB), \
             patch.object(progress, 'copies_data', return_value=True):
            command = ('vzdump', '115')
            real = subprocess.Popen
            with patch.object(progress.subprocess, 'Popen', side_effect=lambda args, **options: real(
                    [sys.executable, '-c', 'import sys,time;time.sleep(1.5);print("out");print("err",file=sys.stderr);sys.exit(3)'], **options)):
                result = progress.run(command, lambda vmid: 4 * GIB)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, b'out\n', b'err\n'))
        self.assertEqual(self.shown[0], 'Creating... 25%')
        # The line of the step is left as it was.
        self.assertEqual(self.shown[-1], 'Creating...')

    def test_a_check_has_its_own_name_and_a_quick_step_shows_nothing(self):
        with tempfile.NamedTemporaryFile() as archive, patch.object(progress, 'position', return_value=1), \
             patch.object(progress.os.path, 'getsize', return_value=2), \
             patch.object(progress, 'line', side_effect=lambda step, *rest: step):
            real = subprocess.Popen
            for seconds, expected in ((1.5, ['Verifying the backups...']), (0, [])):
                self.shown.clear()
                with patch.object(progress.subprocess, 'Popen', side_effect=lambda args, **options: real(
                        [sys.executable, '-c', f'import time;time.sleep({seconds})'], **options)):
                    progress.run(('zstd', '-t', archive.name), None)
                self.assertEqual(self.shown[:1], expected)


    def test_without_the_size_of_the_data_the_line_does_not_change(self):
        real = subprocess.Popen
        with patch.object(progress, 'archived', return_value=GIB), \
             patch.object(progress.subprocess, 'Popen', side_effect=lambda args, **options: real(
                 [sys.executable, '-c', 'import time;time.sleep(1.5)'], **options)):
            progress.run(('vzdump', '115'), lambda vmid: 0)
        self.assertEqual(self.shown, [])


    def test_a_ctrl_c_lets_the_command_stop_its_own_work(self):
        with tempfile.TemporaryDirectory() as folder:
            program = ('import pathlib,signal,sys,time\n'
                       'def stop(*_):\n    time.sleep(.6); pathlib.Path(sys.argv[1]).touch(); sys.exit(1)\n'
                       'signal.signal(signal.SIGTERM, stop)\ntime.sleep(30)')
            real, stopped = subprocess.Popen, Path(folder) / 'stopped'

            def interrupted(pid):
                os.kill(pid, signal.SIGTERM)
                raise KeyboardInterrupt

            with patch.object(progress, 'archived', side_effect=interrupted), \
                 patch.object(progress.subprocess, 'Popen', side_effect=lambda args, **options: real(
                     [sys.executable, '-c', program, str(stopped)], **options)), \
                 self.assertRaises(KeyboardInterrupt):
                progress.run(('vzdump', '115'), lambda vmid: 4 * GIB)
            self.assertTrue(stopped.exists())


class NoLimit(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(transaction, 'log'))
        self.enterContext(patch.object(transaction.native_reads, 'read', return_value=None))
        done = subprocess.CompletedProcess([], 0, b'', b'')
        self.plain = self.enterContext(patch.object(transaction.subprocess, 'run', return_value=done))
        self.live = self.enterContext(patch.object(transaction.oci_ui, 'live', return_value=False))
        self.copy = self.enterContext(patch.object(transaction.copy_progress, 'run', return_value=done))

    def test_only_the_steps_that_copy_the_data_have_no_time_limit(self):
        for command, limit in ((VZDUMP, None), (RESTORE, None), (('zstd', '-t', 'x'), None),
                               (('gzip', '-t', 'x'), None), (('pct', 'config', '115'), 1800), (('pct', 'start', '115'), 1800)):
            with self.subTest(command=command):
                transaction.run(*command)
                self.assertEqual(self.plain.call_args.kwargs['timeout'], limit)
        self.copy.assert_not_called()

    def test_the_progress_is_only_for_someone_who_looks(self):
        self.live.return_value = True
        transaction.run(*VZDUMP)
        self.assertEqual(self.copy.call_args.args[2], 0o022)
        transaction.run('pct', 'start', '115')
        self.assertEqual((self.copy.call_count, self.plain.call_count), (1, 1))


class Total(unittest.TestCase):
    CONFIG = (b'rootfs: local-zfs:subvol-115-disk-0,size=8G\nmp0: thin:vm-115-disk-1,mp=/data,backup=1,size=9G\n'
              b'mp1: thin:vm-115-disk-2,mp=/cache,size=9G\n')

    def run_command(self, *command):
        if command[:2] == ('pct', 'df'):
            return (b'MP Volume Size Used Avail Use% Path\nrootfs x 8.0G 1.0G 7.0G 12 /\n'
                    b'mp0 x 9.0G 4.0G 5.0G 44 /data\nmp1 x 9.0G 3.0G 6.0G 33 /cache\n')
        if command[0] == 'pvesm':
            return b'/rpool/data/subvol-115-disk-0\n'
        if command[0] == 'zfs':
            return str(2 * GIB).encode()
        return self.CONFIG

    def test_it_counts_what_the_backup_reads_without_measuring_again(self):
        with patch.object(transaction, 'run', side_effect=self.run_command) as run, \
             patch.object(transaction, '_last_use', {}), patch.object(transaction, 'log'):
            self.assertEqual(transaction.data_to_archive(115), 0)
            transaction.volumes_in_use(115)
            run.reset_mock()
            self.assertEqual(transaction.data_to_archive('115'), 6 * GIB)
            self.assertNotIn(('pct', 'df', '115'), [call.args for call in run.call_args_list])


if __name__ == '__main__':
    unittest.main()
