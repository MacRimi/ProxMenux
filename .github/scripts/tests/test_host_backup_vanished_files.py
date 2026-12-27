"""Host backup staging: files that vanish while a directory is copied.

Proxmox writes the files of /etc/pve to "<name>.tmp.<pid>" and renames them,
so rsync can find one and then lose it (exit 24). Those temporary files are
left out of the copy of /etc/pve, and any directory whose files vanish is
copied again once; a second loss, or any other error, still fails the copy.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LIB = ROOT / 'scripts/backup_restore/lib_host_backup_common.sh'

FAKE_RSYNC = r'''#!/bin/bash
# Exits with the next code of FAKE_CODES and logs each call.
count=$(cat "$FAKE_STATE" 2>/dev/null || echo 0)
count=$((count + 1))
echo "$count" > "$FAKE_STATE"
echo "$*" >> "$FAKE_LOG"
read -r -a codes <<< "$FAKE_CODES"
code=${codes[count-1]:-0}
target="${*: -1}"
mkdir -p "$target" && touch "$target/copied.$count"
exit "$code"
'''


def function(name):
    text = LIB.read_text()
    match = re.search(r'^%s\(\) \{\n.*?^\}\n' % re.escape(name), text, re.M | re.S)
    if not match:
        raise AssertionError('%s not found in %s' % (name, LIB))
    return match.group()


class CopyDirTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        rsync = self.bin / 'rsync'
        rsync.write_text(FAKE_RSYNC)
        rsync.chmod(0o755)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.target = self.root / 'stage/rootfs/etc/pve'
        self.log = self.root / 'rsync.log'

    def copy(self, codes):
        script = function('hb_copy_dir') + '\nhb_copy_dir "$1" "$2" -a\n'
        env = dict(os.environ, PATH='%s:%s' % (self.bin, os.environ['PATH']), FAKE_CODES=codes,
                   FAKE_STATE=str(self.root / 'count'), FAKE_LOG=str(self.log))
        result = subprocess.run(['bash', '--noprofile', '--norc', '-c', script, 'test',
                                 str(self.source), str(self.target)], env=env, text=True, capture_output=True)
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return result, calls

    def test_a_clean_copy_runs_once(self):
        result, calls = self.copy('0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 1)
        self.assertTrue((self.target / 'copied.1').exists())

    def test_vanished_files_get_the_directory_copied_again_from_scratch(self):
        result, calls = self.copy('24 0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 2)
        self.assertIn('copying it again', result.stdout)
        # The second copy starts from an empty directory.
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), ['copied.2'])

    def test_files_vanishing_twice_fail_the_copy(self):
        result, calls = self.copy('24 24')
        self.assertEqual(result.returncode, 24)
        self.assertEqual(len(calls), 2)
        self.assertFalse(self.target.exists())

    def test_any_other_error_fails_at_once(self):
        result, calls = self.copy('23 0')
        self.assertEqual(result.returncode, 23)
        self.assertEqual(len(calls), 1)
        self.assertFalse(self.target.exists())


@unittest.skipUnless(shutil.which('rsync'), 'rsync is not installed')
class PmxcfsExcludeTests(unittest.TestCase):
    def test_temporary_files_of_proxmox_are_left_out(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        source, target = root / 'pve', root / 'copy'
        kept = ['ha/manager_status', 'user.cfg', 'nodes/pve/qemu-server/100.conf', 'notes.tmp.txt',
                'priv/storage/nas.tmp.1.pw', 'nodes/host.tmp.1/qemu-server/101.conf']
        left_out = ['ha/manager_status.tmp.1876', 'nodes/pve/qemu-server/100.conf.tmp.4242']
        for name in kept + left_out:
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_text('x')
        script = function('hb_pmxcfs_excludes') + (
            '\nmapfile -t excludes < <(hb_pmxcfs_excludes)\n'
            'rsync -a "${excludes[@]}" "$1/" "$2/"\n')
        result = subprocess.run(['bash', '--noprofile', '--norc', '-c', script, 'test', str(source), str(target)],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in kept:
            self.assertTrue((target / name).exists(), name)
        for name in left_out:
            self.assertFalse((target / name).exists(), name)


class StagingUsesThemTests(unittest.TestCase):
    def test_cluster_snapshot_survives_directory_copy_and_retry(self):
        # Model the entire cluster directory under the temporary root.
        staging = function('hb_prepare_staging').replace('/etc/pve/', './pve/')
        staging = staging.split('    # Metadata snapshot')[0] + '    return "$copy_failed"\n}\n'
        script = function('hb_copy_dir') + staging + r'''
HB_BACKUP_JOBS_DIR=absent
hb_default_profile_paths() { echo "$PWD/cluster"; }
hb_load_extra_paths() { :; }
hb_snapshot_backup_job_states() { :; }
sqlite3() { return 1; }
hb_prepare_staging "$PWD/stage" "$PWD/cluster"
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            rel = (root / 'cluster').relative_to('/')
            script = script.replace('var/lib/pve-cluster', str(rel))
            (root / 'cluster').mkdir()
            (root / 'cluster/config.db').write_bytes(b'cluster data')
            (root / 'rsync').write_text(FAKE_RSYNC)
            (root / 'rsync').chmod(0o755)
            for codes in ('0', '24 0'):
                with self.subTest(codes=codes):
                    env = dict(os.environ, PATH=tmp + ':' + os.environ['PATH'], FAKE_CODES=codes,
                               FAKE_STATE=str(root / ('state' + codes)), FAKE_LOG=str(root / 'log'))
                    subprocess.run(['bash', '-c', script], cwd=tmp, env=env, check=True)
                    db = root / 'stage/rootfs' / rel / 'config.db.raw-fallback'
                    self.assertTrue(db.is_file())
                    self.assertEqual(db.read_bytes(), b'cluster data')

    def test_the_staging_copies_directories_through_the_helpers(self):
        staging = function('hb_prepare_staging')
        self.assertIn('hb_copy_dir "$p" "$target" "${rsync_opts[@]}"', staging)
        self.assertNotIn('if rsync ', staging)
        self.assertRegex(staging, r'\[\[ "\$rel" == "etc/pve" \]\]; then\n\s+local -a pmxcfs_excludes')


if __name__ == '__main__':
    unittest.main()
