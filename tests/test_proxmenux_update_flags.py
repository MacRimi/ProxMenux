"""The ProxMenux update flags in config.json follow the installed channel."""
import ast
import sys
import copy
import json
import os
import shutil
import tempfile
import time
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'AppImage/scripts'
sys.path.insert(0, str(SCRIPTS))
import proxmenux_version_status as versions


def check_updates(namespace):
    tree = ast.parse((SCRIPTS / 'notification_events.py').read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'PollingCollector')
    node = copy.deepcopy(next(n for n in cls.body
                              if isinstance(n, ast.FunctionDef) and n.name == '_check_proxmenux_updates'))
    node.decorator_list = []
    module = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
    exec(compile(module, 'notification_events.py', 'exec'), namespace)
    return namespace['_check_proxmenux_updates']


class UpdateFlags(unittest.TestCase):
    def run_check(self, beta_installed, remote, prefs=None):
        versions._cache.clear()
        self.addCleanup(versions._cache.clear)
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        config = folder / 'config.json'
        config.write_text(json.dumps({'update_available': {
            'stable': False, 'stable_version': '', 'beta': True, 'beta_version': '1.3.0.1'}}))
        (folder / 'version.txt').write_text('1.3.1\n')
        if beta_installed:
            (folder / 'beta_version.txt').write_text('1.3.1.1\n')

        root = mock.patch.object(versions, 'ROOT', folder)
        root.start()
        self.addCleanup(root.stop)
        if prefs:
            versions.save_preferences(dict(versions.preferences(), expected=dict.fromkeys(prefs, False), **prefs))

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size):
                return self.body

        check = check_updates({'os': os, 'json': json, 'time': time, 'Path': Path, 'urllib': urllib,
                               'NotificationEvent': lambda *a, **k: (a, k)})
        collector = types.SimpleNamespace(
            PROXMENUX_VERSION_FILE=str(folder / 'version.txt'),
            PROXMENUX_BETA_VERSION_FILE=str(folder / 'beta_version.txt'),
            REPO_MAIN_VERSION_URL='https://example.invalid/version.txt',
            REPO_DEVELOP_VERSION_URL='https://example.invalid/beta_version.txt',
            _notified_proxmenux_version=None, _notified_proxmenux_beta_version='1.3.0.1',
            _last_proxmenux_check=0, UPDATE_CHECK_INTERVAL=86400,
            _hostname='pve', _queue=mock.Mock())
        with mock.patch.object(urllib.request, 'urlopen',
                               lambda request, timeout=None: Response(
                                   remote[request.full_url.rsplit('/', 1)[-1]].encode())):
            check(collector)
        return json.loads(config.read_text())['update_available'], collector

    def test_a_host_that_left_the_beta_has_no_beta_update_pending(self):
        flags, collector = self.run_check(False, {'version.txt': '1.3.1', 'beta_version.txt': '1.3.1.1'})
        self.assertEqual((flags['beta'], flags['beta_version']), (False, ''))
        self.assertIsNone(collector._notified_proxmenux_beta_version)
        self.assertEqual((flags['stable'], flags['stable_version']), (False, ''))

    def test_a_beta_host_still_sees_a_newer_beta(self):
        flags, _ = self.run_check(True, {'version.txt': '1.3.1', 'beta_version.txt': '1.3.1.2'})
        self.assertEqual((flags['beta'], flags['beta_version']), (True, '1.3.1.2'))


    def test_independent_beta_opt_in_and_visibility(self):
        for show in (False, True):
            for notify in (False, True):
                with self.subTest(show=show, notify=notify):
                    flags, c = self.run_check(False, {'version.txt': '1.3.1', 'beta_version.txt': '1.3.2'},
                                              dict(show_all_channels=show, notify_beta=notify))
                    self.assertEqual(flags['beta'], show)
                    self.assertEqual(c._queue.put.call_count, int(notify))
                    if notify:
                        self.assertEqual(c._queue.put.call_args.args[0][0][2]['new_version'], '1.3.2 (Beta)')

    def test_simultaneous_updates_have_separate_dedup_keys(self):
        _, collector = self.run_check(True, {'version.txt': '1.3.2', 'beta_version.txt': '1.3.2.1'})
        self.assertEqual([call.args[0][1]['entity_id'] for call in collector._queue.put.call_args_list],
                         ['stable', 'beta'])

    def test_channel_defaults_and_stale_settings(self):
        self.run_check(True, {'version.txt': '1.3.1', 'beta_version.txt': '1.3.1.1'})
        beta = versions.preferences()
        self.assertTrue(beta['show_all_channels'] and beta['notify_beta'])
        with self.assertRaises(ValueError):
            versions.save_preferences(dict(beta, show_all_channels=False, expected=dict(show_all_channels=True, notify_beta=True)))
        versions.save_preferences(dict(beta, notify_beta=False, expected=dict(show_all_channels=True, notify_beta=True)))
        (versions.ROOT / 'beta_version.txt').unlink()
        stable = versions.preferences()
        self.assertFalse(stable['show_all_channels'] or stable['notify_beta'])
        for bad in (beta, {}, None, dict(stable, notify_beta='false'), dict(stable, extra=True)):
            with self.assertRaises(ValueError):
                versions.save_preferences(bad)

    def test_failed_beta_probe_does_not_hide_stable_update(self):
        flags, c = self.run_check(True, {'version.txt': '1.4.0', 'beta_version.txt': 'unavailable'})
        self.assertTrue(flags['stable'])
        self.assertFalse(flags['beta'])
        self.assertEqual(c._queue.put.call_count, 1)


if __name__ == '__main__':
    unittest.main()
