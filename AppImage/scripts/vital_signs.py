"""The host's vital signs, read once and shared by the whole Monitor.

CPU usage is measured only by the vital-signs sampler, from the /proc/stat
counters since its previous reading; everything else takes that reading.
Memory and sensor temperatures go through one shared cache: the sampler
reads them at its own pace, and the dashboard, the health checks and the
exporters reuse the latest reading whenever it is recent enough for them.
"""

import math
import threading
import time

import psutil

import cpu_sensors
import health_thresholds

# How often the sampler reads each value, in seconds.
# Updated at runtime via refresh_intervals() when thresholds change.
CPU_INTERVAL = health_thresholds.CPU_INTERVAL_SPEC.default
TEMPERATURE_INTERVAL = health_thresholds.TEMPERATURE_INTERVAL_SPEC.default
MEMORY_INTERVAL = health_thresholds.MEMORY_INTERVAL_SPEC.default

# What a page that polls every few seconds accepts as current.
LIVE_MAX_AGE = 5

_lock = threading.Lock()
_intervals_lock = threading.Lock()
wake_event = threading.Event()
_readings = {}
_cpu_counters = None



def refresh_intervals(thresholds=None):
    """Reload sampling intervals from health_thresholds and wake the sampler on change."""
    global CPU_INTERVAL, TEMPERATURE_INTERVAL, MEMORY_INTERVAL
    ht = thresholds or health_thresholds
    with _intervals_lock:
        try:
            specs = (
                ('cpu', ht.CPU_INTERVAL_SPEC),
                ('temperature', ht.TEMPERATURE_INTERVAL_SPEC),
                ('memory', ht.MEMORY_INTERVAL_SPEC),
            )
            values = tuple(
                max(spec.min, min(spec.max, int(ht.get('sampling_intervals', name, default=spec.default))))
                for name, spec in specs
            )
        except Exception:
            return (CPU_INTERVAL, TEMPERATURE_INTERVAL, MEMORY_INTERVAL)

        if values != (CPU_INTERVAL, TEMPERATURE_INTERVAL, MEMORY_INTERVAL):
            CPU_INTERVAL, TEMPERATURE_INTERVAL, MEMORY_INTERVAL = values
            wake_event.set()
        return values


def samples_for(seconds, interval):
    """How many readings taken every `interval` seconds cover `seconds`."""
    return max(1, math.ceil(seconds / interval))


def _remember(name, value):
    with _lock:
        _readings[name] = (time.monotonic(), value)
    return value


def _recent(name, max_age):
    with _lock:
        entry = _readings.get(name)
    if entry is not None and time.monotonic() - entry[0] <= max_age:
        return entry[1]
    return None


def _usage_between(previous, current):
    """CPU use between two psutil.cpu_times() snapshots, or None."""
    def field(sample, name):
        return getattr(sample, name, 0) or 0

    def total(sample):
        # guest time is already counted in user and nice
        return sum(sample) - field(sample, 'guest') - field(sample, 'guest_nice')

    elapsed = total(current) - total(previous)
    if elapsed <= 0:
        return None

    def share(*names):
        spent = sum(field(current, n) - field(previous, n) for n in names)
        return round(min(100.0, max(0.0, spent * 100.0 / elapsed)), 1)

    return {
        'value': round(100.0 - share('idle', 'iowait'), 1),
        'user': share('user', 'nice'),
        'system': share('system', 'irq', 'softirq'),
    }


def sample_cpu():
    """CPU use since the previous call. Only the sampler calls this."""
    global _cpu_counters
    counters = psutil.cpu_times()
    with _lock:
        previous, _cpu_counters = _cpu_counters, counters
    usage = _usage_between(previous, counters) if previous is not None else None
    return _remember('cpu', usage) if usage else None


def cpu():
    """The latest CPU reading of the sampler. Before its first reading, or
    if it stopped, a short measurement of its own."""
    usage = _recent('cpu', 3 * CPU_INTERVAL)
    if usage is None:
        first = psutil.cpu_times()
        time.sleep(0.1)
        usage = _usage_between(first, psutil.cpu_times()) or {'value': 0.0, 'user': 0.0, 'system': 0.0}
    return usage


def memory(max_age=LIVE_MAX_AGE):
    """(virtual memory, swap) as psutil reports them."""
    reading = _recent('memory', max_age)
    if reading is None:
        reading = _remember('memory', (psutil.virtual_memory(), psutil.swap_memory()))
    return reading


def temperatures(max_age=LIVE_MAX_AGE):
    """psutil.sensors_temperatures(), or {} on a host without sensors."""
    reading = _recent('temperatures', max_age)
    if reading is None:
        try:
            reading = psutil.sensors_temperatures() or {}
        except (AttributeError, OSError):
            reading = {}
        _remember('temperatures', reading)
    return reading


