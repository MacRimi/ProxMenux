"""Modify offers the second network device of a standalone application, its
fix when it is not host-managed, and applies it on its own."""
import copy
import ipaddress
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'remote'))

from proxmenux_oci import extra_network, host, recreation
import oci_extra_network as engine
import oci_instances as instances

ID = '11111111-1111-4111-8111-111111111111'


def record(**deployment):
    return {'vmid': 120, 'installation_id': ID, 'status': 'installed',
            'observed': {'config_sha256': 'before', 'config': ''},
            'template': {'id': 'bookstack', 'catalog_ui': {'title': 'BookStack'},
                         'container_contract': {'image': {'reference': 'example/bookstack:latest'}},
                         'proxmox': {'installer_profile': {}}},
            'deployment': {'vmid': 120, 'hostname': 'bookstack', 'resources': {'cores': 1, 'memory_mb': 512},
                           'network': {'bridge': 'vmbr0', 'ipv4': 'dhcp'}, 'rootfs': {'storage': 'local', 'size_gb': 8},
                           'mounts': [], 'devices': [], 'environment': [], **deployment}}


UNMANAGED = b'net0: name=eth0,bridge=vmbr0,host-managed=1,ip=dhcp\nnet1: name=eth1,bridge=vmbr5,ip=10.20.0.5/24\n'


class ScriptedUI:
    def __init__(self, choices=(), answers=(), confirms=(), reviews=(True,)):
        self.choices, self.answers = list(choices), list(answers)
        self.confirms, self.reviews = list(confirms), list(reviews)
        self.events = []

    def choose(self, text, options, default=None, **kwargs):
        self.events.append(('menu', text, dict(options), default))
        value = self.choices.pop(0)
        assert value is None or value in dict(options), (value, dict(options))
        return value

    def ask(self, text, default=None, **kwargs):
        self.events.append(('ask', text, default))
        return self.answers.pop(0)

    def confirm(self, text, default=False, **kwargs):
        self.events.append(('confirm', text, default))
        return self.confirms.pop(0)

    def review(self, text, *args, **kwargs):
        self.events.append(('review', text))
        return self.reviews.pop(0)

    def message(self, text, *args, **kwargs):
        self.events.append(('message', text))


class ModifyListTests(unittest.TestCase):
    def test_a_standalone_application_lists_its_second_network(self):
        options = dict(recreation.modification_options(record(), UNMANAGED))
        self.assertIn('network2', options)
        self.assertIn('vmbr5 · 10.20.0.5/24', options['network2'])
        self.assertIn('not host-managed', options['network2'])

    def test_members_of_a_suite_or_stack_get_it_from_their_installer(self):
        self.assertNotIn('network2', dict(recreation.modification_options(record(stack_managed=False))))
        member = dict(record(), stack_member={'primary_vmid': 100})
        self.assertNotIn('network2', dict(recreation.modification_options(member)))


class EditorTests(unittest.TestCase):
    def test_the_fix_is_offered_when_modify_opens(self):
        changed = dict(record(), observed={'config_sha256': 'after', 'config': ''})
        ui = ScriptedUI(choices=['apply'], confirms=[True])
        with patch.object(extra_network, 'edit', return_value=True) as edit, \
                patch.object(instances, 'read', return_value=changed):
            self.assertIs(recreation.edit_recreation(record(), ui, config=UNMANAGED), recreation.APPLIED)
        edit.assert_called_once()
        self.assertEqual(edit.call_args.args[2], 'host-managed')
        self.assertIn('not host-managed', ui.events[0][1])

    def test_a_managed_device_or_none_is_not_asked_about(self):
        for config in (b'net0: name=eth0,bridge=vmbr0,host-managed=1,ip=dhcp\n',
                       UNMANAGED.replace(b'ip=10.20.0.5/24', b'host-managed=1,ip=10.20.0.5/24')):
            ui = ScriptedUI(choices=['apply'])
            with patch.object(extra_network, 'edit') as edit:
                recreation.edit_recreation(record(), ui, config=config)
            edit.assert_not_called()
            self.assertFalse(any(event[0] == 'confirm' for event in ui.events))

    def test_it_is_changed_on_its_own_and_modify_continues_on_the_new_record(self):
        changed = dict(record(), observed={'config_sha256': 'after', 'config': ''})
        changed['deployment'] = dict(changed['deployment'], hostname='renamed')
        ui = ScriptedUI(choices=['network2', 'cores', 'apply'], answers=['3'])
        with patch.object(extra_network, 'edit', return_value=True) as edit, \
                patch.object(instances, 'read', return_value=changed):
            proposal = recreation.edit_recreation(record(), ui)
        edit.assert_called_once()
        self.assertEqual(proposal['base_config_sha256'], 'after')
        self.assertEqual(proposal['candidate']['deployment']['hostname'], 'renamed')
        self.assertEqual(proposal['candidate']['deployment']['resources']['cores'], 3)

    def test_a_change_that_failed_is_not_reported_as_applied(self):
        ui = ScriptedUI(choices=['network2', 'apply'])
        with patch.object(extra_network, 'edit', return_value=False), \
                patch.object(instances, 'read', return_value=record()):
            self.assertIsNone(recreation.edit_recreation(record(), ui))

    def test_leaving_modify_after_the_change_completes_the_operation(self):
        from unittest.mock import Mock
        from proxmenux_oci import management
        import oci_carried_record
        import oci_instance_reconcile
        row = {'vmid': 120, 'reason': 'matched', 'stack': False, 'pending': False, 'status': 'installed'}
        ui = Mock()
        ui.unattended = False
        with patch.object(management, 'carry_records', return_value={120: 'current'}), \
                patch.object(management, 'check_selected', return_value=row), \
                patch.object(management, '_selected_configuration', return_value=UNMANAGED), \
                patch.object(instances, 'read', return_value=record()), \
                patch.object(oci_instance_reconcile, 'propose', return_value=None), \
                patch.object(recreation, 'edit_recreation', return_value=recreation.APPLIED) as edit, \
                patch.object(management, '_run_lifecycle') as lifecycle, \
                patch('oci_work_backup.unreleased', return_value=[]):
            self.assertIs(management.manage_instance(ROOT, ui, row, action='modify'), True)
        self.assertEqual(edit.call_args.kwargs['config'], UNMANAGED)
        lifecycle.assert_not_called()

    def test_other_pending_changes_are_applied_or_discarded_first(self):
        ui = ScriptedUI(choices=['cores', 'network2', None], answers=['2'], confirms=[True])
        with patch.object(extra_network, 'edit') as edit:
            self.assertIsNone(recreation.edit_recreation(record(), ui))
        edit.assert_not_called()
        self.assertTrue(any(event[0] == 'message' and 'on its own' in event[1] for event in ui.events))


