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


# Drivers with one sensor device per processor. psutil lists the readings of
# every device of a driver under its name, one processor after another.
PER_PROCESSOR_DRIVERS = ('coretemp', 'k10temp', 'zenpower')


def _cpu_sensor_name(readings):
    found = [(cpu_sensors.rank(name), name) for name, entries in readings.items() if entries]
    found = [entry for entry in found if entry[0] is not None]
    return min(found)[1] if found else None


def cpu_packages(readings=None):
    """The temperature of each processor, in order, from the CPU's sensor; []
    when the host has none. Each processor counts once: its package reading
    (Intel "Package id N"), or the first reading of its device (AMD Tctl)."""
    readings = temperatures() if readings is None else readings
    name = _cpu_sensor_name(readings)
    if name is None:
        return []
    entries = readings[name]
    if name not in PER_PROCESSOR_DRIVERS:
        return [entries[0].current]
    packages = ([entry for entry in entries if (entry.label or '').startswith('Package id')]
                or [entry for entry in entries if entry.label == entries[0].label])
    return [entry.current for entry in packages]


def cpu_sensor(readings=None):
    """(name, temperature) of the CPU's sensor, or (None, 0) when the host
    has none: with several processors, the hottest. Sensors of other devices
    are never taken for it."""
    readings = temperatures() if readings is None else readings
    packages = cpu_packages(readings)
    if not packages:
        return None, 0
    return _cpu_sensor_name(readings), max(packages)


def cpu_temperature(readings=None):
    """The temperature of the CPU's sensor; 0 when the host has none."""
    return cpu_sensor(readings)[1]


_cpuinfo = None


def missing_cpu_driver(readings=None):
    """The module that would give the CPU's own sensor (k10temp, coretemp)
    when it is not loaded, or None."""
    global _cpuinfo
    if _cpuinfo is None:
        _cpuinfo = cpu_sensors.read_cpuinfo()
    readings = temperatures() if readings is None else readings
    return cpu_sensors.driver_to_load(_cpuinfo, readings.keys())
