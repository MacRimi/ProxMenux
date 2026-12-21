"""A path the recipe moves into a volume after installations were made that
kept it in their rootfs, such as the SQLite database of wallabag in
/var/www/wallabag/data. A new installation gets the volume, filled from the
image; an installation made before gets it on its next update or
recreation, filled with what its old container kept there."""
import contextlib
import copy
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote')]

import oci_installation_state as state  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_native_modify as native_modify  # noqa: E402
import oci_rootfs_carry as carry  # noqa: E402
import oci_work_backup as work_backup  # noqa: E402
from proxmenux_oci.catalog import Catalog  # noqa: E402

DATA = '/var/www/wallabag/data'
IMAGES = '/var/www/wallabag/web/assets/images'
INSTALLER = (ROOT / 'remote' / 'install_oci.sh').read_text()
DIGEST = 'sha256:' + 'a' * 64


def current_recipe():
    return Catalog(ROOT).compose('wallabag')


def saved_recipe():
    """The recipe the catalog saved before it kept the data path in a volume."""
    template = current_recipe()
    template['container_contract']['volumes'] = [
        volume for volume in template['container_contract']['volumes'] if volume['container_path'] != DATA]
    template['proxmox']['installer_profile'].pop('volumes_from_rootfs')
    return template


def record(template=None, mounts=None, config=''):
    return {'schema_version': 1, 'vmid': 130, 'installation_id': str(uuid.uuid4()), 'status': 'installed',
            'template': template or saved_recipe(),
            'deployment': {'vmid': 130, 'hostname': 'wallabag', 'template_storage': 'local',
                           'rootfs': {'storage': 'local-lvm'}, 'resources': {'memory_mb': 1024, 'cores': 2},
                           'mounts': [{'type': 'managed-volume', 'container_path': IMAGES, 'source': 'fast',
                                       'size_gb': 16, 'backup': True, 'read_only': False,
                                       'create_if_missing': True}] if mounts is None else mounts,
                           'environment': [], 'security': {}},
            'observed': {'image': {'manifest_digest': DIGEST, 'architecture': 'amd64', 'os': 'linux',
                                   'defaults': {'Env': []}},
                         'config': config, 'config_sha256': 'b' * 64}}


class CatalogTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(state, 'active_catalog', return_value=ROOT / 'catalog')
        patcher.start()
        self.addCleanup(patcher.stop)


class Recipe(unittest.TestCase):
    def test_wallabag_keeps_its_database_in_a_volume_included_in_backups(self):
        volume = next(v for v in current_recipe()['container_contract']['volumes'] if v['container_path'] == DATA)
        self.assertEqual(volume['installation_choice'], ['managed-volume'])
        self.assertTrue(volume['required'])
        self.assertEqual(volume['managed_volume'], {'backup': True, 'default_size_gb': 4})
        profile = current_recipe()['proxmox']['installer_profile']
        self.assertEqual(profile['volumes_from_rootfs'], [{'container_path': DATA}])
        # The images volume keeps its preparation; the data volume keeps the
        # owner the image gives it (nobody), which its entrypoint expects.
        self.assertNotIn(DATA, [item['container_path'] for item in profile['volume_preparations']])

    def test_every_catalog_file_that_carries_the_recipe_declares_it(self):
        for name in ('apps', 'overlays'):
            text = (ROOT / 'catalog' / name / 'wallabag.json').read_text()
            data = json.loads(text)
            self.assertIn(DATA, [v['container_path'] for v in data['container_contract']['volumes']], name)
            self.assertEqual(data['proxmox']['installer_profile']['volumes_from_rootfs'], [{'container_path': DATA}])
        policy = json.loads((ROOT / 'catalog' / 'volume-policy.json').read_text())
        self.assertEqual(policy['sizes']['wallabag'][DATA], 4)

    def test_every_declaration_of_the_catalog_names_a_volume_of_its_recipe(self):
        catalog = Catalog(ROOT)
        names = {path.stem for name in ('apps', 'overlays', 'curated')
                 for path in (ROOT / 'catalog' / name).glob('*.json') if '"volumes_from_rootfs"' in path.read_text()}
        self.assertIn('wallabag', names)
        for name in names:
            template = catalog.compose(name)
            volumes = {v['container_path']: v for v in template['container_contract']['volumes']}
            self.assertFalse(state.stacked(template), name)
            for path in state.rootfs_volume_targets(template):
                self.assertIn('managed-volume', volumes[path]['installation_choice'], name)


