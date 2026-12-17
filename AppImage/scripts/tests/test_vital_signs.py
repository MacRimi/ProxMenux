"""The host's vital signs are read once and shared: CPU usage only by the
sampler, memory and temperatures through one cache, and the health checks
evaluate the sampler's readings whatever its interval."""
from collections import namedtuple
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from health_fixture_modules import load_health_modules, load_source  # noqa: E402

# The host's psutil is never used: each test gives the module a fake one.
with mock.patch.dict(sys.modules, {'psutil': ModuleType('psutil')}):
    vital_signs = load_source('vital_signs')

Times = namedtuple('Times', 'user nice system idle iowait irq softirq steal guest guest_nice')
Sensor = namedtuple('Sensor', 'label current high critical')


class FakePsutil:
    def __init__(self):
        self.times = []
        self.memory_reads = 0
        self.sensor_reads = 0
        self.sensors = {}

    def cpu_times(self):
        return self.times.pop(0)

    def cpu_percent(self, *args, **kwargs):
        raise AssertionError('psutil.cpu_percent keeps a baseline of its own')

    def virtual_memory(self):
        self.memory_reads += 1
        return SimpleNamespace(percent=40.0)

    def swap_memory(self):
        return SimpleNamespace(percent=0.0, total=0)

    def sensors_temperatures(self):
        self.sensor_reads += 1
        return self.sensors