def _read_cpu_sysfs_sensors():
    """Read CPU temperature channels directly from hwmon sysfs.

    Device paths and kernel tempN channel numbers form stable identities. This
    deliberately avoids psutil's sorted/filtered list positions, which can
    change when a channel is unreadable or a chip has ten or more channels.
    """
    import glob
    import os

    rows = []
    for hwmon in sorted(glob.glob('/sys/class/hwmon/hwmon*')):
        try:
            with open(os.path.join(hwmon, 'name'), encoding='utf-8') as stream:
                chip = stream.read().strip()
            rank = cpu_sensors.rank(chip)
            if rank is None:
                continue
            real_hwmon = os.path.realpath(hwmon)
            device_link = os.path.join(hwmon, 'device')
            if os.path.exists(device_link):
                device_path = os.path.realpath(device_link)
            else:
                device_path = real_hwmon.split('/hwmon/', 1)[0]
            for input_path in sorted(glob.glob(os.path.join(hwmon, 'temp*_input'))):
                channel = os.path.basename(input_path)[4:-6]
                if not channel.isdigit():
                    continue
                number = int(channel)
                try:
                    with open(input_path, encoding='utf-8') as stream:
                        current = float(stream.read().strip()) / 1000.0
                except (OSError, ValueError):
                    continue
                if not math.isfinite(current) or not 0 < current < 150:
                    continue

                def optional_temp(suffix):
                    try:
                        with open(os.path.join(hwmon, f'temp{number}_{suffix}'), encoding='utf-8') as stream:
                            value = float(stream.read().strip()) / 1000.0
                        return value if math.isfinite(value) else None
                    except (OSError, ValueError):
                        return None

                try:
                    with open(os.path.join(hwmon, f'temp{number}_label'), encoding='utf-8') as stream:
                        label = stream.read().strip()
                except OSError:
                    label = f'Temperature {number}'
                sensor_id = f'{chip}::{device_path}::temp{number}::{label}'
                rows.append({
                    'sensor_id': sensor_id, 'chip_name': chip,
                    'sensor_label': label, 'channel': number, 'rank': rank,
                    'current': current, 'high': optional_temp('max'),
                    'critical': optional_temp('crit'),
                })
        except OSError:
            continue
    return sorted(rows, key=lambda row: (row['rank'], row['chip_name'], row['channel'], row['sensor_id']))


def _cpu_sensor_rows(readings=None):
    """CPU-only inventory. Sysfs is authoritative; psutil is a fallback."""
    rows = _read_cpu_sysfs_sensors() if readings is None else []
    if rows:
        return rows

    readings = temperatures() if readings is None else readings
    for chip, entries in readings.items():
        rank = cpu_sensors.rank(chip)
        if rank is None:
            continue
        for index, entry in enumerate(entries):
            label = str(getattr(entry, 'label', '') or '').strip() or 'Unlabelled sensor'
            current = getattr(entry, 'current', None)
            if not isinstance(current, (int, float)) or not math.isfinite(float(current)) or not 0 < current < 150:
                continue
            rows.append({
                'sensor_id': f'{chip}::{label}', 'chip_name': chip,
                'sensor_label': label, 'channel': index + 1, 'rank': rank,
                'current': float(current), 'high': getattr(entry, 'high', None),
                'critical': getattr(entry, 'critical', None),
            })
    return sorted(rows, key=lambda row: (row['rank'], row['chip_name'], row['channel']))


def cpu_sensor_inventory(readings=None):
    """Return CPU temperature channels only, including their exclusion state."""
    rows = _cpu_sensor_rows(readings)
    excluded = _get_excluded_cpu_sensor_ids()
    for index, row in enumerate(rows):
        row['sensor_index'] = index
        row['excluded'] = row['sensor_id'] in excluded
        row['present'] = True
    return rows


def _get_excluded_cpu_sensor_ids():
    """Load persisted exclusions from the active module without import side effects."""
    try:
        import sys
        persistence_module = sys.modules.get('health_persistence')
        persistence = getattr(persistence_module, 'health_persistence', None)
        if persistence is None:
            return set()
        return {
            item['sensor_id']
            for item in persistence.get_excluded_temperature_sensors()
        }
    except Exception:
        return set()


def cpu_sensor(readings=None, excluded_sensors=None):
    """(chip name, temperature) of the first eligible CPU channel, or (None, 0).

    All CPU-temperature consumers share this selector and its persisted
    exclusions. Non-CPU hardware is never substituted for a CPU reading.
    """
    rows = _cpu_sensor_rows(readings)
    excluded = _get_excluded_cpu_sensor_ids() if excluded_sensors is None else set(excluded_sensors)
    for row in rows:
        if row['sensor_id'] not in excluded:
            return row['chip_name'], row['current']
    return None, 0


def cpu_temperature(readings=None, excluded_sensors=None):
    """The first eligible CPU channel's temperature; 0 when none is available."""
    return cpu_sensor(readings, excluded_sensors=excluded_sensors)[1]


_cpuinfo = None


def missing_cpu_driver(readings=None):
    """The module that would give the CPU's own sensor (k10temp, coretemp)
    when it is not loaded, or None."""
    global _cpuinfo
    if _cpuinfo is None:
        _cpuinfo = cpu_sensors.read_cpuinfo()
    readings = temperatures() if readings is None else readings
    return cpu_sensors.driver_to_load(_cpuinfo, readings.keys())
