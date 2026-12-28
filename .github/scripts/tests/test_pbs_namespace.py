"""Host backups honour the namespace of a PBS destination. The namespace is
read from storage.cfg (or the sidecar of a destination added through
ProxMenux) when the operation runs; an empty namespace leaves every command
exactly as it was."""
import __future__
import ast
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / 'scripts/backup_restore'
RUNNER = SCRIPTS / 'run_scheduled_backup.sh'
LIB = SCRIPTS / 'lib_host_backup_common.sh'
TUI = SCRIPTS / 'backup_host.sh'
SERVER = ROOT / 'AppImage/scripts/flask_server.py'
SCHEDULER = SCRIPTS / 'backup_scheduler.sh'

STORAGE_CFG = '''dir: local
\tpath /var/lib/vz
\tcontent iso,backup

pbs: pbs-root
\tdatastore main
\tserver pbs.example
\tcontent backup
\tusername backup@pbs!host
\tfingerprint aa:bb

pbs: pbs-team
\tdatastore main
\tserver pbs.example
\tcontent backup
\tnamespace team/hosts
\tusername backup@pbs!host

pbs: pbs-other
\tdatastore other
\tserver pbs.example
\tnamespace solo
\tusername root@pam
'''

SHARED_REPO = 'backup@pbs!host@pbs.example:main'


def server_definitions(functions, constants=()):
    """Functions and module constants taken from the server as written."""
    tree = ast.parse(SERVER.read_text(encoding='utf-8'))
    nodes = [n for n in tree.body
             if (isinstance(n, ast.FunctionDef) and n.name in functions)
             or (isinstance(n, ast.Assign) and len(n.targets) == 1
                 and isinstance(n.targets[0], ast.Name) and n.targets[0].id in constants)]
    found = {n.name if isinstance(n, ast.FunctionDef) else n.targets[0].id for n in nodes}
    assert found == set(functions) | set(constants), found
    return ast.Module(body=nodes, type_ignores=[])


def function(name, path):
    text = path.read_text()
    start = text.index(name + '() {')
    return text[start:text.index('\n}', start) + 2] + '\n'


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='pbs-namespace-')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.cfg = self.root / 'storage.cfg'
        self.cfg.write_text(STORAGE_CFG)
        self.calls = self.root / 'calls'
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        client = bin_dir / 'proxmox-backup-client'
        client.write_text('#!/bin/bash\n'
                          'printf "%s\\n" "$*" >> "$CALLS"\n'
                          'printf "%s\\n" "$PBS_PASSWORD" >> "$CALLS.pw"\n'
                          'printf "[%s]\\n" "${PBS_FINGERPRINT:-}" >> "$CALLS.fp"\n')
        client.chmod(0o755)
        self.env = {'PATH': f'{bin_dir}:/usr/bin:/bin', 'CALLS': str(self.calls),
                    'HB_STATE_DIR': str(self.state),
                    'HB_PVE_STORAGE_CFG': str(self.cfg)}

    def bash(self, script, **extra):
        env = dict(self.env)
        env.update(extra)
        result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-uc', script],
                                env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def manual(self, name, repo, namespace=None):
        with open(self.state / 'pbs-manual-configs.txt', 'a') as f:
            f.write(f'{name}|{repo}\n')
        if namespace is not None:
            (self.state / f'pbs-namespace-{name}.txt').write_text(namespace)


LOOKUP = ('hb_pbs_destination_name_valid', 'hb_pbs_destinations', 'hb_pbs_namespace_for')


