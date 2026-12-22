"""Where host backups go and the PBS key they are encrypted with are chosen by
an administrator: a backup holds every secret of the host."""
import ast
import sys
import tempfile
import types
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import permissions  # noqa: E402

TREE = ast.parse((SCRIPTS / 'flask_server.py').read_text())
FUNCTIONS = {n.name: n for n in TREE.body if isinstance(n, ast.FunctionDef)}


def server_function(name, namespace):
    node = FUNCTIONS[name]
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'flask_server.py', 'exec'), namespace)
    return namespace[name]


def calls(function, name):
    return [c for c in ast.walk(FUNCTIONS[function])
            if isinstance(c, ast.Call) and getattr(c.func, 'id', None) == name]


class Routes(unittest.TestCase):
    def test_setting_up_where_backups_go_needs_an_administrator(self):
        for rule, method in (('/api/host-backups/destinations/local', 'POST'),
                             ('/api/host-backups/destinations/local', 'DELETE'),
                             ('/api/host-backups/destinations/borg', 'POST'),
                             ('/api/host-backups/destinations/borg/<name>', 'DELETE'),
                             ('/api/host-backups/destinations/pbs', 'POST'),
                             ('/api/host-backups/destinations/pbs/<name>', 'DELETE'),
                             ('/api/host-backups/ssh-keys/generate', 'POST'),
                             ('/api/host-backups/usb-drives/format', 'POST'),
                             ('/api/host-backups/pbs-encryption/remove', 'POST'),
                             ('/api/host-backups/pbs-encryption/set-escrow-mode', 'POST'),
                             ('/api/host-backups/pbs-encryption/passphrase', 'POST'),
                             ('/api/host-backups/pbs-encryption/import', 'POST'),
                             ('/api/host-backups/pbs-recovery/setup', 'POST'),
                             ('/api/host-backups/pbs-recovery/setup', 'DELETE'),
                             ('/api/host-backups/pbs-recovery/restore', 'POST'),
                             ('/api/pbs/servers', 'POST'),
                             ('/api/pbs/servers/login', 'POST'),
                             ('/api/pbs/servers/<identifier>', 'DELETE')):
            with self.subTest(rule=rule, method=method):
                self.assertEqual(permissions.required(rule, method), 'admin')

    def test_using_what_an_administrator_set_up_stays_with_backup(self):
        for rule, method in (('/api/host-backups/jobs', 'POST'),
                             ('/api/host-backups/jobs/<job_id>', 'PUT'),
                             ('/api/host-backups/jobs/<job_id>/run', 'POST'),
                             ('/api/host-backups/manual-run', 'POST'),
                             ('/api/host-backups/destinations/capacity', 'POST'),
                             ('/api/host-backups/usb-drives/mount', 'POST'),
                             ('/api/host-backups/usb-drives/unmount', 'POST')):
            with self.subTest(rule=rule, method=method):
                self.assertEqual(permissions.required(rule, method), 'backup')
        self.assertEqual(permissions.required('/api/host-backups/destinations', 'GET'), 'view')
        self.assertEqual(permissions.required('/api/pbs/servers', 'GET'), 'view')


