#!/usr/bin/env python3
"""
Hardware Monitor - RAPL Power Monitoring and GPU Identification

This module provides:
1. Power readings: RAPL (Running Average Power Limit), hwmon power inputs and
   the PMIC rails, gathered into a list of measured sources
2. PCI GPU identification for better fan labeling
3. HBA controller detection and temperature monitoring

Only contains these specialized functions - all other hardware monitoring 
is handled by flask_server.py to avoid code duplication.
"""

import glob
import os
import time
import subprocess
import re
import shutil
from typing import Dict, Any, List, Optional

RAPL_ROOT = '/sys/class/powercap'
_RAPL_MIN_INTERVAL = 0.25
# Well under the time a busy package needs to wrap its counter.
_RAPL_MAX_AGE = 30
_RAPL_ZONE_RE = re.compile(r'^intel-rapl:\d+$')
_rapl_state: Dict[str, Any] = {'samples': None, 'time': None, 'watts': None, 'vendor': None}


def get_pci_gpu_map() -> Dict[str, Dict[str, str]]:
    """
    Get a mapping of PCI addresses to GPU names from lspci.
    
    This function parses lspci output to identify GPU models by their PCI addresses,
    which allows us to provide meaningful names for GPU fans in sensors output.
    
    Returns:
        dict: Mapping of PCI addresses (e.g., '02:00.0') to GPU info
              Example: {
                  '02:00.0': {
                      'vendor': 'NVIDIA', 
                      'name': 'GeForce GTX 1080',
                      'full_name': 'NVIDIA Corporation GP104 [GeForce GTX 1080]'
                  }
              }
    """
    gpu_map = {}
    
    try:
        # Run lspci to get VGA/3D/Display controllers
        result = subprocess.run(
            ['lspci', '-nn'],
            capture_output=True,
            text=True,
            timeout=5
        )
        
        if result.returncode == 0:
            for line in result.stdout.split('\n'):
                if 'VGA compatible controller' in line or '3D controller' in line or 'Display controller' in line:
                    # Example line: "02:00.0 VGA compatible controller [0300]: NVIDIA Corporation GP104 [GeForce GTX 1080] [10de:1b80]"
                    match = re.match(r'^([0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f])\s+.*:\s+(.+?)\s+\[([0-9a-f]{4}):([0-9a-f]{4})\]', line)
                    
                    if match:
                        pci_address = match.group(1)
                        device_name = match.group(2).strip()
                        
                        # Extract vendor
                        vendor = None
                        if 'NVIDIA' in device_name.upper() or 'GEFORCE' in device_name.upper() or 'QUADRO' in device_name.upper():
                            vendor = 'NVIDIA'
                        elif 'AMD' in device_name.upper() or 'RADEON' in device_name.upper():
                            vendor = 'AMD'
                        elif 'INTEL' in device_name.upper() or 'ARC' in device_name.upper():
                            vendor = 'Intel'
                        
                        # Extract model name (text between brackets is usually the commercial name)
                        bracket_match = re.search(r'\[([^\]]+)\]', device_name)
                        if bracket_match:
                            model_name = bracket_match.group(1)
                        else:
                            # Fallback: use everything after the vendor name
                            if vendor:
                                model_name = device_name.split(vendor)[-1].strip()
                            else:
                                model_name = device_name
                        
                        gpu_map[pci_address] = {
                            'vendor': vendor if vendor else 'Unknown',
                            'name': model_name,
                            'full_name': device_name
                        }
    
    except Exception:
        pass
    
    return gpu_map


def _read_rapl_packages(root: str) -> Dict[str, tuple]:
    """Energy counter and wrap range of every CPU package domain."""
    samples: Dict[str, tuple] = {}
    for zone in sorted(glob.glob(os.path.join(root, 'intel-rapl:*'))):
        if not _RAPL_ZONE_RE.match(os.path.basename(zone)):
            continue
        if not (_read_sysfs_text(os.path.join(zone, 'name')) or '').startswith('package'):
            continue
        try:
            energy = int(_read_sysfs_text(os.path.join(zone, 'energy_uj')) or '')
        except ValueError:
            continue
        try:
            wrap = int(_read_sysfs_text(os.path.join(zone, 'max_energy_range_uj')) or '')
        except ValueError:
            wrap = None
        samples[zone] = (energy, wrap)
    return samples


