"""Health signals read from what the kernel exposes: missing modules, supply
voltage alarms and kernel lines, interfaces psutil leaves out and the
firewall backend."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from health_fixture_modules import load_health_modules  # noqa: E402
import hardware_monitor  # noqa: E402
import net_if_status  # noqa: E402
import proxmox_known_errors  # noqa: E402
import security_manager  # noqa: E402

FIREWALL_LINE = ('Dec 16 10:00:01 pi5 pve-firewall[1341]: status update error: modprobe: FATAL: '
                 'Module ip_tables not found in directory /lib/modules/6.18.65+rpt-rpi-v8')


def setUpModule():
    global health_monitor, notification_events
    temporary = tempfile.TemporaryDirectory(prefix='hardware-signals-')
    unittest.addModuleCleanup(temporary.cleanup)
    health_monitor, notification_events, _ = load_health_modules(temporary.name)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class LogSeverity(unittest.TestCase):
    def classify(self, line):
        return health_monitor.HealthMonitor._classify_log_severity(health_monitor.health_monitor, line)

    def test_a_missing_legacy_netfilter_module_is_a_warning(self):
        self.assertEqual(self.classify(FIREWALL_LINE), 'WARNING')
        self.assertEqual(self.classify('fail2ban[300]: modprobe: FATAL: Module ebtables not found'), 'WARNING')

    def test_other_missing_modules_and_real_fatal_errors_stay_critical(self):
        self.assertEqual(self.classify('zfs-import: modprobe: FATAL: Module zfs not found in directory /lib/modules/x'), 'CRITICAL')
        self.assertEqual(self.classify('systemd-modules-load[300]: modprobe: FATAL: Module nvidia not found'), 'CRITICAL')
        self.assertEqual(self.classify('systemd-modules-load[300]: modprobe: FATAL: Module vfio_pci not found'), 'CRITICAL')
        self.assertEqual(self.classify('kernel: Kernel panic - not syncing: Fatal exception'), 'CRITICAL')
        self.assertEqual(self.classify('pvedaemon[12]: fatal: could not read cluster config'), 'CRITICAL')

    def test_the_firewall_lines_are_a_known_error(self):
        monitor = health_monitor.health_monitor
        for line in (FIREWALL_LINE,
                     'pve-firewall[1341]: status update error: modprobe: FATAL: Module ip6_tables not found in directory /lib/modules/x',
                     "pve-firewall[1341]: status update error: The kernel doesn't support the ebtables 'filter' table.",
                     "pve-firewall[1341]: status update error: ip6tables-restore v1.8.11 (legacy): can't initialize ip6tables table `filter'"):
            known = monitor._known_log_error(line)
            self.assertIsNotNone(known, line)
            text = monitor._describe_known_log_error(line, known)
            self.assertIn('update-alternatives', text)
            self.assertIn('nftables', text)
        self.assertIsNone(monitor._known_log_error('pvedaemon[12]: worker exited'))
        # Other iptables-legacy users are not pve-firewall
        self.assertIsNone(monitor._known_log_error(
            'fail2ban-server[880]: modprobe: FATAL: Module ip_tables not found in directory /lib/modules/x'))

    def test_the_ai_context_explains_the_firewall_error_of_a_log_event(self):
        known = proxmox_known_errors.find_matching_error(FIREWALL_LINE, category='logs')
        self.assertEqual(known['severity'], 'warning')
        self.assertIn('ip6tables', known['solution'])
        self.assertIn('ebtables-nft', proxmox_known_errors.get_error_context(FIREWALL_LINE, category='logs',
                                                                             detail_level='detailed'))


class LogAlertDedupe(unittest.TestCase):
    """One cause, one alert: a pattern reported as a critical or known error
    is not reported again by the cascade, spike or persistence detectors."""

    def setUp(self):
        self.monitor = health_monitor.health_monitor
        saved = dict(self.monitor.persistent_log_patterns)
        self.monitor.persistent_log_patterns.clear()
        self.addCleanup(self.monitor.persistent_log_patterns.update, saved)
        self.addCleanup(self.monitor.persistent_log_patterns.clear)

    def run_log_check(self, lines, previous_checks=0):
        monitor = self.monitor
        if previous_checks:
            # The same pattern seen in earlier checks for 20 minutes.
            pattern = monitor._normalize_log_pattern(lines[0])
            now = health_monitor.time.time()
            monitor.persistent_log_patterns[pattern] = {
                'count': 30 * previous_checks, 'checks': previous_checks,
                'first_seen': now - 1200, 'last_seen': now - 300, 'sample': lines[0]}
        monitor.last_check_times.pop('logs_analysis', None)
        recorder = mock.MagicMock()
        recorder.is_error_active.return_value = False
        journal = mock.Mock(returncode=0, stdout='\n'.join(lines) + '\n', stderr='')
        with mock.patch.object(health_monitor.subprocess, 'run', return_value=journal), \
                mock.patch.object(health_monitor, 'health_persistence', recorder):
            result = monitor._check_logs_with_persistence()
        monitor.last_check_times.pop('logs_analysis', None)
        recorded = {c.kwargs['error_key']: c.kwargs for c in recorder.record_error.call_args_list}
        return result, recorded

    @staticmethod
    def repeated(text, count=30):
        return [f'Dec 16 10:{i // 6:02d}:{i % 6 * 10:02d} pi5 {text}' for i in range(count)]

    def test_a_repeating_known_error_is_one_warning_with_its_fix(self):
        lines = self.repeated('pve-firewall[1341]: status update error: modprobe: FATAL: '
                              'Module ip_tables not found in directory /lib/modules/6.18.65+rpt-rpi-v8')
        result, recorded = self.run_log_check(lines, previous_checks=3)
        self.assertEqual(sorted(recorded), ['log_known_errors'])
        self.assertEqual(recorded['log_known_errors']['severity'], 'WARNING')
        self.assertIn('update-alternatives', recorded['log_known_errors']['reason'])
        self.assertIn('Module ip_tables not found', recorded['log_known_errors']['reason'])
        checks = result['checks']
        self.assertEqual(checks['log_known_errors']['status'], 'WARNING')
        for key in ('log_critical_errors', 'log_error_cascade', 'log_error_spike', 'log_persistent_errors'):
            self.assertEqual(checks[key]['status'], 'OK', key)
        self.assertEqual(result['status'], 'WARNING')

    def test_a_repeating_critical_error_is_not_also_a_cascade_or_persistent(self):
        lines = self.repeated('pvedaemon[1200]: fatal: could not read cluster config')
        result, recorded = self.run_log_check(lines, previous_checks=3)
        self.assertIn('log_critical_errors', recorded)
        self.assertFalse({'log_error_cascade', 'log_persistent_errors'} & set(recorded))
        self.assertFalse([key for key in recorded if key.startswith('log_persistent_')])
        self.assertNotIn('log_known_errors', result['checks'])

    def test_an_unclassified_repetition_still_raises_its_own_alerts(self):
        lines = self.repeated('systemd[1]: Failed to start backup-sync.service')
        result, recorded = self.run_log_check(lines, previous_checks=3)
        self.assertIn('log_error_cascade', recorded)
        self.assertIn('log_persistent_errors', recorded)
        self.assertEqual(result['checks']['log_error_cascade']['status'], 'WARNING')
        self.assertEqual(result['checks']['log_persistent_errors']['status'], 'WARNING')


class SupplyLogEvent(unittest.TestCase):
    LINE = 'Dec 16 10:00:01 pi5 kernel: hwmon hwmon2: Undervoltage detected!'

    def run_log_check(self, lines):
        monitor = health_monitor.health_monitor
        monitor.last_check_times.pop('logs_analysis', None)
        recorder = mock.MagicMock()
        recorder.get_error_by_key.return_value = None
        recorder.is_error_active.return_value = False
        recorder.is_error_acknowledged.return_value = False
        journal = mock.Mock(returncode=0, stdout='\n'.join(lines) + '\n', stderr='')
        with mock.patch.object(health_monitor.subprocess, 'run', return_value=journal), \
                mock.patch.object(health_monitor, 'health_persistence', recorder):
            monitor._check_logs_with_persistence()
        monitor.last_check_times.pop('logs_analysis', None)
        return [c.kwargs for c in recorder.record_error.call_args_list
                if c.kwargs.get('error_key') == health_monitor.HealthMonitor.SUPPLY_VOLTAGE_ERROR_KEY]

    def test_a_single_kernel_line_raises_the_supply_warning(self):
        recorded = self.run_log_check([self.LINE])
        self.assertEqual(len(recorded), 1)
        self.assertEqual((recorded[0]['severity'], recorded[0]['category']), ('WARNING', 'temperature'))
        self.assertEqual(recorded[0]['reason'], 'Undervoltage detected in the kernel log (Dec 16 10:00:01)')
        self.assertEqual(self.run_log_check(['Dec 16 10:00:01 pi5 kernel: hwmon hwmon2: Voltage normalised']), [])

    def test_the_line_is_not_also_a_log_pattern(self):
        classify = health_monitor.HealthMonitor._classify_log_severity
        self.assertIsNone(classify(health_monitor.health_monitor, self.LINE))


class SupplyVoltage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def chip(self, index, name, **files):
        base = self.root / f'hwmon{index}'
        write(base / 'name', name + '\n')
        for entry, value in files.items():
            write(base / entry, f'{value}\n')

    def test_alarm_only_channel_reports_its_state(self):
        self.chip(0, 'cpu_thermal', temp1_input=50000)
        self.chip(2, 'rpi_volt', in0_lcrit_alarm=0)
        status = hardware_monitor.get_supply_voltage_status(str(self.root))
        self.assertEqual(status['state'], 'ok')
        self.assertEqual([(s['chip'], s['channel'], s['alarm']) for s in status['sources']], [('rpi_volt', 'in0', 'lcrit')])
        write(self.root / 'hwmon2' / 'in0_lcrit_alarm', '1\n')
        self.assertEqual(hardware_monitor.get_supply_voltage_status(str(self.root))['state'], 'undervoltage')

    def test_alarms_of_measured_channels_and_temperature_alarms_are_not_supply_alarms(self):
        # Super I/O voltage alarms use board defaults and often fire with no fault.
        self.chip(0, 'nct6798', in0_input=1000, in0_alarm=1, in0_min_alarm=1, in1_input=3300, in1_crit_alarm=1)
        self.chip(1, 'coretemp', temp1_input=60000, temp1_crit_alarm=0)
        self.chip(2, 'nvme', temp1_alarm=1)
        self.assertIsNone(hardware_monitor.get_supply_voltage_status(str(self.root)))
        self.assertIsNone(hardware_monitor.get_supply_voltage_status(str(self.root / 'missing')))

    def test_a_high_limit_alarm_is_overvoltage(self):
        self.chip(0, 'bmc', in3_crit_alarm=1, in3_label='12V')
        status = hardware_monitor.get_supply_voltage_status(str(self.root))
        self.assertEqual((status['state'], status['sources'][0]['label']), ('overvoltage', '12V'))

    def check(self, supply, active=None):
        recorder = mock.Mock()
        recorder.get_error_by_key.return_value = active
        with mock.patch.object(hardware_monitor, 'get_supply_voltage_status', return_value=supply), \
                mock.patch.object(health_monitor, 'health_persistence', recorder):
            result = health_monitor.HealthMonitor._check_supply_voltage(health_monitor.health_monitor)
        return result, recorder

    SOURCE = {'chip': 'rpi_volt', 'channel': 'in0', 'label': '', 'alarm': 'lcrit', 'active': True}

    def active(self, minutes_ago, reason='Power supply undervoltage detected (rpi_volt in0)'):
        seen = health_monitor.datetime.now() - health_monitor.timedelta(minutes=minutes_ago)
        return {'reason': reason, 'last_seen': seen.isoformat()}

    def test_health_warns_while_the_alarm_is_set(self):
        result, recorder = self.check({'state': 'undervoltage', 'sources': [self.SOURCE, dict(self.SOURCE, alarm='min')]})
        self.assertEqual(result['status'], 'WARNING')
        self.assertEqual(result['detail'], 'Power supply undervoltage detected (rpi_volt in0)')
        self.assertTrue(result['dismissable'])
        kwargs = recorder.record_error.call_args.kwargs
        self.assertEqual((kwargs['error_key'], kwargs['severity'], kwargs['category']),
                         (result['error_key'], 'WARNING', 'temperature'))
        self.assertEqual(self.check(None)[0], None)

    def test_a_clear_alarm_keeps_the_warning_for_the_hold_time(self):
        clear = {'state': 'ok', 'sources': [dict(self.SOURCE, active=False)]}
        result, recorder = self.check(clear, active=self.active(2))
        self.assertEqual((result['status'], result['detail']),
                         ('WARNING', 'Power supply undervoltage detected (rpi_volt in0)'))
        recorder.resolve_error.assert_not_called()
        recorder.record_error.assert_not_called()
        result, recorder = self.check(clear, active=self.active(20))
        self.assertEqual(result['status'], 'OK')
        recorder.resolve_error.assert_called_once()
        self.assertEqual(self.check(clear)[0]['status'], 'OK')

    def test_a_kernel_log_event_without_an_alarm_is_held_then_cleared(self):
        reason = 'Undervoltage detected in the kernel log (Dec 16 10:00:01)'
        result, _ = self.check(None, active=self.active(1, reason))
        self.assertEqual((result['status'], result['detail']), ('WARNING', reason))
        result, recorder = self.check(None, active=self.active(16, reason))
        self.assertIsNone(result)
        recorder.resolve_error.assert_called_once()

    def test_the_alarm_is_notified_as_a_system_problem(self):
        collector = notification_events.PollingCollector.__new__(notification_events.PollingCollector)
        key = health_monitor.HealthMonitor.SUPPLY_VOLTAGE_ERROR_KEY
        self.assertEqual(key, hardware_monitor.SUPPLY_VOLTAGE_ERROR_KEY)
        self.assertEqual(notification_events.SUPPLY_VOLTAGE_ERROR_KEY, key)
        self.assertEqual(collector._alert_event_type('temperature', key), 'system_problem')
        self.assertEqual(collector._alert_event_type('temperature', 'cpu_temperature'), 'temp_high')


class InterfaceStats(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        # Real sysfs values: flags never carry RUNNING (0x40).
        for name, flags, extra in (('eth0', '0x1003', {'speed': '1000', 'duplex': 'full', 'operstate': 'up', 'carrier': '1'}),
                                   ('eth1', '0x1002', {'operstate': 'down'}),
                                   ('eth2', '0x1003', {'operstate': 'down', 'carrier': '0'}),
                                   ('vmbr0', '0x1003', {'operstate': 'unknown'})):
            write(self.root / name / 'flags', flags + '\n')
            write(self.root / name / 'mtu', '1500\n')
            for entry, value in extra.items():
                write(self.root / name / entry, value + '\n')
        write(self.root / 'bonding_masters', '\n')

    def stats(self, psutil_stats):
        fake = SimpleNamespace(net_if_stats=lambda: dict(psutil_stats))
        with mock.patch.dict(sys.modules, {'psutil': fake}):
            return net_if_status.net_if_stats(str(self.root))

    def test_an_interface_psutil_omits_is_read_from_sysfs_as_down(self):
        eth0 = SimpleNamespace(isup=True, duplex=2, speed=1000, mtu=1500, flags='up,running')
        stats = self.stats({'eth0': eth0, 'vmbr0': eth0})
        self.assertIs(stats['eth0'], eth0)
        self.assertEqual(sorted(stats), ['eth0', 'eth1', 'eth2', 'vmbr0'])
        self.assertEqual((stats['eth1'].isup, stats['eth1'].speed, stats['eth1'].duplex, stats['eth1'].mtu),
                         (False, 0, 0, 1500))

    def test_sysfs_values_match_psutil_meaning(self):
        eth0 = net_if_status.sysfs_if_stats('eth0', str(self.root))
        self.assertEqual((eth0.isup, eth0.speed, eth0.duplex), (True, 1000, 2))
        self.assertEqual(eth0.flags, 'up,broadcast,running,multicast')
        eth2 = net_if_status.sysfs_if_stats('eth2', str(self.root))
        self.assertEqual((eth2.isup, eth2.flags), (False, 'up,broadcast,multicast'))
        self.assertTrue(net_if_status.sysfs_if_stats('vmbr0', str(self.root)).isup)
        self.assertIsNone(net_if_status.sysfs_if_stats('bonding_masters', str(self.root)))

    def test_every_view_reads_the_shared_helper(self):
        for name, needle in (('flask_server.py', 'net_if_status.net_if_stats()'),
                             ('health_monitor.py', 'net_if_status.net_if_stats()'),
                             ('flask_health_routes.py', 'all_if_stats()'),
                             ('health_persistence.py', 'net_if_stats().keys()')):
            source = (SCRIPTS_DIR / name).read_text()
            self.assertNotIn('psutil.net_if_stats().keys()', source)
            self.assertIn(needle, source)
        server = (SCRIPTS_DIR / 'flask_server.py').read_text()
        self.assertNotIn('psutil.net_if_stats()', server)


class FirewallBackend(unittest.TestCase):
    LEGACY = {'/usr/sbin/iptables': 'xtables-legacy-multi', '/usr/sbin/ip6tables': 'xtables-legacy-multi',
              '/usr/sbin/ebtables': 'ebtables-legacy'}
    HOST_FW = '/etc/pve/local/host.fw'

    def backend(self, links=None, present=(), modprobe=(), files=None):
        links = dict(self.LEGACY if links is None else links)
        files = files or {}
        probed = []

        def run(argv):
            probed.append(argv[-1])
            return 0 if argv[-1] in modprobe else 1
        with mock.patch.object(security_manager, 'HOST_FW_DIR', '/etc/pve/local'), \
                mock.patch.object(security_manager, 'CLUSTER_FW', '/etc/pve/firewall/cluster.fw'):
            result = security_manager.get_firewall_backend(
                read=lambda path: files.get(path, ''), exists=lambda path: path in links or path in present,
                realpath=lambda path: '/usr/sbin/' + links[path], run=run)
        return result, probed

    def test_legacy_tools_without_their_modules_cannot_apply_rules(self):
        result, probed = self.backend()
        self.assertEqual(result, {'backend': 'iptables-legacy', 'usable': False, 'issue': 'missing_kernel_modules',
                                  'tools': ['iptables', 'ip6tables', 'ebtables'],
                                  'modules': ['ip_tables', 'ip6_tables', 'ebtables']})
        self.assertEqual(probed, ['ip_tables', 'ip6_tables', 'ebtables'])

    def test_switching_only_iptables_to_nft_is_not_enough(self):
        links = dict(self.LEGACY, **{'/usr/sbin/iptables': 'xtables-nft-multi'})
        result, _ = self.backend(links)
        self.assertEqual((result['backend'], result['usable'], result['tools']),
                         ('iptables-nft', False, ['ip6tables', 'ebtables']))

    def test_loaded_or_built_in_modules_keep_legacy_usable(self):
        markers = ('/sys/module/ip_tables', '/sys/module/ip6_tables', '/sys/module/ebtables')
        result, probed = self.backend(present=markers)
        self.assertEqual((result['backend'], result['usable'], result['tools']), ('iptables-legacy', True, []))
        self.assertEqual(probed, [])
        self.assertTrue(self.backend(modprobe=('ip_tables', 'ip6_tables', 'ebtables'))[0]['usable'])

    def test_disabled_ebtables_is_not_required(self):
        links = {'/usr/sbin/iptables': 'xtables-nft-multi', '/usr/sbin/ip6tables': 'xtables-nft-multi',
                 '/usr/sbin/ebtables': 'ebtables-legacy'}
        self.assertFalse(self.backend(links)[0]['usable'])
        cluster = {'/etc/pve/firewall/cluster.fw': '[OPTIONS]\nenable: 1\nebtables: 0\n'}
        self.assertTrue(self.backend(links, files=cluster)[0]['usable'])

    def test_nftables_firewall_needs_no_legacy_module(self):
        files = {self.HOST_FW: '[OPTIONS]\nenable: 1\nnftables: 1\n\n[RULES]\nIN ACCEPT -p tcp -dport 22\n'}
        result, probed = self.backend(files=files)
        self.assertEqual((result['backend'], result['usable']), ('nftables', True))
        self.assertEqual(probed, [])
        # The option counts only in [OPTIONS].
        self.assertFalse(self.backend(files={self.HOST_FW: '[RULES]\nnftables: 1\n'})[0]['usable'])

    def test_no_firewall_tools_is_not_a_problem(self):
        self.assertEqual(self.backend(links={})[0]['usable'], True)

    def test_status_reports_the_backend(self):
        def run(cmd, timeout=10):
            if cmd[:2] == ['systemctl', 'is-active']:
                return 0, 'active', ''
            return 1, '', ''
        backend = {'backend': 'iptables-legacy', 'usable': False, 'issue': 'missing_kernel_modules',
                   'tools': ['iptables'], 'modules': ['ip_tables']}
        with mock.patch.object(security_manager, '_run_cmd', side_effect=run), \
                mock.patch.object(security_manager, 'get_firewall_backend', return_value=backend), \
                mock.patch.object(security_manager, 'CLUSTER_FW', '/nonexistent/cluster.fw'), \
                mock.patch.object(security_manager, 'HOST_FW_DIR', '/nonexistent'):
            status = security_manager.get_firewall_status()
        self.assertEqual((status['backend'], status['backend_usable'], status['backend_issue'],
                          status['backend_missing_tools']),
                         ('iptables-legacy', False, 'missing_kernel_modules', ['iptables']))


if __name__ == '__main__':
    unittest.main(verbosity=2)
