"""Edit an installed application's LXC configuration, retaining its rootfs/data.

Runtime changes use a controlled stop/start, not pct destroy/create. Values,
including secrets and NUL-separated environment, reach PVE over stdin only.
"""
import copy
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import uuid

import oci_instances as instances
import oci_instance_transaction as transaction
import oci_resource_modify as resources
import oci_gpu_devices as devices
import oci_host_mounts as host_mounts
import oci_mount_idmap as mount_idmap
from oci_installation_state import image_environment, parse_config, sha
from oci_ui import translate, msg_info, msg_ok, msg_warn

PERL_UPDATE = r'''
use strict; use warnings; use JSON::PP;
use PVE::RPCEnvironment; use PVE::INotify; use PVE::API2::LXC::Config;
PVE::RPCEnvironment->setup_default_cli_env();
# The values stay as their UTF-8 bytes: decoded characters would be written
# to the configuration as Latin-1, which the application cannot read.
my $p = JSON::PP->new->decode(do { local $/; <STDIN> });
$p->{node} = PVE::INotify::nodename();
PVE::API2::LXC::Config->update_vm($p);
'''


def environment(config):
    result = {}
    entries = []
    for line in config.decode().splitlines():
        if line.startswith('lxc.environment.runtime: '):
            entries.append(line.split(': ', 1)[1])
        elif line.startswith('env: '):
            # pct config exposes PVE's public env property, whereas older
            # observations and native files contain repeated runtime lines.
            entries.extend(line.split(': ', 1)[1].split('\0'))
    for entry in entries:
        name, sep, value = entry.partition('=')
        if not sep:
            raise ValueError(translate('Duplicate variable in the contract; review it before editing'))
        # A variable set twice takes its last value, as it does in LXC.
        result[name] = value
    return result


def environment_values(items):
    result = {}
    for item in items:
        name, value = item['name'], str(item['value'])
        if (not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) or name in result
                or any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise ValueError(translate('The value contains an unsupported character'))
        result[name] = value
    return result


def edited_environment(current, image, wanted, unset):
    env = current.copy()
    defaults = image_environment((image or {}).get('defaults', {}).get('Env'))
    for name in unset:
        # Removing an override reveals the image's value, if it has one.
        if name in defaults:
            env[name] = defaults[name]
        else:
            env.pop(name, None)
    env.update(wanted)
    return env


def encode_environment(env):
    return '\0'.join(f'{name}={value}' for name, value in env.items())


def changes(record, candidate, config):
    """Only unchanged recipes and native settings; adapters keep their installer."""
    # Compared in the form the candidate takes, as the CPU and RAM edit is.
    old = transaction.with_sound_nodes(transaction.with_default_healthcheck(copy.deepcopy(record)))
    candidate = transaction.with_default_healthcheck(copy.deepcopy(candidate))
    # A derived check follows the variables, which this path applies itself.
    if (transaction.without_derived_healthcheck(old['template'])
            != transaction.without_derived_healthcheck(candidate['template'])
            or old['deployment'].get('host_monitor')
            or any(k in record for k in ('stack', 'stack_member', 'native_stack_intent'))
            or old['deployment'].get('stack_managed')):
        return None
    before, after = old['deployment'], candidate['deployment']
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    allowed = {'resources', 'network', 'environment', 'devices', 'mounts', 'hardware_profile'}
    if not changed or changed - allowed:
        return None
    resource_keys = {k for k in before.get('resources', {}).keys() | after.get('resources', {}).keys()
                     if before.get('resources', {}).get(k) != after.get('resources', {}).get(k)}
    if resource_keys - {'cores', 'memory_mb', 'swap_mb', 'cpu_units'}:
        return None
    if 'environment' in changed:
        # Proxmox cannot edit a plain lxc.environment line, which LXC applies
        # after the env property: a rebuild writes that variable itself.
        previous = {item['name']: item.get('value') for item in before.get('environment', [])}
        wanted = {item['name']: item.get('value') for item in after.get('environment', [])}
        edited = {name for name in previous.keys() | wanted.keys() if previous.get(name) != wanted.get(name)}
        if edited & transaction.gpu_devices.plain_environment(config, record['deployment']).keys():
            return None
    if 'devices' in changed:
        if any(d.get('kind', 'character-device') not in ('character-device', 'block-device')
               or d.get('append_host_device_gid_to_environment')
               for plan in (before, after) for d in plan.get('devices', [])):
            return None
        if before.get('device_permissions') or after.get('device_permissions'):
            return None
    if 'mounts' in changed:
        if any(transaction.is_file_bind(m) for plan in (before, after) for m in plan.get('mounts', [])):
            return None
        if transaction.nested_mounts.without(config) != config:
            # The installer also regenerates the recursive bind entries and
            # hooks associated with these mounts.
            return None
        # A volume that takes what the rootfs keeps at its path is made by a
        # rebuild, which carries that content into it.
        if transaction.rootfs_volume_paths(record, candidate['template'], after):
            return None
        old_mounts = {m['container_path']: m for m in before.get('mounts', [])}
        mounts = host_mounts.mount_table()
        for mount in after.get('mounts', []):
            original = old_mounts.get(mount['container_path'])
            # A host directory added or changed here gets no recursive entry:
            # if something is mounted inside it, only the installer shows it.
            if (mount != original and mount['type'] == 'host-bind' and not mount.get('idmap')
                    and host_mounts.has_submount(str(Path(mount['source']).resolve()), mounts)):
                return None
            # Permission grants and installer-specific mount attributes need
            # their normal installer, including when only their source changes.
            if mount.get('grant_access'):
                return None
            if original:
                fields = {k for k in original.keys() | mount.keys() if original.get(k) != mount.get(k)}
                native_fields = {'read_only', 'backup', 'create_if_missing'}
                if original['type'] == mount['type'] == 'host-bind':
                    native_fields.update(('source', 'idmap'))
                if fields - native_fields:
                    return None
    return changed