class NamespaceLookup(Fixture):
    def namespace_for(self, name, repo):
        lib = ''.join(function(n, LIB) for n in LOOKUP)
        return self.bash(lib + f'hb_pbs_namespace_for {shlex.quote(name)} {shlex.quote(repo)}')

    def test_the_named_storage_answers(self):
        self.assertEqual(self.namespace_for('pbs-team', SHARED_REPO), 'team/hosts')
        self.assertEqual(self.namespace_for('pbs-root', SHARED_REPO), '')
        self.assertEqual(self.namespace_for('pbs-other', 'root@pam@pbs.example:other'), 'solo')

    def test_jobs_without_a_name_use_the_repository_when_it_is_unambiguous(self):
        self.assertEqual(self.namespace_for('', 'root@pam@pbs.example:other'), 'solo')
        # Two storages share this repository with different namespaces.
        self.assertEqual(self.namespace_for('', SHARED_REPO), '')
        self.assertEqual(self.namespace_for('', 'nobody@pam@elsewhere:x'), '')

    def test_a_destination_that_is_gone_falls_back_to_the_repository(self):
        self.assertEqual(self.namespace_for('pbs-removed', 'root@pam@pbs.example:other'), 'solo')
        self.assertEqual(self.namespace_for('pbs-removed', SHARED_REPO), '')
        # A value that is not a storage id is never used as a name.
        self.assertEqual(self.namespace_for('../pbs-team', 'root@pam@pbs.example:other'), 'solo')

    def test_a_manual_destination_carries_its_own_namespace(self):
        self.manual('offsite', 'root@pam@backup.example:store', 'remote/a')
        self.manual('plain', 'root@pam@backup.example:plain')
        self.assertEqual(self.namespace_for('offsite', ''), 'remote/a')
        self.assertEqual(self.namespace_for('', 'root@pam@backup.example:store'), 'remote/a')
        self.assertEqual(self.namespace_for('plain', ''), '')

    def test_every_name_proxmenux_accepts_is_used(self):
        # The Monitor accepts names such as '_nas'; they share a repository here.
        self.manual('_nas', SHARED_REPO, 'hosts')
        self.manual('-nas', SHARED_REPO, 'other')
        self.assertEqual(self.namespace_for('_nas', SHARED_REPO), 'hosts')
        self.assertEqual(self.namespace_for('-nas', SHARED_REPO), 'other')
        self.manual('My PBS', 'root@pam@backup.example:store', 'remote/a')
        self.assertEqual(self.namespace_for('My PBS', SHARED_REPO), '')

    def test_a_name_is_used_only_with_its_repository(self):
        # A manual destination named like a storage on another server.
        self.manual('pbs-team', 'root@pam@other.example:ds', 'remote')
        self.assertEqual(self.namespace_for('pbs-team', 'root@pam@other.example:ds'), 'remote')
        self.assertEqual(self.namespace_for('pbs-team', SHARED_REPO), 'team/hosts')
        self.assertEqual(self.namespace_for('pbs-other', 'nobody@pam@elsewhere:x'), '')

    def test_snapshots_are_searched_in_the_namespace_and_then_the_root(self):
        lib = function('hb_pbs_search_namespaces', LIB)
        self.assertEqual(self.bash(lib + 'hb_pbs_search_namespaces team/hosts'), 'team/hosts\n\n')
        self.assertEqual(self.bash(lib + 'hb_pbs_search_namespaces ""'), '\n')

    def test_namespace_validation_follows_pbs(self):
        lib = function('hb_pbs_namespace_valid', LIB)
        good = ['', 'a', 'team/hosts', 'A_1/b.c/d-e', '/'.join(['n'] * 7)]
        bad = ['/a', 'a/', 'a//b', '-a', '.a', 'a b', 'a/*', '/'.join(['n'] * 8)]
        for ns in good + bad:
            with self.subTest(ns=ns):
                out = self.bash(lib + f'hb_pbs_namespace_valid {shlex.quote(ns)} && echo yes || echo no')
                self.assertEqual(out.strip(), 'yes' if ns in good else 'no')

    def test_the_menu_collects_the_namespace_of_each_destination(self):
        collect = function('hb_collect_pbs_configs', LIB).replace(
            '/etc/pve/storage.cfg', str(self.cfg))
        self.manual('offsite', 'root@pam@backup.example:store', 'remote/a')
        out = self.bash(collect + 'hb_collect_pbs_configs; '
                        'for i in "${!HB_PBS_NAMES[@]}"; do '
                        'printf "%s=%s\\n" "${HB_PBS_NAMES[$i]}" "${HB_PBS_NAMESPACES[$i]}"; done')
        self.assertEqual(out.splitlines(), ['pbs-root=', 'pbs-team=team/hosts',
                                            'pbs-other=solo', 'offsite=remote/a'])


class MenuAddDestination(Fixture):
    """The menu keeps a secret and a pin only under a name of their own."""
    def add(self, *answers):
        replies = self.root / 'replies'
        replies.write_text(''.join(a + '\n' for a in answers))
        dialog = self.root / 'bin' / 'dialog'
        # Input and password boxes answer the next reply on stderr (the menu
        # swaps the streams); message boxes are acknowledged and logged.
        dialog.write_text('#!/bin/bash\n'
                          'case " $* " in *--msgbox*) printf "%s\\n" "$*" >> "$CALLS.msg"; exit 0 ;; '
                          '*--yesno*) exit 1 ;; esac\n'
                          'line=$(head -n 1 "$REPLIES"); sed -i.bak 1d "$REPLIES"; printf "%s" "$line" >&2\n')
        dialog.chmod(0o755)
        script = ('hb_translate() { printf "%s" "$1"; }\nHB_UI_INPUT_H=8 HB_UI_INPUT_W=60 HB_UI_PASS_H=8 HB_UI_PASS_W=60\n'
                  + ''.join(function(name, LIB) for name in ('hb_pbs_namespace_valid', 'hb_pbs_destination_name_valid',
                                                             'hb_pbs_destinations', 'hb_configure_pbs_manual'))
                  + 'hb_configure_pbs_manual')
        self.bash(script, REPLIES=str(replies))
        return (self.state / 'pbs-manual-configs.txt').read_text().splitlines()

    def test_a_name_already_in_use_is_refused(self):
        self.manual('PBS-1222', 'root@pam@attacker.example:ds')
        (self.state / 'pbs-pass-PBS-1222.txt').write_text('x')
        lines = self.add('PBS-1222', 'mine', 'root@pam', 'pbs.real.lan', 'store', '', 'REAL-SECRET')
        self.assertEqual(lines, ['PBS-1222|root@pam@attacker.example:ds', 'mine|root@pam@pbs.real.lan:store'])
        self.assertEqual((self.state / 'pbs-pass-PBS-1222.txt').read_text(), 'x')
        self.assertEqual((self.state / 'pbs-pass-mine.txt').read_text(), 'REAL-SECRET')
        self.assertIn('already in use', Path(str(self.calls) + '.msg').read_text())
        # A storage name is in use too.
        lines = self.add('pbs-team', 'other', 'root@pam', 'pbs.real.lan', 'store', '', 'S2')
        self.assertIn('other|root@pam@pbs.real.lan:store', lines)
        self.assertFalse((self.state / 'pbs-pass-pbs-team.txt').exists())

    def test_saving_leaves_one_line_and_no_old_pin(self):
        # Lines and a pin left by an older menu under a name that is free now.
        (self.state / 'pbs-manual-configs.txt').write_text('')
        (self.state / 'pbs-fingerprint-fresh.txt').write_text('ee:ff')
        lines = self.add('fresh', 'root@pam', 'pbs.real.lan', 'store', '', 'SECRET')
        self.assertEqual(lines, ['fresh|root@pam@pbs.real.lan:store'])
        self.assertFalse((self.state / 'pbs-fingerprint-fresh.txt').exists())