class SavedRecipes(CatalogTest):
    def test_an_installation_made_before_gets_the_volume_on_the_storage_of_its_volumes(self):
        saved = record()
        candidate = copy.deepcopy(saved)
        self.assertEqual(transaction.follow_catalog_volumes(candidate, saved), [DATA])
        self.assertIn(DATA, [v['container_path'] for v in candidate['template']['container_contract']['volumes']])
        self.assertEqual(state.rootfs_volume_targets(candidate['template']), {DATA})
        mount = candidate['deployment']['mounts'][-1]
        self.assertEqual(mount, {'type': 'managed-volume', 'container_path': DATA, 'source': 'fast',
                                 'size_gb': 4, 'backup': True, 'read_only': False, 'create_if_missing': True})
        # The volume ids stay unique.
        ids = [v['id'] for v in candidate['template']['container_contract']['volumes']]
        self.assertEqual(len(ids), len(set(ids)))
        # Once the recipe has it, nothing more is added.
        self.assertEqual(transaction.follow_catalog_volumes(candidate, saved), [])

    def test_without_other_volumes_it_goes_on_the_storage_of_the_rootfs(self):
        saved = record(mounts=[])
        candidate = copy.deepcopy(saved)
        transaction.follow_catalog_volumes(candidate, saved)
        self.assertEqual(candidate['deployment']['mounts'][0]['source'], 'local-lvm')

    def test_the_update_follows_the_catalog_and_a_modify_does_not_until_it_rebuilds(self):
        saved = record()
        before = copy.deepcopy(saved)
        desired = transaction.candidate_contract(saved, 'update')
        self.assertEqual(saved, before)
        self.assertIn(DATA, [m['container_path'] for m in desired['deployment']['mounts']])
        proposal = {'operation': 'recreate', 'candidate': copy.deepcopy(saved),
                    'base_config_sha256': saved['observed']['config_sha256']}
        recreate = transaction.candidate_contract(saved, 'recreate', proposal)
        # A native edit is decided on this candidate: no volume is added there.
        self.assertNotIn(DATA, [m['container_path'] for m in recreate['deployment']['mounts']])
        source = inspect.getsource(transaction.apply)
        self.assertLess(source.index('follow_catalog_volumes(candidate, record, before)'), source.index('preflight('))

    def test_the_full_name_of_the_image_is_the_same_image(self):
        saved = record()
        saved['template']['container_contract']['image']['reference'] = 'docker.io/wallabag/wallabag:2.6.19'
        candidate = copy.deepcopy(saved)
        self.assertEqual(transaction.follow_catalog_volumes(candidate, saved), [DATA])

    def test_a_definition_the_user_wrote_is_left_as_it_is(self):
        saved = record()
        saved['template']['proxmox']['custom_definition'] = True
        candidate = copy.deepcopy(saved)
        self.assertEqual(transaction.follow_catalog_volumes(candidate, saved), [])
        self.assertEqual(candidate, saved)

    def test_another_image_or_application_does_not_take_it(self):
        other = record()
        other['template']['container_contract']['image']['reference'] = 'docker.io/example/wallabag:latest'
        renamed = record()
        renamed['template']['id'] = 'image-wallabag-custom'
        for saved in (other, renamed):
            candidate = copy.deepcopy(saved)
            self.assertEqual(transaction.follow_catalog_volumes(candidate, saved), [])
            self.assertEqual(candidate, saved)

    def test_a_stack_member_is_left_as_it_is(self):
        saved = record()
        saved['stack_member'] = {'primary': 129}
        candidate = copy.deepcopy(saved)
        self.assertEqual(transaction.follow_catalog_volumes(candidate, saved), [])

    def test_a_mount_the_user_added_there_is_kept_and_nothing_is_moved(self):
        for path in (DATA, '/var/www/wallabag', DATA + '/db'):
            saved = record()
            saved['deployment']['mounts'].append({'type': 'host-bind', 'container_path': path, 'source': '/srv/w',
                                                  'size_gb': None, 'backup': False, 'read_only': False})
            candidate = copy.deepcopy(saved)
            self.assertEqual(transaction.follow_catalog_volumes(candidate, saved), [], path)
            self.assertEqual(candidate, saved)
            self.assertEqual(transaction.carried_rootfs_paths(saved, candidate['deployment'],
                                                              template=candidate['template']), [])

    def test_a_raw_mount_line_on_the_path_is_kept_too(self):
        saved = record()
        line = 'lxc.mount.entry: /srv/wallabag var/www/wallabag/data none bind,create=dir 0 0'
        candidate = copy.deepcopy(saved)
        self.assertEqual(transaction.follow_catalog_volumes(candidate, saved, f'arch: amd64\n{line}\n'.encode()), [])
        saved['deployment']['custom_lxc'] = [line]
        candidate = copy.deepcopy(saved)
        self.assertEqual(transaction.follow_catalog_volumes(candidate, saved), [])

    def test_a_new_installation_carries_nothing(self):
        installed = record(template=current_recipe())
        installed['deployment']['mounts'].append({'type': 'managed-volume', 'container_path': DATA, 'source': 'fast',
                                                  'size_gb': 4, 'backup': True, 'read_only': False})
        desired = transaction.candidate_contract(installed, 'update')
        self.assertEqual(transaction.rootfs_volume_paths(installed, desired['template'], desired['deployment']), [])
        self.assertEqual(transaction.carried_rootfs_paths(installed, desired['deployment'],
                                                          template=desired['template']), [])


