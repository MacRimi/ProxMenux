"""Explicitly adopt supported Proxmox mounts and devices into an OCI instance."""
from __future__ import annotations

import copy
from pathlib import Path
import re
import uuid

import oci_instances as instances
import oci_accelerators as accelerators
import oci_gpu_devices as gpu_devices
import oci_host_mounts as host_mounts
import oci_mount_idmap as mount_idmap
import oci_instance_transaction as transaction
import oci_native_modify as native_modify
from oci_installation_state import disk_size_gb, parse_config, proxmox_mount_options, sha
from oci_ui import translate

CONFIGS = Path('/etc/pve/lxc')


def _managed_size(value):
    """The size Proxmox records for a disk the container has, as it is: a disk
    grown there by a part of a GiB keeps that size."""
    size = disk_size_gb(value)
    if not size:
        raise ValueError(translate('The disk size cannot be reproduced'))
    return size


def _proxmox_options(key, options, unprivileged):
    """What Proxmox alone uses of a mount (acl, quota, replication, shared,
    mount options), kept so a new container gets it back."""
    try:
        return proxmox_mount_options(options, unprivileged)
    except ValueError as error:
        raise ValueError(f'{key}: {error}') from None


def _managed_storage(key, source, vmid):
    if ':' not in source:
        raise ValueError(f'{key}: {translate("Invalid Proxmox volume ID")}')
    storage, volume = source.split(':', 1)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', storage) or not volume:
        raise ValueError(f'{key}: {translate("Invalid Proxmox volume ID")}')
    if not re.search(rf'(?:^|/)(?:vm|subvol)-{vmid}-disk-[0-9]+(?:\.|$)', volume):
        raise ValueError(f'{key}: {translate("The volume ID does not contain a disk name for this CT; automatic adoption is unsafe")}')
    return storage


def _mount(key, value, vmid, unprivileged=True):
    source, *parts = value.split(',')
    if not source or not parts or any('=' not in part for part in parts):
        raise ValueError(f'{key}: {translate("Incomplete mount configuration")}')
    options = dict(part.split('=', 1) for part in parts)
    if len(options) != len(parts):
        raise ValueError(f'{key}: {translate("Unsupported mount options")}')
    proxmox = _proxmox_options(key, options, unprivileged)
    kept = {'proxmox_options': proxmox} if proxmox else {}
    target = host_mounts.valid_path(options.get('mp'))
    read_only = options.get('ro', '0') == '1'
    if options.get('ro', '0') not in ('0', '1'):
        raise ValueError(f'{key}: {translate("Invalid read-only option")}')
    if source.startswith('/'):
        if options.get('backup', '0') != '0' or 'size' in options:
            raise ValueError(f'{key}: {translate("Host directories cannot be included in vzdump")}')
        host_mounts.validate_source(source)
        return {'type': 'host-bind', 'container_path': target, 'source': source,
                'size_gb': None, 'backup': False, 'read_only': read_only,
                'create_if_missing': False, **kept,
                **({'idmap': mount_idmap.normalize_idmap(options['idmap'])} if options.get('idmap') else {})}
    if options.get('idmap'):
        raise ValueError(translate('Mount ID mapping currently supports host directory mounts only'))
    # A volume left out of backups (backup=0, or no flag as Proxmox writes
    # it) is kept as the user set it.
    if options.get('backup', '0') not in ('0', '1'):
        raise ValueError(f'{key}: {translate("Unsupported mount options")}')
    storage = _managed_storage(key, source, vmid)
    return {'type': 'managed-volume', 'container_path': target, 'source': storage,
            'size_gb': _managed_size(options.get('size')), 'backup': options.get('backup', '0') == '1',
            'read_only': read_only, **kept}