class Destinations(unittest.TestCase):
    def check(self, admin=False):
        return server_function('_job_destination_problem', {
            'has_full_access': lambda: admin,
            '_pbs_destinations_raw': lambda: [{'name': 'pbs1', 'repository': 'backup@pbs@10.0.0.5:store'}],
            '_resolve_borg_destination_for_repo': lambda repo: {'name': 'nas'} if repo == 'ssh://b@nas/./r' else None,
            '_LOCAL_DEFAULT_PATH': '/var/lib/vz/dump',
            '_read_local_target_paths': lambda: ['/mnt/usb/backups']})

    def test_an_administrator_sends_backups_anywhere(self):
        check = self.check(admin=True)
        for backend, where in (('pbs', 'root@pam@evil:store'), ('borg', 'ssh://x@evil/r'), ('local', '/srv/share')):
            self.assertIsNone(check(backend, where))

    def test_anyone_else_only_to_a_saved_destination(self):
        check = self.check()
        for backend, where in (('pbs', 'backup@pbs@10.0.0.5:store'), ('borg', 'ssh://b@nas/./r'),
                               ('local', '/var/lib/vz/dump'), ('local', '/var/lib/vz/dump/'),
                               ('local', '/mnt/usb/backups')):
            with self.subTest(backend=backend, where=where):
                self.assertIsNone(check(backend, where))
        for backend, where in (('pbs', 'root@pam@evil:store'), ('pbs', 'backup@pbs@10.0.0.5:other'),
                               ('borg', 'ssh://x@evil/r'), ('local', '/srv/share'),
                               ('local', '/var/lib/vz/dump/../../../srv'), ('local', '/mnt/usb/backups/x')):
            with self.subTest(backend=backend, where=where):
                self.assertIsNotNone(check(backend, where))

    def test_a_job_keeps_writing_where_it_did(self):
        check = self.check()
        self.assertIsNone(check('pbs', 'old@pbs@10.0.0.9:s', 'old@pbs@10.0.0.9:s'))
        self.assertIsNotNone(check('pbs', 'new@pbs@10.0.0.9:s', 'old@pbs@10.0.0.9:s'))

    def test_jobs_and_manual_backups_check_every_backend(self):
        for function in ('api_host_backups_job_create', 'api_host_backups_job_update', 'api_host_backups_manual_run'):
            backends = sorted(c.args[0].value for c in calls(function, '_job_destination_problem'))
            with self.subTest(function=function):
                self.assertEqual(backends, ['borg', 'local', 'pbs'])

    def test_a_typed_certificate_is_taken_only_from_an_administrator(self):
        for function in ('api_host_backups_job_create', 'api_host_backups_job_update', 'api_host_backups_manual_run'):
            secret = calls(function, '_pbs_job_secret')
            with self.subTest(function=function):
                self.assertEqual(len(secret), 1)
                fingerprint = ast.unparse(secret[0].args[1])
                self.assertIn('has_full_access()', fingerprint)


class Usb(unittest.TestCase):
    ROWS = [{'state': 'unmounted', 'path_or_device': '/dev/sdc1', 'label': 'BACKUP', 'uuid': 'u1'},
            {'state': 'mounted', 'path_or_device': '/mnt/proxmenux-backup-BACKUP', 'label': '', 'uuid': ''}]

    def row(self):
        import os
        import subprocess
        return server_function('_usb_drive_row', {
            'os': os, 'subprocess': subprocess, '_usb_drive_rows': lambda: self.ROWS})

    def test_only_a_usb_drive_is_mounted_or_unmounted(self):
        row = self.row()
        self.assertEqual(row('unmounted', '/dev/sdc1')['label'], 'BACKUP')
        self.assertIsNotNone(row('mounted', '/mnt/proxmenux-backup-BACKUP/'))
        for state, where in (('unmounted', '/dev/loop3'), ('unmounted', '/dev/zd16p1'), ('unmounted', '/dev/sda1'),
                             ('mounted', '/mnt/pve/nas'), ('mounted', '/etc/pve'), ('mounted', '/dev/sdc1'),
                             ('unmounted', '/mnt/proxmenux-backup-BACKUP')):
            with self.subTest(state=state, where=where):
                self.assertIsNone(row(state, where))

    def test_mount_and_unmount_ask_the_list_and_name_the_mountpoint_after_the_drive(self):
        for function, state in (('api_host_backups_usb_mount', 'unmounted'), ('api_host_backups_usb_unmount', 'mounted')):
            with self.subTest(function=function):
                self.assertEqual([c.args[0].value for c in calls(function, '_usb_drive_row')], [state])
        source = ast.unparse(FUNCTIONS['api_host_backups_usb_mount'])
        self.assertNotIn("payload.get('label')", source)
        self.assertNotIn("payload.get('uuid')", source)


