"""An image whose publisher serves it now from another repository: saved
recipes follow it there, with their tag, wherever the engine reads them."""
import copy
import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote')]

import oci_installation_state as state  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_native_modify as native_modify  # noqa: E402
import oci_resource_modify as resource_modify  # noqa: E402
import oci_update_check as check  # noqa: E402
import oci_update_current as update  # noqa: E402
from proxmenux_oci import recommended, recreation  # noqa: E402

OLD = 'docker.stirlingpdf.com/stirlingtools/stirling-pdf'
NEW = 'ghcr.io/stirling-tools/stirling-pdf'
DIGEST = 'sha256:' + 'a' * 64


def current_recipe():
    return json.loads((ROOT / 'catalog/apps/stirling-pdf.json').read_text())


def saved_recipe():
    """The recipe as the catalog of the earlier versions saved it."""
    template = json.loads((ROOT / 'catalog/apps/stirling-pdf.json').read_text().replace(NEW, OLD))
    template['container_contract']['image']['registry'] = 'docker.stirlingpdf.com'
    return template


def record(template=None):
    return {'schema_version': 1, 'vmid': 120, 'installation_id': str(uuid.uuid4()), 'status': 'installed',
            'template': template or saved_recipe(),
            'deployment': {'vmid': 120, 'hostname': 'stirling-pdf', 'template_storage': 'local',
                           'rootfs': {'storage': 'local-lvm'}, 'resources': {'memory_mb': 4096, 'cores': 2},
                           'mounts': [{'container_path': '/configs'}, {'container_path': '/storage'}],
                           'environment': [{'name': 'PUID', 'value': '1000', 'sensitive': False},
                                           {'name': 'PGID', 'value': '1000', 'sensitive': False}],
                           'security': {}},
            'observed': {'image': {'manifest_digest': DIGEST, 'architecture': 'amd64', 'os': 'linux'},
                         'config_sha256': 'b' * 64}}


class ConfirmingUI:
    def confirm(self, _message, _default=False):
        return True

    def info(self, _message):
        pass

    def ask(self, _message, default=''):
        return default


class References(unittest.TestCase):
    def test_the_tag_and_the_digest_are_kept(self):
        for suffix in (':latest', ':latest-fat', '@' + DIGEST, ':latest@' + DIGEST, ''):
            self.assertEqual(state.moved_reference(OLD + suffix), NEW + suffix)

    def test_other_repositories_are_left_alone(self):
        for reference in (NEW + ':latest', 'docker.io/stirlingtools/stirling-pdf:latest',
                          OLD + '-extra:latest', 'docker.stirlingpdf.com/other/stirling-pdf:latest', None):
            self.assertEqual(state.moved_reference(reference), reference)

    def test_a_saved_recipe_names_what_the_current_catalog_names(self):
        template = saved_recipe()
        state.follow_moved_image(template)
        current = current_recipe()
        self.assertEqual(template['container_contract']['image'], current['container_contract']['image'])
        self.assertEqual(template['compose_stack']['services'], current['compose_stack']['services'])
        self.assertEqual(template['source']['image_repository_url'], current['source']['image_repository_url'])

    def test_a_recipe_of_another_image_is_left_alone(self):
        template = current_recipe()
        template['container_contract']['image'].update(reference='docker.io/example/app:1', registry='docker.io',
                                                       repository='docker.io/example/app')
        before = copy.deepcopy(template)
        state.follow_moved_image(template)
        self.assertEqual(template, before)

    def test_a_registry_query_for_the_previous_repository_goes_to_the_new_one(self):
        raw = json.dumps({'schemaVersion': 2, 'manifests': [
            {'digest': DIGEST, 'platform': {'architecture': 'amd64', 'os': 'linux'}}]}).encode()
        known = {'manifest_digest': DIGEST, 'architecture': 'amd64', 'version': '1'}
        with patch.object(state, 'command', return_value=raw) as command:
            state.resolve_candidate_metadata(OLD + ':latest', 'amd64', known)
        self.assertEqual(command.call_args.args[-1], 'docker://' + NEW + ':latest')


