"""Memory a GPU takes from the system RAM.

AMD: the GTT, the system memory the amdgpu driver lets the GPU map, with its
size and use in sysfs (mem_info_gtt_total / mem_info_gtt_used). On an
integrated Radeon most of what the GPU uses lives there, not in its small
VRAM carve-out.

Intel: the i915 and xe drivers have no fixed shared size. What the GPU holds
in system memory is read from the DRM clients of each process
(/proc/<pid>/fdinfo), counting each client once: drm-resident-system0 on
i915, drm-resident-system and drm-resident-gtt on xe.
"""
import os
import re

PCI_DEVICES = '/sys/bus/pci/devices'
PROC = '/proc'
_UNITS = {'': 1, 'B': 1, 'KiB': 1024, 'MiB': 1024 ** 2, 'GiB': 1024 ** 3}
# System memory regions of a DRM client: i915 names one, xe two.
_RESIDENT_SYSTEM_KEYS = ('drm-resident-system0', 'drm-resident-system', 'drm-resident-gtt')


def pci_address(slot):
    """The full PCI address (0000:03:00.0) of a slot given with or without domain."""
    slot = (slot or '').strip()
    if not slot:
        return ''
    return slot if slot.count(':') >= 2 else f'0000:{slot}'


def _read_int(path):
    try:
        with open(path) as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        return None


def amd_gtt_mb(slot):
    """(used, total) of the GTT in MB, or None when the driver does not say."""
    device = os.path.join(PCI_DEVICES, pci_address(slot))
    total = _read_int(os.path.join(device, 'mem_info_gtt_total'))
    used = _read_int(os.path.join(device, 'mem_info_gtt_used'))
    if not total or used is None:
        return None
    return used // (1024 ** 2), total // (1024 ** 2)


def _amount(text):
    match = re.fullmatch(r'\s*(\d+)\s*([KMG]iB|B)?\s*', text)
    return int(match.group(1)) * _UNITS[match.group(2) or ''] if match else 0


def intel_system_memory_mb(slot, proc=PROC):
    """System memory the Intel GPU at `slot` holds, in MB, or None when no
    process uses it or the kernel does not report it."""
    address = pci_address(slot)
    clients = {}
    try:
        pids = [entry for entry in os.listdir(proc) if entry.isdigit()]
    except OSError:
        return None
    for pid in pids:
        fd_dir = os.path.join(proc, pid, 'fd')
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                if not os.readlink(os.path.join(fd_dir, fd)).startswith('/dev/dri/'):
                    continue
                with open(os.path.join(proc, pid, 'fdinfo', fd)) as handle:
                    fields = dict(line.split(':', 1) for line in handle if ':' in line)
            except OSError:
                continue
            if fields.get('drm-driver', '').strip() not in ('i915', 'xe'):
                continue
            if fields.get('drm-pdev', '').strip() != address:
                continue
            client = fields.get('drm-client-id', '').strip()
            if not client or client in clients:
                continue
            clients[client] = sum(_amount(fields.get(key, '0').strip())
                                  for key in _RESIDENT_SYSTEM_KEYS)
    if not clients:
        return None
    return sum(clients.values()) // (1024 ** 2)


def apply(detailed_info, vendor, slot, amd_values=None):
    """Add the shared memory of the GPU to its detailed information.
    `amd_values` is (used, total) in MB when amdgpu_top already gave them."""
    vendor = (vendor or '').lower()
    if 'amd' in vendor:
        values = amd_values or amd_gtt_mb(slot)
        if not values:
            return
        used, total = values
        detailed_info['shared_memory_total'] = f'{total} MB'
        detailed_info['shared_memory_used'] = f'{used} MB'
        detailed_info['shared_memory_free'] = f'{max(total - used, 0)} MB'
        if total > 0:
            detailed_info['utilization_shared_memory'] = round(used / total * 100, 1)
    elif 'intel' in vendor:
        used = intel_system_memory_mb(slot)
        if used is not None:
            detailed_info['shared_memory_used'] = f'{used} MB'
