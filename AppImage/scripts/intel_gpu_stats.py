"""Live data of Intel GPUs.

i915: intel_gpu_top -J. Its JSON is parsed here (parse_intel_gpu_top), with
the engine names of every version (``Render/3D``, ``Render/3D/0``,
``Compute``...) and busy values given as numbers or strings.

xe: intel_gpu_top refuses xe devices, so the data comes from the kernel:
- Engine load and processes: the DRM clients in /proc/<pid>/fdinfo. xe
  reports drm-cycles-<class> against drm-total-cycles-<class>; i915 reports
  drm-engine-<class> in ns. Both are read, filtered by drm-pdev.
- Clock: <device>/tile*/gt*/freq0/act_freq.
- Power: the package RAPL counter, as intel_gpu_top reports for an iGPU.

Load needs two samples: the previous one is kept per device, and the first
call takes a second one after a short pause.
"""

import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

PROC = "/proc"
PCI_DEVICES = "/sys/bus/pci/devices"

FIRST_SAMPLE_GAP = 0.25
MIN_SAMPLE_AGE = 0.2
MAX_SAMPLE_AGE = 15.0

# Engine classes as intel_gpu_top names them, from the fdinfo keys of xe
# (rcs, bcs...) and i915 (render, copy...).
ENGINE_LABELS = {
    "rcs": "Render/3D",
    "bcs": "Blitter",
    "vcs": "Video",
    "vecs": "VideoEnhance",
    "ccs": "Compute",
    "render": "Render/3D",
    "copy": "Blitter",
    "video": "Video",
    "video-enhance": "VideoEnhance",
    "compute": "Compute",
}
# The four engines the Monitor shows as fields of their own.
MAIN_ENGINES = ("Render/3D", "Blitter", "Video", "VideoEnhance")
_ENGINE_ALIASES = {
    "render": "Render/3D",
    "render/3d": "Render/3D",
    "rcs": "Render/3D",
    "blitter": "Blitter",
    "copy": "Blitter",
    "bcs": "Blitter",
    "video": "Video",
    "vcs": "Video",
    "videoenhance": "VideoEnhance",
    "video-enhance": "VideoEnhance",
    "vecs": "VideoEnhance",
    "compute": "Compute",
    "ccs": "Compute",
}

