"""Check now for the host: the package lists are refreshed in the background,
one refresh at a time, and every holder of the update count sees the result."""
import ast
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import types
import unittest
from unittest import mock

import tempfile

from flask import Flask, jsonify

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import apt_plan  # noqa: E402
import host_update_jobs as jobs  # noqa: E402
import host_updates_check as check  # noqa: E402
import permissions  # noqa: E402

PLAN = """Inst bsdutils [1:2.41-5] (1:2.41.5-0+deb13u1 Debian:13.8/stable [amd64])
Inst kpartx (0.11.1-2 Debian:13.8/stable [amd64])
"""
FETCHED = """Hit:1 http://deb.debian.org/debian trixie InRelease
Get:2 http://download.proxmox.com/debian/pve trixie InRelease [2771 B]
Reading package lists...
"""
UNREACHABLE = """Err:1 http://deb.debian.org/debian trixie InRelease
  Temporary failure resolving 'deb.debian.org'
Reading package lists...
W: Failed to fetch http://deb.debian.org/debian/dists/trixie/InRelease  Temporary failure resolving 'deb.debian.org'
W: Some index files failed to download. They have been ignored, or old ones used instead.
"""
HARMLESS = """Hit:1 http://deb.debian.org/debian trixie InRelease
W: Target Packages (main/binary-amd64/Packages) is configured multiple times in /etc/apt/sources.list:1
"""


class HeldThread:
    """Records the worker instead of starting it, so a test runs it when it wants."""
    started = []

    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        HeldThread.started.append(self)

    def run(self):
        self.target(*self.args)


class FakeProcess:
    def __init__(self, returncode, output):
        self.returncode, self.output, self.pid = returncode, output, 4242

    def communicate(self, timeout=None):
        return self.output, None


def flock_held(path):
    """Whether another open file description holds the flock of path."""
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


