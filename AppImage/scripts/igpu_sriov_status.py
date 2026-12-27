"""SR-IOV state of the Intel iGPU, as ProxMenux manages it.

The setup is made by scripts/gpu_tpu/intel_igpu_sriov.sh (xe driver in the
kernel, VFs created at boot by intel_sriov_boot.sh). This module only reads:
the state file of that script, sysfs, /proc/cmdline, the platform list
(intel_sriov_platforms.json, the same file the script reads) and the
minimum kernel the script asks for. Its health follows the same rules as
the boot helper, so the Monitor and the menu always say the same thing.
"""

import json
import os
import platform as _platform
import re
import socket
import subprocess
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple

BASE_DIR = "/usr/local/share/proxmenux"
STATE_FILE = f"{BASE_DIR}/igpu-sriov.conf"
STATUS_FILE = f"{BASE_DIR}/igpu-sriov-status.json"
PLATFORM_FILES = (f"{BASE_DIR}/scripts/gpu_tpu/intel_sriov_platforms.json",)
SRIOV_SCRIPT = f"{BASE_DIR}/scripts/gpu_tpu/intel_igpu_sriov.sh"
DEFAULT_MIN_KERNEL = "7.0"
PCI_DEVICES = "/sys/bus/pci/devices"
CMDLINE = "/proc/cmdline"
PROC_STAT = "/proc/stat"
XE_MAX_VFS_PARAM = "/sys/module/xe/parameters/max_vfs"
QEMU_CONFIG_DIR = "/etc/pve/qemu-server"
PCI_MAPPING_FILE = "/etc/pve/mapping/pci.cfg"
IGPU_PF = "0000:00:02.0"

_STATE_LINE = re.compile(r"^([A-Z_][A-Z0-9_]*)=(.*)$")
_HEALTH = ("active", "pending_reboot", "inactive_driver", "vf_failed", "not_configured")
_HOSTPCI = re.compile(r"^hostpci\d+:[ \t]*(.*)$")
_PCI_ID = re.compile(r"^([0-9a-f]{4}:)?[0-9a-f]{2}:[0-9a-f]{2}(\.[0-7])?$")
_TEMPLATE = re.compile(r"^template:[ \t]*1")
_MIN_KERNEL_LINE = re.compile(r"""^SRIOV_MIN_KERNEL=["']?(\d+\.\d+)["']?[ \t]*$""", re.MULTILINE)
_MAJOR_MINOR = re.compile(r"^(\d+)\.(\d+)")

_platforms_cache: Dict[str, Any] = {"key": None, "data": None}
_min_kernel_cache: Dict[str, Any] = {"key": None, "value": DEFAULT_MIN_KERNEL}
_xe_cache: Dict[str, bool] = {}
_lock = threading.Lock()


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _int(text: str) -> int:
    try:
        return max(int(text.strip()), 0)
    except (AttributeError, ValueError):
        return 0


