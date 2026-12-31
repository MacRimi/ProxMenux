"""A variable the user writes in Proxmox as a plain lxc.environment line is
adopted like any other variable; the NVIDIA lines of the dynamic profile stay
the engine's."""
import copy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))

import oci_accelerators as accelerators
import oci_instance_reconcile as reconcile
import oci_instance_transaction as transaction
import oci_native_modify as native
import oci_nvidia_dynamic as dynamic
import oci_stack_modify as stack_modify
import oci_stack_replay as replay
from oci_installation_state import sha
from test_modify_image_reuse import record as image_record
from test_modify_review import installation

MARKER = '11111111-1111-1111-1111-111111111111'
NVIDIA_LINES = ('lxc.environment: NVIDIA_VISIBLE_DEVICES=all\n'
                'lxc.environment: NVIDIA_DRIVER_CAPABILITIES=compute,utility,video\n')
DYNAMIC = [{'kind': 'nvidia-runtime', 'runtime_mode': 'dynamic', 'host_path': '/dev/nvidia0'}]


def config(extra=''):
    return f'description: proxmenux-instance={MARKER}\nenv: PATH=/bin\0ROCKET_TLS=x\n{extra}'.encode()


def record(extra='', environment=(), devices=()):
    observed = config(extra)
    return {
        'vmid': 200, 'status': 'installed', 'installation_id': MARKER,
        'deployment': {'mounts': [], 'devices': list(devices), 'environment': [
            {'name': 'ROCKET_TLS', 'value': 'x', 'sensitive': True}, *environment]},
        'observed': {'config': observed.decode(), 'config_sha256': sha(observed),
                     'archive_path': '/unused.tar', 'resolved_registry_digest': 'sha256:test',
                     'image': {'manifest_digest': 'sha256:test', 'defaults': {'Env': ['PATH=/bin']}}},
    }


def propose(saved, current):
    with (patch.object(reconcile.instances, 'ROOT', Path('/inert')),
          patch.object(reconcile.instances, 'identity', return_value=MARKER),
          patch.object(reconcile.instances, 'location', return_value=Path(__file__)),
          patch.object(reconcile.accelerators, 'capture', return_value={}),
          patch.object(reconcile.host_mounts, 'capture_sources', return_value={}),
          patch.object(reconcile, 'refuse_pending'),
          patch.object(reconcile.transaction, 'preflight')):
        return reconcile.propose(saved, current)


def variables(proposal):
    return {item['name']: item['value'] for item in proposal['candidate']['deployment']['environment']}


