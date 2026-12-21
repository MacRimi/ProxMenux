"""Which temperature sensors belong to the CPU. Another sensor (a network
card, an NVMe, the GPU) is never shown as the CPU temperature: without a CPU
sensor there is no CPU temperature, and the driver that gives it is named."""
import re

# The CPU's own drivers first: Intel, AMD (two drivers), the package zone,
# the ARM SoC zones, then the ACPI thermal zone, which is usually the
# motherboard but is the only reading some hosts have.
CPU_SENSORS = ('coretemp', 'k10temp', 'zenpower', 'x86_pkg_temp', 'cpu_thermal', 'cpu-thermal',
               'soc_thermal', 'soc-thermal', 'acpitz')
_SOC_ZONE = re.compile(r'^(cpu|soc)\d*[_-]?thermal$')


def rank(name):
    """Order of a sensor among the CPU's, or None for a sensor of anything else."""
    name = (name or '').strip().lower()
    if name in CPU_SENSORS:
        return CPU_SENSORS.index(name)
    if _SOC_ZONE.match(name):
        return CPU_SENSORS.index('cpu_thermal')
    return None


def measures_cpu(name):
    """Whether a sensor measures the CPU itself; the ACPI thermal zone stands
    in for it only when nothing else does."""
    return rank(name) is not None and (name or '').strip().lower() != 'acpitz'


def driver_to_load(cpuinfo, sensor_names):
    """The kernel module that gives the CPU's own sensor when it is missing:
    k10temp on AMD, coretemp on Intel. None when it is there, on a virtual
    machine (which has no sensor to read) or on other CPUs."""
    if re.search(r'^flags\s*:.*\bhypervisor\b', cpuinfo or '', re.M):
        return None
    names = {str(name).strip().lower() for name in sensor_names}
    if 'AuthenticAMD' in (cpuinfo or '') or 'HygonGenuine' in (cpuinfo or ''):
        return None if names & {'k10temp', 'zenpower'} else 'k10temp'
    if 'GenuineIntel' in (cpuinfo or ''):
        return None if 'coretemp' in names else 'coretemp'
    return None


def read_cpuinfo(path='/proc/cpuinfo'):
    try:
        with open(path) as handle:
            return handle.read()
    except OSError:
        return ''
