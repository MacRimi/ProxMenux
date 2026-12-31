"""One application owns the block, even through a stale UI or a stack member."""
import contextlib
import copy
import datetime
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'src')]
import oci_carried_record as carried
import oci_instance_transaction as transaction
import oci_instances as instances
import oci_stack_native as stack
import oci_update_current as current
import oci_update_protection as protection
from proxmenux_oci import cli, management


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        scope = self.enterContext
        self.folder = Path(scope(tempfile.TemporaryDirectory()))
        self.root, self.configs = self.folder / 'registry', self.folder / 'lxc'
        self.configs.mkdir()
        scope(patch.object(instances, 'ROOT', self.root))
        scope(patch.object(instances, 'PVE', self.folder))
        self.config = scope(patch.object(instances, 'command', side_effect=lambda *cmd:
                                         (self.configs / f'{cmd[2]}.conf').read_bytes()))
        self.carry = scope(patch.object(carried, 'carry', return_value='current'))
        self.shared = scope(patch.object(carried, 'read_cluster', return_value=None))
        scope(patch.object(management, 'on_this_node', return_value=True))
        scope(patch.object(management, 'recover_automatically'))
        scope(patch.object(management, '_move_legacy_seccomp'))
        scope(patch.object(management, 'carry_records', return_value={101: 'current', 102: 'current'}))
        scope(patch.object(management, '_selected_configuration',
                           side_effect=lambda v: (self.configs / f'{v}.conf').read_bytes()))
        for module in (management, current, stack):
            process = scope(patch.object(module, 'os', wraps=os))
            process.geteuid.return_value = 0
            process.environ = os.environ
        scope(patch.object(management.shutil, 'which', return_value='/usr/sbin/pct'))
        scope(contextlib.redirect_stdout(io.StringIO()))
        scope(contextlib.redirect_stderr(io.StringIO()))
        self.app = self.create(101)

    def create(self, vmid):
        identity = str(uuid.uuid4())
        record = dict(schema_version=1, vmid=vmid, installation_id=identity, status='installed',
                      deployment=dict(vmid=vmid, hostname='test', watchdog=True),
                      template={'id': 'example'}, observed={})
        self.save(record)
        # The local preflight reads the native comment. Mocked pct reads the
        # description field from this same fixture.
        (self.configs / f'{vmid}.conf').write_text(
            f'#proxmenux-instance={identity}\ndescription: proxmenux-instance={identity}\n')
        return record

    def save(self, record):
        instances.write(instances.location(self.root, record['vmid']), record)

    def stack(self):
        member = self.create(102)
        for record in (self.app, member):
            record['stack_member'] = dict(primary_vmid=101, stack_id=self.app['installation_id'])
        self.app['stack'] = dict(members=[copy.deepcopy(self.app), copy.deepcopy(member)])
        self.save(self.app)
        self.save(member)
        return member

    def test_cli_is_idempotent_and_does_not_run_an_update(self):
        with patch.object(management, 'manage_instance') as lifecycle:
            self.assertEqual(cli.main(['manage', '101', '--action', 'block-updates']), 0)
            self.app['deployment']['updates_blocked'] = True
            self.assertEqual(instances.read(self.root, 101), self.app)
            self.carry.reset_mock()
            with patch.object(instances, 'write') as write:
                self.assertEqual(cli.main(['manage', '101', '--action', 'block-updates']), 0)
                write.assert_not_called()
                self.carry.assert_not_called()
            self.assertNotEqual(cli.main(['manage', '101', '--action', 'unblock-updates', '--unattended']), 0)
            self.assertTrue(instances.updates_blocked(instances.read(self.root, 101)))
            self.assertEqual(cli.main(['manage', '101', '--action', 'unblock-updates']), 0)
            self.assertFalse(instances.updates_blocked(instances.read(self.root, 101)))
            lifecycle.assert_not_called()

    def test_member_controls_the_whole_stack_without_a_second_source_of_truth(self):
        member = self.stack()
        self.assertEqual(protection.set_blocked(self.root, 102, True, member['installation_id'], False), 101)
        main = instances.read(self.root, 101)
        self.assertTrue(instances.updates_blocked(main))
        self.assertTrue(instances.updates_blocked(main['stack']['members'][0]))
        self.assertEqual(instances.read(self.root, 102), member)
        with patch.object(current, 'resolve_archive') as resolve, patch.object(instances, 'await_watchdog_start') as start:
            for vmid in (101, 102):
                with self.assertRaisesRegex(ValueError, 'blocked'):
                    stack.run(vmid)
                with self.assertRaisesRegex(ValueError, 'blocked'):
                    current.update(vmid)
                with self.assertRaisesRegex(ValueError, 'blocked'):
                    transaction.apply(self.root, vmid, self.folder / 'image.tar', 'update')
            resolve.assert_not_called()
            start.assert_not_called()
        protection.set_blocked(self.root, 101, False)
        instances.require_updates_allowed(self.root, member)

    def test_stale_selection_reused_id_missing_container_and_pending_stack(self):
        member = self.stack()
        with patch.object(instances, 'write') as write:
            for identifier, state in ((str(uuid.uuid4()), False), (member['installation_id'], True)):
                with self.assertRaises(ValueError):
                    protection.set_blocked(self.root, 102, True, identifier, state)
            with instances.locked(self.root), self.assertRaises(BlockingIOError):
                protection.set_blocked(self.root, 101, True)
            write.assert_not_called()
        member['pending_transaction'] = 'journal'
        self.save(member)
        with self.assertRaises(ValueError):
            protection.set_blocked(self.root, 101, True)
        self.create(102)
        with self.assertRaises(ValueError):
            protection.set_blocked(self.root, 101, True)
        self.assertEqual(instances.read(self.root, 101), self.app)
        self.assertFalse(self.carry.called)

    def test_mismatch_and_absent_local_configuration_block_both_changes(self):
        for blocked in (True, False):
            self.app['deployment']['updates_blocked'] = blocked
            self.save(self.app)
            path = self.configs / '101.conf'
            path.write_text(f'description: proxmenux-instance={uuid.uuid4()}\n')
            with self.assertRaises(ValueError):
                protection.set_blocked(self.root, 101, not blocked)
            path.unlink()
            with self.assertRaises(ValueError):
                protection.set_blocked(self.root, 101, not blocked)
            self.assertEqual(instances.read(self.root, 101), self.app)

    def test_newer_cluster_copy_is_detected_before_changing_host_record_time(self):
        self.stack()
        path = instances.location(self.root, 101)
        os.utime(path, (1000, 1000))
        newer = dict(self.app, deployment={'hostname': 'changed-elsewhere'})
        shared = dict(node='other-node', record=newer,
                      saved_at=datetime.datetime.fromtimestamp(1500, datetime.timezone.utc).isoformat())

        self.shared.return_value = shared
        with self.assertRaises(ValueError):
            protection.set_blocked(self.root, 102, False)
        self.carry.assert_not_called()
        with self.assertRaises(ValueError):
            protection.set_blocked(self.root, 102, True)
        self.carry.assert_not_called()
        self.assertEqual(path.stat().st_mtime, 1000)
        self.assertEqual(instances.read(self.root, 101), self.app)

    def test_failed_copy_reverts_a_change_and_never_resurrects_a_retired_record(self):
        for blocked in (True, False):
            self.app['deployment']['updates_blocked'] = blocked
            self.save(self.app)
            self.carry.side_effect = ['current', 'skipped']
            with self.assertRaises(ValueError):
                protection.set_blocked(self.root, 101, not blocked)
            self.assertEqual(instances.read(self.root, 101), self.app)
        def retire(root, vmid, **options):
            if options.get('verify'):
                return 'current'
            instances.location(root, vmid).unlink()
            return 'stale'
        self.carry.side_effect = retire
        with self.assertRaises(ValueError):
            protection.set_blocked(self.root, 101, True)
        self.assertFalse(instances.has_contract(self.root, 101))

    def test_scheduled_manual_and_batch_preparation_stop_before_registry_or_adoption(self):
        self.app['deployment']['updates_blocked'] = True
        self.save(self.app)
        with patch.object(management, '_image_too_recent') as age, patch.object(management, '_apply_recommended') as adopt, \
                patch('proxmenux_oci.ui.interactive_ui', return_value=Mock()):
            for scheduled in (False, True):
                self.assertEqual(management.direct_management(ROOT, 101, 'update', unattended=scheduled,
                                                              min_image_age_days=7), 15)
            row, = management.saved_inventory(ROOT)
            runner = Mock()
            self.assertFalse(management.manage_instance(ROOT, Mock(), row, action='update', runner=runner))
            runner.assert_not_called()
            adopt.assert_not_called()
            age.assert_not_called()

    def test_race_after_inventory_and_after_confirmation_is_skipped_not_a_failed_update(self):
        stale_rows = management.saved_inventory(ROOT)
        self.app['deployment']['updates_blocked'] = True
        self.save(self.app)
        with patch.object(management, 'saved_inventory', return_value=stale_rows):
            self.assertEqual(management.direct_management(ROOT, 101, 'update', unattended=True), 15)
        result = self.folder / 'result'
        self.stack()
        for helper in (current, stack):
            with patch.dict(os.environ, OCI_RESULT_FILE=str(result)), patch.object(sys, 'argv', ['test', '101']):
                self.assertNotEqual(helper.main(), 0)
            self.assertEqual(management._unattended_result(ROOT, 101, management.UnattendedUI(),
                                                          False, result.read_text().strip()), 15)
            result.unlink()

    def test_manage_confirm_cancel_and_unblock(self):
        ui = Mock(unattended=False)
        ui.choose.return_value = 'protection'
        row, = management.saved_inventory(ROOT)
        ui.confirm.return_value = False
        self.assertFalse(management.manage_instance(ROOT, ui, row))
        self.assertIn('update', dict(ui.choose.call_args.args[1]))
        self.assertEqual(instances.read(self.root, 101), self.app)
        ui.confirm.return_value = True
        self.assertTrue(management.manage_instance(ROOT, ui, row))
        self.assertTrue(management.manage_instance(ROOT, ui, row))
        options = dict(ui.choose.call_args.args[1])
        self.assertNotIn('update', options)
        self.assertIn('modify', options)
        self.assertIn('Unblock', options['protection'])
        self.assertFalse(instances.updates_blocked(instances.read(self.root, 101)))

    def test_old_modify_proposal_cannot_remove_or_reinstate_protection(self):
        for blocked in (True, False):
            self.app['deployment']['updates_blocked'] = blocked
            edited = copy.deepcopy(self.app)
            edited['deployment']['updates_blocked'] = not blocked
            result = transaction.candidate_contract(self.app, 'recreate',
                                                    {'operation': 'recreate', 'candidate': edited})
            self.assertIs(instances.updates_blocked(result), blocked)
