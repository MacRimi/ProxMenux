"""The values of a backup destination never turn into options of borg or ssh,
never run as commands, and a saved secret only goes to its own server."""
import ast
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

from flask import Flask, jsonify, request

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import borg_safety  # noqa: E402

PROXY = '-oProxyCommand=touch${IFS}/tmp/pwn'


def server_function(name, namespace):
    """A function of flask_server.py, without its decorators."""
    tree = ast.parse((SCRIPTS / 'flask_server.py').read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'flask_server.py', 'exec'), namespace)
    return namespace[name]


class Values(unittest.TestCase):
    def test_repositories_borg_accepts(self):
        for repo in ('/mnt/usb/borg', 'ssh://backup@nas.lan/./borg', 'ssh://backup@192.168.1.5:2222/volume1/borg',
                     'ssh://u@[fe80::1]:22/x', 'backup@nas:borg', 'nas:borg',
                     # ssh_config aliases, a user with a domain, IPv6 in scp form
                     'ssh://borg@backup_nas//backup/borgbackup', 'ssh://user@domain@nas/./r',
                     'borg@[2001:db8::1]:/srv/borg', '[::1]:/r', 'ssh://Admin@NAS/~/repo',
                     'user@corp.example@nas:borg', 'nas:path@x:y'):
            self.assertIsNone(borg_safety.repo_problem(repo), repo)

    def test_repositories_that_would_be_options_are_refused(self):
        for repo in ('--rsh=sh -c id', f'ssh://{PROXY}@nas/borg', f'ssh://u@{PROXY}/borg', f'{PROXY}@nas:borg',
                     '/a|b', '/a\nb', 'relative/path', 'ssh://u@nas', 'ssh://u@nas:0/x', 'ssh://u@nas:x/y'):
            self.assertIsNotNone(borg_safety.repo_problem(repo), repo)

    def test_keys(self):
        self.assertIsNone(borg_safety.key_problem(''))
        for key in ('/root/.ssh/proxmenux_borg_ed25519', '/root/.ssh/clé_nas', '/root/.ssh/borg,old',
                    '/root/.ssh/key=nas'):
            self.assertIsNone(borg_safety.key_problem(key), key)
        for key in ('id_ed25519', '/root/a|b', '/root/a\nb', f'/root/x {PROXY}', '/root/my key', '/root/a\tb'):
            self.assertIsNotNone(borg_safety.key_problem(key), key)

    def test_new_keys_are_created_only_in_the_ssh_directory_of_root(self):
        for key in ('/root/.ssh/proxmenux_borg', '/root/.ssh/nas/key'):
            self.assertIsNone(borg_safety.new_key_problem(key), key)
        for key in ('/pmx', '/usr/bin/pmx', '/etc/sudoers.d/zz', '/root/.ssh/../pmx', '/root/.sshx/k', '',
                    '/root/.ssh/config', '/root/.ssh/rc', '/root/.ssh/authorized_keys', '/root/.ssh/id.pub',
                    '/root/.ssh/'):
            self.assertIsNotNone(borg_safety.new_key_problem(key), key)

    def test_a_key_stays_one_argument(self):
        for key in ('/root/.ssh/id', f'/root/x {PROXY}', "/root/it's key"):
            argv = shlex.split(borg_safety.rsh(key))
            self.assertEqual(argv[:3], ['ssh', '-i', key])
            self.assertEqual(len(argv), 7)

    def test_a_saved_repository_is_never_an_option(self):
        self.assertTrue(borg_safety.usable_repo('/mnt/borg'))
        self.assertFalse(borg_safety.usable_repo('--rsh=x'))
        self.assertFalse(borg_safety.usable_repo(''))


