"""Offline checks of real OCI messages; never import administrative modules."""
import ast
import importlib.util
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
MENU = ROOT / 'oci/src/proxmenux_oci/management.py'
REMOVE = ROOT / 'oci/remote/oci_remove.py'
PREVIEW_HOST = 'Host paths found in container configs or saved records (not targeted for removal):'
EMPTY_HOST = 'No host directories found in the available container configs or saved records.'
POST_HOST = 'Host directory listed in saved records (not targeted for removal):'
UPDATE = ('All {count} containers of the application are checked together (main CT: {vmid}). If no images changed, '
          'nothing is stopped or recreated. Otherwise the required images are prepared, the application is stopped '
          'and every container is backed up. Only changed members and any required setup jobs are recreated. If '
          "the operation fails after a container was changed, the whole application's backups are restored. "
          'Interrupted operations can be recovered from the OCI management menu.')
PENDING = ('A coordinated operation has a saved journal. Continuing attempts to recover the previous stack '
           'where needed, or finish cleanup for a completed operation. Recovery or cleanup can fail.')
KEYS = (PREVIEW_HOST, EMPTY_HOST, POST_HOST, UPDATE, PENDING)
TRANSACTION = ROOT / 'oci/remote/oci_stack_transaction.py'


def extracted(path, name, scope):
    if name == 'remove':
        # Operational cache cleanup is exercised by the engine tests; keep wording tests inert.
        scope.setdefault('compose_jobs', SimpleNamespace(forget_completed=lambda *args: None))
        scope.setdefault('public_routes', SimpleNamespace(remove=lambda *args: None))
        removal_scope(path, scope)
    source = path.read_text()
    if name == '_manage_stack':
        # The notice of host directories is exercised by its own tests.
        source = source.replace('    from .stack_recreation import host_directories_notice\n', '')
        scope.setdefault('host_directories_notice', lambda *args: '')
        # The name of the application in the title is exercised by its own tests.
        scope.setdefault('_stack_title', lambda *args: '')
    node = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    return scope[name]


REMOVE_HELPERS = ('removal_plan', 'refuse_high_availability', 'member_record', '_blocked', 'current_settings',
                  '_destroy', '_remove_routes', 'leftover_member')


def removal_scope(path, scope):
    """The helpers the extracted remove() calls, running on the fakes of the scope."""
    for name in REMOVE_HELPERS:
        if name not in scope:
            node = next(n for n in ast.parse(path.read_text()).body
                        if isinstance(n, ast.FunctionDef) and n.name == name)
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    scope.setdefault('host_directories_of', lambda records: scope['host_directories'](None, []))
    scope.setdefault('granted_directories_of', lambda records: scope['granted_directories'](None, []))
    scope.setdefault('private_network', lambda primary, config=None: (
        (scope['private_bridge'](primary), '10.77.9.0/24') if scope['private_bridge'](primary) else None))
    scope.setdefault('foreign_bridge', lambda bridge, subnet: False)
    scope.setdefault('extra_network', SimpleNamespace(release_unused=lambda *args, **kwargs: True,
                                                      bridges_of=lambda config: set(), registry=lambda root: {}))
    scope.setdefault('SYS_NET', Path('/inert/net'))
    scope.setdefault('STACK_CONTRACTS', Path('/inert/priv'))
    scope.setdefault('_oci_registrations_only', lambda vmid: True)
    scope.setdefault('_high_availability', lambda: set())
    fake = scope.get('instances')
    if fake is not None:
        for name, value in (('has_contract', lambda root, vmid: False), ('other_guest', lambda record, config: False),
                            ('guest_exists', lambda vmid: False), ('retire', lambda root, vmid, record: None),
                            ('unpublished_member', lambda record: False),
                            ('pending_assembly_members', lambda root: set()),
                            ('await_watchdog_start', lambda vmids, timeout=None: None)):
            if not hasattr(fake, name):
                setattr(fake, name, value)


def summary_planner(primary_id, primary, members, records):
    """A removal plan for the summary, from the configurations its reader returns."""
    def plan(root, vmid, reader, answers=None, incomplete=None):
        rows = []
        for member in members:
            config = reader(member)
            rows.append((member, records.get(member), config, 'destroy' if config else 'gone'))
        return primary_id, primary, rows
    return plan


