"""An application with the NVIDIA profile gets every card of the host, also one
added after it was installed, but the ones the user takes out in Proxmox."""
import copy
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote'), str(ROOT / 'tests')]

import oci_accelerators as accelerators
import oci_instance_reconcile as reconcile
import oci_instance_transaction as transaction
import oci_nvidia_runtime as runtime
import oci_stack_modify as stack_modify
from test_modify_review import installation

LIBRARY = '/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.550.1'
SHARED = ('/dev/nvidiactl', '/dev/nvidia-uvm')


def inventory(*cards):
    paths = [*SHARED, *(f'/dev/nvidia{number}' for number in cards)]
    return {'gpus': [f'GPU-{number}, 00000000:0{number + 1}:00.0, 550.1' for number in cards], 'toolkit_version': [],
            'devices': {path: {'mode': 0o666, 'gid': 0} for path in paths},
            'files': {LIBRARY: {'source': LIBRARY}}, 'links': {}}


def lines(*cards, first=0):
    return ''.join(f'dev{index}: path={path},mode=0666,gid=0,deny-write=0\n'
                   for index, path in enumerate(inventory(*cards)['devices'], first))


DYNAMIC = {'devices': [{'id': 'gpu', 'kind': 'nvidia-runtime', 'runtime_mode': 'dynamic'}]}
STATIC = {'devices': [{'id': 'gpu', 'kind': 'nvidia-runtime', 'runtime_mode': 'static'}]}
HOOK = 'lxc.hook.mount: /usr/local/lib/proxmenux/oci/nvidia-mount-' + 'a' * 64 + '.sh\n'
STATIC_LINE = f'lxc.mount.entry: {LIBRARY} {LIBRARY[1:]} none ro,bind,create=file 0 0\n'


class SeveralCards(unittest.TestCase):
    def setUp(self):
        self.host = inventory(0, 1)
        for target in (patch.object(runtime, 'snapshot', side_effect=lambda: self.host),
                       patch.object(accelerators, 'check_dynamic')):
            target.start()
            self.addCleanup(target.stop)

    def test_a_new_container_must_have_every_card(self):
        accelerators.check(lines(0, 1).encode(), DYNAMIC)
        with self.assertRaises(ValueError):
            accelerators.check(lines(0).encode(), DYNAMIC)

    def test_a_card_added_to_the_host_does_not_stop_an_update(self):
        saved, config = installation()
        config += lines(0).encode()
        saved['deployment']['devices'] = copy.deepcopy(DYNAMIC['devices'])
        for recorded in (inventory(0), inventory(0, 1)):
            saved['observed'].update(config=config.decode(), config_sha256=transaction.sha(config),
                                     gpu_devices={runtime.KEY: recorded})
            transaction.preflight(saved, copy.deepcopy(saved), config)

    def test_a_card_that_left_or_changed_still_stops_it(self):
        for host in (inventory(1), inventory(1, 2)):
            self.host = host
            with self.assertRaisesRegex(ValueError, 'selected GPU changed'):
                accelerators.verify_baseline({runtime.KEY: inventory(0, 1)}, DYNAMIC)

    def test_other_nvidia_nodes_are_never_optional(self):
        config = lines(0).replace('/dev/nvidia-uvm', '/dev/nvidia-other').encode()
        with self.assertRaises(ValueError):
            accelerators.check(config, DYNAMIC, rebuilt=False)
        with self.assertRaises(ValueError):
            accelerators.check(lines().encode(), DYNAMIC, rebuilt=False)

    def test_the_application_sees_every_card_after_a_rebuild(self):
        rows = self.host['gpus']
        for seen, rebuilt, right in ((rows, True, True), (rows[:1], True, False), (rows[:1], False, True),
                                     ([], False, False), (['GPU-9, x, 1'], False, False)):
            with self.subTest(seen=seen, rebuilt=rebuilt), \
                    patch.object(runtime, 'command', side_effect=lambda *command: (
                        HOOK if command[:2] == ('pct', 'config') else '\n'.join(seen) + '\n')):
                if right:
                    accelerators.validate_runtime(101, DYNAMIC, rebuilt=rebuilt)
                else:
                    with self.assertRaises(ValueError):
                        accelerators.validate_runtime(101, DYNAMIC, rebuilt=rebuilt)

    def test_a_refresh_adds_the_new_card(self):
        config = (lines(0) + STATIC_LINE).encode()
        for recorded in (inventory(0), inventory(0, 1)):
            plan = runtime.refresh_plan(config, recorded)
            self.assertTrue(plan['changed'])
            accelerators.check(plan['config'], STATIC)
        self.assertFalse(runtime.refresh_plan(plan['config'], self.host)['changed'])


