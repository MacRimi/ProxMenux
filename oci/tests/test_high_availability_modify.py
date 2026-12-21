"""Proxmox leaves the stop and start of a container that HA manages to the HA
manager, which acts later: a Modify that restarts such a container is refused
before anything is stopped or changed, and a member that does not stop is
never changed while it runs."""
import contextlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'src')]

import oci_immich_recognition as recognition  # noqa: E402
import oci_native_modify  # noqa: E402
import oci_operation_notice  # noqa: E402
import oci_resource_modify  # noqa: E402
import oci_stack_modify as stack_modify  # noqa: E402
import oci_update_current as update  # noqa: E402


def answers(ha, running=True):
    """`pct status` and `pvesh get /cluster/ha/resources` as Proxmox answers them."""
    calls = []

    def run(*args):
        calls.append(args)
        if args[:2] == ('pct', 'status'):
            return b'status: running\n' if running else b'status: stopped\n'
        if args[:3] == ('pvesh', 'get', '/cluster/ha/resources'):
            return json.dumps([{'sid': f'ct:{vmid}', 'state': 'started'} for vmid in ha]).encode()
        return b''
    return run, calls


class NativeModifyTests(unittest.TestCase):
    def setUp(self):
        self.backup, self.apply = Mock(), Mock(return_value='applied')

    def modify(self, ha, restart=True, running=True):
        record = {'status': 'installed', 'observed': {'image': {}}}
        run, _ = answers(ha, running)
        with contextlib.ExitStack() as stack:
            for target, name, value in (
                    (update.instances, 'locked', Mock(return_value=contextlib.nullcontext())),
                    (update.instances, 'read', Mock(return_value=record)),
                    (update.instances, 'command', Mock(side_effect=run)),
                    (update.transaction, 'candidate_contract', Mock(return_value={})),
                    (update.transaction, 'external_changes', Mock(return_value={})),
                    (update.transaction, 'run', Mock(side_effect=run)),
                    (oci_resource_modify, 'changes', Mock(return_value=None)),
                    (oci_native_modify, 'changes', Mock(return_value={'environment'})),
                    (oci_native_modify, 'plan', Mock(return_value={'restart': restart})),
                    (oci_native_modify, 'apply', self.apply),
                    (oci_operation_notice, 'operation', Mock(return_value=contextlib.nullcontext())),
                    (update, 'application_name', Mock(return_value='Example')),
                    (update, 'report_own_address', Mock()),
                    (update, 'backup_native_settings', self.backup),
                    (update, 'msg_info', Mock()), (update, 'msg_ok', Mock())):
                stack.enter_context(patch.object(target, name, value))
            return update.update(101, proposal={})

    def test_a_restart_is_refused_before_the_backup_and_the_change(self):
        with self.assertRaisesRegex(ValueError, r'ha-manager remove ct:101'):
            self.modify([101])
        self.backup.assert_not_called()
        self.apply.assert_not_called()

    def test_without_a_restart_or_while_stopped_the_change_goes_on(self):
        for options in ({'restart': False}, {'running': False}):
            with self.subTest(options=options):
                self.assertEqual(self.modify([101], **options), 'applied')

    def test_a_container_outside_ha_is_changed(self):
        self.assertEqual(self.modify([202]), 'applied')
        self.backup.assert_called_once()


CHANGES = {'remove_mounts': [], 'add_mounts': [{'type': 'host-bind', 'container_path': '/media',
                                                 'source': '/srv/media'}],
           'change_mounts': {}, 'remove_devices': [], 'add_devices': [], 'resources': {},
           'environment': {'set': {}, 'unset': []}}


class MemberModifyTests(unittest.TestCase):
    def modify(self, ha, stops=True):
        commands = []

        def pct(*command):
            commands.append(command)
            if command[:2] == ('pct', 'shutdown'):
                state['running'] = not stops
            return 'arch: amd64\n' if command[:2] == ('pct', 'config') else ''
        state = {'running': True}
        record = {'vmid': 130, 'installation_id': 'member', 'stack_member': {'primary_vmid': 129}, 'deployment': {}}
        run, _ = answers(ha)
        with patch.object(stack_modify, 'run', side_effect=pct), \
                patch.object(stack_modify.instances, 'read', return_value=record), \
                patch.object(stack_modify.instances, 'command', return_value=b'arch: amd64\n'), \
                patch.object(stack_modify, 'settings_values', return_value={}), \
                patch.object(stack_modify, 'is_running', side_effect=lambda vmid: state['running']), \
                patch.object(stack_modify.transaction, 'run', side_effect=run), \
                patch.object(stack_modify, 'apply') as apply, \
                patch.object(stack_modify, 'msg_info'), patch.object(stack_modify, 'msg_ok'), \
                self.assertRaises(ValueError) as refused:
            stack_modify._modify(Path('/nonexistent'), 130, CHANGES)
        return [command[:2] for command in commands], apply, str(refused.exception)

    def test_a_running_member_ha_manages_is_refused_before_it_is_stopped(self):
        commands, apply, error = self.modify([130])
        self.assertIn('ha-manager remove ct:130', error)
        self.assertNotIn(('pct', 'shutdown'), commands)
        self.assertNotIn(('pct', 'stop'), commands)
        apply.assert_not_called()

    def test_a_member_that_does_not_stop_is_not_changed(self):
        commands, apply, error = self.modify([], stops=False)
        self.assertIn('did not stop', error)
        self.assertIn(('pct', 'shutdown'), commands)
        self.assertNotIn(('pct', 'set'), commands)
        self.assertNotIn(('pct', 'start'), commands)
        apply.assert_not_called()


PRIMARY = {'stack': {'template': {'proxmox': {'application_options': {'machine_learning': {
    'profile_images': {'cpu': 'example/ml:cpu', 'cuda': 'example/ml:cuda'}}}}}}}


class RecognitionTests(unittest.TestCase):
    def test_a_stack_ha_manages_is_refused_before_its_member_is_stopped(self):
        found = {role: {'vmid': vmid, 'status': 'installed', 'deployment': {}}
                 for role, vmid in (('server', 100), ('database', 101), ('valkey', 102), ('machine-learning', 103))}
        found['machine-learning']['deployment']['machine_learning'] = {'acceleration': 'cuda'}
        run, _ = answers([102])
        with patch.object(recognition.instances, 'locked', return_value=contextlib.nullcontext()), \
                patch.object(recognition, 'members', return_value=(PRIMARY, found)), \
                patch.object(recognition.transaction, 'run', side_effect=run), \
                patch.object(recognition.oci_stack_modify, 'is_running', return_value=True), \
                patch.object(recognition, 'stop') as stop, patch.object(recognition, 'apply') as apply, \
                patch.object(recognition.oci_stack_native, 'run') as stack_run:
            with self.assertRaisesRegex(ValueError, r'ha-manager remove ct:102'):
                recognition.change(Path('/nonexistent'), 100, 'cpu')
        stop.assert_not_called()
        apply.assert_not_called()
        stack_run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