def _rapl_watts(before: Dict[str, tuple], after: Dict[str, tuple], seconds: float) -> Optional[float]:
    if seconds <= 0 or set(before) != set(after):
        return None
    total = 0
    for zone, (energy, wrap) in after.items():
        diff = energy - before[zone][0]
        if diff < 0:
            if not wrap:
                return None
            diff += wrap
        total += diff
    return round(total / seconds / 1000000, 2)


def _cpu_vendor() -> str:
    if _rapl_state['vendor'] is None:
        vendor = 'CPU'
        try:
            with open('/proc/cpuinfo', 'r') as f:
                cpuinfo = f.read()
            if 'GenuineIntel' in cpuinfo:
                vendor = 'Intel'
            elif 'AuthenticAMD' in cpuinfo:
                vendor = 'AMD'
        except OSError:
            pass
        _rapl_state['vendor'] = vendor
    return _rapl_state['vendor']


def get_power_info(root: str = RAPL_ROOT) -> Optional[Dict[str, Any]]:
    """
    CPU package power from the RAPL energy counters, summed over every
    socket. Power needs two readings: without a recent one, a second is
    taken a moment later; readings closer than that reuse the last value.
    """
    samples = _read_rapl_packages(root)
    if not samples:
        return None
    now = time.monotonic()
    state = _rapl_state
    if (state['samples'] is None or set(state['samples']) != set(samples)
            or now - state['time'] > _RAPL_MAX_AGE):
        before, before_time = samples, now
        time.sleep(_RAPL_MIN_INTERVAL)
        samples = _read_rapl_packages(root)
        now = time.monotonic()
        watts = _rapl_watts(before, samples, now - before_time)
    elif now - state['time'] < _RAPL_MIN_INTERVAL:
        watts = state['watts']
        samples, now = state['samples'], state['time']
    else:
        watts = _rapl_watts(state['samples'], samples, now - state['time'])
    state.update(samples=samples, time=now, watts=watts)
    if watts is None:
        return None
    return {
        'name': 'CPU Power',
        'watts': watts,
        'adapter': f'{_cpu_vendor()} RAPL',
        'packages': len(samples),
    }


def _hwmon_sort_key(path: str):
    match = re.search(r'(\d+)$', path)
    return int(match.group(1)) if match else 0


def _is_display_device(chip_dir: str) -> bool:
    """True when the hwmon chip belongs to a PCI display controller (GPU)."""
    try:
        with open(os.path.join(chip_dir, 'device', 'class'), 'r') as f:
            return f.read().strip().lower().startswith('0x03')
    except OSError:
        return False


def _read_sysfs_text(path: str) -> Optional[str]:
    try:
        with open(path, 'r') as f:
            return f.read().strip()
    except OSError:
        return None


_HWMON_POWER_INVALID = {0xFFFFFFFF, 0xFFFFFFFF * 1000}


def get_hwmon_power_readings(hwmon_root: str = '/sys/class/hwmon') -> List[Dict[str, Any]]:
    """
    Every hwmon power reading (microwatts) outside GPUs, for hosts without
    lm-sensors: power*_input, or power*_average when a chip has no input,
    as the ACPI power meter does. GPU chips are skipped: their draw is
    shown on the GPU card.
    """
    readings: List[Dict[str, Any]] = []
    for chip_dir in sorted(glob.glob(os.path.join(hwmon_root, 'hwmon*')), key=_hwmon_sort_key):
        if _is_display_device(chip_dir):
            continue
        bases = {os.path.basename(path).rsplit('_', 1)[0]
                 for path in glob.glob(os.path.join(chip_dir, 'power[0-9]*_input'))
                 + glob.glob(os.path.join(chip_dir, 'power[0-9]*_average'))}
        for base in sorted(bases, key=_hwmon_sort_key):
            raw = _read_sysfs_text(os.path.join(chip_dir, f'{base}_input'))
            if raw is None:
                raw = _read_sysfs_text(os.path.join(chip_dir, f'{base}_average'))
            try:
                microwatts = int(raw) if raw is not None else None
            except ValueError:
                microwatts = None
            # An unsupported ACPI meter reports all ones instead of a value.
            if microwatts is None or microwatts < 0 or microwatts in _HWMON_POWER_INVALID:
                continue
            readings.append({
                'chip': _read_sysfs_text(os.path.join(chip_dir, 'name')) or os.path.basename(chip_dir),
                'label': _read_sysfs_text(os.path.join(chip_dir, f'{base}_label')) or base,
                'watts': round(microwatts / 1000000, 2),
            })
    return readings


