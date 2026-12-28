"""What an application needs on another node or after a restore: the copy of
its record written when an operation ends, a seccomp profile every node
reads, and the watchdog it was registered with."""

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

import oci_carried_record as carried  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_remove  # noqa: E402
import oci_restore_recovery as recovery  # noqa: E402
import oci_runtime_settings as runtime_settings  # noqa: E402
import oci_stack_native as native  # noqa: E402
import oci_watchdog  # noqa: E402
from proxmenux_oci import management  # noqa: E402
import host_isolation  # noqa: E402

BUSY = 'Another OCI operation is using the instance registry. Wait for it to finish and open this menu again; no container is modified.'
UNCHECKED = 'The container could not be checked against its record. Try again later; the container was not modified.'
NOT_UPDATED ='The copy of the record inside the container could not be updated; it is updated again the next time the application is managed.'
APP = '83e373f2-5ccc-4548-9b89-22d0956d1c77'


class RegistryWaitTests(unittest.TestCase):
    """The check before an operation waits for the registry, and says when it
    could not look."""

    def setUp(self):
        host_isolation.isolate(self)

    def sync(self, **options):
        waited = []

        @contextlib.contextmanager
        def busy(root, timeout=0):
            waited.append(timeout)
            raise BlockingIOError()
            yield  # pragma: no cover

        with mock.patch.object(carried.instances, 'locked', busy):
            result = carried.sync(Path('/nonexistent'), **options)
        return result, waited

    def test_the_check_before_an_operation_waits_and_reports_what_it_could_not_check(self):
        result, waited = self.sync(vmids=[120], verify=True)
        self.assertEqual(result, {120: 'unchecked'})
        self.assertEqual(waited, [instances.OPERATION_WAIT])

    def test_the_refresh_after_an_operation_waits(self):
        _result, waited = self.sync(vmids=[120, 121])
        self.assertEqual(waited, [instances.OPERATION_WAIT])

    def test_the_refresh_of_running_containers_when_the_menu_opens_does_not_wait(self):
        result, waited = self.sync(mount_stopped=False)
        self.assertEqual((result, waited), ({}, [0]))

    def manage(self, checked):
        ui = mock.Mock()
        ui.unattended = False
        row = {'vmid': 120, 'reason': 'not-yet-checked', 'stack': False, 'pending': False, 'status': 'installed'}
        with mock.patch.object(management, 'carry_records', return_value=checked), \
                mock.patch.object(management, 'check_selected') as check, \
                mock.patch.object(management, '_run_lifecycle') as run:
            try:
                result = management.manage_instance(ROOT, ui, row, action='update')
            finally:
                check.assert_not_called()
                run.assert_not_called()
        return result, ui

    def test_an_operation_is_not_started_on_a_container_the_busy_registry_kept_from_checking(self):
        with self.assertRaises(BlockingIOError) as raised:
            self.manage({120: 'unchecked'})
        self.assertEqual(str(raised.exception), BUSY)

    def test_an_operation_is_not_started_on_a_container_that_could_not_be_checked(self):
        for checked in ({120: 'failed'}, {}):
            with self.subTest(checked=checked):
                result, ui = self.manage(checked)
                self.assertFalse(result)
                self.assertEqual(ui.message.call_args.args[0], UNCHECKED)

    def test_a_check_that_fails_is_not_taken_for_a_busy_registry(self):
        @contextlib.contextmanager
        def held(root, timeout=0):
            yield

        for error in (OSError('broken'), ValueError('Unsafe registry lock'),
                      carried.subprocess.TimeoutExpired('pct', 120)):
            with self.subTest(error=error), mock.patch.object(carried.instances, 'locked', held), \
                    mock.patch.object(carried, 'carry', side_effect=error):
                self.assertEqual(carried.sync(Path('/nonexistent'), [120], verify=True), {120: 'failed'})

    def test_a_scheduled_update_that_meets_a_busy_registry_is_skipped_not_failed(self):
        row = {'vmid': 120, 'reason': 'matched', 'stack': False, 'pending': False, 'status': 'installed'}
        with mock.patch.object(management.os, 'geteuid', return_value=0), \
                mock.patch.object(management.shutil, 'which', return_value='/usr/sbin/pct'), \
                mock.patch.object(management, 'recover_automatically'), \
                mock.patch.object(management, 'saved_inventory', return_value=[row]), \
                mock.patch.object(management, '_interrupted_operation', return_value=False), \
                mock.patch.object(management, 'carry_records', return_value={120: 'unchecked'}), \
                mock.patch.object(management, '_run_lifecycle') as run, \
                contextlib.redirect_stdout(None):
            self.assertEqual(management.direct_management(ROOT, 120, 'update', unattended=True),
                             management.EXIT_BUSY)
        run.assert_not_called()


