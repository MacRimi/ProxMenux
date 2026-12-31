"""Removing an OCI application checks every container before touching any:
it follows a stack only to the main container that is really its own, never
destroys a container it cannot confirm, stops early on what Proxmox would
refuse, releases only the private network it created and lists the unused
disks that go with the containers."""
import contextlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote')]

import oci_instances as instances  # noqa: E402
import oci_remove  # noqa: E402
import oci_watchdog  # noqa: E402
import oci_work_backup as work_backup  # noqa: E402
from proxmenux_oci import management  # noqa: E402
import host_isolation  # noqa: E402

STACK = '11111111-1111-4111-8111-111111111111'
MEMBER = '22222222-2222-4222-8222-222222222222'
OTHER = '33333333-3333-4333-8333-333333333333'
OTHER_MEMBER = '44444444-4444-4444-8444-444444444444'
FOREIGN_BRIDGE = oci_remove.foreign_bridge
NETWORK = {'private_bridge': 'vmbr12', 'private_subnet': '10.77.2.0/24'}


def config(identity=None, hostname='app', extra=''):
    text = f'arch: amd64\nhostname: {hostname}\nrootfs: local-lvm:vm-1-disk-0,size=4G\n{extra}'
    if identity:
        text += f'description: proxmenux-instance={identity}\n'
    return text.encode()