class DialogTests(unittest.TestCase):
    def setUp(self):
        self.ran = []

    def runner(self, command, title):
        request = json.loads(Path(command[command.index('--request') + 1]).read_text())
        self.ran.append((command, request))
        return True

    def edit(self, ui, config, running=True, bridges=(), registry=None, **patches):
        def command(*args):
            if args[:2] == ('pct', 'status'):
                return b'status: running\n' if running else b'status: stopped\n'
            return config
        with patch.object(instances, 'command', side_effect=command), \
                patch.object(host, 'bridges', return_value=list(bridges)), \
                patch.object(host, 'address_answers', return_value=False), \
                patch.object(engine, 'registry', return_value=registry or {}), \
                patch.object(engine, 'used_addresses', return_value={}), \
                patch.object(engine, 'host_networks', return_value=[]), \
                patch.object(engine, 'propose_private', return_value=('vmbr12', ipaddress.ip_network('10.77.2.0/24'))):
            return extra_network.edit(ui, record(), runner=self.runner)

    def test_a_new_private_network_for_two_applications(self):
        ui = ScriptedUI(choices=['new'], answers=['10.77.2.2/24'], confirms=[True, True])
        config = b'net0: name=eth0,bridge=vmbr0,host-managed=1,ip=dhcp\n'
        self.assertTrue(self.edit(ui, config, bridges=[{'iface': 'vmbr0', 'cidr': '192.168.1.2/24'}]))
        command, request = self.ran[0]
        self.assertIn('--restart', command)
        self.assertEqual(command[2:4], ['apply', '120'])
        self.assertEqual({k: request[k] for k in ('action', 'create', 'bridge', 'subnet', 'ipv4', 'firewall')},
                         {'action': 'set', 'create': True, 'bridge': 'vmbr12', 'subnet': '10.77.2.0/24',
                          'ipv4': '10.77.2.2/24', 'firewall': True})
        self.assertNotIn('gateway', request)
        self.assertEqual(request['base_config_sha256'], __import__('hashlib').sha256(config).hexdigest())
        # The address offered is the first free one after the host's.
        self.assertIn(('ask', ui.events[1][1], '10.77.2.2/24'), ui.events)

    def test_a_second_application_joins_the_private_network(self):
        ui = ScriptedUI(choices=['vmbr12', 'static'], answers=['10.77.2.3/24', ''], confirms=[True, False])
        rows = [{'iface': 'vmbr0', 'cidr': '192.168.1.2/24'}, {'iface': 'vmbr12', 'cidr': '10.77.2.1/24'},
                {'iface': 'vmbr10', 'cidr': '10.77.0.1/24'}]
        self.assertTrue(self.edit(ui, b'net0: name=eth0,bridge=vmbr0,host-managed=1,ip=dhcp\n', bridges=rows,
                                  registry={'vmbr12': '10.77.2.0/24'}))
        menu = ui.events[0][2]
        # The private network of a multi-container application is not offered.
        self.assertEqual(list(menu), ['vmbr0', 'vmbr12', 'new'])
        command, request = self.ran[0]
        self.assertNotIn('--restart', command)
        self.assertEqual((request['bridge'], request['ipv4'], request.get('create')), ('vmbr12', '10.77.2.3/24', None))
        # A private network of applications has no port to carry a VLAN: none is asked.
        self.assertIsNone(request['vlan_tag'])
        self.assertFalse(any(event[0] == 'message' for event in ui.events))

    def test_an_address_in_the_network_of_net0_is_asked_again(self):
        ui = ScriptedUI(choices=['vmbr5', 'static'], answers=['', '192.168.1.60/24', '10.20.0.5/24', ''],
                        confirms=[True, True])
        config = b'net0: name=eth0,bridge=vmbr0,host-managed=1,ip=192.168.1.50/24\n'
        self.assertTrue(self.edit(ui, config, bridges=[{'iface': 'vmbr5', 'cidr': ''}]))
        self.assertTrue(any(event[0] == 'message' and 'net0' in event[1] for event in ui.events))
        self.assertEqual(self.ran[0][1]['ipv4'], '10.20.0.5/24')

    def test_no_gateway_is_asked_while_net0_has_it(self):
        ui = ScriptedUI(choices=['vmbr5', 'static'], answers=['', '10.20.0.5/24'], confirms=[True, True])
        config = b'net0: name=eth0,bridge=vmbr0,host-managed=1,ip=192.168.1.50/24,gw=192.168.1.1\n'
        self.assertTrue(self.edit(ui, config, bridges=[{'iface': 'vmbr5', 'cidr': ''}]))
        self.assertEqual(len([event for event in ui.events if event[0] == 'ask']), 2)
        self.assertNotIn('gateway', self.ran[0][1])

    def test_the_fix_says_the_gateway_net0_has_is_removed(self):
        ui = ScriptedUI(choices=['host-managed'], confirms=[False])
        config = (b'net0: name=eth0,bridge=vmbr0,host-managed=1,ip=192.168.1.50/24,gw=192.168.1.1\n'
                  b'net1: name=eth1,bridge=vmbr5,ip=10.0.50.2/24,gw=10.0.50.1\n')
        self.assertTrue(self.edit(ui, config, bridges=[{'iface': 'vmbr5'}]))
        review = next(event[1] for event in ui.events if event[0] == 'review')
        self.assertIn('default route stays on the main network device (net0)', review)

    def test_an_unmanaged_device_is_fixed_or_removed(self):
        for action in ('host-managed', 'remove'):
            self.ran.clear()
            ui = ScriptedUI(choices=[action], confirms=[False])
            self.assertTrue(self.edit(ui, UNMANAGED, bridges=[{'iface': 'vmbr5'}]))
            self.assertEqual(ui.events[0][3], 'host-managed')
            self.assertEqual(self.ran[0][1]['action'], action)

    def test_from_the_monitor_the_firewall_and_a_new_bridge_follow_the_permissions_of_the_account(self):
        config = b'net0: name=eth0,bridge=vmbr0,host-managed=1,ip=dhcp\n'
        bridges = [{'iface': 'vmbr0', 'cidr': '192.168.1.2/24'}]
        # Controlling guests: neither a bridge on the host nor the firewall of the device.
        with patch.dict('os.environ', {'PROXMENUX_MONITOR_PERMISSIONS': 'apps guests view'}):
            ui = ScriptedUI(choices=['vmbr0', 'dhcp'], answers=[''], confirms=[False])
            self.assertTrue(self.edit(ui, config, bridges=bridges))
        self.assertEqual(list(ui.events[0][2]), ['vmbr0'])
        self.assertFalse(any(event[0] == 'confirm' and 'firewall' in event[1] for event in ui.events))
        self.assertIs(self.ran[-1][1]['firewall'], True)
        # A device whose firewall an administrator turned off keeps it as it is.
        turned_off = config + b'net1: name=eth1,bridge=vmbr0,host-managed=1,ip=dhcp,firewall=0\n'
        with patch.dict('os.environ', {'PROXMENUX_MONITOR_PERMISSIONS': 'guests'}):
            ui = ScriptedUI(choices=['set', 'vmbr0', 'dhcp'], answers=[''], confirms=[False])
            self.assertTrue(self.edit(ui, turned_off, bridges=bridges))
        self.assertIs(self.ran[-1][1]['firewall'], False)
        # Running tools creates the private networks of applications.
        with patch.dict('os.environ', {'PROXMENUX_MONITOR_PERMISSIONS': 'execute guests'}):
            ui = ScriptedUI(choices=['new'], answers=['10.77.2.2/24'], confirms=[False])
            self.assertTrue(self.edit(ui, config, bridges=bridges))
        self.assertEqual(list(ui.events[0][2]), ['vmbr0', 'new'])
        self.assertEqual((self.ran[-1][1]['create'], self.ran[-1][1]['firewall']), (True, True))
        # Administering asks about the firewall.
        with patch.dict('os.environ', {'PROXMENUX_MONITOR_PERMISSIONS': 'admin guests'}):
            ui = ScriptedUI(choices=['vmbr0', 'dhcp'], answers=[''], confirms=[False, False])
            self.assertTrue(self.edit(ui, config, bridges=bridges))
        self.assertIs(self.ran[-1][1]['firewall'], False)

    def test_declining_the_review_runs_nothing(self):
        ui = ScriptedUI(choices=['remove'], reviews=[False])
        self.assertIsNone(self.edit(ui, UNMANAGED))
        self.assertEqual(self.ran, [])


if __name__ == '__main__':
    unittest.main()