class PlainLineAdoptionTests(unittest.TestCase):
    def test_a_plain_line_added_in_proxmox_is_adopted_without_showing_its_value(self):
        proposal = propose(record(), config('lxc.environment: ADMIN_TOKEN=my-admin-token\n'))
        self.assertEqual(proposal['details'], ['env ADMIN_TOKEN: added in Proxmox'])
        self.assertNotIn('my-admin-token', str(proposal['details']))
        self.assertIn({'name': 'ADMIN_TOKEN', 'value': 'my-admin-token', 'sensitive': True},
                      proposal['candidate']['deployment']['environment'])
        # Taken as a variable, never as a raw line a rebuild would carry too.
        self.assertNotIn('custom_lxc', proposal['candidate']['deployment'])

    def test_editing_the_first_of_several_plain_lines_is_seen(self):
        lines = ('lxc.environment: ADMIN_TOKEN={}\nlxc.environment: DOMAIN=https://vw.example\n'
                 'lxc.environment: SIGNUPS_ALLOWED=false\n')
        saved = record(lines.format('old-token'), environment=[
            {'name': 'ADMIN_TOKEN', 'value': 'old-token', 'sensitive': True},
            {'name': 'DOMAIN', 'value': 'https://vw.example', 'sensitive': True},
            {'name': 'SIGNUPS_ALLOWED', 'value': 'false', 'sensitive': True}])
        proposal = propose(saved, config(lines.format('new-token')))
        self.assertEqual(proposal['details'], ['env ADMIN_TOKEN: value changed in Proxmox'])
        self.assertEqual(variables(proposal)['ADMIN_TOKEN'], 'new-token')
        self.assertNotIn('new-token', str(proposal['details']))

    def test_removing_an_adopted_plain_line_removes_the_variable(self):
        saved = record('lxc.environment: ADMIN_TOKEN=token\n', environment=[
            {'name': 'ADMIN_TOKEN', 'value': 'token', 'sensitive': True}])
        proposal = propose(saved, config())
        self.assertEqual(proposal['details'], ['env ADMIN_TOKEN: removed in Proxmox'])
        self.assertNotIn('ADMIN_TOKEN', variables(proposal))

    def test_a_variable_set_twice_takes_the_value_lxc_gives_it(self):
        # The env property comes first in `pct config`; raw lines follow in
        # their own order, and the last one wins.
        proposal = propose(record(), config('lxc.environment: ROCKET_TLS=plain\n'))
        self.assertEqual(proposal['details'], ['env ROCKET_TLS: value changed in Proxmox'])
        self.assertEqual(variables(proposal)['ROCKET_TLS'], 'plain')
        proposal = propose(record(), config('lxc.environment: TOKEN=plain\nlxc.environment.runtime: TOKEN=runtime\n'))
        self.assertEqual(variables(proposal)['TOKEN'], 'runtime')
        proposal = propose(record(), config('lxc.environment.runtime: TOKEN=runtime\nlxc.environment: TOKEN=plain\n'))
        self.assertEqual(variables(proposal)['TOKEN'], 'plain')

    def test_the_same_variable_written_as_a_runtime_line_needs_no_decision(self):
        # What the rebuilt container has once the plain line was adopted.
        saved = record('lxc.environment: ADMIN_TOKEN=token\n', environment=[
            {'name': 'ADMIN_TOKEN', 'value': 'token', 'sensitive': True}])
        proposal = propose(saved, config('lxc.environment.runtime: ADMIN_TOKEN=token\n'))
        self.assertEqual(proposal['details'], [])
        self.assertEqual(proposal['candidate']['deployment']['environment'],
                         saved['deployment']['environment'])

    def test_the_lines_of_the_dynamic_nvidia_profile_are_not_adopted(self):
        saved = record(NVIDIA_LINES, devices=DYNAMIC)
        self.assertIsNone(propose(saved, config(NVIDIA_LINES)))
        # A line before the engine's leaves the last value as it was.
        proposal = propose(saved, config('lxc.environment: ADMIN_TOKEN=token\n' + NVIDIA_LINES))
        self.assertEqual(proposal['details'], ['env ADMIN_TOKEN: added in Proxmox'])
        self.assertEqual(set(variables(proposal)), {'ROCKET_TLS', 'ADMIN_TOKEN'})
        # Without that profile they are variables of the user like any other.
        proposal = propose(record(), config(NVIDIA_LINES))
        self.assertEqual(set(variables(proposal)),
                         {'ROCKET_TLS', 'NVIDIA_VISIBLE_DEVICES', 'NVIDIA_DRIVER_CAPABILITIES'})

    def test_an_entry_that_is_not_name_equals_value_is_refused(self):
        for line in ('lxc.environment: ADMIN_TOKEN\n', 'lxc.environment: BAD NAME=x\n',
                     'lxc.environment: =value\n'):
            with self.subTest(line=line), \
                    self.assertRaisesRegex(ValueError, 'Ambiguous or invalid environment variable'):
                propose(record(), config(line))

    def test_other_changes_next_to_a_plain_line_are_still_refused(self):
        with self.assertRaisesRegex(ValueError, 'arch'):
            propose(record(), config('lxc.environment: A=1\narch: arm64\n'))


