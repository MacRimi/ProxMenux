"""
Physical disks and a stable identity for each, read without touching them.

Everything here comes from udev's database and /sys through lsblk, which
reads these columns without opening the block device. A drive that is
asleep, or idle and about to be, is not disturbed by being listed.

The identity matters because a kernel name is not one: a USB drive can be
sda on one boot and sdb on the next, so anything the user attaches to a
disk has to follow the disk, not the letter it happened to get.
"""

import os
import re
import subprocess
from typing import Any, Dict, List, Optional

_LSBLK_TIMEOUT = 5
_SYS_BLOCK = "/sys/block"
_FIELD_RE = re.compile(r'(\w+)="([^"]*)"')
# Block devices that are never hardware: loop files, ZFS volumes, compressed
# RAM, network and RAM disks, optical drives and device-mapper targets.
_SKIP_PREFIXES = ("loop", "zd", "zram", "nbd", "ram", "sr", "dm-")
# The kind the MMC core reports in device/type for a card it bound
# (SDcombo is an SD card that also carries SDIO functions).
_MEDIA_KINDS = {"MMC": "eMMC", "SD": "SD", "SDcombo": "SD"}


def disk_key(serial: str, wwn: str, name: str) -> str:
    """Stable identity: the serial where udev knows one, then the WWN,
    and only as a last resort the kernel name."""
    serial = (serial or "").strip()
    wwn = (wwn or "").strip()
    if serial:
        return f"serial:{serial}"
    if wwn:
        return f"wwn:{wwn}"
    return f"name:{name}"


def _sys_text(name: str, field: str) -> str:
    try:
        with open(f"{_SYS_BLOCK}/{name}/{field}") as value:
            return value.read().strip()
    except OSError:
        return ""


def is_nested_block_device(name: str) -> bool:
    """A hardware area of another block device, such as the boot partitions
    of an eMMC: its sysfs parent is itself a disk. A normal disk sits under
    a ``block`` directory and an NVMe namespace under its controller."""
    parent = os.path.basename(os.path.dirname(os.path.realpath(f"{_SYS_BLOCK}/{name}")))
    return bool(parent) and parent not in ("block", name) and os.path.isdir(f"{_SYS_BLOCK}/{parent}")


def is_physical_disk(name: str, size_bytes: Optional[int] = None) -> bool:
    """Whether a whole-disk block device is a disk the host really has.

    Leaves out virtual devices, the hardware areas of another disk and a
    removable slot with no medium in it (an empty card reader or USB bay).
    A fixed disk that reports no capacity stays: it is failing, not absent.
    ``size_bytes`` is read from /sys when the caller does not have it."""
    if not name or name.startswith(_SKIP_PREFIXES):
        return False
    if is_nested_block_device(name):
        return False
    if size_bytes is None:
        sectors = _sys_text(name, "size")
        size_bytes = int(sectors) * 512 if sectors.isdigit() else None
    if size_bytes == 0 and _sys_text(name, "removable") == "1":
        return False
    return True


def physical_disk_names() -> List[str]:
    """Every disk under /sys/block that ``is_physical_disk`` accepts, sorted."""
    try:
        names = os.listdir(_SYS_BLOCK)
    except OSError:
        return []
    return sorted(name for name in names if is_physical_disk(name))


def media_kind(name: str) -> str:
    """The card kind, eMMC or SD, when the kernel's MMC core bound one; else empty."""
    return _MEDIA_KINDS.get(_sys_text(name, "device/type"), "")


def _emmc_life_range(code: int) -> tuple:
    """JEDEC DEVICE_LIFE_TIME_EST: 1-10 are steps of 10% of the rated life
    used, 11 means it is exceeded and 0 that the card does not say."""
    if 1 <= code <= 10:
        return f"{(code - 1) * 10}-{code * 10}%", code * 10
    if code == 11:
        return ">100%", 100
    return None, None


