"""Viewing the contents of a backup reads what the archive holds and nothing
else: its links never lead to the host, its manifest never runs as code, and
only whoever may restore sees the restore plan."""
import ast
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, jsonify, request

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
RESTORE = ROOT / 'scripts' / 'backup_restore' / 'restore'


def server_function(name, namespace):
    """A function of flask_server.py, without its decorators."""
    tree = ast.parse((SCRIPTS / 'flask_server.py').read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'flask_server.py', 'exec'), namespace)
    return namespace[name]


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='pmx-inspect-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.staging = self.tmp / 'staging'
        self.staging.mkdir()
        self.host = self.tmp / 'host'
        self.host.mkdir()


class Layout(Scratch):
    def normalize(self):
        return server_function('_inspect_normalize_layout', {'os': os, 'shutil': shutil})(str(self.staging))

    def test_a_linked_rootfs_is_refused(self):
        (self.host / 'etc').mkdir()
        (self.staging / 'rootfs').symlink_to(self.host)
        self.assertFalse(self.normalize())
        self.assertTrue((self.host / 'etc').is_dir())

    def test_a_link_to_a_host_directory_is_never_moved(self):
        (self.host / 'rootfs').mkdir()
        (self.host / 'rootfs' / 'keep').write_text('x')
        (self.host / 'metadata').mkdir()
        (self.staging / 'x').symlink_to(self.host)
        self.assertFalse(self.normalize())
        self.assertTrue((self.host / 'rootfs' / 'keep').is_file())
        self.assertTrue((self.host / 'metadata').is_dir())

    def test_a_nested_rootfs_is_brought_up(self):
        (self.staging / 'wrap' / 'rootfs' / 'etc').mkdir(parents=True)
        (self.staging / 'wrap' / 'metadata').mkdir()
        (self.staging / 'wrap' / 'metadata' / 'run_info.env').write_text('A=1\n')
        self.assertTrue(self.normalize())
        self.assertTrue((self.staging / 'rootfs' / 'etc').is_dir())
        self.assertTrue((self.staging / 'metadata' / 'run_info.env').is_file())

    def test_a_linked_metadata_is_left_out(self):
        (self.staging / 'rootfs').mkdir()
        (self.host / 'run_info.env').write_text('secret')
        (self.staging / 'metadata').symlink_to(self.host)
        self.assertTrue(self.normalize())
        self.assertFalse(os.path.lexists(self.staging / 'metadata'))
        self.assertEqual((self.host / 'run_info.env').read_text(), 'secret')

    def test_a_flat_layout_leaves_its_links_out(self):
        (self.staging / 'etc').mkdir()
        (self.staging / 'var').symlink_to(self.host)
        self.assertTrue(self.normalize())
        self.assertTrue((self.staging / 'rootfs' / 'etc').is_dir())
        self.assertFalse(os.path.lexists(self.staging / 'rootfs' / 'var'))
        self.assertTrue(self.host.is_dir())


class Contents(Scratch):
    def compose(self, restore_plan):
        tools = self.tmp / 'scripts'
        (tools / 'backup_restore' / 'restore').mkdir(parents=True, exist_ok=True)
        for name in ('parse_manifest.sh', 'run_restore.sh', 'compute_rollback_plan.sh'):
            (tools / 'backup_restore' / 'restore' / name).write_text('')
        ran = []

        def run(cmd, **_kwargs):
            ran.append(os.path.basename(cmd[1]))
            out = {'parse_manifest.sh': '{"source_host": {}}', 'run_restore.sh': '{}',
                   'compute_rollback_plan.sh': '{}'}[os.path.basename(cmd[1])]
            return SimpleNamespace(returncode=0, stdout=out, stderr='')

        fake = SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired)
        compose = server_function('_inspect_compose_json', {
            'os': os, 'json': json, 'stat': stat, 'subprocess': fake, '_PROXMENUX_SCRIPTS_DIR': str(tools)})
        return compose(str(self.staging), restore_plan=restore_plan), ran

    def test_only_whoever_may_restore_gets_the_restore_plan(self):
        (self.staging / 'rootfs').mkdir()
        report, ran = self.compose(restore_plan=False)
        self.assertEqual(ran, ['parse_manifest.sh'])
        self.assertNotIn('plan', report)
        self.assertNotIn('rollback_plan', report)
        report, ran = self.compose(restore_plan=True)
        self.assertEqual(ran, ['parse_manifest.sh', 'run_restore.sh', 'compute_rollback_plan.sh'])
        self.assertIn('plan', report)

    def test_metadata_and_files_are_read_from_the_archive_only(self):
        (self.staging / 'rootfs' / 'etc').mkdir(parents=True)
        (self.staging / 'rootfs' / 'etc' / 'hosts').write_text('127.0.0.1 a\n')
        (self.host / 'secret.key').write_text('PRIVATE KEY')
        (self.host / 'inside').mkdir()
        (self.host / 'inside' / 'id_ed25519').write_text('x')
        (self.staging / 'rootfs' / 'root').symlink_to(self.host)
        metadata = self.staging / 'metadata'
        metadata.mkdir()
        (metadata / 'pveversion.txt').write_text('pve-manager/9.1\n')
        (metadata / 'run_info.env').symlink_to(self.host / 'secret.key')
        report, _ran = self.compose(restore_plan=False)
        self.assertEqual(report['metadata_files'], {'pveversion.txt': 'pve-manager/9.1\n'})
        paths = {f['path'] for f in report['files']}
        self.assertIn('/etc/hosts', paths)
        self.assertNotIn('/root/inside/id_ed25519', paths)
        self.assertNotIn('PRIVATE KEY', json.dumps(report))