class UpdateGateTests(unittest.TestCase):
    def test_an_edit_not_adopted_is_refused_even_when_the_last_line_is_the_same(self):
        lines = 'lxc.environment: ADMIN_TOKEN={}\nlxc.environment: DOMAIN=https://vw.example\n'
        saved = record(lines.format('old'))
        with self.assertRaisesRegex(ValueError, 'lxc.environment'):
            transaction.external_changes(saved, config(lines.format('new')))
        self.assertEqual(transaction.external_changes(saved, config(lines.format('old'))), {})

    def test_the_preflight_accepts_a_plain_line(self):
        saved, base = installation()
        live = base + b'lxc.environment: ADMIN_TOKEN=token\n'
        saved['observed'].update(config=live.decode(), config_sha256=transaction.sha(live))
        transaction.preflight(saved, copy.deepcopy(saved), live)

    def test_adopted_then_updated_reports_no_new_external_change(self):
        saved, base = installation()
        live = base + b'lxc.environment: ADMIN_TOKEN=my-admin-token\n'
        with (patch.object(reconcile.instances, 'ROOT', Path('/inert')),
              patch.object(reconcile.instances, 'location', return_value=Path(__file__)),
              patch.object(reconcile.accelerators, 'capture', return_value={}),
              patch.object(reconcile.host_mounts, 'capture_sources', return_value={}),
              patch.object(reconcile, 'refuse_pending')):
            # The real preflight runs inside the proposal.
            proposal = reconcile.propose(saved, live)
            self.assertEqual(proposal['details'], ['env ADMIN_TOKEN: added in Proxmox'])
            adopted = proposal['candidate']
            self.assertIsNone(reconcile.propose(adopted, live))
            self.assertEqual(transaction.external_changes(adopted, live), {})
            # The update checks the same container before replacing it.
            transaction.preflight(adopted, copy.deepcopy(adopted), live, snapshots=None)
            # The rebuild does not carry the line: the variable is written once.
            self.assertEqual(transaction.custom_lxc(adopted, live), [])
            rebuilt = base + b'lxc.environment.runtime: ADMIN_TOKEN=my-admin-token\n'
            self.assertEqual(reconcile.propose(adopted, rebuilt)['details'], [])
            after = copy.deepcopy(adopted)
            after['observed'].update(config=rebuilt.decode(), config_sha256=transaction.sha(rebuilt))
            self.assertIsNone(reconcile.propose(after, rebuilt))
            self.assertEqual(native.environment(rebuilt)['ADMIN_TOKEN'], 'my-admin-token')

    def test_the_container_environment_includes_plain_lines(self):
        live = config('lxc.environment: ROCKET_PORT=8081\n')
        self.assertEqual(transaction.config_environment(live)['ROCKET_PORT'], '8081')
        self.assertEqual(transaction.configured_value(live.decode(), 'ROCKET_PORT'), '8081')


class NativeModifyTests(unittest.TestCase):
    def setUp(self):
        self.saved = image_record()
        self.saved['deployment']['environment'] = [{'name': 'ADMIN_TOKEN', 'value': 'token', 'sensitive': True},
                                                   {'name': 'TZ', 'value': 'UTC', 'sensitive': True}]
        self.config = image_record()['observed']['config'].encode() + b'lxc.environment: ADMIN_TOKEN=token\n'
        self.candidate = copy.deepcopy(self.saved)

    def test_a_variable_of_a_plain_line_is_changed_by_a_rebuild(self):
        self.candidate['deployment']['environment'][0]['value'] = 'new-token'
        self.assertIsNone(native.changes(self.saved, self.candidate, self.config))
        self.candidate['deployment']['environment'] = self.candidate['deployment']['environment'][1:]
        self.assertIsNone(native.changes(self.saved, self.candidate, self.config))

    def test_other_variables_keep_the_native_path(self):
        self.candidate['deployment']['environment'][1]['value'] = 'Europe/Madrid'
        self.assertEqual(native.changes(self.saved, self.candidate, self.config), {'environment'})

    def test_an_edit_of_another_variable_leaves_the_plain_one_out_of_env(self):
        # A copy in env would outlive the line once the user removes it.
        self.candidate['deployment']['environment'][1]['value'] = 'Europe/Madrid'
        with patch.object(native.transaction, 'preflight'):
            operation = native.plan(self.saved, self.candidate, self.config)
        env = dict(item.split('=', 1) for item in operation['values']['env'].split('\0'))
        self.assertEqual(env['TZ'], 'Europe/Madrid')
        self.assertNotIn('ADMIN_TOKEN', env)


