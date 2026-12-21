"""A stack its adapter installed leaves its update in the native layout: the
members still laid out by the installer are rebuilt with their own image once
another member takes a new one, and a stack left mixed by an earlier update
translates only those members."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'src')]

import oci_stack_native as native  # noqa: E402

ADAPTER = {'name': 'immich', 'record': lambda record: {**record, 'translated': True}}


def member(vmid, legacy):
    return {'vmid': vmid, 'deployment': {'rootfs_adaptation_replay_required': legacy,
                                         'replay_profile': {'adapter': 'install_immich_stack.sh'}}}


class MixedAdapterPlan(unittest.TestCase):
    def plan(self, records):
        with patch.dict(native.adapters.ADAPTERS, {'install_immich_stack.sh': ADAPTER}), \
             patch.object(native.oci_stack_plan, 'build',
                          side_effect=lambda primary, translated, inventory, operation: {'members': translated}):
            return native.mixed_adapter_plan({'vmid': 1}, records, {}, 'update')

    def test_only_the_members_in_the_installer_layout_are_translated(self):
        records = {1: member(1, False), 2: member(2, False), 3: member(3, True), 4: member(4, True)}
        plan = self.plan(records)
        self.assertEqual(plan['replay_members'], [3, 4])
        self.assertTrue(plan['immich_replay'])
        self.assertEqual({vmid for vmid, r in plan['members'].items() if r.get('translated')}, {3, 4})
        self.assertEqual(len(plan['original_members']), 4)

    def test_a_stack_without_mixed_members_takes_its_usual_plan(self):
        self.assertIsNone(self.plan({1: member(1, False), 2: member(2, False)}))
        self.assertIsNone(self.plan({1: member(1, True), 2: member(2, True)}))


class InstallerLayoutRebuild(unittest.TestCase):
    def adapter(self, plan):
        adapter = native.NativeAdapter.__new__(native.NativeAdapter)
        adapter.plan = plan
        adapter.records = {m['vmid']: m for m in plan['members']}
        adapter.original_records = {m['vmid']: m for m in plan.get('original_members', plan['members'])}
        adapter.services = {m['vmid']: {} for m in plan['members']}
        return adapter

    def rebuilt(self, plan):
        adapter = self.adapter(plan)
        state = {'prepared': {str(m['vmid']): {'unchanged': True, 'digest': 'sha256:' + '0' * 64}
                              for m in plan['members']}}
        state['prepared']['1'] = {'archive': '/new.tar', 'digest': 'sha256:' + '1' * 64}
        with patch.object(adapter, 'check_job_monitor'), \
             patch.object(adapter, 'prepare', return_value={'archive': '/same.tar'}) as prepare:
            adapter.prepare_changed_stack(state)
        return sorted(call.args[0]['vmid'] for call in prepare.call_args_list)

    def test_members_in_the_installer_layout_are_rebuilt_with_the_stack(self):
        members = [member(1, True), member(2, True), member(3, True)]
        self.assertEqual(self.rebuilt({'members': members, 'immich_replay': True}), [2, 3])

    def test_in_a_mixed_stack_only_its_translated_members_are_rebuilt(self):
        members = [member(1, False), member(2, False), member(3, True)]
        plan = {'members': members, 'immich_replay': True, 'replay_members': [3]}
        self.assertEqual(self.rebuilt(plan), [3])

    def test_a_native_stack_rebuilds_nothing_unchanged(self):
        members = [member(1, False), member(2, False)]
        self.assertEqual(self.rebuilt({'members': members}), [])


if __name__ == '__main__':
    unittest.main()
