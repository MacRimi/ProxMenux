"""An explicit tag uses the ordinary, digest-pinned single-container update."""
import contextlib
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote')]

from proxmenux_oci import i18n, management as menu
from proxmenux_oci.ui import UserCancelled
import oci_installation_state as state
import oci_instance_reconcile as reconcile
import oci_operation_notice
import oci_work_backup
import oci_update_current as backend


REPOSITORY = 'registry.example.org:5000/home/example'
SOURCE = REPOSITORY + ':1.0'
TARGET = REPOSITORY + ':1.1'
CONFIG = b'arch: arm64\ncores: 2\n'
DIGEST = 'sha256:' + 'b' * 64


class ManualImageTag(unittest.TestCase):
    def setUp(self):
        self.record = {
            'vmid': 110, 'status': 'installed', 'installation_id': 'example',
            'deployment': {'env': {'TOKEN': 'not-for-display'}},
            'template': {'container_contract': {'image': {'reference': SOURCE, 'tag': '1.0'}}},
            'observed': {'image': {'manifest_digest': 'sha256:' + 'a' * 64}},
        }
        self.row = {'vmid': 110, 'reason': 'matched', 'status': 'installed', 'stack': False, 'pending': False}
        self.ui = Mock(unattended=False)
        self.ui.choose.return_value = 'tag'
        self.ui.ask.return_value = '1.1'
        self.ui.review.return_value = True
        self.patch(i18n, '_language', 'en')
        self.patch(i18n, '_cache', {})
        self.patch(menu, 'carry_records', return_value={110: 'current'})
        self.patch(menu, 'check_selected', return_value=self.row)
        self.patch(menu, '_selected_configuration', return_value=CONFIG)
        self.patch(menu, '_apply_recommended', side_effect=AssertionError('unexpected settings change'))
        self.snapshots = self.patch(menu, '_snapshots_consent', return_value=[])
        self.backup = self.patch(menu, '_work_backup_ready', return_value=True)
        self.run_lifecycle = self.patch(menu, '_run_lifecycle', return_value=True)
        self.patch(reconcile, 'propose', return_value=None)
        self.patch(oci_work_backup, 'unreleased', return_value=[])
        self.patch(backend.instances, 'read', return_value=self.record)
        self.resolve = self.patch(state, 'resolve_candidate',
                                  return_value={'manifest_digest': DIGEST, 'registry_digest': 'sha256:' + 'c' * 64})

    def patch(self, obj, name, *args, **kwargs):
        item = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def manage(self, action=None):
        return menu.manage_instance(ROOT, self.ui, self.row, action=action)

    def test_preview_pins_platform_digest_and_keeps_update_guards(self):
        original = copy.deepcopy(self.record)
        self.assertTrue(self.manage())
        self.assertIn('tag', dict(self.ui.choose.call_args.args[1]))
        self.resolve.assert_called_once_with(TARGET, 'arm64')
        self.ui.review.assert_called_once()
        self.assertFalse(self.ui.review.call_args.kwargs['default'])
        summary = self.ui.review.call_args.args[0]
        for field in (SOURCE, TARGET, 'arm64', DIGEST, '110'):
            self.assertIn(field, summary)
        self.snapshots.assert_called_once()
        self.backup.assert_called_once()
        command = self.run_lifecycle.call_args.args[0]
        self.assertEqual(command[3:8], ['--pinned-digest', DIGEST, '--tag-selection',
                                         state.tag_selection_base(original, CONFIG), '1.1'])
        self.assertNotIn('not-for-display', str(command) + summary)
        self.assertEqual(self.record, original)

    def test_typed_release_tag_survives_preview_and_handoff(self):
        tag = '1.37.0-rc.1'
        self.ui.ask.return_value = tag
        self.assertTrue(self.manage())
        self.resolve.assert_called_once_with(REPOSITORY + ':' + tag, 'arm64')
        self.assertIn(REPOSITORY + ':' + tag, self.ui.review.call_args.args[0])
        command = self.run_lifecycle.call_args.args[0]
        self.assertEqual(command[3:6], ['--pinned-digest', DIGEST, '--tag-selection'])
        self.assertEqual(command[7], tag)

    def test_same_tag_invalid_reference_and_cancel_never_update(self):
        for tag in ('1.0', 'other/app:1', 'a:2', 'latest@sha256:abc', '-x', 'x' * 129, ''):
            with self.subTest(tag=tag):
                self.ui.ask.return_value = tag
                self.assertFalse(self.manage())
        self.resolve.assert_not_called()
        self.ui.ask.side_effect = UserCancelled('tag')
        self.assertIs(self.manage(), menu.CANCELLED)
        self.ui.ask.side_effect = None
        self.ui.ask.return_value = '1.1'
        self.ui.review.return_value = False
        self.assertIs(self.manage(), menu.CANCELLED)
        self.ui.review.return_value = True
        self.snapshots.return_value = None
        self.assertIs(self.manage(), menu.CANCELLED)
        self.backup.assert_not_called()
        self.run_lifecycle.assert_not_called()

    def test_registry_failure_major_database_change_and_alias_leave_record_alone(self):
        self.resolve.side_effect = RuntimeError('unavailable')
        self.assertFalse(self.manage())
        self.resolve.side_effect = None
        before = self.record['observed']['image']
        before['defaults'] = {'Env': ['PG_MAJOR=15']}
        self.resolve.return_value['defaults'] = {'Env': ['PG_MAJOR=16']}
        self.assertFalse(self.manage())
        self.resolve.return_value = before.copy()
        self.assertIs(self.manage(), menu.CANCELLED)
        self.ui.review.assert_not_called()
        self.run_lifecycle.assert_not_called()
        self.assertEqual(self.record['template']['container_contract']['image']['reference'], SOURCE)

    def test_profiles_pins_stacks_and_sequential_versions_have_no_free_choice(self):
        for changes in (
            {'container_contract': {'image': {'reference': SOURCE + '@' + DIGEST}}},
            {'compose_stack': {'services': [{}, {}]}},
            {'proxmox': {'installer_profile': {'image_choices': {'choices': [{}]}}}},
            {'proxmox': {'installer_profile': {'hardware_acceleration': {'profiles': [{'image': {'tag': 'gpu'}}]}}}},
            {'lifecycle': {'version_tracking': [
                {'repository': REPOSITORY, 'pattern': r'^(\d+)\.(\d+)$', 'sequential': 'branch'}]}},
        ):
            with self.subTest(changes=changes), patch.dict(self.record['template'], changes):
                self.assertIsNone(state.manual_tag_source(self.record))
        for key in ('stack', 'stack_member', 'native_stack_intent'):
            with patch.dict(self.record, {key: {'id': 'stack'}}):
                self.assertIsNone(state.manual_tag_source(self.record))
        self.ui.choose.return_value = None
        self.record['deployment']['updates_blocked'] = True
        self.assertFalse(self.manage())
        self.assertNotIn('tag', dict(self.ui.choose.call_args.args[1]))
        self.assertFalse(self.manage('tag'))
        self.row['stack'] = True
        self.assertFalse(self.manage('tag'))
        self.resolve.assert_not_called()

    def test_locked_update_rejects_stale_preview_and_rechecks_policy_before_adoption(self):
        self.backend_setup()
        base = state.tag_selection_base(self.record, CONFIG)
        for override in ({'installation_id': 'replaced'}, {'stack': {'id': 'new'}}):
            with patch.dict(self.record, override), self.assertRaises(ValueError):
                backend.update(110, pinned=(DIGEST, None), tag_selection=(base, '1.1'))
        self.config.return_value = CONFIG + b'memory: 1024\n'
        with self.assertRaises(ValueError):
            backend.update(110, pinned=(DIGEST, None), tag_selection=(base, '1.1'))
        self.config.return_value = CONFIG
        with patch.object(state, 'version_tracking', return_value={'sequential': 'branch'}), self.assertRaises(ValueError):
            backend.update(110, pinned=(DIGEST, None), tag_selection=(base, '1.1'))
        for pin in (None, (DIGEST, 'other/repo:2')):
            with self.assertRaises(ValueError):
                backend.update(110, pinned=pin, tag_selection=(base, '1.1'))
        self.adopt.assert_not_called()
        self.apply.assert_not_called()

    def backend_setup(self):
        self.patch(backend.instances, 'locked', return_value=contextlib.nullcontext())
        self.config = self.patch(backend.instances, 'command', return_value=CONFIG)
        self.patch(backend.instances, 'await_watchdog_start')
        self.adopt = self.patch(backend, 'adopt_proxmox_changes', return_value=(self.record, CONFIG))
        self.patch(backend, 'next_version', side_effect=AssertionError('tag moved after review'))
        self.patch(backend, 'in_place_changes', return_value=(None, None))
        self.patch(backend, 'report_own_address')
        self.archive = self.patch(backend, 'resolve_archive', return_value=('archive', DIGEST))
        self.patch(backend.transaction, 'candidate_contract', return_value=self.record)
        self.patch(backend.transaction, 'external_changes', return_value={})
        self.patch(backend.transaction, 'preflight')
        self.patch(backend.transaction, 'warn_nearly_full')
        self.patch(backend.transaction, 'refuse_snapshots', return_value=[])
        self.patch(oci_operation_notice, 'operation', return_value=contextlib.nullcontext())
        self.apply = self.patch(backend.transaction, 'apply')
        for name in ('msg_info', 'msg_info2', 'msg_ok'):
            self.patch(backend, name)

    def test_confirmed_tag_uses_reviewed_manifest_in_existing_transaction(self):
        self.backend_setup()
        self.assertTrue(self.manage())
        argv = self.run_lifecycle.call_args.args[0][1:]
        with patch.object(sys, 'argv', argv), patch.object(backend.os, 'geteuid', return_value=0):
            self.assertEqual(backend.main(), 0)
        self.assertEqual(self.archive.call_args.kwargs, {'required_digest': DIGEST, 'reference': TARGET})
        self.assertEqual(self.apply.call_args.args[1:], (110, 'archive', 'update'))
        self.assertEqual(self.apply.call_args.kwargs['reference'], TARGET)
        self.assertEqual(self.apply.call_args.kwargs['registry_digest'], DIGEST)
        template = self.record['template']
        service = {'image': SOURCE, 'compose': {'image': SOURCE}}
        template['compose_stack'] = {'services': [service]}
        state.with_image_reference(template, TARGET)
        self.assertEqual(template['container_contract']['image']['tag'], '1.1')
        self.assertEqual(service['image'], TARGET)
        self.assertEqual(service['compose']['image'], TARGET)
        self.assertIsNone(state.update_reference(template))  # No automatic release tracking.
        self.assertEqual(state.manual_tag_source(self.record), TARGET)