def emmc_health(name: str) -> Dict[str, Any]:
    """Wear an eMMC reports to the kernel, which smartctl cannot read.

    ``life_used`` is the range of rated life used (the worse of the card's
    two estimates), ``reserve`` the state of its spare blocks (normal,
    warning or urgent) and ``health`` what both mean together. Empty when
    the card exposes neither, as SD cards and eMMC before 5.0 do."""
    result: Dict[str, Any] = {}
    worst = 0
    for token in _sys_text(name, "device/life_time").split():
        try:
            code = int(token, 16)
        except ValueError:
            continue
        if _emmc_life_range(code)[0] and code > worst:
            worst = code
    if worst:
        result["life_used"], result["life_used_pct"] = _emmc_life_range(worst)
    try:
        eol = int(_sys_text(name, "device/pre_eol_info"), 16)
    except ValueError:
        eol = 0
    reserve = {1: "normal", 2: "warning", 3: "urgent"}.get(eol)
    if reserve:
        result["reserve"] = reserve
    if not result:
        return result
    if reserve == "urgent" or worst >= 11:
        result["health"] = "critical"
    elif reserve == "warning" or worst >= 9:
        result["health"] = "warning"
    else:
        result["health"] = "healthy"
    return result


def list_physical_disks() -> List[Dict[str, Any]]:
    """Every physical disk with its identity and the facts the interface
    shows about it. Returns an empty list if lsblk cannot be read."""
    try:
        proc = subprocess.run(
            ["lsblk", "-d", "-n", "-P", "-b", "-o",
             "NAME,TYPE,MODEL,SERIAL,WWN,SIZE,TRAN,ROTA"],
            capture_output=True, text=True, timeout=_LSBLK_TIMEOUT,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    if proc.returncode != 0:
        return []

    disks: List[Dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        fields = dict(_FIELD_RE.findall(line))
        name = fields.get("NAME", "")
        if fields.get("TYPE") != "disk":
            continue
        serial = fields.get("SERIAL", "").strip()
        wwn = fields.get("WWN", "").strip()
        try:
            size = int(fields.get("SIZE") or 0)
        except ValueError:
            size = 0
        if not is_physical_disk(name, size):
            continue
        disks.append({
            "name": name,
            "key": disk_key(serial, wwn, name),
            "model": fields.get("MODEL", "").strip() or mmc_card(name).get("model", ""),
            "serial": serial,
            "size_bytes": size,
            "transport": fields.get("TRAN", "").strip(),
            "rotational": fields.get("ROTA", "").strip() == "1",
            "media_kind": media_kind(name),
        })
    return disks


def rotation_rate(name: str, reported: Any = None) -> int:
    """The rotation every view of a disk shows: the RPM smartctl reported,
    0 meaning solid state, or else the kernel's flag, where -1 is a spinning
    disk of unknown speed. What smartctl reported wins, because USB-SATA
    bridges mark every disk behind them as rotational."""
    if isinstance(reported, int) and not isinstance(reported, bool) and reported >= 0:
        return reported
    try:
        with open(f"{_SYS_BLOCK}/{name}/queue/rotational") as flag:
            return -1 if flag.read().strip() == "1" else 0
    except OSError:
        return 0


def media_type(name: str, rate: int) -> str:
    """NVMe, eMMC, SD, SSD or HDD, from a rotation as ``rotation_rate``
    returns it."""
    kind = media_kind(name)
    if kind:
        return kind
    if name.startswith("nvme"):
        return "NVMe"
    return "HDD" if rate else "SSD"


def mmc_card(name: str) -> Dict[str, str]:
    """Name, serial and kind ("SD" or "MMC") of an SD card or eMMC.

    These cards have no SMART data, so smartctl leaves model and serial
    empty. The kernel reads them from the card when it is detected and
    exposes them under /sys. Empty for any other disk."""
    if not name.startswith("mmcblk"):
        return {}
    card: Dict[str, str] = {}
    for key, field in (("model", "name"), ("serial", "serial"), ("interface", "type")):
        try:
            with open(f"{_SYS_BLOCK}/{name}/device/{field}") as value:
                text = value.read().strip()
        except OSError:
            continue
        if text:
            card[key] = text
    return card


def names_for_keys(keys) -> set:
    """Current kernel names of the disks whose identity is in ``keys``."""
    if not keys:
        return set()
    return {d["name"] for d in list_physical_disks() if d["key"] in keys}
