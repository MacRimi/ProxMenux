"""The restore log and job log routes read a ?path= only when it names one of
the logs those features write: a restore or postboot log in the restore log
directory, or a run log of the same job in the backup log directory."""
import ast
import os
import re
import tempfile
import types
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
TREE = ast.parse((SCRIPTS / 'flask_server.py').read_text())
FUNCTIONS = {n.name: n for n in TREE.body if isinstance(n, ast.FunctionDef)}
ASSIGNS = {t.id: n for n in TREE.body if isinstance(n, ast.Assign)
           for t in n.targets if isinstance(t, ast.Name)}


def load(namespace, *names):
    nodes = []
    for name in names:
        node = FUNCTIONS.get(name) or ASSIGNS[name]
        if isinstance(node, ast.FunctionDef):
            node.decorator_list = []
        nodes.append(node)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'flask_server.py', 'exec'), namespace)
    return namespace


def answer(response):
    body, code = response if isinstance(response, tuple) else (response, 200)
    return code, body


class LogRoutes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = os.path.realpath(self.tmp.name)
        self.log_dir = os.path.join(root, 'proxmenux')
        self.job_log_dir = os.path.join(self.log_dir, 'backup-jobs')
        self.jobs_dir = os.path.join(root, 'jobs')
        for d in (self.job_log_dir, self.jobs_dir, os.path.join(self.log_dir, 'oci')):
            os.makedirs(d)
        self.write(os.path.join(self.log_dir, 'oci', '120.console.log'), 'console\n')
        self.write(os.path.join(self.log_dir, 'proxmenux-cluster-postboot-20261224_101500.log'), 'postboot\n')
        self.write(os.path.join(self.log_dir, 'restore-datapools-20261224_101600.log'), 'pools\n')
        self.write(os.path.join(self.log_dir, 'other.log'), 'other\n')
        self.write(os.path.join(self.jobs_dir, 'nightly.env'), 'BACKEND=local\n')
        self.write(os.path.join(self.jobs_dir, 'night.env'), 'BACKEND=local\n')
        self.write(os.path.join(self.job_log_dir, 'nightly-20261224_020000.log'), 'run one\n')
        self.write(os.path.join(self.job_log_dir, 'nightly-last.status'), 'RC=0\n')
        self.args = {}
        base = {'os': os, 're': re, 'request': types.SimpleNamespace(args=self.args),
                'jsonify': lambda payload: payload}
        self.restore = load(dict(base, _RESTORE_STATE_FILE=os.path.join(root, 'state.json'),
                                 _read_restore_state=lambda path: None),
                            '_RESTORE_LOG_NAME_RE', 'api_host_backups_restore_log')
        self.restore['_RESTORE_LOG_DIR'] = self.log_dir
        self.job = load(dict(base, _BACKUP_JOBS_DIR=self.jobs_dir, _BACKUP_LOG_DIR=self.job_log_dir),
                        '_JOB_ID_RE', 'api_host_backups_job_log')

    def write(self, path, text):
        with open(path, 'w') as f:
            f.write(text)

    def restore_log(self, path):
        self.args.clear()
        self.args['path'] = path
        return answer(self.restore['api_host_backups_restore_log']())

    def job_log(self, job_id, path=None):
        self.args.clear()
        if path is not None:
            self.args['path'] = path
        return answer(self.job['api_host_backups_job_log'](job_id))

    def test_restore_and_postboot_logs_are_read(self):
        for name, line in (('proxmenux-cluster-postboot-20261224_101500.log', 'postboot'),
                           ('restore-datapools-20261224_101600.log', 'pools')):
            code, body = self.restore_log(os.path.join(self.log_dir, name))
            self.assertEqual(code, 200)
            self.assertEqual(body['lines'], [line])

    def test_restore_log_refuses_other_files(self):
        for path in ('/var/log/proxmenux/oci/120.console.log',
                     os.path.join(self.log_dir, 'oci', '120.console.log'),
                     os.path.join(self.log_dir, 'other.log'),
                     os.path.join(self.log_dir, 'oci', '..', '..', 'state.json'),
                     os.path.join(self.log_dir, '..', 'proxmenux-cluster-postboot-20261224_101500.log'),
                     '/var/log/proxmenux/../../../etc/shadow',
                     os.path.join(self.log_dir, 'proxmenux-cluster-postboot-20261224_101500.log\x00')):
            with self.subTest(path=path):
                self.assertEqual(self.restore_log(path)[0], 400)

    def test_job_log_reads_its_own_run_log(self):
        path = os.path.join(self.job_log_dir, 'nightly-20261224_020000.log')
        code, body = self.job_log('nightly', path)
        self.assertEqual(code, 200)
        self.assertEqual(body['content'], 'run one\n')
        code, body = self.job_log('nightly')
        self.assertEqual((code, body['log_path']), (200, path))

    def test_job_log_refuses_other_files(self):
        for job_id, path in (('nightly', '/var/log/proxmenux/oci/120.console.log'),
                             ('nightly', os.path.join(self.log_dir, 'oci', '120.console.log')),
                             ('nightly', os.path.join(self.job_log_dir, 'nightly-last.status')),
                             ('nightly', os.path.join(self.job_log_dir, '..', 'oci', '120.console.log')),
                             ('nightly', os.path.join(self.job_log_dir, '..', 'backup-jobs', '..',
                                                      'restore-datapools-20261224_101600.log')),
                             ('nightly', '/var/log/proxmenux/backup-jobs/../../../etc/shadow'),
                             ('nightly', os.path.join(self.job_log_dir, 'nightly-20261224_020000.log\x00')),
                             ('night', os.path.join(self.job_log_dir, 'nightly-20261224_020000.log'))):
            with self.subTest(job_id=job_id, path=path):
                self.assertEqual(self.job_log(job_id, path)[0], 400)


if __name__ == '__main__':
    unittest.main()