_UNITS = {"": 1, "B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3}
_MEMORY_KEY = re.compile(r"^drm-(total|resident|shared)-(.+)$")
_INSTANCE_SUFFIX = re.compile(r"/\d+$")

_samples: Dict[str, Dict[str, Any]] = {}
_lock = threading.Lock()


def pci_address(slot: str) -> str:
    slot = (slot or "").strip()
    if not slot:
        return ""
    return slot if slot.count(":") >= 2 else f"0000:{slot}"


def _float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None  # NaN


def _int(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip().split()[0])
    except (ValueError, IndexError):
        return None


def _amount(text: str) -> int:
    match = re.fullmatch(r"\s*(\d+)\s*([KMG]iB|B)?\s*", text or "")
    return int(match.group(1)) * _UNITS[match.group(2) or ""] if match else 0


def engine_label(name: str) -> str:
    """The intel_gpu_top class name of an engine key in any of its forms."""
    base = _INSTANCE_SUFFIX.sub("", (name or "").strip())
    return _ENGINE_ALIASES.get(base.lower(), base)


def _pct(value: float) -> str:
    return f"{max(0.0, min(value, 100.0)):.1f}%"


# ── intel_gpu_top (i915) ─────────────────────────────────────────────────


def pick_intel_gpu_top_sample(samples: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The sample to show out of those intel_gpu_top printed: the first one
    covers only the few milliseconds since it started, so the latest sample
    of a real period wins, and one with clients before one without."""
    if not samples:
        return None

    def period_ms(sample):
        period = sample.get("period") if isinstance(sample.get("period"), dict) else {}
        return _float(period.get("duration")) or 0.0

    usable = [s for s in samples if isinstance(s, dict)]
    full = [s for s in usable if period_ms(s) >= 100] or usable
    with_clients = [s for s in full if s.get("clients")]
    chosen = (with_clients or full)
    return chosen[-1] if chosen else None


def parse_intel_gpu_top(sample: Dict[str, Any]) -> Dict[str, Any]:
    """Engines, processes, clock and power of one intel_gpu_top -J sample.

    Engine load is per class: instances of a class (Video/0, Video/1) count
    by the busiest one. Returns {'engines': {label: busy}, 'processes': [...],
    'clock_mhz': float|None, 'power_w': float|None}."""
    engines: Dict[str, float] = {}
    raw_engines = sample.get("engines") if isinstance(sample, dict) else None
    if isinstance(raw_engines, dict):
        for name, data in raw_engines.items():
            busy = _float(data.get("busy")) if isinstance(data, dict) else None
            if busy is None:
                continue
            label = engine_label(name)
            engines[label] = max(engines.get(label, 0.0), busy)

    processes = []
    clients = sample.get("clients") if isinstance(sample, dict) else None
    if isinstance(clients, dict):
        clients = list(clients.values())
    for client in clients if isinstance(clients, list) else []:
        if not isinstance(client, dict):
            continue
        memory = client.get("memory") if isinstance(client.get("memory"), dict) else {}
        system = memory.get("system") if isinstance(memory.get("system"), dict) else {}
        process_engines: Dict[str, float] = {}
        classes = client.get("engine-classes")
        if isinstance(classes, dict):
            for name, data in classes.items():
                busy = _float(data.get("busy")) if isinstance(data, dict) else _float(data)
                if busy is None:
                    continue
                label = engine_label(name)
                process_engines[label] = max(process_engines.get(label, 0.0), busy)
        processes.append({
            "name": str(client.get("name") or "Unknown"),
            "pid": str(client.get("pid") or "Unknown"),
            "memory": {
                "total": _int(system.get("total", 0)) or 0,
                "shared": _int(system.get("shared", 0)) or 0,
                "resident": _int(system.get("resident", 0)) or 0,
            },
            "engines": {label: _pct(busy) for label, busy in process_engines.items()},
            "_busy": process_engines,
        })

    clock = None
    frequency = sample.get("frequency") if isinstance(sample, dict) else None
    if isinstance(frequency, dict):
        actual = _float(frequency.get("actual"))
        requested = _float(frequency.get("requested"))
        clock = actual if actual else requested

    power = None
    power_data = sample.get("power") if isinstance(sample, dict) else None
    if isinstance(power_data, dict):
        # The GPU rail reads 0 on integrated GPUs: the package is what moves.
        power = _float(power_data.get("Package"))
        if power is None:
            power = _float(power_data.get("GPU"))

    return {"engines": engines, "processes": processes, "clock_mhz": clock, "power_w": power}


def apply_engine_data(detailed_info: Dict[str, Any], engines: Dict[str, float],
                      processes: List[Dict[str, Any]]) -> None:
    """Fill the engine fields the Monitor shows. The engine load the
    processes add up to wins when they report any; else the global one."""
    from_clients: Dict[str, float] = {}
    for process in processes:
        for label, busy in (process.pop("_busy", None) or {}).items():
            from_clients[label] = from_clients.get(label, 0.0) + busy
    final = from_clients if any(v > 0 for v in from_clients.values()) else engines
    final = {label: min(busy, 100.0) for label, busy in final.items()}
    detailed_info["engine_render"] = _pct(final.get("Render/3D", 0.0))
    detailed_info["engine_blitter"] = _pct(final.get("Blitter", 0.0))
    detailed_info["engine_video"] = _pct(final.get("Video", 0.0))
    detailed_info["engine_video_enhance"] = _pct(final.get("VideoEnhance", 0.0))
    detailed_info["utilization_gpu"] = _pct(max(final.values()) if final else 0.0)
    detailed_info["processes"] = processes


# ── fdinfo (xe, and i915 as well) ────────────────────────────────────────


def _fdinfo(path: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                key, sep, value = line.partition(":")
                if sep:
                    fields[key.strip()] = value.strip()
    except OSError:
        pass
    return fields


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def client_counters(fields: Dict[str, str]) -> Dict[str, Tuple[str, int, Optional[int], int]]:
    """engine label -> (kind, busy, total, capacity) of one DRM client.
    kind 'cycles' (xe: busy and total GPU ticks) or 'ns' (i915: busy time)."""
    counters: Dict[str, Tuple[str, int, Optional[int], int]] = {}
    for key, value in fields.items():
        if key.startswith("drm-cycles-"):
            name = key[len("drm-cycles-"):]
            busy = _int(value)
            total = _int(fields.get(f"drm-total-cycles-{name}", ""))
            if busy is None or total is None:
                continue
            kind = "cycles"
        elif key.startswith("drm-engine-") and not key.startswith("drm-engine-capacity-"):
            name = key[len("drm-engine-"):]
            busy = _int(value)
            total = None
            if busy is None:
                continue
            kind = "ns"
        else:
            continue
        capacity = _int(fields.get(f"drm-engine-capacity-{name}", "1")) or 1
        label = ENGINE_LABELS.get(name, name)
        counters[label] = (kind, busy, total, max(capacity, 1))
    return counters


def client_memory(fields: Dict[str, str]) -> Dict[str, int]:
    """total / resident / shared bytes summed over the memory regions."""
    memory = {"total": 0, "resident": 0, "shared": 0}
    for key, value in fields.items():
        match = _MEMORY_KEY.match(key)
        if match:
            memory[match.group(1)] += _amount(value)
    return memory


def read_clients(address: str, proc_root: str = PROC,
                 drivers: Tuple[str, ...] = ("xe", "i915")) -> Dict[str, Dict[str, Any]]:
    """The DRM clients of the GPU at `address`, each counted once."""
    clients: Dict[str, Dict[str, Any]] = {}
    try:
        pids = [entry for entry in os.listdir(proc_root) if entry.isdigit()]
    except OSError:
        return clients
    for pid in pids:
        fd_dir = os.path.join(proc_root, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                if not os.readlink(os.path.join(fd_dir, fd)).startswith("/dev/dri/"):
                    continue
            except OSError:
                continue
            fields = _fdinfo(os.path.join(proc_root, pid, "fdinfo", fd))
            if fields.get("drm-driver") not in drivers or fields.get("drm-pdev") != address:
                continue
            client_id = fields.get("drm-client-id", "")
            if not client_id or client_id in clients:
                continue
            clients[client_id] = {
                "pid": pid,
                "name": _read(os.path.join(proc_root, pid, "comm")) or "Unknown",
                "counters": client_counters(fields),
                "memory": client_memory(fields),
            }
    return clients


def client_load(before: Dict[str, Any], after: Dict[str, Any], elapsed_ns: int) -> Dict[str, float]:
    """Busy % of each engine class of one client between two samples."""
    load: Dict[str, float] = {}
    for label, (kind, busy, total, capacity) in after["counters"].items():
        previous = before["counters"].get(label)
        if not previous or previous[0] != kind:
            continue
        busy_delta = busy - previous[1]
        if kind == "cycles":
            window = (total or 0) - (previous[2] or 0)
        else:
            window = elapsed_ns
        if busy_delta < 0 or window <= 0:
            continue
        load[label] = min(busy_delta / window / capacity * 100.0, 100.0)
    return load


def _sample(address: str, proc_root: str) -> Dict[str, Any]:
    return {"mono": time.monotonic_ns(), "clients": read_clients(address, proc_root)}


def fdinfo_usage(address: str, proc_root: str = PROC, sleep=time.sleep) -> Dict[str, Any]:
    """Engine load and processes of the GPU at `address` from fdinfo."""
    address = pci_address(address)
    with _lock:
        previous = _samples.get(address)
    current = _sample(address, proc_root)
    age = (current["mono"] - previous["mono"]) / 1e9 if previous else None
    if age is None or not MIN_SAMPLE_AGE <= age <= MAX_SAMPLE_AGE:
        previous = current
        sleep(FIRST_SAMPLE_GAP)
        current = _sample(address, proc_root)
    with _lock:
        _samples[address] = current
    return usage_between(previous, current)


def usage_between(previous: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    elapsed = max(current["mono"] - previous["mono"], 1)
    engines: Dict[str, float] = {}
    processes = []
    for client_id, client in current["clients"].items():
        before = previous["clients"].get(client_id)
        load = client_load(before, client, elapsed) if before else {}
        for label in client["counters"]:
            engines.setdefault(label, 0.0)
        for label, busy in load.items():
            engines[label] = min(engines.get(label, 0.0) + busy, 100.0)
        processes.append({
            "name": client["name"],
            "pid": client["pid"],
            "memory": dict(client["memory"]),
            "engines": {label: _pct(busy) for label, busy in load.items()},
        })
    return {"engines": engines, "processes": processes}


# ── sysfs (xe) ───────────────────────────────────────────────────────────


def _gt_dirs(device: str) -> List[str]:
    found = []
    try:
        tiles = sorted(t for t in os.listdir(device) if re.fullmatch(r"tile\d+", t))
    except OSError:
        return found
    for tile in tiles:
        tile_dir = os.path.join(device, tile)
        try:
            gts = sorted(g for g in os.listdir(tile_dir) if re.fullmatch(r"gt\d+", g))
        except OSError:
            continue
        found.extend(os.path.join(tile_dir, gt) for gt in gts)
    return found


def xe_frequency(address: str, pci_root: str = PCI_DEVICES) -> Tuple[Optional[int], Optional[int]]:
    """(actual, max) MHz of the first GT of an xe device that reports them."""
    device = os.path.join(pci_root, pci_address(address))
    for gt in _gt_dirs(device):
        freq = os.path.join(gt, "freq0")
        actual = _int(_read(os.path.join(freq, "act_freq")))
        maximum = _int(_read(os.path.join(freq, "rp0_freq"))) or _int(_read(os.path.join(freq, "max_freq")))
        if actual is not None or maximum is not None:
            return actual, maximum
    return None, None


def xe_realtime(address: str, package_power_w: Optional[float] = None,
                proc_root: str = PROC, pci_root: str = PCI_DEVICES,
                sleep=time.sleep) -> Dict[str, Any]:
    """The detailed-info fields of an Intel GPU driven by xe."""
    info: Dict[str, Any] = {}
    usage = fdinfo_usage(address, proc_root, sleep)
    engines = usage["engines"]
    for label in MAIN_ENGINES:
        engines.setdefault(label, 0.0)
    info["engine_render"] = _pct(engines["Render/3D"])
    info["engine_blitter"] = _pct(engines["Blitter"])
    info["engine_video"] = _pct(engines["Video"])
    info["engine_video_enhance"] = _pct(engines["VideoEnhance"])
    info["utilization_gpu"] = _pct(max(engines.values()))
    info["processes"] = usage["processes"]
    actual, maximum = xe_frequency(address, pci_root)
    if actual is not None:
        info["clock_graphics"] = f"{actual} MHz"
    if maximum:
        info["clock_graphics_max"] = f"{maximum} MHz"
    if package_power_w is not None:
        info["power_draw"] = f"{package_power_w:.2f} W"
    # The kernel always answers: the load is real even with no clients.
    info["has_monitoring_tool"] = True
    return info