def _device(key, value):
    parts = value.split(',')
    try:
        fields = gpu_devices.device_fields(value)
    except ValueError:
        raise ValueError(f'{key}: {translate("Incomplete device configuration")}') from None
    if len(fields) != len(parts) or set(fields) - {'path', 'mode', 'gid', 'uid', 'deny-write'}:
        raise ValueError(f'{key}: {translate("Unsupported device options")}')
    path = fields.get('path')
    if not gpu_devices.known_path(path):
        raise ValueError(f'{key}: {translate("Device outside the supported profiles; NVIDIA and device trees require another profile")}')
    snapshot = gpu_devices.snapshot(path)
    mode = fields.get('mode', '0660')
    if not re.fullmatch(r'0?[0-7]{3}', mode):
        raise ValueError(f'{key}: {translate("Invalid device mode")}')
    gid = int(fields.get('gid', '0'))
    if gid not in (0, snapshot['gid']):
        raise ValueError(f'{key}: {translate("Device GID does not match the host")}')
    if fields.get('deny-write', '0') not in ('0', '1'):
        raise ValueError(f'{key}: {translate("Invalid device permissions")}')
    uid = int(fields.get('uid', '0'))
    if uid < 0 or uid >= 4294967295:
        raise ValueError(f'{key}: {translate("Invalid device UID")}')
    device = {'id': 'adopted-' + path.removeprefix('/dev/').replace('/', '-'),
              'kind': 'block-device' if gpu_devices.block_path(path) else 'character-device',
              'host_path': path, 'container_path': path,
              'mode': mode, 'gid_strategy': 'host-device-gid' if gid == snapshot['gid'] else 'none',
              'deny_write': fields.get('deny-write', '0') == '1'}
    if uid:
        device['uid'] = uid
    if gpu_devices.gpu_path(path) and path != '/dev/kfd':
        if 'driver' in snapshot:
            device['drm_drivers'] = [snapshot['driver']]
        else:
            device['drm_vendor_ids'] = [snapshot['vendor']]
    return device


def nvidia_lines(settings):
    """The devN lines of a configuration that pass an NVIDIA node."""
    result = {}
    for key, value in settings.items():
        if re.fullmatch(r'dev[0-9]+', key):
            try:
                path = gpu_devices.device_fields(value).get('path') or ''
            except ValueError:
                continue
            if path.startswith('/dev/nvidia'):
                result[key] = value
    return result


def adopt_nvidia(deployment, before, now):
    """Take into the NVIDIA runtime of `deployment` the cards taken out of the
    container or given back in Proxmox, in any slot and with any permissions:
    a new container gets those of the host. `before` and `now` are the
    nvidia_lines of the two configurations. Returns the lines for the review."""
    if before == now:
        return []
    nvidia = accelerators.nvidia
    old, new = ({gpu_devices.device_fields(value)['path']: key for key, value in lines.items()}
                for lines in (before, now))
    inventory = nvidia.host_inventory(any(map(nvidia.CARD.fullmatch, new)))['devices']
    unknown = sorted(key for path, key in new.items() if path not in (inventory or old))
    if unknown:
        raise ValueError(translate('This host does not have these NVIDIA devices, added to the container in Proxmox: '
                                   '{devices}. Remove them from the container and try again; nothing was changed.')
                         .format(devices=', '.join(f'{key} ({path})' for path, key in sorted(new.items())
                                                   if key in unknown)))
    cards = {path for path in inventory if nvidia.CARD.fullmatch(path)}
    left = cards & new.keys()
    device = next(item for item in deployment['devices'] if item.get('kind') == 'nvidia-runtime')
    removed = nvidia.removed_cards(deployment)
    # A card the host no longer has was not a choice: a container left without
    # any after losing one keeps its earlier choices, and a new container gets
    # what the host has (see nvidia.chosen). A host without any gives none.
    every = removed == nvidia.EVERY_CARD or not inventory or bool(cards & old.keys())
    removed = (cards if removed == nvidia.EVERY_CARD else {*removed, *(cards & old.keys())}) - left
    # A node the host got later is given by the next update.
    missing = sorted((old.keys() & inventory.keys()) - cards - new.keys() if left else () if removed else cards)
    if missing:
        raise ValueError(translate('The NVIDIA runtime of this application needs {path}. Add it to the container '
                                   'in Proxmox.').format(path=', '.join(missing)))
    device.pop('removed_cards', None)
    if removed or not inventory:
        device['removed_cards'] = sorted(removed) if left or not every else nvidia.EVERY_CARD
    details = [f"{key}: {path} ({translate('removed from the container in Proxmox')})"
               for path, key in sorted(old.items()) if path not in new]
    for path, key in sorted(new.items()):
        if before.get(key) != now[key]:
            details.append(f'{key}: {path}' + (
                '' if path not in inventory
                or nvidia.host_permissions(gpu_devices.device_fields(now[key]), inventory[path])
                else f" ({translate('the next update gives it the permissions it has on the host')})"))
    return details


