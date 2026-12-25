"""Docker inventory compares the remote digest with every local repo digest."""
import __future__
import ast
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from test_update_method_choice import apps


REPO = 'ghcr.io/demo/app'
OLD_ID, NEW_ID = 'sha256:' + '1' * 64, 'sha256:' + '2' * 64
STALE, CURRENT, OTHER = ('sha256:' + c * 64 for c in 'abc')


def image(image_id, digests, version='1.0.0'):
    return {'Id': image_id, 'RepoDigests': [REPO + '@' + d for d in digests],
            'Config': {'Labels': {'org.opencontainers.image.version': version}},
            'Os': 'linux', 'Architecture': 'amd64'}


def inventory(container_image, ls_rows, images, remote):
    container = {'Name': '/example', 'Image': container_image,
                 'Config': {'Image': REPO + ':latest', 'Labels': {}}}

    def execute(vmid, argv, **kwargs):
        if argv[:2] == ['docker', 'version']:
            return 0, '26.1.5', ''
        if argv[:2] == ['docker', 'ps']:
            return 0, f'example\t{REPO}:latest\tUp 1 minute', ''
        if argv[:2] == ['docker', 'inspect']:
            return 0, json.dumps(container), ''
        if argv[:3] == ['docker', 'image', 'ls']:
            return 0, '\n'.join('\t'.join(row) for row in ls_rows), ''
        if argv[:3] == ['docker', 'image', 'inspect']:
            return 0, '\n'.join(json.dumps(item) for item in images), ''
        raise AssertionError(argv)

    with patch.object(apps, '_pct_exec', side_effect=execute), \
         patch.object(apps, '_docker_service_catalog_meta', return_value={}), \
         patch.object(apps, '_fetch_registry_manifest_digest', return_value=(remote, None)):
        result = apps._docker_inventory_from_ct(101)
    assert len(result['images']) == 1, result
    return result, result['images'][0]


class RepoDigestComparison(unittest.TestCase):
    def test_republished_index_with_same_image_is_not_an_update(self):
        rows = [(REPO, 'latest', STALE, OLD_ID), (REPO, 'latest', CURRENT, OLD_ID)]
        result, item = inventory(OLD_ID, rows, [image(OLD_ID, [STALE, CURRENT])], CURRENT)
        self.assertFalse(item['update_available'])
        self.assertEqual(item['local_digest'], CURRENT)
        self.assertEqual(item['local_digests'], [STALE, CURRENT])
        self.assertEqual(result['update_count'], 0)

    def test_second_repo_digest_only_in_image_inspect(self):
        rows = [(REPO, 'latest', STALE, OLD_ID)]
        _, item = inventory(OLD_ID, rows, [image(OLD_ID, [STALE, CURRENT])], CURRENT)
        self.assertFalse(item['update_available'])
        self.assertEqual(item['local_digest'], CURRENT)

    def test_no_local_digest_matches_remote(self):
        rows = [(REPO, 'latest', STALE, OLD_ID), (REPO, 'latest', CURRENT, OLD_ID)]
        result, item = inventory(OLD_ID, rows, [image(OLD_ID, [STALE, CURRENT])], OTHER)
        self.assertTrue(item['update_available'])
        self.assertEqual(item['local_digest'], STALE)
        self.assertEqual(result['update_count'], 1)

    def test_digests_of_other_repositories_are_ignored(self):
        foreign = image(OLD_ID, [STALE])
        foreign['RepoDigests'].append('docker.io/demo/app@' + CURRENT)
        _, item = inventory(OLD_ID, [(REPO, 'latest', STALE, OLD_ID)], [foreign], CURRENT)
        self.assertEqual(item['local_digests'], [STALE])
        self.assertTrue(item['update_available'])

    def test_container_on_older_image_uses_that_image_digests(self):
        # The tag already points at the pulled image, whose digest is the
        # remote one; the container still runs the previous image.
        rows = [(REPO, 'latest', OTHER, NEW_ID), (REPO, '<none>', STALE, OLD_ID)]
        images = [image(OLD_ID, [STALE, CURRENT]), image(NEW_ID, [OTHER], '2.0.0')]
        _, item = inventory(OLD_ID, rows, images, OTHER)
        self.assertEqual(item['image_id'], OLD_ID)
        self.assertNotIn(OTHER, item['local_digests'])
        self.assertEqual(item['local_digests'], [STALE, CURRENT])
        self.assertTrue(item['update_available'])
        self.assertEqual(item['installed_version'], '1.0.0')

    def test_container_on_older_image_republished_index_matches(self):
        rows = [(REPO, 'latest', OTHER, NEW_ID)]
        images = [image(OLD_ID, [STALE, CURRENT]), image(NEW_ID, [OTHER], '2.0.0')]
        _, item = inventory(OLD_ID, rows, images, CURRENT)
        self.assertFalse(item['update_available'])
        self.assertEqual(item['local_digest'], CURRENT)

    def test_installed_version_from_any_local_digest(self):
        records = [{'name': '1.4.2', 'digest': CURRENT}]
        bare = image(OLD_ID, [STALE, CURRENT])
        bare['Config'] = {'Labels': {}}
        with patch.object(apps, '_docker_hub_tag_records', return_value=(records, None)):
            rows = [('demo/app', 'latest', STALE, OLD_ID)]
            bare['RepoDigests'] = ['demo/app@' + STALE, 'demo/app@' + CURRENT]
            container = {'Name': '/example', 'Image': OLD_ID,
                         'Config': {'Image': 'demo/app:latest', 'Labels': {}}}

            def execute(vmid, argv, **kwargs):
                if argv[:2] == ['docker', 'version']:
                    return 0, '26.1.5', ''
                if argv[:2] == ['docker', 'ps']:
                    return 0, 'example\tdemo/app:latest\tUp 1 minute', ''
                if argv[:2] == ['docker', 'inspect']:
                    return 0, json.dumps(container), ''
                if argv[:3] == ['docker', 'image', 'ls']:
                    return 0, '\t'.join(rows[0]), ''
                if argv[:3] == ['docker', 'image', 'inspect']:
                    return 0, json.dumps(bare), ''
                raise AssertionError(argv)

            with patch.object(apps, '_pct_exec', side_effect=execute), \
                 patch.object(apps, '_docker_service_catalog_meta', return_value={}), \
                 patch.object(apps, '_fetch_registry_manifest_digest', return_value=(OTHER, None)):
                item = apps._docker_inventory_from_ct(101)['images'][0]
        self.assertTrue(item['update_available'])
        self.assertEqual(item['installed_version'], '1.4.2')
        self.assertEqual(item['installed_version_source'], 'docker_hub_digest_tag')

    def test_pinned_reference_is_unchanged(self):
        pinned = REPO + '@' + STALE
        container = {'Name': '/example', 'Image': OLD_ID, 'Config': {'Image': pinned, 'Labels': {}}}

        def execute(vmid, argv, **kwargs):
            if argv[:2] == ['docker', 'version']:
                return 0, '26.1.5', ''
            if argv[:2] == ['docker', 'ps']:
                return 0, f'example\t{pinned}\tUp 1 minute', ''
            if argv[:2] == ['docker', 'inspect']:
                return 0, json.dumps(container), ''
            if argv[:3] == ['docker', 'image', 'ls']:
                return 0, f'{REPO}\t<none>\t{STALE}\t{OLD_ID}', ''
            if argv[:3] == ['docker', 'image', 'inspect']:
                return 0, json.dumps(image(OLD_ID, [STALE])), ''
            raise AssertionError(argv)

        with patch.object(apps, '_pct_exec', side_effect=execute), \
             patch.object(apps, '_docker_service_catalog_meta', return_value={}), \
             patch.object(apps, '_fetch_registry_manifest_digest', side_effect=AssertionError('network')):
            item = apps._docker_inventory_from_ct(101)['images'][0]
        self.assertTrue(item['pinned'])
        self.assertEqual(item['local_digest'], STALE)
        self.assertIsNone(item['update_available'])


