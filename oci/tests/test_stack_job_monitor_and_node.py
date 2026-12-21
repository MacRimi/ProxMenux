"""A stack with a one-time job is refused before anything changes when the
LXC monitor of the host cannot report the job's end, and every stack module
names this node the way Proxmox does."""
import inspect
from pathlib import Path
import subprocess
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(Path(__file__).resolve().parent)]
import install_generic_stack as stack  # noqa: E402
import oci_compose_jobs as jobs  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_restore_recovery as recovery  # noqa: E402
import oci_stack_native as native  # noqa: E402
import oci_stack_transaction as stack_tx  # noqa: E402
from test_completed_job_lifecycle import fixture  # noqa: E402


def monitor(version):
    return SimpleNamespace(stdout=version + '\n', returncode=0)


class MonitorAbiCheck(unittest.TestCase):
    def test_supported_version_is_accepted_without_subscribing(self):
        with patch.object(jobs.subprocess, 'run', return_value=monitor('7.0.0')) as run, \
             patch.object(jobs.subprocess, 'Popen') as popen, patch.object(jobs.socket, 'socket') as sock:
            self.assertEqual(jobs.check_monitor_abi(), '7.0.0')
        self.assertEqual(run.call_args.args[0], [jobs.MONITOR, '--version'])
        popen.assert_not_called()
        sock.assert_not_called()

    def test_other_version_or_missing_monitor_is_refused(self):
        with patch.object(jobs.subprocess, 'run', return_value=monitor('6.0.5')):
            with self.assertRaisesRegex(jobs.JobError, '6.0.5'):
                jobs.check_monitor_abi()
        with patch.object(jobs.subprocess, 'run', side_effect=FileNotFoundError(jobs.MONITOR)):
            with self.assertRaises(jobs.JobError):
                jobs.check_monitor_abi()
        with patch.object(jobs.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, [jobs.MONITOR])):
            with self.assertRaises(jobs.JobError):
                jobs.check_monitor_abi()


class Stop(Exception):
    pass


class UpdatePreflight(unittest.TestCase):
    def adapter(self, plan=None, operation='update'):
        plan = plan or fixture()
        plan['operation'] = operation
        return native.NativeAdapter(Path('/unused'), Path('/unused/journal'), plan)

    def test_unsupported_monitor_refuses_a_recreate_before_any_member_is_touched(self):
        adapter = self.adapter(operation='recreate')
        with patch.object(jobs.subprocess, 'run', return_value=monitor('6.0.5')), \
             patch.object(adapter, 'validate') as validate, \
             patch.object(adapter, '_migration_backups') as backups, \
             patch.object(native.instances, 'command') as command:
            with self.assertRaisesRegex(ValueError, '6.0.5'):
                adapter.preflight()
        validate.assert_not_called()
        backups.assert_not_called()
        command.assert_not_called()

    def test_update_preflight_leaves_the_monitor_for_a_changed_stack(self):
        adapter = self.adapter()
        with patch.object(jobs, 'check_monitor_abi') as check, \
             patch.object(adapter, 'validate', side_effect=Stop):
            with self.assertRaises(Stop):
                adapter.preflight()
        check.assert_not_called()

    def test_unsupported_monitor_refuses_a_changed_update_before_preparing_the_job(self):
        adapter = self.adapter()
        state = {'prepared': {str(vmid): {'unchanged': True, 'digest': 'sha256:fixed'} for vmid in adapter.records}}
        with patch.object(jobs.subprocess, 'run', return_value=monitor('6.0.5')), \
             patch.object(adapter, 'prepare') as prepare:
            with self.assertRaisesRegex(ValueError, '6.0.5'):
                adapter.prepare_changed_stack(state)
        prepare.assert_not_called()

    def test_supported_monitor_goes_on_with_the_checks(self):
        adapter = self.adapter(operation='recreate')
        with patch.object(jobs.subprocess, 'run', return_value=monitor('7.0.0')), \
             patch.object(adapter, 'validate', side_effect=Stop):
            with self.assertRaises(Stop):
                adapter.preflight()

    def test_stack_without_a_job_does_not_read_the_monitor(self):
        plan = fixture()
        for service in plan['members'][0]['stack']['deployment']['services']:
            service['healthcheck'] = {'type': 'running', 'timeout_seconds': 120}
        adapter = self.adapter(plan, operation='recreate')
        with patch.object(jobs, 'check_monitor_abi') as check, \
             patch.object(adapter, 'validate', side_effect=Stop):
            with self.assertRaises(Stop):
                adapter.preflight()
        with patch.object(jobs, 'check_monitor_abi') as check_changed:
            adapter.prepare_changed_stack({'prepared': {str(vmid): {} for vmid in adapter.records}})
        check.assert_not_called()
        check_changed.assert_not_called()

    def test_update_that_finds_no_new_image_ends_unchanged_on_an_unsupported_monitor(self):
        adapter = self.adapter()
        unchanged = {'unchanged': True, 'digest': 'sha256:fixed'}
        with patch.object(jobs.subprocess, 'run', return_value=monitor('6.0.5')), \
             patch.object(adapter, 'validate', side_effect=Stop):
            with self.assertRaises(Stop):
                adapter.preflight()
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(jobs.subprocess, 'run', return_value=monitor('6.0.5')), \
             patch.object(adapter, 'validate'), patch.object(adapter, 'is_running', return_value=False), \
             patch.object(adapter, 'prepare', return_value=unchanged), \
             patch.object(adapter, 'finalize'), patch.object(adapter, 'stop') as stop:
            state = stack_tx._apply(Path(folder) / 'transaction.json', adapter.plan, adapter)
        self.assertTrue(state['no_change'])
        stop.assert_not_called()