@contextlib.contextmanager
def old_container(files):
    with tempfile.TemporaryDirectory() as root:
        for name, size in files:
            path = Path(root, name.lstrip('/'))
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, 'wb') as stream:
                stream.truncate(size)

        @contextlib.contextmanager
        def container_root(vmid, mount_stopped=True):
            yield Path(root)
        with patch('oci_carried_record.container_root', container_root):
            yield Path(root)


class Carried(CatalogTest):
    def desired(self):
        saved = record()
        return saved, transaction.candidate_contract(saved, 'update')

    def test_the_content_of_the_old_container_is_carried_into_the_new_volume(self):
        saved, desired = self.desired()
        self.assertEqual(transaction.rootfs_volume_paths(saved, desired['template'], desired['deployment']), [DATA])
        self.assertEqual(transaction.carried_rootfs_paths(saved, desired['deployment'],
                                                          template=desired['template']), [DATA])
        # Without the recipe of the operation nothing is moved, as before.
        self.assertEqual(transaction.carried_rootfs_paths(saved, desired['deployment']), [])

    def test_the_room_of_the_carried_database_is_counted_before_stopping(self):
        saved, desired = self.desired()
        with old_container([(DATA + '/db/wallabag.sqlite', 50 * 1024 * 1024)]):
            carried = transaction.carried_rootfs_paths(saved, desired['deployment'], template=desired['template'])
            room = transaction.rootfs_carry_room(130, saved, desired['deployment'], carried)
            self.assertGreaterEqual(room, 50 * 1024 * 1024)
            self.assertGreaterEqual(work_backup.carry_room(130, saved, desired['deployment'], desired['template']),
                                    50 * 1024 * 1024)
        source = inspect.getsource(transaction.apply)
        self.assertIn("template=candidate['template'])", source)
        self.assertLess(source.index('carried_rootfs_paths(record'), source.index('rootfs_carry_room('))
        self.assertLess(source.index('rootfs_carry_room('), source.index('work_backup.locate('))
        self.assertLess(source.index('fit_rootfs_volumes('), source.index("stop(vmid, record['deployment']"))

    def test_the_volume_grows_to_hold_a_database_bigger_than_its_size(self):
        saved, desired = self.desired()
        with old_container([(DATA + '/db/wallabag.sqlite', 10 * 1024 ** 3)]):
            transaction.fit_rootfs_volumes(130, desired['deployment'], [DATA])
        mount = next(m for m in desired['deployment']['mounts'] if m['container_path'] == DATA)
        self.assertGreaterEqual(mount['size_gb'], 13)
        saved, desired = self.desired()
        with old_container([(DATA + '/db/wallabag.sqlite', 1024 ** 2)]):
            transaction.fit_rootfs_volumes(130, desired['deployment'], [DATA])
        self.assertEqual(next(m for m in desired['deployment']['mounts'] if m['container_path'] == DATA)['size_gb'], 4)

    def test_a_data_path_behind_a_link_stops_before_anything_is_stopped(self):
        saved, desired = self.desired()
        with old_container([]) as root:
            (root / 'var' / 'www' / 'wallabag').mkdir(parents=True)
            (root / 'var' / 'www' / 'wallabag' / 'data').symlink_to('/etc')
            with self.assertRaisesRegex(ValueError, DATA):
                transaction.fit_rootfs_volumes(130, desired['deployment'], [DATA])

    def test_a_stack_member_keeps_the_refusal(self):
        saved, desired = self.desired()
        with self.assertRaisesRegex(ValueError, DATA):
            transaction.carried_rootfs_paths(saved, desired['deployment'], coordinated={'stack': 1},
                                             template=desired['template'])

    def test_a_path_the_image_declares_as_a_volume_moves_instead_of_being_refused(self):
        saved, desired = self.desired()
        saved['observed']['image']['defaults']['Volumes'] = {DATA: {}}
        self.assertEqual(transaction.carried_rootfs_paths(saved, desired['deployment'],
                                                          template=desired['template']), [DATA])
        with self.assertRaisesRegex(ValueError, DATA):
            transaction.carried_rootfs_paths(saved, desired['deployment'])

    def test_modify_adding_the_volume_again_rebuilds_the_container(self):
        saved = record(template=current_recipe())
        candidate = copy.deepcopy(saved)
        candidate['deployment']['mounts'].append({'type': 'managed-volume', 'container_path': DATA, 'source': 'fast',
                                                  'size_gb': 4, 'backup': True, 'read_only': False})
        config = (f"arch: amd64\ndescription: proxmenux-instance={saved['installation_id']}\n"
                  f"mp0: fast:vm-130-disk-1,mp={IMAGES},backup=1,size=16G\n").encode()
        self.assertIsNone(native_modify.changes(saved, candidate, config))
        self.assertEqual(transaction.rootfs_volume_paths(saved, candidate['template'], candidate['deployment']), [DATA])

    def modify_adding_the_volume(self, saved):
        edited = copy.deepcopy(saved)
        edited['deployment']['mounts'].append({'type': 'managed-volume', 'container_path': DATA, 'source': 'fast',
                                               'size_gb': 2, 'backup': True, 'read_only': False,
                                               'create_if_missing': True})
        proposal = {'operation': 'recreate', 'candidate': edited,
                    'base_config_sha256': saved['observed']['config_sha256']}
        return transaction.candidate_contract(saved, 'recreate', proposal)

    def test_modify_adding_the_volume_to_an_installation_made_before_moves_the_data_into_it(self):
        # The saved recipe of an installation made before has no entry for it;
        # the Modify did not apply the options of the current catalog.
        saved = record()
        before = copy.deepcopy(saved)
        candidate = self.modify_adding_the_volume(saved)
        self.assertEqual(saved, before)
        self.assertEqual(state.rootfs_volume_targets(candidate['template']), {DATA})
        volume = next(v for v in candidate['template']['container_contract']['volumes'] if v['container_path'] == DATA)
        self.assertEqual(volume['installation_choice'], ['managed-volume'])
        self.assertEqual([v['container_path'] for v in candidate['template']['container_contract']['volumes']].count(DATA), 1)
        config = (f"arch: amd64\ndescription: proxmenux-instance={saved['installation_id']}\n"
                  f"mp0: fast:vm-130-disk-1,mp={IMAGES},backup=1,size=16G\n").encode()
        # Not attached in place over the database: the container is rebuilt.
        self.assertIsNone(native_modify.changes(saved, candidate, config))
        self.assertEqual(transaction.rootfs_volume_paths(saved, candidate['template'], candidate['deployment']), [DATA])
        self.assertEqual(transaction.carried_rootfs_paths(saved, candidate['deployment'],
                                                          template=candidate['template']), [DATA])
        # The rebuild adds nothing more on top of the volume of the user.
        rebuilt = copy.deepcopy(candidate)
        self.assertEqual(transaction.follow_catalog_volumes(rebuilt, saved, config), [])
        self.assertEqual([m['container_path'] for m in rebuilt['deployment']['mounts']].count(DATA), 1)
        # Without a volume on the path, the recipe stays as it was saved.
        proposal = {'operation': 'recreate', 'candidate': copy.deepcopy(saved),
                    'base_config_sha256': saved['observed']['config_sha256']}
        self.assertEqual(transaction.candidate_contract(saved, 'recreate', proposal)['template'], saved['template'])

    def test_modify_adding_the_volume_where_a_mount_holds_the_path_moves_nothing(self):
        line = 'lxc.mount.entry: /srv/wallabag var/www/wallabag/data none bind,create=dir 0 0'
        saved = record(config=f'arch: amd64\n{line}\n')
        candidate = self.modify_adding_the_volume(saved)
        self.assertEqual(candidate['template'], saved['template'])
        self.assertEqual(transaction.rootfs_volume_paths(saved, candidate['template'], candidate['deployment']), [])