SCRIPTS = Path(__file__).resolve().parents[2] / 'AppImage/scripts'


def extracted(filename, name, scope):
    tree = ast.parse((SCRIPTS / filename).read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    code = compile(ast.Module(body=[node], type_ignores=[]), filename, 'exec',
                   flags=__future__.annotations.compiler_flag, dont_inherit=True)
    exec(code, scope)
    return scope[name]


def flask_changed(before, after):
    details = extracted('flask_server.py', '_lxc_update_details', {})
    text = details(status='succeeded', source='manual', targets=['docker-images'], labels=[],
                   deferred_targets=[], duration='1s', reason=None,
                   before={'docker_inventory': {'images': before}},
                   after={'docker_inventory': {'images': after}},
                   verification_pending=False, verification_errors=[],
                   reboot_required=None, reboot_packages=[])
    line = next((l for l in text.splitlines() if l.startswith('Docker images changed: ')), '')
    return [ref for ref in line.removeprefix('Docker images changed: ').split(', ') if ref]


def templates_changed(before, after):
    captured = []

    def runtime_message(key, language='en', **values):
        if key == 'lxcUpdate.dockerImagesChanged':
            captured.extend(values['images'].split(', '))
        return key

    from typing import Any, Dict, List
    scope = {'runtime_message': runtime_message, 'Any': Any, 'Dict': Dict, 'List': List}
    render = extracted('notification_templates.py', '_format_lxc_update_details', scope)
    render({'lxc_update': {'targets': ['docker-images'],
                           'before': {'docker_inventory': {'images': before}},
                           'after': {'docker_inventory': {'images': after}}}}, 'en')
    return captured


class ChangedImagesSummary(unittest.TestCase):
    def assert_changed(self, before, after, expected):
        for render in (flask_changed, templates_changed):
            with self.subTest(render=render.__name__):
                self.assertEqual(render([before], [after]), expected)

    def test_same_image_id_with_moved_local_digest_is_unchanged(self):
        self.assert_changed({'reference': REPO, 'image_id': OLD_ID, 'local_digest': STALE},
                            {'reference': REPO, 'image_id': OLD_ID, 'local_digest': CURRENT}, [])

    def test_different_image_id_is_changed(self):
        self.assert_changed({'reference': REPO, 'image_id': OLD_ID, 'local_digest': CURRENT},
                            {'reference': REPO, 'image_id': NEW_ID, 'local_digest': CURRENT}, [REPO])

    def test_missing_image_id_falls_back_to_local_digest(self):
        self.assert_changed({'reference': REPO, 'local_digest': STALE},
                            {'reference': REPO, 'image_id': OLD_ID, 'local_digest': CURRENT}, [REPO])
        self.assert_changed({'reference': REPO, 'local_digest': STALE},
                            {'reference': REPO, 'local_digest': STALE}, [])


if __name__ == '__main__':
    unittest.main()