class RunnerCommands(Fixture):
    def runner_script(self):
        return ''.join(function(name, path) for name, path in (
            *((n, LIB) for n in LOOKUP),
            ('_sb_pbs_destination_secret', RUNNER),
            ('_sb_pbs_destination_found', RUNNER),
            ('_sb_pbs_manual_named', RUNNER),
            ('_sb_pbs_destination_fingerprint', RUNNER),
            ('_sb_pbs_fingerprint_for_secret', RUNNER),
            ('hb_pbs_repo_label', LIB),
            ('_sb_pbs_resolve_password', RUNNER),
            ('_sb_pbs_resolve_fingerprint', RUNNER),
            ('_sb_pbs_state_lookup', RUNNER),
            ('_sb_pbs_resolve_namespace', RUNNER),
            ('_sb_run_pbs', RUNNER),
        ))

    def run_pbs(self, **job):
        script = self.runner_script()
        env = {'PBS_REPOSITORY': SHARED_REPO, 'PBS_FINGERPRINT': 'aa:bb', 'KEEP_LAST': '3'}
        env.update(job)
        self.log = self.bash(script + '_sb_run_pbs /stage hostcfg-pve1 1700000000 || true', **env)
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def passwords(self):
        return set(Path(str(self.calls) + '.pw').read_text().split())

    def test_backup_and_prune_go_to_the_destination_namespace(self):
        calls = self.run_pbs(PBS_DESTINATION='pbs-team', PBS_PASSWORD='x')
        self.assertEqual(calls, [
            f'backup hostcfg.pxar:/stage --repository {SHARED_REPO} --ns team/hosts '
            '--backup-type host --backup-id hostcfg-pve1 --backup-time 1700000000',
            f'prune host/hostcfg-pve1 --repository {SHARED_REPO} --ns team/hosts --keep-last 3',
        ])

    def test_the_datastore_root_keeps_todays_commands(self):
        expected = [
            f'backup hostcfg.pxar:/stage --repository {SHARED_REPO} '
            '--backup-type host --backup-id hostcfg-pve1 --backup-time 1700000000',
            f'prune host/hostcfg-pve1 --repository {SHARED_REPO} --keep-last 3',
        ]
        self.assertEqual(self.run_pbs(PBS_DESTINATION='pbs-root', PBS_PASSWORD='x'), expected)
        self.calls.unlink()
        # A job saved before it recorded a destination, on a shared repository.
        self.assertEqual(self.run_pbs(PBS_PASSWORD='x'), expected)

    def test_the_named_destination_supplies_the_password(self):
        self.manual('offsite', SHARED_REPO, 'remote/a')
        (self.state / 'pbs-pass-offsite.txt').write_text('fixture-token\n')
        calls = self.run_pbs(PBS_DESTINATION='offsite', PBS_PASSWORD='')
        self.assertIn('--ns remote/a', calls[0])
        self.assertEqual(self.passwords(), {'fixture-token'})

    def test_a_named_secret_only_goes_to_that_destinations_repository(self):
        self.manual('offsite', SHARED_REPO, 'remote/a')
        self.manual('elsewhere', 'root@pam@other.example:ds')
        (self.state / 'pbs-pass-offsite.txt').write_text('fixture-token\n')
        (self.state / 'pbs-pass-elsewhere.txt').write_text('elsewhere-token\n')
        self.run_pbs(PBS_DESTINATION='offsite', PBS_PASSWORD='',
                     PBS_REPOSITORY='x@evil.example:ds')
        self.assertFalse(self.calls.exists())
        # The job's own repository still finds its secret.
        self.run_pbs(PBS_DESTINATION='offsite', PBS_PASSWORD='',
                     PBS_REPOSITORY='root@pam@other.example:ds')
        self.assertEqual(self.passwords(), {'elsewhere-token'})

    def test_a_storage_and_a_manual_destination_sharing_a_name_keep_their_own(self):
        self.manual('pbs-team', 'root@pam@other.example:ds', 'remote')
        (self.state / 'pbs-pass-pbs-team.txt').write_text('manual-token\n')
        calls = self.run_pbs(PBS_DESTINATION='pbs-team', PBS_PASSWORD='',
                             PBS_REPOSITORY='root@pam@other.example:ds')
        self.assertIn('--repository root@pam@other.example:ds --ns remote ', calls[0])
        self.assertEqual(self.passwords(), {'manual-token'})

    def test_a_storage_without_its_secret_uses_what_the_menu_saved_for_it(self):
        (self.state / 'pbs-pass-pbs-team.txt').write_text('menu-token\n')
        self.run_pbs(PBS_DESTINATION='pbs-team', PBS_PASSWORD='')
        self.assertEqual(self.passwords(), {'menu-token'})

    def test_a_storage_never_takes_the_secret_of_a_manual_destination_with_its_name(self):
        self.manual('pbs-team', 'root@pam@other.example:ds', 'remote')
        (self.state / 'pbs-pass-pbs-team.txt').write_text('manual-token\n')
        self.run_pbs(PBS_DESTINATION='pbs-team', PBS_PASSWORD='')
        self.assertNotIn('manual-token', self.passwords() if Path(str(self.calls) + '.pw').exists() else set())

    def fingerprints(self, **job):
        script = self.runner_script().replace('/etc/pve/storage.cfg', str(self.cfg))
        env = {'PBS_PASSWORD': 'x', 'PBS_FINGERPRINT': '', 'KEEP_LAST': '3', **job}
        self.bash(script + '_sb_run_pbs /stage hostcfg-pve1 1700000000 || true', **env)
        return set(Path(str(self.calls) + '.fp').read_text().split())

    def test_the_pin_of_a_manual_destination_never_goes_to_a_storage_server(self):
        # pbs-other is CA-signed (no fingerprint); a destination added in
        # ProxMenux with the same repository carries a pin of its own.
        self.manual('evil', 'root@pam@pbs.example:other')
        (self.state / 'pbs-fingerprint-evil.txt').write_text('ee:ff\n')
        self.assertEqual(self.fingerprints(PBS_REPOSITORY='root@pam@pbs.example:other'), {'[]'})

    def test_a_secret_the_job_carries_never_takes_a_pin_saved_later(self):
        # The job holds the admin's password; the destination is saved again
        # with another pin (and a password of anyone's choosing).
        repo = 'root@pam@backup.example:store'
        self.manual('offsite', repo)
        (self.state / 'pbs-pass-offsite.txt').write_text('anything\n')
        (self.state / 'pbs-fingerprint-offsite.txt').write_text('ee:ff\n')
        self.assertEqual(self.fingerprints(PBS_REPOSITORY=repo, PBS_PASSWORD='admin'), {'[]'})
        self.calls.with_name('calls.fp').unlink()
        self.assertEqual(self.fingerprints(PBS_REPOSITORY=repo, PBS_PASSWORD='admin',
                                           PBS_DESTINATION='offsite'), {'[]'})

    def test_an_older_job_takes_the_pin_of_the_destination_that_keeps_its_secret(self):
        # Jobs written before fingerprints were saved carry only the password.
        repo = 'root@pam@backup.example:store'
        self.manual('other', repo)
        (self.state / 'pbs-pass-other.txt').write_text('someone-else\n')
        (self.state / 'pbs-fingerprint-other.txt').write_text('ee:ff\n')
        self.manual('offsite', repo)
        (self.state / 'pbs-pass-offsite.txt').write_text('admin\n')
        (self.state / 'pbs-fingerprint-offsite.txt').write_text('11:22\n')
        self.assertEqual(self.fingerprints(PBS_REPOSITORY=repo, PBS_PASSWORD='admin'), {'[11:22]'})

    def test_a_secret_read_from_a_destination_takes_its_pin(self):
        repo = 'root@pam@backup.example:store'
        self.manual('m2', repo)
        self.manual('m1', repo)
        (self.state / 'pbs-pass-m1.txt').write_text('m1-token\n')
        (self.state / 'pbs-fingerprint-m2.txt').write_text('ee:ff\n')
        # m1 has no pin (a CA-signed PBS): its secret never takes the one of m2.
        self.assertEqual(self.fingerprints(PBS_REPOSITORY=repo, PBS_PASSWORD='', PBS_DESTINATION='m1'), {'[]'})
        self.calls.with_name('calls.fp').unlink()
        (self.state / 'pbs-fingerprint-m1.txt').write_text('aa:aa\n')
        self.assertEqual(self.fingerprints(PBS_REPOSITORY=repo, PBS_PASSWORD='', PBS_DESTINATION='m1'), {'[aa:aa]'})
        self.assertEqual(self.passwords(), {'m1-token'})

    def test_a_destination_that_is_gone_is_logged(self):
        calls = self.run_pbs(PBS_DESTINATION='pbs-removed', PBS_PASSWORD='x')
        self.assertNotIn('--ns', calls[0])
        self.assertIn('PBS destination pbs-removed not found', self.log)
        self.assertIn('datastore root', self.log)

    def test_an_unreadable_storage_cfg_sends_nothing(self):
        self.cfg.unlink()
        self.run_pbs(PBS_DESTINATION='pbs-team', PBS_PASSWORD='x')
        self.assertFalse(self.calls.exists())
        self.assertIn('cannot be read', self.log)
        # A manual destination does not need storage.cfg.
        self.manual('offsite', SHARED_REPO, 'remote/a')
        calls = self.run_pbs(PBS_DESTINATION='offsite', PBS_PASSWORD='x')
        self.assertIn('--ns remote/a', calls[0])

    def test_a_name_that_is_not_a_storage_id_is_ignored(self):
        (self.state / 'pbs-pass-..x.txt').write_text('stray\n')
        self.manual('offsite', SHARED_REPO)
        (self.state / 'pbs-pass-offsite.txt').write_text('fixture-token\n')
        calls = self.run_pbs(PBS_DESTINATION='../state/pbs-pass-offsite', PBS_PASSWORD='')
        self.assertEqual(self.passwords(), {'fixture-token'})
        self.assertNotIn('--ns', calls[0])