_PMIC_CACHE_TTL = 10
_PMIC_RETRY_AFTER = 300
_pmic_cache: Dict[str, Any] = {'result': None, 'time': 0.0, 'unsupported_until': 0.0, 'ever_ok': False}

_PMIC_LINE_RE = re.compile(r'^\s*(\S+)_([AV])\s+(?:current|volt)\(\d+\)=\s*([0-9.]+)\s*[AV]\s*$')


def parse_pmic_adc(output: str) -> Optional[Dict[str, Any]]:
    """
    Turn `vcgencmd pmic_read_adc` output into the power of the PMIC rails.

    Sums V*I over every rail reported with both a current and a voltage.
    USB and other 5 V loads are not behind these rails, so this is not the
    board's total draw. EXT5V is the board's input voltage.
    """
    currents: Dict[str, float] = {}
    volts: Dict[str, float] = {}
    for line in (output or '').splitlines():
        match = _PMIC_LINE_RE.match(line)
        if not match:
            continue
        rail, kind, value = match.groups()
        try:
            number = float(value)
        except ValueError:
            continue
        (currents if kind == 'A' else volts)[rail] = number

    paired = [rail for rail in currents if rail in volts]
    if not paired:
        return None

    watts = sum(currents[rail] * volts[rail] for rail in paired)
    input_voltage = volts.get('EXT5V')
    return {
        'name': 'SoC power',
        'watts': round(watts, 2),
        'adapter': 'PMIC rails',
        'source': 'pmic',
        'input_voltage': round(input_voltage, 2) if input_voltage is not None else None,
    }


def get_pmic_power() -> Optional[Dict[str, Any]]:
    """
    Power of the PMIC rails, read from the PMIC ADC through vcgencmd.

    Never runs when vcgencmd is not installed, and backs off when the
    firmware does not answer pmic_read_adc. A board that already answered
    retries soon.
    """
    now = time.time()
    if now < _pmic_cache['unsupported_until']:
        return None
    if _pmic_cache['result'] is not None and now - _pmic_cache['time'] < _PMIC_CACHE_TTL:
        return _pmic_cache['result']

    result = None
    executable = shutil.which('vcgencmd')
    if executable:
        try:
            proc = subprocess.run([executable, 'pmic_read_adc'], capture_output=True, text=True, timeout=3)
            if proc.returncode == 0:
                result = parse_pmic_adc(proc.stdout)
        except (OSError, subprocess.SubprocessError):
            result = None

    if result is None:
        _pmic_cache['result'] = None
        retry_after = _PMIC_CACHE_TTL if executable and _pmic_cache['ever_ok'] else _PMIC_RETRY_AFTER
        _pmic_cache['unsupported_until'] = now + retry_after
        return None

    _pmic_cache['result'] = result
    _pmic_cache['time'] = now
    _pmic_cache['ever_ok'] = True
    return result


# Where a power reading sits, most complete first. A UPS feeds whatever
# is plugged into it, so it is listed but never taken as this machine.
POWER_SCOPES = ('system', 'ups', 'cpu', 'soc', 'gpu', 'sensor')
_SYSTEM_POWER_CHIPS = {'power_meter', 'acpi_power_meter'}
_CPU_POWER_CHIPS = {'zenpower', 'fam15h_power'}
_GPU_POWER_CHIPS = {'amdgpu', 'radeon', 'nouveau', 'i915', 'xe'}


