"""Preservation profiles for native DRM devices and NVIDIA Toolkit runtimes."""
from __future__ import annotations

import re
import oci_runtime_settings as runtime_settings
import oci_nvidia_dynamic as dynamic
import oci_gpu_devices as drm
import oci_nvidia_runtime as nvidia
from oci_ui import translate


def dynamic_mode(deployment):
    return any(d.get('kind') == 'nvidia-runtime' and d.get('runtime_mode') == 'dynamic'
               for d in deployment.get('devices', []))


PLAIN_ENVIRONMENT = b'lxc.environment: '
VARIABLE_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def _plain_entries(config, deployment):
    """The lines of a configuration, and the index and entry of each plain
    lxc.environment line the user wrote in Proxmox, in the current settings
    only. In the dynamic NVIDIA profile the lines the engine writes are its
    own. An entry without '=' would take the value of the host, and a name
    the installer cannot write is refused as well."""
    config = config.encode() if isinstance(config, str) else config or b''
    lines = config.split(b'\n')
    engine = dynamic.ENGINE_ENVIRONMENT if dynamic_mode(deployment or {}) else ()
    entries = {}
    for index, line in enumerate(lines):
        if line.startswith(b'['):
            break
        if not line.startswith(PLAIN_ENVIRONMENT):
            continue
        entry = line[len(PLAIN_ENVIRONMENT):].decode(errors='replace')
        name, separator, _ = entry.partition('=')
        if name in engine:
            continue
        if not separator or not VARIABLE_NAME.fullmatch(name):
            raise ValueError(f"{translate('Ambiguous or invalid environment variable')}: lxc.environment")
        entries[index] = entry
    return lines, entries


def plain_environment_lines(config, deployment):
    """The variables the user set in Proxmox as plain lxc.environment lines,
    as written and in order."""
    return list(_plain_entries(config, deployment)[1].values())


def plain_environment(config, deployment):
    """Those variables by name. A variable set twice takes its last value, as
    it does in LXC."""
    return dict(entry.split('=', 1) for entry in plain_environment_lines(config, deployment))


def with_plain_environment(config, deployment):
    """The configuration with those lines read as runtime variables where they
    are, so each variable takes the value LXC gives it: the engine keeps them
    as runtime variables."""
    lines, entries = _plain_entries(config, deployment)
    for index, entry in entries.items():
        lines[index] = b'lxc.environment.runtime: ' + entry.encode()
    return b'\n'.join(lines)


def check_dynamic(config, value, deployment, rebuilt=True):
    import oci_console
    hooks = [line.split(': ', 1)[1] for line in config.decode().splitlines()
             if line.startswith('lxc.hook.mount: ') and not oci_console.is_dhcp_hook(line)]
    if len(hooks) != 1:
        raise ValueError(translate('The dynamic NVIDIA hook is missing or duplicated'))
    match = re.fullmatch(r'/usr/local/lib/proxmenux/oci/nvidia-mount-([a-f0-9]{64})\.sh', hooks[0])
    if not match:
        raise ValueError(translate('The NVIDIA hook path does not belong to the installer'))
    capabilities = next((e['value'] for e in reversed(deployment.get('environment', []))
                         if e['name'] == 'NVIDIA_DRIVER_CAPABILITIES'), 'compute,utility,video')
    return dynamic.validate(config, value, value, hooks[0], match[1], capabilities, rebuilt)


def without_nvidia(expected):
    return {p: v for p, v in expected.items() if p != nvidia.KEY}


def verify_baseline(expected, deployment, config=None):
    drm.verify_baseline(without_nvidia(expected))
    verify_nvidia_baseline(expected, deployment, config)


def verify_nvidia_baseline(expected, deployment, config=None):
    """Only what the container has counts: a card added to the host joins its
    cards, and one it does not have may have left."""
    recorded = expected.get(nvidia.KEY)
    # Older observations may lack the runtime inventory.
    if recorded is None:
        return
    current = nvidia.host_inventory(nvidia.needs_card(deployment))
    if not current['gpus']:
        return
    if not dynamic_mode(deployment):
        nvidia.verify_files(config, recorded, current)
    if not nvidia.same_cards(config, recorded, current, deployment):
        raise ValueError(translate('The selected GPU changed'))


def sound_nodes(devices):
    return drm.sound_nodes(devices)


def drm_plan(deployment):
    return dict(deployment, devices=[d for d in deployment.get('devices', []) if d.get('kind') != 'nvidia-runtime'])


def container_gid(device, host_value):
    return drm.container_gid(device, host_value)


def preserve_recorded_container_gids(record, candidate, config):
    # NVIDIA comes through its runtime, without a device line or group of its
    # own; the other devices are the same objects, so their GIDs are kept.
    drm.preserve_recorded_container_gids(dict(record, deployment=drm_plan(record.get('deployment', {}))),
                                         dict(candidate, deployment=drm_plan(candidate.get('deployment', {}))),
                                         config)


def planned(deployment):
    result = drm.planned(drm_plan(deployment))
    if nvidia.enabled(deployment):
        value = nvidia.host_inventory(nvidia.needs_card(deployment))
        if set(result) & set(value['devices']):
            raise ValueError(translate('Duplicated NVIDIA devices'))
        if value['gpus']:
            result[nvidia.KEY] = value
    return result