class LockedTest(unittest.TestCase):
    """Real host update lock in a private folder; no apt or dpkg lock is held."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.lock = self.folder / 'host-update.lock'
        for patcher in (mock.patch.object(check, 'HOST_UPDATE_LOCK', str(self.lock)),
                        mock.patch.object(check, 'PACKAGE_LOCKS', (str(self.folder / 'missing'),))):
            patcher.start()
            self.addCleanup(patcher.stop)
        check._jobs.clear()
        jobs._jobs.clear()
        HeldThread.started = []
        self.addCleanup(self.release_held)
        self.addCleanup(jobs._jobs.clear)
        self.addCleanup(check._jobs.clear)

    def release_held(self):
        for thread in HeldThread.started:
            try:
                os.close(thread.args[2])
            except OSError:
                pass
        HeldThread.started = []
        check._refreshing.clear()


class Job(LockedTest):
    def setUp(self):
        super().setUp()
        apt_plan._cache.update(stamp='old', time=1e18, result=subprocess.CompletedProcess([], 0, '', ''))
        patcher = mock.patch.object(check.threading, 'Thread', new=HeldThread)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(apt_plan.invalidate)

    def run_job(self, returncode, output, on_refresh=None):
        job_id = check.start(on_refresh=on_refresh)
        plan = subprocess.CompletedProcess([], 0, PLAN, '')
        with mock.patch.object(check.subprocess, 'Popen', return_value=FakeProcess(returncode, output)) as popen, \
                mock.patch.object(apt_plan.subprocess, 'run', return_value=plan):
            HeldThread.started.pop().run()
        return job_id, popen

    def test_start_runs_apt_get_update_in_the_background(self):
        job_id = check.start()
        self.assertRegex(job_id, r'^[0-9a-f]{32}$')
        self.assertEqual(check.get(job_id), {'state': 'running', 'error': None})
        self.assertEqual(len(HeldThread.started), 1)

    def test_a_second_start_while_running_is_refused(self):
        check.start()
        with self.assertRaises(check.Running):
            check.start()
        self.assertEqual(len(HeldThread.started), 1)

    def test_a_busy_package_manager_is_refused(self):
        with mock.patch.object(check, 'PACKAGE_LOCKS', ('a', 'b', 'c')), \
                mock.patch.object(check, '_record_lock_free', side_effect=[True, False, True]):
            with self.assertRaises(check.Busy):
                check.start()
        self.assertEqual(check._jobs, {})
        self.assertFalse(flock_held(self.lock))
        self.assertFalse(check.running())

    def test_success_counts_again_and_publishes(self):
        published = []
        job_id, popen = self.run_job(0, FETCHED, on_refresh=published.append)
        result = check.get(job_id)
        self.assertEqual(result['state'], 'done')
        self.assertIsNone(result['error'])
        self.assertEqual(result['count'], 2)
        self.assertEqual([p['name'] for p in result['packages']], ['bsdutils', 'kpartx'])
        self.assertEqual(published, [result['packages']])
        # The plan was taken again from the refreshed lists, not served from the cache.
        self.assertEqual(apt_plan._cache['result'].stdout, PLAN)
        command = popen.call_args
        self.assertEqual(command.args[0], ['apt-get', 'update'])
        self.assertEqual(command.kwargs['env']['DEBIAN_FRONTEND'], 'noninteractive')
        self.assertEqual(command.kwargs['env']['LC_ALL'], 'C')
        self.assertIs(command.kwargs['stdin'], subprocess.DEVNULL)
        self.assertIs(command.kwargs['close_fds'], True)
        # Finished jobs no longer block a new check.
        self.assertTrue(check.start())

    def test_unreachable_repositories_fail_with_a_short_reason(self):
        published = []
        job_id, _ = self.run_job(0, UNREACHABLE, on_refresh=published.append)
        result = check.get(job_id)
        self.assertEqual(result['state'], 'failed')
        self.assertTrue(result['error'].startswith('Some repositories could not be reached'))
        self.assertIn('deb.debian.org', result['error'])
        self.assertNotIn('count', result)
        # The lists that did refresh still reach the count.
        self.assertEqual(len(published), 1)

    def test_a_non_zero_exit_fails(self):
        job_id, _ = self.run_job(100, 'E: The repository is not signed.\n')
        result = check.get(job_id)
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['error'], 'The repository is not signed.')

    def test_harmless_warnings_are_not_failures(self):
        job_id, _ = self.run_job(0, HARMLESS)
        self.assertEqual(check.get(job_id)['state'], 'done')

    def test_a_timeout_stops_the_refresh(self):
        job_id = check.start()
        process = mock.Mock(pid=4242)
        process.communicate.side_effect = [subprocess.TimeoutExpired('apt-get', check.TIMEOUT), ('', None)]
        with mock.patch.object(check.subprocess, 'Popen', return_value=process), \
                mock.patch.object(check.os, 'killpg') as killpg, \
                mock.patch.object(apt_plan.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, PLAN, '')):
            HeldThread.started.pop().run()
        killpg.assert_called_with(4242, check.signal.SIGTERM)
        self.assertEqual(process.communicate.call_args_list[0].kwargs['timeout'], check.TIMEOUT)
        result = check.get(job_id)
        self.assertEqual(result['state'], 'failed')
        self.assertIn('did not answer in time', result['error'])

    def test_unknown_job(self):
        self.assertIsNone(check.get('missing'))

    def test_the_host_update_lock_is_held_while_apt_get_update_runs(self):
        check.start()
        fd = HeldThread.started[0].args[2]
        self.assertTrue(flock_held(self.lock))
        self.assertTrue(check.running())
        self.assertFalse(os.get_inheritable(fd))
        self.assertEqual(self.lock.stat().st_mode & 0o777, 0o600)
        seen = []

        def popen(*args, **kwargs):
            seen.append((flock_held(self.lock), check.running()))
            return FakeProcess(0, FETCHED)

        with mock.patch.object(check.subprocess, 'Popen', side_effect=popen), \
                mock.patch.object(apt_plan.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, PLAN, '')):
            HeldThread.started.pop().run()
        self.assertEqual(seen, [(True, True)])

    def assert_released(self):
        self.assertFalse(flock_held(self.lock))
        self.assertFalse(check.running())

    def test_the_lock_is_released_after_success(self):
        job_id, _ = self.run_job(0, FETCHED)
        self.assertEqual(check.get(job_id)['state'], 'done')
        self.assert_released()

    def test_the_lock_is_released_after_a_failure(self):
        job_id, _ = self.run_job(100, 'E: The repository is not signed.\n')
        self.assertEqual(check.get(job_id)['state'], 'failed')
        self.assert_released()

    def test_the_lock_is_released_when_apt_get_cannot_start(self):
        job_id = check.start()
        with mock.patch.object(check.subprocess, 'Popen', side_effect=RuntimeError('boom')), \
                mock.patch.object(apt_plan.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, PLAN, '')):
            HeldThread.started.pop().run()
        self.assertEqual(check.get(job_id)['state'], 'failed')
        self.assert_released()

    def test_the_lock_is_released_after_a_timeout(self):
        job_id = check.start()
        process = mock.Mock(pid=4242)
        process.communicate.side_effect = [subprocess.TimeoutExpired('apt-get', check.TIMEOUT), ('', None)]
        with mock.patch.object(check.subprocess, 'Popen', return_value=process), \
                mock.patch.object(check.os, 'killpg'), \
                mock.patch.object(apt_plan.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, PLAN, '')):
            HeldThread.started.pop().run()
        self.assertEqual(check.get(job_id)['state'], 'failed')
        self.assert_released()

    def test_a_held_host_update_lock_refuses_the_check(self):
        holder = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        with self.assertRaises(check.Busy):
            check.start()
        self.assertEqual(check._jobs, {})
        self.assertEqual(HeldThread.started, [])
        self.assertFalse(check.running())

    def test_a_running_host_update_job_refuses_the_check(self):
        jobs._jobs['update'] = types.SimpleNamespace(state='running')
        with self.assertRaises(check.Busy):
            check.start()
        self.assertEqual(check._jobs, {})
        self.assert_released()

    def test_a_linked_lock_file_is_refused(self):
        os.symlink(self.folder / 'elsewhere', self.lock)
        with self.assertRaises(check.Busy):
            check.start()
        self.assertFalse((self.folder / 'elsewhere').exists())
        self.assertFalse(check.running())


class HostUpdates(LockedTest):
    """A host update is refused while Check now refreshes the lists."""
    def setUp(self):
        super().setUp()
        script = Path(os.path.realpath(self.folder)) / 'update.sh'
        script.write_text('exit 0\n')
        patcher = mock.patch.object(jobs, 'update_script', return_value=str(script))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.script = script

    def test_a_host_update_is_refused_while_a_check_runs(self):
        with mock.patch.object(check.threading, 'Thread', new=HeldThread):
            check.start()
        with mock.patch.object(jobs.threading, 'Thread') as thread, \
                mock.patch.object(jobs.subprocess, 'Popen') as spawn:
            with self.assertRaises(jobs.JobConflict) as refused:
                jobs.start('update-1', mock.Mock())
            thread.assert_not_called()
            spawn.assert_not_called()
        self.assertEqual(str(refused.exception), 'A package list check is running; try again when it finishes')
        self.assertEqual(jobs._jobs, {})

    def test_a_host_update_starts_once_the_check_released_the_lock(self):
        with mock.patch.object(check.threading, 'Thread', new=HeldThread):
            check.start()
        self.release_held()
        with mock.patch.object(jobs.HostUpdateJob, 'launch') as launch:
            job = jobs.start('update-2', mock.Mock())
        launch.assert_called_once_with()
        self.assertIs(jobs._jobs['update-2'], job)

    def test_the_legacy_update_action_is_refused_while_a_check_runs(self):
        nodes = [n for n in ast.parse((SCRIPTS / 'flask_server.py').read_text()).body
                 if isinstance(n, ast.FunctionDef) and n.name == 'api_system_pve_update_run']
        app = Flask(__name__)
        run = mock.Mock(return_value=(True, None))
        scope = dict(app=app, require_admin_scope=lambda fn: fn, os=os, jsonify=jsonify,
                     _PVE_UPDATE_SCRIPT=str(self.script), _action_run=run,
                     _action_state=mock.Mock(return_value={'state': 'running'}))
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'pve-update', 'exec'), scope)
        check._refreshing.set()
        response = app.test_client().post('/api/system/pve-update/run')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json['error'], jobs.CHECK_RUNNING)
        run.assert_not_called()
        check._refreshing.clear()
        self.assertEqual(app.test_client().post('/api/system/pve-update/run').status_code, 202)
        run.assert_called_once()

    def test_failure_reasons(self):
        self.assertIsNone(check.failure(0, FETCHED))
        self.assertEqual(check.failure(100, 'E: Could not get lock /var/lib/apt/lists/lock. It is held by process 1\n'),
                         'Package lists are locked by another operation')
        self.assertEqual(check.failure(100, ''), 'apt-get update failed (exit 100)')
        self.assertLessEqual(len(check.failure(0, 'W: Failed to fetch ' + 'x' * 1000)), 300)


class Locks(LockedTest):
    def test_free_locks_and_missing_files(self):
        fd = check._take_host_update_lock()
        try:
            self.assertTrue(flock_held(self.lock))
        finally:
            os.close(fd)
        self.assertFalse(flock_held(self.lock))

    def test_a_held_record_lock_is_busy_and_keeps_nothing(self):
        with mock.patch.object(check, 'PACKAGE_LOCKS', ('a', 'b', 'c')), \
                mock.patch.object(check, '_record_lock_free', side_effect=[True, False, True]):
            with self.assertRaises(check.Busy):
                check._take_host_update_lock()
        self.assertFalse(flock_held(self.lock))

    def test_a_lock_that_is_not_a_file_is_busy(self):
        self.lock.mkdir()
        with self.assertRaises(check.Busy):
            check._take_host_update_lock()


def load_routes(scope):
    names = {'_publish_refreshed_updates', 'api_system_updates_refresh_check',
             'api_system_updates_refresh_check_status'}
    nodes = [n for n in ast.parse((SCRIPTS / 'flask_server.py').read_text()).body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    assert len(nodes) == 3
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'routes', 'exec'), scope)


class Routes(unittest.TestCase):
    def setUp(self):
        check._jobs.clear()
        self.addCleanup(check._jobs.clear)
        self.app = Flask(__name__)
        self.cache = {'available_updates': 9, 'available_updates_list': [{'name': 'stale'}]}
        self.scope = {'app': self.app, 'jsonify': jsonify, 'require_auth': lambda fn: fn,
                      '_system_info_cache': self.cache}
        load_routes(self.scope)
        self.client = self.app.test_client()

    def test_start_returns_202_and_a_job_id(self):
        with mock.patch.object(check, 'start', return_value='abc') as start:
            response = self.client.post('/api/system/updates/refresh-check')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json, {'job_id': 'abc'})
        self.assertIs(start.call_args.kwargs['on_refresh'], self.scope['_publish_refreshed_updates'])

    def test_a_running_check_answers_429_with_retry_after(self):
        with mock.patch.object(check, 'start', side_effect=check.Running()):
            response = self.client.post('/api/system/updates/refresh-check')
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Retry-After'], str(check.RETRY_AFTER))

    def test_a_locked_package_manager_answers_409(self):
        with mock.patch.object(check, 'start', side_effect=check.Busy()):
            response = self.client.post('/api/system/updates/refresh-check')
        self.assertEqual(response.status_code, 409)
        self.assertIn('error', response.json)

    def test_status_and_unknown_job(self):
        check._jobs['run'] = dict(state='done', error=None, count=1, packages=[{'name': 'kpartx'}], created=0)
        response = self.client.get('/api/system/updates/refresh-check/run')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {'state': 'done', 'error': None, 'count': 1, 'packages': [{'name': 'kpartx'}]})
        self.assertEqual(self.client.get('/api/system/updates/refresh-check/missing').status_code, 404)

    def monitor(self, snapshot=None, fresh=None):
        times = {'updates_check': 1, 'cpu_check': 1}
        results = {'updates_check': {'status': 'INFO'}, 'cpu_check': {}}
        if snapshot is not None:
            times['_bg_detailed'] = 1234.5
            results['_bg_detailed'] = snapshot
        monitor = types.SimpleNamespace(last_check_times=times, cached_results=results)
        seen = []

        def check_updates():
            seen.append(('updates_check' in times, 'updates_check' in results))
            return fresh
        monitor._check_updates = check_updates
        module = types.ModuleType('health_monitor')
        module.health_monitor = monitor
        return module, seen

    def test_publishing_invalidates_every_holder_of_the_count(self):
        module, seen = self.monitor(fresh={'status': 'INFO', 'count': 1})
        with mock.patch.dict(sys.modules, {'health_monitor': module}):
            self.scope['_publish_refreshed_updates']([{'name': 'kpartx'}])
        monitor = module.health_monitor
        self.assertEqual(self.cache['available_updates'], 1)
        self.assertEqual(self.cache['available_updates_list'], [{'name': 'kpartx'}])
        # The updates check ran once, after its cache was cleared.
        self.assertEqual(seen, [(False, False)])
        self.assertNotIn('_bg_detailed', monitor.cached_results)
        self.assertIn('cpu_check', monitor.last_check_times)

    def test_publishing_updates_the_health_snapshot_but_not_its_date(self):
        snapshot = {'timestamp': 'then', 'overall': 'OK', 'summary': 'All systems operational',
                    'details': {'cpu': {'status': 'OK'}, 'updates': {'status': 'INFO', 'count': 9}}}
        fresh = {'status': 'INFO', 'count': 1}
        module, _ = self.monitor(snapshot, fresh)
        with mock.patch.dict(sys.modules, {'health_monitor': module}):
            self.scope['_publish_refreshed_updates']([{'name': 'kpartx'}])
        monitor = module.health_monitor
        self.assertEqual(monitor.cached_results['_bg_detailed']['details']['updates'], fresh)
        self.assertEqual(monitor.cached_results['_bg_detailed']['details']['cpu'], {'status': 'OK'})
        self.assertEqual(monitor.cached_results['_bg_detailed']['timestamp'], 'then')
        self.assertEqual(monitor.last_check_times['_bg_detailed'], 1234.5)

    def test_a_failed_updates_check_keeps_the_snapshot(self):
        snapshot = {'timestamp': 'then', 'details': {'updates': {'status': 'INFO', 'count': 9}}}
        module, _ = self.monitor(snapshot)
        module.health_monitor._check_updates = mock.Mock(side_effect=RuntimeError('apt'))
        with mock.patch.dict(sys.modules, {'health_monitor': module}):
            self.scope['_publish_refreshed_updates']([{'name': 'kpartx'}])
        self.assertEqual(self.cache['available_updates'], 1)
        self.assertEqual(module.health_monitor.cached_results['_bg_detailed']['details']['updates']['count'], 9)
        self.assertEqual(module.health_monitor.last_check_times['_bg_detailed'], 1234.5)


class Wiring(unittest.TestCase):
    def test_permissions_match_the_host_update(self):
        need = permissions.required('/api/system/pve-update', 'POST')
        self.assertEqual(need, 'update')
        self.assertEqual(permissions.required('/api/system/updates/refresh-check', 'POST'), need)
        self.assertEqual(permissions.required('/api/system/updates/refresh-check/<job_id>', 'GET'), need)
        self.assertFalse(permissions.allows(permissions.permissions_of('observer'), need))

    def test_the_module_ships_in_the_appimage(self):
        self.assertIn('cp "$SCRIPT_DIR/host_updates_check.py"', (SCRIPTS / 'build_appimage.sh').read_text())


if __name__ == '__main__':
    unittest.main()