class VitalSignsTests(unittest.TestCase):
    def setUp(self):
        self.psutil = FakePsutil()
        self.clock = [1000.0]
        for target, value in (('psutil', self.psutil), ('_readings', {}), ('_cpu_counters', None)):
            patcher = mock.patch.object(vital_signs, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(vital_signs.time, 'monotonic', lambda: self.clock[0])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_first_cpu_sample_only_sets_the_baseline(self):
        self.psutil.times.append(Times(10, 0, 10, 80, 0, 0, 0, 0, 0, 0))
        self.assertIsNone(vital_signs.sample_cpu())

    def test_cpu_use_is_the_busy_share_since_the_previous_sample(self):
        self.psutil.times += [Times(10, 0, 10, 80, 0, 0, 0, 0, 0, 0), Times(40, 10, 20, 100, 0, 5, 5, 0, 20, 0)]
        vital_signs.sample_cpu()
        self.assertEqual(vital_signs.sample_cpu(), {'value': 75.0, 'user': 50.0, 'system': 25.0})

    def test_everyone_else_reads_the_sampler_cpu_reading(self):
        self.psutil.times += [Times(0, 0, 0, 100, 0, 0, 0, 0, 0, 0), Times(50, 0, 0, 150, 0, 0, 0, 0, 0, 0)]
        vital_signs.sample_cpu()
        sampled = vital_signs.sample_cpu()
        self.clock[0] += vital_signs.CPU_INTERVAL
        self.assertEqual(vital_signs.cpu(), sampled)
        self.assertEqual(self.psutil.times, [])

    def test_memory_is_read_again_only_when_older_than_asked(self):
        vital_signs.memory(max_age=0)
        self.clock[0] += 3
        vital_signs.memory(max_age=5)
        self.assertEqual(self.psutil.memory_reads, 1)
        self.clock[0] += 3
        vital_signs.memory(max_age=5)
        self.assertEqual(self.psutil.memory_reads, 2)

    def test_the_cpu_sensor_wins_over_the_hottest_one(self):
        self.psutil.sensors = {'nvme': [Sensor('Composite', 61.0, 0, 0)],
                               'coretemp': [Sensor('Package id 0', 48.0, 0, 0)]}
        readings = vital_signs.temperatures()
        self.assertEqual(vital_signs.cpu_temperature(readings), 48.0)
        vital_signs.cpu_temperature()
        self.assertEqual(self.psutil.sensor_reads, 1)

    def test_sysfs_cpu_channels_use_kernel_numbers_and_device_paths(self):
        import glob
        import os

        with tempfile.TemporaryDirectory(prefix='cpu-hwmon-') as directory:
            hwmon = Path(directory) / 'hwmon0'
            device = Path(directory) / 'devices' / 'platform' / 'coretemp.0'
            hwmon.mkdir(parents=True)
            device.mkdir(parents=True)
            (hwmon / 'device').symlink_to(device, target_is_directory=True)
            (hwmon / 'name').write_text('coretemp')
            for number, label, value in (
                (1, 'Package id 0', 84000),
                (2, 'Core 0', 48000),
                (10, 'Core 8', 51000),
            ):
                (hwmon / f'temp{number}_input').write_text(str(value))
                (hwmon / f'temp{number}_label').write_text(label)
            def fake_glob(pattern):
                if pattern == '/sys/class/hwmon/hwmon*':
                    return [str(hwmon)]
                if pattern == str(hwmon / 'temp*_input'):
                    return [str(hwmon / f'temp{n}_input') for n in (1, 2, 10)]
                return []
            with mock.patch.object(glob, 'glob', side_effect=fake_glob):
                rows = vital_signs._read_cpu_sysfs_sensors()
            self.assertEqual([row['channel'] for row in rows], [1, 2, 10])
            self.assertIn('/devices/platform/coretemp.0::temp10::Core 8', rows[2]['sensor_id'])
            with mock.patch.object(vital_signs, '_read_cpu_sysfs_sensors', return_value=rows), \
                    mock.patch.object(vital_signs, '_get_excluded_cpu_sensor_ids',
                                      return_value={rows[0]['sensor_id']}):
                self.assertEqual(vital_signs.cpu_temperature(), 48.0)

    def test_a_host_without_sensors(self):
        with mock.patch.object(vital_signs, '_read_cpu_sysfs_sensors', return_value=[]):
            self.assertEqual(vital_signs.cpu_temperature(), 0)

    def test_a_sensor_of_another_device_is_not_the_cpu_temperature(self):
        # k10temp not loaded: the network card must not be shown instead.
        self.psutil.sensors = {'mlx5': [Sensor('', 70.0, 0, 0)], 'nvme': [Sensor('Composite', 45.0, 0, 0)]}
        readings = vital_signs.temperatures()
        self.assertEqual(vital_signs.cpu_sensor(readings), (None, 0))
        self.psutil.sensors['acpitz'] = [Sensor('', 30.0, 0, 0)]
        self.psutil.sensors['k10temp'] = [Sensor('Tctl', 52.0, 0, 0)]
        self.assertEqual(vital_signs.cpu_sensor(self.psutil.sensors), ('k10temp', 52.0))

    def test_readings_needed_to_cover_a_time(self):
        self.assertEqual(vital_signs.samples_for(125, 5), 25)
        self.assertEqual(vital_signs.samples_for(240, 30), 8)
        self.assertEqual(vital_signs.samples_for(165, 15), 11)
        self.assertEqual(vital_signs.samples_for(-120, 300), 1)


class ChecksFollowTheSamplerTests(unittest.TestCase):
    """The checks read only what the sampler recorded, so their result does
    not depend on how often they run nor on its interval."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix='vital-signs-')
        cls.addClassCleanup(temporary.cleanup)
        cls.hm, _, _ = load_health_modules(temporary.name)

    def setUp(self):
        health_monitor = self.hm
        self.monitor = health_monitor.HealthMonitor.__new__(health_monitor.HealthMonitor)
        self.monitor.cached_results, self.monitor.last_check_times = {}, {}
        self.now = health_monitor.time.time()
        for target in ('record_error', 'resolve_error'):
            patcher = mock.patch.object(health_monitor.health_persistence, target)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(health_monitor.health_persistence, 'is_error_active', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def history(self, key, value, interval, span, field='value'):
        return [{field: value, 'time': self.now - age} for age in range(span, -1, -interval)]

    def temperature(self, interval, span, value=85.0):
        self.monitor.state_history = {'cpu_temp_history': self.history('cpu_temp_history', value, interval, span)}
        with mock.patch.object(self.hm.vital_signs, 'TEMPERATURE_INTERVAL', interval):
            return self.monitor._check_cpu_temperature()

    def test_three_hot_minutes_raise_the_temperature_warning(self):
        self.assertEqual(self.temperature(15, 180)['status'], 'WARNING')

    def test_two_hot_minutes_do_not(self):
        self.assertEqual(self.temperature(15, 120)['status'], 'OK')

    def test_the_warning_follows_a_longer_interval(self):
        self.assertEqual(self.temperature(60, 180)['status'], 'WARNING')

    def test_a_reading_below_the_limit_breaks_a_hot_spell(self):
        # Hot readings for three minutes but the latest one is back to normal:
        # not a sustained high temperature, and nothing says 55°C is above 80.
        self.monitor.state_history = {'cpu_temp_history': self.history('cpu_temp_history', 85.0, 15, 180)}
        self.monitor.state_history['cpu_temp_history'][-1]['value'] = 55.0
        with mock.patch.object(self.hm.vital_signs, 'TEMPERATURE_INTERVAL', 15):
            result = self.monitor._check_cpu_temperature()
        self.assertEqual(result['status'], 'OK')
        self.hm.health_persistence.record_error.assert_not_called()

    def test_the_sampler_records_the_cpu_sensor_the_widget_shows(self):
        self.monitor.state_history = {'cpu_temp_history': []}
        with mock.patch.object(self.hm.vital_signs, 'cpu_temperature', return_value=48.0) as reading:
            self.monitor._sample_cpu_temperature()
        reading.assert_called_once_with()
        self.assertEqual([e['value'] for e in self.monitor.state_history['cpu_temp_history']], [48.0])

    def test_saved_cpu_exclusion_is_shared_by_widget_and_warning_sampler(self):
        from collections import defaultdict

        with tempfile.TemporaryDirectory(prefix='cpu-temperature-exclusion-') as directory:
            health_module, _, _ = load_health_modules(directory)
            persistence = health_module.health_persistence
            excluded_id = 'coretemp::/sys/devices/platform/coretemp.0::temp1::Package id 0'
            self.assertTrue(persistence.exclude_temperature_sensor(
                excluded_id, 'coretemp', 'Package id 0'
            ))
            rows = [
                {'sensor_id': excluded_id, 'chip_name': 'coretemp',
                 'sensor_label': 'Package id 0', 'channel': 1, 'rank': 0,
                 'current': 84.0, 'high': 90.0, 'critical': 100.0},
                {'sensor_id': 'coretemp::/sys/devices/platform/coretemp.0::temp2::Core 0',
                 'chip_name': 'coretemp', 'sensor_label': 'Core 0', 'channel': 2,
                 'rank': 0, 'current': 48.0, 'high': 90.0, 'critical': 100.0},
            ]
            monitor = health_module.HealthMonitor.__new__(health_module.HealthMonitor)
            monitor.state_history = defaultdict(list)
            persistence_module = ModuleType('health_persistence')
            persistence_module.health_persistence = persistence
            with mock.patch.dict(sys.modules, {'health_persistence': persistence_module}), \
                    mock.patch.object(health_module.vital_signs, '_read_cpu_sysfs_sensors', return_value=rows):
                # The dashboard's get_cpu_temperature() calls this same function.
                widget_temperature = health_module.vital_signs.cpu_temperature()
                monitor._sample_cpu_temperature()
            self.assertEqual(widget_temperature, 48.0)
            self.assertEqual(
                [entry['value'] for entry in monitor.state_history['cpu_temp_history']],
                [widget_temperature],
            )

    def test_no_sensor_reading_means_no_temperature_check(self):
        with mock.patch.object(self.hm.vital_signs, 'cpu_temperature', return_value=48.0):
            self.assertIsNone(self.temperature(15, -1))

    def test_no_eligible_cpu_sensor_clears_a_stale_temperature_warning(self):
        self.monitor.state_history = {'cpu_temp_history': []}
        with mock.patch.object(self.hm.vital_signs, 'cpu_temperature', return_value=0):
            result = self.monitor._check_cpu_temperature()
        self.assertEqual(result, {'status': 'OK', 'value': 0, 'unit': '°C'})
        self.hm.health_persistence.resolve_error.assert_called_with(
            'cpu_temperature', 'No eligible CPU temperature sensor'
        )

    def cpu(self, interval, span, value=97.0):
        self.monitor.state_history = {'cpu_usage': self.history('cpu_usage', value, interval, span)}
        with mock.patch.object(self.hm.vital_signs, 'CPU_INTERVAL', interval), \
                mock.patch.object(self.hm.vital_signs, 'cpu', return_value={'value': value}), \
                mock.patch.object(self.hm, 'psutil', SimpleNamespace(cpu_count=lambda *a, **k: 4), create=True), \
                mock.patch.object(self.monitor, '_check_cpu_temperature', return_value=None):
            return self.monitor._check_cpu_with_hysteresis()

    def test_sustained_cpu_raises_the_critical_alert(self):
        self.assertEqual(self.cpu(5, 150)['status'], 'CRITICAL')

    def test_a_short_cpu_burst_does_not(self):
        self.assertEqual(self.cpu(5, 60)['status'], 'OK')

    def test_the_cpu_alert_follows_a_longer_interval(self):
        self.assertEqual(self.cpu(30, 150)['status'], 'CRITICAL')
        self.assertEqual(self.cpu(30, 60)['status'], 'OK')


if __name__ == '__main__':
    unittest.main()