def _number(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def power_reading_scope(chip: Optional[str]) -> str:
    """Scope of an lm-sensors or hwmon power reading, from its chip name."""
    name = (chip or '').split('-')[0].lower()
    if name in _SYSTEM_POWER_CHIPS:
        return 'system'
    if name in _CPU_POWER_CHIPS:
        return 'cpu'
    if name in _GPU_POWER_CHIPS:
        return 'gpu'
    return 'sensor'


def build_power_sources(readings=None, ipmi_meter=None, ups_list=None, rapl=None,
                        pmic=None, gpu_name=None) -> List[Dict[str, Any]]:
    """
    Every measured power value of this host with what it covers.

    readings: power lines from lm-sensors or hwmon ({chip, label, watts}).
    ipmi_meter: the BMC power meter. ups_list: NUT UPSs, read only through
    ups.realpower. gpu_name: chip -> GPU name, for GPU readings.
    """
    sources: List[Dict[str, Any]] = []

    watts = _number((ipmi_meter or {}).get('watts'))
    has_bmc_meter = watts is not None
    if has_bmc_meter:
        sources.append({
            'id': 'ipmi', 'kind': 'ipmi', 'scope': 'system', 'watts': watts,
            'label': f"IPMI {ipmi_meter.get('name') or 'Power Meter'}",
        })

    for reading in readings or []:
        watts = _number(reading.get('watts'))
        if watts is None:
            continue
        chip = reading.get('chip') or ''
        label = reading.get('label') or ''
        scope = power_reading_scope(chip)
        # The ACPI power meter of a server is its BMC meter seen through
        # ACPI, averaged over a longer interval: one machine, one reading.
        if scope == 'system' and has_bmc_meter:
            continue
        text = f"{chip} {label}".strip()
        if scope == 'gpu' and gpu_name:
            text = gpu_name(chip) or text
        sources.append({
            'id': f"sensor:{chip}:{label}", 'kind': 'sensor', 'scope': scope,
            'watts': round(watts, 2), 'label': text, 'chip': chip,
        })

    for ups in ups_list or []:
        watts = _number(ups.get('ups.realpower'))
        if watts is None:
            continue
        name = ups.get('name') or 'UPS'
        model = ups.get('model') or ups.get('ups.model') or ''
        sources.append({
            'id': f"ups:{name}@{ups.get('host') or 'localhost'}", 'kind': 'ups', 'scope': 'ups',
            'watts': watts, 'label': f"{name} ({model})" if model else name,
            'name': name, 'model': model or None,
        })

    watts = _number((rapl or {}).get('watts'))
    if watts is not None:
        sources.append({
            'id': 'rapl', 'kind': 'rapl', 'scope': 'cpu', 'watts': watts,
            'label': rapl.get('adapter') or 'RAPL',
        })

    watts = _number((pmic or {}).get('watts'))
    if watts is not None:
        sources.append({
            'id': 'pmic', 'kind': 'pmic', 'scope': 'soc', 'watts': watts,
            'label': 'PMIC', 'input_voltage': pmic.get('input_voltage'),
        })

    return sorted(sources, key=lambda source: POWER_SCOPES.index(source['scope']))


def primary_power_meter(sources: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The most complete measurement of this machine, never a UPS."""
    for source in sources or []:
        if source['scope'] == 'ups':
            continue
        meter = {
            'name': source['label'],
            'watts': source['watts'],
            'adapter': source.get('chip') or source['kind'],
            'source': source['kind'],
            'scope': source['scope'],
        }
        if source.get('input_voltage') is not None:
            meter['input_voltage'] = source['input_voltage']
        return meter
    return None


def get_hba_info() -> list[Dict[str, Any]]:
    """
    Detect HBA/RAID controllers from lspci.
    
    This function identifies LSI/Broadcom, Adaptec, and other RAID/HBA controllers
    present in the system via lspci output.
    
    Returns:
        list: List of HBA controller dictionaries
              Example: [
                  {
                      'pci_address': '01:00.0',
                      'vendor': 'LSI/Broadcom',
                      'model': 'SAS3008 PCI-Express Fusion-MPT SAS-3',
                      'controller_id': 0
                  }
              ]
    """
    hba_list = []
    
    try:
        # Run lspci to find RAID/SAS controllers
        result = subprocess.run(
            ['lspci', '-nn'],
            capture_output=True,
            text=True,
            timeout=5
        )
        
        if result.returncode == 0:
            controller_id = 0
            for line in result.stdout.split('\n'):
                # Look for RAID bus controller, SCSI storage controller, Serial Attached SCSI controller
                if any(keyword in line for keyword in ['RAID bus controller', 'SCSI storage controller', 'Serial Attached SCSI']):
                    # Example: "01:00.0 RAID bus controller [0104]: Broadcom / LSI SAS3008 PCI-Express Fusion-MPT SAS-3 [1000:0097]"
                    match = re.match(r'^([0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f])\s+.*:\s+(.+?)\s+\[([0-9a-f]{4}):([0-9a-f]{4})\]', line)
                    
                    if match:
                        pci_address = match.group(1)
                        device_name = match.group(2).strip()
                        
                        # Extract vendor
                        vendor = 'Unknown'
                        if 'LSI' in device_name.upper() or 'BROADCOM' in device_name.upper() or 'AVAGO' in device_name.upper():
                            vendor = 'LSI/Broadcom'
                        elif 'ADAPTEC' in device_name.upper():
                            vendor = 'Adaptec'
                        elif 'ARECA' in device_name.upper():
                            vendor = 'Areca'
                        elif 'HIGHPOINT' in device_name.upper():
                            vendor = 'HighPoint'
                        elif 'DELL' in device_name.upper():
                            vendor = 'Dell'
                        elif 'HP' in device_name.upper() or 'HEWLETT' in device_name.upper():
                            vendor = 'HP'
                        
                        # Extract model name
                        model_name = device_name
                        # Remove vendor prefix if present
                        for v in ['Broadcom / LSI', 'Broadcom', 'LSI Logic', 'LSI', 'Adaptec', 'Areca', 'HighPoint', 'Dell', 'HP', 'Hewlett-Packard']:
                            if model_name.startswith(v):
                                model_name = model_name[len(v):].strip()
                        
                        hba_list.append({
                            'pci_address': pci_address,
                            'vendor': vendor,
                            'model': model_name,
                            'controller_id': controller_id,
                            'full_name': device_name
                        })
                        controller_id += 1
    
    except Exception:
        pass
    
    return hba_list


def get_hba_temperatures() -> list[Dict[str, Any]]:
    """
    Get HBA controller temperatures using storcli64 or megacli.
    
    This function attempts to read temperature data from LSI/Broadcom RAID controllers
    using the storcli64 tool (preferred) or megacli as fallback.
    
    Returns:
        list: List of temperature dictionaries
              Example: [
                  {
                      'name': 'HBA Controller 0',
                      'temperature': 65,
                      'adapter': 'LSI/Broadcom SAS3008'
                  }
              ]
    """
    temperatures = []
    
    # Check which tool is available
    storcli_paths = [
        '/opt/MegaRAID/storcli/storcli64',
        '/usr/sbin/storcli64',
        '/usr/local/sbin/storcli64',
        'storcli64'
    ]
    
    megacli_paths = [
        '/opt/MegaRAID/MegaCli/MegaCli64',
        '/usr/sbin/megacli',
        '/usr/local/sbin/megacli',
        'megacli'
    ]
    
    storcli_path = None
    megacli_path = None
    
    # Find storcli64
    for path in storcli_paths:
        try:
            result = subprocess.run([path, '-v'], capture_output=True, timeout=2)
            if result.returncode == 0:
                storcli_path = path
                break
        except:
            continue
    
    # Try storcli64 first (preferred)
    if storcli_path:
        try:
            # Get list of controllers
            result = subprocess.run(
                [storcli_path, 'show'],
                capture_output=True,
                text=True,
                timeout=10
            )
            
            if result.returncode == 0:
                # Parse controller IDs
                controller_ids = []
                for line in result.stdout.split('\n'):
                    match = re.search(r'^\s*(\d+)\s+', line)
                    if match and 'Ctl' in line:
                        controller_ids.append(match.group(1))
                
                # Get temperature for each controller
                for ctrl_id in controller_ids:
                    try:
                        temp_result = subprocess.run(
                            [storcli_path, f'/c{ctrl_id}', 'show', 'temperature'],
                            capture_output=True,
                            text=True,
                            timeout=10
                        )
                        
                        if temp_result.returncode == 0:
                            # Parse temperature from output
                            for line in temp_result.stdout.split('\n'):
                                if 'ROC temperature' in line or 'Controller Temp' in line:
                                    temp_match = re.search(r'(\d+)\s*C', line)
                                    if temp_match:
                                        temp_c = int(temp_match.group(1))
                                        
                                        # Get HBA info for better naming
                                        hba_list = get_hba_info()
                                        adapter_name = 'LSI/Broadcom Controller'
                                        if int(ctrl_id) < len(hba_list):
                                            hba = hba_list[int(ctrl_id)]
                                            adapter_name = f"{hba['vendor']} {hba['model']}"
                                        
                                        temperatures.append({
                                            'name': f'HBA Controller {ctrl_id}',
                                            'temperature': temp_c,
                                            'adapter': adapter_name
                                        })
                                        break
                    except:
                        continue
        except:
            pass
    
    # Fallback to megacli if storcli not available
    elif not temperatures:
        for path in megacli_paths:
            try:
                result = subprocess.run([path, '-v'], capture_output=True, timeout=2)
                if result.returncode == 0:
                    megacli_path = path
                    break
            except:
                continue
        
        if megacli_path:
            try:
                # Get adapter count
                result = subprocess.run(
                    [megacli_path, '-adpCount'],
                    capture_output=True,
                    text=True,
                    timeout=10
                )
                
                if result.returncode == 0:
                    # Parse adapter count
                    adapter_count = 0
                    for line in result.stdout.split('\n'):
                        if 'Controller Count' in line:
                            count_match = re.search(r'(\d+)', line)
                            if count_match:
                                adapter_count = int(count_match.group(1))
                                break
                    
                    # Get temperature for each adapter
                    for adapter_id in range(adapter_count):
                        try:
                            temp_result = subprocess.run(
                                [megacli_path, '-AdpAllInfo', f'-a{adapter_id}'],
                                capture_output=True,
                                text=True,
                                timeout=10
                            )
                            
                            if temp_result.returncode == 0:
                                # Parse temperature
                                for line in temp_result.stdout.split('\n'):
                                    if 'ROC temperature' in line or 'Controller Temp' in line:
                                        temp_match = re.search(r'(\d+)\s*C', line)
                                        if temp_match:
                                            temp_c = int(temp_match.group(1))
                                            
                                            # Get HBA info for better naming
                                            hba_list = get_hba_info()
                                            adapter_name = 'LSI/Broadcom Controller'
                                            if adapter_id < len(hba_list):
                                                hba = hba_list[adapter_id]
                                                adapter_name = f"{hba['vendor']} {hba['model']}"
                                            
                                            temperatures.append({
                                                'name': f'HBA Controller {adapter_id}',
                                                'temperature': temp_c,
                                                'adapter': adapter_name
                                            })
                                            break
                        except:
                            continue
            except:
                pass
    
    return temperatures


HWMON_ROOT = '/sys/class/hwmon'
# Health error key of a supply voltage alarm, shared with notifications.
SUPPLY_VOLTAGE_ERROR_KEY = 'power_supply_voltage'
# Kernel lines of a supply drop too brief for the alarm to be seen set.
SUPPLY_UNDERVOLTAGE_LOG_RE = re.compile(r'under-?voltage (?:detected|event)', re.IGNORECASE)
# Voltage alarms of channels that expose no reading of their own: the limit
# belongs to the firmware or the hardware, not to a default the user is
# expected to tune (Super I/O in*_alarm on desktop boards has inputs).
_SUPPLY_ALARM_RE = re.compile(r'^in(\d+)_(lcrit|min|crit)_alarm$')
_LOW_VOLTAGE_ALARMS = ('lcrit', 'min')


def get_supply_voltage_status(root: str = HWMON_ROOT) -> Optional[Dict[str, Any]]:
    """Supply voltage alarms from hwmon alarm-only voltage channels.

    Returns None when no chip exposes such an alarm, so callers show nothing
    on hardware that cannot report it. Otherwise:
        {'state': 'ok' | 'undervoltage' | 'overvoltage',
         'sources': [{'chip': 'rpi_volt', 'channel': 'in0', 'label': '',
                      'alarm': 'lcrit', 'active': False}]}
    """
    try:
        chips = sorted(os.listdir(root))
    except OSError:
        return None
    sources = []
    for chip_dir in chips:
        base = os.path.join(root, chip_dir)
        try:
            entries = set(os.listdir(base))
        except OSError:
            continue
        try:
            with open(os.path.join(base, 'name')) as handle:
                chip = handle.read().strip()
        except OSError:
            chip = chip_dir
        for entry in sorted(entries):
            match = _SUPPLY_ALARM_RE.match(entry)
            if not match or f'in{match.group(1)}_input' in entries:
                continue
            try:
                with open(os.path.join(base, entry)) as handle:
                    active = handle.read().strip() not in ('', '0')
            except OSError:
                continue
            channel = f'in{match.group(1)}'
            label = ''
            if f'{channel}_label' in entries:
                try:
                    with open(os.path.join(base, f'{channel}_label')) as handle:
                        label = handle.read().strip()
                except OSError:
                    pass
            sources.append({'chip': chip, 'channel': channel, 'label': label,
                            'alarm': match.group(2), 'active': active})
    if not sources:
        return None
    active = [s for s in sources if s['active']]
    if any(s['alarm'] in _LOW_VOLTAGE_ALARMS for s in active):
        state = 'undervoltage'
    elif active:
        state = 'overvoltage'
    else:
        state = 'ok'
    return {'state': state, 'sources': sources}