# A plain lxc.environment line the user wrote is a variable like the others
# (see accelerators.plain_environment); the NVIDIA ones are the engine's.
ENVIRONMENT_KEYS = ('env', 'lxc.environment.runtime', 'lxc.environment')


def _variables(config, deployment):
    return native_modify.environment(accelerators.with_plain_environment(config, deployment))


def environment_changed(record, config, changed):
    """Whether the variables were changed in Proxmox. Plain lxc.environment
    lines are compared one by one: the settings keep only the last."""
    return (any(key in ENVIRONMENT_KEYS for key in changed)
            or accelerators.plain_environment_lines(record['observed']['config'], record['deployment'])
            != accelerators.plain_environment_lines(config, record['deployment']))


def _environment(record, config):
    """Variables changed in Proxmox since the last operation. Values are
    applied but never listed: they may be passwords. A variable the image
    defines and the user removed comes back with its value, as in Docker."""
    before = _variables(record['observed']['config'].encode(), record['deployment'])
    now = _variables(config, record['deployment'])
    removed = sorted(before.keys() - now.keys())
    changed = sorted(name for name in now if before.get(name) != now[name])
    return {name: now[name] for name in changed}, removed


def _adopt_environment(deployment, values, removed):
    items = deployment.setdefault('environment', [])
    details = []
    for name, value in values.items():
        matches = [item for item in items if item['name'] == name]
        if len(matches) > 1:
            raise ValueError(translate('Duplicate variable in the contract; review it before editing'))
        if matches:
            matches[0]['value'] = value
            details.append(f"env {name}: {translate('value changed in Proxmox')}")
        else:
            items.append({'name': name, 'value': value, 'sensitive': True})
            details.append(f"env {name}: {translate('added in Proxmox')}")
    for name in removed:
        items[:] = [item for item in items if item['name'] != name]
        details.append(f"env {name}: {translate('removed in Proxmox')}")
    return details


def _storage_change(key, value, deployment, vmid, unprivileged=True):
    """A disk resized or moved in Proxmox, or its options changed there: the
    record follows it. A volume the user replaced with a host directory, or
    the other way round, becomes the new mount; the replaced disk stays in
    Proxmox as unused. Returns that new mount, or None."""
    if key == 'rootfs':
        storage = value.split(':', 1)[0]
        fields = dict(part.split('=', 1) for part in value.split(',')[1:] if '=' in part)
        deployment['rootfs'].update(storage=storage, size_gb=_managed_size(fields.get('size')))
        deployment['rootfs'].pop('proxmox_options', None)
        if proxmox := _proxmox_options(key, fields, unprivileged):
            deployment['rootfs']['proxmox_options'] = proxmox
        return None
    current = _mount(key, value, vmid, unprivileged)
    mounts = deployment.get('mounts', [])
    for index, mount in enumerate(mounts):
        if mount.get('container_path') == current['container_path']:
            if mount.get('type') != current['type']:
                mounts[index] = current
                return current
            mount.update({field: current[field] for field in ('source', 'size_gb', 'read_only', 'backup')})
            for field in ('idmap', 'proxmox_options'):
                mount.pop(field, None)
                if current.get(field):
                    mount[field] = current[field]
    return None


MOUNT_OR_DEVICE = re.compile(r'(mp|dev)[0-9]+')


def _option_changes(previous, fields):
    """The options of a disk changed in Proxmox besides its size and backup
    flag (acl, quota, mount options, replication...): never a secret."""
    shown = []
    for name in sorted(previous.keys() | fields.keys()):
        if name in ('mp', 'size', 'backup'):
            continue
        if name not in fields:
            shown.append(f"{name}: {translate('removed in Proxmox')}")
        elif previous.get(name) != fields[name]:
            shown.append(f'{name}={fields[name]}')
    return shown


def released_overrides(before, current, custom_keys):
    """A user, group, working directory or stop signal deleted in Proxmox:
    the container follows the recipe again, as with a start command."""
    return sorted(key for key in transaction.LXC_OVERRIDES
                  if key in before and key not in current and key not in custom_keys)