class Route(Scratch):
    def setUp(self):
        super().setUp()
        self.composed = []
        self.extracted = []
        known = self.tmp / 'dump' / 'hostcfg-pve-20261222.tar.zst'
        known.parent.mkdir()
        known.write_bytes(b'')
        self.known = str(known)

        def find(archive_id):
            return self.known if archive_id == os.path.basename(self.known) else None

        def extract(source, repo, snapshot, staging):
            self.extracted.append(repo)
            os.makedirs(os.path.join(staging, 'rootfs'))
            return True, None

        def compose(staging, restore_plan=True):
            self.composed.append(restore_plan)
            return {'files': []}

        self.app = Flask(__name__)
        route = server_function('api_host_backups_inspect_archive', {
            'request': request, 'jsonify': jsonify, 'os': os, 'shutil': shutil,
            '_find_backup_archive_path': find, '_inspect_extract_to_staging': extract,
            '_inspect_normalize_layout': lambda staging: True, '_inspect_compose_json': compose,
            'has_full_access': lambda: self.admin,
            '_list_pbs_destinations': lambda: [], '_list_borg_destinations': lambda: []})
        self.app.add_url_rule('/inspect', 'inspect', route, methods=['POST'])
        self.client = self.app.test_client()
        self.admin = False

    def post(self, path):
        return self.client.post('/inspect', json={'source': 'local', 'path': path})

    def test_a_local_archive_is_one_of_the_known_backups(self):
        secret = self.host / 'shadow.tar'
        secret.write_bytes(b'')
        for path in (str(secret), '/etc/shadow', '', os.path.join(str(self.host), os.path.basename(self.known))):
            with self.subTest(path=path):
                self.assertEqual(self.post(path).status_code, 404)
        self.assertEqual(self.extracted, [])
        self.assertEqual(self.post(self.known).status_code, 200)
        self.assertEqual(self.extracted, [{'path': self.known}])

    def test_the_restore_plan_follows_the_permission_of_the_caller(self):
        self.post(self.known)
        self.admin = True
        self.post(self.known)
        self.assertEqual(self.composed, [False, True])


class Scripts(Scratch):
    def manifest(self, source_host=None, storage=None):
        body = {'proxmenux_backup_manifest': {
            'source_host': {'pve_version': '', 'roles': [], 'boot_mode': 'efi', 'cpu_arch': 'x86_64',
                            'memory_kb': 0, 'hostname': 'pve', **(source_host or {})},
            'storage_inventory': storage or {}}}
        (self.staging / 'manifest.json').write_text(json.dumps(body))

    def run_script(self, name):
        return subprocess.run(['bash', str(RESTORE / name), str(self.staging)],
                              capture_output=True, text=True, timeout=60)

    @unittest.skipUnless(shutil.which('jq') and shutil.which('ip'), 'jq and ip are needed')
    def test_a_manifest_value_never_runs_as_code(self):
        marker = self.tmp / 'ran'
        for value in (f'SCRIPT_DIR[$(touch {marker})0]', f'PATH[$(touch {marker})]', '1+1', '-5'):
            with self.subTest(value=value):
                self.manifest({'memory_kb': value})
                result = self.run_script('preflight_checks.sh')
                self.assertFalse(marker.exists(), result.stderr)
                self.assertTrue(json.loads(result.stdout)['checks'])

    @unittest.skipUnless(shutil.which('jq') and shutil.which('ip'), 'jq and ip are needed')
    def test_storage_looks_only_at_devices(self):
        secret = self.host / 'present'
        secret.write_text('x')
        self.manifest(storage={'zfs_pools': [{'name': 'tank', 'devices_by_id': [
            str(secret), f'../../..{secret}', '/dev/../' + str(secret)]}],
            'physical_disks': [{'by_id': f'../../..{secret}'}]})
        storage = json.loads(self.run_script('validate_storage.sh').stdout)
        self.assertEqual(storage['zfs'][0]['present'], [])
        self.assertEqual(len(storage['zfs'][0]['missing']), 3)
        preflight = json.loads(self.run_script('preflight_checks.sh').stdout)
        disks = next(c for c in preflight['checks'] if c['id'] == 'disk_inventory')
        self.assertEqual(disks.get('details', {}).get('present', []), [])

    @unittest.skipUnless(shutil.which('jq') and shutil.which('ip'), 'jq and ip are needed')
    def test_the_manifest_is_never_read_through_a_link(self):
        outside = self.host / 'manifest.json'
        outside.write_text(json.dumps({'proxmenux_backup_manifest': {'leak': True}}))
        (self.staging / 'manifest.json').symlink_to(outside)
        result = subprocess.run(['bash', str(RESTORE / 'parse_manifest.sh'), str(self.staging)],
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('leak', result.stdout)


class Keyfile(unittest.TestCase):
    def test_only_a_keyfile_of_proxmox_backup_client_is_installed(self):
        ok = server_function('_pbs_keyfile_content_ok', {'json': json})
        for content in (b'{"kdf": null, "created": "x", "modified": "x", "data": "AAAA", "fingerprint": "f"}',
                        b'{"kdf": {"Scrypt": {"n": 65536}}, "data": "AAAA"}'):
            self.assertTrue(ok(content), content)
        for content in (b'root:$y$j9T$abc:19000:0:99999:7:::\n', b'-----BEGIN RSA PRIVATE KEY-----\n',
                        b'{"data": "AAAA"}', b'{"kdf": null, "data": ""}', b'[1]', b'\xff\xfe',
                        b'{"kdf": "none", "data": "AAAA"}'):
            self.assertFalse(ok(content), content)


if __name__ == '__main__':
    unittest.main()
