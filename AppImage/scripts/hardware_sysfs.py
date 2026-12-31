"""What sysfs says about sensors, network adapters and GPUs.

The Hardware page and the audit inventory read the same devices through
these helpers, on x86 and on ARM boards alike. Everything is decided from
what the kernel exposes (hwmon, thermal zones, the device tree, the bus a
device hangs from), never from board names.
"""

from collections import Counter
import os
import re
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

POWER_SUPPLY_ROOT = "/sys/class/power_supply"
HWMON_ROOT = "/sys/class/hwmon"
NET_ROOT = "/sys/class/net"
DRM_ROOT = "/sys/class/drm"
PCI_ROOT = "/sys/bus/pci/devices"
DEVICE_TREE = "/proc/device-tree"

_PCI_ADDRESS = re.compile(r"^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$")
_BARE_TEMP = re.compile(r"^temp\d+$")

# Drivers that hold a PCI function without making it a network interface:
# passthrough to a VM, or a userspace (DPDK) data plane.
_DETACHED_DRIVERS = {"vfio-pci", "pci-stub", "uio_pci_generic", "igb_uio"}

# Framebuffers and virtual or USB display drivers, which are not GPUs.
# Bus driver and module names, compared in lower case; the same list the
# OCI engine uses for the GPUs of a SoC.
_NOT_GPU_DRIVERS = {"simpledrm", "simple-framebuffer", "efifb", "efidrm", "efi-framebuffer", "vesadrm",
                    "vesa-framebuffer", "ofdrm", "of-display", "vkms", "vgem", "faux_driver", "evdi", "udl",
                    "rknpu", "nvidia", "nvidia-drm"}


# --- sensors output ---------------------------------------------------------

def _is_chip_header(line: str, lines: List[str], index: int) -> bool:
    # A chip name never contains blanks; reading lines always do. The name
    # may contain ':' (an MDIO PHY such as "r8169_1_800:00-mdio-0"), so the
    # "Adapter:" line under it is what marks it.
    if any(char.isspace() for char in line):
        return False
    if ":" not in line:
        return True
    for following in lines[index + 1:]:
        following = following.strip()
        if following:
            return following.startswith("Adapter:")
    return False


def iter_sensor_readings(output: str) -> Iterator[Tuple[Optional[str], Optional[str], str, str]]:
    """(chip, adapter, label, value) for every reading of `sensors`."""
    lines = (output or "").split("\n")
    chip = adapter = None
    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("Adapter:"):
            adapter = line.replace("Adapter:", "").strip()
            continue
        if _is_chip_header(line, lines, index):
            chip = line
            continue
        if ":" in line:
            label, value = line.split(":", 1)
            yield chip, adapter, label.strip(), value.strip()


_GPU_HWMON_DRIVERS = (("nouveau", "NVIDIA"), ("amdgpu", "AMD"), ("radeon", "AMD"), ("i915", "Intel"),
                      ("xe", "Intel"))
_XE_WORD = re.compile(r"(?:^|[^a-z0-9])xe(?:[^a-z0-9]|$)")
_SENSOR_PCI_CHIP = re.compile(r"-pci-([0-9a-f]{4,8})$")


def gpu_hwmon_vendor(*texts: Optional[str]) -> Optional[str]:
    """GPU vendor of a `sensors` chip or adapter named after its driver
    (nouveau-pci-0100, i915-pci-0010, xe-pci-0300), or None. 'xe' only
    counts as a whole word."""
    for text in texts:
        text = (text or "").lower()
        for driver, vendor in _GPU_HWMON_DRIVERS:
            if driver == "xe":
                if _XE_WORD.search(text):
                    return vendor
            elif driver in text:
                return vendor
    return None


def sensor_chip_pci_address(chip: Optional[str]) -> str:
    """Full PCI address of a `sensors` PCI chip, or "". libsensors writes
    domain << 16 | bus << 8 | slot << 3 | function: i915-pci-0010 is
    0000:00:02.0 and amdgpu-pci-10300 is 0001:03:00.0."""
    match = _SENSOR_PCI_CHIP.search((chip or "").strip().lower())
    if not match:
        return ""
    number = int(match.group(1), 16)
    return f"{number >> 16:04x}:{(number >> 8) & 0xFF:02x}:{(number >> 3) & 0x1F:02x}.{number & 7}"


