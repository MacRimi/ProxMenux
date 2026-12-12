"""The candidate installer runs in its own session without the terminal."""
import os
from pathlib import Path
import pty
import shutil
import subprocess
import sys
import tempfile
import unittest

REMOTE = Path(__file__).resolve().parents[1] / 'remote'


@unittest.skipUnless(shutil.which('perl'), 'perl is required')
class CandidateInstallerTerminalTests(unittest.TestCase):
    def test_pct_start_from_an_interactive_terminal(self):
        # A Proxmox CLI worker started from a terminal takes it with tcsetpgrp
        # when its standard input is a tty; in a new session that fails and
        # pct start answers "got no worker upid".
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / 'instances').mkdir()
            (directory / 'install_oci.sh').write_text(
                "perl -MPOSIX -e 'exit 0 unless -t STDIN; "
                "POSIX::setpgid(0, 0) or exit 3; POSIX::tcsetpgrp(fileno(STDIN), $$) or exit 4; exit 0'\n")
            script = '''
import pathlib, sys
import oci_instance_transaction as transaction
import oci_instances as instances
directory = pathlib.Path(sys.argv[1])
root = directory / "instances"
transaction.__file__ = str(directory / "transaction.py")
with instances.locked(root):
    transaction.install_candidate(root, directory / "transaction.json",
                                  {"runtime_template": {}, "runtime_deployment": {}})
'''
            controller, terminal = pty.openpty()
            try:
                result = subprocess.run([sys.executable, '-c', script, str(directory)],
                                        stdin=terminal, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        env={**os.environ, 'PYTHONPATH': str(REMOTE)}, timeout=30,
                                        start_new_session=True,
                                        preexec_fn=lambda: __import__('fcntl').ioctl(0, __import__('termios').TIOCSCTTY, 0))
            finally:
                os.close(controller)
                os.close(terminal)
            self.assertEqual(result.returncode, 0, result.stdout.decode(errors='replace'))


if __name__ == '__main__':
    unittest.main()