def plan(record, candidate, config):
    changed = changes(record, candidate, config)
    if not changed:
        return None
    transaction.preflight(record, candidate, config, in_place=True)
    old, new = record['deployment'], candidate['deployment']
    cfg = parse_config(config)
    values, delete = {}, []
    if 'resources' in changed:
        for key, native, minimum in (('cores', 'cpulimit' if 'cpulimit' in cfg and 'cores' not in cfg else 'cores', 1),
                                     ('memory_mb', 'memory', 128), ('swap_mb', 'swap', 0), ('cpu_units', 'cpuunits', 1)):
            value = new['resources'].get(key)
            if old['resources'].get(key) == value:
                continue
            if value is None and key == 'cpu_units':
                if native in cfg: delete.append(native)
            elif isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise ValueError(translate('Invalid resource value'))
            else:
                values[native] = str(value)
    if 'network' in changed:
        network = new['network']
        if set(network) - {'bridge', 'ipv4', 'gateway', 'firewall', 'host_managed', 'mac_address', 'vlan_tag'}:
            raise ValueError(translate('Unsupported network settings'))
        if not re.fullmatch(r'[A-Za-z0-9_.:-]+', network['bridge']):
            raise ValueError(translate('Invalid bridge'))
        import oci_extra_network
        if not oci_extra_network.bridge_exists(network['bridge']):
            raise ValueError(translate('The selected bridge does not exist'))
        address = network['ipv4']
        if address not in ('dhcp', 'manual'):
            if ipaddress.ip_interface(address).version != 4:
                raise ValueError(translate('Invalid IPv4 address'))
        gateway = network.get('gateway')
        if gateway and ipaddress.ip_address(gateway).version != 4:
            raise ValueError(translate('Invalid IPv4 gateway'))
        fields = dict(p.split('=', 1) for p in cfg['net0'].split(',') if '=' in p)
        fields.update(bridge=network['bridge'], ip=address)
        if gateway: fields['gw'] = gateway
        else: fields.pop('gw', None)
        vlan_tag = network.get('vlan_tag')
        if vlan_tag is not None and (isinstance(vlan_tag, bool) or not isinstance(vlan_tag, int) or not 1 <= vlan_tag <= 4094):
            raise ValueError(translate('The VLAN tag must be a number from 1 to 4094'))
        if vlan_tag: fields['tag'] = str(vlan_tag)
        elif 'vlan_tag' in old['network']: fields.pop('tag', None)
        for key, native in (('firewall', 'firewall'), ('host_managed', 'host-managed')):
            if old['network'].get(key) != network.get(key):
                fields[native] = '1' if network.get(key) else '0'
        if old['network'].get('mac_address') != network.get('mac_address'):
            raise ValueError(translate('The MAC address of the container cannot be kept'))
        values['net0'] = ','.join(k+'='+v for k, v in fields.items())
    if 'environment' in changed:
        # A variable of a plain lxc.environment line stays in that line: it is
        # unchanged here (see changes), and a copy in env would outlive it.
        plain = transaction.gpu_devices.plain_environment(config, record['deployment'])
        previous = {name: value for name, value in environment_values(old.get('environment', [])).items()
                    if name not in plain}
        wanted = {name: value for name, value in environment_values(new.get('environment', [])).items()
                  if name not in plain}
        current = environment(config)
        env = edited_environment(current, record['observed']['image'], wanted, previous.keys() - wanted.keys())
        if env: values['env'] = encode_environment(env)
        elif current: delete.append('env')
    if 'devices' in changed:
        inventory = devices.planned(new)
        existing = {v['path']: k for k, v in ((k, devices.device_fields(v))
                   for k, v in cfg.items() if re.fullmatch(r'dev[0-9]+', k))}
        used = set(existing.values())
        for path, key in existing.items():
            if path not in inventory: delete.append(key)
        for device in new.get('devices', []):
            path = device['host_path']
            key = existing.get(path)
            if not key:
                key = next('dev'+str(n) for n in range(256) if 'dev'+str(n) not in used)
                used.add(key)
            info = inventory[path]
            mode = info['mode'] if device.get('mode') == 'preserve-host' else int(device.get('mode', '0660'), 8)
            values[key] = (f"path={path},mode={mode:04o},uid={int(device.get('uid', 0))},"
                           f"gid={devices.container_gid(device, info)},"
                           f"deny-write={1 if device.get('deny_write') else 0}")
    if 'mounts' in changed:
        # A new mount on a data path kept in the rootfs would hide its data,
        # and the next update would no longer carry it: the update's own rule.
        if {m['container_path'] for m in new.get('mounts', [])} - {m['container_path'] for m in old.get('mounts', [])}:
            transaction.carried_rootfs_paths(record, new)
            transaction.rootfs_carry_room(record['vmid'], record, new, [])
        actual = transaction.mounts(config)
        used = {m['key'] for m in actual.values()}
        wanted = {m['container_path']: m for m in new.get('mounts', [])}
        for target, mount in actual.items():
            if target not in wanted: delete.append(mount['key'])
        for target, mount in wanted.items():
            if target in actual:
                original = next(m for m in old['mounts'] if m['container_path'] == target)
                if mount == original: continue
                fields = dict(p.split('=', 1) for p in actual[target]['value'].split(',')[1:] if '=' in p)
                source = actual[target]['volume']
                if mount['type'] == 'host-bind':
                    source = host_mounts.valid_path(mount['source'])
                    if not Path(source).is_dir() and not mount.get('create_if_missing'):
                        raise ValueError(translate('The host directory does not exist'))
                fields.pop('idmap', None)
                if mapping := mount_idmap.normalize_idmap(mount.get('idmap')):
                    fields['idmap'] = mapping
                fields.update(mp=target, backup='1' if mount['backup'] else '0',
                              ro='1' if mount.get('read_only') else '0')
                values[actual[target]['key']] = source+','+','.join(k+'='+v for k, v in fields.items())
                continue
            key = next('mp'+str(n) for n in range(256) if 'mp'+str(n) not in used)
            used.add(key)
            source = mount['source']
            if mount['type'] == 'managed-volume':
                if not re.fullmatch(r'[A-Za-z0-9_-]+', source):
                    raise ValueError(translate('Invalid storage'))
                source += ':'+str(mount['size_gb'])
            else:
                source = host_mounts.valid_path(source)
                if not Path(source).is_dir():
                    if not mount.get('create_if_missing'):
                        raise ValueError(translate('The host directory does not exist'))
            values[key] = (f"{source},mp={target},backup={1 if mount['backup'] else 0},"
                           f"ro={1 if mount.get('read_only') else 0}")
            if mapping := mount_idmap.normalize_idmap(mount.get('idmap')):
                values[key] += ',idmap=' + mapping
    return {'values': values, 'delete': delete, 'restart': bool(changed - {'resources'}),
            'changed': sorted(changed)}


