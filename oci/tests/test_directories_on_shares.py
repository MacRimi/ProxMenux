"""A share of a NAS can keep an owner of its own for what is created on it: the
directory is used as the share made it, and nothing of it is changed."""

import errno
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))

import oci_host_mounts as host_mounts
import oci_stack_modify as stack_modify

OWN = (os.getuid(), os.getgid())


class GiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'data'
        self.path.mkdir(mode=0o700)

    def mode(self):
        return self.path.stat().st_mode & 0o777

    def test_a_disk_of_the_host_takes_the_owner_and_the_mode(self):
        self.assertTrue(host_mounts.give(self.path, *OWN, 0o775))
        self.assertEqual(self.mode(), 0o775)

    def test_a_share_keeps_its_owner_and_its_mode(self):
        with patch.object(host_mounts.os, 'chown', side_effect=PermissionError(errno.EPERM, 'no')):
            self.assertFalse(host_mounts.give(self.path, 100000, 100000, 0o775))
        # An SMB share accepts the change and ignores it.
        with patch.object(host_mounts.os, 'chown'):
            self.assertFalse(host_mounts.give(self.path, 100000, 100000, 0o775))
        self.assertEqual(self.mode(), 0o700)

    def test_any_other_failure_is_not_hidden(self):
        with patch.object(host_mounts.os, 'chown', side_effect=OSError(errno.EIO, 'broken')):
            with self.assertRaises(OSError):
                host_mounts.give(self.path, 100000, 100000, 0o775)

    def test_modify_uses_it_and_warns_only_when_it_cannot_be_written(self):
        for writable in (True, False):
            with self.subTest(writable=writable), patch.object(stack_modify.host_mounts, 'give', return_value=False), \
                    patch.object(stack_modify.host_mounts, 'can_write', return_value=writable), \
                    patch.object(stack_modify, 'msg_warn') as warn:
                target = self.path / str(writable)
                self.assertEqual(stack_modify.host_directory(target), target)
                self.assertTrue(target.is_dir())
                self.assertEqual(warn.called, not writable)


@unittest.skipUnless(shutil.which('bash'), 'needs bash')
class ShellTests(unittest.TestCase):
    def run_shell(self, body, refuses):
        source = (ROOT / 'remote/oci_ui.sh').read_text()
        start = source.index('oci_create_directory() {')
        functions = source[start:source.index('# The extra paths the user added', start)]
        stubs = """
set -euo pipefail
translate() { printf '%s' "$1"; }; oci_log() { echo "LOG $*"; }; msg_warn() { echo "WARN $*"; }
die() { echo "DIE $*"; exit 1; }
python3() { echo "cannot write $4"; [[ $WRITABLE == no ]]; }
stat() { echo "$OWNER"; }
"""
        chown = 'chown() { return 1; }\n' if refuses else 'chown() { :; }\n'
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'a' / 'b'
            result = subprocess.run(['bash', '-c', stubs + chown + functions + body, '_', str(target)],
                                    capture_output=True, text=True, timeout=30,
                                    env=dict(os.environ, OCI_LOG='/dev/null', SCRIPT_DIR='/x', OWNER='5:5',
                                             WRITABLE=getattr(self, 'writable', 'yes')))
            return result.stdout, target.is_dir()

    def test_the_directory_of_a_share_is_used(self):
        create = 'if oci_create_directory "$1" 5 5 0775; then echo OWNED; else echo "KEPT $?"; fi\n'
        self.assertEqual(self.run_shell(create, refuses=False), ('OWNED\n', True))
        output, made = self.run_shell(create, refuses=True)
        self.assertIn('KEPT 3', output)
        self.assertTrue(made)

    def test_a_stack_goes_on_and_warns_when_it_cannot_write(self):
        body = 'oci_application_directory "$1" 5 5 0750\necho NEXT\n'
        output, _ = self.run_shell(body, refuses=True)
        self.assertNotIn('WARN', output)
        self.assertIn('NEXT', output)
        self.writable = 'no'
        output, _ = self.run_shell(body, refuses=True)
        self.assertIn('WARN', output)
        self.assertIn('NEXT', output)


if __name__ == '__main__':
    unittest.main()