class Room(unittest.TestCase):
    def desired(self, source, size_gb=13):
        return {'mounts': [{'type': 'managed-volume', 'container_path': IMAGES, 'source': source, 'size_gb': 16},
                           {'type': 'managed-volume', 'container_path': DATA, 'source': source,
                            'size_gb': size_gb}]}

    def check(self, free, source, content):
        with patch.object(transaction, 'storages_free', return_value=free):
            transaction.check_rootfs_volume_room(self.desired(source), {DATA: content})

    def test_a_thick_lvm_without_room_for_the_volume_is_refused_before_anything_stops(self):
        with self.assertRaisesRegex(ValueError, 'thick'):
            self.check({'thick': ('lvm', 12 * 1024 ** 3)}, 'thick', 1024 ** 2)
        self.check({'thick': ('lvm', 14 * 1024 ** 3)}, 'thick', 1024 ** 2)
        source = inspect.getsource(transaction.apply)
        self.assertIn('check_rootfs_volume_room(candidate', source)
        self.assertLess(source.index('check_rootfs_volume_room('), source.index("stop(vmid, record['deployment']"))

    def test_elsewhere_the_content_it_takes_must_fit(self):
        with self.assertRaisesRegex(ValueError, 'tank'):
            self.check({'tank': ('zfspool', 5 * 1024 ** 3)}, 'tank', 10 * 1024 ** 3)
        # The size of the volume is not taken at once on a thin storage.
        self.check({'tank': ('zfspool', 11 * 1024 ** 3)}, 'tank', 10 * 1024 ** 3)

    def test_a_storage_that_cannot_be_read_is_not_checked(self):
        self.check({}, 'thick', 10 * 1024 ** 3)
        with patch.object(transaction, 'storages_free', side_effect=OSError('pvesm')):
            transaction.check_rootfs_volume_room(self.desired('thick'), {DATA: 10 * 1024 ** 3})

    def test_fit_returns_the_content_of_each_path(self):
        saved = record()
        with patch.object(state, 'active_catalog', return_value=ROOT / 'catalog'):
            desired = transaction.candidate_contract(saved, 'update')
        with old_container([(DATA + '/db/wallabag.sqlite', 3 * 1024 ** 2)]):
            content = transaction.fit_rootfs_volumes(130, desired['deployment'], [DATA])
        self.assertGreaterEqual(content[DATA], 3 * 1024 ** 2)