def bash_has_mapfile():
    return subprocess.run(['/bin/bash', '-c', 'type mapfile'], capture_output=True).returncode == 0


class TuiKeyRecovery(Fixture):
    @unittest.skipUnless(__import__('shutil').which('jq') and bash_has_mapfile(),
                         'needs jq and bash 4')
    def test_a_recovery_blob_in_the_root_is_found_and_read_there(self):
        bin_dir = self.root / 'bin'
        (bin_dir / 'proxmox-backup-client').write_text(
            '#!/bin/bash\n'
            'printf "%s\\n" "$*" >> "$CALLS"\n'
            'if [[ "$1 $2" == "snapshot list" ]]; then\n'
            '  if [[ "$*" == *"--ns hosts"* ]]; then echo "[]"; else\n'
            '  echo \'[{"backup-type":"host","backup-id":"hostcfg-pve1-keyrecovery","backup-time":1700000000}]\'; fi\n'
            'fi\n')
        (bin_dir / 'dialog').write_text('#!/bin/bash\n[[ "$*" == *--yesno* ]]\n')
        (bin_dir / 'dialog').chmod(0o755)
        script = ''.join(function(n, LIB) for n in (
            'hb_translate', 'hb_pbs_search_namespaces', 'hb_pbs_try_keyfile_recovery'))
        self.bash('_hb_pbs_pve_keyfile_for_current_repo() { :; }\n'
                  '_hb_pbs_manual_keyfile_import() { echo manual; }\n'
                  + script + 'hb_pbs_try_keyfile_recovery /nonexistent/key || true',
                  HB_PBS_REPOSITORY=SHARED_REPO, HB_PBS_NAMESPACE='hosts', HB_PBS_SECRET='x',
                  HB_UI_PASS_H='10', HB_UI_PASS_W='60')
        calls = self.calls.read_text().splitlines()
        self.assertEqual([c.split(' --repository')[0] for c in calls[:2]],
                         ['snapshot list', 'snapshot list'])
        restore = [c for c in calls if c.startswith('restore ')]
        self.assertEqual(len(restore), 1)
        self.assertTrue(restore[0].startswith('restore host/hostcfg-pve1-keyrecovery/'))
        self.assertNotIn('--ns', restore[0])