class Destination(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = temp.name
        namespace = {'jsonify': jsonify, 'request': request, 'os': os, 're': re, 'borg_safety': borg_safety,
                     '_BACKUP_STATE_DIR': self.state, '_DEST_NAME_RE': re.compile(r'^[a-zA-Z0-9_-]+$')}
        server_function('_safe_dest_name', namespace)
        view = server_function('api_host_backups_dest_borg_add', namespace)
        app = Flask(__name__)
        app.add_url_rule('/borg', 'borg', view, methods=['POST'])
        self.client = app.test_client()

    def post(self, **body):
        body.setdefault('name', 'nas')
        body.setdefault('encrypt_mode', 'none')
        return self.client.post('/borg', json=body)

    def saved(self):
        path = Path(self.state, 'borg-targets.txt')
        return path.read_text() if path.exists() else ''

    def test_injected_values_are_refused_and_nothing_is_saved(self):
        for body in ({'mode': 'ssh', 'ssh_user': 'u', 'ssh_host': 'nas', 'ssh_remote_path': 'borg',
                      'ssh_key_path': 'relative/key'},
                     {'mode': 'ssh', 'ssh_user': PROXY, 'ssh_host': 'nas', 'ssh_remote_path': 'borg'},
                     {'mode': 'ssh', 'ssh_user': 'u', 'ssh_host': PROXY, 'ssh_remote_path': 'borg'},
                     {'mode': 'ssh', 'ssh_user': 'u', 'ssh_host': 'nas', 'ssh_remote_path': 'borg\nx|y|z|none'},
                     {'mode': 'local', 'repo': '--rsh=sh -c id'},
                     {'mode': 'local', 'repo': '/mnt/borg', 'ssh_key': 'a|b'}):
            self.assertEqual(self.post(**body).status_code, 400, body)
        self.assertEqual(self.saved(), '')

    def test_a_valid_destination_is_saved_as_before(self):
        response = self.post(mode='ssh', ssh_user='backup', ssh_host='nas.lan', ssh_remote_path='borg',
                             ssh_port=2222, ssh_key_path='/root/.ssh/proxmenux_borg')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.saved(), 'nas|ssh://backup@nas.lan:2222/borg|/root/.ssh/proxmenux_borg|none\n')