def _custom_lxc_changes(saved, custom, released):
    """The raw lxc.* lines the user added, changed or removed in Proxmox."""
    lxc_key = transaction.lxc_key
    added = [line for line in custom if line not in saved]
    removed = [line for line in saved if line not in custom]
    details = []
    for line in added:
        changed = lxc_key(line) in transaction.LXC_OVERRIDES and any(
            lxc_key(old) == lxc_key(line) for old in removed)
        details.append(f"{line} ({translate('value changed in Proxmox') if changed else translate('added in Proxmox')})")
    replaced = {lxc_key(line) for line in added}
    for line in removed:
        key = lxc_key(line)
        if key in replaced and key in transaction.LXC_OVERRIDES:
            continue
        if key in transaction.LXC_OVERRIDES and key not in {lxc_key(new) for new in custom}:
            details.append(f"{key}: {translate('removed in Proxmox; the value of the oci-compose is used again')}")
        else:
            details.append(f"{line} ({translate('removed in Proxmox')})")
    details += [f"{key}: {translate('removed in Proxmox; the value of the oci-compose is used again')}" for key in released]
    return details


def is_unprivileged(settings):
    return settings.get('unprivileged', '0') == '1'


def adopt_settings(record, config, deployment, owned=()):
    """Take into `deployment` the settings changed in Proxmox since the last
    operation that every OCI container keeps: resources, network, hostname,
    start at boot, entrypoint, variables, the root disk and raw lxc.* lines.
    The keys in `owned` (mounts and devices) are left to the caller, which
    knows how its container uses them. A change no container can keep stops
    here. Returns what was taken, for the review."""
    before, current = transaction.settings(record['observed']['config'].encode()), transaction.settings(config)
    changed = sorted(key for key in before.keys() | current.keys() if before.get(key) != current.get(key))
    details = []
    # Detached disks are carried as they are (see propose).
    skipped = [key for key in changed if key in owned or re.fullmatch(r'unused[0-9]+', key)]
    if environment_changed(record, config, changed):
        details += _adopt_environment(deployment, *_environment(record, config))
        skipped += ENVIRONMENT_KEYS
    custom = transaction.custom_lxc(record, config)
    saved = record['deployment'].get('custom_lxc', [])
    custom_keys = {line.split(': ', 1)[0] for line in (*custom, *saved)}
    released = released_overrides(before, current, custom_keys)
    details += _custom_lxc_changes(saved, custom, released)
    if custom:
        deployment['custom_lxc'] = custom
    else:
        deployment.pop('custom_lxc', None)
    skipped += custom_keys
    skipped += released
    if 'rootfs' in changed and 'rootfs' in current and 'rootfs' in before:
        _storage_change('rootfs', current['rootfs'], deployment, record['vmid'], is_unprivileged(current))
        skipped.append('rootfs')
    # What the caller or the steps above took is compared as it was before;
    # every other difference is a setting the record takes or refuses.
    filtered = b'\n'.join(line for line in config.splitlines()
                          if not any(line.startswith(key.encode() + b': ') for key in skipped))
    filtered += b''.join(b'\n' + line for line in record['observed']['config'].encode().splitlines()
                         if any(line.startswith(key.encode() + b': ') for key in skipped))
    filtered += b'\n'
    # Before the address the container had is replaced by the adopted one.
    instances.record_address_templates(deployment, record.get('template'), record)
    for key, value in transaction.external_changes(record, filtered).items():
        section, name = transaction.ADOPTABLE[key]
        target = deployment.setdefault(section, {}) if section else deployment
        transaction.take_adopted(target, name, value)
    return details


def pending_changes(vmid):
    """The settings changed in Proxmox that wait for the container to restart,
    each with the path it mounts when it is a disk, a directory or a device.
    `pct config` shows them as already done."""
    try:
        text = (CONFIGS / f'{int(vmid)}.conf').read_text(errors='replace')
    except (OSError, TypeError, ValueError):
        return []
    current, pending, section = {}, {}, None
    for line in text.splitlines():
        if line.startswith('['):
            section = line.strip()
            continue
        key, separator, value = line.partition(':')
        if not separator or line.startswith('#'):
            continue
        if section is None:
            current[key.strip()] = value.strip()
        elif section == '[pve:pending]':
            pending[key.strip()] = value.strip()
    removed = {name.lstrip('!') for name in re.split(r'[,;\s]+', pending.pop('delete', '')) if name.lstrip('!')}
    result = []
    for key in sorted(removed | set(pending)):
        value = current.get(key) or pending.get(key) or ''
        options = dict(part.split('=', 1) for part in value.split(',')[1:] if '=' in part)
        path = '/' if key == 'rootfs' else options.get('mp') or options.get('path')
        if path is None and re.fullmatch(r'dev[0-9]+', key):
            path = value.split(',', 1)[0] or None
        result.append(f'{key} ({path})' if path else key)
    return result