class CommitCarriesTheCopyTests(unittest.TestCase):
    """The record saved by an operation is left in the new container and in the
    cluster while the registry is still held."""

    def commit(self, outcome='carried', coordinated=None):
        saved = {'schema_version': 1, 'vmid': 120, 'installation_id': APP, 'status': 'updating',
                 'transaction_id': 't1', 'pending_transaction': '/journal', 'deployment': {}, 'template': {}}
        state = {'id': 't1', 'vmid': 120, 'phase': 'health-passed', 'record': saved,
                 'candidate_contract': dict(saved), 'validated_config_sha256': 'c',
                 'archive': '/new.tar', 'registry_digest': 'sha256:1'}
        if coordinated:
            state['coordinated'] = coordinated
        with mock.patch.object(instances, 'read', return_value=saved), \
                mock.patch.object(instances, 'write'), \
                mock.patch.object(instances, 'location', return_value=Path('/record')), \
                mock.patch.object(instances, 'observe', return_value={}), \
                mock.patch.object(transaction, 'owned', return_value=b'config'), \
                mock.patch.object(transaction, 'sha', return_value='c'), \
                mock.patch.object(transaction, 'checkpoint'), \
                mock.patch.object(transaction.host_mounts, 'verify_sources'), \
                mock.patch.object(transaction.host_mounts, 'verify_observation'), \
                mock.patch.object(transaction.gpu_devices, 'verify'), \
                mock.patch.object(transaction.gpu_devices, 'check'), \
                mock.patch.object(transaction.gpu_devices, 'verify_observation'), \
                mock.patch.object(transaction, 'log'), \
                mock.patch.object(transaction, 'msg_warn') as warn, \
                mock.patch.object(carried, 'carry', return_value=outcome) as carry:
            transaction.commit(Path('/instances'), Path('/journal'), state)
        return carry, warn

    def test_the_new_container_carries_the_record_just_saved(self):
        carry, warn = self.commit()
        carry.assert_called_once_with(Path('/instances'), 120, adopted=True)
        warn.assert_not_called()

    def test_a_copy_that_could_not_be_written_is_said(self):
        _carry, warn = self.commit('skipped')
        self.assertEqual(warn.call_args.args[0], f'CT 120: {NOT_UPDATED}')

    def test_a_member_is_left_to_its_stack(self):
        carry, _warn = self.commit(coordinated={'id': 's1'})
        carry.assert_not_called()


class StackFinalizeCarriesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'registry'
        self.journal = Path(temp.name) / 'stack' / 'transaction.json'
        self.journal.parent.mkdir()
        members = [{'schema_version': 1, 'vmid': vmid, 'installation_id': APP, 'status': 'installed',
                    'deployment': {}, 'pending_stack_transaction': str(self.journal)} for vmid in (9600, 9601)]
        members[0]['stack'] = {'deployment': {'services': [{'vmid': 9600}, {'vmid': 9601}]}}
        for member in members:
            instances.write(instances.location(self.root, member['vmid']), member)
        plan = {'primary_vmid': 9600, 'members': members, 'start_order': [9601, 9600]}
        self.adapter = native.NativeAdapter(self.root, self.journal, plan)
        for patcher in (mock.patch.object(self.adapter, 'release_stages'),
                        mock.patch.object(self.adapter, 'prune_backups'),
                        mock.patch.object(self.adapter, 'validate'),
                        mock.patch.object(native.modify, 'adopt'),
                        mock.patch.object(native.member_tx, 'release_local_recovery'),
                        mock.patch.object(native.image_cache, 'prune', return_value=[]),
                        mock.patch.object(native.member_tx, 'log')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def finalize(self, phase):
        carried_now = []

        def carry(root, vmid, adopted=False):
            carried_now.append((vmid, adopted, 'pending_stack_transaction' in instances.read(root, vmid)))
            return 'carried'

        with mock.patch.object(carried, 'carry', side_effect=carry):
            self.adapter.finalize({'phase': phase, 'stop_intent': True})
        return carried_now

    def test_every_member_carries_its_record_once_the_stack_is_saved(self):
        self.assertEqual(self.finalize('committed'), [(9601, True, False), (9600, True, False)])

    def test_a_stack_put_back_as_it_was_keeps_the_copies_of_its_backup(self):
        self.assertEqual(self.finalize('rolled-back'), [])


class SeccompProfileTests(unittest.TestCase):
    """The relaxed seccomp profile lives where every node reads it, and a
    restored or renumbered container gets it back."""

    def setUp(self):
        host_isolation.isolate(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.cluster = self.base / 'proxmenux'
        self.local = self.base / 'lxc'
        self.local.mkdir()
        for patcher in (mock.patch.object(runtime_settings, 'CLUSTER_DIR', self.cluster),
                        mock.patch.object(runtime_settings, 'seccomp_path',
                                          lambda vmid: self.local / f'{int(vmid)}.proxmenux-seccomp')):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def deployment(profile='unconfined'):
        return {'security': {'options': {'seccomp_profile': profile} if profile else {}}}

    def test_the_installer_writes_it_in_the_folder_every_node_reads(self):
        script = (ROOT / 'remote/install_oci.sh').read_text()
        self.assertIn('SECCOMP_PROFILE_FILE="/etc/pve/proxmenux/${VMID}.seccomp"', script)
        self.assertNotIn('/etc/pve/lxc/${VMID}.proxmenux-seccomp', script)

    def test_the_profile_the_configuration_names_is_written_again(self):
        for path in (self.cluster / '120.seccomp', self.local / '120.proxmenux-seccomp'):
            with self.subTest(path=path):
                config = f'arch: amd64\nlxc.seccomp.profile: {path}\n'
                self.assertEqual(runtime_settings.restore_seccomp(config, self.deployment(), 120), [path])
                self.assertEqual(path.read_text(), '2\ndenylist\n[all]\n')
                # Written once; the same content is left as it is.
                self.assertEqual(runtime_settings.restore_seccomp(config.encode(), self.deployment(), 120), [])

    def test_a_profile_of_the_user_or_one_the_plan_does_not_ask_for_is_not_written(self):
        own = self.cluster / '120.seccomp'
        other = self.base / 'mine.seccomp'
        self.assertEqual(runtime_settings.restore_seccomp(f'lxc.seccomp.profile: {other}\n', self.deployment(), 120), [])
        self.assertEqual(runtime_settings.restore_seccomp(f'lxc.seccomp.profile: {own}\n', self.deployment(None), 120), [])
        self.assertEqual(runtime_settings.restore_seccomp(f'lxc.seccomp.profile: {self.cluster}/121.seccomp\n',
                                                          self.deployment(), 120), [])
        self.assertFalse(own.exists() or other.exists())

    def test_it_is_not_written_through_a_link(self):
        target = self.base / 'elsewhere'
        target.write_text('mine\n')
        self.cluster.mkdir()
        (self.cluster / '120.seccomp').symlink_to(target)
        with self.assertRaises(ValueError):
            runtime_settings.restore_seccomp(f'lxc.seccomp.profile: {self.cluster}/120.seccomp\n', self.deployment(), 120)
        self.assertEqual(target.read_text(), 'mine\n')

    def test_a_renumbered_container_points_at_its_own_profile(self):
        for old in (self.local / '119.proxmenux-seccomp', self.cluster / '119.seccomp'):
            with self.subTest(old=old):
                result = recovery.renumbered_lines(f'lxc.seccomp.profile: {old}\n', 119, 140)
                self.assertEqual(result, f'lxc.seccomp.profile: {self.cluster}/140.seccomp\n')

    def check(self, profile, path):
        plan = {'restored': [{'vmid': 120, 'config': f'arch: amd64\nlxc.seccomp.profile: {path}\n',
                              'copy': {'record': {'deployment': self.deployment(profile), 'observed': {}}}}],
                'blockers': [], 'notes': [], 'members': []}
        with mock.patch.object(recovery, 'firewall_rule', return_value=None):
            recovery.check_host_resources(plan)
        return plan['blockers']

    def test_a_restored_profile_the_record_does_not_ask_for_stops_the_recovery(self):
        path = self.local / '120.proxmenux-seccomp'
        self.assertEqual(self.check(None, path), [f'CT 120: its seccomp profile is not in the record: {path}'])
        self.assertEqual(self.check('unconfined', path), [])
        # A profile of the user is left to the user.
        self.assertEqual(self.check(None, self.base / 'mine.seccomp'), [])

    def test_the_recovery_writes_the_profile_of_the_restored_container(self):
        path = self.local / '120.proxmenux-seccomp'
        entry = {'vmid': 120, 'installation_id': APP, 'config': f'arch: amd64\nlxc.seccomp.profile: {path}\n',
                 'copy': {'record': {'deployment': self.deployment()}}}
        with mock.patch.object(recovery.public_routes, 'restore'), \
                mock.patch.object(recovery.usb_passthrough, 'write_rules'):
            recovery.restore_host_files(entry)
        self.assertEqual(path.read_text(), '2\ndenylist\n[all]\n')

    def test_both_profiles_go_with_the_container(self):
        (self.local / '120.proxmenux-seccomp').write_text('x\n')
        self.cluster.mkdir()
        (self.cluster / '120.seccomp').write_text('x\n')
        apps = self.base / 'apps'
        with mock.patch.object(runtime_settings, 'include_path', lambda vmid: self.cluster / f'{vmid}.sysctls'), \
                mock.patch.object(runtime_settings, 'legacy_include_path', lambda vmid: self.local / f'{vmid}.proxmenux-sysctls'), \
                mock.patch.object(oci_remove.usb_passthrough, 'remove'), \
                mock.patch.object(oci_remove, 'SNIPPETS', self.base / 'snippets'), \
                mock.patch.object(oci_remove, 'CLUSTER_RECORDS', self.base / 'records'), \
                mock.patch.object(oci_remove, 'MONITOR_APPS', apps):
            oci_remove.remove_host_state(120, apps=False)
        self.assertFalse((self.local / '120.proxmenux-seccomp').exists())
        self.assertFalse((self.cluster / '120.seccomp').exists())

    def test_a_profile_without_its_container_is_found_by_the_sweep(self):
        self.cluster.mkdir()
        (self.cluster / '170.seccomp').write_text('x\n')
        found = []
        empty = self.base / 'empty'
        with mock.patch.object(instances, 'cluster_guests', return_value=set()), \
                mock.patch.object(instances, 'guest_exists', return_value=False), \
                mock.patch.object(runtime_settings, 'include_path', lambda vmid: self.cluster / f'{vmid}.sysctls'), \
                mock.patch.object(runtime_settings, 'legacy_include_path', lambda vmid: self.local / f'{vmid}.proxmenux-sysctls'), \
                mock.patch.object(oci_remove.usb_passthrough, 'RULES', empty), \
                mock.patch.object(oci_remove.oci_console, 'LOG_DIR', empty), \
                mock.patch.object(oci_remove, 'SNIPPETS', empty), \
                mock.patch.object(oci_remove, 'CLUSTER_RECORDS', empty), \
                mock.patch.object(oci_remove.public_routes, 'DIRECTORY', empty), \
                mock.patch.object(oci_remove, 'STACK_CONTRACTS', empty), \
                mock.patch.object(oci_remove, 'MONITOR_APPS', empty), \
                mock.patch.object(oci_remove, 'app_copies', return_value=empty), \
                mock.patch.object(oci_remove, 'this_node', return_value='pve'), \
                mock.patch.object(oci_remove, '_sweep_absent', side_effect=lambda root, vmid, *a, **k: found.append(vmid)):
            oci_remove.sweep_orphans(self.base / 'registry')
        self.assertEqual(found, [170])

    def test_a_failed_update_puts_the_profile_of_the_restored_container_back(self):
        source = (ROOT / 'remote/oci_instance_transaction.py').read_text()
        recovery_body = source.split('def complete_recovery(', 1)[1].split('\ndef ', 1)[0]
        self.assertIn("runtime_settings.restore_seccomp(config, record['deployment'], vmid)", recovery_body)


class RecoveredWatchdogTests(unittest.TestCase):
    """An application registered with its watchdog on is watched here too."""

    def recover(self, watchdog, failure=None):
        plan = {'bridges': {}, 'renumbered': {}, 'hold': False, 'notes': [], 'restored': [{'vmid': 120}]}
        record = {'vmid': 120, 'deployment': {'watchdog': watchdog}}
        with mock.patch.object(recovery, 'restore_host_files'), mock.patch.object(recovery, 'clean_format_directories'), \
                mock.patch.object(recovery, 'register', return_value=[120]), mock.patch.object(recovery.carried, 'carry'), \
                mock.patch.object(recovery.instances, 'read', return_value=record), \
                mock.patch.object(oci_watchdog, 'ensure_service', side_effect=failure) as ensure, \
                mock.patch.object(recovery, 'msg_info'), mock.patch.object(recovery, 'msg_ok'):
            recovery.recover(Path('/nonexistent'), plan)
        return ensure, plan['notes']

    def test_the_service_is_installed_for_a_watched_application(self):
        ensure, notes = self.recover(True)
        ensure.assert_called_once_with()
        self.assertEqual(notes, [])

    def test_nothing_is_installed_for_an_application_without_watchdog(self):
        ensure, _notes = self.recover(False)
        ensure.assert_not_called()

    def test_a_service_that_cannot_be_installed_is_said(self):
        _ensure, notes = self.recover(True, OSError('read-only'))
        self.assertEqual(notes, ['The watchdog could not be enabled. Turn it on from Manage installed OCI applications.'])

    def main(self, *arguments, watched=None):
        with mock.patch.object(sys, 'argv', ['oci_watchdog.py', *arguments]), \
                mock.patch.object(oci_watchdog, 'watched', return_value=watched or {}), \
                mock.patch.object(oci_watchdog, 'ensure_service') as ensure:
            self.assertEqual(oci_watchdog.main(), 0)
        return ensure

    def test_the_installer_installs_the_service_only_when_an_application_is_watched(self):
        self.main('install', '--if-watched').assert_not_called()
        self.main('install', '--if-watched', watched={120: ('App', APP)}).assert_called_once_with()
        self.main('install').assert_called_once_with()

    def test_both_installers_ask_for_it(self):
        for name in ('install_proxmenux.sh', 'install_proxmenux_beta.sh'):
            with self.subTest(name=name):
                script = (ROOT.parent / name).read_text()
                self.assertIn('oci/engine/remote/oci_watchdog.py" install --if-watched', script)


if __name__ == '__main__':
    unittest.main()