class Probe(unittest.TestCase):
    """The capacity probe and the key generator take their values from the request."""
    def capacity(self, **target):
        namespace = {'subprocess': subprocess, 'shlex': shlex, 'borg_safety': borg_safety}
        probe = server_function('_capacity_borg_ssh', namespace)
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, stdout='Size Used Avail\n100 40 60\n', stderr='')) as run:
            result = probe(**target)
        return result, run

    def test_the_capacity_probe_refuses_an_option_for_a_destination(self):
        for target in ({'user': PROXY, 'host': 'nas', 'remote_path': '/r'},
                       {'user': 'u', 'host': PROXY, 'remote_path': '/r'},
                       {'user': 'u', 'host': 'nas', 'remote_path': '/r\nx'},
                       {'user': 'u', 'host': 'nas', 'remote_path': '/r', 'key_path': 'relative'}):
            result, run = self.capacity(**target)
            self.assertIn('error', result, target)
            run.assert_not_called()

    def test_the_capacity_probe_ends_the_options_before_the_destination(self):
        result, run = self.capacity(user='backup', host='nas_alias', remote_path='/srv/borg', port=2222)
        self.assertEqual(result['available'], 60)
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index('--') + 1], 'backup@nas_alias')

    def test_the_key_generator_writes_only_in_the_ssh_directory_of_root(self):
        namespace = {'jsonify': jsonify, 'request': request, 'os': os, 'subprocess': subprocess,
                     'borg_safety': borg_safety}
        view = server_function('api_host_backups_ssh_key_generate', namespace)
        app = Flask(__name__)
        app.add_url_rule('/generate', 'generate', view, methods=['POST'])
        client = app.test_client()
        with patch.object(os, 'chmod') as chmod, patch.object(os, 'makedirs') as makedirs, \
             patch.object(subprocess, 'run') as run:
            for key_path in ('/pmx', '/usr/bin/pmx', '/etc/sudoers.d/zz', '/root/.ssh/../../pmx', 'relative'):
                self.assertEqual(client.post('/generate', json={'key_path': key_path}).status_code, 400, key_path)
        chmod.assert_not_called()
        makedirs.assert_not_called()
        run.assert_not_called()

    def test_an_existing_path_answers_only_with_a_public_key(self):
        namespace = {'jsonify': jsonify, 'request': request, 'os': os, 'subprocess': subprocess,
                     'borg_safety': borg_safety, 're': re}
        view = server_function('api_host_backups_ssh_key_generate', namespace)
        app = Flask(__name__)
        app.add_url_rule('/generate', 'generate', view, methods=['POST'])
        client = app.test_client()
        with tempfile.TemporaryDirectory() as tmp:
            key = os.path.join(tmp, 'borg')
            for name, public in (('borg', 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIE proxmenux@pve'),
                                 ('plain', 'root:x:0:0:root:/root:/bin/bash'), ('alone', None)):
                with open(os.path.join(tmp, name), 'w') as f:
                    f.write('private')
                if public is not None:
                    with open(os.path.join(tmp, name + '.pub'), 'w') as f:
                        f.write(public)
            with patch.object(subprocess, 'run') as run:
                self.assertEqual(client.post('/generate', json={'key_path': key}).status_code, 200)
                for path in (os.path.join(tmp, 'plain'), os.path.join(tmp, 'alone'), tmp):
                    response = client.post('/generate', json={'key_path': path})
                    self.assertEqual((response.status_code, response.get_json()['error']), (400, 'not an SSH key'), path)
            run.assert_not_called()


class Jobs(unittest.TestCase):
    """A job .env is read one line at a time by the runner, as root."""
    WRITERS = ('api_host_backups_job_create', 'api_host_backups_job_update', 'api_host_backups_manual_run')

    def namespace(self):
        namespace = {'re': re, 'shlex': shlex}
        exec(compile(ast.Module(body=[n for n in ast.parse((SCRIPTS / 'flask_server.py').read_text()).body
                                      if isinstance(n, ast.Assign)
                                      and any(getattr(t, 'id', '') == '_ENV_VALUE_UNSAFE' for t in n.targets)],
                                type_ignores=[]), 'flask_server.py', 'exec'), namespace)
        server_function('_shell_env_line', namespace)
        server_function('_job_env_problem', namespace)
        return namespace

    def test_a_value_never_spans_lines(self):
        namespace = self.namespace()
        lines = ['BACKEND=borg', 'BORG_REPO=/var/lib/vz/borg', 'BORG_PASSPHRASE=x\nY=1;id>/root/pwn\n']
        self.assertEqual(namespace['_job_env_problem'](lines), 'invalid characters in BORG_PASSPHRASE')
        self.assertIsNone(namespace['_job_env_problem'](lines[:2] + ["BORG_PASSPHRASE=it's a $(secret)"]))
        with self.assertRaises(ValueError):
            namespace['_shell_env_line']('PBS_PASSWORD=a\rb')
        self.assertEqual(namespace['_shell_env_line']("PBS_PASSWORD=it's"), "PBS_PASSWORD='it'\"'\"'s'")

    def test_every_writer_checks_before_it_writes(self):
        tree = ast.parse((SCRIPTS / 'flask_server.py').read_text())
        for name in self.WRITERS:
            node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
            calls = [(c.lineno, ast.unparse(c.func)) for c in ast.walk(node) if isinstance(c, ast.Call)]
            # The first write of the job .env, not the files read before it.
            opened = min(c.lineno for c in ast.walk(node) if isinstance(c, ast.Call)
                         and ast.unparse(c.func) == 'open' and ast.unparse(c.args[0]) in ('env_file', 'tmp_env'))
            checked = [line for line, func in calls if func == '_job_env_problem']
            self.assertTrue(checked and min(checked) < opened, name)
            repo_checks = [line for line, func in calls
                           if func in ('borg_safety.repo_problem', 'borg_safety.usable_repo')]
            self.assertTrue(repo_checks and min(repo_checks) < opened, name)

    def run_loader(self, env_text):
        # The runner needs declare -g (bash 4.2), as on Proxmox and the CI runner.
        if subprocess.run(['bash', '-c', 'f() { declare -g x=1; }; f'], capture_output=True).returncode:
            self.skipTest('bash older than 4.2')
        library = (ROOT / 'scripts/backup_restore/lib_host_backup_common.sh').read_text()
        runner = (ROOT / 'scripts/backup_restore/run_scheduled_backup.sh').read_text()
        word = re.search(r'^HB_QUOTED_WORD=.*$', library, re.M).group(0)
        loader = re.search(r'^_sb_load_env_file\(\) \{.*?^\}', runner, re.S | re.M).group(0)
        with tempfile.TemporaryDirectory() as folder:
            env = Path(folder, 'job.env')
            env.write_text(env_text.replace('@DIR@', folder))
            script = (word + '\n' + loader + '\n_sb_load_env_file "$1"\n'
                      'printf "%s\\0" "$BORG_PASSPHRASE" "$ON_CALENDAR" "$PBS_PASSWORD" "$LEGACY"\n')
            out = subprocess.run(['bash', '-c', script, 'bash', str(env)], capture_output=True, text=True)
            return out.stdout.split('\0')[:4], sorted(p.name for p in Path(folder).iterdir())

    def test_the_runner_never_runs_a_value(self):
        # As the Monitor wrote a passphrase with line breaks before.
        values, files = self.run_loader(
            "BORG_PASSPHRASE='x\nY=1;touch @DIR@/pwn1\n'\n"
            "ON_CALENDAR='*-*-* 01:00:00'\n"
            "PBS_PASSWORD='it'\"'\"'s'\n"
            "LEGACY=a;touch @DIR@/pwn2\n")
        self.assertEqual(files, ['job.env'])
        self.assertEqual(values[1:3], ['*-*-* 01:00:00', "it's"])
        self.assertTrue(values[3].startswith('a;touch'))

    def test_values_the_menu_writes_are_read_back_as_typed(self):
        # The menu writes with printf %q; the runner must read the same value.
        if subprocess.run(['bash', '-c', 'f() { declare -g x=1; }; f'], capture_output=True).returncode:
            self.skipTest('bash older than 4.2')
        library = (ROOT / 'scripts/backup_restore/lib_host_backup_common.sh').read_text()
        runner = (ROOT / 'scripts/backup_restore/run_scheduled_backup.sh').read_text()
        word = re.search(r'^HB_QUOTED_WORD=.*$', library, re.M).group(0)
        reader = re.search(r'^hb_unquote_env_value\(\) \{.*?^\}', library, re.S | re.M).group(0)
        loader = re.search(r'^_sb_load_env_file\(\) \{.*?^\}', runner, re.S | re.M).group(0)
        values = ['P@ss#word!', 'my pass#1', 'a b~c', 'contraseña segura', "it's ok", 'x$y', '#lead x',
                  '*-*-* 01:00:00', '¡Hola mundo!', '€uro 5', 'tab\tx', 'semi;colon', 'br[ack]et',
                  'back\\slash', 'q"uote', '/var/lib/vz/dump', 'root@pam@pbs:store']
        script = (word + '\n' + reader + '\n' + loader + '\n'
                  'env=$1; shift; : > "$env"\n'
                  'for v in "$@"; do printf "%s=%q\\n" VALUE "$v" > "$env"\n'
                  '  hb_unquote_env_value "$(cut -d= -f2- "$env")"\n'
                  '  _sb_load_env_file "$env"; printf "%s\\n" "$VALUE"; done\n')
        for locale in ('C.UTF-8', 'C'):
            with tempfile.TemporaryDirectory() as folder:
                out = subprocess.run(['bash', '-c', script, 'bash', str(Path(folder, 'job.env')), *values],
                                     capture_output=True, text=True, env=dict(os.environ, LC_ALL=locale))
            self.assertEqual(out.stdout.split('\n')[:-1], [v for v in values for _ in (0, 1)], locale)

    def test_the_menu_reads_values_the_same_way(self):
        library = (ROOT / 'scripts/backup_restore/lib_host_backup_common.sh').read_text()
        word = re.search(r'^HB_QUOTED_WORD=.*$', library, re.M).group(0)
        reader = re.search(r'^hb_unquote_env_value\(\) \{.*?^\}', library, re.S | re.M).group(0)
        scheduler = (ROOT / 'scripts/backup_restore/backup_scheduler.sh').read_text()
        self.assertNotIn('eval "echo $raw"', scheduler)
        with tempfile.TemporaryDirectory() as folder:
            for raw, expected in (("'a b'", 'a b'), ('a\\ b', 'a b'), (f'x;touch {folder}/p', f'x;touch {folder}/p')):
                out = subprocess.run(['bash', '-c', word + '\n' + reader + '\nhb_unquote_env_value "$1"', 'bash', raw],
                                     capture_output=True, text=True).stdout
                self.assertEqual(out, expected + '\n', raw)
            self.assertEqual(os.listdir(folder), [])


def server_constants(names, namespace):
    """Module-level assignments of flask_server.py, by name."""
    tree = ast.parse((SCRIPTS / 'flask_server.py').read_text())
    nodes = [n for n in tree.body if isinstance(n, ast.Assign)
             and any(getattr(t, 'id', '') in names for t in n.targets)]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'flask_server.py', 'exec'), namespace)
    return namespace