class TakenOut(unittest.TestCase):
    """The user takes a card out of the container in Proxmox, or gives it back."""

    def setUp(self):
        self.host = inventory(0, 1)
        self.saved, config = installation()
        self.base = config
        self.saved['deployment']['devices'] = copy.deepcopy(DYNAMIC['devices'])
        self.observe(config + lines(0, 1).encode())
        for target in (patch.object(runtime, 'snapshot', side_effect=lambda: self.host),
                       patch.object(accelerators, 'check_dynamic'),
                       patch.object(reconcile, 'refuse_pending'),
                       patch.object(reconcile.instances, 'location', return_value=Path(__file__)),
                       patch.object(reconcile.instances, 'identity', return_value=self.saved['installation_id'])):
            target.start()
            self.addCleanup(target.stop)

    def observe(self, config):
        self.saved['observed'].update(config=config.decode(), config_sha256=transaction.sha(config),
                                      gpu_devices={runtime.KEY: self.host})

    def adopt(self, text):
        """What update, Modify and the Monitor do first; the engine checks the
        result against the container and against itself."""
        config = self.base + text.encode()
        proposal = reconcile.propose(self.saved, config)
        self.assertFalse(proposal['review'])
        self.saved = proposal['candidate']
        self.assertIsNone(reconcile.propose(self.saved, config))
        self.assertEqual(self.saved['observed']['gpu_devices'], {runtime.KEY: self.host})
        candidate = transaction.candidate_contract(self.saved, 'update')
        self.assertEqual(candidate['deployment']['devices'], self.saved['deployment']['devices'])
        return proposal['details']

    @property
    def removed(self):
        return runtime.removed_cards(self.saved['deployment'])

    def test_the_container_keeps_working_with_the_other_card(self):
        self.assertEqual(self.adopt(lines(0)), ['dev3: /dev/nvidia1 (removed from the container in Proxmox)'])
        self.assertEqual(self.removed, ['/dev/nvidia1'])
        accelerators.check(lines(0).encode(), self.saved['deployment'])
        with self.assertRaises(ValueError):
            accelerators.check(lines(0, 1).encode(), self.saved['deployment'])
        # A card the host gets later is still for the application.
        self.host = inventory(0, 1, 2)
        accelerators.check(lines(0, 2).encode(), self.saved['deployment'])

    def test_the_card_is_accepted_again_in_any_slot_and_form(self):
        path = '/dev/nvidia1'
        note = ' (the next update gives it the permissions it has on the host)'
        for text, detail in ((f'dev3: {path},mode=0666', ''), (f'dev9: mode=0666,path={path}', ''),
                             (f'dev7: path={path},mode=0666,gid=0,deny-write=0', ''), (f'dev3: {path}', note),
                             (f'dev4: {path},gid=44', note)):
            for adopted in (True, False):
                with self.subTest(text=text, adopted=adopted):
                    self.setUp()
                    if adopted:
                        self.adopt(lines(0))
                    details = self.adopt(lines(0) + text + '\n')
                    self.assertEqual(details, [f"{text.split(':')[0]}: {path}{detail}"])
                    self.assertEqual(self.removed, [])
                    accelerators.check(lines(0, 1).encode(), self.saved['deployment'])

    def test_another_device_can_take_its_slot(self):
        with patch.object(reconcile, '_device', return_value={'host_path': '/dev/fuse'}) as device, \
                patch.object(accelerators, 'capture', return_value={}), patch.object(transaction, 'preflight'):
            proposal = reconcile.propose(self.saved, self.base + (lines(0) + 'dev3: /dev/fuse\n').encode())
        device.assert_called_once_with('dev3', '/dev/fuse')
        self.assertEqual(proposal['candidate']['deployment']['devices'][0]['removed_cards'], ['/dev/nvidia1'])

    def with_hook(self):
        self.base += HOOK.encode()
        self.observe(self.base + lines(0, 1).encode())

    def test_without_any_card_nothing_is_given_back(self):
        self.with_hook()
        for text in (lines(), ''):
            with self.subTest(text=text):
                self.adopt(text)
                self.assertEqual(self.removed, 'all')
                accelerators.check(lines().encode(), self.saved['deployment'])
                with patch.object(runtime, 'command', side_effect=AssertionError):
                    accelerators.validate_runtime(101, self.saved['deployment'])
        self.adopt(lines(0))
        self.assertEqual(self.removed, ['/dev/nvidia1'])

    def test_what_the_cards_need_is_named(self):
        for text, path in ((lines(0, 1).replace('dev1: path=/dev/nvidia-uvm', 'dev1: path=/dev/nvidia1'
                                                ).rsplit('dev3', 1)[0], '/dev/nvidia-uvm'),
                           (''.join(lines(0, 1).splitlines(True)[1:]), '/dev/nvidiactl')):
            with self.assertRaisesRegex(ValueError, f'needs {path}\\. Add it'):
                reconcile.propose(self.saved, self.base + text.encode())

    def test_a_node_the_host_does_not_have_is_refused(self):
        with self.assertRaisesRegex(ValueError, r'does not have these NVIDIA devices.*: dev5 \(/dev/nvidia7\)'):
            reconcile.propose(self.saved, self.base + (lines(0, 1) + 'dev5: /dev/nvidia7\n').encode())

    def test_a_host_without_another_card_gives_the_one_it_has(self):
        self.adopt(lines(1))
        self.assertEqual(self.removed, ['/dev/nvidia0'])
        self.host = inventory(0)
        accelerators.check(lines(0).encode(), self.saved['deployment'])

    def test_a_container_that_lost_its_card_gets_the_one_of_the_host(self):
        # The user kept card 1, which leaves the host: its dead line is deleted.
        self.with_hook()
        self.adopt(lines(1))
        self.host = inventory(0)
        for text in (lines(), ''):
            with self.subTest(text=text):
                self.assertIn('dev2: /dev/nvidia1 (removed from the container in Proxmox)', self.adopt(text))
                self.assertNotEqual(self.removed, 'all')
                deployment = self.saved['deployment']
                self.assertIn('/dev/nvidia0', runtime.chosen(deployment, self.host)['devices'])
                accelerators.check(lines(0).encode(), deployment)
                # The container that was not rebuilt has none, and is not asked for one.
                accelerators.check(text.encode(), deployment, rebuilt=False)
                answers = {'pct config': 'arch: amd64\n' + HOOK + text}
                with patch.object(runtime, 'command', side_effect=lambda *command: answers[' '.join(command[:2])]):
                    accelerators.validate_runtime(101, deployment, rebuilt=False)
                self.saved['observed']['config'] = (self.base + lines(1).encode()).decode()
        # The new container has the card, and taking it out is a choice again.
        self.observe(self.base + lines(0).encode())
        self.adopt(lines())
        self.assertEqual(self.removed, 'all')

    def test_the_last_card_taken_out_with_a_dead_one_is_a_choice(self):
        self.with_hook()
        self.host = inventory(0)
        self.adopt(lines())
        self.assertEqual(self.removed, 'all')

    def test_the_application_sees_the_cards_it_has(self):
        self.adopt(lines(0))
        rows = self.host['gpus']
        for deployment in (self.saved['deployment'], {'devices': [dict(STATIC['devices'][0], removed_cards=self.removed)]}):
            for seen, right in ((rows[:1], True), ([], False), (['GPU-9, x, 1'], False)):
                with self.subTest(seen=seen), patch.object(runtime, 'command', return_value='\n'.join(seen) + '\n'):
                    if right:
                        accelerators.validate_runtime(101, deployment)
                    else:
                        with self.assertRaises(ValueError):
                            accelerators.validate_runtime(101, deployment)

    def test_a_refresh_does_not_give_it_back(self):
        deployment = {'devices': [dict(STATIC['devices'][0], removed_cards=['/dev/nvidia1'])]}
        config = (lines(0) + STATIC_LINE).encode()
        plan = runtime.refresh_plan(config, self.host, deployment=deployment)
        self.assertFalse(plan['changed'])
        self.assertEqual(plan['inventory'], self.host)
        accelerators.check(plan['config'], deployment)

    def test_modify_keeps_the_choice(self):
        from test_render_node_selection import Host
        for removed, kept in ((['/dev/nvidia1'], ['/dev/nvidia1']), ('all', [])):
            host = Host()
            host.setUp()
            host.found.update(nvidia=True)
            host.edit([{'id': 'manual-nvidia', 'kind': 'nvidia-runtime', 'removed_cards': removed}], profile='nvidia')
            host.doCleanups()
            self.assertEqual(runtime.removed_cards(host.deployment), kept)

    def test_a_member_of_an_adapter_keeps_it(self):
        from test_plain_lxc_environment import adapter_member
        member = adapter_member(lines(0, 1))
        config = adapter_member(lines(0))['observed']['config']
        self.assertEqual(stack_modify.adopt_member_settings(member, config.encode()),
                         ['dev3: /dev/nvidia1 (removed from the container in Proxmox)'])
        member['observed'].update(config=config, config_sha256=transaction.sha(config.encode()))
        self.assertIsNone(stack_modify.adopt_member_settings(member, config.encode()))
        converted = stack_modify.replay.immich_record(member)
        self.assertEqual(runtime.removed_cards(converted['deployment']), ['/dev/nvidia1'])
        # The card leaves the host, which gets another node.
        self.host = dict(inventory(0), devices={**inventory(0)['devices'], '/dev/nvidia-modeset': {'mode': 0o666, 'gid': 0}})
        self.assertEqual(stack_modify.replay.immich_record(member)['deployment']['devices'],
                         converted['deployment']['devices'])


