"""
Installed memory, from the most detailed source the hardware publishes.

Sources, in order: SMBIOS memory devices (dmidecode), EDAC memory
controllers, the device tree memory nodes and, last, /proc/meminfo. Type,
speed and error correction are only reported when the source gives them;
nothing is inferred from the board or the SoC.
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

_UNITS_KB = {"KB": 1, "MB": 1024, "GB": 1024 ** 2, "TB": 1024 ** 3}
_UNKNOWN = {"", "unknown", "not specified", "not provided", "other", "none"}


def _size_kb(text: str) -> float:
    """dmidecode sizes ("32 GB", "8192 MB") in KB; 0 when there is no module."""
    parts = (text or "").split()
    try:
        if len(parts) >= 2:
            return float(parts[0]) * _UNITS_KB.get(parts[1].upper(), 1)
        return float(parts[0]) if parts else 0
    except ValueError:
        return 0


def _known(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return value if value.lower() not in _UNKNOWN else None


# Where a slot sits, from how the firmware names it. Board vendors differ:
# "P0 CHANNEL A" in Bank Locator, "ChannelA-DIMM0", "CPU1_DIMM_A1",
# "P1-DIMMA1" or "PROC 1 DIMM 3" in Locator. Anything else gives nothing,
# so the page lists the slots by their own names instead of guessing.
_CHANNEL = re.compile(r"channel\s*[_-]?\s*([a-z0-9]+)", re.I)
_DIMM_LETTER = re.compile(r"dimm\s*[_-]?\s*([a-h])\d", re.I)
_CPU = re.compile(r"\b(?:proc|cpu|socket)\s*[_-]?\s*(\d+)", re.I)
_CPU_P = re.compile(r"^p(\d+)(?=[\s_-])", re.I)
_CONTROLLER = re.compile(r"controller\s*[_-]?\s*(\d+)", re.I)


def _location(locator: str, bank: str) -> Dict[str, Any]:
    locator, bank = locator or "", _known(bank) or ""
    channel = None
    for text in (bank, locator):
        match = _CHANNEL.search(text)
        if match:
            channel = match.group(1).upper()
            break
    if channel is None:
        match = _DIMM_LETTER.search(locator)
        channel = match.group(1).upper() if match else None
    # Intel names a channel per controller: Controller0-ChannelA and
    # Controller1-ChannelA are two channels.
    controller = _CONTROLLER.search(locator)
    if channel is not None and controller:
        channel = controller.group(1) + channel
    cpu = None
    for text in (locator, bank):
        match = _CPU.search(text) or _CPU_P.search(text)
        if match:
            cpu = int(match.group(1))
            break
    return {"cpu": cpu, "channel": channel}


def parse_dmidecode_memory(text: str) -> Dict[str, Any]:
    """Modules, slots and error correction from `dmidecode -t memory`.

    Every Memory Device is a slot; it holds a module when its size parses
    to more than zero ("No Module Installed" does not).
    """
    arrays: List[Dict[str, str]] = []
    devices: List[Dict[str, str]] = []
    current: Optional[Dict[str, str]] = None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped == "Memory Device":
            current = {}
            devices.append(current)
            continue
        if stripped == "Physical Memory Array":
            current = {}
            arrays.append(current)
            continue
        if line.startswith("Handle "):
            current = None
            continue
        if current is None or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        current[key.strip()] = value.strip()

    modules = []
    slots = []
    for dev in devices:
        size_kb = _size_kb(dev.get("Size", ""))
        place = _location(dev.get("Locator", ""), dev.get("Bank Locator", ""))
        slots.append({"slot": dev.get("Locator", ""), "size": max(size_kb, 0), **place})
        if size_kb <= 0:
            continue
        module: Dict[str, Any] = {"size": size_kb, "size_text": dev.get("Size", ""), **place}
        for key, name in (("Locator", "slot"), ("Type", "type"),
                          ("Configured Memory Speed", "configured_speed"),
                          ("Speed", "max_speed"), ("Manufacturer", "manufacturer"),
                          ("Serial Number", "serial"), ("Form Factor", "form_factor"),
                          ("Part Number", "part_number")):
            if key in dev:
                module[name] = dev[key]
        # The voltage the firmware set, such as "1.2 V"; unknown values are left out.
        voltage = dev.get("Configured Voltage", "")
        if re.fullmatch(r"\d+(?:\.\d+)?\s*V", voltage):
            module["voltage"] = voltage
        # Registered (buffered) modules are server memory: RDIMM.
        detail = dev.get("Type Detail", "")
        # "Unbuffered (Unregistered)" is the ordinary desktop module.
        if re.search(r"(?<!un)(registered|buffered)", detail.lower()):
            module["registered"] = True
        rank = dev.get("Rank", "")
        if rank.isdigit() and int(rank) > 0:
            module["rank"] = int(rank)
        part = _known(module.get("part_number"))
        if part:
            module["part_number"] = part
        else:
            module.pop("part_number", None)
        modules.append(module)

    # Processors numbered from 0 (P0, Node0) are shown from 1, like PROC 1.
    cpus = {entry["cpu"] for entry in slots if entry["cpu"] is not None}
    if cpus and min(cpus) == 0:
        for entry in slots + modules:
            if entry.get("cpu") is not None:
                entry["cpu"] += 1

    ecc = None
    max_kb = 0.0
    for array in arrays:
        if array.get("Use", "System Memory") != "System Memory":
            continue
        if ecc is None and array.get("Error Correction Type"):
            ecc = array["Error Correction Type"]
        max_kb += _size_kb(array.get("Maximum Capacity", ""))

    return {
        "modules": modules,
        "slots": slots,
        "slots_total": len(devices) or None,
        "slots_empty": len(devices) - len(modules),
        "error_correction": ecc,
        "max_capacity_kb": max_kb or None,
    }


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def read_edac_modules(root: Path) -> List[Dict[str, Any]]:
    """DIMMs the memory controllers report, for hosts without SMBIOS tables."""
    base = root / "sys/devices/system/edac/mc"
    modules = []
    try:
        controllers = sorted(base.glob("mc[0-9]*"))
    except OSError:
        return modules
    for controller in controllers:
        dimms = sorted(controller.glob("dimm[0-9]*")) or sorted(controller.glob("rank[0-9]*"))
        for dimm in dimms:
            try:
                size_mb = int(_read(dimm / "size"))
            except ValueError:
                continue
            if size_mb <= 0:
                continue
            module: Dict[str, Any] = {
                "slot": _read(dimm / "dimm_label") or _read(dimm / "dimm_location") or f"{controller.name}/{dimm.name}",
                "size": float(size_mb * 1024),
            }
            mem_type = _known(_read(dimm / "dimm_mem_type"))
            if mem_type:
                module["type"] = mem_type
            edac_mode = _known(_read(dimm / "dimm_edac_mode"))
            if edac_mode:
                module["error_correction"] = edac_mode
            modules.append(module)
    return modules


def _cells(path: Path, default: int) -> int:
    try:
        data = path.read_bytes()
    except OSError:
        return default
    return int.from_bytes(data[:4], "big") if len(data) >= 4 else default


def read_device_tree_memory(root: Path) -> Optional[int]:
    """Bytes declared by the device tree memory nodes, or None without them.

    Only nodes typed "memory" count, so the minimal tree an EFI stub leaves
    on ACPI machines (just /chosen) is not mistaken for a description.
    """
    tree = root / "proc/device-tree"
    try:
        nodes = sorted(path for path in tree.iterdir()
                       if path.name == "memory" or path.name.startswith("memory@"))
    except OSError:
        return None
    address_cells = _cells(tree / "#address-cells", 2)
    size_cells = _cells(tree / "#size-cells", 1)
    stride = 4 * (address_cells + size_cells)
    total, found = 0, False
    for node in nodes:
        try:
            device_type = (node / "device_type").read_bytes().rstrip(b"\0").decode("ascii", "replace")
            reg = (node / "reg").read_bytes()
        except OSError:
            continue
        if device_type != "memory":
            continue
        status = (node / "status")
        if status.exists() and _read(status).rstrip("\0") not in ("okay", "ok"):
            continue
        if not size_cells or not stride:
            continue
        found = True
        for offset in range(0, len(reg) - stride + 1, stride):
            size_at = offset + 4 * address_cells
            total += int.from_bytes(reg[size_at:offset + stride], "big")
    return total if found and total > 0 else None


def read_usable_bytes(root: Path) -> Optional[int]:
    for line in _read(root / "proc/meminfo").splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) * 1024
    return None


def _error_correction(value: Optional[str]) -> Optional[str]:
    """SMBIOS error correction; "None" is an answer (no ECC), unlike "Unknown"."""
    value = (value or "").strip()
    return "None" if value.lower() == "none" else _known(value)


def _common(modules: List[Dict[str, Any]], key: str) -> Optional[str]:
    values = {_known(module.get(key)) for module in modules}
    values.discard(None)
    return values.pop() if len(values) == 1 else None


def read_memory(dmidecode_text: str = "", root: Any = "/") -> Dict[str, Any]:
    """Summary and modules of the installed memory.

    `source` names where `installed_bytes` comes from: smbios, edac,
    device-tree, or None when only the usable amount is known.
    """
    root = Path(root)
    smbios = parse_dmidecode_memory(dmidecode_text)
    summary: Dict[str, Any] = {
        "usable_bytes": read_usable_bytes(root),
        "installed_bytes": None,
        "source": None,
        "type": None,
        "speed": None,
        "error_correction": None,
        "slots_total": None,
        "slots_empty": None,
        "max_capacity_bytes": None,
        "slots": [],
    }
    modules = smbios["modules"]
    if modules:
        summary.update(
            source="smbios",
            type=_common(modules, "type"),
            speed=_common(modules, "configured_speed") or _common(modules, "max_speed"),
            error_correction=_error_correction(smbios["error_correction"]),
            slots_total=smbios["slots_total"],
            slots_empty=smbios["slots_empty"],
            slots=smbios["slots"],
        )
        if smbios["max_capacity_kb"]:
            summary["max_capacity_bytes"] = int(smbios["max_capacity_kb"] * 1024)
    else:
        modules = read_edac_modules(root)
        if modules:
            summary.update(source="edac", type=_common(modules, "type"),
                           error_correction=_common(modules, "error_correction"))
    if modules:
        summary["installed_bytes"] = int(sum(module["size"] for module in modules) * 1024)
    else:
        installed = read_device_tree_memory(root)
        if installed:
            summary.update(source="device-tree", installed_bytes=installed)
    summary["modules"] = modules
    return summary
