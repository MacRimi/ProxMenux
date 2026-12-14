"""A scheduled run never recovers an interrupted operation, and the reviews of
a multi-container application name the host directories its backups do not
restore."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from test_oci_update_cancellation import CancellationFixture, ROOT
from proxmenux_oci import management as menu
import oci_instances as instances

PENDING_TEXT = 'An interrupted operation of this application needs recovery.'


class ScheduledRunWithAnInterruptedOperation(CancellationFixture):
    def run_unattended(self):
        output = io.StringIO()
        with redirect_stdout(output):
            result = menu.direct_management(ROOT / 'oci', 110, 'update', unattended=True)
        return result, output.getvalue()

    def test_a_pending_operation_of_the_container_is_reported_and_nothing_runs(self):
        self.record['pending_transaction'] = '/fixture/transactions/a/transaction.json'
        self.original = dict(self.record)
        self.row['pending'] = True
        with patch.object(menu, '_image_too_recent', side_effect=AssertionError('registry asked')):
            result, output = self.run_unattended()
        self.assertEqual(result, menu.EXIT_PENDING)
        self.assertIn(PENDING_TEXT, output)
        self.no_effects()

    def test_a_pending_operation_of_its_stack_stops_a_member_too(self):
        primary = {'vmid': 110, 'installation_id': 'stack-main', 'status': 'installed', 'deployment': {},
                   'pending_stack_transaction': '/fixture/stack-transactions/a/transaction.json',
                   'stack': {'members': [{'vmid': 110}, {'vmid': 111}]}}
        member = {'vmid': 111, 'installation_id': 'stack-db', 'status': 'installed', 'deployment': {},
                  'stack_member': {'stack_id': 'stack-main', 'primary_vmid': 110}}
        self.row.update(vmid=111, stack=True)
        records = {110: primary, 111: member}
        with patch.object(instances, 'read', side_effect=lambda root, vmid: records[int(vmid)]), \
                redirect_stdout(io.StringIO()) as output:
            result = menu.direct_management(ROOT / 'oci', 111, 'update', unattended=True)
        self.assertEqual(result, menu.EXIT_PENDING)
        self.assertIn(PENDING_TEXT, output.getvalue())
        self.lifecycle.assert_not_called()

    def test_without_a_pending_operation_the_scheduled_update_runs_as_before(self):
        self.backup.side_effect = None
        self.backup.return_value = True
        self.lifecycle.side_effect = None
        self.lifecycle.return_value = True
        result, _ = self.run_unattended()
        self.assertEqual(result, menu.EXIT_DONE)
        self.lifecycle.assert_called_once()

    def test_a_person_still_gets_the_recovery_choice(self):
        self.record['pending_transaction'] = '/fixture/transactions/a/transaction.json'
        self.row['pending'] = True
        self.ui.choose.return_value = None
        self.assertEqual(menu.direct_management(ROOT / 'oci', 110, 'update'), menu.EXIT_CANCELLED)
        self.assertEqual(self.ui.choose.call_args.args[0], 'Interrupted operation')


class StackReviewsNameTheHostDirectories(CancellationFixture):
    def setUp(self):
        super().setUp()
        self.row['stack'] = True
        mounts = [{'type': 'host-bind', 'source': '/tank/media', 'container_path': '/media'},
                  {'type': 'host-bind', 'source': '/tank/import', 'container_path': '/import', 'read_only': True},
                  {'type': 'managed-volume', 'container_path': '/data'}]
        self.record.update(installation_id='stack-main', deployment={'mounts': mounts},
                           stack={'id': 'stack-main', 'members': [{'vmid': 110}, {'vmid': 111}]})

    def review_text(self, action):
        self.ui.review.return_value = False
        menu.manage_instance(ROOT / 'oci', self.ui, self.row, action=action)
        return self.ui.review.call_args.args[0]

    def test_update_and_recreate_list_the_directories_the_containers_write_to(self):
        for action in ('update', 'recreate'):
            with self.subTest(action=action):
                text = self.review_text(action)
                self.assertIn('Host directories mounted in its containers are not restored by the backups:', text)
                self.assertIn('  /tank/media', text)
                self.assertNotIn('/tank/import', text)
        self.lifecycle.assert_not_called()

    def test_a_stack_without_host_directories_says_nothing_about_them(self):
        self.record['deployment'] = {}
        self.assertNotIn('Host directories', self.review_text('update'))

    def test_the_recovery_review_lists_them_before_reading_its_journal(self):
        self.record['pending_stack_transaction'] = '/fixture/stack-transactions/a/transaction.json'
        self.row['stack_pending'] = True
        self.ui.review.return_value = False
        with patch.object(Path, 'read_text', side_effect=AssertionError('journal read before the review')):
            self.assertIs(menu.manage_instance(ROOT / 'oci', self.ui, self.row, action='update'), menu.CANCELLED)
        text = self.ui.review.call_args.args[0]
        self.assertIn('Host directories mounted in its containers are not restored by the backups:', text)
        self.assertIn('  /tank/media', text)
        self.assertNotIn('/tank/import', text)
        self.lifecycle.assert_not_called()


class RecognitionReviewNamesTheHostDirectories(unittest.TestCase):
    def test_changing_the_recognition_of_immich_lists_them_before_it_runs(self):
        from unittest.mock import MagicMock
        from proxmenux_oci import stack_recreation
        library = {'type': 'host-bind', 'source': '/tank/library', 'container_path': '/usr/src/app/upload'}
        learning = {'vmid': 121, 'deployment': {'machine_learning': {'acceleration': 'cpu'}}}
        primary = {'vmid': 120, 'stack': {'members': [{'vmid': 120, 'deployment': {}}, learning]}}
        records = {120: {'vmid': 120, 'deployment': {'mounts': [library]}}, 121: learning}
        ui, lifecycle = MagicMock(), MagicMock()
        ui.choose.return_value = 'cuda'
        ui.review.return_value = False
        with patch.object(stack_recreation, '_config', return_value={'rootfs': 'local-lvm:vm-121-disk-0'}), \
                patch.object(stack_recreation, 'recognition_choices',
                             return_value=[('cpu', 'CPU', {}), ('cuda', 'NVIDIA GPU', {})]), \
                patch.object(instances, 'read', side_effect=lambda root, vmid: records[int(vmid)]):
            self.assertFalse(stack_recreation.change_recognition(ROOT / 'oci', ui, primary, learning, lifecycle))
        text = ui.review.call_args.args[0]
        self.assertIn('Host directories mounted in its containers are not restored by the backups:', text)
        self.assertIn('  /tank/library', text)
        lifecycle.assert_not_called()


if __name__ == '__main__':
    unittest.main()