def no_gpu():
    raise RuntimeError('nvidia-smi could not validate NVIDIA; exit code 9')


class HostChanges(unittest.TestCase):
    """What the host gains or loses since an operation, and the container does
    not have, never stops the next one."""

    def setUp(self):
        self.host = self.told(inventory(0, 1))
        for target in (patch.object(runtime, 'snapshot', side_effect=lambda: self.host or no_gpu()),
                       patch.object(runtime, 'command', side_effect=lambda *command: no_gpu()),
                       patch.object(accelerators, 'check_dynamic'),
                       patch.object(reconcile, 'refuse_pending'),
                       patch.object(reconcile.instances, 'location', return_value=Path(__file__)),
                       patch.object(reconcile.instances, 'identity', return_value='install-id')):
            target.start()
            self.addCleanup(target.stop)

    @staticmethod
    def told(value):
        """With the GPU of each node, as a record made now has it."""
        return dict(value, cards={f'/dev/nvidia{row.split(",")[0][4:]}': runtime.identity(row) for row in value['gpus']})

    def record(self, mode, *cards, removed=None, recorded=None, shared=''):
        saved, config = installation()
        saved['deployment']['devices'] = [dict(mode['devices'][0], **({'removed_cards': removed} if removed else {}))]
        config += (lines(*cards) + shared + (HOOK if mode is DYNAMIC else STATIC_LINE)).encode()
        saved['observed'].update(config=config.decode(), config_sha256=transaction.sha(config),
                                 gpu_devices={runtime.KEY: recorded or self.host})
        saved['installation_id'] = 'install-id'
        return saved, config

    def operations(self, saved, config):
        """The checks of an update or Modify, of a refresh and of a recovery."""
        transaction.preflight(saved, copy.deepcopy(saved), config)
        self.assertIsNone(reconcile.propose(saved, config))
        baseline = saved['observed']['gpu_devices']
        if not accelerators.dynamic_mode(saved['deployment']):
            nvidia_only = b''.join(line for line in config.splitlines(True) if line.startswith((b'dev', b'lxc.')))
            runtime.refresh_plan(nvidia_only, baseline[runtime.KEY], deployment=saved['deployment'])
        accelerators.verify(baseline, saved)
        accelerators.verify_observation(baseline, {'gpu_devices': accelerators.capture(config)}, saved)
        accelerators.validate_runtime(101, dict(saved['deployment'], devices=[dict(
            saved['deployment']['devices'][0], removed_cards='all')]) if not self.host else {})

    def test_a_card_taken_out_can_leave_the_host(self):
        for mode in (DYNAMIC, STATIC):
            for old in (True, False):
                for cards, removed, host in (((0,), ['/dev/nvidia1'], (0,)), ((1,), ['/dev/nvidia0'], (1,)),
                                             ((), 'all', (0,)), ((), 'all', None), ((0,), None, (0,))):
                    with self.subTest(mode=mode['devices'][0]['runtime_mode'], old=old, cards=cards, host=host):
                        recorded = inventory(0, 1) if old else self.told(inventory(0, 1))
                        self.host = recorded
                        saved, config = self.record(mode, *cards, removed=removed, recorded=recorded)
                        self.host = None if host is None else inventory(*host) if old else self.told(inventory(*host))
                        self.operations(saved, config)

    def test_a_card_in_use_that_left_or_changed_stops_it(self):
        swapped = dict(inventory(0, 1), cards={'/dev/nvidia0': 'GPU-1, 00000000:02:00.0',
                                               '/dev/nvidia1': 'GPU-0, 00000000:01:00.0'})
        replaced = dict(self.told(inventory(1)), devices=inventory(0)['devices'],
                        cards={'/dev/nvidia0': 'GPU-1, 00000000:02:00.0'})
        for mode in (DYNAMIC, STATIC):
            for host, reason in ((swapped, 'selected GPU changed'), (replaced, 'selected GPU changed'),
                                 (self.told(inventory(1)), 'do not match|permissions or device nodes'), (None, 'nvidia-smi')):
                with self.subTest(mode=mode['devices'][0]['runtime_mode'], host=host and host['cards']):
                    self.host = self.told(inventory(0, 1))
                    saved, config = self.record(mode, 0, removed=['/dev/nvidia1'])
                    self.host = host
                    with self.assertRaisesRegex((ValueError, RuntimeError), reason):
                        transaction.preflight(saved, copy.deepcopy(saved), config)
                    with self.assertRaises((ValueError, RuntimeError)):
                        accelerators.verify(saved['observed']['gpu_devices'], saved)
                    with self.assertRaises((ValueError, RuntimeError)):
                        runtime.refresh_plan((lines(0) + STATIC_LINE).encode(), saved['observed']['gpu_devices'][runtime.KEY],
                                             deployment=saved['deployment'])

    def test_a_new_card_or_shared_node_does_not_stop_it(self):
        for mode in (DYNAMIC, STATIC):
            for old in (True, False):
                for host_wide in (True, False):
                    with self.subTest(mode=mode['devices'][0]['runtime_mode'], old=old, host_wide=host_wide):
                        self.host = self.told(inventory(0, 1))
                        self.host['devices'] = {**self.host['devices'], '/dev/nvidia-modeset': {'mode': 0o666, 'gid': 0}}
                        recorded = self.host if host_wide else inventory(0) if old else self.told(inventory(0))
                        saved, config = self.record(mode, 0, recorded=recorded)
                        self.operations(saved, config)
                        # The new container has them.
                        with self.assertRaises(ValueError):
                            accelerators.check(config, saved['deployment'])

    def test_a_record_without_the_gpu_of_each_node_needs_the_nodes_and_as_many_gpus(self):
        both = inventory(0, 1)
        for host, right in ((inventory(0), True), (inventory(1), False), (dict(inventory(2), devices=inventory(0)['devices']), False)):
            self.assertIs(runtime.same_cards(lines(0).encode(), both, host, {}), right)

    def test_a_node_the_container_had_is_still_needed(self):
        for mode in (DYNAMIC, STATIC):
            saved, config = self.record(mode, 0, 1)
            less = b''.join(line for line in config.splitlines(True) if b'/dev/nvidia-uvm' not in line)
            with self.assertRaisesRegex(ValueError, 'device nodes differ'):
                accelerators.check(less, saved['deployment'], rebuilt=False, recorded=config)
            unknown = config + b'dev8: path=/dev/nvidia-other,mode=0666,gid=0,deny-write=0\n'
            with self.assertRaisesRegex(ValueError, '/dev/nvidia-other'):
                accelerators.check(unknown, saved['deployment'], rebuilt=False, recorded=unknown)

    def test_a_static_container_needs_its_driver_files(self):
        saved, config = self.record(STATIC, 0)
        self.host = dict(self.host, files={LIBRARY: {'source': LIBRARY, 'sha256': 'other'}})
        with self.assertRaisesRegex(ValueError, 'driver or inventory changed'):
            accelerators.verify_baseline(saved['observed']['gpu_devices'], saved['deployment'], config)

    def test_a_card_is_taken_out_while_the_host_has_a_new_node(self):
        saved, config = self.record(DYNAMIC, 0, 1)
        self.host = dict(self.host, devices={**self.host['devices'], '/dev/nvidia-modeset': {'mode': 0o666, 'gid': 0}})
        config = b''.join(line for line in config.splitlines(True) if b'/dev/nvidia1' not in line)
        proposal = reconcile.propose(saved, config)
        self.assertEqual(runtime.removed_cards(proposal['candidate']['deployment']), ['/dev/nvidia1'])

    def test_the_only_card_goes_to_a_virtual_machine_and_comes_back(self):
        for mode in (DYNAMIC, STATIC):
            with self.subTest(mode=mode['devices'][0]['runtime_mode']):
                self.host = self.told(inventory(0))
                saved, config = self.record(mode, 0)
                self.host = None
                # The container keeps the card: it is not taken for granted.
                with self.assertRaises(RuntimeError):
                    transaction.preflight(saved, copy.deepcopy(saved), config)
                without = b''.join(line for line in config.splitlines(True) if b'/dev/nvidia0' not in line)
                moved = without.replace(b'dev0: ', b'dev7: ')
                self.assertIn('dev7: /dev/nvidiactl', reconcile.propose(saved, moved)['details'])
                saved = reconcile.propose(saved, without)['candidate']
                self.assertEqual(runtime.removed_cards(saved['deployment']), 'all')
                # The driver files of a privileged container are still in it.
                self.assertIs(runtime.KEY in saved['observed']['gpu_devices'], mode is STATIC)
                transaction.preflight(saved, copy.deepcopy(saved), without)
                # The new container has no NVIDIA at all.
                bare = b''.join(line for line in without.splitlines(True) if b'nvidia' not in line)
                self.assertEqual(accelerators.check(bare, saved['deployment']), {})
                for text in (without, config):
                    with self.assertRaises(ValueError):
                        accelerators.check(text, saved['deployment'])
                accelerators.verify_observation({}, {'gpu_devices': accelerators.capture(bare)})
                accelerators.validate_runtime(101, saved['deployment'])
                saved['observed'].update(config=bare.decode(), config_sha256=transaction.sha(bare), gpu_devices={})
                # The GPU is back, and later its nodes are.
                self.host = self.told(inventory(0))
                transaction.preflight(saved, copy.deepcopy(saved), bare)
                given = bare + lines(0).encode()
                saved = reconcile.propose(saved, given)['candidate']
                self.assertEqual(runtime.removed_cards(saved['deployment']), [])
                with patch.object(runtime, 'command', return_value=given.decode()):
                    accelerators.validate_runtime(101, saved['deployment'], rebuilt=False)
                accelerators.check(config, saved['deployment'])

    def test_a_driver_that_fails_with_a_gpu_is_reported(self):
        saved, config = self.record(DYNAMIC, removed='all')
        self.host = None
        with patch.object(runtime, 'command', return_value='GPU 0: Quadro P1000 (UUID: GPU-0)\n'), \
                self.assertRaises(RuntimeError):
            transaction.preflight(saved, copy.deepcopy(saved), config)

    def test_the_journal_of_an_earlier_version_is_the_same_inventory(self):
        journal = {runtime.KEY: inventory(0, 1)}
        accelerators.verify(journal)
        accelerators.verify_observation(journal, {'gpu_devices': {runtime.KEY: self.host}})
        with self.assertRaises(ValueError):
            accelerators.verify({runtime.KEY: inventory(0)})

    def test_a_privileged_container_without_cards_is_recovered_without_a_gpu(self):
        saved, config = self.record(STATIC, removed='all', recorded=self.told(inventory(0)))
        state = {'record': saved, 'candidate_contract': saved}
        self.host = None
        nvidia_only = (lines() + STATIC_LINE).encode()
        accelerators.check_recovery_entries(nvidia_only, state)
        plan = runtime.refresh_plan(nvidia_only, saved['observed']['gpu_devices'][runtime.KEY],
                                    deployment=saved['deployment'], manifests=['lxc.mount.entry: x'])
        self.assertEqual(plan['config'].strip(), b'')
        self.assertTrue(plan['changed'])

    def test_a_privileged_container_adopted_without_a_gpu_is_recovered_and_refreshed(self):
        self.host = self.told(inventory(0))
        saved, config = self.record(STATIC, 0)
        self.host = None
        without = b''.join(line for line in config.splitlines(True) if b'/dev/nvidia0' not in line)
        member = copy.deepcopy(saved)
        saved = reconcile.propose(saved, without)['candidate']
        observed = dict(member['observed'], config=without.decode(), gpu_devices={})
        accelerators.keep_recorded(member['observed'], observed)
        self.assertEqual(observed['gpu_devices'], saved['observed']['gpu_devices'])
        journal = {'record': saved, 'candidate_contract': saved, 'original_gpu_devices': {}, 'desired_gpu_devices': {}}
        nvidia_only = b''.join(line for line in without.splitlines(True) if line.startswith((b'dev', b'lxc.')))
        for host in (None, self.told(inventory(0))):
            self.host = host
            accelerators.check_recovery_entries(nvidia_only, journal)
            transaction.preflight(saved, copy.deepcopy(saved), without)
            runtime.refresh_plan(nvidia_only, saved['observed']['gpu_devices'][runtime.KEY], deployment=saved['deployment'])
        bare = dict(member['observed'], config='arch: amd64\n', gpu_devices={})
        accelerators.keep_recorded(member['observed'], bare)
        self.assertEqual(bare['gpu_devices'], {})

    def test_a_new_card_does_not_take_the_place_of_the_one_the_user_kept(self):
        for removed, accepted in ((['/dev/nvidia1'], False), (None, True)):
            with self.subTest(removed=removed):
                self.host = self.told(inventory(0))
                saved, config = self.record(DYNAMIC, 0, removed=removed)
                kept = self.host['cards']['/dev/nvidia0']
                self.host = dict(inventory(0, 1), cards={'/dev/nvidia0': 'GPU-9, 00000000:09:00.0', '/dev/nvidia1': kept})
                if accepted:
                    transaction.preflight(saved, copy.deepcopy(saved), config)
                else:
                    with self.assertRaisesRegex(ValueError, 'selected GPU changed'):
                        transaction.preflight(saved, copy.deepcopy(saved), config)

    def test_a_restore_without_a_gpu_is_refused_only_for_who_needs_it(self):
        import oci_restore_recovery as recovery
        for mode, removed, blocked in ((STATIC, 'all', False), (STATIC, None, True), (DYNAMIC, None, True)):
            with self.subTest(mode=mode['devices'][0]['runtime_mode'], removed=removed):
                saved = self.record(mode, removed=removed)[0]
                plan = {'restored': [{'vmid': 120, 'copy': {'record': saved}, 'config': 'arch: amd64\n' + (
                    HOOK if mode is DYNAMIC else STATIC_LINE)}], 'blockers': [], 'notes': [], 'members': []}
                with patch.object(recovery, 'firewall_rule', return_value=None), \
                        patch.object(recovery, 'run', return_value=subprocess.CompletedProcess([], 9)):
                    recovery.check_host_resources(plan)
                self.assertIs(any('NVIDIA GPU' in text for text in plan['blockers']), blocked)

    def test_the_gpu_of_each_node_is_read_from_the_driver(self):
        value = inventory(0, 1)
        with tempfile.TemporaryDirectory() as folder:
            for number, pci in ((1, '0000:01:00.0'), (0, '0000:02:00.0')):
                path = Path(folder) / 'proc/driver/nvidia/gpus' / pci / 'information'
                path.parent.mkdir(parents=True)
                path.write_text(f'Model: \t\t Quadro P1000\nBus Location: \t {pci}\nDevice Minor: \t {number}\n')
            self.assertEqual(runtime.card_gpus(value, Path(folder)), {
                '/dev/nvidia1': 'GPU-0, 00000000:01:00.0', '/dev/nvidia0': 'GPU-1, 00000000:02:00.0'})
            path.unlink()
            self.assertEqual(runtime.card_gpus(value, Path(folder)), {})

    def test_modify_records_the_cards_of_a_generic_member(self):
        for cards, removed in (((0,), ['/dev/nvidia1']), ((), 'all')):
            with self.subTest(cards=cards):
                saved, config = self.record(DYNAMIC, 0, 1)
                saved['stack_member'] = {'primary_vmid': 100}
                now = self.record(DYNAMIC, *cards)[1]
                observed = dict(saved['observed'], config=now.decode(), config_sha256=transaction.sha(now))
                with patch.object(stack_modify.instances, 'read', return_value=saved), \
                        patch.object(stack_modify.instances, 'write'), patch.object(stack_modify, 'snapshot'), \
                        patch.object(stack_modify.instances, 'command', return_value=now), \
                        patch.object(stack_modify.instances, 'observe', return_value=observed), \
                        patch.object(stack_modify, 'entries', return_value=reconcile.nvidia_lines(transaction.settings(now))), \
                        patch.object(stack_modify, 'current_mounts', return_value=saved['deployment'].get('mounts', [])):
                    details = stack_modify.record_member(Path('/inert'), 101)
                    self.assertIn('dev3: /dev/nvidia1 (removed from the container in Proxmox)', details)
                    self.assertEqual(runtime.removed_cards(saved['deployment']), removed)
                    self.assertEqual(stack_modify.record_member(Path('/inert'), 101), [])
                transaction.preflight(saved, copy.deepcopy(saved), now, coordinated=True)
                kept = {path for path in runtime.chosen(saved['deployment'], self.host)['devices'] if runtime.CARD.fullmatch(path)}
                self.assertEqual(kept, {f'/dev/nvidia{number}' for number in cards})


