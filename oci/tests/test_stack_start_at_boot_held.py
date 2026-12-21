"""While the members of a stack are replaced, none of them starts with the
host: the recovery restores every member from its backup, and what a member
started at boot wrote since would be lost. The setting comes back with the
backups, with a recovery that restores nothing, and when the stack is saved."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'tests')]
import oci_instance_transaction as member_tx  # noqa: E402
import oci_stack_native as native  # noqa: E402
import oci_stack_transaction as tx  # noqa: E402

from test_update_repeated_work import Adapter  # noqa: E402


class HoldingAdapter(Adapter):
    def __init__(self, *args, path=None, fail_hold=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.path, self.fail_hold = path, fail_hold

    def starts_at_boot(self):
        return [9601, 9600]

    def hold_start_at_boot(self, vmids):
        saved = json.loads(self.path.read_text())
        self.events.append(('hold', tuple(vmids), tuple(saved['start_at_boot_held']), saved['replacement_intent']))
        if self.fail_hold:
            raise RuntimeError('pct set failed')

    def give_back_start_at_boot(self, vmids):
        self.events.append(('give back', tuple(vmids)))


class Coordinator(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'transaction.json'
        self.plan = {'operation': 'update', 'primary_vmid': 9600,
                     'members': [{'vmid': 9600}, {'vmid': 9601}],
                     'start_order': [9601, 9600], 'stop_order': [9600, 9601]}

    def run_plan(self, adapter):
        with patch.object(tx.member_tx, 'report_error'):
            return tx.execute(self.path, adapter, self.plan)

    def names(self, adapter):
        return [event[0] for event in adapter.events]

    def test_every_member_is_held_once_backed_up_and_before_any_replacement(self):
        adapter = HoldingAdapter([9601], path=self.path)
        self.run_plan(adapter)
        names = self.names(adapter)
        self.assertLess(names.index('verified'), names.index('hold'))
        self.assertLess(names.index('hold'), names.index('replace'))
        # Saved in the journal before Proxmox is changed, and before the
        # recovery would restore the backups.
        self.assertEqual(adapter.events[names.index('hold')], ('hold', (9601, 9600), (9601, 9600), False))
        self.assertNotIn('give back', names)

    def test_a_recovery_that_restores_nothing_gives_the_setting_back(self):
        adapter = HoldingAdapter([9601], path=self.path, fail_hold=True)
        with self.assertRaisesRegex(RuntimeError, 'pct set failed'):
            self.run_plan(adapter)
        names = self.names(adapter)
        self.assertNotIn('restore', names)
        self.assertLess(names.index('give back'), names.index('running'))
        self.assertEqual(adapter.events[names.index('give back')], ('give back', (9601, 9600)))

    def test_a_restore_brings_the_setting_back_with_the_backups(self):
        adapter = HoldingAdapter([9601], ('health', 9600), path=self.path)
        with self.assertRaisesRegex(RuntimeError, 'not ready'):
            self.run_plan(adapter)
        self.assertIn('restore', self.names(adapter))
        self.assertNotIn('give back', self.names(adapter))

    def test_a_journal_naming_another_container_is_not_recovered(self):
        state = {'phase': 'replacing', 'id': 'x', 'plan': self.plan, 'running': {'9600': True, '9601': True},
                 'stop_intent': True, 'replacement_intent': False, 'backups': {}, 'start_at_boot_held': [9700]}
        with self.assertRaisesRegex(ValueError, 'incomplete recovery state'):
            tx.recover_state(self.path, state, HoldingAdapter(path=self.path))


DESCRIPTION = 'description: proxmenux-instance=11111111-2222-3333-4444-555555555555\n'
RECORDED = DESCRIPTION + 'arch: amd64\nmemory: 512\nonboot: 1\n\n[snap]\nonboot: 1\n'


class NativeMembers(unittest.TestCase):
    def setUp(self):
        record = {'vmid': 9601, 'installation_id': '11111111-2222-3333-4444-555555555555',
                  'observed': {'config': RECORDED}, 'deployment': {'onboot': True}}
        primary = {'vmid': 9600, 'installation_id': 'p', 'observed': {'config': ''}, 'deployment': {},
                   'stack': {'deployment': {'services': [{'vmid': 9600}, {'vmid': 9601}]}}}
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        plan = {'primary_vmid': 9600, 'members': [primary, record], 'start_order': [9601, 9600]}
        self.adapter = native.NativeAdapter(Path(self.temp.name), Path(self.temp.name) / 'transaction.json', plan)
        self.record = record

    def test_only_the_start_at_boot_of_a_held_member_may_be_off(self):
        held = {'start_at_boot_held': [9601]}
        off = RECORDED.replace('onboot: 1\n\n', 'onboot: 0\n\n', 1).encode()
        self.assertTrue(self.adapter.as_recorded(9601, self.record, RECORDED.encode(), held))
        self.assertTrue(self.adapter.as_recorded(9601, self.record, off, held))
        self.assertFalse(self.adapter.as_recorded(9601, self.record, off, {}))
        self.assertFalse(self.adapter.as_recorded(9601, self.record, off.replace(b'memory: 512', b'memory: 1024'), held))
        self.assertFalse(self.adapter.as_recorded(
            9601, self.record, RECORDED.replace('[snap]\nonboot: 1', '[snap]\nonboot: 0').encode(), held))

    def test_hold_and_give_back_change_only_what_they_must(self):
        configs = {9601: RECORDED.encode(), 9600: (DESCRIPTION.replace('proxmenux-instance=1', 'p') + 'onboot: 0\n').encode()}
        self.adapter.records[9600]['installation_id'] = 'p'
        calls = []

        def run(*args):
            calls.append(args)
            if args[:2] == ('pct', 'set'):
                vmid = int(args[2])
                configs[vmid] = configs[vmid].replace(b'onboot: ' + (b'0' if args[4] == '1' else b'1') + b'\n',
                                                      b'onboot: ' + args[4].encode() + b'\n', 1)
                return b''
            return configs[int(args[2])]

        with patch.object(member_tx, 'run', side_effect=run), patch.object(native.Path, 'exists', return_value=True):
            held = self.adapter.starts_at_boot()
            self.assertEqual(held, [9601])
            self.adapter.hold_start_at_boot(held)
            self.assertEqual(native.start_at_boot(configs[9601]), '0')
            self.assertIn(b'[snap]\nonboot: 1', configs[9601])
            self.adapter.give_back_start_at_boot(held)
            self.adapter.give_back_start_at_boot(held)
        self.assertEqual(configs[9601], RECORDED.encode())
        self.assertEqual([c for c in calls if c[:2] == ('pct', 'set')],
                         [('pct', 'set', '9601', '--onboot', '0'), ('pct', 'set', '9601', '--onboot', '1')])


class MemberChecks(unittest.TestCase):
    def test_a_member_held_by_its_stack_is_checked_with_the_start_at_boot_of_its_record(self):
        record = {'observed': {'config': 'arch: amd64\nonboot: 1\n'}}
        self.assertEqual(member_tx.with_recorded_start_at_boot(b'arch: amd64\nonboot: 0\n\n[snap]\nonboot: 0\n', record),
                         b'arch: amd64\nonboot: 1\n\n[snap]\nonboot: 0\n')
        self.assertEqual(member_tx.with_recorded_start_at_boot(b'arch: amd64\nonboot: 0\n', {'observed': {'config': ''}}),
                         b'arch: amd64\n')

    def test_the_member_operation_is_told_and_does_not_hold_it_again(self):
        source = (ROOT / 'remote/oci_instance_transaction.py').read_text()
        self.assertIn("held_by_stack = bool(coordinated and coordinated.get('start_at_boot_held'))", source)
        self.assertIn("if cfg.get('onboot') == '1' and not held_by_stack:", source)


if __name__ == '__main__':
    unittest.main()
