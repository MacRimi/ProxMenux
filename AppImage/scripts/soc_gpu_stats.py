"""Live data of GPUs that are not PCI devices (V3D, Mali, Adreno...).

Nothing to install: everything comes from what the kernel exposes, decided
by the files the driver provides, never by board names.

- Load: the per-queue busy time of the driver (gpu_stats, V3D), else the
  devfreq load, else the drm-engine-* time of the DRM clients (fdinfo).
- Clock: devfreq, else the GPU clock in debugfs.
- Temperature: a GPU thermal zone, else the SoC zone of the CPU.
- Memory and processes: the DRM clients in /proc/<pid>/fdinfo; the GPU has
  no memory of its own, so what they hold is shared system memory.

Load needs two samples: the previous one is kept per device, and the first
call takes a second one after a short pause.
"""

import os
import re
import stat
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import cpu_sensors

SYS = "/sys"
PROC = "/proc"
DEBUGFS = "/sys/kernel/debug"

FIRST_SAMPLE_GAP = 0.25
# A previous sample older than this measures a stale window: start over
MAX_SAMPLE_AGE = 15.0
MIN_SAMPLE_AGE = 0.2

# Queues the driver runs on the CPU, not on the GPU
_CPU_QUEUES = {"cpu"}
# Housekeeping and CPU queues count in the load but get no bar of their own
_HIDDEN_ENGINES = _CPU_QUEUES | {"cache_clean"}

_ENGINE_NAMES = {
    "bin": "Binning",
    "render": "Render/3D",
    "tfu": "TFU",
    "csd": "Compute",
    "cache_clean": "Cache clean",
    "cpu": "CPU jobs",
    "gfx": "Graphics",
    "compute": "Compute",
    "fragment": "Fragment",
    "vertex-tiler": "Vertex/Tiler",
}