def refuse_pending(vmid):
    """Proxmox applies what waits for a restart when the container starts
    again: taken before, the new container would get what the running one
    does not have yet. Nothing is stopped or changed. A locked container is
    refused here too."""
    transaction.refuse_locked(vmid)
    pending = pending_changes(vmid)
    if pending:
        raise ValueError(translate('These settings were changed in Proxmox and wait for the container to restart: '
                                   '{settings}. Restart the container, or revert the pending changes in Proxmox, '
                                   'and try again; nothing was changed.').format(settings=', '.join(pending)))


def propose(record, config, member=False):
    if (record.get('status') != 'installed' or (not member and (
            record.get('stack') or record.get('stack_member') or record.get('native_stack_intent')
            or record.get('deployment', {}).get('stack_managed')))):
        raise ValueError(translate('Only an installed standalone OCI instance can adopt external changes'))
    if instances.identity(config) != record['installation_id']:
        raise ValueError(translate('The container identity changed; nothing was adopted'))
    refuse_pending(record.get('vmid'))
    if transaction.nested_mounts.idmapped_overlays(config):
        raise ValueError(translate('An ID-mapped mount is shadowed by a recursive bind. Revert the manual mapping and apply it through OCI Modify.'))
    if transaction.nested_mounts.stale(config):
        transaction.nested_mounts.follow(record['vmid'])
        config = instances.command('pct', 'config', str(record['vmid']))
    before, current = transaction.settings(record['observed']['config'].encode()), transaction.settings(config)
    changed = sorted(key for key in before.keys() | current.keys() if before.get(key) != current.get(key))
    # Notes do not describe a mount, device or runtime setting. The OCI marker
    # was checked above, so a presentation-only change needs no adoption. Nor
    # is a lock a setting: one on the container was refused above.
    changed = [key for key in changed if key not in ('description', 'lock')]
    # The NVIDIA nodes of an application with that runtime are one device.
    nvidia_before, nvidia_now = nvidia_lines(before), nvidia_lines(current)
    nvidia_changed = nvidia_before != nvidia_now and accelerators.nvidia.enabled(record['deployment'])
    if nvidia_changed:
        nvidia_keys = [key for key in changed if key in nvidia_before or key in nvidia_now]
        before = {key: value for key, value in before.items() if key not in nvidia_before}
        current = {key: value for key, value in current.items() if key not in nvidia_now}
        changed = [key for key in changed if before.get(key) != current.get(key)]
    environment = None
    if environment_changed(record, config, changed):
        changed = [key for key in changed if key not in ENVIRONMENT_KEYS]
        environment = _environment(record, config)
    custom = transaction.custom_lxc(record, config)
    custom_keys = {line.split(': ', 1)[0] for line in (*custom, *record['deployment'].get('custom_lxc', []))}
    released = released_overrides(before, current, custom_keys)
    custom_changed = sorted(custom) != sorted(record['deployment'].get('custom_lxc', [])) or bool(released)
    changed = [key for key in changed if key not in custom_keys and key not in released]
    # A disk detached in Proxmox is one of the container's own: Proxmox lists
    # no other as unused, and an update parks it aside and gives it back.
    unused = [key for key in changed if re.fullmatch(r'unused[0-9]+', key)]
    changed = [key for key in changed if key not in unused]
    new_keys = [key for key in changed if key not in before and re.fullmatch(r'(mp|dev)[0-9]+', key)]
    storage = [key for key in changed if key in current and key in before and re.fullmatch(r'rootfs|mp[0-9]+', key)]
    # A disk taken off its path in Proxmox stays in the container as unused,
    # and the path is no longer mounted. A path the recipe requires keeps its
    # disk: the check below refuses to take it away.
    parked = {value for key, value in current.items() if re.fullmatch(r'unused[0-9]+', key)}
    detached = [key for key in changed if key not in current and (
        re.fullmatch(r'dev[0-9]+', key) or (re.fullmatch(r'mp[0-9]+', key) and (
            before[key].startswith('/') or before[key].split(',', 1)[0] in parked)))]
    unsupported = [key for key in changed if key not in new_keys and key not in storage and key not in detached
                   and key != 'net0'
                   and key not in transaction.ADOPTABLE and not transaction.kept_as_is(key)]
    transaction.refuse_container_idmap(unsupported)
    if unsupported:
        transaction.refuse_unsupported(record.get('vmid'), unsupported, before, current)
    if not member and not (new_keys or storage or detached or unused or custom_changed or environment is not None
                           or nvidia_changed or {'net0', 'hostname', 'entrypoint'} & set(changed)):
        return None
    candidate = copy.deepcopy(record)
    deployment = candidate['deployment']
    owned = [key for key in changed if MOUNT_OR_DEVICE.fullmatch(key)]
    if nvidia_changed:
        owned += nvidia_keys
    details = adopt_settings(record, config, deployment, owned=owned)
    if nvidia_changed:
        details += adopt_nvidia(deployment, nvidia_before, nvidia_now)
    replaced = False
    for key in storage:
        mount = (_storage_change(key, current[key], deployment, record['vmid'], is_unprivileged(current))
                 if key != 'rootfs' else None)
        if mount:
            # Reviewed like a new mount: a host directory is not in the backup.
            replaced = True
            details.append(f"{key}: {mount['container_path']} <- {current[key].split(',', 1)[0]} "
                           f"({mount['type']}, backup={int(mount['backup'])})")
            continue
        # Where the disk or directory is now, its size and a backup flag
        # changed in Proxmox: never a secret.
        fields = dict(part.split('=', 1) for part in current[key].split(',')[1:] if '=' in part)
        shown = [fields['size']] if fields.get('size') else []
        previous = dict(part.split('=', 1) for part in before[key].split(',')[1:] if '=' in part)
        if key != 'rootfs' and fields.get('backup', '0') != previous.get('backup', '0'):
            shown.append(f"backup={fields.get('backup', '0')}")
        shown += _option_changes(previous, fields)
        details.append(f"{key}: {current[key].split(',', 1)[0]}" + (f" ({', '.join(shown)})" if shown else ''))
    # A host directory or a device taken away in Proxmox holds no data of the
    # container, and a detached disk is kept with its data as unused.
    for key in detached:
        fields = dict(part.split('=', 1) for part in before[key].split(',') if '=' in part)
        if key.startswith('mp'):
            deployment['mounts'] = [mount for mount in deployment.get('mounts', [])
                                    if mount.get('container_path') != fields.get('mp')]
        else:
            path = fields.get('path') or before[key].split(',', 1)[0]
            deployment['devices'] = [device for device in deployment.get('devices', [])
                                     if device.get('host_path') != path]
        details.append(f"{key}: {before[key].split(',', 1)[0]} ({translate('removed from the container in Proxmox')})")
    for key in unused:
        if key in current:
            details.append(f"{key}: {current[key].split(',', 1)[0]} ({translate('disk detached in Proxmox')})")
    declared = {volume.get('container_path') for volume in
                ((record.get('template') or {}).get('container_contract') or {}).get('volumes', [])}
    for key in new_keys:
        if key.startswith('mp'):
            mount = _mount(key, current[key], record['vmid'], is_unprivileged(current))
            # A path added in Proxmox is an extra one, which Modify can remove.
            if mount['container_path'] not in declared:
                mount['custom'] = True
            deployment.setdefault('mounts', []).append(mount)
            details.append(f"{key}: {mount['container_path']} <- {current[key].split(',', 1)[0]} "
                           f"({mount['type']}, backup={int(mount['backup'])})")
        else:
            device = _device(key, current[key])
            deployment.setdefault('devices', []).append(device)
            kind = ('GPU' if gpu_devices.gpu_path(device['host_path'])
                    else 'USB/Coral/NPU' if gpu_devices.peripheral_path(device['host_path']) else None)
            details.append(f"{key}: {device['host_path']}" + (f" ({kind})" if kind else ''))
    candidate['observed']['config'] = config.decode()
    candidate['observed']['config_sha256'] = sha(config)
    candidate['observed']['gpu_devices'] = accelerators.capture(config)
    candidate['observed']['host_bind_sources'] = host_mounts.capture_sources(config)
    host_mounts.keep_recorded(record['observed'], candidate['observed'])
    accelerators.keep_recorded(record['observed'], candidate['observed'])
    if any(key.startswith('mp') for key in detached):
        # Against the record: the preflight compares the candidate with itself.
        transaction.required_paths_kept(record, candidate)
    transaction.preflight(candidate, copy.deepcopy(candidate), config, coordinated=member, adopting=True)
    # A disk or a device is reviewed; the rest is what the user already decided.
    return {'candidate': candidate, 'details': details, 'review': bool(new_keys) or replaced,
            'previous_record_hash': sha(instances.location(instances.ROOT, record['vmid']).read_bytes()),
            'config_sha256': sha(config)}


