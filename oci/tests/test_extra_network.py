"""The second network device (net1) of a standalone OCI application: Modify
adds, changes or removes it always host-managed, checks its address, and a
private bridge created for it goes with the last guest on it."""
import contextlib
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'remote'))

import oci_extra_network as extra
import oci_instance_transaction as transaction
import oci_instances as instances
import oci_native_modify as native
import oci_operation_notice
import oci_remove
import host_isolation

ID = '11111111-1111-4111-8111-111111111111'
NET0 = 'net0: name=eth0,bridge=vmbr0,firewall=1,host-managed=1,hwaddr=BC:24:11:00:00:01,ip=192.168.1.50/24,gw=192.168.1.1,type=veth'


def config(*lines):
    text = '\n'.join([f'description: <!-- proxmenux-instance={ID} -->', 'hostname: app', NET0, *lines]) + '\n'
    return text.encode()


def record(**extra_keys):
    value = {'schema_version': 1, 'vmid': 120, 'installation_id': ID, 'status': 'installed',
             'template': {'id': 'bookstack'}, 'deployment': {'network': {'bridge': 'vmbr0'}},
             'observed': {'config': config().decode(), 'archive_path': '/a', 'resolved_registry_digest': 'sha256:x',
                          'image': {}}}
    value.update(extra_keys)
    return value