class InventoryMessages(unittest.TestCase):
    def preview(self, configs, records, cache=None, translate=lambda text: text):
        instances = ModuleType('oci_instances')
        instances.ROOT = Path('/inert')
        def read(root, vmid):
            if vmid not in records:
                raise OSError('unreadable record')
            return records[vmid]
        instances.read = read
        remover = ModuleType('oci_remove')
        remover.removal_plan = summary_planner(101, {}, [102, 101], records)
        remover.guest_config = lambda vmid: configs.get(vmid)
        remover.current_settings = extracted(REMOVE, 'current_settings', {})
        remover.host_directories_of = lambda records: cache or []
        remover.private_network = lambda primary, config=None: None
        remover.leftover_member = lambda primary: False
        state = ModuleType('oci_installation_state')
        state.parse_config = lambda raw: dict(line.split(': ', 1) for line in raw.decode().splitlines())
        scope = {'sys': SimpleNamespace(path=[]), 'source_text': lambda text: text or '',
                 'translate': translate, 're': re, 'subprocess': subprocess,
                 '_selected_configuration': remover.guest_config}
        summary = extracted(MENU, '_removal_summary', scope)
        with patch.dict(sys.modules, {'oci_instances': instances, 'oci_remove': remover,
                                      'oci_installation_state': state}):
            return summary(Path('/inert'), 101)

    def test_missing_metadata_is_not_reported_as_no_host_usage(self):
        text = self.preview({101: None, 102: None}, {})
        self.assertIn(EMPTY_HOST, text)
        self.assertNotIn('No host directory is used by this application.', text)

    def test_discovered_paths_do_not_promise_exhaustive_preservation(self):
        text = self.preview({101: b'mp0: /bind/current,mp=/data\n', 102: None}, {}, ['/bind/saved'])
        self.assertIn(PREVIEW_HOST + '\n  /bind/current\n  /bind/saved', text)
        self.assertNotIn('Host directories that are kept, with their content:', text)

    def test_removal_notice_qualifies_saved_record_source(self):
        # Extracted operational functions must never inspect the real pmxcfs.
        host = Path(self.enterContext(tempfile.TemporaryDirectory()))
        inert_path = lambda value: host / Path(value).name if str(value).startswith('/etc/pve/') else Path(value)
        events = []
        scope = {'members_of': lambda root, vmid: (101, {'installation_id': 'owned'}, [101]),
                 'instances': SimpleNamespace(read=lambda root, vmid: {'installation_id': 'owned'},
                    identity=lambda raw: 'owned', location=lambda root, vmid: Path('/inert/absent/record.json')),
                 'guest_config': lambda vmid: b'description: owned',
                 'host_directories': lambda root, members: ['/bind/saved'], 'granted_directories': lambda *args: [],
                 'private_bridge': lambda primary: None,
                 'remove_owned_host_firewall': lambda primary: True,
                 'run': lambda *args: events.append(('run', args)),
                 'subprocess': SimpleNamespace(run=lambda *args, **kwargs: None),
                 'Path': inert_path, 'shutil': SimpleNamespace(rmtree=lambda path: None),
                 'image_cache': SimpleNamespace(prune=lambda root, lock: [], keep_for_reinstall=lambda record: None),
                 'work_backup': SimpleNamespace(forget=lambda root, vmid: None),
                 'oci_console': SimpleNamespace(remove_log=lambda vmid: events.append(('log', vmid))),
                 're': re, 'guest_node': lambda vmid: None,
                 'remove_host_state': lambda vmid: events.append(('host', vmid)),
                 'release_shared_host_files': lambda hookscripts: None,
                 'translate': lambda text: text,
                 'msg_info': lambda text: events.append(('info', text)),
                 'msg_ok': lambda text: events.append(('ok', text)),
                 'msg_warn': lambda text: events.append(('warn', text))}
        remove = extracted(REMOVE, 'remove', scope)
        remove(Path('/inert'), 101)
        self.assertIn(('info', POST_HOST + ' /bind/saved'), events)
        self.assertIn(('run', ('pct', 'destroy', '101', '--purge', '1', '--destroy-unreferenced-disks', '1')), events)
        self.assertIn(('log', 101), events)
        self.assertIn(('host', 101), events)
        scope['translate'] = lambda text: 'Tradotto: ' + text if text == POST_HOST else text
        events.clear()
        remove(Path('/inert'), 101)
        self.assertIn(('info', 'Tradotto: ' + POST_HOST + ' /bind/saved'), events)