class Capacity(unittest.TestCase):
    def probe_saved(self, admin=False):
        import re
        return server_function('_borg_ssh_probe_saved', {
            're': re, 'has_full_access': lambda: admin,
            '_list_borg_destinations': lambda: [
                {'repository': 'ssh://borg@nas.lan/./repo', 'ssh_key_path': '/root/.ssh/borg'},
                {'repository': '/mnt/usb/borg', 'ssh_key_path': ''}]})

    def test_root_connects_only_where_a_destination_is_saved(self):
        saved = self.probe_saved()
        self.assertTrue(saved({'user': 'borg', 'host': 'nas.lan', 'remote_path': '/./repo', 'key_path': '/root/.ssh/borg'}))
        for target in ({'user': 'root', 'host': 'nas.lan', 'remote_path': '/./repo', 'key_path': '/root/.ssh/borg'},
                       {'user': 'borg', 'host': 'other', 'remote_path': '/./repo', 'key_path': '/root/.ssh/borg'},
                       {'user': 'borg', 'host': 'nas.lan', 'remote_path': '/./repo', 'key_path': '/root/.ssh/id_rsa'},
                       {'user': 'borg', 'host': 'nas.lan', 'remote_path': '/./repo', 'key_path': ''}):
            with self.subTest(target=target):
                self.assertFalse(saved(target))
        self.assertTrue(self.probe_saved(admin=True)({'user': 'root', 'host': 'anywhere'}))


class PbsConnections(unittest.TestCase):
    def test_a_saved_token_never_follows_a_new_server_or_certificate(self):
        import pbs_manager
        previous = {'name': 'Lab', 'url': 'https://pbs.lan:8007', 'token_id': 'audit@pbs!mx',
                    'token_secret': 'secret-token', 'fingerprint': 'a' * 64}
        same = pbs_manager._validate_server({'name': 'Renamed'}, previous)
        self.assertEqual(same['token_secret'], 'secret-token')
        for change in ({'url': 'https://evil:8007'}, {'fingerprint': 'b' * 64}, {'fingerprint': ''}):
            with self.subTest(change=change), self.assertRaises(pbs_manager.PBSError):
                pbs_manager._validate_server({'name': 'Lab', **change}, previous)
        typed = pbs_manager._validate_server({'name': 'Lab', 'url': 'https://new:8007', 'token_secret': 'other'}, previous)
        self.assertEqual(typed['token_secret'], 'other')


class Key(unittest.TestCase):
    def problem(self, admin, key):
        import os
        from unittest.mock import patch
        refused = object()
        middleware = types.ModuleType('jwt_middleware')
        middleware.permission_error = lambda need: refused if need == 'admin' else None
        with patch.dict(sys.modules, {'jwt_middleware': middleware}):
            check = server_function('_pbs_key_create_problem', {
                'os': os, 'has_full_access': lambda: admin, '_PBS_KEYFILE_PATH': str(key)})
            return check(), refused

    def test_only_an_administrator_creates_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / 'pbs-key.conf'
            result, refused = self.problem(False, key)
            self.assertIs(result, refused)
            self.assertIsNone(self.problem(True, key)[0])
            key.write_text('{}')
            self.assertIsNone(self.problem(False, key)[0])

    def test_jobs_and_manual_backups_ask_before_creating_the_key(self):
        for function in ('api_host_backups_job_create', 'api_host_backups_job_update', 'api_host_backups_manual_run'):
            branches = [n for n in ast.walk(FUNCTIONS[function]) if isinstance(n, ast.If)
                        and ast.unparse(n.test) == "pbs_encrypt_mode == 'new'"]
            with self.subTest(function=function):
                self.assertEqual(len(branches), 1)
                self.assertIn('_pbs_key_create_problem()', ast.unparse(branches[0].body[0]))

    def test_routes_that_install_or_protect_the_key_are_for_administrators(self):
        for rule in ('/api/host-backups/pbs-encryption/import', '/api/host-backups/pbs-recovery/setup',
                     '/api/host-backups/pbs-recovery/restore'):
            with self.subTest(rule=rule):
                self.assertEqual(permissions.required(rule, 'POST'), 'admin')


if __name__ == '__main__':
    unittest.main()