class StackMemberTests(unittest.TestCase):
    def changes(self, **environment):
        return {'environment': {'set': {}, 'unset': [], **environment}}

    def test_a_variable_of_a_plain_line_is_refused_before_anything_stops(self):
        live = 'memory: 512\nlxc.environment: ADMIN_TOKEN=token\n'
        with patch.object(stack_modify, 'run', return_value=live):
            for changes in (self.changes(set={'ADMIN_TOKEN': 'new'}), self.changes(unset=['ADMIN_TOKEN'])):
                with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'ADMIN_TOKEN'):
                    stack_modify.refuse_plain_environment(130, changes, {'deployment': {}})
            stack_modify.refuse_plain_environment(130, self.changes(set={'TZ': 'UTC'}), {'deployment': {}})

    def test_a_derived_variable_of_a_plain_line_keeps_the_value_of_the_line(self):
        member = {'deployment': {'replay_profile': {'adapter': 'install_immich_stack.sh', 'role': 'server'}},
                  'observed': {'image': {'defaults': {'Env': []}}}}
        values = stack_modify.settings_values(member, b'cores: 4\nenv: TZ=UTC\nlxc.environment: CPU_CORES=8\n',
                                              {'resources': {'cores': 2}})
        self.assertEqual(values, {'cores': 2})

    def test_a_directory_is_created_for_the_user_of_a_plain_line(self):
        member = {'deployment': {'security': {'unprivileged': True}, 'environment': []}}
        live = b'unprivileged: 1\nenv: TZ=UTC\nlxc.environment: PUID=1002\nlxc.environment: PGID=1003\n'
        self.assertEqual(stack_modify.directory_owner(member, live), (101002, 101003))

    def test_the_lines_of_the_dynamic_nvidia_profile_are_not_refused(self):
        with patch.object(stack_modify, 'run', return_value=NVIDIA_LINES):
            stack_modify.refuse_plain_environment(
                130, self.changes(set={'NVIDIA_DRIVER_CAPABILITIES': 'all'}), {'deployment': {'devices': DYNAMIC}})


class FakeHook:
    """A hook owned by root, without needing root to run the test."""
    def __init__(self, path):
        self.path = str(path)

    def stat(self):
        return SimpleNamespace(st_uid=0, st_mode=0o100755)

    def is_symlink(self):
        return False

    def is_file(self):
        return True

    def read_bytes(self):
        return b'#!/bin/sh\n'

    def __str__(self):
        return self.path


class DynamicProfileTests(unittest.TestCase):
    inventory = {'gpus': ['NVIDIA GeForce RTX 3060, GPU-1234, 550.0']}

    def validate(self, lines):
        hook = '/usr/local/lib/proxmenux/oci/nvidia-mount-test.sh'
        text = (lines + f'lxc.hook.mount: {hook}\n').encode()
        digest = __import__('hashlib').sha256(b'#!/bin/sh\n').hexdigest()
        with patch.object(dynamic, 'Path', FakeHook), \
                patch.object(dynamic.nv, 'mount_lines', return_value=[]), \
                patch.object(dynamic.nv, 'check_devices'):
            return dynamic.validate(text, self.inventory, self.inventory, hook, digest)

    def test_a_variable_of_the_user_beside_the_engine_lines_is_accepted(self):
        self.validate(NVIDIA_LINES + 'lxc.environment: ADMIN_TOKEN=token\n')

    def test_a_changed_or_extra_engine_line_is_still_refused(self):
        for lines in (NVIDIA_LINES + 'lxc.environment: NVIDIA_VISIBLE_DEVICES=0\n',
                      NVIDIA_LINES.replace('compute,utility,video', 'all'),
                      'lxc.environment: NVIDIA_VISIBLE_DEVICES=all\n'):
            with self.subTest(lines=lines), self.assertRaisesRegex(ValueError, 'differs from the declared one'):
                self.validate(lines)

    def test_the_helper_and_the_profile_share_the_engine_names(self):
        deployment = {'devices': DYNAMIC}
        self.assertEqual(accelerators.plain_environment(NVIDIA_LINES, deployment), {})
        self.assertEqual(accelerators.plain_environment(NVIDIA_LINES + 'lxc.environment: A=1\n', deployment),
                         {'A': '1'})
        # Snapshot sections are not current settings.
        self.assertEqual(accelerators.plain_environment('memory: 1\n[snap]\nlxc.environment: A=1\n', {}), {})


NVIDIA_HOOK = 'lxc.hook.mount: /usr/local/lib/proxmenux/oci/nvidia-mount-' + 'a' * 64 + '.sh\n'