class HostFixture(unittest.TestCase):
    """A node with bridges vmbr0 and vmbr5, each with a physical port, and
    the guests the test writes."""

    def setUp(self):
        host_isolation.isolate(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.net = self.base / 'net'
        for bridge in ('vmbr0', 'vmbr5'):
            (self.net / bridge / 'bridge').mkdir(parents=True)
            (self.net / bridge / 'brif' / f'eno{bridge[-1]}').mkdir(parents=True)
        self.guests = self.base / 'nodes'
        self.root = self.base / 'instances'
        self.root.mkdir()
        for target, value in (('SYS_NET', self.net), ('GUESTS', self.guests)):
            patcher = patch.object(extra, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.host = {}
        patcher = patch.object(extra, 'host_networks', side_effect=lambda bridge: self.host.get(bridge, []))
        patcher.start()
        self.addCleanup(patcher.stop)

    def guest(self, kind, vmid, *lines):
        path = self.guests / 'pve' / kind / f'{vmid}.conf'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(lines) + '\n')


class DesiredLineTests(HostFixture):
    def test_a_new_device_is_host_managed_with_firewall_and_no_gateway(self):
        line, created = extra.desired(self.root, 120, config(), {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'})
        fields = extra.fields(line)
        self.assertIsNone(created)
        self.assertEqual(fields['host-managed'], '1')
        self.assertEqual(fields['firewall'], '1')
        self.assertEqual((fields['name'], fields['bridge'], fields['ip'], fields['type']),
                         ('eth1', 'vmbr5', '10.20.0.5/24', 'veth'))
        self.assertNotIn('gw', fields)

    def test_changing_it_keeps_what_proxmox_set_besides(self):
        current = config('net1: name=lan2,bridge=vmbr5,hwaddr=BC:24:11:00:00:02,ip=10.20.0.5/24,gw=10.20.0.1,mtu=1400,type=veth')
        line, _ = extra.desired(self.root, 120, current, {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.6/24',
                                                         'vlan_tag': 30, 'firewall': False})
        fields = extra.fields(line)
        self.assertEqual((fields['name'], fields['hwaddr'], fields['mtu']), ('lan2', 'BC:24:11:00:00:02', '1400'))
        self.assertEqual((fields['ip'], fields['tag'], fields['firewall'], fields['host-managed']),
                         ('10.20.0.6/24', '30', '0', '1'))
        self.assertNotIn('gw', fields)

    def test_the_fix_only_adds_host_managed(self):
        current = config('net1: name=eth1,bridge=vmbr5,hwaddr=BC:24:11:00:00:02,ip=10.20.0.5/24,type=veth')
        self.assertTrue(extra.unmanaged(current))
        line, _ = extra.desired(self.root, 120, current, {'action': 'host-managed'})
        self.assertEqual(extra.fields(line), {**extra.current(current), 'host-managed': '1'})
        self.assertFalse(extra.unmanaged(config('net1: ' + line)))

    def test_removal_and_fix_need_a_device(self):
        for action in ('remove', 'host-managed'):
            with self.assertRaises(ValueError):
                extra.desired(self.root, 120, config(), {'action': action})
        self.assertEqual(extra.desired(self.root, 120, config('net1: name=eth1,bridge=vmbr5,ip=dhcp'),
                                       {'action': 'remove'}), (None, None))

    def test_the_bridge_must_exist(self):
        with self.assertRaisesRegex(ValueError, 'does not exist'):
            extra.desired(self.root, 120, config(), {'action': 'set', 'bridge': 'vmbr9', 'ipv4': '10.20.0.5/24'})

    def test_the_address_cannot_overlap_the_network_of_net0(self):
        with self.assertRaisesRegex(ValueError, 'net0'):
            extra.desired(self.root, 120, config(), {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '192.168.1.60/24'})

    def test_net0_on_dhcp_is_judged_by_the_network_of_its_bridge(self):
        import ipaddress
        dhcp = config().replace(b'ip=192.168.1.50/24,gw=192.168.1.1', b'ip=dhcp')
        self.host['vmbr0'] = [ipaddress.ip_interface('192.168.1.2/24')]
        with self.assertRaisesRegex(ValueError, 'net0'):
            extra.desired(self.root, 120, dhcp, {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '192.168.1.60/24'})
        self.assertTrue(extra.desired(self.root, 120, dhcp, {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'})[0])

    def test_an_address_another_guest_uses_on_that_bridge_and_vlan_is_refused(self):
        self.guest('lxc', 130, 'net0: name=eth0,bridge=vmbr5,ip=10.20.0.7/24,type=veth')
        self.guest('qemu-server', 140, 'net0: virtio=BC:24:11:00:00:09,bridge=vmbr5', 'ipconfig0: ip=10.20.0.8/24')
        for address in ('10.20.0.7/24', '10.20.0.8/24'):
            with self.subTest(address=address), self.assertRaisesRegex(ValueError, 'already used'):
                extra.desired(self.root, 120, config(), {'action': 'set', 'bridge': 'vmbr5', 'ipv4': address})
        # The same address on another VLAN is another network.
        self.assertTrue(extra.desired(self.root, 120, config(), {'action': 'set', 'bridge': 'vmbr5',
                                                                 'ipv4': '10.20.0.7/24', 'vlan_tag': 30})[0])

    def test_its_own_address_is_not_taken_for_another_guest(self):
        current = config('net1: name=eth1,bridge=vmbr5,ip=10.20.0.5/24,type=veth')
        self.guest('lxc', 120, *current.decode().splitlines())
        line, _ = extra.desired(self.root, 120, current, {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'})
        self.assertEqual(extra.fields(line)['host-managed'], '1')

    def test_a_gateway_must_be_in_its_network_and_dhcp_takes_none(self):
        base = {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'}
        current = config().replace(b',gw=192.168.1.1', b'')
        with self.assertRaises(ValueError):
            extra.desired(self.root, 120, current, {**base, 'gateway': '10.30.0.1'})
        with self.assertRaises(ValueError):
            extra.desired(self.root, 120, current, {**base, 'ipv4': 'dhcp', 'gateway': '10.20.0.1'})
        line, _ = extra.desired(self.root, 120, current, {**base, 'gateway': '10.20.0.1'})
        self.assertEqual(extra.fields(line)['gw'], '10.20.0.1')
        self.assertEqual(extra.fields(extra.desired(self.root, 120, current, {**base, 'ipv4': 'dhcp'})[0])['ip'], 'dhcp')

    def test_a_new_private_network_must_still_be_free(self):
        import ipaddress
        request = {'action': 'set', 'create': True, 'bridge': 'vmbr12', 'subnet': '10.77.2.0/24', 'ipv4': '10.77.2.2/24'}
        with patch.object(extra, 'existing_bridges', return_value={'vmbr0'}), \
                patch.object(extra, 'existing_networks', return_value=[]):
            line, created = extra.desired(self.root, 120, config(), request)
            self.assertEqual(created, ('vmbr12', ipaddress.ip_network('10.77.2.0/24')))
            self.assertEqual(extra.fields(line)['bridge'], 'vmbr12')
            for address in ('10.77.2.1/24', '10.77.3.2/24'):
                with self.subTest(address=address), self.assertRaises(ValueError):
                    extra.desired(self.root, 120, config(), {**request, 'ipv4': address})
        with patch.object(extra, 'existing_bridges', return_value={'vmbr12'}), \
                patch.object(extra, 'existing_networks', return_value=[]), \
                self.assertRaisesRegex(ValueError, 'no longer free'):
            extra.desired(self.root, 120, config(), request)
        with patch.object(extra, 'existing_bridges', return_value=set()), \
                patch.object(extra, 'existing_networks', return_value=[ipaddress.ip_network('10.77.2.0/24')]), \
                self.assertRaisesRegex(ValueError, 'no longer free'):
            extra.desired(self.root, 120, config(), request)

    def test_only_a_standalone_application_is_offered(self):
        self.assertTrue(extra.eligible(record()))
        self.assertFalse(extra.eligible(record(stack_member={'primary_vmid': 100})))
        self.assertFalse(extra.eligible(record(stack={'members': []})))
        self.assertFalse(extra.eligible(record(deployment={'stack_managed': False})))
        self.assertFalse(extra.eligible(record(deployment={'host_monitor': True})))


class GatewayTests(HostFixture):
    """Proxmox adds the gateway of a host-managed device as a default route:
    with net0 holding one, a second stops the container from starting."""

    UNMANAGED = 'net1: name=eth1,bridge=vmbr5,hwaddr=BC:24:11:00:00:02,ip=10.0.50.2/24,gw=10.0.50.1,type=veth'

    def test_the_fix_leaves_out_the_gateway_net0_already_has(self):
        current = config(self.UNMANAGED)
        self.assertEqual(extra.dropped_gateways(current), ['gw'])
        line, _ = extra.desired(self.root, 120, current, {'action': 'host-managed'})
        fields = extra.fields(line)
        self.assertNotIn('gw', fields)
        self.assertEqual((fields['ip'], fields['hwaddr'], fields['host-managed']),
                         ('10.0.50.2/24', 'BC:24:11:00:00:02', '1'))

    def test_without_a_gateway_on_net0_the_fix_keeps_it(self):
        current = config(self.UNMANAGED).replace(b',gw=192.168.1.1', b'')
        self.assertEqual(extra.dropped_gateways(current), [])
        line, _ = extra.desired(self.root, 120, current, {'action': 'host-managed'})
        self.assertEqual(extra.fields(line)['gw'], '10.0.50.1')

    def test_a_typed_gateway_is_refused_while_net0_has_one(self):
        request = {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.0.50.2/24', 'gateway': '10.0.50.1'}
        with self.assertRaisesRegex(ValueError, 'net0'):
            extra.desired(self.root, 120, config(), request)
        line, _ = extra.desired(self.root, 120, config().replace(b',gw=192.168.1.1', b''), request)
        self.assertEqual(extra.fields(line)['gw'], '10.0.50.1')

    def test_an_ipv6_gateway_net0_has_is_left_out_on_a_change(self):
        current = config('net1: name=eth1,bridge=vmbr5,ip=10.0.50.2/24,ip6=fd00::2/64,gw6=fd00::1,type=veth')
        current = current.replace(b'gw=192.168.1.1', b'gw=192.168.1.1,ip6=fd01::2/64,gw6=fd01::1')
        line, _ = extra.desired(self.root, 120, current, {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.0.50.2/24'})
        fields = extra.fields(line)
        self.assertNotIn('gw6', fields)
        self.assertEqual(fields['ip6'], 'fd00::2/64')

    def test_the_review_says_the_gateway_is_removed(self):
        from proxmenux_oci import extra_network as menu
        text = menu.describe({'action': 'host-managed'}, ['gw'])
        self.assertIn('default route stays on the main network device', text)
        self.assertNotIn('default route', menu.describe({'action': 'host-managed'}))


class VlanTests(HostFixture):
    def test_a_private_network_of_applications_takes_no_vlan(self):
        (self.net / 'vmbr12' / 'bridge').mkdir(parents=True)
        (self.net / 'vmbr12' / 'brif').mkdir()
        extra._save_registry(self.root, {'vmbr12': '10.77.2.0/24'})
        request = {'action': 'set', 'bridge': 'vmbr12', 'ipv4': '10.77.2.3/24'}
        with self.assertRaisesRegex(ValueError, 'VLAN'):
            extra.desired(self.root, 120, config(), {**request, 'vlan_tag': 5})
        self.assertNotIn('tag', extra.fields(extra.desired(self.root, 120, config(), request)[0]))

    def test_a_bridge_without_a_port_takes_one_only_when_vlan_aware(self):
        (self.net / 'vmbr7' / 'bridge').mkdir(parents=True)
        (self.net / 'vmbr7' / 'brif' / 'veth130i0').mkdir(parents=True)
        request = {'action': 'set', 'bridge': 'vmbr7', 'ipv4': '10.30.0.5/24', 'vlan_tag': 5}
        with self.assertRaisesRegex(ValueError, 'VLAN'):
            extra.desired(self.root, 120, config(), request)
        (self.net / 'vmbr7' / 'bridge' / 'vlan_filtering').write_text('1\n')
        self.assertEqual(extra.fields(extra.desired(self.root, 120, config(), request)[0])['tag'], '5')


class OpenVSwitchTests(HostFixture):
    def test_an_open_vswitch_bridge_is_accepted(self):
        (self.net / 'vmbr9').mkdir()
        request = {'action': 'set', 'bridge': 'vmbr9', 'ipv4': '10.30.0.5/24', 'vlan_tag': 5}
        with patch.object(extra.subprocess, 'run', return_value=Mock(returncode=0)) as run:
            line, _ = extra.desired(self.root, 120, config(), request)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ['ovs-vsctl', 'br-exists', 'vmbr9'])
        self.assertEqual(extra.fields(line)['tag'], '5')
        with patch.object(extra.subprocess, 'run', return_value=Mock(returncode=2)), \
                self.assertRaisesRegex(ValueError, 'does not exist'):
            extra.desired(self.root, 120, config(), request)


class ReleaseTests(HostFixture):
    def save(self, bridges):
        extra._save_registry(self.root, bridges)

    def test_an_unused_private_bridge_is_released_and_forgotten(self):
        self.save({'vmbr12': '10.77.2.0/24'})
        (self.net / 'vmbr12' / 'brif').mkdir(parents=True)

        def release(bridge):
            import shutil
            shutil.rmtree(self.net / bridge)
            return True
        with patch.object(oci_remove, 'bridge_in_use', return_value=False), \
                patch.object(oci_remove, 'foreign_bridge', return_value=False), \
                patch.object(oci_remove, 'release_bridge', side_effect=release) as released, \
                patch.object(extra, 'msg_ok'):
            self.assertTrue(extra.release_unused(self.root, {120}))
        released.assert_called_once_with('vmbr12')
        self.assertEqual(extra.registry(self.root), {})

    def test_a_bridge_a_guest_still_uses_is_kept(self):
        self.save({'vmbr12': '10.77.2.0/24'})
        with patch.object(oci_remove, 'bridge_in_use', return_value=True), \
                patch.object(oci_remove, 'release_bridge') as released:
            self.assertTrue(extra.release_unused(self.root))
        released.assert_not_called()
        self.assertEqual(extra.registry(self.root), {'vmbr12': '10.77.2.0/24'})

    def test_a_bridge_the_user_gave_more_is_only_forgotten(self):
        self.save({'vmbr12': '10.77.2.0/24'})
        with patch.object(oci_remove, 'bridge_in_use', return_value=False), \
                patch.object(oci_remove, 'foreign_bridge', return_value=True), \
                patch.object(oci_remove, 'release_bridge') as released:
            self.assertTrue(extra.release_unused(self.root))
        released.assert_not_called()
        self.assertEqual(extra.registry(self.root), {})

    def test_a_bridge_that_could_not_be_released_stays_listed(self):
        self.save({'vmbr12': '10.77.2.0/24'})
        (self.net / 'vmbr12' / 'brif').mkdir(parents=True)
        with patch.object(oci_remove, 'bridge_in_use', return_value=False), \
                patch.object(oci_remove, 'foreign_bridge', return_value=False), \
                patch.object(oci_remove, 'release_bridge', return_value=False), \
                patch.object(extra, 'msg_warn'):
            self.assertFalse(extra.release_unused(self.root))
        self.assertEqual(extra.registry(self.root), {'vmbr12': '10.77.2.0/24'})

    def test_a_bridge_whose_definition_could_not_be_removed_stays_listed(self):
        self.save({'vmbr12': '10.77.2.0/24'})
        with patch.object(oci_remove, 'bridge_in_use', return_value=False), \
                patch.object(oci_remove, 'foreign_bridge', return_value=False), \
                patch.object(oci_remove, 'release_bridge', return_value=False), \
                patch.object(extra, '_defined', return_value=True), \
                patch.object(extra, 'msg_warn') as warned:
            self.assertFalse(extra.release_unused(self.root))
        warned.assert_called_once()
        self.assertEqual(extra.registry(self.root), {'vmbr12': '10.77.2.0/24'})
        # The next attempt finds the definition gone and forgets the bridge.
        for defined in (None, False):
            with patch.object(oci_remove, 'bridge_in_use', return_value=False), \
                    patch.object(oci_remove, 'foreign_bridge', return_value=False), \
                    patch.object(oci_remove, 'release_bridge', return_value=False), \
                    patch.object(extra, '_defined', return_value=defined), \
                    patch.object(extra, 'msg_ok'), patch.object(extra, 'msg_warn'):
                self.assertEqual(extra.release_unused(self.root), defined is False)
        self.assertEqual(extra.registry(self.root), {})

    def test_only_the_bridges_of_the_removed_application_are_reported(self):
        self.save({'vmbr11': '10.77.1.0/24', 'vmbr12': '10.77.2.0/24'})
        with patch.object(oci_remove, 'bridge_in_use', return_value=False), \
                patch.object(oci_remove, 'foreign_bridge', return_value=False), \
                patch.object(oci_remove, 'release_bridge', side_effect=lambda bridge: bridge == 'vmbr12'), \
                patch.object(extra, '_defined', return_value=True), \
                patch.object(extra, 'msg_ok') as ok, patch.object(extra, 'msg_warn') as warned:
            self.assertTrue(extra.release_unused(self.root, {120}, own={'vmbr0', 'vmbr12'}))
        warned.assert_not_called()
        self.assertEqual([call.args[0].split()[-1] for call in ok.call_args_list], ['vmbr12'])
        # The other one is kept for a later attempt, without a word.
        self.assertEqual(extra.registry(self.root), {'vmbr11': '10.77.1.0/24'})

    def test_the_sweep_of_the_menu_releases_them_too(self):
        with patch.object(instances, 'cluster_guests', return_value=set()), \
                patch.object(oci_remove.extra_network, 'release_unused') as release:
            oci_remove.sweep_orphans(self.root)
        release.assert_called_once_with(self.root, quiet=True)

    def test_the_removal_releases_them_with_the_removed_containers(self):
        source = (ROOT / 'remote' / 'oci_remove.py').read_text()
        self.assertIn('extra_network.release_unused(root, removed, own=own_bridges)', source)
        self.assertEqual(extra.bridges_of(config('net1: name=eth1,bridge=vmbr12,ip=10.77.2.2/24')), {'vmbr0', 'vmbr12'})
        self.assertEqual(extra.bridges_of(None), set())


class ApplyTests(HostFixture):
    """The operation on a container: stopped and started again only when
    asked, journaled so that Recover puts net1 back if it is cut short."""

    AFTER = config('net1: name=eth1,bridge=vmbr5,firewall=1,host-managed=1,ip=10.20.0.5/24,type=veth')

    def run_apply(self, request, before, after, running=True, restart=True, healthy=True, configs=None, writer=None):
        if configs is None:
            configs = [before, before, after] if restart and running else [before, after]
            if not healthy:
                configs += [after, before]
        reads = iter(configs)
        calls = []
        status = b'status: running' if running else b'status: stopped'

        def run(*args):
            calls.append(args)
            if args[:2] == ('pct', 'status'):
                return status
            return b''

        def health(*args, **kwargs):
            calls.append(('healthcheck',))
            if not healthy:
                raise ValueError('no answer')

        self.records, self.journals = [], []

        def write(path, value):
            (self.journals if Path(path).name == 'before.json' else self.records).append(json.loads(json.dumps(value)))
        patches = [patch.object(instances, 'locked', return_value=contextlib.nullcontext()),
                   patch.object(instances, 'read', side_effect=lambda root, vmid: record()),
                   patch.object(instances, 'await_watchdog_start'),
                   patch.object(instances, 'command', side_effect=lambda *a: next(reads)),
                   patch.object(instances, 'observe', return_value={'config_sha256': 'new'}),
                   patch.object(instances, 'write', side_effect=write),
                   patch.object(extra, 'allocation_lock', return_value=contextlib.nullcontext()),
                   patch.object(extra, 'release_unused', return_value=True),
                   patch.object(oci_operation_notice, 'operation', return_value=contextlib.nullcontext()),
                   patch.object(transaction, 'run', side_effect=run),
                   patch.object(transaction, 'open_log'),
                   patch.dict(transaction._run),
                   patch.object(transaction, 'stop', side_effect=lambda vmid: calls.append(('stop',))),
                   patch.object(transaction, 'learn_before_stop', return_value=({}, {'type': 'running'})),
                   patch.object(transaction, 'healthcheck', side_effect=health),
                   patch.object(transaction, 'refuse_high_availability'),
                   patch.object(native, 'restored_healthcheck'),
                   patch.object(native, 'set_config', side_effect=lambda *a: calls.append(('set',) + a[3:])),
                   patch('oci_carried_record.carry'),
                   patch.object(extra, 'msg_info'), patch.object(extra, 'msg_ok')]
        if writer is not None:
            patches.append(patch.object(extra, '_write', side_effect=writer))
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            self.warned = stack.enter_context(patch.object(extra, 'msg_warn'))
            result = extra.apply(self.root, 120, request, restart)
        return result, calls, self.records

    def test_a_running_container_is_restarted_only_when_asked(self):
        request = {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24',
                   'base_config_sha256': hashlib.sha256(config()).hexdigest()}
        _, calls, saved = self.run_apply(request, config(), self.AFTER)
        order = [c[0] if c[0] in ('stop', 'set', 'healthcheck') else ' '.join(c[:2]) for c in calls]
        self.assertLess(order.index('stop'), order.index('set'))
        self.assertLess(order.index('set'), order.index('pct start'))
        self.assertIn('healthcheck', order)
        self.assertEqual(saved[0]['status'], 'updating')
        self.assertEqual(saved[-1]['observed'], {'config_sha256': 'new'})
        self.assertEqual(saved[-1]['status'], 'installed')
        self.assertNotIn('pending_transaction', saved[-1])
        self.assertEqual([j['phase'] for j in self.journals], ['prepared', 'configured', 'committed'])
        self.assertEqual(self.journals[0]['kind'], 'native-modify')
        _, calls, _ = self.run_apply(request, config(), self.AFTER, restart=False)
        self.assertNotIn(('stop',), calls)
        self.assertFalse(any(c[:2] == ('pct', 'start') for c in calls))

    def test_the_journal_lets_recover_put_net1_back(self):
        self.run_apply({'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'}, config(), self.AFTER)
        journal = self.journals[0]
        self.assertEqual(journal['operation_plan']['values'], {'net1': extra._settings(self.AFTER)['net1']})
        self.assertEqual(journal['config'], config().decode())
        self.assertTrue(journal['was_running'])
        self.assertEqual(Path(self.records[0]['pending_transaction']).parent.parent.name, 'modifications')

    def test_an_operation_cut_short_is_recovered_by_modify_recovery(self):
        with patch.object(extra, '_roll_back'), self.assertRaises(ValueError):
            self.run_apply({'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'}, config(), self.AFTER,
                           healthy=False, configs=[config(), config(), self.AFTER])
        journal_state, pending = self.journals[-1], self.records[-1]
        self.assertEqual((journal_state['phase'], pending['status']), ('configured', 'updating'))
        path = Path(pending['pending_transaction'])
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(journal_state))
        with patch.object(instances, 'read', return_value=pending), \
                patch.object(instances, 'command', return_value=self.AFTER), \
                patch.object(instances, 'write') as write, \
                patch.object(transaction, 'run', return_value=b'status: stopped'), \
                patch.object(native, 'restore_settings', return_value=record()) as restore, \
                patch.object(native, 'restored_healthcheck') as started, \
                patch.object(native, 'msg_ok'):
            native.recover(self.root, path)
        args = restore.call_args.args
        self.assertEqual((args[2], args[3]), (config(), self.AFTER))
        self.assertEqual(set(args[4]['values']) | set(args[4]['delete']), {'net1'})
        started.assert_called_once()
        self.assertEqual(write.call_args_list[-1].args[1]['phase'], 'rolled-back')

    def test_the_previous_device_comes_back_when_the_application_does_not_answer(self):
        previous = 'name=lan2,bridge=vmbr0,hwaddr=BC:24:11:00:00:02,ip=dhcp,type=veth'
        before = config(f'net1: {previous}')
        after = config('net1: name=lan2,bridge=vmbr5,firewall=1,hwaddr=BC:24:11:00:00:02,host-managed=1,'
                       'ip=10.20.0.5/24,type=veth')
        writes = []

        def write(vmid, iid, cfg, value):
            writes.append(value)
            return after if len(writes) == 1 else before
        with self.assertRaises(ValueError):
            self.run_apply({'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'}, before, after,
                           healthy=False, configs=[before, before, after], writer=write)
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[-1], previous)
        texts = [call.args[0] for call in self.warned.call_args_list]
        self.assertFalse(any('could not be restored' in text for text in texts))
        self.assertEqual(self.journals[-1]['phase'], 'rolled-back')
        self.assertEqual(self.records[-1]['status'], 'installed')

    def test_a_write_proxmox_did_not_complete_is_put_back_before_the_start(self):
        writes = []

        def write(vmid, iid, cfg, value):
            writes.append((cfg, value))
            if len(writes) == 1:
                raise ValueError('Proxmox could not apply the container settings')
            return config()
        with self.assertRaises(ValueError):
            self.run_apply({'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'}, config(), self.AFTER,
                           configs=[config(), config(), self.AFTER], writer=write)
        self.assertEqual(writes[-1], (self.AFTER, None))
        self.assertEqual(self.journals[-1]['phase'], 'rolled-back')
        self.assertEqual(self.records[-1]['status'], 'installed')

    def test_a_rollback_refused_leaves_the_operation_to_recover(self):
        changed = self.AFTER.replace(b'hostname: app', b'hostname: other')
        with self.assertRaises(ValueError):
            self.run_apply({'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'}, config(), self.AFTER,
                           healthy=False, configs=[config(), config(), self.AFTER, changed])
        self.assertTrue(any('could not be restored' in call.args[0] for call in self.warned.call_args_list))
        self.assertNotEqual(self.journals[-1]['phase'], 'rolled-back')
        self.assertEqual(self.records[-1]['status'], 'updating')

    def test_a_new_private_network_takes_the_lock_of_the_stacks_before_the_registry(self):
        order = []

        @contextlib.contextmanager
        def lock(name):
            order.append(name)
            yield
        with patch.object(extra, 'allocation_lock', side_effect=lambda: lock('allocation')), \
                patch.object(instances, 'locked', side_effect=lambda *a, **k: lock('registry')), \
                patch.object(instances, 'read', side_effect=OSError('stop here')):
            with self.assertRaises(OSError):
                extra.apply(self.root, 120, {'action': 'set', 'create': True})
            with self.assertRaises(OSError):
                extra.apply(self.root, 120, {'action': 'set', 'bridge': 'vmbr5'})
        self.assertEqual(order, ['allocation', 'registry', 'registry'])

    def test_a_container_changed_since_modify_opened_is_not_touched(self):
        request = {'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24', 'base_config_sha256': 'other'}
        with self.assertRaisesRegex(ValueError, 'open Modify again'):
            self.run_apply(request, config(), config())

    def test_the_rollback_removes_the_device_it_added(self):
        writes = []
        with self.assertRaises(ValueError):
            self.run_apply({'action': 'set', 'bridge': 'vmbr5', 'ipv4': '10.20.0.5/24'}, config(), self.AFTER,
                           healthy=False, configs=[config(), config(), self.AFTER],
                           writer=lambda vmid, iid, cfg, value: writes.append(value) or self.AFTER)
        self.assertEqual(writes[0], extra.desired(self.root, 120, config(), {'action': 'set', 'bridge': 'vmbr5',
                                                                             'ipv4': '10.20.0.5/24'})[0])
        self.assertIsNone(writes[-1])


if __name__ == '__main__':
    unittest.main()