def commit(root, vmid, proposal):
    with instances.locked(root):
        return commit_locked(root, vmid, proposal)


def commit_locked(root, vmid, proposal, member=False):
    record = instances.read(root, vmid)
    path = instances.location(root, vmid)
    if sha(path.read_bytes()) != proposal['previous_record_hash']:
        raise ValueError(translate('The OCI contract changed while reviewing; nothing was adopted'))
    config = instances.command('pct', 'config', str(vmid))
    if sha(config) != proposal['config_sha256']:
        raise ValueError(translate('The LXC changed while reviewing; nothing was adopted'))
    checked = propose(record, config, member)
    if checked is None or checked['details'] != proposal['details']:
        raise ValueError(translate('The proposed changes no longer match; nothing was adopted'))
    candidate = checked['candidate']
    observed = instances.observe(vmid, record['installation_id'], record['observed']['archive_path'],
                                 record['observed']['resolved_registry_digest'], record['observed']['image'])
    if observed['config_sha256'] != proposal['config_sha256']:
        raise ValueError(translate('The LXC changed during verification; nothing was adopted'))
    host_mounts.keep_recorded(record['observed'], observed)
    candidate['observed'] = observed
    transaction.remember_application_ids(record, candidate)
    history = path.parent / 'history'
    instances.write(history / f'before-reconciliation-{uuid.uuid4().hex}.json', record)
    instances.write(path, candidate)
    return candidate