def adapter_member(extra='', acceleration='cuda', role='machine-learning', adapter='install_immich_stack.sh',
                   entrypoint='env LD_PRELOAD=/usr/lib/libmimalloc.so.2 tini -- python -m immich_ml'):
    """A member an adapter installed and no stack update has rebuilt yet: the
    adapter reads it from its native configuration."""
    nvidia = ('lxc.environment: NVIDIA_VISIBLE_DEVICES=all\n'
              'lxc.environment: NVIDIA_DRIVER_CAPABILITIES=compute,utility\n' + NVIDIA_HOOK
              if acceleration == 'cuda' else '')
    text = (f'arch: amd64\ncores: 4\nentrypoint: {entrypoint}\n'
            'env: MACHINE_LEARNING_CACHE_FOLDER=/cache\0WORKERS=1\nhostname: immich-ml\nmemory: 4096\n'
            'net0: name=eth0,bridge=vmbr0,ip=10.0.0.5/24,hwaddr=AA:BB:CC:DD:EE:02\n'
            'rootfs: local-lvm:vm-121-disk-0,size=8G\nunprivileged: 1\n' + nvidia + extra)
    recipe = {'schema_version': 1, 'adapter': adapter, 'role': role, 'files': []}
    return {'vmid': 121, 'template': {'container_contract': {}},
            'deployment': {'rootfs_replay': recipe, 'replay_profile': {'adapter': adapter, 'role': role},
                           'machine_learning': {'acceleration': acceleration}, 'native_config': text},
            'observed': {'config': text, 'config_sha256': sha(text.encode()),
                         'image': {'architecture': 'amd64', 'manifest_digest': 'sha256:' + '0' * 64,
                                   'defaults': {'Entrypoint': ['/opt/recipes/boot.sh']}}}}


class AdapterMemberTests(unittest.TestCase):
    """The adapter rebuilds such a member without its plain lines, so the
    variables of the user go into the record it converts, never lost."""

    def convert(self, member):
        with patch.object(accelerators, 'check'):
            return replay.immich_record(member)

    def environment(self, member):
        return {item['name']: item for item in self.convert(member)['deployment']['environment']}

    def test_a_variable_of_the_user_beside_the_nvidia_lines_is_carried(self):
        found = self.environment(adapter_member('lxc.environment: MACHINE_LEARNING_WORKERS=2\n'))
        self.assertEqual(found['MACHINE_LEARNING_WORKERS'],
                         {'name': 'MACHINE_LEARNING_WORKERS', 'value': '2', 'sensitive': True})
        self.assertEqual(found['NVIDIA_DRIVER_CAPABILITIES']['value'], 'compute,utility')
        self.assertNotIn('NVIDIA_VISIBLE_DEVICES', found)
        self.assertEqual(found['WORKERS']['value'], '1')

    def test_each_variable_takes_the_value_lxc_gives_it(self):
        found = self.environment(adapter_member('lxc.environment: WORKERS=3\n'
                                                'lxc.environment: TOKEN=old\n'
                                                'lxc.environment.runtime: TOKEN=new\n'))
        self.assertEqual(found['WORKERS']['value'], '3')
        self.assertEqual(found['TOKEN']['value'], 'new')
        names = [item['name'] for item in self.convert(adapter_member('lxc.environment: WORKERS=3\n'))
                 ['deployment']['environment']]
        self.assertEqual(names.count('WORKERS'), 1)

    def test_without_plain_lines_the_conversion_is_unchanged(self):
        self.assertEqual(self.convert(adapter_member())['deployment']['environment'],
                         [{'name': 'MACHINE_LEARNING_CACHE_FOLDER', 'value': '/cache'},
                          {'name': 'WORKERS', 'value': '1'},
                          {'name': 'NVIDIA_DRIVER_CAPABILITIES', 'value': 'compute,utility'}])

    def test_an_invalid_line_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'Ambiguous or invalid environment variable'):
            self.convert(adapter_member('lxc.environment: TOKEN\n'))

    def test_members_of_every_adapter_carry_the_variable(self):
        found = self.environment(adapter_member('lxc.environment: TOKEN=x\n', acceleration='cpu'))
        self.assertEqual(found['TOKEN'], {'name': 'TOKEN', 'value': 'x', 'sensitive': True})
        for convert, adapter, role, entrypoint in (
                (replay.paperless_record, 'install_paperless_stack.sh', 'broker',
                 'tini -- docker-entrypoint.sh valkey-server'),
                (replay.nextcloud_record, 'install_nextcloud_stack.sh', 'cache', 'docker-entrypoint.sh redis-server'),
                (replay.tandoor_record, 'install_tandoor_stack.sh', 'application', '/opt/recipes/boot.sh')):
            member = adapter_member('lxc.environment: TOKEN=x\n', acceleration='cpu', role=role, adapter=adapter,
                                    entrypoint=entrypoint)
            with self.subTest(adapter=adapter):
                self.assertIn({'name': 'TOKEN', 'value': 'x', 'sensitive': True},
                              convert(member)['deployment']['environment'])

    def test_only_the_plain_variables_leave_the_untranslated_lines(self):
        member = adapter_member('lxc.environment: TOKEN=x\nlxc.cgroup2.devices.allow: c 188:* rwm\n',
                                acceleration='cpu', role='broker', adapter='install_paperless_stack.sh',
                                entrypoint='tini -- docker-entrypoint.sh valkey-server')
        with self.assertRaisesRegex(ValueError, 'devices or directives without a translation'):
            replay.paperless_record(member)
        with self.assertRaisesRegex(ValueError, 'Immich runtime without a validated translation'):
            self.convert(adapter_member('lxc.environment: TOKEN=x\nlxc.cgroup2.devices.allow: c 188:* rwm\n',
                                        acceleration='cpu'))
        member = adapter_member('lxc.environment: TOKEN\n', acceleration='cpu', role='broker',
                                adapter='install_paperless_stack.sh',
                                entrypoint='tini -- docker-entrypoint.sh valkey-server')
        with self.assertRaisesRegex(ValueError, 'Ambiguous or invalid environment variable'):
            replay.paperless_record(member)

    def test_a_projection_saved_with_the_line_still_matches(self):
        member = adapter_member('lxc.environment: TOKEN=x\n', acceleration='cpu', role='broker',
                                adapter='install_paperless_stack.sh',
                                entrypoint='tini -- docker-entrypoint.sh valkey-server')
        member['deployment']['member_replay_projection'] = replay.normalize(member)
        self.assertIn({'name': 'TOKEN', 'value': 'x', 'sensitive': True},
                      replay.paperless_record(member)['deployment']['environment'])


