"""The room for the backup is checked before the new image is downloaded with
the content the update carries from the rootfs counted, as the update itself
counts it: an update that would not fit stops before the download. The menu
counts it the same way, so it offers another storage when the backup and that
content do not fit together."""
import contextlib
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'src')]
import oci_update_current as update  # noqa: E402
import oci_work_backup as work_backup  # noqa: E402
from proxmenux_oci import management  # noqa: E402

CARRIED = 3 * 1024 ** 3


class EarlyRoomCheck(unittest.TestCase):
    def run_update(self, locate):
        record = {'status': 'installed', 'observed': {'image': {}}, 'deployment': {}}
        desired = {'deployment': {'mounts': []}}

        def resolve(desired, config, current, check, **_):
            check()
            return None, 'sha256:x'
        with contextlib.ExitStack() as stack:
            enter = stack.enter_context
            enter(patch.object(update.native_reads, 'session', return_value=contextlib.nullcontext()))
            enter(patch.object(update.instances, 'locked', return_value=contextlib.nullcontext()))
            enter(patch.object(update.instances, 'read', return_value=record))
            enter(patch.object(update.instances, 'command', return_value=b''))
            enter(patch.object(update.instances, 'location', return_value=Path('/registry/101/oci-compose.json')))
            enter(patch.object(update, 'adopt_proxmox_changes', side_effect=lambda r, c, v: (r, c)))
            enter(patch.object(update.transaction, 'candidate_contract', return_value=desired))
            enter(patch.object(update.transaction, 'external_changes', return_value={}))
            enter(patch.object(update.transaction, 'preflight'))
            enter(patch.object(update.transaction, 'warn_nearly_full'))
            enter(patch.object(update.transaction, 'carried_rootfs_paths', return_value=['/data']))
            carry = enter(patch.object(update.transaction, 'rootfs_carry_room', return_value=CARRIED))
            enter(patch.object(update.layer_cache, 'enabled', return_value=False))
            enter(patch.object(update.work_backup, 'locate', locate))
            enter(patch.object(update, 'resolve_archive', side_effect=resolve))
            for name in ('msg_info', 'msg_ok'):
                enter(patch.object(update, name))
            update.update(101)
        return carry

    def test_the_bytes_carried_from_the_rootfs_are_counted_before_the_download(self):
        locate = Mock(return_value=Path('/registry/101/transactions/check'))
        carry = self.run_update(locate)
        carry.assert_called_once_with(101, unittest.mock.ANY, {'mounts': []}, ['/data'])
        self.assertEqual(locate.call_args.args[1:4], ([101], unittest.mock.ANY, 101))
        self.assertEqual(locate.call_args.args[4:] or (locate.call_args.kwargs.get('extra'),), (CARRIED,))


class MenuRoomCheck(unittest.TestCase):
    def status(self, record, update_flag):
        with contextlib.ExitStack() as stack:
            enter = stack.enter_context
            enter(patch.object(work_backup, 'application', return_value=(101, [101])))
            enter(patch.object(work_backup.instances, 'read', return_value=record))
            enter(patch.object(work_backup.instances, 'location', return_value=Path('/registry/101/oci-compose.json')))
            enter(patch.object(work_backup, 'required', side_effect=lambda vmids, extra=0: 2 * 1024 ** 3 + extra))
            enter(patch.object(work_backup, 'available', return_value=4 * 1024 ** 3))
            enter(patch.object(work_backup, 'storage_path', return_value=None))
            enter(patch.object(work_backup, 'file_storages', return_value=[{'storage': 'nas', 'free': 900 * 1024 ** 3}]))
            enter(patch.object(update.transaction, 'candidate_contract', return_value={'deployment': {'mounts': []}}))
            enter(patch.object(update.transaction, 'carried_rootfs_paths', return_value=['/data']))
            carry = enter(patch.object(update.transaction, 'rootfs_carry_room', return_value=CARRIED))
            return work_backup.status(Path('/registry'), 101, only_needed=True, update=update_flag), carry

    def test_an_update_that_fits_only_without_the_carried_content_offers_another_storage(self):
        record = {'status': 'installed', 'deployment': {}}
        state, carry = self.status(record, True)
        carry.assert_called_once_with(101, record, {'mounts': []}, ['/data'])
        self.assertFalse(state['fits'])
        self.assertEqual(state['needed'], 2 * 1024 ** 3 + CARRIED)
        self.assertEqual(state['candidates'], [{'storage': 'nas', 'free': 900 * 1024 ** 3}])

    def test_other_operations_and_stacks_count_the_backup_alone(self):
        for record, update_flag in (({'status': 'installed', 'deployment': {}}, False),
                                    ({'status': 'installed', 'deployment': {}, 'stack': {'members': []}}, True),
                                    ({'status': 'installed', 'deployment': {}, 'stack_member': {'primary_vmid': 100}}, True)):
            state, carry = self.status(record, update_flag)
            carry.assert_not_called()
            self.assertTrue(state['fits'])

    def test_the_menu_counts_the_carried_content_for_an_update_only(self):
        seen = []
        ui = type('UI', (), {})()
        with patch.object(work_backup, 'status', side_effect=lambda *a, **kw: seen.append(kw.get('update')) or {
                'fits': True, 'saved_fits': False}):
            management._work_backup_ready(ROOT, ui, 101, True)
            management._work_backup_ready(ROOT, ui, 101)
        self.assertEqual(seen, [True, False])


if __name__ == '__main__':
    unittest.main()