def changed_host_sources(root, vmid):
    """The shared directories of an application that are not the ones recorded:
    what `accept_host_sources` takes once a person agrees."""
    record = instances.read(root, vmid)
    if not record['observed'].get('host_bind_sources'):
        return {}
    return host_mounts.changed_sources(record['observed'], instances.command('pct', 'config', str(vmid)))


def host_source_warnings(root, vmid, sources):
    """What a person should know before accepting those directories: one that
    is empty now, and one the application could not write to."""
    import oci_stack_modify
    record = instances.read(root, vmid)
    config = instances.command('pct', 'config', str(vmid))
    owner = oci_stack_modify.directory_owner(record, config)
    warnings = []
    for key, value in parse_config(config).items():
        source, *rest = value.split(',')
        if not re.fullmatch(r'mp[0-9]+', key) or source not in sources:
            continue
        options = dict(item.split('=', 1) for item in rest if '=' in item)
        try:
            empty = not any(Path(source).iterdir())
        except OSError:
            empty = False
        if empty:
            warnings.append(f"{translate('This directory is empty now; check that its share is mounted:')} {source}")
        if options.get('ro') != '1' and not options.get('idmap') and host_mounts.unwritable(
                source, *owner, options.get('mp', '')):
            warnings.append(host_mounts.unwritable_warning(source, *owner))
    return warnings


def accept_host_sources(root, vmid, shown):
    """Record the shared directories a person was shown as the ones the
    application uses from now on. Nothing else of the record changes."""
    with instances.locked(root, instances.OPERATION_WAIT):
        record = instances.read(root, vmid)
        if instances.operation_pending(record):
            raise ValueError(translate('The container has an operation pending; finish or recover it first'))
        config = instances.command('pct', 'config', str(vmid))
        if instances.identity(config) != record['installation_id']:
            raise ValueError(translate('The container identity changed; nothing was adopted'))
        changed = host_mounts.changed_sources(record['observed'], config)
        if changed.keys() != shown.keys() or any(
                recorded != shown[source][0] or not host_mounts.same_source(shown[source][1], current)
                for source, (recorded, current) in changed.items()):
            raise ValueError(translate('The proposed changes no longer match; nothing was adopted'))
        path = instances.location(root, vmid)
        instances.write(path.parent / 'history' / f'before-reconciliation-{uuid.uuid4().hex}.json', record)
        for source, (_, current) in changed.items():
            record['observed']['host_bind_sources'][source] = current
        instances.write(path, record)
        if record.get('stack') or record.get('stack_member'):
            import oci_stack_modify
            oci_stack_modify.snapshot(root, vmid)
        return record