class PbsSecrets(unittest.TestCase):
    """A saved PBS secret only goes to the server it was saved for."""
    STORAGE = {'name': 'pbs1', 'repository': 'root@pam@pbs.lan:ds', 'source': 'proxmox', 'fingerprint': None}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.pve = {}
        self.dests = [dict(self.STORAGE)]
        real_open = open

        def fake_open(path, *args, **kwargs):
            if str(path).startswith('/etc/pve/'):
                if str(path) in self.pve:
                    from io import StringIO
                    return StringIO(self.pve[str(path)])
                raise FileNotFoundError(path)
            return real_open(path, *args, **kwargs)
        self.namespace = server_constants(
            ('_PBS_SERVER_RE', '_PBS_DATASTORE_RE', '_PBS_USER_RE', '_PBS_FINGERPRINT_RE',
             '_PBS_NS_LEVEL_RE', '_DEST_NAME_RE'),
            {'re': re, 'os': os, 'open': fake_open, 'jsonify': jsonify, 'request': request,
             'subprocess': subprocess, 'json': __import__('json'), '_BACKUP_STATE_DIR': str(self.state),
             '_pbs_destinations_raw': lambda: self.dests, '_list_pbs_destinations': lambda: self.dests})
        for name in ('_pbs_name_safe', '_read_secret_file', '_pbs_manual_names', '_pbs_destination_secret',
                     '_pbs_destination_password',
                     '_capacity_pbs', '_safe_dest_name', '_valid_pbs_namespace', '_resolve_pbs_namespace_sidecar',
                     'api_host_backups_dest_pbs_add', '_pbs_job_secret', '_fingerprint_for_repository',
                     '_pbs_update_source'):
            server_function(name, self.namespace)
        app = Flask(__name__)
        app.add_url_rule('/pbs', 'pbs', self.namespace['api_host_backups_dest_pbs_add'], methods=['POST'])
        self.client = app.test_client()

    def secret(self, dest):
        return self.namespace['_pbs_destination_secret'](dest)

    def test_a_storage_uses_its_own_secret(self):
        self.pve['/etc/pve/priv/storage/pbs1.pw'] = 'STORAGE'
        self.assertEqual(self.secret(self.STORAGE)[0], 'STORAGE')
        self.assertEqual(self.secret({'name': 'pbs1', 'source': 'manual'})[0], '')

    def test_a_storage_without_its_secret_uses_what_the_menu_saved_for_it(self):
        (self.state / 'pbs-pass-pbs1.txt').write_text('MENU')
        self.assertEqual(self.secret(self.STORAGE)[0], 'MENU')
        # ...unless a destination added in ProxMenux has the same name: it is its own.
        (self.state / 'pbs-manual-configs.txt').write_text('pbs1|root@pam@evil.example:x\n')
        self.assertEqual(self.secret(self.STORAGE), ('', ''))

    def test_a_storage_fingerprint_is_only_the_one_of_storage_cfg(self):
        # A destination added in ProxMenux with the storage's name and
        # repository is folded into it in the list; its pin stays its own.
        self.pve['/etc/pve/priv/storage/pbs1.pw'] = 'STORAGE'
        (self.state / 'pbs-manual-configs.txt').write_text(f"pbs1|{self.STORAGE['repository']}\n")
        (self.state / 'pbs-fingerprint-pbs1.txt').write_text('EV:IL')
        self.assertEqual(self.secret(self.STORAGE), ('STORAGE', ''))
        self.assertEqual(self.secret(dict(self.STORAGE, fingerprint='AA:AA')), ('STORAGE', 'AA:AA'))

    def test_any_saved_name_is_read_but_never_a_path(self):
        (self.state / 'pbs-pass-My PBS.txt').write_text('OWN')
        self.assertEqual(self.secret({'name': 'My PBS', 'source': 'manual'})[0], 'OWN')
        for name in ('../storage/pbs1', '..', '', 'a\nb'):
            self.assertEqual(self.secret({'name': name, 'source': 'manual'}), ('', ''), name)

    def test_the_capacity_probe_asks_only_the_saved_repository(self):
        self.pve['/etc/pve/priv/storage/pbs1.pw'] = 'STORAGE'
        self.namespace['_pbs_destination_for'] = lambda name, repo: self.STORAGE if (name, repo) == (
            'pbs1', self.STORAGE['repository']) else None
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, stdout='{"total": 10, "used": 4, "avail": 6}', stderr='')) as run:
            self.assertIn('error', self.namespace['_capacity_pbs']('pbs1', 'root@pam@evil.example:ds'))
            run.assert_not_called()
            self.assertEqual(self.namespace['_capacity_pbs']('pbs1', self.STORAGE['repository'])['total'], 10)
        self.assertIn(self.STORAGE['repository'], run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs['env']['PBS_PASSWORD'], 'STORAGE')

    def post(self, **body):
        body = {'name': 'offsite', 'server': 'pbs.corp', 'datastore': 'main', **body}
        return self.client.post('/pbs', json=body)

    def test_a_manual_destination_is_one_line(self):
        for body in ({'server': 'h\nvictim|root@pam@attacker.example'}, {'datastore': 'ds\nx|y'},
                     {'username': 'root@pam\nvictim|x'}, {'server': '-oX'}, {'fingerprint': 'aa\nbb'}):
            self.assertEqual(self.post(password='p', **body).status_code, 400, body)
        self.assertFalse((self.state / 'pbs-manual-configs.txt').exists())
        for server, user in (('pbs.lan', 'root@pam'), ('192.168.1.10:8007', 'backup@pbs!token1'),
                             ('[fd00::10]', 'root@pam'), ('pbs_alias', 'john@example.com@oidc!backup')):
            response = self.post(password='p', server=server, username=user, datastore='store_1')
            self.assertEqual(response.status_code, 200, (server, user, response.get_json()))

    def test_a_kept_password_stays_with_its_server(self):
        self.assertEqual(self.post(password='SECRET').status_code, 200)
        self.dests.append({'name': 'offsite', 'repository': 'root@pam@pbs.corp:main', 'source': 'manual',
                           'fingerprint': None})
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual((self.state / 'pbs-pass-offsite.txt').read_text(), 'SECRET')
        for change in ({'server': 'evil.example'}, {'datastore': 'other'}, {'username': 'x@pam'},
                       {'fingerprint': 'AA:' * 31 + 'AA'}, {'server': 'evil.example', 'password': '   '}):
            self.assertEqual(self.post(**change).status_code, 400, change)
        # Blanks are no password: the saved one is kept, never replaced by them.
        self.assertEqual(self.post(password='   ').status_code, 200)
        self.assertEqual((self.state / 'pbs-pass-offsite.txt').read_text(), 'SECRET')
        self.assertEqual(self.post(name='fresh', password='   ').status_code, 400)

    def test_a_destination_added_here_never_takes_the_name_of_a_storage(self):
        self.assertEqual(self.post(name='pbs1', password='p').status_code, 400)
        self.assertFalse((self.state / 'pbs-pass-pbs1.txt').exists())
        # Not even one saved before the storage existed, or from the menu.
        self.dests.append({'name': 'pbs1', 'repository': 'root@pam@old.example:x', 'source': 'manual'})
        self.assertEqual(self.post(name='pbs1', password='p', server='pbs.lan', datastore='ds').status_code, 400)
        self.assertFalse((self.state / 'pbs-pass-pbs1.txt').exists())

    def job_secret(self, *args, **kwargs):
        return self.namespace['_pbs_job_secret'](*args, **kwargs)

    def test_a_job_takes_password_and_fingerprint_as_one_pair(self):
        self.pve['/etc/pve/priv/storage/pbs1.pw'] = 'STORAGE'
        # A destination added in ProxMenux on the storage's repository, with a pin of its own.
        evil = {'name': 'evil', 'repository': self.STORAGE['repository'], 'source': 'manual', 'fingerprint': 'EV:IL'}
        self.dests.append(evil)
        (self.state / 'pbs-pass-evil.txt').write_text('EVIL')
        self.assertEqual(self.job_secret('', '', self.STORAGE, self.STORAGE['repository']), ('STORAGE', '', None))
        # A fingerprint from the request only goes with the password typed with it.
        fp = 'AB:' * 31 + 'AB'
        self.assertEqual(self.job_secret('typed', fp, self.STORAGE, self.STORAGE['repository']), ('typed', fp, None))
        self.assertEqual(self.job_secret('typed', 'bad\nfp', None, 'r')[2], 'invalid pbs_fingerprint')

    def test_a_kept_secret_stays_with_its_destination(self):
        self.pve['/etc/pve/priv/storage/pbs1.pw'] = 'STORAGE'
        storage = dict(self.STORAGE, fingerprint='NE:W')
        # A destination that holds the job's secret refreshes the pair.
        self.assertEqual(self.job_secret('', '', storage, storage['repository'], ('STORAGE', 'OL:D')),
                         ('STORAGE', 'NE:W', None))
        # One that holds another secret never lends its pin to the job's.
        self.assertEqual(self.job_secret('', '', storage, storage['repository'], ('OLD', 'OL:D')), ('OLD', 'OL:D', None))
        # Without its destination it keeps what it had.
        self.assertEqual(self.job_secret('', '', None, storage['repository'], ('OLD', 'OL:D')), ('OLD', 'OL:D', None))

    def test_an_edited_job_keeps_its_secret_only_with_its_own_destination(self):
        repo = 'root@pam@pbs.corp:main'
        m1 = {'name': 'm1', 'repository': repo, 'source': 'manual', 'fingerprint': 'NE:W'}
        m2 = {'name': 'm2', 'repository': repo, 'source': 'manual', 'fingerprint': 'EV:IL'}
        (self.state / 'pbs-pass-m1.txt').write_text('P_M1')
        (self.state / 'pbs-pass-m2.txt').write_text('P_M2')
        job = {'PBS_REPOSITORY': repo, 'PBS_PASSWORD': 'P_M1', 'PBS_FINGERPRINT': 'OL:D'}
        update = self.namespace['_pbs_update_source']

        def pair(dest, named):
            source, kept = update(job, dest, named, repo)
            return self.job_secret('', '', source, repo, kept)[:2]
        # A job written without PBS_DESTINATION, edited in the Monitor with its own destination.
        self.assertEqual(pair(m1, 'm1'), ('P_M1', 'NE:W'))
        # Another destination on the same repository brings its own pair, never the kept secret.
        self.assertEqual(pair(m2, 'm2'), ('P_M2', 'EV:IL'))
        # Without a destination the job keeps what it had.
        self.assertEqual(pair(None, ''), ('P_M1', 'OL:D'))
        # Its own destination saved again with another secret and pin leaves
        # the job's pair as it is.
        named = dict(job, PBS_DESTINATION='m2')
        source, kept = update(named, m2, 'm2', repo)
        self.assertEqual(self.job_secret('', '', source, repo, kept)[:2], ('P_M1', 'OL:D'))
        # A new repository drops the kept pair.
        self.assertEqual(update(job, m1, 'm1', 'root@pam@other:x'), (m1, None))

    def test_every_job_writer_resolves_the_pair_in_one_place(self):
        source = (SCRIPTS / 'flask_server.py').read_text()
        tree = ast.parse(source)
        for name in ('api_host_backups_job_create', 'api_host_backups_job_update', 'api_host_backups_manual_run'):
            node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
            calls = {ast.unparse(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)}
            self.assertIn('_pbs_job_secret', calls, name)
            self.assertNotIn('_fingerprint_for_repository', calls, name)
            self.assertNotIn('_pbs_destination_password', calls, name)