def read_state(path: str = STATE_FILE) -> Optional[Dict[str, str]]:
    """The key=value lines of the state file, read as data, never sourced."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return None
    state: Dict[str, str] = {}
    for line in lines:
        match = _STATE_LINE.match(line.strip())
        if not match:
            continue
        value = match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        state[match.group(1)] = value
    return state


def read_status_json(path: str = STATUS_FILE) -> Optional[Dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_platforms(paths: Iterable[str] = PLATFORM_FILES) -> Optional[List[Dict[str, Any]]]:
    """The platforms of the list, or None when no list is installed."""
    for path in paths:
        try:
            stat = os.stat(path)
        except OSError:
            continue
        key = (path, stat.st_mtime_ns, stat.st_size)
        with _lock:
            if _platforms_cache["key"] == key:
                return _platforms_cache["data"]
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            platforms = [p for p in data.get("platforms", []) if isinstance(p, dict)]
        except (OSError, ValueError, AttributeError):
            continue
        with _lock:
            _platforms_cache.update(key=key, data=platforms)
        return platforms
    return None


def platform_for(device_id: str, platforms: Optional[List[Dict[str, Any]]]) -> Optional[Tuple[str, bool]]:
    """(name, verified) of the platform that lists the device id."""
    device_id = (device_id or "").lower()
    for entry in platforms or []:
        ids = [str(i).lower() for i in entry.get("device_ids", [])]
        if device_id and device_id in ids:
            return str(entry.get("name") or ""), entry.get("verified") is True
    return None


def min_kernel(script: str = SRIOV_SCRIPT) -> str:
    """The minimum kernel of the menu script (SRIOV_MIN_KERNEL in
    intel_igpu_sriov.sh), so both always ask for the same one."""
    try:
        stat = os.stat(script)
    except OSError:
        return DEFAULT_MIN_KERNEL
    key = (script, stat.st_mtime_ns, stat.st_size)
    with _lock:
        if _min_kernel_cache["key"] == key:
            return _min_kernel_cache["value"]
    match = _MIN_KERNEL_LINE.search(_read(script))
    value = match.group(1) if match else DEFAULT_MIN_KERNEL
    with _lock:
        _min_kernel_cache.update(key=key, value=value)
    return value


def kernel_at_least(release: str, minimum: str) -> bool:
    """Whether a kernel release (7.0.14-26-pve) is at least major.minor, the
    same rule as _sriov_kernel_at_least in intel_igpu_sriov.sh."""
    have = _MAJOR_MINOR.match(release or "")
    need = re.fullmatch(r"(\d+)\.(\d+)", minimum or "")
    if not have or not need:
        return False
    return (int(have.group(1)), int(have.group(2))) >= (int(need.group(1)), int(need.group(2)))


def xe_supports_vfs(release: Optional[str] = None, param_path: str = XE_MAX_VFS_PARAM,
                    runner=subprocess.run) -> bool:
    """Whether the xe module of the running kernel has max_vfs, the mark of
    its SR-IOV PF support. Asked once per kernel release."""
    release = release or os.uname().release
    if os.path.exists(param_path):
        return True
    with _lock:
        if release in _xe_cache:
            return _xe_cache[release]
    try:
        result = runner(["modinfo", "-k", release, "-F", "parm", "xe"],
                        capture_output=True, text=True, timeout=5)
        supported = result.returncode == 0 and any(
            line.split(":", 1)[0].strip() == "max_vfs" for line in result.stdout.splitlines())
    except (OSError, subprocess.SubprocessError):
        supported = False
    with _lock:
        _xe_cache[release] = supported
    return supported


def boot_time(path: str = PROC_STAT) -> Optional[int]:
    for line in _read(path).splitlines():
        if line.startswith("btime "):
            return _int(line.split()[1])
    return None


def _iso_epoch(text: str) -> Optional[float]:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def tokens_active(tokens: str, cmdline: str) -> bool:
    present = set(cmdline.split())
    return all(token in present for token in tokens.split())


def pf_driver(bdf: str, pci_root: str = PCI_DEVICES) -> str:
    link = os.path.join(pci_root, bdf, "driver")
    if os.path.islink(link):
        return os.path.basename(os.path.realpath(link))
    return ""


def _pci_ids(text: str) -> List[str]:
    """The PCI ids of a ';' list, lower case with their domain. A whole
    slot keeps no function."""
    ids = []
    for item in text.split(";"):
        item = item.strip().lower()
        match = _PCI_ID.match(item)
        if match:
            ids.append(item if match.group(1) else f"0000:{item}")
    return ids


def hostpci_entries(config: str) -> List[List[str]]:
    """The devices of each hostpci entry of a VM config, read like the menu
    script does (_sriov_conf_hostpci in intel_igpu_sriov.sh): the current
    section and pending changes, never snapshots. A resource mapping reads
    "map:<name>"."""
    entries: List[List[str]] = []
    section = ""
    for line in config.splitlines():
        if line.startswith("["):
            section = line.rstrip()
            continue
        if section and section != "[PENDING]":
            continue
        match = _HOSTPCI.match(line)
        if not match:
            continue
        devices: List[str] = []
        for index, option in enumerate(match.group(1).strip().split(",")):
            option = option.strip()
            if option.startswith("mapping="):
                devices.append("map:" + option[len("mapping="):])
                continue
            if index > 0 and not option.startswith("host="):
                continue
            devices.extend(_pci_ids(option[len("host="):] if option.startswith("host=") else option))
        if devices:
            entries.append(devices)
    return entries


def _has_device(devices: Iterable[str], bdf: str) -> bool:
    """Whether a device list carries the function or its whole slot."""
    slot = bdf.rsplit(".", 1)[0]
    return any(device in (bdf, slot) for device in devices)


def mappings_of(bdf: str, mapping_file: str = PCI_MAPPING_FILE, node: Optional[str] = None,
                exact: bool = False) -> List[str]:
    """Names of the PCI resource mappings whose path on this node is the
    device or its whole slot (with exact, the device only)."""
    node = socket.gethostname().split(".")[0] if node is None else node
    names = set()
    name = ""
    for line in _read(mapping_file).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            name = line.split()[0]
            continue
        fields = line.split(None, 1)
        if len(fields) < 2 or fields[0] != "map" or not name:
            continue
        options = dict(option.split("=", 1) for option in fields[1].split(",") if "=" in option)
        if node and options.get("node", "").strip() != node:
            continue
        ids = _pci_ids(options.get("path", ""))
        matched = bdf in ids if exact else _has_device(ids, bdf)
        if matched:
            names.add(name)
    return sorted(names)


def _qemu_configs(config_dir: str) -> List[Tuple[str, str]]:
    try:
        names = os.listdir(config_dir)
    except OSError:
        return []
    vmids = sorted((name[:-5] for name in names if name.endswith(".conf") and name[:-5].isdigit()), key=int)
    return [(vmid, _read(os.path.join(config_dir, f"{vmid}.conf"))) for vmid in vmids]


def vm_using_bdf(bdf: str, config_dir: str = QEMU_CONFIG_DIR, mapping_file: str = PCI_MAPPING_FILE,
                 node: Optional[str] = None) -> Optional[str]:
    """The VMID of a VM on this node that passes the device: by function,
    by its whole slot or through a resource mapping. The same rule as
    _sriov_vms_with_whole_igpu in intel_igpu_sriov.sh."""
    bdf = bdf.lower() if bdf.count(":") >= 2 else f"0000:{bdf.lower()}"
    maps = {f"map:{name}" for name in mappings_of(bdf, mapping_file, node)}
    for vmid, config in _qemu_configs(config_dir):
        for devices in hostpci_entries(config):
            if _has_device(devices, bdf) or maps.intersection(devices):
                return vmid
    return None


def template_vmids(config_dir: str = QEMU_CONFIG_DIR) -> List[str]:
    """VMIDs of the VM templates of this node, which cannot take a device."""
    templates = []
    for vmid, config in _qemu_configs(config_dir):
        for line in config.splitlines():
            if line.startswith("["):
                break
            if _TEMPLATE.match(line):
                templates.append(vmid)
                break
    return templates


def status(bdf: str, pci_root: str = PCI_DEVICES, state_path: str = STATE_FILE,
           status_path: str = STATUS_FILE, platform_files: Iterable[str] = PLATFORM_FILES,
           cmdline_path: str = CMDLINE, proc_stat: str = PROC_STAT, is_pbs: bool = False,
           machine: Optional[str] = None, xe_check=xe_supports_vfs, release: Optional[str] = None,
           script: str = SRIOV_SCRIPT) -> Optional[Dict[str, Any]]:
    """SR-IOV state of the Intel iGPU PF, or None for any other device."""
    bdf = bdf if bdf.count(":") >= 2 else f"0000:{bdf}"
    device = os.path.join(pci_root, bdf)
    if bdf != IGPU_PF or _read(os.path.join(device, "vendor")).lower() != "0x8086":
        return None
    if os.path.islink(os.path.join(device, "physfn")):
        return None

    device_id = _read(os.path.join(device, "device")).lower().replace("0x", "")
    total = _int(_read(os.path.join(device, "sriov_totalvfs")))
    active = _int(_read(os.path.join(device, "sriov_numvfs")))
    driver = pf_driver(bdf, pci_root)
    state = read_state(state_path)
    managed = bool(state) and state.get("PF", "").lower() == bdf

    found = platform_for(device_id, load_platforms(platform_files))
    machine = machine or _platform.machine()
    release = release or os.uname().release
    minimum = min_kernel(script)
    kernel_too_old = not kernel_at_least(release, minimum)
    reason = ""
    if machine not in ("x86_64", "amd64", "AMD64"):
        reason = "arch"
    elif is_pbs:
        reason = "pbs"
    elif not found:
        reason = "platform"
    elif total <= 0:
        reason = "no_sriov"
    elif kernel_too_old or not xe_check():
        reason = "kernel"

    configured = _int(state.get("VFS", "0")) if managed else 0
    cmdline = _read(cmdline_path)
    if managed:
        tokens = state.get("REQUIRED_TOKENS") or state.get("TOKENS", "")
        if tokens and not tokens_active(tokens, cmdline):
            health = "pending_reboot"
        elif driver != "xe":
            health = "inactive_driver"
        elif configured > 0 and active == 0:
            # On xe with none of the VFs: enabled since this boot, or the boot helper failed.
            enabled = _iso_epoch(state.get("ENABLED_AT"))
            booted = boot_time(proc_stat)
            if enabled is not None and booted is not None and enabled > booted:
                health = "pending_reboot"
            else:
                health = "vf_failed"
        else:
            health = "active"
    else:
        health = "not_configured"
        # Disabled from the menu, still running the old kernel parameters.
        recorded = read_status_json(status_path)
        if (recorded and recorded.get("managed") is False and recorded.get("pf") == bdf
                and recorded.get("health") == "pending_reboot"):
            updated = _iso_epoch(recorded.get("updated"))
            booted = boot_time(proc_stat)
            if updated is not None and booted is not None and updated > booted:
                health = "pending_reboot"

    return {
        "managed": managed,
        "supported": not reason,
        "reason": reason,
        "platform": found[0] if found else "",
        "verified": bool(found and found[1]),
        "device_id": device_id,
        "pf_driver": driver,
        "total_vfs": total,
        "configured_vfs": configured,
        "active_vfs": active,
        "health": health if health in _HEALTH else "not_configured",
        "kernel": release,
        "min_kernel": minimum,
        "kernel_too_old": kernel_too_old,
    }