class InstallRefusal(unittest.TestCase):
    def services(self, kind):
        return [{'name': 'db', 'healthcheck': {'type': 'running'}},
                {'name': 'migrate', 'healthcheck': {'type': kind}}]

    def test_job_on_an_unsupported_monitor_is_refused(self):
        with patch.object(jobs.subprocess, 'run', return_value=monitor('6.0.5')):
            with self.assertRaisesRegex(RuntimeError, '6.0.5'):
                stack.check_job_monitor(self.services('completed'))
        with patch.object(jobs.subprocess, 'run', return_value=monitor('7.0.0')):
            stack.check_job_monitor(self.services('completed'))

    def test_stack_without_a_job_is_not_checked(self):
        with patch.object(jobs, 'check_monitor_abi') as check:
            stack.check_job_monitor(self.services('running'))
            stack.check_job_monitor([{'name': 'app'}])
        check.assert_not_called()

    def test_the_check_runs_before_any_container_or_network_is_created(self):
        source = inspect.getsource(stack.main)
        self.assertIn("check_job_monitor(deployment['services'])", source)
        check = source.index('check_job_monitor(')
        for step in ('oci_stack_vmids.allocate(', "run('pvesh','create'", 'create_service('):
            self.assertLess(check, source.index(step), step)


class NodeName(unittest.TestCase):
    def test_the_node_is_the_host_name_without_its_domain(self):
        with patch.object(instances.socket, 'gethostname', return_value='pve1.example.lan'):
            self.assertEqual(instances.local_node(), 'pve1')
            self.assertEqual(recovery.node(), 'pve1')
        with patch.object(instances.socket, 'gethostname', return_value='pve1'):
            self.assertEqual(instances.local_node(), 'pve1')

    def test_the_stack_installer_creates_its_bridge_on_the_short_node_name(self):
        source = inspect.getsource(stack.main)
        self.assertIn('node = oci_instances.local_node()', source)
        self.assertNotIn('gethostname', inspect.getsource(stack))

    def test_stack_members_on_this_node_are_accepted_with_a_domain_host_name(self):
        adapter = native.NativeAdapter(Path('/unused'), Path('/unused/journal'), fixture())
        rows = [{'vmid': vmid, 'type': 'lxc', 'node': 'pve1'} for vmid in adapter.records]
        with patch.object(instances.socket, 'gethostname', return_value='pve1.example.lan'), \
             patch.object(native.instances, 'command', side_effect=[__import__('json').dumps(rows).encode(), Stop()]):
            with self.assertRaises(Stop):
                adapter.validate(adapter.plan, compare=False)

    def test_shell_installers_name_the_node_without_its_domain(self):
        for script in sorted((ROOT / 'remote').glob('*.sh')):
            source = script.read_text()
            self.assertNotRegex(source, r'/nodes/\$\(hostname', script.name)
            for name in re.findall(r'^\s*(?:local\s+)?(\w+)=\$\(hostname\)\s*$', source, re.M):
                self.assertRegex(source, r'%s=\$\(hostname\)\n\s*%s=\$\{%s%%%%\.\*\}' % (name, name, name),
                                 script.name)


if __name__ == '__main__':
    unittest.main()


class PreflightKeepsThePlan(unittest.TestCase):
    """The checks of a stack fill in values such as the GID a GPU has inside
    its container; the plan each member is compared with before it is
    replaced must not change with them."""

    def test_the_member_checks_never_change_the_plan(self):
        import copy
        adapter = native.NativeAdapter(Path('/unused'), Path('/unused/journal'), fixture())
        adapter.plan['operation'] = 'update'
        before = copy.deepcopy(adapter.records)
        configs = {vmid: b'arch: amd64\n' for vmid in adapter.records}

        def fill_in(record, candidate, config, **_):
            record['deployment'].setdefault('devices', []).append({'container_gid': 993})
            candidate['deployment']['checked'] = True
            record.setdefault('template', {})

        with patch.object(adapter, 'validate', return_value=configs), \
             patch.object(adapter, '_migration_backups'), \
             patch.object(adapter, 'check_job_monitor'), \
             patch.object(native.instances, 'command', return_value=b'[]'), \
             patch.object(native.member_tx, 'preflight', side_effect=fill_in), \
             patch.object(native.member_tx, 'check_host_network', side_effect=Stop):
            with self.assertRaises(Stop):
                adapter.preflight()
        self.assertEqual(adapter.records, before)