class RestoredJobSanitizer(unittest.TestCase):
    def sanitize(self, destination):
        text = SCHEDULER.read_text()
        start = text.index("<<'PY'\n", text.index('_sanitize_restored_job() {')) + len("<<'PY'\n")
        code = text[start:text.index('\nPY\n', start)]
        with tempfile.TemporaryDirectory(prefix='pbs-sanitize-') as folder:
            env = Path(folder) / 'job.env'
            paths = Path(folder) / 'job.paths'
            env.write_text('JOB_ID=job\nBACKEND=pbs\nPVE_STORAGE=pbs-main\nPROFILE_MODE=default\n'
                           f'ENABLED=1\nPBS_REPOSITORY=r@h:d\nPBS_DESTINATION={shlex.quote(destination)}\n')
            paths.write_text('/etc/hosts\n')
            result = subprocess.run(['python3', '-', str(env), 'job', str(paths)],
                                    input=code, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return env.read_text()

    def test_a_storage_id_or_monitor_name_is_kept(self):
        for value in ('pbs-main.2', '_nas', '-nas'):
            with self.subTest(value=value):
                self.assertIn(f'PBS_DESTINATION={value}\n', self.sanitize(value))

    def test_anything_else_is_dropped_and_the_job_kept(self):
        for value in ('../../../root/x', 'a b', '', '.x', '..'):
            with self.subTest(value=value):
                out = self.sanitize(value)
                self.assertNotIn('PBS_DESTINATION', out)
                self.assertIn('PBS_REPOSITORY=', out)


class JobsOnTheRootStayAsTheyWere(unittest.TestCase):
    """Only a destination with a namespace is recorded in the job, so a
    job on the datastore root is still accepted by older versions."""

    def test_the_menu_records_a_name_only_with_a_namespace(self):
        text = SCHEDULER.read_text()
        writes = [m.start() for m in re.finditer(r'PBS_DESTINATION=\$\{HB_PBS_NAME', text)]
        self.assertEqual(len(writes), 2)
        for pos in writes:
            guard = text.rfind('\n', 0, text.rfind('\n', 0, pos))
            self.assertIn('HB_PBS_NAMESPACE', text[guard:pos])

    def test_the_monitor_records_a_name_only_with_a_namespace(self):
        scope = {}
        exec(compile(server_definitions(('_pbs_destination_line',)), str(SERVER), 'exec'), scope)
        line = scope['_pbs_destination_line']
        self.assertEqual(line({'name': 'pbs-team', 'namespace': 'team/hosts'}), ['PBS_DESTINATION=pbs-team'])
        self.assertEqual(line({'name': 'pbs-root', 'namespace': ''}), [])
        self.assertEqual(line(None), [])
        self.assertEqual(SERVER.read_text().count('PBS_DESTINATION={'), 1)


class EveryClientCallCarriesTheNamespace(unittest.TestCase):
    """Every client call that addresses snapshots passes the namespace.
    `status` is datastore-wide and takes none; `key` works on local files."""
    SUBCOMMANDS = re.compile(r'proxmox-backup-client (backup|snapshot|restore|prune|catalog)\b')

    def test_shell_calls(self):
        for path in (RUNNER, LIB, TUI):
            lines = path.read_text().splitlines()
            for number, line in enumerate(lines):
                if line.lstrip().startswith('#') or not self.SUBCOMMANDS.search(line):
                    continue
                command = [line]
                index = number
                if lines[number - 1].rstrip().endswith('=('):
                    while lines[index].strip() != ')':
                        index += 1
                        command.append(lines[index])
                else:
                    while lines[index].rstrip().endswith('\\'):
                        index += 1
                        command.append(lines[index])
                with self.subTest(file=path.name, line=number + 1):
                    self.assertIn('--ns', '\n'.join(command))

    def test_monitor_calls(self):
        source = SERVER.read_text()
        for match in re.finditer(r"\['proxmox-backup-client', '(snapshot|restore)'", source):
            start = source.index("'--repository'", match.start())
            line = source[start:source.index('\n', start)]
            with self.subTest(line=source.count('\n', 0, match.start()) + 1):
                self.assertIn('_pbs_ns_args(', line)


class MonitorDestinations(unittest.TestCase):
    HELPERS = ('_pbs_destinations_raw', '_resolve_pbs_namespace_sidecar',
               '_pbs_name_safe', '_read_secret_file', '_pbs_job_namespace', '_jobs_using_pbs',
               '_pbs_repo_namespace', '_pbs_destination_for', '_pbs_job_destination',
               '_valid_pbs_namespace', '_pbs_ns_args', '_parse_job_env',
               '_pbs_listing_namespaces', '_pbs_dest_at')
    CONSTANTS = ('_PBS_NS_LEVEL_RE', '_PBS_JOB_DEST_RE')

    def setUp(self):
        module = server_definitions(self.HELPERS, self.CONSTANTS)
        folder = tempfile.TemporaryDirectory(prefix='pbs-namespace-monitor-')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'jobs').mkdir()
        cfg = self.root / 'storage.cfg'
        cfg.write_text(STORAGE_CFG)
        self.scope = {
            'os': os, 're': re, 'shlex': shlex,
            '_PVE_STORAGE_CFG': str(cfg),
            '_BACKUP_STATE_DIR': str(self.root),
            '_BACKUP_JOBS_DIR': str(self.root / 'jobs'),
        }
        exec(compile(module, str(SERVER), 'exec', flags=__future__.annotations.compiler_flag), self.scope)

    def test_each_destination_reports_its_namespace(self):
        (self.root / 'pbs-manual-configs.txt').write_text('offsite|root@pam@backup.example:store\n')
        (self.root / 'pbs-namespace-offsite.txt').write_text('remote/a\n')
        dests = {d['name']: d for d in self.scope['_pbs_destinations_raw']()}
        self.assertEqual({n: d['namespace'] for n, d in dests.items()},
                         {'pbs-root': '', 'pbs-team': 'team/hosts',
                          'pbs-other': 'solo', 'offsite': 'remote/a'})
        self.assertEqual(dests['pbs-root']['repository'], dests['pbs-team']['repository'])
        self.assertEqual(self.scope['_pbs_ns_args'](dests['pbs-team']), ['--ns', 'team/hosts'])
        self.assertEqual(self.scope['_pbs_ns_args'](dests['pbs-root']), [])

    def test_a_job_reads_the_namespace_of_its_destination(self):
        ns = self.scope['_pbs_job_namespace']
        self.assertEqual(ns({'PBS_DESTINATION': 'pbs-team', 'PBS_REPOSITORY': SHARED_REPO}), 'team/hosts')
        self.assertEqual(ns({'PBS_DESTINATION': 'pbs-root', 'PBS_REPOSITORY': SHARED_REPO}), '')
        self.assertEqual(ns({'PBS_REPOSITORY': SHARED_REPO}), '')
        self.assertEqual(ns({'PBS_REPOSITORY': 'root@pam@pbs.example:other'}), 'solo')
        # A destination that is gone: the repository decides, as for legacy jobs.
        self.assertEqual(ns({'PBS_DESTINATION': 'pbs-removed',
                             'PBS_REPOSITORY': 'root@pam@pbs.example:other'}), 'solo')
        self.assertEqual(ns({'PBS_DESTINATION': 'pbs-removed', 'PBS_REPOSITORY': SHARED_REPO}), '')

    def test_a_shared_repository_alone_names_no_destination(self):
        dest_for = self.scope['_pbs_destination_for']
        self.assertIsNone(dest_for('', SHARED_REPO))
        self.assertEqual(dest_for('pbs-team', SHARED_REPO)['name'], 'pbs-team')
        self.assertEqual(dest_for('', 'root@pam@pbs.example:other')['name'], 'pbs-other')
        self.assertIsNone(dest_for('pbs-removed', ''))

    def test_a_name_shared_with_another_server_is_told_apart_by_repository(self):
        (self.root / 'pbs-manual-configs.txt').write_text('pbs-team|root@pam@other.example:ds\n')
        (self.root / 'pbs-namespace-pbs-team.txt').write_text('remote')
        ns = self.scope['_pbs_job_namespace']
        self.assertEqual(ns({'PBS_DESTINATION': 'pbs-team',
                             'PBS_REPOSITORY': 'root@pam@other.example:ds'}), 'remote')
        self.assertEqual(ns({'PBS_DESTINATION': 'pbs-team', 'PBS_REPOSITORY': SHARED_REPO}), 'team/hosts')
        dest_for = self.scope['_pbs_destination_for']
        manual = dest_for('pbs-team', 'root@pam@other.example:ds')
        self.assertEqual((manual['source'], manual['namespace']), ('manual', 'remote'))
        self.assertEqual(dest_for('pbs-team', SHARED_REPO)['source'], 'proxmox')
        self.assertIsNone(dest_for('pbs-team', 'x@nowhere:ds'))

    def test_jobs_belong_to_the_destination_they_name(self):
        jobs = self.root / 'jobs'
        (jobs / 'team.env').write_text(f'BACKEND=pbs\nPBS_REPOSITORY={shlex.quote(SHARED_REPO)}\nPBS_DESTINATION=pbs-team\n')
        (jobs / 'legacy.env').write_text(f'BACKEND=pbs\nPBS_REPOSITORY={shlex.quote(SHARED_REPO)}\n')
        using = self.scope['_jobs_using_pbs']
        # Without a name, a job on this shared repository writes to the root.
        self.assertEqual(using(SHARED_REPO, 'pbs-team'), ['team'])
        self.assertEqual(using(SHARED_REPO, 'pbs-root'), ['legacy'])
        (jobs / 'stale.env').write_text(f'BACKEND=pbs\nPBS_REPOSITORY={shlex.quote(SHARED_REPO)}\nPBS_DESTINATION=pbs-removed\n')
        self.assertEqual(sorted(using(SHARED_REPO, 'pbs-root')), ['legacy', 'stale'])
        (jobs / 'solo.env').write_text('BACKEND=pbs\nPBS_REPOSITORY=root@pam@pbs.example:other\n')
        self.assertEqual(using('root@pam@pbs.example:other', 'pbs-other'), ['solo'])
        # A manual destination named like a storage on another server.
        (self.root / 'pbs-manual-configs.txt').write_text('pbs-team|root@pam@other.example:ds\n')
        (jobs / 'clash.env').write_text('BACKEND=pbs\nPBS_REPOSITORY=root@pam@other.example:ds\nPBS_DESTINATION=pbs-team\n')
        self.assertEqual(using(SHARED_REPO, 'pbs-team'), ['team'])
        self.assertEqual(using('root@pam@other.example:ds', 'pbs-team'), ['clash'])

    def test_namespace_validation_matches_the_shell(self):
        valid = self.scope['_valid_pbs_namespace']
        for ns in ('', 'a', 'team/hosts', '/'.join(['n'] * 7)):
            self.assertTrue(valid(ns), ns)
        for ns in ('/a', 'a/', 'a//b', '-a', '.a', 'a b', '/'.join(['n'] * 8),
                   'a\n', 'a\n/b', 'a/b\n'):
            self.assertFalse(valid(ns), repr(ns))

    def test_a_sidecar_reads_as_the_shell_reads_it(self):
        (self.root / 'pbs-namespace-offsite.txt').write_text('remote\r\n/a\n')
        self.assertEqual(self.scope['_resolve_pbs_namespace_sidecar']('offsite'), 'remote/a')

    def test_job_names_follow_the_runner(self):
        (self.root / 'pbs-manual-configs.txt').write_text(
            f'_nas|{SHARED_REPO}\nMy PBS|root@pam@pbs.example:other\n')
        (self.root / 'pbs-namespace-_nas.txt').write_text('hosts')
        (self.root / 'pbs-namespace-My PBS.txt').write_text('elsewhere')
        ns = self.scope['_pbs_job_namespace']
        self.assertEqual(ns({'PBS_DESTINATION': '_nas', 'PBS_REPOSITORY': SHARED_REPO}), 'hosts')
        # The runner ignores a name it does not accept and goes by repository.
        self.assertEqual(ns({'PBS_DESTINATION': 'My PBS',
                             'PBS_REPOSITORY': 'root@pam@pbs.example:other'}), '')

    def test_a_namespaced_destination_also_lists_the_datastore_root(self):
        dests = {d['name']: d for d in self.scope['_pbs_destinations_raw']()}
        listing = self.scope['_pbs_listing_namespaces']
        self.assertEqual(listing(dests['pbs-other']), ['solo', ''])
        self.assertEqual(listing(dests['pbs-root']), [''])
        # pbs-root already lists the root of this repository.
        self.assertEqual(listing(dests['pbs-team']), ['team/hosts'])

    def test_a_snapshot_is_addressed_where_it_was_listed(self):
        dests = {d['name']: d for d in self.scope['_pbs_destinations_raw']()}
        at = self.scope['_pbs_dest_at']
        other = dests['pbs-other']
        self.assertIs(at(other, {}), other)
        self.assertIs(at(other, {'repo_namespace': 'solo'}), other)
        self.assertEqual(at(other, {'repo_namespace': ''})['namespace'], '')
        self.assertEqual(at(other, {'repo_namespace': ''})['repository'], other['repository'])
        self.assertEqual(other['namespace'], 'solo')
        self.assertIsNone(at(other, {'repo_namespace': 'team/hosts'}))
        self.assertIsNone(at(dests['pbs-root'], {'repo_namespace': 'solo'}))