class ModifyCatalog(unittest.TestCase):
    """Modify > apply the options of the current catalog template, on an
    installation made before the recipe kept the data path in a volume."""

    class UI:
        def __init__(self):
            self.shown, self.choices = [], []

        def confirm(self, _message, default=False):
            return True

        def info(self, message):
            self.shown.append(message)

        def ask(self, _message, default=''):
            return default

        def password(self, _message):
            return 'secret'

        def choose(self, message, options, default=None, **_):
            self.choices.append((message, [key for key, _ in options]))
            return options[0][0]

    def refresh(self, saved):
        from proxmenux_oci import recreation
        candidate = copy.deepcopy(saved)
        ui = self.UI()
        recreation.refresh_template(candidate, ui)
        return candidate, ui

    def test_the_volume_is_added_without_asking_and_the_rebuild_moves_the_data(self):
        saved = record()
        candidate, ui = self.refresh(saved)
        self.assertNotIn(DATA, [message for message, _ in ui.choices])
        self.assertFalse(any('created empty' in text for text in ui.shown))
        self.assertTrue(any(DATA in text and 'moved into it' in text for text in ui.shown))
        mount = next(m for m in candidate['deployment']['mounts'] if m['container_path'] == DATA)
        self.assertEqual(mount, {'type': 'managed-volume', 'container_path': DATA, 'source': 'fast',
                                 'size_gb': 4, 'backup': True, 'read_only': False, 'create_if_missing': True})
        self.assertEqual(transaction.rootfs_volume_paths(saved, candidate['template'], candidate['deployment']),
                         [DATA])
        self.assertEqual(transaction.carried_rootfs_paths(saved, candidate['deployment'],
                                                          template=candidate['template']), [DATA])
        transaction.required_paths_kept(saved, candidate)

    def test_a_mount_above_the_path_keeps_it_and_the_recipe_does_not_ask_for_it(self):
        saved = record()
        saved['deployment']['mounts'].append({'type': 'host-bind', 'container_path': '/var/www/wallabag',
                                              'source': '/srv/w', 'size_gb': None, 'backup': False,
                                              'read_only': False})
        candidate, ui = self.refresh(saved)
        self.assertNotIn(DATA, [m['container_path'] for m in candidate['deployment']['mounts']])
        self.assertNotIn(DATA, [v['container_path'] for v in candidate['template']['container_contract']['volumes']])
        self.assertEqual(state.rootfs_volume_targets(candidate['template']), set())
        transaction.required_paths_kept(saved, candidate)

    def test_a_raw_mount_line_or_a_tmpfs_on_the_path_keeps_it_as_an_update_does(self):
        line = 'lxc.mount.entry: /srv/wallabag var/www/wallabag/data none bind,create=dir 0 0'
        raw = record()
        raw['deployment']['custom_lxc'] = [line]
        observed = record(config=f'arch: amd64\n{line}\n')
        tmpfs = record()
        tmpfs['deployment']['tmpfs_mounts'] = [{'container_path': DATA, 'size_mb': 64}]
        for saved in (raw, observed, tmpfs):
            candidate, ui = self.refresh(saved)
            self.assertNotIn(DATA, [m['container_path'] for m in candidate['deployment']['mounts']])
            self.assertNotIn(DATA, [v['container_path'] for v in candidate['template']['container_contract']['volumes']])
            self.assertEqual(state.rootfs_volume_targets(candidate['template']), set())
            # The update keeps it the same way.
            with patch.object(state, 'active_catalog', return_value=ROOT / 'catalog'):
                self.assertEqual(transaction.follow_catalog_volumes(copy.deepcopy(saved), saved), [])

    def test_a_new_path_offers_only_the_modes_its_recipe_allows(self):
        saved = record()
        saved['template']['container_contract']['volumes'] = [
            volume for volume in saved['template']['container_contract']['volumes']
            if volume['container_path'] != IMAGES]
        saved['deployment']['mounts'] = []
        latest = current_recipe()
        latest['container_contract']['volumes'][0]['installation_choice'] = ['managed-volume']
        with patch.object(Catalog, 'compose', return_value=latest):
            candidate, ui = self.refresh(saved)
        self.assertIn((f'Persistence for {IMAGES}', ['managed-volume']), ui.choices)
        self.assertTrue(any('created empty' in text for text in ui.shown))