class RecognitionTests(unittest.TestCase):
    def test_what_was_changed_in_proxmox_is_adopted_before_the_member_is_registered(self):
        import contextlib
        import oci_immich_recognition as recognition
        found = {role: {'vmid': vmid, 'status': 'installed', 'deployment': {}}
                 for role, vmid in (('server', 100), ('database', 101), ('valkey', 102), ('machine-learning', 103))}
        primary = {'stack': {'template': {'proxmox': {'application_options': {'machine_learning': {
            'profile_images': {'cpu': 'example/ml:cpu', 'cuda': 'example/ml:cuda'}}}}}}}
        calls = []
        with (patch.object(recognition, 'validate'),
              patch.object(recognition.instances, 'locked', return_value=contextlib.nullcontext()),
              patch.object(recognition, 'members', return_value=(primary, found)),
              patch.object(recognition.instances, 'require_updates_allowed'),
              patch.object(recognition.instances, 'read', side_effect=lambda root, vmid: found['machine-learning']),
              patch.object(recognition.instances, 'await_watchdog_start'),
              patch.object(recognition.transaction, 'refuse_high_availability'),
              patch.object(recognition.oci_instance_reconcile, 'refuse_pending',
                           side_effect=lambda vmid: calls.append(('pending', vmid))),
              patch.object(recognition.oci_stack_modify, 'adopt',
                           side_effect=lambda root, vmid: calls.append(('adopt', vmid))),
              patch.object(recognition.oci_stack_modify, 'is_running', return_value=True),
              patch.object(recognition, 'stop', side_effect=lambda vmid: calls.append(('stop', vmid))),
              patch.object(recognition, 'apply', side_effect=lambda *arguments: calls.append(('apply', arguments[2]))),
              patch.object(recognition.oci_stack_native, 'run')):
            recognition.change(Path('/inert'), 100, 'cuda')
        members = [100, 101, 102, 103]
        self.assertEqual(calls[:8], [('pending', vmid) for vmid in members] + [('adopt', vmid) for vmid in members])
        self.assertEqual(calls[8:], [('stop', 103), ('apply', 103)])

    def test_a_nvidia_variable_of_the_user_outlives_a_new_choice(self):
        import tempfile
        import oci_immich_recognition as recognition
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '103.conf'
            path.write_text('memory: 8192\n' + NVIDIA_LINES + 'lxc.environment: NVIDIA_REQUIRE_CUDA=cuda>=12\n'
                            'lxc.hook.mount: /usr/local/lib/proxmenux/oci/nvidia-mount-abc.sh\n')
            with (patch.object(recognition, 'conf', return_value=path),
                  patch.object(recognition.oci_stack_modify, 'entries', return_value={})):
                recognition.strip_gpu(103)
            self.assertEqual(path.read_text(), 'memory: 8192\nlxc.environment: NVIDIA_REQUIRE_CUDA=cuda>=12\n')


if __name__ == '__main__':
    unittest.main()
