"""Read zram swap metrics from procfs and sysfs."""

import re
from pathlib import Path

# Below this much stored data the counters describe a few near-empty pages,
# and their ratio says nothing about how the data compresses.
MIN_MEANINGFUL_BYTES = 1024 * 1024

# The kernel reports bd_stat counters in 4 KiB units whatever the page size.
BD_STAT_UNIT = 4096


def compression_ratio(original, compressed):
    """Stored data over its compressed size, or None while too little is stored."""
    if original < MIN_MEANINGFUL_BYTES or compressed <= 0:
        return None
    return original / compressed


def saved_bytes(original, memory_used):
    """Memory the device saves, or None while too little is stored."""
    if original < MIN_MEANINGFUL_BYTES:
        return None
    return max(0, original - memory_used)


def _swap_usage(swaps_path):
    usage = {}
    try:
        lines = Path(swaps_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return usage

    for line in lines[1:]:
        fields = line.split()
        if len(fields) < 4:
            continue
        name = Path(fields[0]).name
        if not re.fullmatch(r"zram\d+", name):
            continue
        try:
            usage[name] = int(fields[3]) * 1024
        except ValueError:
            continue
    return usage


def _writeback(device_path, sys_block_root):
    """Backing device of the writeback feature, its file and the bytes written to it."""
    try:
        backing = (device_path / "backing_dev").read_text(encoding="utf-8").strip()
    except OSError:
        backing = ""
    if not backing or backing == "none":
        return {"backing_device": None, "backing_file": None, "written_back_bytes": None}

    backing_file = None
    name = Path(backing).name
    if re.fullmatch(r"loop\d+", name):
        try:
            backing_file = (Path(sys_block_root) / name / "loop" / "backing_file").read_text(
                encoding="utf-8").strip() or None
        except OSError:
            backing_file = None

    written = None
    try:
        counters = (device_path / "bd_stat").read_text(encoding="utf-8").split()
        written = int(counters[0]) * BD_STAT_UNIT if counters else None
    except (OSError, ValueError):
        written = None
    return {"backing_device": backing, "backing_file": backing_file, "written_back_bytes": written}


def read_zram_metrics(sys_block_root="/sys/block", swaps_path="/proc/swaps"):
    """Return zram device counters with byte units and active swap usage."""
    root = Path(sys_block_root)
    try:
        device_paths = sorted(
            path for path in root.iterdir()
            if path.is_dir() and re.fullmatch(r"zram\d+", path.name)
        )
    except OSError:
        device_paths = []

    swap_usage = _swap_usage(swaps_path)
    devices = []
    for path in device_paths:
        try:
            capacity = int((path / "disksize").read_text(encoding="utf-8").strip())
            counters = (path / "mm_stat").read_text(encoding="utf-8").split()
            if len(counters) < 3:
                continue
            original, compressed, memory_used = map(int, counters[:3])
            if min(capacity, original, compressed, memory_used) < 0:
                continue
            algorithms = (path / "comp_algorithm").read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue

        selected = re.search(r"\[([^\]]+)\]", algorithms)
        devices.append({
            "name": path.name,
            "active": path.name in swap_usage,
            "capacity_bytes": capacity,
            "swap_used_bytes": swap_usage.get(path.name, 0),
            "original_bytes": original,
            "compressed_bytes": compressed,
            "memory_used_bytes": memory_used,
            "algorithm": selected.group(1) if selected else None,
            "compression_ratio": compression_ratio(original, compressed),
            "saved_bytes": saved_bytes(original, memory_used),
            **_writeback(path, root),
        })

    return {"available": bool(devices), "devices": devices}