# --- hwmon chips ------------------------------------------------------------

def _read(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read().split(b"\x00", 1)[0].decode("utf-8", "ignore").strip()
    except OSError:
        return ""


def system_batteries() -> List[dict]:
    """Read system batteries separately from NUT devices and power meters."""
    try:
        supplies = sorted(os.listdir(POWER_SUPPLY_ROOT))
    except OSError:
        return []

    def number(attribute, *, magnitude=False):
        raw = _read(os.path.join(path, attribute))
        if magnitude:
            raw = raw.removeprefix("-")  # Discharge current may be signed.
        return int(raw) if re.fullmatch(r"[0-9]{1,12}", raw) else None

    def ratio(remaining, total):
        if remaining is not None and total and remaining <= total:
            return round(100 * remaining / total)
        return None

    states = {"Charging": "charging", "Discharging": "discharging",
              "Full": "full", "Not charging": "idle"}
    adapters, batteries = [], []
    for name in supplies:
        path = os.path.join(POWER_SUPPLY_ROOT, name)
        if _read(os.path.join(path, "scope")) == "Device":
            continue
        kind = _read(os.path.join(path, "type"))
        if kind in ("Mains", "USB", "USB_C", "Wireless") or kind.startswith("USB_"):
            adapters.append(number("online"))
            continue
        if kind != "Battery" or _read(os.path.join(path, "present")) == "0":
            continue
        status = states.get(_read(os.path.join(path, "status")), "unknown")
        capacity = number("capacity")
        if capacity is not None and capacity > 100:
            capacity = None
        health = runtime = None
        # Never combine charge (µAh) with power (µW), or energy with current.
        for unit, rate in (("energy", "power_now"), ("charge", "current_now")):
            full = number(unit + "_full")
            now = number(unit + "_now")
            if capacity is None:
                capacity = ratio(now, full)
            if health is None and full:
                health = ratio(full, number(unit + "_full_design"))
            if status == "discharging" and runtime is None and now is not None:
                draw = number(rate, magnitude=True)
                if draw:
                    runtime = round(3600 * now / draw)
        level = _read(os.path.join(path, "capacity_level"))
        batteries.append({
            "low": {"Low": True, "Critical": True, "Normal": False,
                    "High": False, "Full": False}.get(level),
            "name": name, "manufacturer": _read(os.path.join(path, "manufacturer")),
            "model": _read(os.path.join(path, "model_name")), "status": status,
            "capacity": capacity, "health": health, "cycles": number("cycle_count") or None,
            "runtime": runtime,
        })

    # The kernel also uses online=2 for programmable USB power. An unreadable
    # adapter must not turn a missing sample into an apparent loss of power.
    external = None
    if any(value in (1, 2) for value in adapters):
        external = True
    elif adapters and all(value == 0 for value in adapters):
        external = False
    for battery in batteries:
        battery["external"] = external
        if external:
            battery["runtime"] = None
    return batteries


def sensor_fan_rpm(value: str) -> Optional[int]:
    """Only the leading RPM field is a reading. lm-sensors can print
    configured limits even after FAULT or N/A."""
    match = re.match(r"\s*\+?([0-9]{1,10})(?:\.[0-9]+)?\s*RPM(?=$|\s|\()", value)
    return int(match[1]) if match else None


def sensor_temperature_c(value: str) -> Optional[float]:
    """A high or critical threshold can follow a missing temperature, too."""
    match = re.match(r"\s*([+-]?[0-9]{1,10}(?:\.[0-9]+)?)\s*°?C(?=$|\s|\()", value)
    return float(match[1]) if match else None


def fan_readings() -> List[Dict[str, Any]]:
    """Read kernel fan channels only when lm-sensors produced no output."""
    fans = []
    names = Counter()
    try:
        entries = os.listdir(HWMON_ROOT)
    except OSError:
        return fans
    for entry in sorted(entries):
        if not re.fullmatch(r"hwmon[0-9]+", entry):
            continue
        path = os.path.join(HWMON_ROOT, entry)
        chip = _read(os.path.join(path, "name"))
        if not chip:
            continue
        try:
            channels = [name[:-6] for name in os.listdir(path)
                        if re.fullmatch(r"fan[1-9][0-9]*_input", name)]
        except OSError:
            continue
        for channel in sorted(channels, key=lambda name: int(name[3:])):
            base = os.path.join(path, channel)
            if _read(base + "_enable") == "0" or _read(base + "_fault") == "1":
                continue
            rpm = _read(base + "_input")
            if not re.fullmatch(r"[0-9]{1,10}", rpm):
                continue
            label = _read(base + "_label")
            if not label or not label.isprintable() or '"' in label or "\\" in label:
                label = channel
            fans.append({"name": label, "original_name": channel, "speed": int(rpm),
                         "unit": "RPM", "adapter": chip, "source": entry})
            names[label.replace(" ", "_")] += 1
    # The exporter identifies a fan by its display name alone.
    for fan in fans:
        source = fan.pop("source")
        if names[fan["name"].replace(" ", "_")] > 1:
            if fan["name"] != fan["original_name"]:
                source += " " + fan["original_name"]
            fan["name"] += f" ({source})"
    return fans


def _read_list(path: str) -> List[str]:
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return []
    return [part.decode("utf-8", "ignore").strip() for part in raw.split(b"\x00") if part.strip()]


def _realpath(path: str) -> str:
    try:
        return os.path.realpath(path) if os.path.exists(path) else ""
    except OSError:
        return ""


def _subsystem(device: str) -> str:
    target = _realpath(os.path.join(device, "subsystem"))
    return os.path.basename(target) if target else ""


def _driver(device: str) -> str:
    target = _realpath(os.path.join(device, "driver"))
    return os.path.basename(target) if target else ""


def _nearest_pci(device: str) -> str:
    for part in reversed(device.split(os.sep)):
        if _PCI_ADDRESS.match(part):
            return part
    return ""


def _chip_matches(device: str, bus: str, address: str) -> bool:
    """Whether a hwmon device is the one lm-sensors names bus-address."""
    if not address:
        return False
    try:
        number = int(address, 16)
    except ValueError:
        return False
    if bus == "pci":
        # lm-sensors writes bus << 8 | devfn
        slot = _nearest_pci(device)
        if not slot:
            return False
        bus_no, devfn = number >> 8, number & 0xFF
        return slot.endswith(f"{bus_no:02x}:{devfn >> 3:02x}.{devfn & 7}")
    base = os.path.basename(device)
    if bus == "virtual":
        return base == f"thermal_zone{number}"
    significant = address.lstrip("0").lower()
    return base.endswith(f".{number}") or bool(significant and significant in base.lower())


def find_hwmon(chip: str, hwmon_root: str = HWMON_ROOT) -> str:
    """The hwmon directory behind a `sensors` chip name, or "" when it
    cannot be told apart from another chip with the same name."""
    if not chip:
        return ""
    # hwmon names never contain '-', so the first field is the name
    parts = chip.split("-")
    name = parts[0]
    bus = parts[1] if len(parts) > 1 else ""
    address = parts[-1] if len(parts) > 2 else ""
    try:
        entries = sorted(os.listdir(hwmon_root))
    except OSError:
        return ""
    candidates = [os.path.join(hwmon_root, entry) for entry in entries
                  if _read(os.path.join(hwmon_root, entry, "name")) == name]
    if len(candidates) <= 1:
        return candidates[0] if candidates else ""
    matching = [path for path in candidates
                if _chip_matches(_realpath(os.path.join(path, "device")), bus, address)]
    return matching[0] if len(matching) == 1 else ""


def _network_interface(device: str, levels: int = 4) -> str:
    """The interface of the network device a sensor sits on or under."""
    # Thermal zones live under the virtual tree, next to bridges and taps
    if "virtual" in device.split(os.sep):
        return ""
    current = device
    for _ in range(levels):
        if not current or os.path.basename(current) in ("", "devices", "platform"):
            break
        try:
            names = sorted(os.listdir(os.path.join(current, "net")))
        except OSError:
            names = []
        if names:
            return names[0]
        current = os.path.dirname(current)
    return ""


def chip_facts(chip: str, hwmon_root: str = HWMON_ROOT,
               dt_root: str = DEVICE_TREE) -> Dict[str, Any]:
    """What sysfs tells about the device behind a `sensors` chip."""
    parts = (chip or "").split("-")
    facts: Dict[str, Any] = {"hwmon": parts[0], "bus": parts[1] if len(parts) > 1 else ""}
    # lm-sensors calls every platform device an "ISA adapter"; a
    # device-tree board has no ISA bus behind it.
    if facts["bus"] == "isa" and os.path.isdir(dt_root):
        facts["isa_on_device_tree"] = True
    hwmon = find_hwmon(chip, hwmon_root)
    if not hwmon:
        return facts
    device = _realpath(os.path.join(hwmon, "device"))
    if not device:
        return facts
    facts["of_node"] = os.path.exists(os.path.join(device, "of_node"))
    if _subsystem(device) == "thermal":
        # Only zones the device tree describes are named after their type;
        # ACPI and driver zones (acpitz, pch_*, iwlwifi_*) keep the label
        # and adapter rules.
        zone_type = _read(os.path.join(device, "type"))
        if zone_type and os.path.isdir(os.path.join(dt_root, "thermal-zones", zone_type)):
            facts["zone_type"] = zone_type
    interface = _network_interface(device)
    if interface:
        facts["interface"] = interface
        facts["pci_slot"] = _nearest_pci(device)
    return facts


def humanize(name: str) -> str:
    """rp1_adc -> RP1 ADC: short tokens read as acronyms."""
    words = []
    for token in re.split(r"[_\-\s]+", name or ""):
        if not token:
            continue
        if token.lower() == "soc":
            words.append("SoC")
        elif len(token) <= 4:
            words.append(token.upper())
        else:
            words.append(token)
    return " ".join(words)


def _zone_sensor(zone_type: str) -> Tuple[str, str]:
    base = re.sub(r"[-_]?thermal$", "", zone_type.strip(), flags=re.I) or zone_type
    tokens = re.split(r"[_\-\s]+", base.lower())
    if any("gpu" in token for token in tokens):
        kind = "gpu"
    elif any("cpu" in token or "core" in token or token == "soc" for token in tokens):
        kind = "cpu"
    else:
        kind = "other"
    return humanize(base), kind


def platform_sensor(label: str, facts: Dict[str, Any], is_cpu_chip: Callable[[str], bool],
                    pci_names: Optional[Dict[str, str]] = None) -> Optional[Tuple[str, str]]:
    """(name, type) for a temperature that only sysfs can name, or None.

    Meant for readings the label and adapter rules leave unnamed: the bare
    tempN of CPU thermal zones, network PHYs, device-tree thermal zones and
    device-tree chips.
    """
    bare = bool(_BARE_TEMP.match((label or "").lower()))
    hwmon = facts.get("hwmon", "")
    if bare and is_cpu_chip(hwmon):
        return "CPU", "cpu"
    interface = facts.get("interface")
    if interface and (bare or facts.get("bus") == "mdio"):
        name = f"{interface} PHY" if facts.get("bus") == "mdio" else interface
        slot = facts.get("pci_slot", "")
        model = (pci_names or {}).get(slot, "") if slot else ""
        if model:
            name = f"{name} ({model})"
        return name, "pci" if slot else "other"
    if not bare:
        return None
    if facts.get("zone_type"):
        return _zone_sensor(facts["zone_type"])
    if facts.get("of_node"):
        return humanize(hwmon), "other"
    return None


def pci_device_names(lspci_vmm: str) -> Dict[str, str]:
    """Full PCI address -> device name, from `lspci -vmm`."""
    names: Dict[str, str] = {}
    slot = device = ""
    for line in (lspci_vmm or "").split("\n") + [""]:
        line = line.strip()
        if not line:
            if slot and device:
                names[full_pci_address(slot)] = device
            slot = device = ""
        elif line.startswith("Slot:"):
            slot = line.split(":", 1)[1].strip()
        elif line.startswith("Device:"):
            device = line.split(":", 1)[1].strip()
    return names


def full_pci_address(slot: str) -> str:
    """lspci leaves out domain 0000: 01:00.0 -> 0000:01:00.0."""
    slot = (slot or "").strip().lower()
    return slot if slot.count(":") >= 2 else f"0000:{slot}"


# --- network adapters -------------------------------------------------------

def network_adapters(net_root: str = NET_ROOT) -> List[Dict[str, Any]]:
    """Physical adapters only: an interface backed by a real device."""
    adapters: List[Dict[str, Any]] = []
    try:
        entries = sorted(os.listdir(net_root))
    except OSError:
        return adapters
    for name in entries:
        iface = os.path.join(net_root, name)
        device = _realpath(os.path.join(iface, "device"))
        if not device:
            continue
        speed = _read(os.path.join(iface, "speed"))
        subsystem = _subsystem(device)
        pci_slot = _nearest_pci(device)
        if subsystem == "usb" or "/usb" in device:
            bus = "usb"
        elif pci_slot:
            bus = "pci"
        else:
            bus = subsystem or "platform"
        compatible = _read_list(os.path.join(device, "of_node", "compatible"))
        vendor, _, model = (compatible[0] if compatible else "").partition(",")
        adapters.append({
            "name": name,
            "mac": _read(os.path.join(iface, "address")),
            "state": _read(os.path.join(iface, "operstate")),
            # An interface that is down reports -1, which is not a speed.
            "speed_mbps": int(speed) if speed.lstrip("-").isdigit() and int(speed) > 0 else None,
            "driver": _driver(device),
            "pci": os.path.basename(device),
            "bus": bus,
            "pci_slot": pci_slot,
            "compatible": compatible[0] if compatible else "",
            # Readable names for a port that lspci cannot describe
            "model": device_model_name(model),
            "vendor": _vendor_name(vendor) if model else "",
            "wireless": os.path.exists(os.path.join(iface, "wireless"))
                        or os.path.exists(os.path.join(iface, "phy80211")),
        })
    return adapters


def device_model_name(model: str) -> str:
    """rp1-gem -> RP1 GEM, rk3588-gmac -> RK3588 GMAC: part numbers and
    short tokens of a device-tree model read as acronyms."""
    words = []
    for token in re.split(r"[_\-\s]+", model or ""):
        if not token:
            continue
        if len(token) <= 5 or re.search(r"\d", token):
            words.append(token.upper())
        else:
            words.append(token.capitalize())
    return " ".join(words)


def _vendor_name(prefix: str) -> str:
    try:
        from system_board_info import vendor_name
    except ImportError:
        return prefix
    return vendor_name(prefix)


def _consumers(device: str) -> List[str]:
    """Devices that depend on this one through a device link."""
    found = []
    try:
        entries = sorted(os.listdir(device))
    except OSError:
        return found
    for entry in entries:
        if entry.startswith("consumer:"):
            consumer = _realpath(os.path.join(device, entry, "consumer"))
            if consumer:
                found.append(consumer)
    return found


def pci_function_is_nic(slot: str, driver: str, adapters: List[Dict[str, Any]],
                        pci_root: str = PCI_ROOT) -> bool:
    """Whether a network-class PCI function is a network adapter.

    Some SoC I/O controllers report the network class while their network
    port is a separate platform device that depends on them. Such a
    function is not a network adapter: its driver is bound, no interface is
    its own, and one of its device-link consumers is a network interface.
    Every other function stays a network adapter.
    """
    if not driver or driver in _DETACHED_DRIVERS:
        return True
    address = full_pci_address(slot)
    if any(adapter.get("pci_slot") == address for adapter in adapters):
        return True
    device = os.path.join(pci_root, address)
    if not os.path.isdir(device):
        return True
    if os.path.isdir(os.path.join(device, "net")) or os.path.isdir(os.path.join(device, "ieee80211")):
        return True
    names = {adapter.get("name") for adapter in adapters}
    for consumer in _consumers(device):
        try:
            interfaces = os.listdir(os.path.join(consumer, "net"))
        except OSError:
            continue
        if names.intersection(interfaces):
            return False
    return True


# --- GPUs that are not PCI devices ------------------------------------------

def platform_gpus(drm_root: str = DRM_ROOT, vendor_names: Optional[Callable[[str], str]] = None) -> List[Dict[str, Any]]:
    """DRM devices of SoCs (V3D, Mali, Adreno...), one entry per device with
    its /dev/dri nodes. PCI GPUs are left to lspci."""
    devices: Dict[str, Dict[str, Any]] = {}
    try:
        entries = sorted(os.listdir(drm_root))
    except OSError:
        return []
    for entry in entries:
        if not re.fullmatch(r"(card|renderD)\d+", entry):
            continue
        device = _realpath(os.path.join(drm_root, entry, "device"))
        if not device or _nearest_pci(device) or "/usb" in device:
            continue
        driver = _driver(device)
        if not driver or not _renders_through_mesa(device, driver):
            continue
        info = devices.setdefault(device, {"driver": driver, "nodes": [], "device": device})
        info["nodes"].append(f"/dev/dri/{entry}")

    gpus = []
    for device, info in devices.items():
        # A DRM device without a render node is a display controller
        # (KMS only): no 3D engine and nothing to hand to a guest.
        if not any("renderD" in node for node in info["nodes"]):
            continue
        compatible = _read_list(os.path.join(device, "of_node", "compatible"))
        vendor, _, model = (compatible[0] if compatible else "").partition(",")
        vendor_name = (vendor_names(vendor) if vendor_names else "") or vendor or info["driver"]
        gpus.append({
            # A stable id in place of a PCI slot
            "slot": f"platform:{os.path.basename(device)}",
            "name": gpu_model_name(model) or info["driver"],
            "vendor": vendor_name,
            "type": "Integrated",
            "bus": "platform",
            "pci_driver": info["driver"],
            "compatible": compatible[0] if compatible else "",
            "drm_nodes": sorted(info["nodes"], key=lambda node: ("renderD" in node, node)),
            "render": True,
        })
    return sorted(gpus, key=lambda gpu: gpu["slot"])


# PCI vendors of the GPUs an LXC receives through /dev/dri
_DRI_PCI_VENDORS = {"0x8086": "Intel GPU", "0x1002": "AMD GPU", "0x10de": "NVIDIA GPU"}
_DRI_NODE = re.compile(r"/dev/dri/((?:card|renderD)\d+)")


def dri_gpu_labels(config: str, drm_root: str = DRM_ROOT,
                   vendor_names: Optional[Callable[[str], str]] = None) -> List[str]:
    """The GPUs behind the /dev/dri nodes an LXC configuration passes: an
    Intel, AMD or NVIDIA card by its PCI vendor, a SoC GPU by its name. A
    configuration that names no node, as a bind of the whole /dev/dri, gets
    every GPU of the host."""
    nodes = list(dict.fromkeys(_DRI_NODE.findall(config or "")))
    if not nodes and "/dev/dri" in (config or ""):
        try:
            nodes = sorted(entry for entry in os.listdir(drm_root) if re.fullmatch(r"renderD\d+", entry))
        except OSError:
            nodes = []
    soc = {os.path.basename(node): gpu for gpu in platform_gpus(drm_root, vendor_names)
           for node in gpu["drm_nodes"]}
    labels: List[str] = []
    for node in nodes:
        gpu = soc.get(node)
        if gpu:
            vendor = gpu.get("vendor") or ""
            label = f"{vendor} {gpu['name']}" if vendor and vendor.lower() not in gpu["name"].lower() else gpu["name"]
        else:
            vendor = _read(os.path.join(drm_root, node, "device", "vendor")).lower()
            label = _DRI_PCI_VENDORS.get(vendor, "")
        if label and label not in labels:
            labels.append(label)
    return labels


def _renders_through_mesa(device: str, driver: str) -> bool:
    """Whether a DRM device off PCI is a GPU: not a framebuffer, a virtual or
    USB display, NVIDIA or an NPU that also registers a render node."""
    module = _realpath(os.path.join(device, "driver", "module"))
    names = {name.lower() for name in (driver, os.path.basename(module) if module else "") if name}
    # Virtual devices such as vgem and vkms sit on the faux bus
    if names & _NOT_GPU_DRIVERS or "/devices/faux/" in device:
        return False
    return not any("npu" in item.partition(",")[2].lower()
                   for item in _read_list(os.path.join(device, "of_node", "compatible")))


def gpu_model_name(model: str) -> str:
    """2712-v3d -> V3D, rk3588-mali -> Mali: the SoC part number in front
    of a device-tree model is left out."""
    tokens = [token for token in re.split(r"[_\-\s]+", model or "") if token]
    while len(tokens) > 1 and re.fullmatch(r"[a-z]*\d+[a-z0-9]*", tokens[0].lower()):
        tokens.pop(0)
    return " ".join(token.upper() if len(token) <= 3 or any(c.isdigit() for c in token)
                    else token[0].upper() + token[1:] for token in tokens)
