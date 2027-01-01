"""Facts read from the local Proxmox node: storages, bridges, the timezone and
its USB devices."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import sys
import subprocess
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'remote'))
import lxc_hardware as _hardware
from oci_host_mounts import declared_mountpoints, mounted_points, unmounted_mountpoint


def _pvesh(path: str, *arguments: str) -> list[dict[str, Any]]:
    try:
        result = subprocess.run(["pvesh", "get", path, "--output-format", "json", *arguments],
                                capture_output=True, text=True, timeout=30, check=False)
        rows = json.loads(result.stdout) if result.returncode == 0 else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def storages(content: str) -> list[dict[str, Any]]:
    """Active storages of this node that accept `content` (rootdir, vztmpl, ...),
    the one with most free space first."""
    rows = [row for row in _pvesh("/nodes/localhost/storage", "--content", content, "--enabled", "1")
            if row.get("active") and row.get("storage")]
    return sorted(rows, key=lambda row: -(row.get("avail") or 0))


def default_storage(content: str, preferred: str) -> str:
    names = [row["storage"] for row in storages(content)]
    if preferred in names or not names:
        return preferred
    return names[0]


# Private networks that ProxMenux creates for multi-container applications.
PRIVATE_STACK_NETWORK = ipaddress.ip_network("10.77.0.0/16")


def _private_stack_bridge(row: dict[str, Any]) -> bool:
    if row.get("bridge_ports") or not row.get("cidr"):
        return False
    try:
        return ipaddress.ip_interface(row["cidr"]).network.subnet_of(PRIVATE_STACK_NETWORK)
    except (TypeError, ValueError):
        return False


def bridges(include_private: bool = False) -> list[dict[str, Any]]:
    """Bridges of this node; the private networks of multi-container
    applications are left out unless `include_private` is set."""
    rows = [row for row in _pvesh("/nodes/localhost/network", "--type", "any_bridge") if row.get("iface")
            and (include_private or not _private_stack_bridge(row))]
    return sorted(rows, key=lambda row: row["iface"])


def default_bridge(preferred: str) -> str:
    names = [row["iface"] for row in bridges()]
    if preferred in names or not names:
        return preferred
    return names[0]


def ipv4_subnet(bridge: str) -> str | None:
    """The IPv4 subnet configured on ``bridge``, if it has one.

    This is deliberately taken from the node's bridge configuration instead
    of guessing from a container address.  A host-monitor shares the host
    network namespace, so its firewall source scope must be the selected
    host bridge's network.
    """
    row = next((item for item in bridges(include_private=True)
                if item.get("iface") == bridge), None)
    try:
        interface = ipaddress.ip_interface(str((row or {}).get("cidr") or ""))
    except ValueError:
        return None
    return str(interface.network) if interface.version == 4 else None


def can_write(path: str, uid: int, gid: int) -> bool:
    """Whether this identity of the host can create files in an existing
    directory."""
    return _has_access(path, uid, gid, 3, "w")


def can_read(path: str, uid: int, gid: int) -> bool:
    """Whether this identity of the host can list an existing directory."""
    return _has_access(path, uid, gid, 5, "r")


def _has_access(path: str, uid: int, gid: int, wanted: int, letter: str) -> bool:
    """Whether an identity has a permission on a directory and can enter it, by
    its owner, its group, everybody else or an ACL entry. The root user of the
    host, as a privileged container runs, always has it."""
    try:
        status = os.stat(path)
    except OSError:
        return False
    if uid == 0:
        return True
    if status.st_uid == uid:
        bits = status.st_mode >> 6
    elif status.st_gid == gid:
        bits = status.st_mode >> 3
    else:
        bits = status.st_mode
    if bits & wanted == wanted:
        return True
    try:
        listing = subprocess.run(["getfacl", "-cpn", path], capture_output=True, text=True, check=False).stdout
    except OSError:
        return False
    for line in listing.splitlines():
        fields = line.split(":")
        if (len(fields) >= 3 and fields[0] in ("user", "group") and fields[1] == str(uid if fields[0] == "user" else gid)
                and letter in fields[2][:3] and "x" in fields[2][:3]):
            return True
    return False


def zfs_datasets_without_acl(path: str) -> list[str]:
    """The ZFS datasets under a directory that do not keep POSIX ACLs: the
    one that holds it and those mounted inside it. Empty off ZFS."""
    def run(*command: str) -> str:
        try:
            return subprocess.run(list(command), capture_output=True, text=True, check=False).stdout
        except OSError:
            return ""
    if run("findmnt", "-n", "-o", "FSTYPE", "-T", path).strip() != "zfs":
        return []
    dataset = run("findmnt", "-n", "-o", "SOURCE", "-T", path).strip()
    if not dataset:
        return []
    found = []
    for line in run("zfs", "list", "-H", "-r", "-t", "filesystem", "-o", "name,mountpoint,acltype", dataset).splitlines():
        fields = line.split("\t")
        if len(fields) != 3:
            continue
        name, mountpoint, acltype = fields
        inside = name == dataset or mountpoint == path or mountpoint.startswith(path.rstrip("/") + "/")
        if inside and acltype in ("off", "noacl"):
            found.append(name)
    return found


SHARED_ROOT = "/mnt/oci-shared"
MOUNTINFO = Path("/proc/self/mountinfo")
PVE_NODES = Path("/etc/pve/nodes")


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def paths_overlap(a: str, b: str) -> bool:
    return inside(a, b) or inside(b, a)


def _unescape(value: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value)


def existing_parent(path: str) -> str:
    current = Path(path)
    while not current.exists() and current != current.parent:
        current = current.parent
    return str(current)


def filesystem_at(path: str, mountinfo: Path = MOUNTINFO) -> tuple[str, str] | None:
    """The type of the filesystem an existing path is on and where it is
    mounted: the mount with the longest mount point above it, the last one
    when several share it."""
    try:
        lines = mountinfo.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    resolved = os.path.realpath(path)
    found = None
    for line in lines:
        before, _, after = line.partition(" - ")
        fields, origin = before.split(), after.split()
        if len(fields) < 5 or not origin:
            continue
        point = _unescape(fields[4])
        if inside(resolved, point) and (found is None or len(point) >= len(found[1])):
            found = (origin[0], point)
    return found


def host_bind_users(path: str, nodes: Path = PVE_NODES, exclude: tuple[str, ...] = (),
                    writers_only: bool = False, within: bool = False) -> list[str]:
    """The containers of the cluster that mount a host directory equal to
    `path`, inside it or holding it, but those in `exclude`. With
    `writers_only`, a read-only mount does not count; with `within`, one
    holding it does not either."""
    path = os.path.normpath(path)
    users = set()
    for config in nodes.glob("*/lxc/*.conf"):
        if config.stem in exclude:
            continue
        try:
            lines = config.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if line.startswith("["):
                break
            key, separator, value = line.partition(":")
            if separator and re.fullmatch(r"mp[0-9]+", key.strip()):
                source, *fields = value.strip().split(",")
                if writers_only and "ro=1" in fields:
                    continue
                source = os.path.normpath(source) if source.startswith("/") else ""
                if source and (inside(source, path) if within else paths_overlap(path, source)):
                    users.add(config.stem)
    return sorted(users, key=lambda vmid: (len(vmid), vmid))


def holds_entries(path: str) -> bool:
    """Whether a directory exists and has something in it."""
    try:
        with os.scandir(path) as entries:
            return any(True for _ in entries)
    except OSError:
        return False


def timezone() -> str:
    try:
        value = Path("/etc/timezone").read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not value:
        try:
            value = subprocess.run(["timedatectl", "show", "-p", "Timezone", "--value"],
                                   capture_output=True, text=True, timeout=10, check=False).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            value = ""
    return value or "Etc/UTC"


def memory_total_mb(meminfo: Path = Path("/proc/meminfo")) -> int | None:
    """The RAM of this node in MiB, or None when it cannot be read."""
    try:
        match = re.search(r"^MemTotal:\s+(\d+)\s+kB", meminfo.read_text(encoding="utf-8"), re.M)
    except OSError:
        return None
    return int(match.group(1)) // 1024 if match else None


def gpu_memory(profile: str | None, devices: list[dict[str, Any]], root: Path = Path("/")) -> dict[str, Any]:
    """The memory of the GPU an installation will use, in MiB: its own
    (`dedicated_mb`) and, for an AMD integrated GPU, the system memory the
    driver lets it map (`shared_mb`)."""
    if profile == "nvidia" or any(device.get("kind") == "nvidia-runtime" for device in devices):
        try:
            output = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                                    capture_output=True, text=True, timeout=15, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            output = ""
        return {"vendor": "nvidia", "dedicated_mb": sum(int(line) for line in output.split() if line.isdigit()),
                "shared_mb": 0}
    found = {"vendor": None, "dedicated_mb": 0, "shared_mb": 0}
    for device in devices:
        name = Path(str(device.get("host_path") or "")).name
        if not re.fullmatch(r"renderD\d+", name):
            continue
        node = root / "sys/class/drm" / name / "device"
        vendor = _sysfs(node / "vendor").lower()
        if vendor == "0x1002":
            found["vendor"] = "amd"
            for key, field in (("dedicated_mb", "mem_info_vram_total"), ("shared_mb", "mem_info_gtt_total")):
                value = _sysfs(node / field)
                if value.isdigit():
                    found[key] = max(found[key], int(value) // 2**20)
        elif vendor == "0x8086" and found["vendor"] is None:
            found["vendor"] = "intel"
    return found


def gpu_memory_mb(profile: str | None, devices: list[dict[str, Any]], root: Path = Path("/")) -> int:
    """The dedicated memory of the GPU an installation will use, in MiB."""
    return gpu_memory(profile, devices, root)["dedicated_mb"]


def cpu_count() -> int | None:
    """The CPU threads of this node."""
    return os.cpu_count()


def gib(value: Any) -> int:
    try:
        return int(value) // 2**30
    except (TypeError, ValueError):
        return 0



def address_answers(address: str, bridge: str) -> bool:
    """Whether a device of the network already answers on this address. The
    neighbour table tells, so a device that drops pings is found too; without a
    host address on that network nothing can be asked and nothing is assumed."""
    try:
        subprocess.run(["ping", "-c", "1", "-W", "1", "-I", bridge, address],
                       capture_output=True, timeout=5, check=False)
        result = subprocess.run(["ip", "-4", "neigh", "show", address, "dev", bridge],
                                capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return " lladdr " in f" {result.stdout} "

# Shared read-only hardware inventory; keep the public OCI call signatures.
_sysfs = _hardware._sysfs
_USB_CLASSES = _hardware._USB_CLASSES
_USB_UPS_VENDORS = _hardware._USB_UPS_VENDORS
_USB_LEFT_OUT = _hardware._USB_LEFT_OUT
_SERIAL_NODE = _hardware._SERIAL_NODE
_LSUSB_LINE = _hardware._LSUSB_LINE


def gpus(root: Path = Path("/")) -> dict[str, Any]:
    found = _hardware.gpus(root)
    found["nvidia_gpus"] = nvidia_gpus() if found.get("nvidia") else []
    return found


def drm_gpu_labels(nodes: list[str], root: Path = Path("/")) -> dict[str, str]:
    return _hardware.drm_gpu_labels(nodes, root)


def soc_gpus(root: Path = Path("/")) -> list[dict[str, Any]]:
    return _hardware.soc_gpus(root)


def h264_encoder(root: Path = Path("/")) -> str | None:
    return _hardware.h264_encoder(root)


def soc_gpu_names(found: dict[str, Any]) -> str:
    """The SoC GPUs of the host as the messages name them: "V3D (v3d)"."""
    return ", ".join(gpu["name"] if gpu["name"] == gpu["driver"] else f"{gpu['name']} ({gpu['driver']})"
                     for gpu in found.get("soc") or [])


def compute_capability(value: Any) -> tuple[int, int] | None:
    """A CUDA compute capability as (major, minor): "6.1" is (6, 1)."""
    match = re.fullmatch(r"\s*(\d+)\.(\d+)\s*", str(value or ""))
    return (int(match[1]), int(match[2])) if match else None


def nvidia_gpus(output: str | None = None) -> list[dict[str, Any]]:
    """The NVIDIA GPUs of the host, each with its name and its compute
    capability, None when the driver does not report it. A driver too old
    for the query gives an empty list: nothing is known."""
    if output is None:
        try:
            result = subprocess.run(["nvidia-smi", "--query-gpu=name,compute_cap", "--format=csv,noheader"],
                                    capture_output=True, text=True, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return []
        if result.returncode != 0:
            return []
        output = result.stdout
    found = []
    for line in output.splitlines():
        if not line.strip():
            continue
        name, comma, capability = line.rpartition(",")
        parsed = compute_capability(capability)
        found.append({"name": (name if comma else capability).strip(),
                      "compute_capability": f"{parsed[0]}.{parsed[1]}" if parsed else None})
    return found


def nvidia_below(minimum: Any, gpus_found: list[dict[str, Any]] | None) -> bool:
    """Whether every NVIDIA GPU of the host is known to be older than the
    compute capability `minimum`. A GPU whose capability is unknown, or no
    GPU listed, never rules a profile out."""
    wanted = compute_capability(minimum)
    if wanted is None or not gpus_found:
        return False
    for item in gpus_found:
        capability = compute_capability(item.get("compute_capability"))
        if capability is None or capability >= wanted:
            return False
    return True


def amd_gfx_target(root: Path = Path("/")) -> int | None:
    return _hardware.amd_gfx_target(root)


# The GPU generations the ROCm images of the catalog carry kernels for: RDNA2
# and newer, as gfx_target_version reports them, and the Instinct accelerators.
# On any other one the compute process of the image aborts.
ROCM_TARGETS = (100300, 110000, 110001, 110002, 110500, 110501, 120000, 120001)
ROCM_ACCELERATOR_TARGETS = (90008, 90010, 90402, 90500)


def gfx_name(target: int) -> str:
    """The name ROCm gives a generation: 90012 is gfx90c, 100300 is gfx1030."""
    return f"gfx{target // 10000}{target // 100 % 100}{target % 100:x}"


def rocm_override(target: int | None) -> str | None:
    """The generation to present to ROCm, as HSA_OVERRIDE_GFX_VERSION, on a
    GPU its images carry no kernels for but whose family they do: the RDNA2
    ones (the Radeon 680M among them) as gfx1030 and the RDNA3 ones (the
    Radeon 780M) as gfx1100. None when the GPU needs none or has none."""
    if target is None or target in ROCM_TARGETS + ROCM_ACCELERATOR_TARGETS:
        return None
    if 100300 < target < 100400:
        return "10.3.0"
    if 110000 < target < 110100:
        return "11.0.0"
    return None


def rocm_support(target: int | None, targets=ROCM_TARGETS + ROCM_ACCELERATOR_TARGETS) -> str | None:
    """How an image with kernels for `targets` runs on this GPU: "native",
    "experimental" when the GPU has to be presented as the generation of its
    family, which ROCm does not support officially and can stop responding
    under load, or None when it does not run. A driver that does not say the
    generation does not rule the GPU out."""
    if target is None or target in targets:
        return "native"
    override = rocm_override(target)
    if override is None:
        return None
    major, minor, stepping = (int(part) for part in override.split("."))
    return "experimental" if major * 10000 + minor * 100 + stepping in targets else None


def amd_gpu_name(root: Path = Path("/")) -> str:
    """The AMD GPU of the host as its owner knows it, with the generation ROCm
    sees: "Radeon 680M (gfx1035)"."""
    target = amd_gfx_target(root)
    generation = gfx_name(target) if target else ""
    name = ""
    try:
        listed = subprocess.run(["lspci", "-nn"], capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        listed = ""
    for line in listed.splitlines():
        described = re.search(r"\[AMD/ATI\]\s*(.*?)\s*\[1002:", line)
        if described and re.search(r"VGA|Display|3D", line):
            marketed = re.search(r"\[([^\]]+)\]", described[1])
            name = marketed[1] if marketed else described[1]
            break
    name = name or "AMD GPU"
    return f"{name} ({generation})" if generation else name


def rocm_blocker(storage: str | None, needed_gb: int = 40) -> str | None:
    """Why this host cannot run recognition on an AMD GPU with ROCm, or None.
    ROCm needs the compute interface of the driver, a GPU of a generation its
    image supports and room for that image."""
    if not Path("/dev/kfd").is_char_device():
        return "kfd"
    if rocm_support(amd_gfx_target()) is None:
        return "generation"
    row = next((item for item in storages("rootdir") if item.get("storage") == storage), None)
    if row is not None and gib(row.get("avail")) < needed_gb:
        return "space"
    return None


def usb_devices(root: Path = Path("/"), lsusb: str | None = None) -> list[dict[str, str]]:
    return _hardware.usb_devices(root, lsusb)