def verify_values(config, operation):
    """PVE may canonicalize property strings; compare their actual fields."""
    cfg = parse_config(config)
    for key, value in operation['values'].items():
        if key == 'env':
            if environment(config) != dict(item.split('=', 1) for item in value.split('\0')):
                raise ValueError(translate('Proxmox could not apply the container settings'))
        elif re.fullmatch(r'(mp|dev|net)[0-9]+', key):
            if re.fullmatch(r'mp[0-9]+', key):
                source = value.split(',', 1)[0]
                actual_source = cfg.get(key, '').split(',', 1)[0]
                allocating = re.fullmatch(r'[A-Za-z0-9_-]+:[0-9]+', source)
                if (not allocating and actual_source != source) or (allocating and not actual_source.startswith(source.split(':')[0]+':')):
                    raise ValueError(translate('Proxmox could not apply the container settings'))
            desired = dict(p.split('=', 1) for p in value.split(',') if '=' in p)
            actual = dict(p.split('=', 1) for p in cfg.get(key, '').split(',') if '=' in p)
            defaults = {'uid': '0', 'gid': '0', 'deny-write': '0', 'ro': '0', 'backup': '0', 'mode': '0660', 'firewall': '0'}
            def matches(k, v):
                observed = actual.get(k, defaults.get(k))
                if k == 'mode': return observed is not None and int(observed, 8) == int(v, 8)
                return observed == v
            if any(not matches(k, v) for k, v in desired.items()):
                raise ValueError(translate('Proxmox could not apply the container settings'))
        elif cfg.get(key) != value:
            raise ValueError(translate('Proxmox could not apply the container settings'))
    if any(key in cfg or (key == 'env' and environment(config)) for key in operation['delete']):
        raise ValueError(translate('Proxmox could not apply the container settings'))