def gnu_tar():
    try:
        return b'GNU tar' in subprocess.run(['tar', '--version'], capture_output=True).stdout
    except OSError:
        return False


@unittest.skipUnless(gnu_tar(), 'GNU tar is needed')
class Restore(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.old, self.new = self.folder / 'old', self.folder / 'new'
        db = self.old / DATA.lstrip('/') / 'db'
        db.mkdir(parents=True)
        (db / 'wallabag.sqlite').write_bytes(b'SQLite format 3\x00' + b'u' * 4096)
        (db / 'wallabag.sqlite-wal').write_bytes(b'w' * 100)
        os.chmod(db, 0o750)
        self.archive = self.folder / 'carry.tar'
        self.assertEqual(carry.save(self.old, [DATA], self.archive), [DATA])
        # The new volume, mounted where the image keeps its empty database.
        self.volume = self.new / DATA.lstrip('/')
        (self.volume / 'lost+found').mkdir(parents=True)

    def test_the_new_volume_takes_the_database_of_the_old_container(self):
        carry.restore(self.new, self.archive, [DATA], [IMAGES, DATA])
        db = self.volume / 'db'
        self.assertEqual((db / 'wallabag.sqlite').read_bytes(), b'SQLite format 3\x00' + b'u' * 4096)
        self.assertEqual((db / 'wallabag.sqlite-wal').read_bytes(), b'w' * 100)
        self.assertEqual(os.stat(db).st_mode & 0o777, 0o750)
        # The folder the volume is mounted on is never removed.
        self.assertTrue(self.volume.is_dir())

    def test_a_volume_that_already_holds_data_is_never_written_over(self):
        (self.volume / 'db').mkdir()
        (self.volume / 'db' / 'wallabag.sqlite').write_bytes(b'other')
        with self.assertRaisesRegex(ValueError, 'already holds data'):
            carry.restore(self.new, self.archive, [DATA], [DATA])
        self.assertEqual((self.volume / 'db' / 'wallabag.sqlite').read_bytes(), b'other')

    def test_the_command_reads_the_volumes_of_the_deployment(self):
        deployment = self.folder / 'deployment.json'
        deployment.write_text(json.dumps({
            'mounts': [{'container_path': DATA}],
            'transaction_rootfs_carry': {'archive': str(self.archive), 'paths': [DATA]}}))
        done = subprocess.run([sys.executable, str(ROOT / 'remote' / 'oci_rootfs_carry.py'), 'restore',
                               str(self.new), str(deployment)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((self.volume / 'db' / 'wallabag.sqlite').is_file())
        self.assertTrue((self.volume / 'lost+found').is_dir())


def function(name):
    found = re.search(rf'^{name}\(\) \{{\n.*?^\}}\n', INSTALLER, re.S | re.M)
    assert found, name
    return found.group(0)


def linux_shell():
    try:
        done = subprocess.run(['bash', '-c', 'declare -A x=(); readlink -e / >/dev/null'], capture_output=True)
        return done.returncode == 0 and shutil.which('jq') is not None
    except OSError:
        return False


@unittest.skipUnless(linux_shell(), 'bash 4, GNU readlink and jq are needed')
class Seeds(unittest.TestCase):
    """The image ships default content at the path of the new volume (an
    empty wallabag.sqlite): a volume that takes the content of the old
    container must not be filled from the image as well, or the installer
    refuses a volume that already holds data."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.rootfs = self.folder / 'rootfs'
        for path, name in ((DATA + '/db', 'wallabag.sqlite'), (IMAGES, '.gitkeep')):
            directory = self.rootfs / path.lstrip('/')
            directory.mkdir(parents=True)
            (directory / name).write_bytes(b'')

    def run_installer(self, deployment, carried_content=False, transaction=True):
        deployment_file = self.folder / 'deployment.json'
        deployment_file.write_text(json.dumps(deployment))
        template_file = self.folder / 'template.json'
        template_file.write_text(json.dumps({'proxmox': {'installer_profile': {}}}))
        body = '\n'.join(function(name) for name in (
            'is_reused_managed_mount', 'is_carried_volume', 'cleanup_volume_seed_staging',
            'capture_volume_seeds', 'apply_volume_seeds')).replace('/var/lib/lxc/${VMID}/rootfs', '$TEST_ROOTFS')
        # The new volume is mounted on its path once the mounts are added, and
        # the carried content of the old container is put in it then.
        fill = (f'find "$TEST_ROOTFS{DATA}" -mindepth 1 -delete && mkdir -p "$TEST_ROOTFS{DATA}/db" '
                f'&& printf old > "$TEST_ROOTFS{DATA}/db/wallabag.sqlite"' if carried_content
                else f'find "$TEST_ROOTFS{DATA}" "$TEST_ROOTFS{IMAGES}" -mindepth 1 -delete')
        script = f'''
VMID=130
TEMPLATE_FILE={template_file}
DEPLOYMENT_FILE={deployment_file}
SCRIPT_DIR={self.folder}
{"PROXMENUX_OCI_TRANSACTION=" + str(self.folder / "journal.json") if transaction else ""}
VOLUME_SEED_STAGE_ROOT=""
VOLUME_SEED_TARGETS=()
VOLUME_SEED_STAGES=()
VOLUME_SEED_MOUNT_TYPES=()
VOLUME_SEEDED_NOW=()
mount_ct_rootfs() {{ :; }}
pct() {{ :; }}
oci_quiet() {{ :; }}
oci_log() {{ echo "LOG $*"; }}
translate() {{ echo "$1"; }}
die() {{ echo "DIE $*"; exit 3; }}
{body}
capture_volume_seeds
{fill}
apply_volume_seeds && echo "SEEDED ${{VOLUME_SEEDED_NOW[*]:-}}" || echo REFUSED
'''
        env = dict(os.environ, TEST_ROOTFS=str(self.rootfs))
        return subprocess.run(['bash', '-c', script], capture_output=True, text=True, env=env)

    def deployment(self, carried):
        result = {'mounts': [{'type': 'managed-volume', 'container_path': IMAGES},
                             {'type': 'managed-volume', 'container_path': DATA}],
                  'transaction_reuse_mounts': [{'container_path': IMAGES, 'key': 'mp0'}]}
        if carried:
            result['transaction_rootfs_carry'] = {'archive': '/x/rootfs-carry.tar', 'paths': [DATA]}
        return result

    def test_the_volume_that_takes_the_old_content_is_not_filled_from_the_image(self):
        done = self.run_installer(self.deployment(carried=True), carried_content=True)
        self.assertIn('SEEDED', done.stdout, done.stdout + done.stderr)
        self.assertNotIn('REFUSED', done.stdout)
        self.assertEqual((self.rootfs / DATA.lstrip('/') / 'db' / 'wallabag.sqlite').read_text(), 'old')

    def test_filled_from_the_image_as_well_it_would_be_refused(self):
        # What the change prevents: the copy of the image staged for a volume
        # that the content of the old container has already filled.
        done = self.run_installer(self.deployment(carried=False), carried_content=True)
        self.assertIn('REFUSED', done.stdout, done.stdout + done.stderr)

    def test_a_new_installation_fills_the_volume_with_the_defaults_of_the_image(self):
        deployment = {'mounts': [{'type': 'managed-volume', 'container_path': IMAGES},
                                 {'type': 'managed-volume', 'container_path': DATA}]}
        done = self.run_installer(deployment, transaction=False)
        self.assertIn(f'SEEDED {IMAGES} {DATA}', done.stdout, done.stdout + done.stderr)
        self.assertTrue((self.rootfs / DATA.lstrip('/') / 'db' / 'wallabag.sqlite').is_file())


class Installer(unittest.TestCase):
    def test_a_carried_volume_is_not_seeded_and_keeps_the_owners_of_its_content(self):
        capture = function('capture_volume_seeds')
        self.assertEqual(capture.count('is_carried_volume "$target"'), 2)
        self.assertIn('is_reused_managed_mount "$preparation_mount_path" || is_carried_volume '
                      '"$preparation_mount_path"', INSTALLER)

    def test_the_content_is_put_in_place_before_the_volumes_are_prepared(self):
        self.assertLess(INSTALLER.index('\nrestore_carried_rootfs\n'),
                        INSTALLER.index('\nprepare_managed_format_directories "/var/lib/lxc/${VMID}/rootfs"\n'))
        self.assertLess(INSTALLER.index('\nrestore_carried_rootfs\n'), INSTALLER.index('\napply_installer_profile\n'))
        # The mounts are added before the content of the rootfs is restored.
        self.assertLess(INSTALLER.index("while IFS=$'\\t' read -r TYPE TARGET"),
                        INSTALLER.index('\nrestore_carried_rootfs\n'))


if __name__ == '__main__':
    unittest.main()
