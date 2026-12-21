"""Reproduce a killed coordinator with a live synthetic Bash installer."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

REMOTE = Path(__file__).resolve().parents[1] / 'remote'
sys.path.insert(0, str(REMOTE))
import oci_instances as instances


class InterruptedCandidateWorkerTests(unittest.TestCase):
    def wait_for(self, condition):
        until = time.monotonic() + 8
        while not condition():
            if time.monotonic() > until:
                self.fail('Timed out waiting for the synthetic installer')
            time.sleep(0.05)

    def test_killing_coordinator_keeps_registry_locked_until_installer_exits(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            root = directory / 'instances'
            locked_path = root / '.lock'
            worker = directory / 'install_oci.sh'
            worker.write_text(
                'for descriptor in /dev/fd/*; do\n'
                '  if [[ $descriptor -ef "$OCL_LOCK" ]]; then exit 9; fi\n'
                'done\n'
                'touch "$OCL_READY"\n'
                'for ((i=0; i<200; i++)); do\n'
                '  if [[ -e "$OCL_DONE" ]]; then exit 0; fi\n'
                '  sleep 0.05\n'
                'done\n'
                'exit 10\n'
            )
            ready, done = directory / 'ready', directory / 'done'
            script = '''
import pathlib
import sys
import oci_instance_transaction as transaction
import oci_instances as instances
directory = pathlib.Path(sys.argv[1])
root = directory / "instances"
transaction.__file__ = str(directory / "transaction.py")
with instances.locked(root):
    transaction.install_candidate(root, directory / "transaction.json",
                                  {"runtime_template": {}, "runtime_deployment": {}})
'''
            with subprocess.Popen(
                [sys.executable, '-c', script, str(directory)],
                env={**os.environ, 'PYTHONPATH': str(REMOTE), 'OCL_LOCK': str(locked_path.resolve()),
                     'OCL_READY': str(ready), 'OCL_DONE': str(done)},
                stdout=subprocess.DEVNULL,
            ) as coordinator:
                try:
                    self.wait_for(ready.exists)
                    coordinator.kill()
                    coordinator.wait(timeout=5)
                    with self.assertRaises(BlockingIOError), instances.locked(root):
                        self.fail('The registry became writable while the installer was active')
                finally:
                    done.touch()
                    if coordinator.poll() is None:
                        coordinator.wait(timeout=12)
                with instances.locked(root, timeout=8):
                    pass