def set_config(vmid, installation_id, expected, values, delete=()):
    raw = (resources.CONFIG_DIR / f'{vmid}.conf').read_bytes()
    if instances.command('pct', 'config', str(vmid)) != expected or instances.identity(expected) != installation_id:
        raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
    payload = dict(values, vmid=vmid, digest=hashlib.sha1(raw).hexdigest())
    if delete: payload['delete'] = ','.join(delete)
    transaction.log('Applying native settings: '+', '.join(sorted(set(values) | set(delete))))
    process = subprocess.run(['perl', '-e', PERL_UPDATE], input=json.dumps(payload, ensure_ascii=False).encode(),
                             capture_output=True, timeout=120)
    # API errors may include secret values. Only keep the exit status.
    if process.returncode:
        raise RuntimeError(translate('Proxmox could not apply the container settings'))


def untouched(before, after, keys):
    keys = set(keys)
    if 'env' in keys: keys.add('lxc.environment.runtime')
    def keep(config):
        return b''.join(line for line in transaction.as_written(config).splitlines(keepends=True)
                        if line.split(b':', 1)[0].decode() not in keys
                        and not re.match(rb'unused[0-9]+:', line))
    return keep(before) == keep(after)


def refuse_high_availability(vmid, operation, running):
    """Proxmox leaves the stop and start of a container that HA manages to
    the HA manager, which acts later: an edit that needs a restart would reach
    the running container."""
    if operation['restart'] and running:
        transaction.refuse_high_availability(vmid)


def restore_settings(root, record, before, now, operation):
    vmid = record['vmid']
    keys = set(operation['values']) | set(operation['delete'])
    if operation['restart']: transaction.stop(vmid)
    original = parse_config(before)
    restore = {k: original[k] for k in keys if k in original and k != 'env'}
    remove = [k for k in keys if k not in original and k != 'env' and k in parse_config(now)]
    if 'env' in keys:
        env = environment(before)
        if env: restore['env'] = encode_environment(env)
        elif environment(now): remove.append('env')
    if restore or remove:
        set_config(vmid, record['installation_id'], now, restore, remove)
    restored_config = instances.command('pct', 'config', str(vmid))
    verify_values(restored_config, {'values': restore, 'delete': remove})
    if not untouched(before, restored_config, keys):
        raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
    restored = copy.deepcopy(record)
    obs = record['observed']
    restored['observed'] = instances.observe(vmid, record['installation_id'],
        obs['archive_path'], obs['resolved_registry_digest'], obs['image'])
    host_mounts.keep_recorded(obs, restored['observed'])
    if restored['observed']['config_sha256'] != sha(restored_config):
        raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
    return restored


