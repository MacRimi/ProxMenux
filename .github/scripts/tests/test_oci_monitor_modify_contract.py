"""Keep the Monitor OCI editor path distinct from coordinated stack recreation."""
import ast
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[3]
MENU = ROOT / 'oci/src/proxmenux_oci/management.py'
CLI = ROOT / 'oci/src/proxmenux_oci/cli.py'
MONITOR = ROOT / 'AppImage/components/virtual-machines.tsx'
WRAPPER = ROOT / 'scripts/oci/manage_instance.sh'
EXTRA_DEVICES = ROOT / 'oci/src/proxmenux_oci/extra_devices.py'
STACK_RECREATION = ROOT / 'oci/src/proxmenux_oci/stack_recreation.py'


def extracted_stack_manager(scope):
    source = MENU.read_text(encoding='utf-8').replace(
        '            from .stack_recreation import modify_stack\n', '').replace(
        '    from .stack_recreation import host_directories_notice\n', '')
    scope.setdefault('host_directories_notice', lambda *_args: '')
    node = next(item for item in ast.parse(source).body
                if isinstance(item, ast.FunctionDef) and item.name == '_manage_stack')
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])),
                 str(MENU), 'exec'), scope)
    return scope['_manage_stack']


class MonitorModifyContractTests(TestCase):
    def test_monitor_sends_modify_for_every_instance(self):
        source = MONITOR.read_text(encoding='utf-8')
        self.assertIn('action: "update" | "modify" | "recover"', source)
        self.assertIn('action: "modify",', source)
        self.assertNotIn('"recreate"', source)

    def test_the_editor_has_one_name_for_one_container_and_for_several(self):
        menu = MENU.read_text(encoding='utf-8')
        self.assertIn("('modify', translate('Modify: edit resources, network, paths and GPU'))", menu)
        self.assertIn("('modify', translate('Modify: resources, variables, paths and devices of a container'))", menu)
        self.assertEqual(menu.count("('recreate', translate("), 1)
        self.assertIn("('recreate', translate('Recreate every container with its saved configuration'))", menu)

    def test_recreate_on_a_single_instance_changes_nothing(self):
        node = next(item for item in ast.parse(MENU.read_text(encoding='utf-8')).body
                    if isinstance(item, ast.FunctionDef) and item.name == 'manage_instance')
        row = {'vmid': 101, 'reason': 'matched', 'stack': None, 'pending': False, 'status': 'installed'}
        run_lifecycle = Mock()
        scope = {'carry_records': lambda *_, vmids=None, **__: dict.fromkeys(vmids or (), 'current'), 'check_selected': lambda _project, selected: selected,
                 'translate': lambda text: text, '_run_lifecycle': run_lifecycle, '_manage_stack': Mock()}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), str(MENU), 'exec'), scope)
        ui = Mock()
        with patch.dict(sys.modules, {'oci_work_backup': SimpleNamespace(unreleased=lambda *_: []),
                                      'oci_instances': SimpleNamespace(ROOT=Path('/inert'))}):
            self.assertFalse(scope['manage_instance'](Path('/inert'), ui, row, action='recreate'))
        self.assertEqual(ui.method_calls, [])
        run_lifecycle.assert_not_called()

    def test_cli_and_monitor_wrapper_accept_the_modify_action(self):
        parser = ast.parse(CLI.read_text(encoding='utf-8'))
        choices = next(kw.value for node in ast.walk(parser) if isinstance(node, ast.Call)
                       and ast.unparse(node.func) == 'manage_parser.add_argument'
                       and node.args and ast.literal_eval(node.args[0]) == '--action'
                       for kw in node.keywords if kw.arg == 'choices')
        self.assertIn('modify', ast.literal_eval(choices))
        self.assertIn('${ACTION:-} != "modify"', WRAPPER.read_text(encoding='utf-8'))

    def test_modify_device_filter_matches_the_device_prompt_contract(self):
        caller = STACK_RECREATION.read_text(encoding='utf-8')
        device_prompt = EXTRA_DEVICES.read_text(encoding='utf-8')
        prompt = next(node for node in ast.parse(device_prompt).body
                      if isinstance(node, ast.FunctionDef) and node.name == 'ask_extra_devices')
        self.assertIn('kinds', [argument.arg for argument in prompt.args.args])
        self.assertIn("ask_extra_devices(ui, attached, True, kinds=", caller)

    def modify_from(self, row_vmid):
        primary = {'stack': {'members': [{'vmid': 101}, {'vmid': 102}]}}
        records = {101: primary, 102: {'stack_member': {'primary_vmid': 101}}}
        instances = ModuleType('oci_instances')
        instances.ROOT = Path('/inert')
        instances.read = lambda _root, vmid: records[vmid]
        instances.stack_primary = lambda _root, _record: primary
        instances.updates_blocked = lambda _primary: True  # Modify stays available while blocked.
        adapters = ModuleType('oci_stack_adapters')
        adapters.menu_ready = lambda _primary: True
        modify_stack = Mock(return_value=True)
        run_lifecycle = Mock()
        manager = extracted_stack_manager({
            'sys': SimpleNamespace(path=[]),
            'Path': Path,
            'modify_stack': modify_stack,
            '_run_lifecycle': run_lifecycle,
            '_host_sources_consent': lambda project, ui, vmids, action: True,
        })
        ui = SimpleNamespace()
        with patch.dict(sys.modules, {'oci_instances': instances, 'oci_stack_adapters': adapters}):
            result = manager(Path('/inert'), ui, {'vmid': row_vmid}, action='modify')
        self.assertTrue(result)
        run_lifecycle.assert_not_called()
        return modify_stack, ui, primary, run_lifecycle

    def test_modify_action_opens_the_stack_editor_without_running_lifecycle(self):
        # Opened from the application: the editor asks which container.
        modify_stack, ui, primary, run_lifecycle = self.modify_from(101)
        modify_stack.assert_called_once_with(Path('/inert'), ui, primary, run_lifecycle, member_vmid=None)

    def test_modify_opened_on_a_member_edits_that_container(self):
        modify_stack, ui, primary, run_lifecycle = self.modify_from(102)
        modify_stack.assert_called_once_with(Path('/inert'), ui, primary, run_lifecycle, member_vmid=102)


if __name__ == '__main__':
    import unittest
    unittest.main()