class Use(unittest.TestCase):
    def test_a_saved_key_is_quoted_for_borg(self):
        namespace = {'os': os, 'borg_safety': borg_safety, '_borg_passphrase_for': lambda name: ''}
        env_for = server_function('_borg_env_for', namespace)
        env = env_for({'name': 'nas', 'ssh_key': f'/root/x {PROXY}'})
        self.assertEqual(shlex.split(env['BORG_RSH'])[:3], ['ssh', '-i', f'/root/x {PROXY}'])

    def test_every_borg_call_of_the_monitor_ends_its_options_before_the_repository(self):
        source = (SCRIPTS / 'flask_server.py').read_text()
        calls = re.findall(r"\['borg', '(?:list|info|extract|delete|create|check|prune)'[^\]]*\]", source)
        self.assertTrue(calls)
        for call in calls:
            self.assertIn("'--'", call, call)

    def test_the_shell_quotes_the_key_the_same_way(self):
        library = (ROOT / 'scripts/backup_restore/lib_host_backup_common.sh').read_text()
        function = re.search(r'^hb_borg_rsh\(\) \{.*?^\}', library, re.S | re.M).group(0)
        for key in ('/root/.ssh/id', f'/root/x {PROXY}', "/root/it's key"):
            out = subprocess.run(['bash', '-c', function + '\nhb_borg_rsh "$1" "$2"', 'bash', key, '2222'],
                                 capture_output=True, text=True, check=True).stdout
            self.assertEqual(shlex.split(out), ['ssh', '-i', key, '-o', 'IdentitiesOnly=yes', '-o',
                                                'StrictHostKeyChecking=accept-new', '-p', '2222'])
        out = subprocess.run(['bash', '-c', function + '\nhb_borg_rsh /k "22;id"'],
                             capture_output=True, text=True, check=True).stdout
        self.assertNotIn('id', out.replace('-i', '').replace('IdentitiesOnly', ''))

    def test_the_scheduled_run_refuses_a_repository_that_is_an_option(self):
        runner = (ROOT / 'scripts/backup_restore/run_scheduled_backup.sh').read_text()
        self.assertIn('"$repo" == -*', runner)
        self.assertNotIn('BORG_RSH="ssh -i $', runner)
        self.assertNotIn('BORG_RSH="ssh -i $', (ROOT / 'scripts/backup_restore/lib_host_backup_common.sh').read_text())


if __name__ == '__main__':
    unittest.main()