def recover(root, journal):
    """Recover through the normal Manage interrupted-operation menu."""
    state = json.loads(journal.read_text())
    record, operation = state['record'], state['operation_plan']
    vmid = record['vmid']
    current = instances.read(root, vmid)
    if (state['kind'] != 'native-modify' or state['phase'] in ('committed', 'rolled-back')
            or current.get('pending_transaction') != str(journal)
            or current.get('transaction_id') != state['id']
            or current['installation_id'] != record['installation_id']):
        raise ValueError(translate('The record does not belong to this operation'))
    before = state['config'].encode()
    now = instances.command('pct', 'config', str(vmid))
    keys = set(operation['values']) | set(operation['delete'])
    if instances.identity(now) != record['installation_id'] or not untouched(before, now, keys):
        raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
    if state.get('after_config'):
        if now not in (before, state['after_config'].encode()):
            raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
    elif now != before:
        # A crash during the PVE API call is recoverable only when the full
        # planned edit is present. Refuse unknown partial/concurrent changes.
        verify_values(now, operation)
    host_mounts.verify_sources(host_mounts.original_sources(state))
    if now != before:
        refuse_high_availability(vmid, operation,
                                 transaction.run('pct', 'status', str(vmid)).strip() == b'status: running')
    tx_record = restore_settings(root, record, before, now, operation) if now != before else copy.deepcopy(record)
    if state['was_running']:
        restored_healthcheck(vmid, record, state.get('probed_healthcheck'))
    instances.write(instances.location(root, vmid), tx_record)
    state['phase'] = 'rolled-back'
    instances.write(journal, state)
    msg_ok(translate('Previous installation restored'))


def restored_healthcheck(vmid, record, check):
    """The settings were restored and verified: a container that does not
    start or an application that does not answer is reported, and the record
    is still restored, since a modification left pending would only block the
    container."""
    if (transaction.run('pct', 'status', str(vmid)).strip() != b'status: running'
            and not transaction.start_restored(vmid)):
        return
    try:
        transaction.healthcheck(vmid, record['template'], check=check)
    except ValueError as error:
        transaction.log(f'restored application not responding: {error}')
        msg_warn(f"{translate('The previous installation was restored as it was, but the application does not respond:')} "
                 f"{error}")


def removed_volumes(candidate, config):
    """The container volumes of the paths the modification removes."""
    wanted = {m['container_path'] for m in candidate['deployment'].get('mounts', [])}
    return [mount['volume'] for target, mount in transaction.mounts(config).items()
            if target not in wanted and not mount['volume'].startswith('/')]


def delete_removed_volumes(root, vmid, volumes):
    """Removing a path leaves its volume as a detached disk, which the next
    update would not carry. The user confirmed its deletion, so it is deleted
    once the modification is saved, and the record observes the result."""
    try:
        for volume in volumes:
            config = parse_config(instances.command('pct', 'config', str(vmid)))
            key = next((k for k, v in config.items() if re.fullmatch(r'unused[0-9]+', k) and v == volume), None)
            if key:
                transaction.run('pct', 'set', str(vmid), '--delete', key)
                msg_ok(f"{translate('Container volume deleted:')} {volume}")
        record = instances.read(root, vmid)
        observed = record['observed']
        record['observed'] = instances.observe(vmid, record['installation_id'], observed['archive_path'],
                                               observed['resolved_registry_digest'], observed['image'])
        instances.write(instances.location(root, vmid), record)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        transaction.log(f'removed volume cleanup: {error}')
        msg_warn(f"{translate('The volume of the removed path is still a detached disk of the container:')} "
                 + ', '.join(volumes))


