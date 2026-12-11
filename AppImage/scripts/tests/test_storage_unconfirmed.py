"""An "unknown" storage status in the cluster resources is only a missing
report: the node confirms it before the Monitor calls a storage unavailable,
and a status it cannot confirm is reported only once that lasts."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from health_fixture_modules import load_health_modules  # noqa: E402

GIB = 1024 ** 3


def setUpModule():
    global health_monitor, storage_monitor
    temporary = tempfile.TemporaryDirectory(prefix='storage-unconfirmed-')
    unittest.addModuleCleanup(temporary.cleanup)
    health_monitor, _, _ = load_health_modules(temporary.name)
    with mock.patch.object(subprocess, 'run', side_effect=OSError('no Proxmox tools in the test')):
        import proxmox_storage_monitor
    storage_monitor = proxmox_storage_monitor


class NodeConfirmsUnknown(unittest.TestCase):
    def status(self, live):
        monitor = storage_monitor.ProxmoxStorageMonitor.__new__(storage_monitor.ProxmoxStorageMonitor)
        monitor._storage_status_cache = {'data': None, 'time': 0}
        monitor.configured_storages = {name: {'name': name, 'type': kind}
                                       for name, kind in (('local', 'dir'), ('nas', 'nfs'), ('pbs', 'pbs'))}
        resources = [{'node': 'pve', 'storage': name, 'plugintype': kind, 'status': 'unknown'}
                     for name, kind in (('local', 'dir'), ('nas', 'nfs'), ('pbs', 'pbs'))]
        with mock.patch.object(monitor, '_get_node_name', return_value='pve'), \
                mock.patch.object(storage_monitor.pve_mirror, 'cluster_resources_storage', return_value=resources), \
                mock.patch.object(storage_monitor, 'live_storage_status', side_effect=lambda node, name: live[name]):
            return monitor.get_storage_status()

    def test_the_node_tells_a_restart_from_a_storage_that_is_down(self):
        result = self.status({'local': {'active': 1, 'total': 100 * GIB, 'used': 40 * GIB, 'avail': 60 * GIB},
                              'nas': {'active': 0, 'total': 0, 'used': 0},
                              'pbs': None})
        available = {s['name']: s for s in result['available']}
        self.assertEqual(list(available), ['local'])
        self.assertEqual((available['local']['total'], available['local']['percent']), (100.0, 40.0))
        details = {s['name']: s['status_detail'] for s in result['unavailable']}
        self.assertEqual(details, {'nas': 'inactive', 'pbs': 'unconfirmed'})


class _Recorder:
    def __init__(self, active=()):
        self.recorded, self.cleared, self.active = [], [], list(active)

    def get_excluded_storage_names(self, check_type='health'):
        return set()

    def record_error(self, **kwargs):
        self.recorded.append((kwargs['error_key'], kwargs['severity'], kwargs['reason']))

    def get_active_errors(self, *args, **kwargs):
        return [{'category': 'storage', 'error_key': key} for key in self.active]

    def clear_error(self, key):
        self.cleared.append(key)


class UnconfirmedIsReportedOnceItLasts(unittest.TestCase):
    def check(self, owner, recorder, detail='unconfirmed'):
        storage = SimpleNamespace(
            reload_configuration=lambda: None,
            get_storage_status=lambda: {'unavailable': [{'name': 'pbs', 'type': 'pbs', 'status_detail': detail}],
                                        'available': [{'name': 'local', 'type': 'dir'}]})
        with mock.patch.object(health_monitor, 'PROXMOX_STORAGE_AVAILABLE', True), \
                mock.patch.object(health_monitor, 'proxmox_storage_monitor', storage, create=True), \
                mock.patch.object(health_monitor, 'health_persistence', recorder), \
                mock.patch.object(health_monitor, '_is_startup_health_grace', return_value=False):
            return health_monitor.HealthMonitor._check_proxmox_storage(owner)

    def owner(self):
        return SimpleNamespace(platform_type='pve', STORAGE_UNCONFIRMED_GRACE=health_monitor.HealthMonitor.STORAGE_UNCONFIRMED_GRACE)

    def test_a_status_not_confirmed_yet_is_no_outage(self):
        owner, recorder = self.owner(), _Recorder()
        result = self.check(owner, recorder)
        self.assertEqual(result['status'], 'OK')
        self.assertEqual(result['checks']['pbs']['status'], 'INFO')
        self.assertEqual(recorder.recorded, [])

    def test_it_does_not_clear_an_alert_already_raised(self):
        owner, recorder = self.owner(), _Recorder(active=['storage_unavailable_pbs'])
        self.check(owner, recorder)
        self.assertNotIn('storage_unavailable_pbs', recorder.cleared)

    def test_it_is_reported_once_it_lasts(self):
        owner, recorder = self.owner(), _Recorder()
        self.check(owner, recorder)
        owner._storage_unconfirmed_since['pbs'] = time.time() - owner.STORAGE_UNCONFIRMED_GRACE - 1
        result = self.check(owner, recorder)
        self.assertEqual(result['status'], 'CRITICAL')
        key, severity, reason = recorder.recorded[-1]
        self.assertEqual((key, severity), ('storage_unavailable_pbs', 'CRITICAL'))
        self.assertIn('has not answered its status check for 15 minutes', reason)

    def test_a_storage_the_node_says_is_down_is_reported_at_once(self):
        owner, recorder = self.owner(), _Recorder()
        result = self.check(owner, recorder, detail='inactive')
        self.assertEqual(result['status'], 'CRITICAL')
        self.assertEqual(recorder.recorded[-1][2], "Storage 'pbs' has status: inactive.")


if __name__ == '__main__':
    unittest.main()