_UNITS = {"": 1, "B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3}
_MEMORY_KEY = re.compile(r"^drm-(total|resident|shared)-(.+)$")
_LEGACY_MEMORY_KEY = re.compile(r"^drm-memory-(.+)$")
_GPU_ZONE = re.compile(r"(^|[_\-\s])(gpu(ss)?|g3d|mali)\d*([_\-\s]|$)")

_samples: Dict[str, Dict[str, Any]] = {}
_clock_names: Dict[str, str] = {}
_lock = threading.Lock()


def _read(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8", "ignore").strip()
    except OSError:
        return ""


def _int(text: str) -> Optional[int]:
    match = re.match(r"\s*(-?\d+)", text or "")
    return int(match.group(1)) if match else None


def _amount(text: str) -> int:
    match = re.fullmatch(r"\s*(\d+)\s*([KMG]iB|B)?\s*", text or "")
    return int(match.group(1)) * _UNITS[match.group(2) or ""] if match else 0


def engine_label(name: str) -> str:
    return _ENGINE_NAMES.get(name, name.replace("_", " ").capitalize())


# --- the device behind a GPU entry -------------------------------------------

def _device(gpu: Dict[str, Any], sys_root: str) -> Tuple[str, Dict[str, str]]:
    """(device path, {node name: "major:minor"}) from the DRM nodes of a GPU."""
    device = ""
    nodes: Dict[str, str] = {}
    for node in gpu.get("drm_nodes") or []:
        name = os.path.basename(node)
        drm = os.path.join(sys_root, "class/drm", name)
        if not device:
            link = os.path.join(drm, "device")
            device = os.path.realpath(link) if os.path.exists(link) else ""
        nodes[name] = _read(os.path.join(drm, "dev"))
    return device, nodes


# --- samples -------------------------------------------------------------------

def _gpu_stats(device: str) -> Optional[Dict[str, Any]]:
    """Per-queue busy time of drivers with a gpu_stats file (V3D):
    queue  timestamp  jobs  runtime, both times in ns."""
    text = _read(os.path.join(device, "gpu_stats"))
    if not text:
        return None
    queues: Dict[str, int] = {}
    stamp = None
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or not fields[1].isdigit() or not fields[3].isdigit():
            continue
        stamp = int(fields[1])
        queues[fields[0]] = int(fields[3])
    return {"time": stamp, "queues": queues} if queues and stamp else None


def _fdinfo(path: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    try:
        with open(path) as handle:
            for line in handle:
                key, separator, value = line.partition(":")
                if separator:
                    fields[key.strip()] = value.strip()
    except OSError:
        pass
    return fields


def _device_number(fd_path: str) -> Optional[str]:
    """"major:minor" of an open character device; holds inside containers."""
    try:
        info = os.stat(fd_path)
    except OSError:
        return None
    if not stat.S_ISCHR(info.st_mode):
        return None
    return f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"


def _clients(driver: str, nodes: Dict[str, str], proc_root: str) -> Tuple[Optional[Dict[str, Dict[str, Any]]], bool]:
    """Each DRM client of the device once, with the first process holding
    it (None when the processes cannot be read), and whether every open
    DRM file was matched by device number."""
    clients: Dict[str, Dict[str, Any]] = {}
    exact = True
    try:
        pids = sorted((entry for entry in os.listdir(proc_root) if entry.isdigit()), key=int)
    except OSError:
        return None, False
    for pid in pids:
        fd_dir = os.path.join(proc_root, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            fd_path = os.path.join(fd_dir, fd)
            try:
                target = os.readlink(fd_path)
            except OSError:
                continue
            if not target.startswith("/dev/dri/"):
                continue
            number = _device_number(fd_path)
            if number is None:
                if not os.path.lexists(fd_path):
                    continue
                # The platform driver name may differ from the DRM one, so
                # the node name and driver are only a fallback.
                exact = False
                if os.path.basename(target) not in nodes:
                    continue
            elif number not in nodes.values():
                continue
            fields = _fdinfo(os.path.join(proc_root, pid, "fdinfo", fd))
            client_id = fields.get("drm-client-id", "")
            if not client_id or client_id in clients:
                continue
            if number is None and fields.get("drm-driver") != driver:
                continue
            clients[client_id] = {
                "pid": int(pid),
                "name": _read(os.path.join(proc_root, pid, "comm")) or "Unknown",
                "engines": _client_engines(fields),
                "memory": _client_memory(fields),
            }
    return clients, exact


def _client_engines(fields: Dict[str, str]) -> Dict[str, Tuple[int, int]]:
    """engine -> (busy ns, capacity)."""
    engines = {}
    for key, value in fields.items():
        if not key.startswith("drm-engine-") or key.startswith("drm-engine-capacity-"):
            continue
        name = key[len("drm-engine-"):]
        busy = _int(value)
        if busy is None:
            continue
        capacity = _int(fields.get(f"drm-engine-capacity-{name}", "1")) or 1
        engines[name] = (busy, max(capacity, 1))
    return engines


def _client_memory(fields: Dict[str, str]) -> Dict[str, int]:
    """total / resident / shared bytes summed over the memory regions."""
    memory: Dict[str, int] = {}
    for key, value in fields.items():
        match = _MEMORY_KEY.match(key)
        if match:
            memory[match.group(1)] = memory.get(match.group(1), 0) + _amount(value)
        elif _LEGACY_MEMORY_KEY.match(key):
            memory["total"] = memory.get("total", 0) + _amount(value)
    return memory


def _sample(device: str, driver: str, nodes: Dict[str, str], proc_root: str) -> Dict[str, Any]:
    clients, exact = _clients(driver, nodes, proc_root)
    return {
        "mono": time.monotonic_ns(),
        "stats": _gpu_stats(device),
        "clients": clients,
        "exact": exact,
        # The driver has been seen reporting engine time in fdinfo
        "engine_time": any(client["engines"] for client in (clients or {}).values()),
    }


def _sample_pair(key: str, device: str, driver: str, nodes: Dict[str, str],
                 proc_root: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    with _lock:
        previous = stored = _samples.get(key)
    current = _sample(device, driver, nodes, proc_root)
    age = (current["mono"] - previous["mono"]) / 1e9 if previous else None
    if age is None or not MIN_SAMPLE_AGE <= age <= MAX_SAMPLE_AGE:
        previous = current
        time.sleep(FIRST_SAMPLE_GAP)
        current = _sample(device, driver, nodes, proc_root)
    current["engine_time"] = bool(current["engine_time"] or previous["engine_time"]
                                  or (stored and stored.get("engine_time")))
    with _lock:
        _samples[key] = current
    return previous, current


def _percent(busy: int, wall: int, capacity: int = 1) -> Optional[float]:
    if wall <= 0 or busy < 0:
        return None
    return round(min(100.0, busy * 100.0 / wall / capacity), 1)


def queue_load(previous: Optional[Dict[str, Any]], current: Optional[Dict[str, Any]]) -> Dict[str, float]:
    """Busy percent of each gpu_stats queue between two samples."""
    if not previous or not current:
        return {}
    wall = current["time"] - previous["time"]
    load = {}
    for queue, runtime in current["queues"].items():
        if queue in previous["queues"]:
            value = _percent(runtime - previous["queues"][queue], wall)
            if value is not None:
                load[queue] = value
    return load


def client_load(previous: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    """client id -> engine -> busy percent between two samples."""
    wall = current["mono"] - previous["mono"]
    load: Dict[str, Dict[str, float]] = {}
    for client_id, client in (current["clients"] or {}).items():
        before = (previous["clients"] or {}).get(client_id, {}).get("engines", {})
        engines = {}
        for engine, (busy, capacity) in client["engines"].items():
            if engine in before:
                value = _percent(busy - before[engine][0], wall, capacity)
                if value is not None:
                    engines[engine] = value
        load[client_id] = engines
    return load


# --- devfreq, clock, temperature, memory ---------------------------------------

def _devfreq(device: str, sys_root: str) -> str:
    root = os.path.join(sys_root, "class/devfreq")
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return ""
    for entry in entries:
        link = os.path.join(root, entry, "device")
        if os.path.exists(link) and os.path.realpath(link) == device:
            return os.path.join(root, entry)
    return ""


def _mhz(hz: Optional[int]) -> Optional[int]:
    # Clocks without a limit report ULONG_MAX as their maximum
    if not hz or hz <= 0 or hz > 10 ** 11:
        return None
    return round(hz / 1_000_000)


def _clock_name(device: str, debugfs: str) -> str:
    """The clock whose consumer is the device, from the clock summary."""
    if device in _clock_names:
        return _clock_names[device]
    consumer = os.path.basename(device)
    found: List[Tuple[str, str]] = []
    name = ""
    text = _read(os.path.join(debugfs, "clk/clk_summary"))
    if "consumer" in text:
        for line in text.splitlines()[3:]:
            fields = line.split()
            if len(fields) >= 3:
                name = fields[0]
            if len(fields) >= 2 and name and fields[-2] == consumer:
                found.append((name, fields[-1]))
    preferred = [n for n, con_id in found if con_id in ("core", "gpu", "shader", "no_connection_id")]
    result = (preferred or [n for n, _ in found] or [""])[0]
    if text:
        _clock_names[device] = result
    return result


def _drives_display(nodes: Dict[str, str], sys_root: str) -> bool:
    """Whether the DRM device also has connectors: then it is a display
    controller and its own clocks are not the GPU clock."""
    try:
        entries = os.listdir(os.path.join(sys_root, "class/drm"))
    except OSError:
        return False
    cards = [name for name in nodes if name.startswith("card")]
    return any(entry.startswith(f"{card}-") for card in cards for entry in entries)


def _clock(device: str, devfreq: str, debugfs: str, display: bool) -> Tuple[Optional[int], Optional[int]]:
    """(current, maximum) graphics clock in MHz."""
    if devfreq:
        current = _mhz(_int(_read(os.path.join(devfreq, "cur_freq"))))
        if current:
            return current, _mhz(_int(_read(os.path.join(devfreq, "max_freq"))))
    if display:
        return None, None
    name = _clock_name(device, debugfs)
    if not name:
        return None, None
    folder = os.path.join(debugfs, "clk", name)
    return _mhz(_int(_read(os.path.join(folder, "clk_rate")))), \
        _mhz(_int(_read(os.path.join(folder, "clk_max_rate"))))


def _profiling_off(device: str, nodes: Dict[str, str], debugfs: str) -> bool:
    """Drivers with a profiling switch (panfrost, panthor) report no engine
    time, or zeros, in fdinfo while it is off."""
    values = [_read(os.path.join(device, "profiling"))]
    values += [_read(os.path.join(debugfs, "dri", number.partition(":")[2], "profile"))
               for number in nodes.values() if number.partition(":")[2]]
    return "0" in values


def _devfreq_load(devfreq: str) -> Optional[float]:
    # Vendor kernels write "<load>@<freq>Hz"; mainline has no such file
    value = _int(_read(os.path.join(devfreq, "load"))) if devfreq else None
    return float(value) if value is not None and 0 <= value <= 100 else None


def temperature(sys_root: str) -> Tuple[Optional[float], Optional[str]]:
    """(degrees, "gpu" | "soc"): a GPU thermal zone, else the zone the
    Monitor reads as the CPU of the SoC."""
    root = os.path.join(sys_root, "class/thermal")
    try:
        entries = sorted(entry for entry in os.listdir(root) if entry.startswith("thermal_zone"))
    except OSError:
        return None, None
    gpu, soc = [], []
    for entry in entries:
        zone_type = _read(os.path.join(root, entry, "type"))
        millidegrees = _int(_read(os.path.join(root, entry, "temp")))
        if millidegrees is None or not -40000 <= millidegrees <= 150000:
            continue
        degrees = round(millidegrees / 1000, 1)
        if _GPU_ZONE.search(zone_type.lower()):
            gpu.append(degrees)
        elif cpu_sensors.measures_cpu(zone_type):
            soc.append((cpu_sensors.rank(zone_type), entry, degrees))
    if gpu:
        return max(gpu), "gpu"
    if soc:
        return min(soc)[-1], "soc"
    return None, None


def _bo_stats_bytes(nodes: Dict[str, str], debugfs: str) -> Optional[int]:
    """Memory the driver has allocated for buffers, when its debugfs says."""
    for number in nodes.values():
        minor = number.partition(":")[2]
        text = _read(os.path.join(debugfs, "dri", minor, "bo_stats")) if minor else ""
        match = re.search(r"allocated bo size \(kb\):\s*(\d+)", text)
        if match:
            return int(match.group(1)) * 1024
    return None


def _megabytes(size: int) -> str:
    value = size / 1024 ** 2
    return f"{value:.1f} MB" if 0 < value < 10 else f"{round(value)} MB"


# --- the realtime answer ---------------------------------------------------------

def realtime(gpu: Dict[str, Any], sys_root: str = SYS, proc_root: str = PROC,
             debugfs: str = DEBUGFS) -> Dict[str, Any]:
    """The realtime fields of the GPU modal for a platform GPU; fields
    without data are left out."""
    device, nodes = _device(gpu, sys_root)
    data: Dict[str, Any] = {"has_monitoring_tool": False, "processes": [], "engines": []}
    if not device:
        return data
    driver = gpu.get("pci_driver") or ""
    previous, current = _sample_pair(device, device, driver, nodes, proc_root)

    queues = queue_load(previous["stats"], current["stats"])
    fdinfo_time = not queues and not _profiling_off(device, nodes, debugfs)
    per_client = client_load(previous, current) if queues or fdinfo_time else {}
    utilization = None
    engines: Dict[str, float] = {}
    if queues:
        engines = queues
        # Queues overlap in time, so their sum would overstate the load:
        # the busiest GPU queue is the share of time the GPU was working.
        utilization = max((v for q, v in queues.items() if q not in _CPU_QUEUES), default=0.0)
    else:
        devfreq_load = _devfreq_load(_devfreq(device, sys_root))
        for client in per_client.values():
            for engine, value in client.items():
                engines[engine] = round(min(100.0, engines.get(engine, 0.0) + value), 1)
        if devfreq_load is not None:
            utilization = devfreq_load
        elif engines:
            utilization = max(engines.values())
        elif fdinfo_time and current["engine_time"] and current["exact"] and current["clients"] == {}:
            # Nothing has the device open, so nothing can be running on it
            utilization = 0.0

    clock, clock_max = _clock(device, _devfreq(device, sys_root), debugfs,
                              _drives_display(nodes, sys_root))
    degrees, source = temperature(sys_root)

    processes = []
    private = largest_shared = 0
    reported = False
    for client_id, client in (current["clients"] or {}).items():
        memory = client["memory"]
        entry: Dict[str, Any] = {
            "name": client["name"],
            "pid": client["pid"],
            "engines": {engine_label(engine): f"{value:.1f}%"
                        for engine, value in per_client.get(client_id, {}).items()
                        if engine not in _HIDDEN_ENGINES},
        }
        if memory:
            resident = memory.get("resident", memory.get("total", 0))
            shared = min(memory.get("shared", 0), resident)
            entry["memory"] = {"total": memory.get("total", resident),
                               "shared": shared,
                               "resident": resident}
            private += resident - shared
            largest_shared = max(largest_shared, shared)
            reported = True
        processes.append(entry)

    # What the driver allocated is exact. Clients report the buffers they
    # share in each of them, so those are counted once.
    used = _bo_stats_bytes(nodes, debugfs)
    if used is None and reported:
        used = private + largest_shared

    data["processes"] = processes
    data["engines"] = [{"name": engine_label(name), "utilization": value}
                       for name, value in engines.items() if name not in _HIDDEN_ENGINES]
    if utilization is not None:
        data["utilization_gpu"] = round(utilization, 1)
    if clock:
        data["clock_graphics"] = f"{clock} MHz"
    if clock_max:
        data["clock_graphics_max"] = f"{clock_max} MHz"
    if degrees is not None:
        data["temperature"] = degrees
        data["temperature_source"] = source
    if used is not None:
        data["shared_memory_used"] = _megabytes(used)
    data["has_monitoring_tool"] = utilization is not None or bool(clock)
    return data