class RecognitionPutBack(unittest.TestCase):
    """A change of what runs the recognition of Immich that fails puts back
    the cards the container had, not the ones the user took out."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.conf = self.work / '101.conf'
        setup = (ROOT / 'remote/oci_nvidia_setup.sh').read_text()
        (self.work / 'inventory').write_text('\n'.join(inventory(0, 1)['devices']) + '\n')
        (self.work / 'oci_ui.sh').write_text('msg_error() { echo "$*" >&2; }\n')
        (self.work / 'oci_immich_ml.sh').write_text((ROOT / 'remote/oci_immich_ml.sh').read_text())
        (self.work / 'oci_nvidia_setup.sh').write_text(
            setup[setup.index('nvidia_chosen_nodes() {'):setup.index('configure_nvidia_runtime() {')]
            + f'configure_nvidia_runtime() {{ nvidia_chosen_nodes {self.work}/inventory "$DEVICE"; }}\n')

    def pct(self, *command):
        """`pct` and the NVIDIA setup of the engine on the simulated configuration."""
        if command[0] == 'bash':
            result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            with self.conf.open('a') as file:
                file.writelines(f'dev{index}: path={path},mode=0666,gid=0,deny-write=0\n'
                                for index, path in enumerate(result.stdout.split()))
        elif '--delete' in command and command[-1].startswith('dev'):
            self.conf.write_text(''.join(line for line in self.conf.read_text().splitlines(True)
                                         if not line.startswith(command[-1] + ':')))
        return self.conf.read_text()

    def change(self, removed, kept):
        import oci_immich_recognition as recognition
        nvidia = {'kind': 'nvidia-runtime', 'runtime_mode': 'dynamic', **({'removed_cards': removed} if removed else {})}
        coral = {'kind': 'character-device', 'host_path': '/dev/apex_0'}
        records = {101: {'vmid': 101, 'template': {'container_contract': {'image': {}}}, 'deployment': {
            'native_config': '', 'devices': [nvidia, coral], 'machine_learning': {'acceleration': 'cuda'}}},
                   100: {'vmid': 100, 'stack': {'deployment': {}, 'template': {'proxmox': {'application_options': {
                       'machine_learning': {'profile_images': {'cpu': 'ml:cpu', 'cuda': 'ml:cuda'}}}}}}}}
        self.conf.write_text('memory: 8192\ncores: 4\n' + kept)
        during = []

        def failed_update(*_, **__):
            during.append((copy.deepcopy(records[101]), self.conf.read_text()))
            raise RuntimeError('the image cannot be downloaded')
        with patch.object(recognition, 'run', side_effect=self.pct), patch.object(recognition, 'ENGINE', self.work), \
                patch.object(recognition, 'conf', return_value=self.conf), patch.object(recognition, 'validate'), \
                patch.object(recognition, 'members', return_value=(records[100], {'machine-learning': records[101]})), \
                patch.object(recognition.transaction, 'refuse_high_availability'), \
                patch.object(recognition.oci_instance_reconcile, 'refuse_pending'), \
                patch.object(recognition.oci_stack_native, 'run', side_effect=failed_update), \
                patch.multiple(recognition.instances, locked=unittest.mock.MagicMock(), require_updates_allowed=unittest.mock.Mock(),
                               await_watchdog_start=unittest.mock.Mock(), location=lambda root, vmid: vmid,
                               read=lambda root, vmid: copy.deepcopy(records[vmid]),
                               write=lambda vmid, record: records.update({vmid: record})), \
                patch.multiple(recognition.oci_stack_modify, adopt=unittest.mock.Mock(), register=unittest.mock.Mock(),
                               is_running=lambda vmid: False,
                               entries=lambda vmid, kind: reconcile.nvidia_lines(recognition.settings(vmid))):
            records[101]['status'] = 'installed'
            with self.assertRaisesRegex(RuntimeError, 'cannot be downloaded') as raised:
                recognition.change(Path('/inert'), 100, 'cpu')
        self.assertTrue(raised.exception.recognition_kept)
        return during[0], records[101], self.conf.read_text()

    def test_the_cards_taken_out_stay_out(self):
        for removed, cards in ((['/dev/nvidia1'], (0,)), ('all', ()), (None, (0, 1))):
            with self.subTest(removed=removed):
                (switched, without), record, config = self.change(removed, lines(*cards))
                # The new choice starts without them.
                self.assertFalse(runtime.enabled(switched['deployment']))
                self.assertNotIn('/dev/nvidia', without)
                self.assertEqual(record['deployment']['machine_learning']['acceleration'], 'cuda')
                self.assertEqual(runtime.removed_cards(record['deployment']), removed or [])
                self.assertIn({'kind': 'character-device', 'host_path': '/dev/apex_0'}, record['deployment']['devices'])
                self.assertEqual(set(re.findall(r'path=([^,]*)', config)), set(inventory(*cards)['devices']))


class Present(unittest.TestCase):
    def test_the_runtime_is_found_with_and_without_nodes(self):
        for config, found in ((lines(0), True), ('dev0: /dev/nvidia0\n', True), ('dev0: mode=0666,path=/dev/nvidia0\n', True),
                              (STATIC_LINE, True),
                              ('lxc.hook.mount: /usr/local/lib/proxmenux/oci/nvidia-mount-0.sh\n', True),
                              ('dev0: /dev/dri/renderD128\nmp0: /srv/dev/nvidia0,mp=/data\n', False)):
            with self.subTest(config=config):
                self.assertEqual(runtime.present(('arch: amd64\n' + config).encode()), found)


def bash_4():
    result = subprocess.run(['bash', '-c', 'echo ${BASH_VERSINFO[0]}'], capture_output=True, text=True, check=False)
    return result.stdout.strip().isdigit() and int(result.stdout) >= 4


class Installation(unittest.TestCase):
    @unittest.skipUnless(bash_4(), 'the installer needs bash 4')
    def test_every_card_of_the_inventory_is_attached(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            (work / 'lxc_nvidia_setup.sh').write_text('lxc_install_nvidia_hook() { echo /hook; }\n')
            (work / 'nvidia_lxc_mount_lab.sh').write_text('')
            (work / 'deployment.json').write_text('{"environment": []}')
            script = f'''
set -Eeuo pipefail
SCRIPT_DIR={work}; DEPLOYMENT_FILE={work}/deployment.json; CONF={work}/conf; UNPRIVILEGED_FLAG=1
DEVICE='{{"kind":"nvidia-runtime","runtime_mode":"dynamic"}}'
translate() {{ echo "$1"; }}; msg_info() {{ :; }}; msg_ok() {{ :; }}; oci_log() {{ :; }}; die() {{ echo "$*" >&2; exit 1; }}
nvidia-smi() {{ :; }}
nvidia-container-cli() {{ echo "$*" >{work}/asked; printf '%s\\n' /dev/null /dev/zero /dev/random; }}
add_character_device() {{ echo "$1" >>{work}/attached; }}
source {ROOT}/remote/oci_nvidia_setup.sh
configure_nvidia_runtime
'''
            result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('--device all', (work / 'asked').read_text())
            self.assertEqual(set((work / 'attached').read_text().split()), {'/dev/null', '/dev/zero', '/dev/random'})
            self.assertIn('NVIDIA_VISIBLE_DEVICES=all', (work / 'conf').read_text())

    def test_the_cards_taken_out_are_not_attached(self):
        setup = (ROOT / 'remote/oci_nvidia_setup.sh').read_text()
        function = setup[setup.index('nvidia_chosen_nodes() {'):setup.index('configure_nvidia_runtime() {')]
        for cards, removed in (((0, 1), None), ((0, 1), ['/dev/nvidia1']), ((0, 1, 11), ['/dev/nvidia1']),
                               ((0,), ['/dev/nvidia0']), ((0, 1), 'all')):
            value = inventory(*cards)
            device = dict(DYNAMIC['devices'][0], **({'removed_cards': removed} if removed else {}))
            with self.subTest(cards=cards, removed=removed), tempfile.NamedTemporaryFile('w') as file:
                file.write('\n'.join([*value['devices'], LIBRARY]) + '\n')
                file.flush()
                result = subprocess.run(['bash', '-c', f'set -Eeuo pipefail\n{function}\nnvidia_chosen_nodes "$1" "$2"',
                                         'test', file.name, json.dumps(device)], capture_output=True, text=True,
                                        timeout=30, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.split(),
                                 [*runtime.chosen({'devices': [device]}, value)['devices'], LIBRARY])
        self.assertIn('nodes=$(nvidia_chosen_nodes "$inventory" "$DEVICE")', setup)

    def test_without_cards_the_installer_accepts_a_host_without_a_gpu(self):
        setup = (ROOT / 'remote/oci_nvidia_setup.sh').read_text().split('\n', 3)[3]
        for removed, answer, skipped in (('all', 'false', True), ('all', 'echo "No devices were found"', True),
                                         ('all', 'echo "GPU 0: Quadro"; seq 100000', False), (['/dev/nvidia1'], 'false', False)):
            with self.subTest(removed=removed, answer=answer):
                result = subprocess.run(['bash', '-c', f'''set -Eeuo pipefail
{setup}
translate() {{ echo "$1"; }}; msg_info() {{ echo went on; exit 0; }}; oci_log() {{ echo "$*"; }}
declare() {{ :; }}
nvidia-smi() {{ {answer}; }}
DEVICE=$1; NVIDIA_RUNTIME_CONFIGURED=0
configure_nvidia_runtime
echo "$NVIDIA_RUNTIME_CONFIGURED"''', 'test', json.dumps(dict(DYNAMIC['devices'][0], removed_cards=removed))],
                                        capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines()[-1], '1' if skipped else 'went on')

    def test_no_recipe_asks_for_some_cards_only(self):
        for path in (ROOT / 'catalog').glob('*/*.json'):
            self.assertEqual(set(re.findall(r'"name": "NVIDIA_VISIBLE_DEVICES",\s*"value": "([^"]*)"', path.read_text()))
                             - {'all'}, set(), path.name)


if __name__ == '__main__':
    unittest.main()