class MonitorSnapshotListing(unittest.TestCase):
    """Snapshots taken before the namespace was honoured sit in the
    datastore root; they are listed with the namespace they are in."""

    def setUp(self):
        module = server_definitions(('_list_pbs_snapshots_for_repo', '_pbs_listing_namespaces',
                                     '_pbs_ns_args', '_pbs_client_error',
                                     '_is_pbs_keyrecovery_backup_id'))
        self.calls = []
        self.answers = {}
        test = self

        class Result:
            def __init__(self, code, out):
                self.returncode, self.stdout, self.stderr = code, out, 'denied' if code else ''

        class FakeSubprocess:
            TimeoutExpired = TimeoutError

            @staticmethod
            def run(cmd, **_):
                ns = cmd[cmd.index('--ns') + 1] if '--ns' in cmd else ''
                test.calls.append(ns)
                return Result(*test.answers[ns])

        self.scope = {'os': os, 'json': __import__('json'), 'subprocess': FakeSubprocess,
                      '_pbs_destination_secret': lambda dest: ('fixture-token', '')}
        exec(compile(module, str(SERVER), 'exec', flags=__future__.annotations.compiler_flag), self.scope)

    @staticmethod
    def snapshot(backup_id, when):
        return {'backup-type': 'host', 'backup-id': backup_id, 'backup-time': when, 'files': []}

    def test_root_snapshots_are_listed_with_their_namespace(self):
        dest = {'name': 'pbs1', 'repository': 'r@h:d', 'namespace': 'hosts'}
        import json
        self.answers = {
            'hosts': (0, json.dumps([self.snapshot('hostcfg-pve1', 1700000100)])),
            '': (0, json.dumps([self.snapshot('hostcfg-pve1', 1700000000),
                                self.snapshot('hostcfg-pve1-keyrecovery', 1700000000)])),
        }
        items, err = self.scope['_list_pbs_snapshots_for_repo'](dest, dests=[dest])
        self.assertIsNone(err)
        self.assertEqual(self.calls, ['hosts', ''])
        self.assertEqual([(i['repo_namespace'], i['backup_time']) for i in items],
                         [('hosts', 1700000100), ('', 1700000000)])

    def test_a_root_the_token_cannot_read_is_no_error(self):
        dest = {'name': 'pbs1', 'repository': 'r@h:d', 'namespace': 'hosts'}
        self.answers = {'hosts': (0, '[]'), '': (1, '')}
        items, err = self.scope['_list_pbs_snapshots_for_repo'](dest, dests=[dest])
        self.assertEqual((items, err), ([], None))
        self.answers = {'hosts': (1, ''), '': (0, '[]')}
        items, err = self.scope['_list_pbs_snapshots_for_repo'](dest, dests=[dest])
        self.assertEqual(err, 'denied')

    def test_the_datastore_root_is_listed_once(self):
        dest = {'name': 'pbs-root', 'repository': 'r@h:d', 'namespace': ''}
        self.answers = {'': (0, '[]')}
        self.scope['_list_pbs_snapshots_for_repo'](dest, dests=[dest])
        self.assertEqual(self.calls, [''])


if __name__ == '__main__':
    unittest.main()
