"""What the engine gives the update checks: the registry logins saved after
the process started, moved images kept in the engine, the image the catalog
installs now, the image of a stack Modify from this node, and how long the
menu keeps a check."""
import copy
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote')]

import oci_installation_state as state  # noqa: E402
import oci_update_check as check  # noqa: E402
import oci_update_current as update  # noqa: E402

INSTALLED = 'sha256:' + 'a' * 64
INDEX = 'sha256:' + 'b' * 64


class RegistryLogins(unittest.TestCase):
    def run_skopeo(self, environment):
        calls = []

        def run(args, **kwargs):
            calls.append(kwargs.get('env'))
            return subprocess.CompletedProcess(args, 0, b'{}', b'')

        with patch.dict(os.environ, environment, clear=True), patch.object(state.subprocess, 'run', run), \
                patch.object(state.native_reads, 'read', return_value=None):
            state.command('skopeo', 'inspect', '--raw', 'docker://example/app:latest')
            # Check inside the isolated environment. The caller may already
            # have a registry login, and patch.dict restores it on exit.
            self.assertEqual(os.environ.get('REGISTRY_AUTH_FILE'), environment.get('REGISTRY_AUTH_FILE'))
        return calls[0]

    def test_a_login_saved_after_the_process_started_is_used(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = Path(directory) / 'registry-auth.json'
            with patch.object(state, 'REGISTRY_AUTH_FILE', str(auth)):
                self.assertNotIn('REGISTRY_AUTH_FILE', self.run_skopeo({}))
                auth.write_text('{}')
                self.assertEqual(self.run_skopeo({})['REGISTRY_AUTH_FILE'], str(auth))
                # A file the caller chose is kept.
                chosen = self.run_skopeo({'REGISTRY_AUTH_FILE': '/run/chosen.json'})
                self.assertEqual(chosen['REGISTRY_AUTH_FILE'], '/run/chosen.json')


class CatalogFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.catalog = Path(directory.name) / 'catalog'
        for folder in ('apps', 'curated', 'overlays'):
            (self.catalog / folder).mkdir(parents=True)
        self.entries = []
        patcher = patch.object(state, 'active_catalog', return_value=self.catalog)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(state._catalog_recipe.cache_clear)
        self.addCleanup(state._catalog_items.cache_clear)

    def recipe(self, name, reference, overlay=None, **extra):
        # A recipe of the shipped catalog, with another id and image.
        template = json.loads((ROOT / 'catalog/apps/memos.json').read_text(encoding='utf-8'))
        repository, _, tag = reference.rpartition(':')
        template['id'] = f'image-{name}'
        template['container_contract']['image'].update(reference=reference, repository=repository, tag=tag,
                                                       registry=repository.split('/', 1)[0])
        for key, value in extra.items():
            template[key] = {**template[key], **value} if isinstance(template.get(key), dict) else value
        (self.catalog / 'apps' / f'{name}.json').write_text(json.dumps(template))
        if overlay is not None:
            (self.catalog / 'overlays' / f'{name}.json').write_text(json.dumps(overlay))
        self.entries = [entry for entry in self.entries if entry['id'] != name]
        self.entries.append({'id': name, 'template_id': f'image-{name}', 'template': f'apps/{name}.json',
                             'title': name})
        (self.catalog / 'index.json').write_text(json.dumps({'applications': self.entries}))
        state._catalog_recipe.cache_clear()
        state._catalog_items.cache_clear()
        return template


class MovedImages(CatalogFixture):
    def test_a_recipe_of_the_catalog_moves_no_image(self):
        # A move rewrites every saved recipe naming the old repository, so it
        # is reviewed in the engine, not read from catalog data.
        self.recipe('app', 'ghcr.io/new/app:latest', lifecycle={'moved_from': ['docker.io/old/app']})
        self.assertEqual(state.moved_reference('docker.io/old/app:1.2'), 'docker.io/old/app:1.2')
        saved = {'container_contract': {'image': {'reference': 'docker.io/old/app:latest',
                                                  'repository': 'docker.io/old/app', 'registry': 'docker.io'}}}
        state.follow_moved_image(saved)
        self.assertEqual(saved['container_contract']['image']['reference'], 'docker.io/old/app:latest')

    def test_the_engine_keeps_the_reviewed_moves(self):
        self.assertEqual(state.moved_reference('docker.stirlingpdf.com/stirlingtools/stirling-pdf:latest'),
                         'ghcr.io/stirling-tools/stirling-pdf:latest')
        for path in sorted([*(ROOT / 'catalog/apps').glob('*.json'), *(ROOT / 'catalog/curated').glob('*.json')]):
            self.assertNotIn('"moved_from"', path.read_text(encoding='utf-8'), path.name)


class CatalogImage(CatalogFixture):
    def installed(self, reference, **extra):
        return {'id': 'image-app', 'container_contract': {'image': {'reference': reference}}, **extra}

    def test_another_repository_or_tag_in_the_catalog_is_reported(self):
        self.recipe('app', 'ghcr.io/new/app:stable')
        self.assertEqual(state.catalog_image_change(self.installed('docker.io/old/app:stable')),
                         'ghcr.io/new/app:stable')
        self.assertEqual(state.catalog_image_change(self.installed('ghcr.io/new/app:latest')),
                         'ghcr.io/new/app:stable')
        self.assertIsNone(state.catalog_image_change(self.installed('ghcr.io/new/app:stable')))

    def test_the_overlay_of_the_recipe_decides_the_image(self):
        # Installations are made from the recipe with its overlay applied.
        overlay = {'container_contract': {'image': {'reference': 'ghcr.io/new/app:15'}}}
        self.recipe('app', 'ghcr.io/new/app:latest', overlay=overlay)
        self.assertIsNone(state.catalog_image_change(self.installed('ghcr.io/new/app:15')))
        self.assertEqual(state.catalog_image_change(self.installed('ghcr.io/new/app:latest')), 'ghcr.io/new/app:15')

    def test_a_choice_a_release_a_definition_of_the_user_or_a_stack_is_not_reported(self):
        choices = {'image_choices': {'choices': [{'tag': 'stable'}, {'tag': 'alpine'}]}}
        self.recipe('app', 'ghcr.io/new/app:stable', proxmox={'installer_profile': choices})
        self.assertIsNone(state.catalog_image_change(self.installed('ghcr.io/new/app:alpine')))
        tracking = {'version_tracking': [{'repository': 'ghcr.io/new/app', 'pattern': r'^([0-9]+)\.([0-9]+)$'}]}
        self.recipe('app', 'ghcr.io/new/app:1.0', lifecycle=tracking)
        self.assertIsNone(state.catalog_image_change(self.installed('ghcr.io/new/app:1.4', lifecycle=tracking)))
        self.assertIsNone(state.catalog_image_change(
            self.installed('ghcr.io/other/app:1', proxmox={'custom_definition': True})))
        stack = self.installed('ghcr.io/other/app:1', compose_stack={'services': [{}, {}]})
        self.assertIsNone(state.catalog_image_change(stack))
        self.assertIsNone(state.catalog_image_change(self.installed('ghcr.io/other/app@' + INSTALLED)))


class ShippedCatalogImage(unittest.TestCase):
    def test_a_fresh_installation_of_every_recipe_agrees_with_the_catalog(self):
        from proxmenux_oci.catalog import Catalog
        catalog = Catalog(ROOT, catalog_dir=ROOT / 'catalog')
        reported = []
        with patch.object(state, 'active_catalog', return_value=ROOT / 'catalog'):
            for item in catalog.load_index()['applications']:
                template = catalog._compose_item(item)
                change = state.catalog_image_change(template)
                if change:
                    reported.append((item['id'], change))
        self.assertEqual(reported, [])


class StackModifyFromThisNode(unittest.TestCase):
    IMAGE = {'manifest_digest': INSTALLED, 'layers': ['sha256:' + 'c' * 64], 'created': '2026-11-01T00:00:00Z'}

    def desired(self):
        return {'template': {'container_contract': {'image': {'reference': 'example/app:latest'}}},
                'deployment': {'template_storage': 'local'},
                'observed': {'image': copy.deepcopy(self.IMAGE), 'resolved_registry_digest': INDEX}}

    def test_the_verified_archive_of_the_saved_image_needs_no_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'app.tar'
            archive.write_bytes(b'archive')
            with patch.object(update, 'run_quiet', side_effect=AssertionError('registry asked')), \
                    patch.object(update, 'image_from_archive', return_value=copy.deepcopy(self.IMAGE)), \
                    patch.object(update, 'verify_shown') as verified:
                found, digest = update.resolve_archive(self.desired(), b'arch: amd64\n', required_digest=INDEX,
                                                       local_archives=[str(archive)])
        self.assertEqual((found, digest), (archive, INDEX))
        verified.assert_called_once()

    def test_without_a_copy_here_the_registry_is_asked_and_its_failure_said(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'other.tar'
            archive.write_bytes(b'archive')
            other = dict(self.IMAGE, manifest_digest='sha256:' + 'd' * 64, layers=['sha256:' + 'e' * 64])
            with patch.object(update, 'run_quiet', side_effect=RuntimeError('no registry')) as query, \
                    patch.object(update, 'image_from_archive', return_value=other), \
                    patch.object(update, 'verify_shown'):
                with self.assertRaises(RuntimeError) as raised:
                    update.resolve_archive(self.desired(), b'arch: amd64\n', required_digest=INDEX,
                                           local_archives=[str(archive)])
        query.assert_called_once()
        self.assertIn('could not be downloaded from the registry', str(raised.exception))
        self.assertIn('installed image', str(raised.exception))

    def test_a_checked_new_image_the_registry_no_longer_serves_is_named_as_the_new_one(self):
        checked = 'sha256:' + 'f' * 64
        with patch.object(update, 'run_quiet', side_effect=RuntimeError('no registry')), \
                patch.object(update, 'verify_shown'):
            with self.assertRaises(RuntimeError) as raised:
                update.resolve_archive(self.desired(), b'arch: amd64\n', required_digest=checked,
                                       local_archives=[])
        self.assertIn('new image checked for this update', str(raised.exception))
        self.assertNotIn('installed image', str(raised.exception))
        self.assertIn('@' + checked, str(raised.exception))

    def test_a_damaged_saved_archive_is_verified_once(self):
        candidate = dict(self.IMAGE, registry_digest=INDEX)
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'app.tar'
            archive.write_bytes(b'archive')

            class Stop(Exception):
                pass

            with patch.object(update, 'run_quiet', return_value=json.dumps(candidate)) as query, \
                    patch.object(update, 'image_from_archive', return_value=copy.deepcopy(self.IMAGE)), \
                    patch.object(update, 'verify_shown', side_effect=RuntimeError('damaged')) as verified, \
                    patch.object(update.instances, 'command', side_effect=Stop):
                with self.assertRaises(Stop):
                    update.resolve_archive(self.desired(), b'arch: amd64\n', required_digest=INDEX,
                                           local_archives=[str(archive)])
        # The registry is asked for the image, and the damaged copy is not read again.
        query.assert_called_once()
        verified.assert_called_once()

    def test_a_digest_that_is_not_the_saved_image_is_asked_to_the_registry(self):
        candidate = {'manifest_digest': INSTALLED, 'registry_digest': 'sha256:' + 'f' * 64, 'layers': [], 'created': 'x'}
        with patch.object(update, 'run_quiet', return_value=json.dumps(candidate)) as query:
            archive, _ = update.resolve_archive(self.desired(), b'arch: amd64\n', current=self.IMAGE,
                                                required_digest='sha256:' + 'f' * 64)
        self.assertIsNone(archive)
        query.assert_called_once()


class MenuKeepsADailyCheck(unittest.TestCase):
    def test_a_check_from_the_previous_day_still_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            root, configs, apps = folder / 'instances', folder / 'configs', folder / 'apps'
            for path in (root, configs, apps):
                path.mkdir()
            identifier = str(uuid.uuid4())
            record = {'schema_version': 1, 'vmid': 110, 'installation_id': identifier, 'status': 'installed',
                      'deployment': {'hostname': 'app'},
                      'template': {'container_contract': {'image': {'reference': 'example/app:latest'}}},
                      'observed': {'image': {'manifest_digest': INSTALLED}}}
            (root / '110').mkdir()
            (root / '110' / 'oci-compose.json').write_text(json.dumps(record))
            (configs / '110.conf').write_text(f'#proxmenux-instance={identifier}\narch: amd64\n')
            now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
            checked = (now - datetime.timedelta(hours=26)).strftime('%Y-%m-%dT%H:%M:%SZ')
            state_ = {'checked_at': checked, 'installed_digest': INSTALLED, 'latest_digest': INDEX,
                      'image_reference': 'example/app:latest', 'update_available': True}
            (apps / '110.json').write_text(json.dumps({'vmid': 110, 'apps': [
                {'id': 'app', 'installed_via': 'oci_image', 'state': state_}]}))
            result = check.cached(root, configs, apps=apps, now=now.timestamp())
        self.assertEqual(result['unknown'], 0)
        self.assertEqual(len(result['available']), 1)



class MenuStackMembers(unittest.TestCase):
    """A stack whose dependencies alone were updated keeps the same main
    image: the saved check named their old images and no longer counts."""

    def cache(self, member_digest):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            root, configs, apps = folder / 'instances', folder / 'configs', folder / 'apps'
            for path in (root, configs, apps):
                path.mkdir()
            identifiers = {149: str(uuid.uuid4()), 150: str(uuid.uuid4())}
            images = {149: INSTALLED, 150: member_digest}
            for vmid, identifier in identifiers.items():
                record = {'schema_version': 1, 'vmid': vmid, 'installation_id': identifier, 'status': 'installed',
                          'deployment': {'hostname': f'ct{vmid}'},
                          'template': {'container_contract': {'image': {'reference': f'example/ct{vmid}:latest'}}},
                          'observed': {'image': {'manifest_digest': images[vmid]}}}
                if vmid == 149:
                    record['stack'] = {'members': [{'vmid': 149}, {'vmid': 150}]}
                else:
                    record['stack_member'] = {'primary_vmid': 149}
                (root / str(vmid)).mkdir()
                (root / str(vmid) / 'oci-compose.json').write_text(json.dumps(record))
                (configs / f'{vmid}.conf').write_text(f'#proxmenux-instance={identifier}\narch: amd64\n')
            now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
            state_ = {'checked_at': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'installed_digest': INSTALLED,
                      'latest_digest': INSTALLED, 'image_reference': 'example/ct149:latest',
                      'update_available': True, 'members': {'150': {'installed_digest': INSTALLED}}}
            (apps / '149.json').write_text(json.dumps({'vmid': 149, 'apps': [
                {'id': 'app', 'installed_via': 'oci_image', 'state': state_}]}))
            return check.cached(root, configs, apps=apps, now=now.timestamp())

    def test_the_checked_members_keep_the_result(self):
        result = self.cache(INSTALLED)
        self.assertEqual(len(result['available']), 1)

    def test_an_updated_member_leaves_no_update_behind(self):
        result = self.cache(INDEX)
        self.assertEqual(result['available'], [])
        self.assertEqual(result['unknown'], 1)


if __name__ == '__main__':
    unittest.main()