class Update(unittest.TestCase):
    def test_the_update_uses_the_new_reference(self):
        saved = record()
        before = copy.deepcopy(saved)
        desired = transaction.candidate_contract(saved, 'update')
        self.assertEqual(saved, before)
        image = desired['template']['container_contract']['image']
        self.assertEqual((image['reference'], image['registry'], image['repository']),
                         (NEW + ':latest', 'ghcr.io', NEW))
        candidate = {'manifest_digest': DIGEST, 'registry_digest': DIGEST, 'layers': [], 'created': 'x'}
        with patch.object(update, 'run_quiet', return_value=json.dumps(candidate)) as query:
            archive, _ = update.resolve_archive(desired, b'arch: amd64\n', current={'manifest_digest': DIGEST})
        self.assertIsNone(archive)
        self.assertIn(NEW + ':latest', query.call_args.args[0])

    def test_a_recreate_uses_the_new_reference(self):
        saved = record()
        candidate = copy.deepcopy(saved)
        candidate['deployment']['resources']['memory_mb'] = 6144
        proposal = {'operation': 'recreate', 'candidate': candidate,
                    'base_config_sha256': saved['observed']['config_sha256']}
        desired = transaction.candidate_contract(saved, 'recreate', proposal)
        self.assertEqual(desired['template']['container_contract']['image']['reference'], NEW + ':latest')
        self.assertEqual(desired['deployment']['resources']['memory_mb'], 6144)

    def test_a_memory_change_stays_a_native_edit(self):
        saved = record()
        config = (f"arch: amd64\ncores: 2\ndescription: proxmenux-instance={saved['installation_id']}\n"
                  "memory: 4096\n").encode()
        raw = copy.deepcopy(saved)
        raw['deployment']['resources']['memory_mb'] = 6144
        moved = copy.deepcopy(raw)
        state.follow_moved_image(moved['template'])
        for candidate in (raw, moved):
            self.assertEqual(resource_modify.changes(saved, candidate, config), {'memory': '6144'})
            self.assertIsNotNone(native_modify.changes(saved, candidate, config))

    def test_a_committed_operation_saves_the_new_reference(self):
        saved = record()
        saved.update(transaction_id='t1', pending_transaction='/journal')
        operation = {'id': 't1', 'vmid': 120, 'phase': 'health-passed', 'record': saved,
                     'candidate_contract': transaction.candidate_contract(saved, 'update'),
                     'validated_config_sha256': 'c', 'archive': '/new.tar', 'registry_digest': DIGEST}
        written = []
        with patch.object(instances, 'read', return_value=saved), \
                patch.object(instances, 'write', side_effect=lambda path, data: written.append(data)), \
                patch.object(instances, 'location', return_value=Path('/record')), \
                patch.object(instances, 'observe', return_value={}), \
                patch.object(transaction, 'owned', return_value=b'config'), \
                patch.object(transaction, 'sha', return_value='c'), \
                patch.object(transaction, 'checkpoint'), \
                patch.object(transaction.host_mounts, 'verify_sources'), \
                patch.object(transaction.host_mounts, 'verify_observation'), \
                patch.object(transaction.gpu_devices, 'verify'), \
                patch.object(transaction.gpu_devices, 'check'), \
                patch.object(transaction.gpu_devices, 'verify_observation'):
            transaction.commit(Path('/instances'), Path('/journal'), operation)
        image = written[0]['template']['container_contract']['image']
        self.assertEqual((image['reference'], image['registry'], image['repository']),
                         (NEW + ':latest', 'ghcr.io', NEW))

    def test_a_stack_member_downloads_from_the_new_repository(self):
        # Stack members pass their saved record, not a candidate contract.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        candidate = {'manifest_digest': DIGEST, 'registry_digest': DIGEST, 'layers': [], 'created': 'x'}
        copies = []

        def run_quiet(args, error, capture=False):
            if capture:
                return json.dumps(candidate)
            copies.append(args)
            raise RuntimeError('stop')

        with patch.object(update, 'run_quiet', side_effect=run_quiet), \
                patch.object(update.instances, 'command', return_value=(folder.name + '/image.tar').encode()), \
                patch.object(update.layer_cache, 'enabled', return_value=False), \
                patch.object(update.work_backup, 'available', return_value=1 << 40), \
                patch.object(update, 'msg_info'), patch.object(update, 'msg_ok'), patch.object(update, 'msg_warn'):
            with self.assertRaisesRegex(RuntimeError, 'stop'):
                update.resolve_archive(record(), b'arch: amd64\n', current={'manifest_digest': 'sha256:' + 'd' * 64})
        self.assertTrue(copies)
        for args in copies:
            self.assertEqual(args[:2], ['skopeo', 'copy'])
            self.assertIn('docker://' + NEW + '@' + DIGEST, args)


class UpdateCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.configs, self.apps = (Path(folder.name) / name for name in ('instances', 'configs', 'apps'))
        for path in (self.root, self.configs, self.apps):
            path.mkdir()
        saved = record()
        (self.root / '120').mkdir()
        (self.root / '120' / 'oci-compose.json').write_text(json.dumps(saved))
        (self.configs / '120.conf').write_text(f"#proxmenux-instance={saved['installation_id']}\narch: amd64\n")

    def sidecar(self, reference):
        stamp = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        (self.apps / '120.json').write_text(json.dumps({'vmid': 120, 'apps': [{'installed_via': 'oci_image', 'state': {
            'checked_at': stamp.strftime('%Y-%m-%dT%H:%M:%SZ'), 'installed_digest': DIGEST,
            'latest_digest': 'sha256:' + 'c' * 64, 'image_reference': reference, 'update_available': True}}]}))
        return stamp.timestamp()

    def test_the_check_names_the_new_reference(self):
        main = check.snapshot(self.root, self.configs)[0]['members'][0]
        self.assertTrue(main['ready'])
        self.assertEqual(main['reference'], NEW + ':latest')

    def test_a_result_for_either_name_of_the_image_is_used(self):
        for reference in (OLD + ':latest', NEW + ':latest'):
            now = self.sidecar(reference)
            result = check.cached(self.root, self.configs, now=now, apps=self.apps)
            self.assertEqual([app['vmid'] for app in result['available']], [120], reference)

    def test_a_result_for_another_image_is_not(self):
        now = self.sidecar('docker.io/example/app:latest')
        self.assertEqual(check.cached(self.root, self.configs, now=now, apps=self.apps)['unknown'], 1)


class CatalogOptions(unittest.TestCase):
    def test_the_catalog_options_apply_to_a_saved_recipe(self):
        candidate = record()
        recreation.refresh_template(candidate, ConfirmingUI())
        self.assertEqual(candidate['template']['container_contract']['image']['reference'], NEW + ':latest')

    def test_the_catalog_options_bring_the_catalog_tag(self):
        # Without image choices in the recipe, the catalog tag applies, as for any application.
        candidate = record()
        candidate['template']['container_contract']['image']['reference'] = OLD + ':latest-fat'
        recreation.refresh_template(candidate, ConfirmingUI())
        self.assertEqual(candidate['template']['container_contract']['image']['reference'], NEW + ':latest')

    def test_another_repository_still_needs_a_migration(self):
        candidate = record()
        candidate['template']['container_contract']['image'].update(
            reference='docker.io/example/stirling-pdf:latest', repository='docker.io/example/stirling-pdf')
        with self.assertRaisesRegex(ValueError, 'explicit migration'):
            recreation.refresh_template(candidate, ConfirmingUI())

    def test_the_recommended_settings_read_the_current_recipe(self):
        latest = recommended.latest_template(ROOT, record())
        self.assertEqual(latest['container_contract']['image']['repository'], NEW)
        moved_elsewhere = record()
        moved_elsewhere['template']['container_contract']['image'].update(
            reference='docker.io/example/stirling-pdf:latest', repository='docker.io/example/stirling-pdf')
        self.assertIsNone(recommended.latest_template(ROOT, moved_elsewhere))


if __name__ == '__main__':
    unittest.main()
