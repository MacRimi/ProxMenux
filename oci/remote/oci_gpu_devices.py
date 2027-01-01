"""Native Intel/AMD device preservation. NVIDIA library mounts need a separate profile."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import sys

from lxc_hardware import parse_config, device_snapshot, drm_platform_device, soc_gpu_driver
# The device classes are lxc_hardware's, so this engine and its snapshots agree.
from lxc_hardware import gpu_path, peripheral_path, system_path, block_path, known_path  # noqa: F401
from lxc_hardware import SOUND_NODE
from oci_ui import translate
import oci_usb_passthrough as usb_passthrough

GPU_NODE = re.compile(r'/dev/dri/(renderD|card)[0-9]+')
SOUND_DIRECTORY = '/dev/snd'
SOUND_PATH = re.compile('/dev/' + SOUND_NODE)
SOUND_LINK = re.compile(r'/dev/snd/by-(?:path|id)/[^/]+')


def snapshot(path):
    try:
        return device_snapshot(path)
    except ValueError as error:
        raise ValueError(translate(str(error))) from None


def sound_tree(device):
    """Whether a device is /dev/snd passed as a whole, as a Compose file
    writes it."""
    return (isinstance(device, dict) and device.get('kind') == 'character-device-tree'
            and device.get('host_path') == SOUND_DIRECTORY and device.get('container_path') == SOUND_DIRECTORY)


def sound_paths():
    """The ALSA nodes of the host, the ones the installer passes for /dev/snd.
    The by-id and by-path folders and any link are not among them."""
    try:
        names = sorted(os.listdir(SOUND_DIRECTORY))
    except OSError:
        return []
    result = []
    for name in names:
        path = f'{SOUND_DIRECTORY}/{name}'
        try:
            if SOUND_PATH.fullmatch(path) and stat.S_ISCHR(os.lstat(path).st_mode):
                result.append(path)
        except OSError:
            continue
    return result


def sound_link(path, nodes):
    """The ALSA node a /dev/snd/by-path or by-id link of the host leads to,
    when it is one of ``nodes``. Earlier installs passed these links beside
    the nodes; they give the container no device of their own."""
    if not isinstance(path, str) or not SOUND_LINK.fullmatch(path):
        return None
    try:
        target = os.path.realpath(path)
        if not SOUND_PATH.fullmatch(target) or not stat.S_ISCHR(os.stat(target).st_mode):
            return None
    except (OSError, ValueError):
        return None
    return target if target in nodes else None


def sound_nodes(devices):
    """The devices with /dev/snd passed as a whole recorded instead as one
    entry per ALSA node of the host, with the permissions the installer gave
    each. Any other device is returned as it is, and so is the tree when the
    host has no ALSA node."""
    if not any(sound_tree(device) for device in devices):
        return devices
    nodes = sound_paths()
    taken = {device.get('host_path') for device in devices if not sound_tree(device)}
    result = []
    for device in devices:
        if not sound_tree(device) or not nodes:
            result.append(device)
            continue
        for path in nodes:
            if path in taken:
                continue
            taken.add(path)
            entry = {'id': f"{device.get('id', 'sound')}-{path.rsplit('/', 1)[1]}", 'kind': 'character-device',
                     'host_path': path, 'container_path': path}
            entry.update({key: device[key] for key in ('purpose', 'mode', 'deny_write', 'gid_strategy',
                                                       'container_gid') if key in device})
            result.append(entry)
    return result


def gpu_kind(path):
    """'renderD' or 'card' for the numbered node of a GPU."""
    match = GPU_NODE.fullmatch(path)
    return match and match[1]


def fits(device, value):
    """Whether a GPU is one a device asks for, by its vendor or its driver."""
    return all(device.get(wanted) is None or value.get(name) in device[wanted]
               for wanted, name in (('drm_vendor_ids', 'vendor'), ('drm_drivers', 'driver')))


def all_requested(nodes):
    """Whether the GPUs of these (device, snapshot) nodes are the ones the
    devices ask for, in any order: the kernel can number the same GPUs in
    another one."""
    given = {}

    def give(wanted, tried):
        device = nodes[wanted][0]
        for index, (_, value) in enumerate(nodes):
            if index in tried or not fits(device, value):
                continue
            tried.add(index)
            if index not in given or give(given[index], tried):
                given[index] = wanted
                return True
        return False
    return all(give(wanted, set()) for wanted in range(len(nodes)))


def other_gpu(nodes):
    """The first (device, snapshot) whose GPU is not the one asked for, when
    the GPUs of these nodes are not the requested ones; None when they are.
    The checks of a container and the installer both decide with it."""
    kinds = {}
    for device, value in nodes:
        path = device.get('host_path')
        kinds.setdefault(gpu_kind(path) or path, []).append((device, value))
    return next((node for group in kinds.values() if not all_requested(group)
                 for node in group if not fits(*node)), None)


def gpu_identity(path):
    """The PCI vendor of a GPU node, or the kernel driver of the GPU of a SoC,
    also of a GPU without a profile."""
    node = Path('/sys/class/drm') / Path(path).name
    device = drm_platform_device(node)
    if device is not None:
        return {'driver': soc_gpu_driver(device)}
    return {'vendor': (node / 'device/vendor').read_text().strip()}


def verified_gpus(deployment):
    """The nodes of the GPUs a deployment asks for by vendor or driver, each
    with its identity: what the installer checks before it creates anything."""
    nodes = []
    for device in deployment.get('devices') or []:
        path = device.get('host_path')
        path = path if isinstance(path, str) else ''
        requested = device.get('drm_vendor_ids') is not None or device.get('drm_drivers') is not None
        if not requested and not gpu_kind(path):
            continue
        if requested and not (gpu_kind(path) and Path(path).is_char_device()):
            raise ValueError(f"{translate('The selected render device does not exist:')} {path}")
        try:
            value = gpu_identity(path)
        except OSError:
            if requested:
                raise ValueError(f"{translate('Cannot identify the vendor of the device:')} {path}"
                                 if device.get('drm_drivers') is None else
                                 f"{translate('Cannot identify the driver of the device:')} {path}") from None
            value = {}
        nodes.append((device, value))
    refused = other_gpu(nodes)
    if refused:
        device, value = refused
        raise ValueError((translate('The GPU vendor does not match the selected GPU profile:')
                          if device.get('drm_drivers') is None else
                          translate('The GPU driver does not match the selected GPU profile:'))
                         + f" {device['host_path']} ({value.get('vendor') or value.get('driver') or ''})")
    return [(device['host_path'], value.get('vendor') or value['driver']) for device, value in nodes
            if device.get('drm_vendor_ids') is not None or device.get('drm_drivers') is not None]


def planned(deployment):
    result = {}
    nodes = []
    for device in sound_nodes(deployment.get('devices', [])):
        # A USB device passed by its identity has no node of its own here.
        if usb_passthrough.recorded(device):
            continue
        path = device.get('host_path')
        kind = device.get('kind', 'character-device')
        if kind == 'block-device':
            allowed = block_path(path)
        elif kind == 'character-device':
            allowed = gpu_path(path) or peripheral_path(path) or system_path(path)
        else:
            allowed = False
        if not allowed:
            raise ValueError(translate('Device outside the supported profiles; NVIDIA and device trees require another profile'))
        if device.get('container_path') != path or path in result:
            raise ValueError(translate('The device must keep its native path without duplicates'))
        value = snapshot(path)
        nodes.append((device, value))
        mode = device.get('mode', '0660')
        if mode != 'preserve-host' and (not isinstance(mode, str) or not re.fullmatch(r'0?[0-7]{3}', mode)):
            raise ValueError(translate('Invalid device mode'))
        if device.get('gid_strategy') not in ('none', 'host-device-gid'):
            raise ValueError(translate('Unsupported device GID strategy'))
        if 'container_gid' in device:
            container_gid(device, value)
        result[path] = value
    refused = other_gpu(nodes)
    if refused:
        raise ValueError(translate('The GPU vendor differs from the requested profile')
                         if refused[0].get('drm_drivers') is None
                         else translate('The GPU driver differs from the requested profile'))
    return result


def container_gid(device, host_value):
    """The GID assigned to the device node in the LXC's user namespace.

    A recorded container GID is distinct from the host device's GID. Proxmox
    maps the configured LXC GID through the container's id map when it creates
    its passthrough node; the numeric host GID is not automatically translated.
    """
    if 'container_gid' in device:
        gid = device['container_gid']
        if isinstance(gid, bool) or not isinstance(gid, int) or not 0 <= gid < 4294967295:
            raise ValueError(translate('Invalid container device GID'))
        return gid
    return host_value['gid'] if device['gid_strategy'] == 'host-device-gid' else 0


def _permission_fields(fields):
    """Everything but the GID, which the user may change in Proxmox."""
    return (fields.get('path'), int(fields.get('mode', '0660'), 8),
            int(fields.get('uid', 0)), fields.get('deny-write', '0'))


def preserve_recorded_container_gids(record, candidate, config):
    """Keep the GID each device has inside the LXC, including one changed in
    Proxmox since the last operation, like the other Proxmox changes.

    This is not a host-to-container GID translation: the configured GID is the
    group Proxmox gives the node inside the container. Other permission changes
    are still refused, and the host device is verified by ``verify_baseline``.
    """
    saved_config = record.get('observed', {}).get('config')
    if not isinstance(saved_config, str) or not saved_config:
        return
    saved = actual_devices(saved_config.encode())
    current = actual_devices(config)
    if set(saved) != set(current):
        return  # check() below reports the device set mismatch.
    if any(_permission_fields(saved[path]) != _permission_fields(current[path]) for path in saved):
        raise ValueError(translate('The container device settings changed since the last recorded operation'))

    original_devices = record.get('deployment', {}).get('devices', [])
    old_snapshots = planned(record.get('deployment', {}))
    for device in original_devices:
        path = device.get('host_path')
        if path not in current or path not in old_snapshots:
            continue
        observed_gid = int(current[path].get('gid', 0))
        if observed_gid != container_gid(device, old_snapshots[path]):
            device['container_gid'] = observed_gid

        # Only a GID that differs is written, so running this again on the
        # same contracts changes nothing: Modify plans the edit twice.
        for desired in candidate.get('deployment', {}).get('devices', []):
            if (desired.get('host_path') == path
                    and desired.get('gid_strategy') == device.get('gid_strategy')
                    and 'container_gid' not in desired
                    and observed_gid != container_gid(desired, old_snapshots[path])):
                desired['container_gid'] = observed_gid


def unnumbered(devices):
    """The devices without the numbers the kernel gives their nodes: they can
    be others after a reboot, and Proxmox reads them from the path whenever it
    starts the container."""
    return {path: {key: item for key, item in value.items() if key not in ('major', 'minor')}
            for path, value in devices.items()}


def verify(expected):
    for path, value in unnumbered(expected).items():
        if unnumbered({path: snapshot(path)})[path] != value:
            raise ValueError(translate('The GPU identity or permissions changed; the container is not modified'))


def verify_baseline(expected):
    """The devices recorded are the ones of the host. The kernel can number the
    same GPUs in another order: the container still has all of them."""
    nodes = {path: value for path, value in expected.items() if gpu_kind(path)}
    verify({path: value for path, value in expected.items() if path not in nodes})
    current = {path: snapshot(path) for path in nodes}

    def gpus(values):
        return sorted((gpu_kind(path), sorted((key, str(item)) for key, item in value.items() if key != 'path'))
                      for path, value in unnumbered(values).items())
    if gpus(nodes) != gpus(current):
        raise ValueError(translate('The GPU identity or permissions changed; the container is not modified'))


def device_fields(value):
    """The options of a devN line. Proxmox writes its path either as `path=`
    or, when the device was added from its own interface, as the first value
    without a name: `dev0: /dev/dri/renderD128,gid=993`."""
    fields = {}
    for index, part in enumerate(value.split(',')):
        if '=' in part:
            key, item = part.split('=', 1)
            fields[key] = item
        elif index == 0 and part:
            fields['path'] = part
        else:
            raise ValueError(translate('Incomplete device configuration'))
    return fields


def actual_devices(config):
    result = {}
    for key, value in parse_config(config).items():
        if re.fullmatch(r'dev[0-9]+', key):
            fields = device_fields(value)
            path = fields.get('path')
            if path in result:
                raise ValueError(translate('Duplicated GPU device in the container'))
            result[path] = fields
    return result


def check(config, deployment):
    expected = planned(deployment)
    actual = actual_devices(config)
    # A link to a node already passed is left out; a rebuild does not add it.
    links = {path for path in actual.keys() - expected.keys() if sound_link(path, expected)}
    if actual.keys() - links != expected.keys():
        differing = ', '.join(sorted(str(path) for path in (actual.keys() - links) ^ expected.keys()))
        raise ValueError(f"{translate('The container devices do not match the saved record')}: {differing}")
    for device in sound_nodes(deployment.get('devices', [])):
        if usb_passthrough.recorded(device):
            continue
        path = device['host_path']
        fields = actual[path]
        value = expected[path]
        requested_mode = device.get('mode', '0660')
        mode = value['mode'] if requested_mode == 'preserve-host' else int(requested_mode, 8)
        gid = container_gid(device, value)
        if (set(fields) - {'path', 'mode', 'gid', 'uid', 'deny-write'}
                or int(fields.get('mode', '0660'), 8) != mode
                or int(fields.get('gid', 0)) != gid
                or int(fields.get('uid', 0)) != int(device.get('uid', 0))
                or fields.get('deny-write', '0') != ('1' if device.get('deny_write') else '0')):
            raise ValueError(translate('The native GPU permissions were not kept'))
    return expected


def verify_observation(expected, observed):
    if unnumbered(observed.get('gpu_devices', {})) != unnumbered(expected):
        raise ValueError(translate('The GPU evidence does not match the verified devices'))
    verify(expected)


def capture(config):
    result = {}
    for path in actual_devices(config):
        if not known_path(path):
            continue
        if gpu_path(path) and path != '/dev/kfd':
            device = drm_platform_device(Path('/sys/class/drm') / Path(path).name)
            if device is not None:
                # The GPU of a SoC, which has no PCI vendor to read.
                if not soc_gpu_driver(device):
                    continue
            elif (Path('/sys/class/drm') / Path(path).name / 'device/vendor').read_text().strip() not in ('0x1002', '0x8086'):
                continue
        result[path] = snapshot(path)
    return result


if __name__ == '__main__':
    # Called by install_oci.sh: a line for each GPU of a deployment file, or
    # why the installation stops.
    try:
        for gpu, identity in verified_gpus(json.loads(Path(sys.argv[1]).read_text())):
            name = {'0x1002': 'AMD', '0x8086': 'Intel', '0x10de': 'NVIDIA'}.get(identity, identity)
            print(f"{translate('GPU verified:')} {gpu} ({name}, GID {Path(gpu).stat().st_gid})")
    except (OSError, ValueError) as error:
        print(error)
        sys.exit(1)