def apply(root, record, candidate, config, acknowledge_external_data=False):
    operation = plan(record, candidate, config)
    if not operation:
        raise ValueError(translate('The changes need the application installer'))
    for mount in candidate['deployment'].get('mounts', []):
        if mount['type'] == 'host-bind' and mount.get('create_if_missing'):
            host_mounts.refuse_unmounted(mount['source'])
    original_sources, desired_sources = transaction.freeze_host_sources(
        record, candidate, acknowledge_external_data)
    vmid = record['vmid']
    folder = instances.location(root, vmid).parent / 'modifications' / uuid.uuid4().hex
    running = transaction.run('pct', 'status', str(vmid)).strip() == b'status: running'
    refuse_high_availability(vmid, operation, running)
    base = probed = None
    if operation['restart'] and running:
        # Asked before it is stopped: the way it answers now is how it is
        # checked after the restart, and after a rollback.
        base, probed = transaction.learn_before_stop(vmid, record['template'], config)
    journal = {'kind': 'native-modify', 'id': folder.name, 'vmid': vmid, 'operation': 'recreate',
               'record': record, 'config': config.decode(), 'operation_plan': operation,
               'phase': 'prepared', 'was_running': running, 'original_host_sources': original_sources}
    if probed is not None:
        journal['probed_healthcheck'] = probed
    instances.write(folder / 'before.json', journal)
    transaction.open_log(folder)
    transaction._run['journal'] = folder / 'before.json'
    pending = copy.deepcopy(record)
    pending.update(status='updating', transaction_id=folder.name, pending_transaction=str(folder / 'before.json'))
    instances.write(instances.location(root, vmid), pending)
    updated_config = None
    changed = False
    try:
        if operation['restart'] and running:
            transaction.stop(vmid)
        # Do not accept a concurrent edit merely because the service stopped.
        if instances.command('pct', 'config', str(vmid)) != config:
            raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
        host_mounts.verify_sources(desired_sources)
        for mount in candidate['deployment'].get('mounts', []):
            if mount['type'] == 'host-bind' and mount.get('create_if_missing'):
                mount_idmap.create_host_directory(mount, candidate['deployment'], candidate['template'], config)
        host_mounts.verify_sources(original_sources)
        # Capture newly-created directories before installing their mounts.
        pinned = {p: host_mounts.validate_source(p, declared=value.get('declared', False))
                  for p, value in desired_sources.items()}
        for path, previous in desired_sources.items():
            if previous['exists'] and not host_mounts.same_source(previous, pinned[path]):
                raise ValueError(translate('A shared source does not match its recorded identity'))
        host_mounts.verify_sources(pinned)
        msg_info(translate('Applying container settings without rebuilding the container...'))
        if operation['values'] or operation['delete']:
            changed = True  # API updates may partially succeed before an error.
            set_config(vmid, record['installation_id'], config, operation['values'], operation['delete'])
        updated_config = instances.command('pct', 'config', str(vmid))
        verify_values(updated_config, operation)
        keys = set(operation['values']) | set(operation['delete'])
        if not untouched(config, updated_config, keys):
            raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
        transaction.preflight(candidate, candidate, updated_config, in_place=True, baseline=False)
        journal.update(phase='configured', after_config=updated_config.decode())
        instances.write(folder / 'before.json', journal)
        if operation['restart'] and running:
            transaction.run('pct', 'start', str(vmid))
            target = transaction.effective_healthcheck(candidate['template'],
                                                       transaction.config_environment(updated_config))
            transaction.healthcheck(vmid, candidate['template'],
                                    check=transaction.adapted_healthcheck(probed, base, target), modified=True)
        observed = record['observed']
        fresh = instances.observe(vmid, record['installation_id'], observed['archive_path'],
                                  observed['resolved_registry_digest'], observed['image'])
        host_mounts.verify_observation(pinned, fresh)
        if fresh['config_sha256'] != sha(updated_config):
            raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
        result = copy.deepcopy(record)
        result.update(deployment=copy.deepcopy(candidate['deployment']), observed=fresh)
        # The volumes keep their owner until an update gives them the new user.
        transaction.remember_application_ids(record, result)
        instances.write(instances.location(root, vmid), result)
        journal['phase'] = 'committed'
        instances.write(folder / 'before.json', journal)
    except BaseException:
        try:
            now = instances.command('pct', 'config', str(vmid))
            keys = set(operation['values']) | set(operation['delete'])
            if changed:
                if not untouched(config, now, keys) or (updated_config is not None and now != updated_config):
                    raise ValueError('Concurrent edit; rollback refused')
                restored = restore_settings(root, record, config, now, operation)
            else:
                restored = copy.deepcopy(record)
            if operation['restart'] and running:
                restored_healthcheck(vmid, record, probed)
            instances.write(instances.location(root, vmid), restored)
            journal['phase'] = 'rolled-back'
            instances.write(folder / 'before.json', journal)
        except Exception as error:
            transaction.log('native rollback failed: '+type(error).__name__)
            msg_warn(translate('The settings could not be fully rolled back. Review the container and its saved modification before continuing.'))
        raise
    removed = removed_volumes(candidate, config)
    if removed:
        delete_removed_volumes(root, vmid, removed)
    try:
        import oci_carried_record
        oci_carried_record.carry(root, vmid, mount_stopped=False)
    except (OSError, ValueError, RuntimeError):
        transaction.log('carried record will be refreshed on the next management entry')
    msg_ok(translate('Changes applied. Data kept.'))
    return folder
