"""
CPU and board facts for the Hardware page, on x86 and on ARM boards alike.

lscpu prints "-" for Socket(s) and other counters on ARM, so every number
is read tolerantly: a field that is not a number is left out instead of
dropping the whole CPU block. Boards without DMI tables (Raspberry Pi,
most SBCs) describe themselves through the device tree, which stands in
for dmidecode's baseboard section when that one comes back empty.
"""

import glob
import os
import re
from typing import Any, Dict, List

_DEVICE_TREE = "/proc/device-tree"
_CPU_SYSFS = "/sys/devices/system/cpu"
_KVM_DEVICE = "/dev/kvm"

# What dmidecode prints when a board ships with a field left unfilled.
DMI_PLACEHOLDERS = ("default string", "to be filled by o.e.m.", "not specified", "unknown")

# How lscpu counts cores on each kind of CPU: per socket on x86 and on
# SMBIOS ARM servers, per cluster on device-tree ARM boards.
_LAYOUT_KEYS = ("Core(s) per socket", "Socket(s)", "Core(s) per cluster", "Cluster(s)")

# Display names of the SoC vendors that prefix device-tree compatibles.
_SOC_VENDORS = {
    "allwinner": "Allwinner",
    "amlogic": "Amlogic",
    "brcm": "Broadcom",
    "cdns": "Cadence",
    "fsl": "NXP",
    "mediatek": "MediaTek",
    "nvidia": "NVIDIA",
    "nxp": "NXP",
    "qcom": "Qualcomm",
    "raspberrypi": "Raspberry Pi",
    "rockchip": "Rockchip",
    "samsung": "Samsung",
    "snps": "Synopsys",
    "starfive": "StarFive",
    "ti": "Texas Instruments",
}

_LSCPU_INT = {
    "CPU(s)": "total_threads",
    "Core(s) per socket": "cores_per_socket",
    "Socket(s)": "sockets",
}
_LSCPU_FLOAT = {
    "CPU MHz": "current_mhz",
    "CPU max MHz": "max_mhz",
    "CPU min MHz": "min_mhz",
}
_LSCPU_TEXT = {
    "Model name": "model",
    "Virtualization": "virtualization",
    "L1d cache": "l1d_cache",
    "L1i cache": "l1i_cache",
    "L2 cache": "l2_cache",
    "L3 cache": "l3_cache",
}


def parse_lscpu(output: str) -> Dict[str, Any]:
    """The CPU block from lscpu's text output. Fields lscpu does not know
    or prints as "-" are simply absent."""
    cpu: Dict[str, Any] = {}
    # lscpu prints one block per core type (big.LITTLE), each opened by
    # its "Model name" and carrying its own core counts.
    blocks: List[Dict[str, Any]] = []
    for line in output.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if not value:
            continue
        if key == "Model name":
            blocks.append({"model": value})
        elif key in _LAYOUT_KEYS and blocks:
            blocks[-1][key] = _to_number(value, int)
        if key in _LSCPU_TEXT:
            cpu.setdefault(_LSCPU_TEXT[key], value)
        elif key in _LSCPU_INT:
            number = _to_number(value, int)
            if number is not None:
                cpu[_LSCPU_INT[key]] = number
        elif key in _LSCPU_FLOAT:
            # lscpu follows the locale: "1800,0000" on a French host
            number = _to_number(value.replace(",", "."), float)
            if number is not None:
                cpu[_LSCPU_FLOAT[key]] = number
    _apply_core_layout(cpu, blocks)
    return cpu


def _block_cores(block: Dict[str, Any]):
    if block.get("Core(s) per socket"):
        return block["Core(s) per socket"] * (block.get("Socket(s)") or 1)
    if block.get("Core(s) per cluster"):
        return block["Core(s) per cluster"] * (block.get("Cluster(s)") or 1)
    return None


def _apply_core_layout(cpu: Dict[str, Any], blocks: List[Dict[str, Any]]) -> None:
    if len(blocks) > 1:
        # One SoC with several core types: name them all and count the
        # cores of every block, on a single package.
        models: List[str] = []
        for block in blocks:
            if block["model"] not in models:
                models.append(block["model"])
        cpu["model"] = " + ".join(models)
        cpu.pop("sockets", None)
        cpu.pop("cores_per_socket", None)
        counts = [_block_cores(block) for block in blocks]
        if all(counts):
            cpu["cores_per_socket"] = sum(counts)
        return
    if "cores_per_socket" not in cpu and blocks:
        cores = _block_cores(blocks[0])
        if cores:
            cpu["cores_per_socket"] = cores


