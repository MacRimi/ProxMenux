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


def check_dynamic(config, value, deployment):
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
    return dynamic.validate(config, value, value, hooks[0], match[1], capabilities)


def runtime_inventory(observed_gpu):
    # Older observations may lack the runtime inventory; the live host fills it.
    value = (observed_gpu or {}).get(nvidia.KEY)
    return value if value is not None else nvidia.snapshot()


def verify_baseline(expected, deployment):
    if not dynamic_mode(deployment):
        verify(expected)
        return
    drm.verify({p: v for p, v in expected.items() if p != nvidia.KEY})
    if dynamic.gpu_identity(runtime_inventory(expected)) != dynamic.gpu_identity(nvidia.snapshot()):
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
        value = nvidia.snapshot()
        if set(result) & set(value['devices']):
            raise ValueError(translate('Duplicated NVIDIA devices'))
        result[nvidia.KEY] = value
    return result


def verify(expected):
    drm.verify({p: v for p, v in expected.items() if p != nvidia.KEY})
    if nvidia.KEY in expected:
        nvidia.verify(expected[nvidia.KEY])


def check(config, deployment, *ids_configs):
    config = runtime_settings.filter_config(config, deployment, *ids_configs)
    expected = planned(deployment)
    value = expected.get(nvidia.KEY)
    if value:
        nvidia.check_devices(config, value)
        if dynamic_mode(deployment):
            check_dynamic(config, value, deployment)
        else:
            nvidia.check_mounts(config, value)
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
    if any(isinstance(p, str) and p.startswith('/dev/nvidia') for p in drm.actual_devices(config)):
        result[nvidia.KEY] = nvidia.snapshot()
    return result


def verify_observation(expected, observed):
    if observed.get('gpu_devices', {}) != expected:
        raise ValueError(translate('The acceleration evidence differs from the verified inventory'))
    verify(expected)


def validate_runtime(vmid, deployment):
    if nvidia.enabled(deployment):
        value = nvidia.snapshot()
        if dynamic_mode(deployment):
            rows = nvidia.command('pct', 'exec', str(vmid), '--', 'nvidia-smi', nvidia.QUERY, '--format=csv,noheader')
            if sorted(line.strip() for line in rows.splitlines() if line.strip()) != value['gpus']:
                raise ValueError(translate('NVML does not match the current host driver'))
        else:
            nvidia.validate_runtime(vmid, value)


def check_recovery_entries(config, state):
    runtime_settings.check_recovery(config, state)
    for key in ('record', 'candidate_contract'):
        config = runtime_settings.filter_config(config, state.get(key, {}).get('deployment', {}),
                                                *runtime_settings.recovery_ids(state))
    entries = nvidia.mount_lines(config)
    if not entries:
        return
    values = [state.get(key, {}).get(nvidia.KEY) for key in ('original_gpu_devices', 'desired_gpu_devices')]
    for value in values:
        if value:
            try:
                nvidia.check_mounts(config, value, complete=False)
                return
            except ValueError:
                continue
    raise ValueError(translate('LXC entries outside the NVIDIA inventory of the journal'))