def verify(expected, record=None):
    """The devices of an operation did not change. A recovery gives `record`
    back, and needs of NVIDIA only what its container has."""
    drm.verify(without_nvidia(expected))
    if record:
        config = record['observed'].get('config')
        verify_nvidia_baseline(expected, record['deployment'], config.encode() if config else None)
    elif nvidia.KEY in expected:
        nvidia.verify(expected[nvidia.KEY])


def check(config, deployment, *ids_configs, rebuilt=True, recorded=None):
    """The accelerators of a container are those of its deployment. One that was
    not rebuilt may lack the NVIDIA cards added to the host since, and the other
    nodes its `recorded` configuration lacks. The cards the user took out of it
    in Proxmox are not among them."""
    config = runtime_settings.filter_config(config, deployment, *ids_configs)
    expected = planned(deployment)
    if nvidia.enabled(deployment):
        value = expected.get(nvidia.KEY)
        recorded = recorded.encode() if isinstance(recorded, str) else recorded
        if value:
            value = (nvidia.chosen(deployment, value) if rebuilt
                     else nvidia.without_added_cards(config, value, deployment, recorded))
            nvidia.check_devices(config, value, rebuilt)
            # One made on a host without a GPU has no runtime until it is rebuilt.
            if rebuilt or nvidia.installed(config) or nvidia.mount_lines(config):
                if dynamic_mode(deployment):
                    check_dynamic(config, value, deployment, rebuilt)
                else:
                    nvidia.check_mounts(config, value)
        elif rebuilt:
            if nvidia.installed(config) or nvidia.mount_lines(config):
                raise ValueError(translate('LXC entries outside the selected acceleration profile'))
            value = nvidia.NOTHING
        else:
            # What is left of a runtime without cards is not given to the next one.
            value = {'devices': [path for path in drm.actual_devices(config) if str(path).startswith('/dev/nvidia')
                                 and not nvidia.CARD.fullmatch(path)]}
        filtered = []
        for line in config.splitlines(keepends=True):
            if re.match(rb'dev[0-9]+: ', line):
                fields = drm.device_fields(line.decode().strip().split(': ', 1)[1])
                if fields.get('path') in value['devices']:
                    continue
            filtered.append(line)
        filtered = b''.join(filtered)
        drm.check(filtered, drm_plan(deployment))
    else:
        if nvidia.mount_lines(config):
            raise ValueError(translate('LXC entries outside the selected acceleration profile'))
        drm.check(config, deployment)
    return expected


def capture(config):
    result = drm.capture(config)
    if nvidia.present(config):
        value = nvidia.host_inventory(any(nvidia.CARD.fullmatch(str(path)) for path in drm.actual_devices(config)))
        if value['gpus']:
            result[nvidia.KEY] = value
    return result


def keep_recorded(previous, observed):
    """A host left without a GPU does not say which driver files a container
    with static mounts still has: its previous observation does."""
    recorded = (previous.get('gpu_devices') or {}).get(nvidia.KEY)
    if recorded and nvidia.KEY not in (observed.get('gpu_devices') or {}) and nvidia.mount_lines(
            observed['config'].encode()):
        observed['gpu_devices'] = {**(observed.get('gpu_devices') or {}), nvidia.KEY: recorded}


def verify_observation(expected, observed, record=None):
    found = observed.get('gpu_devices', {})
    cards = [value.get(nvidia.KEY) or nvidia.NOTHING for value in (found, expected)]
    if (drm.unnumbered(without_nvidia(found)) != drm.unnumbered(without_nvidia(expected))
            or not (record or nvidia.same_inventory(*cards))):
        raise ValueError(translate('The acceleration evidence differs from the verified inventory'))
    verify(expected, record)


def validate_runtime(vmid, deployment, rebuilt=True):
    if nvidia.enabled(deployment):
        value = nvidia.host_inventory(nvidia.needs_card(deployment))
        if not value['gpus'] or not rebuilt and not nvidia.installed(
                nvidia.command('pct', 'config', str(vmid)).encode()):
            return
        if dynamic_mode(deployment):
            if not nvidia.sees_its_cards(vmid, value, deployment, rebuilt):
                raise ValueError(translate('NVML does not match the current host driver'))
        else:
            nvidia.validate_runtime(vmid, value, deployment, rebuilt)


def check_recovery_entries(config, state):
    runtime_settings.check_recovery(config, state)
    for key in ('record', 'candidate_contract'):
        config = runtime_settings.filter_config(config, state.get(key, {}).get('deployment', {}),
                                                *runtime_settings.recovery_ids(state))
    entries = nvidia.mount_lines(config)
    if not entries:
        return
    observed = (state.get('record') or {}).get('observed') or {}
    values = [(value or {}).get(nvidia.KEY) for value in (
        state.get('original_gpu_devices'), state.get('desired_gpu_devices'), observed.get('gpu_devices'))]
    for value in values:
        if value:
            try:
                nvidia.check_mounts(config, value, complete=False)
                return
            except ValueError:
                continue
    raise ValueError(translate('LXC entries outside the NVIDIA inventory of the journal'))