def physical_core_count(root: str = _CPU_SYSFS) -> int:
    """Cores the kernel sees, counted the way psutil does: one per distinct
    set of hardware threads. 0 when sysfs has no topology."""
    cores = set()
    for topology in glob.glob(os.path.join(root, "cpu[0-9]*", "topology")):
        for name in ("core_cpus_list", "thread_siblings_list"):
            value = _read_string(os.path.join(topology, name))
            if value:
                cores.add(value)
                break
    return len(cores)


def read_cpu(lscpu_output: str, cpu_root: str = _CPU_SYSFS,
             kvm_device: str = _KVM_DEVICE) -> Dict[str, Any]:
    """The CPU block of the Hardware page and the audit inventory: lscpu
    first, with the kernel's topology and /dev/kvm for what lscpu leaves
    out on ARM."""
    cpu = parse_lscpu(lscpu_output)
    if not cpu.get("cores_per_socket"):
        cores = physical_core_count(cpu_root)
        if cores:
            cpu["cores_per_socket"] = max(1, cores // (cpu.get("sockets") or 1))
    if not cpu.get("virtualization") and os.path.exists(kvm_device):
        # lscpu names VT-x and AMD-V; ARM has hardware virtualisation
        # without a flag for it, and /dev/kvm says KVM can use it.
        cpu["virtualization"] = "KVM"
    return cpu


def read_device_tree_board(root: str = _DEVICE_TREE) -> Dict[str, str]:
    """Manufacturer, model, serial and SoC of a device-tree board, or an
    empty dict on machines that have no device tree (x86 with DMI)."""
    board: Dict[str, str] = {}
    model = _read_string(os.path.join(root, "model"))
    if model:
        board["model"] = model
    serial = _read_string(os.path.join(root, "serial-number"))
    if serial:
        board["serial"] = serial
    compatible = _read_strings(os.path.join(root, "compatible"))
    if compatible:
        # "raspberrypi,5-model-b" -> the vendor prefix, unless the model
        # already starts with it ("Raspberry Pi 5 Model B")
        vendor = compatible[0].split(",", 1)[0].strip()
        if vendor and not _squash(model).startswith(_squash(vendor)):
            board["manufacturer"] = vendor
        # The most generic entry comes last and names the SoC
        if len(compatible) > 1:
            soc = soc_name(compatible[-1])
            if soc:
                board["soc"] = soc
    return board


def dmi_names_board(fields: Dict[str, Any]) -> bool:
    """Whether DMI fields name anything, placeholders aside."""
    return any(isinstance(value, str) and value.strip()
               and value.strip().lower() not in DMI_PLACEHOLDERS
               for value in fields.values())


def board_identity(dmi_board: Dict[str, Any], root: str = _DEVICE_TREE) -> Dict[str, Any]:
    """The board of the Hardware page and the audit inventory: DMI's
    baseboard when it names anything, otherwise the device tree's board
    (with its SoC). Hosts with neither get `dmi_board` itself back."""
    if dmi_names_board(dmi_board):
        return dmi_board
    return read_device_tree_board(root) or dmi_board


def soc_name(compatible: str) -> str:
    """The SoC named by a compatible entry: brcm,bcm2712 -> Broadcom BCM2712.
    Vendors without a display name keep their prefix as written."""
    vendor, _, part = compatible.partition(",")
    if not part:
        return compatible.strip()
    if re.fullmatch(r"[a-z]{1,4}\d+[a-z]?", part):
        part = part.upper()
    return f"{vendor_name(vendor)} {part}".strip()


def vendor_name(prefix: str) -> str:
    """Display name of a device-tree vendor prefix, or the prefix itself."""
    return _SOC_VENDORS.get(prefix, prefix)


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _to_number(value: str, cast):
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def _read_string(path: str) -> str:
    """Device-tree strings are NUL-terminated, sometimes NUL-separated lists;
    the first entry is returned."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return ""
    return raw.split(b"\x00", 1)[0].decode("utf-8", "ignore").strip()


def _read_strings(path: str) -> List[str]:
    """Every entry of a NUL-separated device-tree string list."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return []
    entries = (part.decode("utf-8", "ignore").strip() for part in raw.split(b"\x00"))
    return [entry for entry in entries if entry]