class RecoveryMessages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.journal = Path(self.tmp.name) / 'journal.json'
        self.members = [{'vmid': 101, 'deployment': {'mounts': []}}]
        self.primary = {'stack': {'members': self.members}}
        self.calls = []
        instances = ModuleType('oci_instances')
        instances.ROOT = Path('/inert')
        instances.read = lambda root, vmid: self.primary
        instances.stack_primary = lambda root, record: self.primary
        instances.updates_blocked = lambda record: False
        self.modules = {'oci_instances': instances, 'oci_stack_replay': ModuleType('oci_stack_replay'),
                        'oci_stack_native': SimpleNamespace(NativeAdapter=lambda *_: SimpleNamespace(
                            records={101: {}}, recovered_members=lambda: {})),
                        'oci_stack_adapters': SimpleNamespace(menu_ready=lambda *args: False,
                                                              offered_database_upgrade=lambda *args: None),
                        'oci_database_upgrade': SimpleNamespace(previous_copy=lambda *args: None)}
        self.scope = {'sys': SimpleNamespace(path=[], executable='python3'), 'Path': Path, 'CANCELLED': None,
                      'translate': lambda text: text, 'images': SimpleNamespace(offer_removal=lambda *args: None),
                      '_remove': lambda *args: self.fail('remove must not run'),
                      '_host_sources_consent': lambda project, ui, vmids, action: True,
                      '_run_lifecycle': lambda command, title: self.calls.append((command, title)) or False}
        extracted(MENU, '_protection_option', self.scope)
        self.ui = SimpleNamespace(
            choose=lambda *args: 'update',
            review=lambda message, *args, **kwargs: self.calls.append(('review', message)) or False,
            confirm=lambda *args: self.fail('host confirmation must not run'),
            message=lambda *args: self.fail('unexpected error'))

    def manage(self):
        with patch.dict(sys.modules, self.modules):
            extracted(MENU, '_manage_stack', self.scope)(Path('/inert'), self.ui, {'vmid': 101})
        return next(message for kind, message in self.calls if kind == 'review')

    def test_update_preview_names_the_stack_and_what_happens(self):
        message = self.manage()
        self.assertIn(UPDATE.format(count=len(self.members), vmid=101), message)

    def test_pending_terminal_and_recovery_failed_states_share_bounded_wording(self):
        for phase in ('committed', 'rolled-back', 'recovery-failed'):
            with self.subTest(phase=phase):
                self.calls.clear()
                self.journal.write_text(json.dumps({'phase': phase, 'plan': {'members': self.members}}))
                self.primary['pending_stack_transaction'] = str(self.journal)
                self.assertEqual(self.manage(), PENDING)
                self.assertFalse(any(isinstance(item[0], list) for item in self.calls))

    def test_pending_confirmation_preserves_recover_command_in_each_state(self):
        self.ui.review = lambda message, *args, **kwargs: True
        for phase in ('committed', 'recovery-failed'):
            with self.subTest(phase=phase):
                self.calls.clear()
                self.journal.write_text(json.dumps({'phase': phase, 'plan': {'members': self.members}}))
                self.primary['pending_stack_transaction'] = str(self.journal)
                with patch.dict(sys.modules, self.modules):
                    extracted(MENU, '_manage_stack', self.scope)(Path('/inert'), self.ui, {'vmid': 101})
                self.assertEqual(self.calls, [
                    (['python3', '/inert/remote/oci_stack_native.py', '101', '--recover',
                      '--acknowledge-external-data'], 'Recover OCI stack')])

    def test_members_changed_after_a_failed_recovery_can_keep_their_state(self):
        reviews = []
        self.ui.review = lambda message, *args, **kwargs: reviews.append((message, kwargs.get('default'))) or True
        recovered = {}
        class Adapter:
            def __init__(self, root, journal, plan):
                self.records = {101: {}}
            def recovered_members(self):
                return recovered
            def describe(self, vmid):
                return f'database (CT {vmid})'
        native = ModuleType('oci_stack_native')
        native.NativeAdapter = Adapter
        self.modules['oci_stack_native'] = native
        self.journal.write_text(json.dumps({'phase': 'recovery-failed', 'plan': {'members': self.members}}))
        self.primary['pending_stack_transaction'] = str(self.journal)
        for state, keeps in (({101: True}, True), ({101: False}, False), ({}, False)):
            with self.subTest(recovered=state):
                recovered.clear(); recovered.update(state)
                self.calls.clear(); reviews.clear()
                with patch.dict(sys.modules, self.modules):
                    extracted(MENU, '_manage_stack', self.scope)(Path('/inert'), self.ui, {'vmid': 101})
                command = self.calls[0][0]
                self.assertEqual('--keep-current' in command, keeps)
                self.assertEqual(len(reviews), 2 if keeps else 1)
                if keeps:
                    self.assertIn('database (CT 101)', reviews[1][0])
                    # A run without a person never keeps it on its own.
                    self.assertIs(reviews[1][1], False)

    def test_actual_transaction_distinguishes_terminal_cleanup_from_failed_restore(self):
        events = []
        scope = {'TERMINAL': {'committed', 'rolled-back'},
                 'translate': lambda message: message,
                 'member_tx': SimpleNamespace(log=lambda message: None, time_phase=lambda *args: None),
                 'write': lambda path, state: Path(path).write_text(json.dumps(state)),
                 'msg_info': lambda message: None, 'msg_ok': lambda message: None,
                 'member': lambda adapter, vmid: f'CT {vmid}'}
        extracted(TRANSACTION, 'save', scope)
        recover = extracted(TRANSACTION, 'recover_state', scope)
        class Adapter:
            def finalize(self, state): events.append('finalize')
            def validate(self, plan): events.append('validate')
            def restore(self, vmid, backup, txid):
                events.append('restore')
                raise RuntimeError('restore failed')
            def stop(self, vmid): events.append('stop')
        plan = {'start_order': [101], 'stop_order': [101]}
        terminal = {'phase': 'committed', 'plan': plan}
        self.assertIs(recover(self.journal, terminal, Adapter()), terminal)
        self.assertEqual(events, ['finalize'])
        events.clear()
        failed = dict(terminal, phase='recovery-failed', id='tx', running={'101': True},
                      stop_intent=True, replacement_intent=True, backups={'101': {'archive': 'a'}})
        with self.assertRaisesRegex(RuntimeError, 'restore failed'):
            recover(self.journal, failed, Adapter())
        self.assertEqual(events, ['validate', 'stop', 'restore'])
        self.assertEqual(json.loads(self.journal.read_text())['phase'], 'recovery-failed')

    def test_new_keys_extract_and_shipped_fallback_and_synthetic_translation(self):
        generator = runpy.run_path(str(ROOT / '.github/scripts/build_translation_cache.py'))
        found = generator['extract_python_texts']([ROOT / 'oci/src', ROOT / 'oci/remote'])
        self.assertEqual(len(KEYS), len(set(KEYS)))
        self.assertTrue(set(KEYS) <= set(found), set(KEYS) - set(found))
        spec = importlib.util.spec_from_file_location('oci_i18n', ROOT / 'oci/src/proxmenux_oci/i18n.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        paths = sorted((ROOT / 'lang').glob('*.json'))
        self.assertEqual(len(paths), 8)
        for path in paths:
            cache = json.loads(path.read_text())
            setattr(module, '_language', path.stem)
            setattr(module, '_cache', cache)
            for key in KEYS:
                self.assertEqual(module.translate(key), cache.get(key) or key, (path.name, key))
            setattr(module, '_cache', {})
            for key in KEYS:
                self.assertEqual(module.translate(key), key, (path.name, key, 'synthetic missing'))
        module._language, module._cache = 'it', {key: 'Tradotto: ' + key for key in KEYS}
        self.assertEqual(module.translate(EMPTY_HOST), 'Tradotto: ' + EMPTY_HOST)
        preview = InventoryMessages().preview({101: None, 102: None}, {}, translate=module.translate)
        self.assertIn('Tradotto: ' + EMPTY_HOST, preview)
        preview = InventoryMessages().preview({101: b'mp0: /bind,mp=/data'}, {},
                                              translate=module.translate)
        self.assertIn('Tradotto: ' + PREVIEW_HOST + '\n  /bind', preview)
        # Exercise the actual management consumer, not just the provider.
        self.scope['translate'] = module.translate
        self.assertIn(('Tradotto: ' + UPDATE).format(count=len(self.members), vmid=101), self.manage())
        self.journal.write_text(json.dumps({'phase': 'committed', 'plan': {'members': self.members}}))
        self.primary['pending_stack_transaction'] = str(self.journal)
        self.calls.clear()
        self.assertEqual(self.manage(), 'Tradotto: ' + PENDING)


if __name__ == '__main__':
    unittest.main()
