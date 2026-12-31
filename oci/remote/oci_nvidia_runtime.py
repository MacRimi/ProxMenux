"""Read-only NVIDIA Toolkit inventory and strict native runtime validation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys

from oci_gpu_devices import actual_devices, device_fields
from oci_ui import translate
from lxc_hardware import nvidia_snapshot
import oci_usb_passthrough as usb_passthrough

KEY = '_nvidia_runtime'
CARD = re.compile(r'/dev/nvidia[0-9]+')
EVERY_CARD = 'all'
# The hook of the dynamic mode or a file of the static one.
RUNTIME = (rb'lxc\.hook\.mount: /usr/local/lib/proxmenux/oci/nvidia-mount-'
           rb'|lxc\.mount\.entry: \S*/libnvidia-ml\.so')
PRESENT = re.compile(rb'^(?:dev[0-9]+: (?:\S*,)?(?:path=)?/dev/nvidia|' + RUNTIME + rb')', re.MULTILINE)
INSTALLED = re.compile(rb'^(?:lxc\.environment: NVIDIA_VISIBLE_DEVICES=|' + RUNTIME + rb')', re.MULTILINE)
# What a host without a working NVIDIA GPU gives a container.
NOTHING = {'gpus': [], 'toolkit_version': [], 'devices': {}, 'files': {}, 'links': {}}
QUERY = '--query-gpu=uuid,pci.bus_id,driver_version'


# The files that tell the Vulkan and EGL loaders to use the NVIDIA driver, by
# the places and names the driver packages give them. nvidia-container-cli does
# not list them. nvidia_lxc_mount_lab.sh mounts the same ones.
VULKAN_MANIFESTS = tuple(f'{directory}/{name}' for directory in ('/etc/vulkan/icd.d', '/usr/share/vulkan/icd.d')
                         for name in ('nvidia_icd.json', f'nvidia_icd.{os.uname().machine}.json'))
EGL_MANIFESTS = ('/etc/glvnd/egl_vendor.d/10_nvidia.json', '/usr/share/glvnd/egl_vendor.d/10_nvidia.json')


def manifest_line(path):
    """Optional: a driver removed or updated later never stops the container."""
    return f'lxc.mount.entry: {path} {path.lstrip("/")} none ro,bind,create=file,optional 0 0'


def own_manifest(line):
    return line in {manifest_line(path) for path in (*VULKAN_MANIFESTS, *EGL_MANIFESTS)}


def manifest_lines(deployment, root=Path('/')):
    """The lines a container with static mounts gets when its application asks
    for the graphics of the driver: one manifest of each loader."""
    value = next((e['value'] for e in reversed(deployment.get('environment', []))
                  if e['name'] == 'NVIDIA_DRIVER_CAPABILITIES'), '')
    if not {'graphics', 'all'} & set(str(value).split(',')):
        return []
    found = (next((path for path in paths if (root / path.lstrip('/')).is_file()), None)
             for paths in (VULKAN_MANIFESTS, EGL_MANIFESTS))
    return [manifest_line(path) for path in found if path]


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"{args[0]} {translate('could not validate NVIDIA; exit code')} {result.returncode}")
    return result.stdout


def enabled(deployment):
    devices = [d for d in deployment.get('devices', []) if d.get('kind') == 'nvidia-runtime']
    if len(devices) > 1 or any(d.get('device_selection', 'all-requested-by-compose') != 'all-requested-by-compose' for d in devices):
        raise ValueError(translate('NVIDIA selection not supported by this profile'))
    return bool(devices)


def removed_cards(deployment):
    """The cards the user took out of the container in Proxmox: their nodes,
    or EVERY_CARD when none of the host was left."""
    return next((device['removed_cards'] for device in deployment.get('devices', [])
                 if device.get('kind') == 'nvidia-runtime' and device.get('removed_cards')), [])


def chosen(deployment, value):
    """The inventory a new container gets: the one of the host without the
    cards the user took out. A host that has no other gives those.
    nvidia_chosen_nodes in oci_nvidia_setup.sh attaches the same nodes."""
    removed = removed_cards(deployment)
    cards = {path for path in value['devices'] if CARD.fullmatch(path)}
    kept = set() if removed == EVERY_CARD else cards - set(removed) or cards
    return dict(value, devices={path: info for path, info in value['devices'].items()
                                if path not in cards or path in kept})


def present(config):
    """Whether a container has the NVIDIA runtime, also with every node taken out."""
    return PRESENT.search(config) is not None


def installed(config):
    """Whether a container has anything of the runtime but nodes. One made for an
    application without any card, on a host without a GPU, has nothing."""
    return INSTALLED.search(config) is not None


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def snapshot():
    try:
        value = nvidia_snapshot(command)
    except ValueError as error:
        raise ValueError(translate(str(error))) from None
    cards = card_gpus(value)
    return dict(value, cards=cards) if cards else value


def identity(row):
    fields = [field.strip() for field in row.split(',')]
    if len(fields) != 3 or not all(fields):
        raise ValueError(translate('Incomplete NVIDIA identity'))
    return ', '.join(fields[:2])


def card_gpus(value, root=Path('/')):
    """The GPU of each card node, or nothing when the driver does not tell all."""
    result = {}
    for gpu in map(identity, value['gpus']):
        path = root / 'proc/driver/nvidia/gpus' / gpu[-12:].lower() / 'information'
        try:
            minor = re.search(r'^Device Minor:\s*([0-9]+)', path.read_text(), re.MULTILINE)
        except OSError:
            return {}
        if minor:
            result[f'/dev/nvidia{minor[1]}'] = gpu
    return result if result.keys() == {path for path in value['devices'] if CARD.fullmatch(path)} else {}


def host_has_gpu():
    """The test of configure_nvidia_runtime in oci_nvidia_setup.sh."""
    try:
        return any(line.startswith('GPU ') for line in command('nvidia-smi', '-L').splitlines())
    except (OSError, RuntimeError):
        return False


def host_inventory(needed=True):
    """The inventory of the host. A container that needs no card also works on a
    host without a GPU, which has NOTHING for it."""
    try:
        return snapshot()
    except (OSError, RuntimeError, ValueError):
        if needed or host_has_gpu():
            raise
        return NOTHING


def needs_card(deployment):
    return removed_cards(deployment) != EVERY_CARD


def same_inventory(one, other):
    """Records made before `cards` was added do not have it."""
    return {**one, 'cards': None} == {**other, 'cards': None}


def same_cards(config, recorded, current, deployment):
    """Whether the cards a container has are still the recorded ones. The cards
    of the host it does not have may have left. Without `config` it has all.
    The ones the user took out are recorded by node, so with any of them the
    others must keep theirs."""
    before, now = ({identity(row) for row in value['gpus']} for value in (recorded, current))
    cards = {path for path in recorded['devices'] if CARD.fullmatch(path)}
    kept = cards if config is None else cards & actual_devices(config).keys()
    if kept == cards and not (kept and removed_cards(deployment)):
        return before <= now
    if not kept <= current['devices'].keys():
        return False
    if recorded.get('cards') and current.get('cards'):
        return {recorded['cards'][path] for path in kept} == {current['cards'].get(path) for path in kept}
    return len(before & now) >= len(kept)


def verify(value):
    if value['gpus'] and not same_inventory(snapshot(), value):
        raise ValueError(translate('The NVIDIA driver or inventory changed; the operation was stopped'))


def verify_files(config, recorded, current):
    """A container with static mounts has the recorded files and nodes."""
    attached = recorded['devices'] if config is None else actual_devices(config)
    if (any(recorded[key] != current[key] for key in ('toolkit_version', 'files', 'links'))
            or any(current['devices'].get(path) != info for path, info in recorded['devices'].items()
                   if path in attached)):
        raise ValueError(translate('The NVIDIA driver or inventory changed; the operation was stopped'))


def refresh_plan(config, previous, current=None, same_gpu=True, manifests=(), deployment=None):
    """Resolve current host components without treating a driver version as intent.

    This only prepares a plan; applying it requires a stopped-CT transaction and
    preparing file destinations/library links before the next native start.
    A container restored on another host takes the GPU of that host: the
    application asked for the NVIDIA runtime, not for one card.
    `required` says whether the driver files or nodes the container has are no
    longer those of the host; `changed`, whether anything would be written.
    """
    deployment = deployment or {}
    current = host_inventory(needs_card(deployment)) if current is None else current
    manifests = manifests if current['gpus'] else ()
    # A card added to the host joins the ones the container has.
    if same_gpu and not same_cards(config, previous, current, deployment):
        raise ValueError(translate('The physical NVIDIA selection changed'))
    previous = without_added_cards(config, previous, deployment, config)
    check_devices(config, previous, rebuilt=False)
    check_mounts(config, previous)
    # Remove only entries already validated against our recorded inventory.
    kept = []
    for line in config.decode().splitlines():
        # The lines of the USB devices passed by their identity stay.
        if line.startswith('lxc.mount.entry: ') and not usb_passthrough.own(line):
            continue
        if line.startswith('dev') and ': ' in line:
            key, properties = line.split(': ', 1)
            if key[3:].isdigit():
                fields = device_fields(properties)
                if fields.get('path') in previous['devices']:
                    continue
        kept.append(line)
    occupied = {int(line.split(':', 1)[0][3:]) for line in kept
                if line.startswith('dev') and line.split(':', 1)[0][3:].isdigit()}
    attached = chosen(deployment, current)
    for path, info in sorted(attached['devices'].items()):
        slot = next(i for i in range(256) if i not in occupied)
        occupied.add(slot)
        kept.append(f'dev{slot}: path={path},mode={info["mode"]:04o},gid={info["gid"]},deny-write=0')
    for path, info in sorted(current['files'].items()):
        kept.append(f'lxc.mount.entry: {info["source"]} {path.lstrip("/")} none ro,bind,create=file 0 0')
    kept += manifests
    mounted = [line for line in config.decode().splitlines() if own_manifest(line)]
    candidate = ('\n'.join(kept) + '\n').encode()
    check_devices(candidate, attached)
    check_mounts(candidate, attached)
    return {'config': candidate, 'inventory': current, 'attached': attached, 'links': dict(current['links']),
            'required': (any(previous[key] != current[key] for key in ('files', 'links'))
                         or any(current['devices'].get(path) != info for path, info in previous['devices'].items())),
            'changed': (not same_inventory(previous, attached) or sorted(mounted) != sorted(manifests)
                        or not all(host_permissions(fields, attached['devices'][path])
                                   for path, fields in actual_devices(config).items() if path in attached['devices']))}


def mount_lines(config):
    return [line.split(': ', 1)[1] for line in config.decode().splitlines()
            if line.startswith('lxc.mount.entry: ') and not usb_passthrough.own(line) and not own_manifest(line)]


def check_mounts(config, value, complete=True):
    remaining = dict(value['files'])
    seen = set()
    for line in mount_lines(config):
        parts = line.split()
        if (len(parts) != 6 or parts[2] != 'none' or set(parts[3].split(',')) != {'ro', 'bind', 'create=file'}
                or parts[4:] != ['0', '0'] or line in seen):
            raise ValueError(translate('LXC entry outside the read-only NVIDIA profile'))
        seen.add(line)
        match = next((name for name, file in remaining.items()
                      if parts[0] == file['source'] and parts[1] in {name.lstrip('/'), file['source'].lstrip('/')}), None)
        if match is None:
            raise ValueError(translate('NVIDIA mount with an unauthorized source or target'))
        del remaining[match]
    if complete and remaining:
        raise ValueError(translate('NVIDIA runtime libraries or components are missing'))


def without_added_cards(config, value, deployment=None, recorded=None):
    """The inventory without the cards the container does not have: those added
    to the host after it was created and those the user took out. One the user
    took cards out of may have none, when the host no longer has the others.
    Without a card the other nodes are of no use, and may be missing as well.
    Another node missing also from its `recorded` configuration came later."""
    actual = actual_devices(config)
    optional = {path for path in value['devices'] if CARD.fullmatch(path)}
    if not optional & actual.keys():
        if not removed_cards(deployment or {}):
            return value
        optional = set(value['devices'])
    elif recorded is not None:
        optional |= value['devices'].keys() - actual_devices(recorded).keys()
    return dict(value, devices={path: info for path, info in value['devices'].items()
                                if path not in optional or path in actual})


def host_permissions(fields, info):
    """Whether a devN line gives a node the permissions it has on the host."""
    return (int(fields.get('mode', '0660'), 8) == info['mode'] and int(fields.get('gid', 0)) == info['gid']
            and int(fields.get('uid', 0)) == 0 and fields.get('deny-write', '0') == '0')


def check_devices(config, value, rebuilt=True):
    """The container has the nodes of the inventory. One that was not rebuilt
    may have them with the permissions Proxmox gave them when they were added
    there."""
    actual = actual_devices(config)
    for path, info in value['devices'].items():
        fields = actual.get(path)
        if (fields is None or set(fields) - {'path', 'mode', 'gid', 'uid', 'deny-write'}
                or rebuilt and not host_permissions(fields, info)):
            raise ValueError(translate('NVIDIA permissions or device nodes differ from the official inventory'))


def without_cards(vmid, deployment):
    """Whether a container has no NVIDIA card after the user took some out."""
    removed = removed_cards(deployment)
    return removed == EVERY_CARD or bool(removed) and not any(
        CARD.fullmatch(path or '') for path in actual_devices(command('pct', 'config', str(vmid)).encode()))


def sees_its_cards(vmid, value, deployment, rebuilt=True):
    """Whether nvidia-smi lists every card of the host inside the container,
    or some of them when it may have less: not rebuilt since one was added, or
    with one taken out by the user."""
    removed = removed_cards(deployment)
    if removed == EVERY_CARD or not rebuilt and without_cards(vmid, deployment):
        return True
    rows = command('pct', 'exec', str(vmid), '--', 'nvidia-smi', QUERY, '--format=csv,noheader')
    seen = sorted(line.strip() for line in rows.splitlines() if line.strip())
    return seen == value['gpus'] or bool((removed or not rebuilt) and seen and set(seen) <= set(value['gpus']))


def validate_runtime(vmid, value, deployment, rebuilt=True):
    if not sees_its_cards(vmid, value, deployment, rebuilt):
        raise ValueError(translate('NVIDIA inside the container does not match the host driver or GPU'))
    if value['links']:
        arguments = [part for pair in sorted(value['links'].items()) for part in pair]
        command('pct', 'exec', str(vmid), '--', 'sh', '-c',
                'while [ "$#" -gt 0 ]; do [ "$(readlink -- "$1")" = "$2" ] || exit 1; shift 2; done',
                'check-nvidia-links', *arguments)


if __name__ == '__main__':
    # Called by oci_nvidia_setup.sh: the manifest lines of a deployment file.
    print(*manifest_lines(json.loads(Path(sys.argv[1]).read_text())), sep='\n')
