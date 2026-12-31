"""Moving the database of an application to another PostgreSQL major version
is an action of its own: nothing else changes the version, it is refused
before anything is touched unless every condition is met, and whatever step
it stops in, the volume is left free for the restore of the backup."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'src')]
import oci_database_upgrade as upgrade  # noqa: E402
import oci_installation_state as installation  # noqa: E402
import oci_stack_adapters as adapters  # noqa: E402
import oci_stack_native as native  # noqa: E402
from proxmenux_oci import management  # noqa: E402

IMMICH = 'install_immich_stack.sh'
DECLARED = adapters.ADAPTERS[IMMICH]['database_upgrade']
ROLES = {122: 'server', 123: 'machine-learning', 124: 'database', 125: 'valkey'}
IMAGE = 'ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0'


def image(major=None):
    return {'defaults': {'Env': [f'PG_MAJOR={major}'] if major else []}, 'manifest_digest': 'sha256:' + 'a' * 64}


def record(vmid, major='14', layout='replay_profile'):
    return {'vmid': vmid, 'installation_id': f'id-{vmid}', 'status': 'installed',
            'template': {'container_contract': {'image': {'reference': IMAGE}}},
            'deployment': {layout: {'adapter': IMMICH, 'role': ROLES[vmid]},
                           'rootfs': {'storage': 'local-lvm', 'size_gb': 8}, 'mounts': []},
            'observed': {'image': image(major if vmid == 124 else None), 'config': ''}}


def application(major='14', layout='replay_profile'):
    records = [record(vmid, major, layout) for vmid in ROLES]
    primary = dict(records[0], native_stack_intent={'adapter': {'name': IMMICH}},
                   stack={'members': records, 'deployment': {'services': []}})
    return primary, records


CONFIG = b'''cores: 2
memory: 2048
mp0: local-lvm:vm-124-disk-1,mp=/var/lib/postgresql/data,backup=1,size=32G
rootfs: local-lvm:vm-124-disk-0,size=8G
unprivileged: 1
description: id-124
lxc.environment.runtime: PGDATA=/var/lib/postgresql/data/pgdata
lxc.environment.runtime: POSTGRES_USER=postgres
lxc.environment.runtime: POSTGRES_DB=immich
lxc.environment.runtime: POSTGRES_PASSWORD=secret
lxc.environment.runtime: OTHER=kept out
'''


class Offer(unittest.TestCase):
    def test_only_the_version_the_adapter_declares_is_offered(self):
        for layout in ('replay_profile', 'rootfs_replay'):
            self.assertEqual(adapters.offered_database_upgrade(*application(layout=layout)), ('14', '19'))
        for major in ('13', '16', '19', None):
            self.assertIsNone(adapters.offered_database_upgrade(*application(major)))

    def test_other_applications_are_not_offered_one(self):
        primary, records = application()
        primary['native_stack_intent'] = {'adapter': {'name': 'install_tandoor_stack.sh'}}
        self.assertIsNone(adapters.offered_database_upgrade(primary, records))
        self.assertIsNone(adapters.offered_database_upgrade({'stack': {'members': []}}, []))

    def test_a_stack_rebuilt_by_an_update_is_recognised_by_its_members(self):
        primary, records = application()
        del primary['native_stack_intent']
        self.assertEqual(adapters.offered_database_upgrade(primary, records), ('14', '19'))

    def test_the_plan_names_the_container_of_the_database(self):
        plan = upgrade.plan(*application())
        self.assertEqual((plan['vmid'], plan['from'], plan['to']), (124, '14', '19'))
        json.dumps(plan)
        with self.assertRaisesRegex(ValueError, 'no database upgrade available'):
            upgrade.plan(*application('19'))


class Transition(unittest.TestCase):
    def test_only_the_declared_change_is_accepted(self):
        installation.validate_database_transition(image('14'), image('19'), ('14', '19'))
        for old, new, allowed in (('14', '19', None), ('14', '18', ('14', '19')), ('16', '19', ('14', '19')),
                                  ('19', '14', ('14', '19')), ('14', None, ('14', '19'))):
            with self.assertRaisesRegex(ValueError, 'must be migrated'):
                installation.validate_database_transition(image(old), image(new), allowed)


class FakeAdapter:
    def __init__(self, folder, running=True):
        self.records = {vmid: record(vmid) for vmid in ROLES}
        self.plan = {'primary_vmid': 122, 'database_upgrade': upgrade.plan(*application())}
        self.journal = Path(folder) / 'transaction.json'
        self.running = running
        self.rows_before = {'immich': ['public.asset 12']}

    def database_upgrade(self):
        return self.plan['database_upgrade']

    def is_running(self, vmid):
        return self.running(vmid) if callable(self.running) else self.running

    def exec_ready(self, vmid, argv, deadline):
        return True


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.adapter = FakeAdapter(temp.name)
        self.config, self.commands = CONFIG, []
        for target, value in ((upgrade.member_tx, {'owned': lambda vmid, marker: self.config, 'run': self.run_command,
                                                   'log': lambda text: None}),
                              (upgrade, {'translate': lambda text: text})):
            for name, function in value.items():
                patcher = patch.object(target, name, function)
                patcher.start()
                self.addCleanup(patcher.stop)

    def run_command(self, *command):
        self.commands.append(command)
        return b''


class Preflight(Case):
    def setUp(self):
        super().setUp()
        self.answers = {'node': '[4,0,1]', 'cat': '14', 'ls': 'PG_VERSION\nbase', 'stat': 'ext2/ext3',
                        'du': f'{10 * upgrade.GIB}\t/data', 'df': f'Avail\n{20 * upgrade.GIB}'}
        self.columns = '0'
        for name, function in (('inside', lambda vmid, *command: self.answers[command[0]]),
                               ('sql', lambda vmid, user, name, query: 'immich\npostgres' if query == upgrade.DATABASES
                                else self.columns)):
            patcher = patch.object(upgrade, name, function)
            patcher.start()
            self.addCleanup(patcher.stop)

    def refused(self, text):
        with self.assertRaisesRegex(ValueError, text):
            upgrade.preflight(self.adapter)
        self.assertEqual(self.commands, [])

    def test_a_healthy_application_passes(self):
        self.assertEqual(upgrade.preflight(self.adapter), ('postgres', 'immich'))
        self.answers['node'] = '[5,1,0]'
        upgrade.preflight(self.adapter)

    def test_it_only_starts_from_a_running_application(self):
        self.adapter.running = lambda vmid: vmid != 123
        self.refused('Start the application')

    def test_an_older_application_is_updated_first(self):
        for version in ('[4,0,0]', '[3,2,4]'):
            self.answers['node'] = version
            self.refused(r'at least version 4\.0\.1')
        self.answers['node'] = 'nothing'
        self.refused('could not be read')

    def test_a_version_or_directory_that_is_not_the_installed_one(self):
        self.answers['cat'] = '16'
        self.refused('not of the version')
        self.config = CONFIG.replace(b'data/pgdata', b'data/other')
        self.refused('not in the directory')

    def test_the_result_of_another_upgrade_is_never_overwritten(self):
        for name in ('19', '14.bak'):
            self.answers['ls'] = f'PG_VERSION\n{name}'
            self.refused(f'already holds.*{name}')

    def test_a_volume_without_backup_or_from_the_host_is_refused(self):
        for changed in (CONFIG.replace(b'backup=1', b'backup=0'), CONFIG.replace(b',backup=1', b''),
                        CONFIG.replace(b'local-lvm:vm-124-disk-1', b'/mnt/pg')):
            self.config = changed
            self.refused('managed by Proxmox')

    def test_the_file_system_and_the_extensions_of_the_new_version(self):
        self.columns = '3'
        self.refused(r'extension.*vectors')
        self.columns = '0'
        self.answers['stat'] = 'nfs'
        self.refused('file system.*nfs')

    def test_the_space_of_a_second_copy_is_needed(self):
        self.answers['df'] = f'Avail\n{14 * upgrade.GIB - 1}'
        self.refused(r'not enough free space.*mp0.*14\.0 GB')
        self.answers['df'] = f'Avail\n{14 * upgrade.GIB}'
        upgrade.preflight(self.adapter)


class Conversion(Case):
    DONE = '2026 [major-upgrade] LOG:  Major upgrade 14 -> 19 complete\n'

    def setUp(self):
        super().setUp()
        self.log = self.adapter.journal.parent / 'database-upgrade.log'
        self.after, self.version, self.stopped = {'immich': ['public.asset 12']}, '19', []
        self.lock = 'mounted'
        self.released = []
        fakes = ((upgrade.os.path, 'ismount', lambda path: True), (upgrade, 'READY_TIMEOUT', 0),
                 (upgrade.time, 'sleep', lambda seconds: None), (upgrade, 'msg_progress', lambda text: None),
                 (upgrade, 'row_counts', lambda vmid, user: self.after),
                 (upgrade, 'inside', lambda vmid, *command: self.version),
                 (upgrade.member_tx, 'stop', lambda vmid, *rest: self.stopped.append(vmid)),
                 (upgrade.member_tx, 'volumes_in_use', lambda vmid: {'mp0': 40}),
                 (upgrade.oci_mount_lock, 'lock_of', lambda vmid: self.lock),
                 (upgrade.oci_mount_lock, 'release', lambda vmid, run: self.released.append(vmid)))
        for target, name, value in fakes:
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_data_is_converted_in_the_volume_of_the_database(self):
        self.log.write_text(self.DONE)
        upgrade.convert(self.adapter, 900)
        source = '/var/lib/lxc/124/rootfs/var/lib/postgresql/data'
        self.assertEqual(self.commands[:3], [
            ('pct', 'mount', '124'), ('pct', 'set', '900', '--mp0', f'{source},mp=/var/lib/postgresql/data'),
            ('pct', 'start', '900')])
        self.assertEqual((self.stopped, self.released), ([900], [124]))
        # What a restore writes is what there was before the second copy.
        self.assertEqual(upgrade.noted_use(self.adapter), {'mp0': 40})

    def test_every_failure_leaves_the_volume_free(self):
        cases = {'did not finish': lambda: (self.log.write_text('ERROR: no space\n'), setattr(self.adapter, 'running', False)),
                 'expected version': lambda: (self.log.write_text(self.DONE), setattr(self, 'version', '18')),
                 'same data': lambda: (self.log.write_text(self.DONE), setattr(self, 'after', {'immich': ['public.asset 11']}))}
        for text, prepare in cases.items():
            with self.subTest(text):
                self.adapter.running, self.version, self.released = True, '19', []
                prepare()
                with self.assertRaisesRegex(ValueError, text):
                    upgrade.convert(self.adapter, 900)
                self.assertEqual(self.released, [124])

    def test_without_the_rows_of_the_previous_version_nothing_is_accepted(self):
        self.log.write_text(self.DONE)
        self.adapter.rows_before = {}
        self.after = {}
        with self.assertRaisesRegex(ValueError, 'same data'):
            upgrade.convert(self.adapter, 900)

    def test_the_temporary_container_only_gets_what_the_database_needs(self):
        lines = upgrade.directives(CONFIG, self.adapter.database_upgrade(), self.log)
        self.assertIn('lxc.environment.runtime: PGDATAOLD=/var/lib/postgresql/data/pgdata', lines)
        self.assertIn('lxc.environment.runtime: PGDATA=/var/lib/postgresql/data/pgdata/19', lines)
        self.assertIn('lxc.environment.runtime: POSTGRES_USER=postgres', lines)
        self.assertFalse([line for line in lines if 'OTHER' in line])

    def test_releasing_a_container_that_still_runs_stops_it_first(self):
        with patch.object(upgrade, 'parse_config', return_value={'mp0': 'x'}):
            upgrade.release(self.adapter, 900)
        self.assertEqual([command[:3] for command in self.commands],
                         [('pct', 'stop', '900'), ('pct', 'config', '900'), ('pct', 'set', '900')])
        self.lock, self.released = None, []
        upgrade.release(self.adapter, 900)
        self.assertEqual(self.released, [])


class Members(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.adapter = object.__new__(native.NativeAdapter)
        self.adapter.journal = Path(temp.name) / 'transaction.json'
        self.adapter.plan = {'primary_vmid': 122, 'database_upgrade': upgrade.plan(*application())}
        self.adapter.records = {vmid: record(vmid) for vmid in ROLES}
        self.adapter._marked_pending = True

    def test_the_other_containers_keep_their_image(self):
        with patch.object(native.instances, 'command', return_value=b''), \
             patch.object(native, 'resolve_archive', side_effect=AssertionError('no image is asked')):
            for vmid in (122, 123, 125):
                self.assertEqual(self.adapter.prepare(record(vmid), 'update'),
                                 {'archive': None, 'digest': 'sha256:' + 'a' * 64, 'unchanged': True})

    def test_the_database_asks_for_the_declared_image_and_change(self):
        with patch.object(native.instances, 'command', return_value=b''), \
             patch.object(native, 'resolve_archive', side_effect=RuntimeError('asked')) as resolve, \
             self.assertRaisesRegex(RuntimeError, 'asked'):
            self.adapter.prepare(record(124), 'update')
        self.assertEqual(resolve.call_args.kwargs, {'reference': DECLARED['image'], 'transition': ('14', '19')})

    def test_an_interrupted_upgrade_is_released_before_any_restore(self):
        self.adapter.new_probe = None
        folder = self.adapter.journal.parent / 'image-probes'
        folder.mkdir()
        for vmid, extra in ((900, {'database_upgrade': True}), (901, {})):
            (folder / f'{vmid}.json').write_text(json.dumps(
                {'vmid': vmid, 'marker': 'proxmenux-image-probe=x', **extra}))
        with patch.object(self.adapter, 'own_probe', return_value=True), \
             patch.object(native.database_upgrade, 'release') as release:
            self.adapter.release_stale_locks({'phase': 'replacing'})
        release.assert_called_once_with(self.adapter, 900)

    def test_the_database_is_released_when_the_temporary_container_was_removed_by_hand(self):
        folder = self.adapter.journal.parent / 'image-probes'
        folder.mkdir()
        (folder / '900.json').write_text(json.dumps(
            {'vmid': 900, 'marker': 'proxmenux-image-probe=x', 'database_upgrade': True}))
        with patch.object(self.adapter, 'own_probe', return_value=False), \
             patch.object(upgrade.oci_mount_lock, 'lock_of', return_value='mounted') as lock, \
             patch.object(upgrade.oci_mount_lock, 'release') as release:
            self.adapter.release_database_upgrade()
            lock.return_value = None
            self.adapter.release_database_upgrade()
        self.assertEqual([call.args[0] for call in release.call_args_list], [124])

    def room(self, free, fast=False):
        """The check before the stop, with 40 GB of data and `free` GB left."""
        gib = 1024 ** 3
        status = f'Name Type Status Total Used Available %\nlocal-lvm lvmthin active 0 0 {free * 1024 ** 2} 0%\n'
        usage = b'MP Volume Size Used Avail Use% Path\nmp0 local-lvm:vm-124-disk-1 120.0G 40.0G 80.0G 33.3 /var/lib/postgresql/data\n'

        def run(*command):
            if command[0] == 'pvesm':
                return status.encode()
            if command[1] == 'df':
                return usage if command[2] == '124' else b'MP\n'
            return CONFIG if command[2] == '124' else b'rootfs: local-lvm:vm-1-disk-0,size=8G\n'
        with patch.object(native.member_tx, 'run', run), patch.object(native.instances, 'command', run), \
             patch.object(native.zfs_recovery, 'plan', return_value=fast), \
             patch.object(native, 'translate', lambda text: text), \
             patch.object(upgrade, 'room', return_value=(50 * gib, 80 * gib)):
            self.adapter.check_restore_room()

    def test_the_second_copy_and_the_restore_both_have_room_in_the_storage(self):
        self.room(91)
        with self.assertRaisesRegex(ValueError, 'upgrade the database and to restore the backup.*Needed: 90.0 GB'):
            self.room(89)
        # A fast recovery only needs the room of the second copy.
        self.room(51, fast=True)
        with self.assertRaisesRegex(ValueError, 'Needed: 50.0 GB'):
            self.room(49, fast=True)
        self.adapter.plan = {'primary_vmid': 122}
        self.room(41)

    def test_the_restore_is_measured_without_the_second_copy(self):
        def run(*command):
            if command[0] == 'pvesm':
                return f'Name Type Status Total Used Available %\nlocal-lvm lvmthin active 0 0 {60 * 1024 ** 2} 0%\n'.encode()
            return b'MP Volume Size Used Avail Use% Path\nmp0 local-lvm:vm-124-disk-1 120.0G 80.0G 40.0G 66.6 /var/lib/postgresql/data\n'
        state = {'before_config': CONFIG.decode()}
        with patch.object(native.member_tx, 'run', run):
            with self.assertRaises(ValueError):
                native.member_tx.check_recovery_room(124, state, CONFIG, 'local-lvm', ['--mp0', 'x'])
            native.member_tx.check_recovery_room(124, dict(state, volumes_in_use={'mp0': 40 * 1024 ** 3}),
                                                 CONFIG, 'local-lvm', ['--mp0', 'x'])

    def test_an_ordinary_update_releases_nothing(self):
        self.adapter.plan = {'primary_vmid': 122}
        with patch.object(self.adapter, 'probes', side_effect=AssertionError('nothing to look for')):
            self.adapter.release_database_upgrade()

    def test_the_rows_are_counted_when_the_database_is_about_to_stop(self):
        with patch.object(native.member_tx, 'owned', return_value=CONFIG), \
             patch.object(native.database_upgrade, 'row_counts', return_value={'immich': []}) as counts:
            for phase, vmid, asked in (('stopping', 122, 0), ('recovering', 124, 0), ('stopping', 124, 1)):
                with patch.object(self.adapter, 'state', return_value={'phase': phase}):
                    self.adapter.count_rows(vmid)
                self.assertEqual(counts.call_count, asked)


class Menu(unittest.TestCase):
    def setUp(self):
        self.primary, records = application()
        self.records = {item['vmid']: item for item in records}
        self.records[122] = self.primary
        self.run = []

    def read(self, root, vmid):
        if vmid not in self.records:
            raise FileNotFoundError(vmid)
        return self.records[vmid]

    def manage(self, ui, action=None, arguments=(), blocked=False, previous=None):
        import oci_instances
        with patch.object(oci_instances, 'read', self.read), \
             patch.object(oci_instances, 'stack_primary', return_value=self.primary), \
             patch.object(oci_instances, 'updates_blocked', return_value=blocked), \
             patch.object(adapters, 'menu_ready', return_value=True), \
             patch.object(upgrade, 'previous_copy', return_value=previous), \
             patch.object(management, 'translate', lambda text: text), \
             patch.object(management, '_host_sources_consent', return_value=True), \
             patch.object(management, '_snapshots_consent', return_value=[]), \
             patch.object(management, '_work_backup_ready', return_value=True), \
             patch.object(management.images, 'offer_removal'), \
             patch.object(management, '_run_lifecycle', lambda command, title: self.run.append((command, title)) or True), \
             patch('oci_work_backup.file_storages', return_value=[{'storage': 'small', 'free': 1}, {'storage': 'big', 'free': 2}]):
            return management._manage_stack(ROOT, ui, {'vmid': 122}, action, arguments)

    def ui(self, answers=(), agree=True):
        answers = list(answers)
        asked = SimpleNamespace(options=[], messages=[], defaults=[])

        def choose(text, options, default=None, **_):
            asked.options.append([key for key, _ in options])
            return answers.pop(0) if answers else default

        def review(text, title=None, question=None, default=False, **_):
            asked.defaults.append(default)
            return agree
        asked.choose, asked.review = choose, review
        asked.message = lambda text, title=None: asked.messages.append(text)
        return asked

    def test_the_menu_offers_it_and_keeps_the_backup_unless_told_otherwise(self):
        ui = self.ui(['upgrade-database'])
        self.assertTrue(self.manage(ui))
        self.assertIn('upgrade-database', ui.options[0])
        self.assertNotIn('delete-database-copy', ui.options[0])
        self.assertEqual(ui.defaults, [False])
        command = self.run[0][0]
        self.assertIn('--upgrade-database', command)
        self.assertEqual(command[command.index('--keep-backup') + 1], 'big')
        self.manage(self.ui(['-']), 'upgrade-database')
        self.assertNotIn('--keep-backup', self.run[1][0])

    def test_the_storage_chosen_in_the_monitor_is_not_asked_again(self):
        ui = self.ui()
        self.manage(ui, 'upgrade-database', ['--keep-backup', 'pbs'])
        self.assertEqual(ui.options, [])
        self.assertEqual(self.run[0][0].count('--keep-backup'), 1)

    def test_it_is_not_offered_blocked_nor_on_another_version(self):
        ui = self.ui([None])
        self.manage(ui, blocked=True)
        self.assertNotIn('upgrade-database', ui.options[0])
        self.assertFalse(self.manage(self.ui(), 'upgrade-database', blocked=True))
        self.records[124]['observed']['image'] = image('19')
        ui = self.ui([None])
        self.manage(ui, previous=(124, '/data/14.bak', 5))
        self.assertNotIn('upgrade-database', ui.options[0])
        self.assertIn('delete-database-copy', ui.options[0])
        self.assertFalse(self.manage(self.ui(), 'upgrade-database'))
        self.assertEqual(self.run, [])

    def test_the_previous_copy_is_deleted_only_when_agreed(self):
        self.records[124]['observed']['image'] = image('19')
        previous = (124, '/data/14.bak', 5)
        self.manage(self.ui(['delete-database-copy'], agree=False), previous=previous)
        self.assertEqual(self.run, [])
        self.manage(self.ui(['delete-database-copy']), previous=previous)
        self.assertEqual(self.run[0][0][-2:], ['122', '--delete-previous'])

    def test_a_container_deleted_in_proxmox_does_not_close_the_menu(self):
        import oci_instances
        ui = self.ui([None])
        self.records.pop(125)
        with patch.object(oci_instances, 'read', self.read):
            self.assertIsNone(upgrade.previous_copy(ROOT, 122))
        self.manage(ui)
        self.assertIn('remove', ui.options[0])
        self.assertNotIn('upgrade-database', ui.options[0])

    def test_a_scheduled_run_never_does_it(self):
        with patch.object(management.os, 'geteuid', return_value=0), \
             patch.object(management.shutil, 'which', return_value='/usr/sbin/pct'), \
             patch.object(management.UnattendedUI, 'message'):
            self.assertEqual(management.direct_management(ROOT, 122, 'upgrade-database', unattended=True),
                             management.EXIT_FAILED)


class Catalog(unittest.TestCase):
    def test_new_installations_start_on_the_version_the_upgrade_reaches(self):
        for folder in ('apps', 'curated'):
            template = json.loads((ROOT / 'catalog' / folder / 'immich.json').read_text())
            service = next(item for item in template['compose_stack']['services'] if item['name'] == 'database')
            self.assertEqual((service['image'], service['compose']['image']), (DECLARED['image'],) * 2)
            self.assertEqual(service['compose']['environment']['PGDATA'], DECLARED['data'])

    def test_an_engine_that_cannot_upgrade_keeps_its_own_recipe(self):
        for folder in ('apps', 'overlays'):
            template = json.loads((ROOT / 'catalog' / folder / 'immich.json').read_text())
            self.assertEqual(template['proxmox']['installer_profile']['postgresql_major'], int(DECLARED['to']))


if __name__ == '__main__':
    unittest.main()