class Fixture(unittest.TestCase):
    def setUp(self):
        host_isolation.isolate(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / 'instances'
        self.root.mkdir()
        self.contracts = self.base / 'priv'
        self.contracts.mkdir(mode=0o700)
        self.net = self.base / 'net'
        self.net.mkdir()
        self.live = {}
        self.vms = set()
        self.on_bridge = set()
        self.commands = []
        self.host_state = []
        self.released = []
        self.destroy_result = subprocess.CompletedProcess([], 0, '', '')
        # What `pvesh get /cluster/ha/resources` answers.
        self.ha = '[]'
        patches = [
            patch.object(oci_remove, 'STACK_CONTRACTS', self.contracts),
            patch.object(oci_remove, 'SYS_NET', self.net),
            patch.object(oci_remove, 'guest_config', side_effect=lambda vmid: self.live.get(vmid)),
            patch.object(oci_remove, 'guest_node', return_value=None),
            patch.object(oci_remove.instances, 'guest_exists',
                         side_effect=lambda vmid: vmid in self.live or vmid in self.vms),
            patch.object(oci_remove.subprocess, 'run', side_effect=self.pct),
            patch.object(oci_remove, 'bridge_in_use',
                         side_effect=lambda bridge, removed: bool(self.on_bridge - set(removed))),
            patch.object(oci_remove, 'foreign_bridge', return_value=False),
            patch.object(oci_remove, 'release_bridge', side_effect=lambda bridge: self.released.append(bridge) or True),
            patch.object(oci_remove, 'remove_host_state',
                         side_effect=lambda vmid, *a, **k: self.host_state.append(vmid)),
            patch.object(oci_remove, 'remove_owned_host_firewall', return_value=True),
            patch.object(oci_remove, 'release_shared_host_files'),
            patch.object(oci_remove.public_routes, 'remove'),
            patch.object(oci_remove.usb_passthrough, 'release'),
            patch.object(oci_remove.oci_console, 'remove_log'),
            patch.object(oci_remove.image_cache, 'keep_for_reinstall'),
            patch.object(oci_remove.image_cache, 'prune', return_value=[]),
            patch.object(oci_remove.compose_jobs, 'forget_completed'),
            patch.object(oci_remove.work_backup, 'forget', return_value=True),
        ]
        for name in ('msg_info', 'msg_ok', 'msg_warn'):
            patches.append(patch.object(oci_remove, name))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def pct(self, command, *args, **kwargs):
        command = list(command)
        self.commands.append(command)
        if command[:3] == ['pvesh', 'get', '/cluster/ha/resources']:
            if self.ha is None:
                raise subprocess.CalledProcessError(2, command)
            return subprocess.CompletedProcess(command, 0, self.ha.encode(), b'')
        if command[:2] == ['pct', 'destroy'] and self.destroy_result.returncode:
            raise subprocess.CalledProcessError(self.destroy_result.returncode, command,
                                                b'', self.destroy_result.stderr.encode())
        return subprocess.CompletedProcess(command, 0, '', '')

    def destroyed(self):
        return [int(command[2]) for command in self.commands if command[:2] == ['pct', 'destroy']]

    def record(self, vmid, identity, **extra):
        directory = self.root / str(vmid)
        directory.mkdir(exist_ok=True)
        value = {'schema_version': 1, 'vmid': vmid, 'installation_id': identity, 'status': 'installed',
                 'deployment': {}, **extra}
        (directory / 'oci-compose.json').write_text(json.dumps(value))
        return value

    def stack(self, primary=200, member=201, stack_id=STACK, member_id=MEMBER):
        self.record(member, member_id, stack_member={'stack_id': stack_id, 'primary_vmid': primary, 'name': 'db'},
                    deployment={'network': {'bridge': 'vmbr12', 'ipv4': '10.77.2.31/24'}, 'stack_managed': True})
        self.record(primary, stack_id, stack_member={'stack_id': stack_id, 'primary_vmid': primary, 'name': 'app'},
                    stack={'id': stack_id, 'deployment': {'network': dict(NETWORK)},
                           'members': [{'vmid': member, 'installation_id': member_id},
                                       {'vmid': primary, 'installation_id': stack_id}]})

    def exists(self, vmid):
        return (self.root / str(vmid) / 'oci-compose.json').exists()

    def retired(self, vmid, identity):
        return (self.root / str(vmid) / f'retired-{identity}.json').exists()


class UnpublishedStack(Fixture):
    def setUp(self):
        super().setUp()
        self.net_leg = 'net0: name=eth0,bridge=vmbr12,ip=10.77.2.31/24\n'
        self.live = {150: config(OTHER, extra=self.net_leg + 'mp0: /srv/test,mp=/data\n'),
                     151: config(MEMBER, extra=self.net_leg)}
        self.deployment = {'stack_managed': True, 'network': {'bridge': 'vmbr12', 'ipv4': '10.77.2.31/24'}}
        self.on_bridge = {150, 151}
        self.save()
        self.record(151, MEMBER, status='assembling', deployment=self.deployment,
                    observed={'config': self.live[151].decode()})
        self.ui = Mock(unattended=False)
        self.ui.choose.return_value = 'remove'
        self.ui.review.return_value = True
        for stub in (patch.object(instances, 'ROOT', self.root),
                     patch('oci_operation_notice.PROC', self.base / 'empty'),
                     patch.object(management, 'carry_records', return_value={150: 'current'}),
                     patch.object(management, '_selected_configuration', side_effect=self.live.get),
                     patch.object(work_backup, 'unreleased', return_value=[])):
            stub.start()
            self.addCleanup(stub.stop)

    def save(self, status='assembling', identity=OTHER, **extra):
        self.record(150, identity, status=status, deployment=self.deployment,
                    observed={'config': self.live[150].decode()}, **extra)

    def manage(self, action=None):
        with patch.object(management, '_run_lifecycle', return_value=True) as launch:
            result = management.manage_instance(ROOT, self.ui, {'vmid': 150}, action)
        if not result:
            launch.assert_not_called()
            return None
        args = launch.call_args.args[0]
        self.assertIn('--incomplete', args)
        return args[args.index('--incomplete') + 1]

    def test_menu_removes_only_the_selected_member_and_releases_the_last_bridge(self):
        token = self.manage()
        self.assertTrue(token)
        preview = self.ui.review.call_args
        self.assertFalse(preview.kwargs['default'])
        self.assertIn('CT 150', preview.args[0])
        self.assertIn('/srv/test', preview.args[0])
        self.assertNotIn('CT 151', preview.args[0])
        oci_remove.remove(self.root, 150, incomplete=token)
        self.assertEqual(self.destroyed(), [150])
        self.assertFalse(self.exists(150))
        self.assertTrue(self.exists(151))
        self.assertFalse(self.released)
        self.on_bridge.discard(150)
        last = oci_remove.incomplete_token(instances.read(self.root, 151), self.live[151])
        oci_remove.remove(self.root, 151, incomplete=last)
        self.assertEqual(self.released, ['vmbr12'])

    def test_decline_check_and_unattended_do_not_launch(self):
        self.ui.review.return_value = False
        self.assertIsNone(self.manage('remove'))
        self.ui.review.assert_called_once()
        self.assertIsNone(self.manage('check'))
        self.assertIsNone(self.manage('update'))
        self.ui.unattended = True
        self.assertIsNone(self.manage('remove'))
        self.ui.review.assert_called_once()

    def test_confirmed_menu_removal_passes_the_approval_through_the_locked_cli(self):
        token = self.manage('remove')
        with patch.object(oci_remove.os, 'geteuid', return_value=0), \
                patch.object(instances, 'private_directory'), \
                patch.object(sys, 'argv', ['oci_remove.py', '150', '--root', str(self.root),
                                           '--incomplete', token]):
            self.assertEqual(oci_remove.main(), 0)
        oci_remove.msg_info.assert_any_call('Removing the container...')
        self.assertEqual(oci_remove.msg_ok.call_args.args[0], 'The selected container was removed')
        self.assertEqual(self.destroyed(), [150])
        self.assertTrue(self.exists(151))

    def test_approval_expires_if_the_container_is_replaced_published_or_edited(self):
        token = self.manage('remove')
        self.assertTrue(token)
        for identity, status, extra in ((OTHER_MEMBER, 'assembling', ''), (OTHER, 'installed', ''),
                                        (OTHER, 'assembling', 'mp1: tank:disk,mp=/other\n')):
            with self.subTest(identity=identity, status=status, extra=extra):
                self.live[150] = config(identity, extra=self.net_leg + 'mp0: /srv/test,mp=/data\n' + extra)
                self.save(status, identity)
                with self.assertRaises(ValueError):
                    oci_remove.remove(self.root, 150, incomplete=token)
                self.assertFalse(self.destroyed())
                self.assertTrue(self.exists(150))

    def test_absent_or_foreign_mark_cannot_be_restored_or_overridden(self):
        token = self.manage('remove')
        self.assertTrue(token)
        with patch.object(instances, 'restore_mark') as restore:
            for value in (config(), config(OTHER_MEMBER), None):
                self.live[150] = value
                if value:
                    self.assertIsNone(self.manage('remove'))
                with self.assertRaises(ValueError):
                    oci_remove.remove(self.root, 150, {150: True}, incomplete=token)
                restore.assert_not_called()
        self.assertFalse(self.destroyed())
        self.assertTrue(self.exists(150))

    def test_publishing_primary_and_pending_work_protect_the_member(self):
        token = self.manage('remove')
        self.assertTrue(token)
        for key in ('pending_transaction', 'pending_stack_transaction'):
            self.save(**{key: 'active'})
            with self.assertRaises(ValueError):
                oci_remove.remove(self.root, 150, incomplete=token)
        self.save()
        with patch.object(instances, 'command', side_effect=lambda *args: self.live[int(args[-1])]):
            instances.save_assembly(self.root, 151, {}, {}, [{'vmid': 150}, {'vmid': 151}])
        self.assertEqual(instances.pending_assembly_members(self.root), {150, 151})
        self.assertIsNone(self.manage('remove'))
        with self.assertRaises(ValueError):
            oci_remove.remove(self.root, 150, incomplete=token)
        self.assertFalse(self.destroyed())
        self.assertTrue(self.exists(150))

    def test_a_reassigned_private_network_is_left_alone(self):
        self.on_bridge.clear()
        self.live[150] = config(OTHER, extra=self.net_leg.replace('vmbr12', 'vmbr9'))
        token = self.manage('remove')
        oci_remove.remove(self.root, 150, incomplete=token)
        self.assertEqual(self.destroyed(), [150])
        self.assertFalse(self.released)

    def test_first_start_failed_before_observation_releases_only_the_last_members_bridge(self):
        for vmid, marker, status in ((150, OTHER, 'failed'), (151, MEMBER, 'installing')):
            self.record(vmid, marker, status=status, deployment=self.deployment, observed=None)
        token = self.manage('remove')
        self.assertIn('vmbr12', self.ui.review.call_args.args[0])
        oci_remove.remove(self.root, 150, incomplete=token)
        self.assertFalse(self.released)
        self.on_bridge.discard(150)
        last = oci_remove.incomplete_token(instances.read(self.root, 151), self.live[151])
        oci_remove.remove(self.root, 151, incomplete=last)
        self.assertEqual(self.released, ['vmbr12'])

    def test_unobserved_member_needs_a_matching_private_allocation_and_live_attachment(self):
        record = self.record(150, OTHER, status='failed', deployment=self.deployment, observed=None)
        self.assertIsNone(oci_remove.private_network(record))
        for leg in ('', self.net_leg.replace('vmbr12', 'vmbr9'), self.net_leg.replace('31/', '32/'),
                    self.net_leg.replace('/24', '/16'), '[snapshot]\n' + self.net_leg,
                    self.net_leg + 'net1: name=eth1,bridge=vmbr13,ip=10.77.3.40/24\n'):
            with self.subTest(leg=leg):
                self.assertIsNone(oci_remove.private_network(record, config(OTHER, extra=leg)))
        for bridge, address in (('vmbr0', '10.77.2.31/24'), ('vmbr12', '192.168.2.31/24'),
                                ('vmbr12', '10.77.2.31/16'), ('vmbr11', '10.77.2.31/24')):
            self.deployment['network'] = {'bridge': bridge, 'ipv4': address}
            live = config(OTHER, extra=f'net0: name=eth0,bridge={bridge},ip={address}\n')
            self.assertIsNone(oci_remove.private_network(record, live))

    def test_a_conflicting_observation_never_falls_back_to_the_plan(self):
        self.on_bridge.clear()
        self.record(150, OTHER, status='failed', deployment=self.deployment,
                    observed={'config': self.net_leg.replace('vmbr12', 'vmbr13')})
        oci_remove.remove(self.root, 150, incomplete=self.manage('remove'))
        self.assertFalse(self.released)

    def test_dedicated_install_only_records_a_bridge_it_created_before_observation(self):
        import oci_native_stack
        network = dict(NETWORK, private_allocation='allocated', server_address='10.77.2.31/24',
                       machine_learning_address='10.77.2.32/24')
        members = [('server', 160, 'server', '/image'), ('machine-learning', 161, 'ml', '/image')]
        for created in (None, 'vmbr9', 'vmbr12'):
            root = self.base / f'native-{created}'
            with patch.object(oci_native_stack, 'command', return_value=b'[]'), \
                    patch.object(oci_native_stack, 'image_from_archive', return_value={}):
                oci_native_stack.begin(root, 160, {'id': 'immich'}, {'network': network}, members,
                                       ROOT / 'remote/install_immich_stack.sh', created_bridge=created)
            for vmid, end in ((160, '31'), (161, '32')):
                record = instances.read(root, vmid)
                leg = self.net_leg.replace('31/', end + '/').replace('net0:', 'net1:')
                live = config(record['installation_id'], extra='net0: name=eth0,bridge=vmbr0,ip=dhcp\n' + leg)
                expected = ('vmbr12', '10.77.2.0/24') if created == 'vmbr12' else None
                self.assertEqual(oci_remove.private_network(record, live), expected)

    def test_unobserved_network_rechecked_after_confirmation(self):
        self.on_bridge.clear()
        self.record(150, OTHER, status='failed', deployment={'stack_managed': True}, observed=None)
        token = self.manage('remove')
        self.assertNotIn('vmbr12', self.ui.review.call_args.args[0])
        self.record(150, OTHER, status='failed', deployment=self.deployment, observed=None)
        with self.assertRaises(ValueError):
            oci_remove.remove(self.root, 150, incomplete=token)
        self.assertFalse(self.destroyed())
        self.assertFalse(self.released)

    def test_broken_assembly_identifies_the_journal_without_disclosing_its_contents(self):
        token = self.manage('remove')
        journal = self.root / '151/stack-assembly.json'
        missing_member = json.dumps({'schema_version': 1, 'primary_vmid': 151, 'template': {}, 'deployment': {},
                                     'services': [{'vmid': 150}, {'vmid': 151}],
                                     'expected_installation_ids': {'151': MEMBER}})
        for content in ('{"secret":', '[]', '{"schema_version":1,"expected_installation_ids":{"secret":1}}',
                        missing_member):
            with self.subTest(content=content):
                journal.write_text(content)
                self.assertIsNone(self.manage('remove'))
                message = self.ui.message.call_args.args[0]
                self.assertIn(str(journal), message)
                self.assertNotIn('secret', message)
                with self.assertRaisesRegex(ValueError, r'151/stack-assembly\.json'):
                    oci_remove.remove(self.root, 150, incomplete=token)
                with self.assertRaisesRegex(ValueError, r'151/stack-assembly\.json'):
                    instances.resume_assembly(self.root, 151)
                self.assertFalse(self.destroyed())
                self.assertTrue(self.exists(150))
        journal.unlink()
        self.assertTrue(self.manage('remove'))

    def test_unsafe_assembly_points_to_the_link_and_keeps_the_container(self):
        journal = self.root / '151/stack-assembly.json'
        journal.symlink_to(self.base / 'missing')
        self.assertIsNone(self.manage('remove'))
        self.assertIn(str(journal), self.ui.message.call_args.args[0])
        self.assertTrue(self.exists(150))

    def test_manage_reports_a_blocked_sweep_once_without_retiring_absent_members(self):
        journal = self.root / '151/stack-assembly.json'
        journal.write_text('{"secret":')
        with patch.object(instances, 'cluster_guests', return_value={}), \
                patch.object(oci_remove, '_sweep_absent') as sweep:
            management._clean_orphans(ROOT, self.ui)
            sweep.assert_not_called()
        self.ui.message.assert_called_once()
        self.assertIn(str(journal), self.ui.message.call_args.args[0])
        self.assertNotIn('secret', self.ui.message.call_args.args[0])

    def test_invalid_registration_or_hook_is_a_refusal_not_a_crash(self):
        journal = self.root / '151/stack-assembly.json'
        hook = self.contracts / 'proxmenux-stack-151.json'
        for path, content in ((journal, []), (journal, {'schema_version': 1, 'expected_installation_ids': None}),
                              (hook, []), (hook, {'dependencies': 7})):
            with self.subTest(path=path, content=content):
                path.write_text(json.dumps(content))
                try:
                    self.assertIsNone(self.manage('remove'))
                    self.assertTrue(self.exists(150))
                finally:
                    path.unlink()
        self.ui.review.assert_not_called()

    def test_an_active_start_hook_requires_removing_its_main_container_first(self):
        token = self.manage('remove')
        hook = self.contracts / 'proxmenux-stack-151.json'
        config_with_hook = 'hookscript: local:snippets/proxmenux-stack-dependencies.sh\n'
        with patch.object(instances, 'guest_config', return_value=config_with_hook):
            hook.write_text(json.dumps({'dependencies': [{'vmid': 150, 'installation_id': OTHER}]}))
            self.assertIsNone(self.manage('remove'))
            with self.assertRaisesRegex(ValueError, '151'):
                oci_remove.remove(self.root, 150, incomplete=token)
            self.assertTrue(hook.exists())
            hook.write_text(json.dumps({'dependencies': [{'vmid': 150, 'installation_id': MEMBER}]}))
            self.assertTrue(self.manage('remove'))
        self.assertFalse(self.destroyed())

    def test_replacement_during_watchdog_wait_is_not_touched(self):
        token = self.manage('remove')
        with patch.object(instances, 'await_watchdog_start',
                          side_effect=lambda *a: self.live.update({150: config(OTHER_MEMBER)})):
            with self.assertRaises(ValueError):
                oci_remove.remove(self.root, 150, incomplete=token)
        self.assertFalse(self.destroyed())

    def test_legacy_coordinator_and_reused_pid(self):
        proc = self.base / 'proc'
        (proc / '700').mkdir(parents=True)
        command = proc / '700' / 'cmdline'
        with patch('oci_operation_notice.PROC', proc):
            command.write_bytes(b'python3\0/tmp/project/install_generic_stack.py\0plan.json\0')
            self.assertIsNone(self.manage('remove'))
            command.write_bytes(b'python3\0/tmp/project/other.py\0install_generic_stack.py\0')
            self.assertTrue(self.manage('remove'))

    def test_failed_destroy_is_retryable_and_the_same_approval_cannot_delete_a_replacement(self):
        token = self.manage('remove')
        self.destroy_result = subprocess.CompletedProcess([], 1, '', 'busy')
        with self.assertRaisesRegex(RuntimeError, 'busy'):
            oci_remove.remove(self.root, 150, incomplete=token)
        self.assertTrue(self.exists(150))
        self.assertFalse(self.released)
        self.destroy_result = subprocess.CompletedProcess([], 0, '', '')
        oci_remove.remove(self.root, 150, incomplete=self.manage('remove'))
        self.assertFalse(self.exists(150))
        self.live[150] = config(OTHER_MEMBER)
        self.save(identity=OTHER_MEMBER)
        with self.assertRaises(ValueError):
            oci_remove.remove(self.root, 150, incomplete=token)
        self.assertTrue(self.exists(150))

    def test_parent_still_working_between_children_and_failed_native_intent(self):
        with patch('oci_operation_notice.alive', side_effect=lambda owner: owner == {'pid': 7, 'start': 12}):
            self.deployment['stack_installer'] = {'pid': 7, 'start': 12}
            self.save()
            self.assertIsNone(self.manage('remove'))
            self.deployment['stack_installer']['start'] = 1
            self.save(status='failed', native_stack_intent={'members': [{'vmid': 151}]})
            token = self.manage('remove')
            self.assertTrue(token)
            oci_remove.remove(self.root, 150, incomplete=token)
            self.assertEqual(self.destroyed(), [150])
            self.assertTrue(self.exists(151))


class StackPrimaryIdentity(Fixture):
    """remove-r3-1: the main container is followed only when it is the stack the member names."""

    def test_a_member_follows_its_own_main_container(self):
        self.stack()
        self.assertEqual(oci_remove.members_of(self.root, 201)[2], [201, 200])

    def test_a_member_whose_main_container_record_is_gone_is_removed_alone(self):
        self.stack()
        (self.root / '200' / 'oci-compose.json').unlink()
        primary_id, primary, members = oci_remove.members_of(self.root, 201)
        self.assertEqual((primary_id, members), (201, [201]))
        self.assertTrue(oci_remove.leftover_member(primary))

    def test_another_stack_at_the_main_vmid_is_never_removed(self):
        self.stack()
        (self.root / '200' / 'oci-compose.json').unlink()
        # Another stack took VMID 200 and its member 202.
        self.stack(primary=200, member=202, stack_id=OTHER, member_id=OTHER_MEMBER)
        self.live = {201: config(MEMBER), 200: config(OTHER), 202: config(OTHER_MEMBER)}
        self.on_bridge = {200, 202}
        oci_remove.remove(self.root, 201)
        self.assertEqual(self.destroyed(), [201])
        self.assertTrue(self.exists(200) and self.exists(202))
        self.assertFalse(self.exists(201))
        # The network the other stack still uses stays.
        self.assertEqual(self.released, [])

    def test_the_last_leftover_member_releases_its_network_and_the_stale_contract(self):
        self.stack()
        (self.root / '200' / 'oci-compose.json').unlink()
        (self.net / 'vmbr12' / 'brif').mkdir(parents=True)
        contract = self.contracts / 'proxmenux-stack-200.json'
        contract.write_text(json.dumps({'schema': 1, 'dependencies': [
            {'vmid': 201, 'installation_id': MEMBER, 'label': 'db'}]}))
        self.live = {201: config(MEMBER)}
        oci_remove.remove(self.root, 201)
        self.assertEqual(self.released, ['vmbr12'])
        self.assertFalse(contract.exists())

    def test_a_leftover_member_of_a_dedicated_stack_releases_the_network_its_configuration_names(self):
        # The members of a dedicated stack record their legs only in their configuration.
        legs = ('net0: name=eth0,bridge=vmbr0,firewall=1,host-managed=1,ip=192.168.0.40/24,type=veth\n'
                'net1: name=eth1,bridge=vmbr12,firewall=1,host-managed=1,ip=10.77.2.31/24,type=veth\n')
        self.stack()
        self.record(201, MEMBER, stack_member={'stack_id': STACK, 'primary_vmid': 200, 'name': 'db'},
                    deployment={'deployment_kind': 'dedicated-stack-member', 'stack_managed': True,
                                'native_config': config(MEMBER, extra=legs).decode()},
                    observed={'config': config(MEMBER, extra=legs).decode()})
        (self.root / '200' / 'oci-compose.json').unlink()
        record = instances.read(self.root, 201)
        self.assertEqual(oci_remove.private_network(record), ('vmbr12', '10.77.2.0/24'))
        lan_only = dict(record, observed={'config': config(MEMBER, extra=legs.splitlines()[0] + '\n').decode()},
                        deployment={'stack_managed': True})
        self.assertIsNone(oci_remove.private_network(lan_only))
        (self.net / 'vmbr12' / 'brif').mkdir(parents=True)
        self.live = {201: config(MEMBER, extra=legs)}
        oci_remove.remove(self.root, 201)
        self.assertEqual(self.destroyed(), [201])
        self.assertEqual(self.released, ['vmbr12'])

    def test_a_contract_of_a_main_container_that_exists_is_kept(self):
        self.stack()
        (self.root / '200' / 'oci-compose.json').unlink()
        contract = self.contracts / 'proxmenux-stack-200.json'
        contract.write_text(json.dumps({'schema': 1, 'dependencies': [{'vmid': 201, 'installation_id': MEMBER}]}))
        self.live = {201: config(MEMBER), 200: config(None, hostname='someone-else')}
        oci_remove.remove(self.root, 201)
        self.assertTrue(contract.exists())

    def test_a_member_vmid_another_installation_holds_is_not_part_of_the_stack(self):
        self.stack()
        # The record at 201 is another installation now.
        self.record(201, OTHER_MEMBER)
        self.live = {200: config(STACK), 201: config(OTHER_MEMBER)}
        oci_remove.remove(self.root, 200)
        self.assertEqual(self.destroyed(), [200])
        self.assertEqual(json.loads((self.root / '201' / 'oci-compose.json').read_text())['installation_id'],
                         OTHER_MEMBER)
        self.assertNotIn(201, self.host_state)

    def test_work_backup_and_watchdog_take_a_leftover_member_alone(self):
        self.stack()
        self.record(200, OTHER)
        self.assertEqual(work_backup.application(self.root, 201), (201, [201]))
        self.assertEqual(oci_watchdog.application(self.root, 201), [201])
        self.stack()
        self.assertEqual(work_backup.application(self.root, 201), (200, [201, 200]))

    def test_the_menu_offers_only_the_removal_of_a_leftover_member(self):
        self.stack()
        (self.root / '200' / 'oci-compose.json').unlink()
        ui = Mock()
        ui.unattended = False
        with patch.object(instances, 'ROOT', self.root), \
                patch.object(management, '_remove', return_value=True) as remove:
            self.assertTrue(management._manage_stack(ROOT, ui, {'vmid': 201}))
            remove.assert_called_once_with(ROOT, ui, 201)
            ui.choose.assert_not_called()
            remove.reset_mock()
            self.assertFalse(management._manage_stack(ROOT, ui, {'vmid': 201}, action='update'))
            remove.assert_not_called()


class MembersCheckedFirst(Fixture):
    """remove-r2-5: nothing is destroyed while one container cannot be confirmed."""

    def test_an_unconfirmed_main_container_stops_the_whole_removal(self):
        self.stack()
        # Notes replaced and hostname changed: no record of what it was, no mark.
        self.live = {201: config(MEMBER), 200: config(None, hostname='renamed')}
        with self.assertRaisesRegex(ValueError, 'CT 200'):
            oci_remove.remove(self.root, 201)
        self.assertEqual(self.destroyed(), [])
        self.assertTrue(self.exists(200) and self.exists(201))

    def test_a_container_that_is_another_one_now_keeps_the_network_and_its_record_is_retired(self):
        self.stack()
        self.live = {201: config(MEMBER), 200: config(OTHER)}
        self.on_bridge = {200}
        contract = self.contracts / 'proxmenux-stack-200.json'
        contract.write_text('{}')
        self.assertTrue(oci_remove.remove(self.root, 201))
        self.assertEqual(self.destroyed(), [201])
        self.assertEqual(self.released, [])
        self.assertTrue(contract.exists())
        self.assertTrue(self.retired(200, STACK))
        self.assertNotIn(200, self.host_state)

    def test_the_contract_of_the_stack_goes_unless_the_guest_there_starts_through_the_stack_hook(self):
        hook = 'hookscript: local:snippets/proxmenux-stack-dependencies.sh\n'
        own = {'vmid': 201, 'installation_id': MEMBER, 'label': 'db'}
        theirs = {'vmid': 205, 'installation_id': OTHER_MEMBER, 'label': 'cache'}
        for extra, kept in (('', None), (hook, [theirs])):
            with self.subTest(kept=kept):
                self.commands.clear()
                self.stack()
                self.live = {201: config(MEMBER), 200: config(OTHER, extra=extra)}
                contract = self.contracts / 'proxmenux-stack-200.json'
                contract.write_text(json.dumps({'schema': 1, 'dependencies': [own, theirs]}))
                contract.chmod(0o600)
                self.assertTrue(oci_remove.remove(self.root, 201))
                self.assertEqual(self.destroyed(), [201])
                # A guest that starts through the hook keeps the rest, so it still starts.
                self.assertEqual(json.loads(contract.read_text())['dependencies'] if contract.exists() else None, kept)
                contract.unlink(missing_ok=True)


class ProxmoxRefusalsUpFront(Fixture):
    """remove-r1-6: protection and locks are named before anything is removed."""

    def test_a_protected_or_locked_member_stops_the_removal_before_any_destroy(self):
        for extra, expected in (('protection: 1\n', 'protected.*CT 201'), ('lock: backup\n', r'CT 201 \(lock: backup\)')):
            with self.subTest(extra=extra):
                self.commands.clear()
                self.stack()
                self.live = {201: config(MEMBER, extra=extra), 200: config(STACK)}
                with self.assertRaisesRegex(ValueError, expected):
                    oci_remove.remove(self.root, 200)
                self.assertEqual(self.commands, [])

    def test_a_lock_in_a_snapshot_section_is_not_the_container_lock(self):
        self.record(150, OTHER)
        self.live = {150: config(OTHER, extra='') + b'[snap]\nlock: backup\n'}
        oci_remove.remove(self.root, 150)
        self.assertEqual(self.destroyed(), [150])

    def test_the_stop_never_skips_the_lock_and_a_failed_destroy_says_why(self):
        self.record(150, OTHER)
        self.live = {150: config(OTHER)}
        self.destroy_result = subprocess.CompletedProcess([], 255, '', "can't remove CT 150 - storage is busy\n")
        with self.assertRaisesRegex(RuntimeError, 'CT 150: can.t remove CT 150 - storage is busy'):
            oci_remove.remove(self.root, 150)
        self.assertNotIn('--skiplock', [arg for command in self.commands for arg in command])
        self.assertTrue(self.exists(150))


class HighAvailabilityUpFront(Fixture):
    """remove-r3-4: Proxmox stops a container HA manages only through the HA
    manager, later, so its destroy would fail halfway through a stack."""

    def test_a_member_ha_manages_stops_the_removal_before_any_container_is_touched(self):
        self.stack()
        self.live = {201: config(MEMBER), 200: config(STACK)}
        self.ha = json.dumps([{'sid': 'ct:201', 'state': 'started', 'type': 'ct'}])
        with self.assertRaisesRegex(ValueError, r'ha-manager remove ct:201\)'):
            oci_remove.remove(self.root, 200)
        self.assertEqual([c for c in self.commands if c[0] == 'pct'], [])
        self.assertTrue(self.exists(200) and self.exists(201))

    def test_ha_resources_that_cannot_be_read_stop_the_removal(self):
        self.record(150, OTHER)
        self.live = {150: config(OTHER)}
        for answer in (None, '{}', 'not json'):
            with self.subTest(answer=answer):
                self.ha = answer
                with self.assertRaisesRegex(ValueError, 'high availability resources'):
                    oci_remove.remove(self.root, 150)
                self.assertEqual(self.destroyed(), [])

    def test_ha_on_other_guests_or_a_host_without_pvesh_does_not_block(self):
        self.record(150, OTHER)
        self.live = {150: config(OTHER)}
        self.ha = json.dumps([{'sid': 'ct:151'}, {'sid': 'vm:150'}])
        oci_remove.remove(self.root, 150)
        self.assertEqual(self.destroyed(), [150])
        with patch.object(oci_remove.instances, 'command', side_effect=FileNotFoundError('pvesh')):
            self.assertEqual(oci_remove._high_availability(), set())

    def test_a_container_that_is_not_destroyed_is_not_asked_about(self):
        self.stack()
        # The member VMID holds another installation now: it is not destroyed.
        self.live = {201: config(OTHER_MEMBER), 200: config(STACK)}
        self.ha = json.dumps([{'sid': 'ct:201'}])
        oci_remove.remove(self.root, 200)
        self.assertEqual(self.destroyed(), [200])


class VanishedMembers(Fixture):
    """remove-r1-5: a member deleted in Proxmox, whose record is gone, does not block the removal."""

    def test_a_member_without_record_and_without_guest_is_cleaned_and_the_rest_removed(self):
        self.stack()
        (self.root / '201' / 'oci-compose.json').rename(self.root / '201' / f'retired-{MEMBER}.json')
        self.live = {200: config(STACK)}
        self.assertTrue(oci_remove.remove(self.root, 200))
        self.assertEqual(self.destroyed(), [200])
        self.assertIn(201, self.host_state)
        self.assertEqual(self.released, ['vmbr12'])
        self.assertTrue((self.root / '201' / f'retired-{MEMBER}.json').exists())

    def test_a_member_without_record_whose_vmid_a_guest_of_another_node_holds_is_not_part_of_the_stack(self):
        self.stack()
        (self.root / '201' / 'oci-compose.json').rename(self.root / '201' / f'retired-{MEMBER}.json')
        self.live = {200: config(STACK)}
        self.vms.add(201)
        with patch.object(oci_remove, 'guest_node', side_effect=lambda vmid: 'node2' if vmid == 201 else None):
            self.assertTrue(oci_remove.remove(self.root, 200))
        self.assertEqual(self.destroyed(), [200])
        self.assertNotIn(201, self.host_state)

    def test_a_member_whose_container_carries_its_identity_without_a_usable_record_stops_the_removal(self):
        for damage in ('missing', 'unreadable'):
            with self.subTest(damage=damage):
                self.commands.clear()
                self.stack()
                path = self.root / '201' / 'oci-compose.json'
                path.unlink() if damage == 'missing' else path.write_text('{')
                self.live = {200: config(STACK), 201: config(MEMBER)}
                with self.assertRaisesRegex(ValueError, 'saved record is missing or unreadable.*CT 201'):
                    oci_remove.remove(self.root, 200)
                self.assertEqual(self.destroyed(), [])
                self.assertTrue(self.exists(200))

    def test_a_member_without_record_whose_vmid_a_guest_holds_is_not_touched(self):
        self.stack()
        (self.root / '201' / 'oci-compose.json').unlink()
        self.live = {200: config(STACK), 201: config(None, hostname='new')}
        self.on_bridge = {201}
        oci_remove.remove(self.root, 200)
        self.assertEqual(self.destroyed(), [200])
        self.assertNotIn(201, self.host_state)
        self.assertEqual(self.released, [])


class OwnedNetworkOnly(Fixture):
    """remove-r1-3: only the network the installation created, and never one that is more than that."""

    def test_an_ordinary_application_on_a_lan_in_the_private_range_keeps_its_bridge(self):
        self.record(150, OTHER, deployment={'network': {'bridge': 'vmbr0', 'ipv4': '10.77.0.40/16'}})
        self.live = {150: config(OTHER)}
        oci_remove.remove(self.root, 150)
        self.assertEqual(self.released, [])

    def test_a_bridge_that_is_more_than_the_private_network_is_kept(self):
        self.stack()
        self.live = {201: config(MEMBER), 200: config(STACK)}
        with patch.object(oci_remove, 'foreign_bridge', return_value=True):
            self.assertFalse(oci_remove.remove(self.root, 200))
        self.assertEqual(self.released, [])

    def test_physical_port_default_route_or_foreign_address(self):
        link = self.net / 'vmbr12'
        (link / 'brif').mkdir(parents=True)

        def answer(config, addresses, routes, ports=()):
            for port in (link / 'brif').iterdir():
                port.unlink()
            for port in ports:
                (link / 'brif' / port).write_text('')

            def run(command, *args, **kwargs):
                if command[:2] == ['pvesh', 'get']:
                    return subprocess.CompletedProcess(command, 0, json.dumps(config), '')
                if command[:2] == ['ip', '-j']:
                    return subprocess.CompletedProcess(command, 0, json.dumps([{'addr_info': addresses}]), '')
                return subprocess.CompletedProcess(command, 0, routes, '')
            with patch.object(oci_remove.subprocess, 'run', side_effect=run), \
                    patch.object(oci_remove, 'this_node', return_value='pve'):
                return FOREIGN_BRIDGE('vmbr12', '10.77.2.0/24')

        own = [{'family': 'inet', 'local': '10.77.2.1', 'prefixlen': 24},
               {'family': 'inet6', 'local': 'fe80::1', 'prefixlen': 64, 'scope': 'link'}]
        clean = {'type': 'bridge', 'cidr': '10.77.2.1/24', 'bridge_ports': ''}
        self.assertFalse(answer(clean, own, 'default via 192.168.0.1 dev vmbr0\n', ports=['veth201i0']))
        self.assertTrue(answer(dict(clean, bridge_ports='eno1'), own, ''))
        self.assertTrue(answer(clean, own, '', ports=['eno1']))
        self.assertTrue(answer(clean, own, 'default via 10.77.2.254 dev vmbr12 proto static\n'))
        self.assertTrue(answer(clean, own + [{'family': 'inet', 'local': '192.168.5.2', 'prefixlen': 24}], ''))
        self.assertTrue(answer(dict(clean, cidr='10.77.0.5/16'), own, ''))


class UnusedDisksListed(Fixture):
    """remove-r1-7: the unused disks pct destroys with the container are shown before confirming."""

    def test_the_summary_lists_unused_disks(self):
        self.record(150, OTHER, template={'catalog_ui': {'title': 'Example'}})
        live = config(OTHER, extra='unused0: local-lvm:vm-150-disk-1\n')
        with patch.object(instances, 'ROOT', self.root), \
                patch.object(management, '_selected_configuration', return_value=live):
            text = management._removal_summary(ROOT, 150)
        self.assertIn('backups do not include them', text)
        self.assertIn('CT 150: local-lvm:vm-150-disk-1', text)

    def test_the_summary_says_why_a_removal_would_stop(self):
        self.record(150, OTHER)
        with patch.object(instances, 'ROOT', self.root), \
                patch.object(management, '_selected_configuration', return_value=config(OTHER, extra='lock: backup\n')):
            with self.assertRaisesRegex(ValueError, 'lock: backup'):
                management._removal_summary(ROOT, 150)


class StackNamedInSummary(Fixture):
    """The removal names the application, not the service of its main container."""

    def test_the_stack_title_names_the_application(self):
        self.stack()
        primary = json.loads((self.root / '200' / 'oci-compose.json').read_text())
        primary['template'] = {'catalog_ui': {'title': 'web'}}
        primary['stack']['template'] = {'catalog_ui': {'title': 'openGym'}}
        (self.root / '200' / 'oci-compose.json').write_text(json.dumps(primary))
        live = {200: config(STACK), 201: config(MEMBER, hostname='db')}
        with patch.object(instances, 'ROOT', self.root), \
                patch.object(management, '_selected_configuration', side_effect=lambda vmid: live[vmid]), \
                patch('proxmenux_oci.i18n.language', return_value='en'):
            self.assertIn('openGym runs in 2 containers.', management._removal_summary(ROOT, 200))
            self.assertIn('CT 201 is one of the 2 containers of openGym.', management._removal_summary(ROOT, 201))


HOOK_LINE = 'hookscript: local:snippets/proxmenux-stack-dependencies.sh\n'


def guest(vmid, identity=None, hostname='app', notes=None, mac=None, extra=''):
    """A container of a stack as Proxmox lists it: its disks, mount point and network device."""
    text = (f'arch: amd64\nhostname: {hostname}\nostype: debian\nrootfs: local-lvm:vm-{vmid}-disk-0,size=4G\n'
            f'mp0: local-lvm:vm-{vmid}-disk-1,mp=/data,size=8G\n'
            f'net0: name=eth0,bridge=vmbr12,hwaddr={mac or f"BC:24:11:00:02:{vmid % 100:02d}"},ip=10.77.2.{vmid % 100}/24,type=veth\n'
            f'{extra}')
    if identity or notes:
        text += f"description: {notes or ''}{'%0A' if notes and identity else ''}"
        text += f'proxmenux-instance={identity}\n' if identity else '\n'
    return text.encode()


class OwnershipByConfiguration(Fixture):
    """A container whose Notes lost the mark is the installation's when its
    disks, mount points, network and image are those its record saw: its
    Notes and hostname are the user's. When they changed, only a person can
    say whether it still is; nobody answering destroys nothing."""

    def setUp(self):
        super().setUp()
        self.stack()
        for vmid, identity in ((201, MEMBER), (200, STACK)):
            path = self.root / str(vmid) / 'oci-compose.json'
            record = json.loads(path.read_text())
            record['observed'] = {'config': guest(vmid, identity, hostname=f'app-{vmid}').decode()}
            path.write_text(json.dumps(record))
        self.contract = self.contracts / 'proxmenux-stack-200.json'
        self.contract.write_text(json.dumps({'schema': 1, 'dependencies': [
            {'vmid': 201, 'installation_id': MEMBER, 'label': 'db'}]}))
        self.contract.chmod(0o600)
        self.warnings = []
        warn = patch.object(oci_remove, 'msg_warn', side_effect=self.warnings.append)
        warn.start()
        self.addCleanup(warn.stop)

    def marks(self):
        """The Notes each container was given back, in order."""
        return [(int(command[2]), command[4]) for command in self.commands if command[:2] == ['pct', 'set']]

    def changed_member(self):
        # Notes replaced, renamed, and its network device recreated in Proxmox.
        return guest(201, notes='my database', hostname='renamed', mac='BC:24:11:99:99:99')

    def test_the_identifying_configuration_ignores_notes_and_hostname(self):
        record = {'installation_id': MEMBER, 'observed': {'config': guest(201, MEMBER).decode()}}
        self.assertTrue(instances.lost_mark(record, guest(201, notes='edited', hostname='renamed')))
        self.assertFalse(instances.other_guest(record, guest(201, notes='edited', hostname='renamed')))
        for changed in (guest(201, mac='BC:24:11:99:99:99'), guest(202),
                        guest(201).replace(b'mp=/data', b'mp=/srv'),
                        guest(201).replace(b'arch: amd64', b'arch: arm64'),
                        guest(201, extra='unused0: local-lvm:vm-201-disk-2\n')):
            with self.subTest(changed=changed):
                self.assertFalse(instances.lost_mark(record, changed))
                self.assertTrue(instances.other_guest(record, changed))
        # A size or an address changed in Proxmox is not another container.
        resized = guest(201).replace(b'size=8G', b'size=16G').replace(b'ip=10.77.2.1/24', b'ip=10.77.2.9/24')
        self.assertTrue(instances.lost_mark(record, resized))

    def test_a_member_that_kept_its_configuration_is_removed_with_its_mark_restored(self):
        self.live = {200: guest(200, STACK), 201: guest(201, notes='my database', hostname='renamed')}
        self.assertFalse(oci_remove.remove(self.root, 200))
        self.assertEqual(self.destroyed(), [201, 200])
        self.assertEqual(self.marks(), [(201, f'my database\n<!-- proxmenux-instance={MEMBER} -->')])
        # The mark is back before anything is destroyed.
        self.assertLess(self.commands.index(['pct', 'set', '201', '--description', self.marks()[0][1]]),
                        self.commands.index(['pct', 'destroy', '201', '--purge', '1', '--destroy-unreferenced-disks', '1']))
        self.assertEqual(self.released, ['vmbr12'])
        self.assertFalse(self.contract.exists())

    def test_a_changed_member_is_not_removed_without_an_answer(self):
        self.live = {200: guest(200, STACK), 201: self.changed_member()}
        with self.assertRaises(oci_remove.Unconfirmed) as caught:
            oci_remove.remove(self.root, 200)
        self.assertEqual(caught.exception.members, [(201, 'db container')])
        self.assertIn('CT 201 lacks the ProxMenux mark', str(caught.exception))
        self.assertIn('Nothing was removed', str(caught.exception))
        self.assertEqual(self.commands, [])
        self.assertTrue(self.exists(200) and self.exists(201) and self.contract.exists())

    def test_a_changed_member_confirmed_as_its_own_is_removed_with_its_mark_restored(self):
        self.live = {200: guest(200, STACK), 201: self.changed_member()}
        self.assertFalse(oci_remove.remove(self.root, 200, {201: True}))
        self.assertEqual(self.destroyed(), [201, 200])
        self.assertEqual(self.marks(), [(201, f'my database\n<!-- proxmenux-instance={MEMBER} -->')])
        self.assertFalse(self.exists(201) or self.exists(200))

    def test_a_changed_member_the_user_keeps_stays_as_it_is_and_the_rest_is_removed(self):
        self.live = {200: guest(200, STACK), 201: self.changed_member()}
        self.on_bridge = {201}
        self.assertTrue(oci_remove.remove(self.root, 200, {201: False}))
        self.assertEqual(self.destroyed(), [200])
        self.assertEqual(self.marks(), [])
        self.assertTrue(any('Kept as you chose' in text and 'CT 201' in text for text in self.warnings))
        self.assertTrue(self.retired(201, MEMBER))
        self.assertNotIn(201, self.host_state)
        # The private network it is on stays.
        self.assertEqual(self.released, [])

    def test_a_main_container_that_kept_its_configuration_is_removed_from_a_member(self):
        self.live = {200: guest(200, notes='renamed app', hostname='renamed', extra=HOOK_LINE), 201: guest(201, MEMBER)}
        self.assertFalse(oci_remove.remove(self.root, 201))
        self.assertEqual(self.destroyed(), [201, 200])
        self.assertEqual(self.marks(), [(200, f'renamed app\n<!-- proxmenux-instance={STACK} -->')])
        self.assertFalse(self.contract.exists())

    def test_a_changed_main_container_follows_the_answer_and_its_contract_stays_coherent(self):
        changed = guest(200, notes='mine', hostname='renamed', mac='BC:24:11:99:99:99', extra=HOOK_LINE)
        self.live = {200: changed, 201: guest(201, MEMBER)}
        with self.assertRaises(oci_remove.Unconfirmed) as caught:
            oci_remove.remove(self.root, 201)
        self.assertEqual(caught.exception.members, [(200, 'main container')])
        self.assertEqual(self.commands, [])
        # Yes: the whole application goes, its contract with it.
        self.assertFalse(oci_remove.remove(self.root, 201, {200: True}))
        self.assertEqual(self.destroyed(), [201, 200])
        self.assertFalse(self.contract.exists())

    def test_a_changed_main_container_the_user_keeps_still_starts(self):
        self.live = {200: guest(200, notes='mine', hostname='renamed', mac='BC:24:11:99:99:99', extra=HOOK_LINE),
                     201: guest(201, MEMBER)}
        self.on_bridge = {200}
        self.assertTrue(oci_remove.remove(self.root, 201, {200: False}))
        self.assertEqual(self.destroyed(), [201])
        self.assertTrue(self.retired(200, STACK))
        self.assertEqual(self.released, [])
        # Its start hook no longer waits for the container that was removed.
        self.assertEqual(json.loads(self.contract.read_text())['dependencies'], [])
        # Once that container is deleted in Proxmox, nothing owns the contract
        # and the sweep releases it; one that still names a dependency stays.
        other = self.contracts / 'proxmenux-stack-300.json'
        other.write_text(json.dumps({'schema': 1, 'dependencies': [{'vmid': 301, 'label': 'db'}]}))
        del self.live[200]
        with patch.object(oci_remove.instances, 'cluster_guests', return_value={}):
            self.assertIn(200, oci_remove.sweep_orphans(self.root))
        self.assertFalse(self.contract.exists())
        self.assertTrue(other.exists())

    def test_a_mark_that_cannot_be_restored_does_not_stop_the_removal(self):
        self.live = {200: guest(200, STACK), 201: guest(201, notes='my database', hostname='renamed')}
        failing = self.pct

        def pct(command, *args, **kwargs):
            if list(command)[:2] == ['pct', 'set']:
                raise subprocess.CalledProcessError(255, list(command))
            return failing(command, *args, **kwargs)
        with patch.object(oci_remove.subprocess, 'run', side_effect=pct):
            self.assertFalse(oci_remove.remove(self.root, 200))
        self.assertEqual(self.destroyed(), [201, 200])
        self.assertIn('Could not restore the ProxMenux mark in the Notes of the container: CT 201', self.warnings)
        self.assertFalse(any('my database' in text for text in self.warnings))

    def test_a_run_nobody_answers_destroys_nothing_and_says_which_container(self):
        self.live = {200: guest(200, STACK), 201: self.changed_member()}
        errors = []
        unlocked = patch.object(oci_remove.instances, 'locked', side_effect=lambda root, timeout=0: contextlib.nullcontext())
        root = patch.object(oci_remove.os, 'geteuid', return_value=0)
        with unlocked, root, patch.object(sys, 'argv', ['oci_remove.py', '200', '--root', str(self.root)]), \
                patch.object(oci_remove, 'msg_error', side_effect=errors.append):
            self.assertEqual(oci_remove.main(), 1)
        self.assertEqual(self.commands, [])
        self.assertRegex(errors[0], r'CT 201 lacks the ProxMenux mark.*\n.*Nothing was removed')
        with unlocked, root, patch.object(sys, 'argv', ['oci_remove.py', '200', '--root', str(self.root), '--kept', '201']):
            self.assertEqual(oci_remove.main(), 0)
        self.assertEqual(self.destroyed(), [200])

    def menu(self, choices, unattended=False):
        """The removal from the menu, answering the questions with `choices`."""
        ui = Mock()
        ui.unattended = unattended
        ui.choose.side_effect = list(choices)
        ui.review.return_value = True
        with patch.object(instances, 'ROOT', self.root), \
                patch.object(management, '_selected_configuration', side_effect=lambda vmid: self.live[vmid]), \
                patch.object(management, '_run_lifecycle', return_value=True) as run:
            result = management._remove(ROOT, ui, 200)
        return result, ui, run

    def test_the_menu_asks_about_a_changed_member_and_passes_the_answer(self):
        self.live = {200: guest(200, STACK), 201: self.changed_member()}
        for choice, argument in (('yes', '--confirmed'), ('no', '--kept')):
            with self.subTest(choice=choice):
                result, ui, run = self.menu([choice])
                self.assertTrue(result)
                question = ui.choose.call_args.args[0]
                self.assertIn('CT 201 lacks the ProxMenux mark', question)
                self.assertIn('Is it still the db container of this application?', question)
                self.assertEqual(run.call_args.args[0][-3:], ['200', argument, '201'])
                summary = ui.review.call_args.args[0]
                self.assertEqual('Kept as you chose' in summary, choice == 'no')
                # The review says what really goes.
                self.assertEqual('All of them are targeted for removal' in summary, choice == 'yes')
                self.assertEqual('runs in 2 containers; 1 of them are targeted for removal' in summary,
                                 choice == 'no')

    def pick(self, vmid, choices):
        """The user picks CT `vmid` in the menu and answers with `choices`."""
        ui = Mock()
        ui.unattended = False
        ui.choose.side_effect = list(choices)
        ui.review.return_value = True
        record = json.loads((self.root / str(vmid) / 'oci-compose.json').read_text())
        row = management.public_row(record, {'reason': 'not-yet-checked'})
        with patch.object(instances, 'ROOT', self.root), \
                patch.object(instances, 'locked', side_effect=lambda root, timeout=0: contextlib.nullcontext()), \
                patch.object(management, 'carry_records', side_effect=lambda *_, vmids=None, **__: dict.fromkeys(vmids or (), 'current')), \
                patch.object(management, '_selected_configuration', side_effect=lambda vmid: self.live[vmid]), \
                patch.object(management, '_run_lifecycle', return_value=True) as run:
            result = management.manage_instance(ROOT, ui, row)
        return result, ui, run

    def test_picking_the_changed_main_container_itself_asks_about_it(self):
        self.live = {200: guest(200, notes='mine', hostname='renamed', mac='BC:24:11:99:99:99', extra=HOOK_LINE),
                     201: guest(201, MEMBER)}
        result, ui, run = self.pick(200, ['remove', 'no'])
        self.assertTrue(result)
        offer, options = ui.choose.call_args_list[0].args[:2]
        self.assertIn('CT 200 lacks the ProxMenux mark in its Notes', offer)
        # It may not be the application: adding the mark by hand is not suggested.
        self.assertNotIn('proxmenux-instance=', offer)
        # A container of a stack is never forgotten alone.
        self.assertEqual([tag for tag, _ in options], ['remove'])
        question, answers, default = ui.choose.call_args_list[1].args[:3]
        self.assertIn('Is it still the main container of this application?', question)
        # Not destroying it is the default.
        self.assertEqual(default, 'no')
        self.assertIn('remove the rest of the application without it', dict(answers)['no'])
        self.assertEqual(run.call_args.args[0][-3:], ['200', '--kept', '200'])
        summary = ui.review.call_args.args[0]
        self.assertIn('runs in 2 containers; 1 of them are targeted for removal', summary)
        self.assertIn('Kept as you chose', summary)
        self.assertNotIn('All of them', summary)
        self.assertEqual(self.commands, [])

    def test_picking_the_changed_member_itself_asks_about_it(self):
        self.live = {200: guest(200, STACK), 201: self.changed_member()}
        result, ui, run = self.pick(201, ['remove', 'yes'])
        self.assertTrue(result)
        self.assertIn('Is it still the db container of this application?', ui.choose.call_args_list[1].args[0])
        self.assertEqual(run.call_args.args[0][-3:], ['200', '--confirmed', '201'])
        self.assertIn('All of them are targeted for removal', ui.review.call_args.args[0])

    def test_picking_a_member_that_only_lost_its_mark_removes_the_application(self):
        self.live = {200: guest(200, STACK), 201: guest(201, notes='my database', hostname='renamed')}
        result, ui, run = self.pick(201, ['remove'])
        self.assertTrue(result)
        self.assertEqual(ui.choose.call_count, 1)
        self.assertEqual(run.call_args.args[0][-1], '200')
        self.assertIn('All of them are targeted for removal', ui.review.call_args.args[0])

    def test_picking_a_single_container_that_only_lost_its_mark_gets_it_back(self):
        self.record(150, OTHER, template={'catalog_ui': {'title': 'Example'}},
                    observed={'config': guest(150, OTHER).decode()})
        self.live = {150: guest(150, notes='edited', hostname='renamed')}
        result, ui, run = self.pick(150, ['remove'])
        self.assertTrue(result)
        # It is the application: every operation is offered, update and modify too.
        self.assertEqual([tag for tag, _ in ui.choose.call_args.args[1]], ['update', 'modify', 'protection', 'watchdog', 'remove'])
        self.assertEqual(self.marks(), [(150, f'edited\n<!-- proxmenux-instance={OTHER} -->')])
        self.assertEqual(run.call_args.args[0][-1], '150')
        self.assertIn('CT 150', ui.review.call_args.args[0])

    def test_the_mark_is_restored_only_on_a_container_that_kept_its_configuration(self):
        self.record(150, OTHER, observed={'config': guest(150, OTHER).decode()})
        row = {'vmid': 150}
        failing = self.pct

        def refused(command, *args, **kwargs):
            if list(command)[:2] == ['pct', 'set']:
                raise subprocess.CalledProcessError(255, list(command))
            return failing(command, *args, **kwargs)
        for live, run, reason, marks in ((guest(150, notes='edited'), self.pct, 'matched', 1),
                                         (guest(150, notes='edited'), refused, 'unmarked', 0),
                                         (guest(150, notes='edited', mac='BC:24:11:99:99:99'), self.pct, 'unmarked', 0),
                                         (guest(150, OTHER_MEMBER), self.pct, 'identity-unconfirmed', 0)):
            with self.subTest(live=live, reason=reason), patch.object(instances, 'ROOT', self.root), \
                    patch.object(instances, 'locked', side_effect=lambda root, timeout=0: contextlib.nullcontext()), \
                    patch.object(management, '_selected_configuration', return_value=live), \
                    patch.object(oci_remove.subprocess, 'run', side_effect=run):
                self.commands.clear()
                self.assertEqual(management.check_selected(ROOT, row)['reason'], reason)
                self.assertEqual(len(self.marks()), marks)

    def test_a_single_container_the_user_says_is_not_the_application_is_only_forgotten(self):
        self.record(150, OTHER, template={'catalog_ui': {'title': 'Example'}},
                    observed={'config': guest(150, OTHER).decode()})
        self.live = {150: guest(150, notes='edited', hostname='renamed', mac='BC:24:11:99:99:99')}
        with patch.object(instances, 'command', side_effect=lambda *args: self.live[150]):
            ui = Mock()
            ui.unattended = False
            ui.choose.side_effect = ['remove', 'no']
            ui.confirm.return_value = False
            record = json.loads((self.root / '150' / 'oci-compose.json').read_text())
            row = management.public_row(record, {'reason': 'not-yet-checked'})
            with patch.object(instances, 'ROOT', self.root), \
                    patch.object(instances, 'locked', side_effect=lambda root, timeout=0: contextlib.nullcontext()), \
                    patch.object(management, 'carry_records', side_effect=lambda *_, vmids=None, **__: dict.fromkeys(vmids or (), 'current')), \
                    patch.object(management, '_selected_configuration', side_effect=lambda vmid: self.live[vmid]), \
                    patch.object(management, '_run_lifecycle', return_value=True) as run:
                self.assertIs(management.manage_instance(ROOT, ui, row), management.CANCELLED)
        offer = ui.choose.call_args_list[0].args[0]
        self.assertNotIn('proxmenux-instance=', offer)
        self.assertIn('forget the OCI record of the application', dict(ui.choose.call_args_list[1].args[1])['no'])
        # The forget flow says what goes, and nothing is removed.
        text = ui.confirm.call_args.args[0]
        self.assertIn('disks, mount points, network or image differ', text)
        self.assertIn('host firewall rule', text)
        ui.review.assert_not_called()
        run.assert_not_called()
        self.assertTrue(self.exists(150))
        self.assertEqual(self.commands, [])

    def test_a_stack_whose_containers_are_all_kept_is_released_not_removed(self):
        self.live = {200: guest(200, notes='mine', hostname='renamed', mac='BC:24:11:99:99:99'),
                     201: self.changed_member()}
        result, ui, run = self.menu(['no', 'no'])
        self.assertTrue(result)
        summary, question = ui.review.call_args.args[0], ui.review.call_args.kwargs['question']
        self.assertIn('No container is deleted.', summary)
        self.assertNotIn('Containers targeted for removal', summary)
        self.assertTrue(question.startswith('Release the application? No container is deleted'))
        self.assertEqual(run.call_args.args[0][-5:], ['200', '--kept', '200', '--kept', '201'])
        # A removal that deletes a container keeps its question.
        self.live[201] = guest(201, MEMBER)
        result, ui, run = self.menu(['no'])
        self.assertTrue(ui.review.call_args.kwargs['question'].startswith('Remove the application? Its container disks'))

    def test_the_menu_cancelled_or_unattended_removes_nothing(self):
        self.live = {200: guest(200, STACK), 201: self.changed_member()}
        result, ui, run = self.menu([None])
        self.assertFalse(result)
        run.assert_not_called()
        ui.review.assert_not_called()
        result, ui, run = self.menu([], unattended=True)
        self.assertFalse(result)
        run.assert_not_called()
        ui.choose.assert_not_called()
        self.assertIn('CT 201 lacks the ProxMenux mark', ui.message.call_args.args[0])
        self.assertEqual(self.commands, [])


if __name__ == '__main__':
    unittest.main()
