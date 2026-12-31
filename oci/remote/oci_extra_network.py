#!/usr/bin/env python3
"""The second network device (net1) of a standalone OCI application.

An application container has no network setup of its own: Proxmox gives a
device its address only when the device is host-managed. Modify adds,
changes or removes net1 in place, always host-managed, and can create a
private bridge for applications that talk to each other. A bridge created
here is released once no guest uses it. Update, Modify and Recreate keep
net1 as Proxmox has it."""
from __future__ import annotations

import argparse
import contextlib
import copy
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

import oci_instances as instances
from oci_installation_state import parse_config, sha
from allocate_private_network import existing_bridges, existing_networks, free_network
from oci_ui import translate, msg_error, msg_info, msg_ok, msg_warn

KEY = 'net1'
PRIVATE = ipaddress.ip_network('10.77.0.0/16')
# The private bridges created here, with their subnet, in the registry folder.
REGISTRY = '.private-networks.json'
SYS_NET = Path('/sys/class/net')
GUESTS = Path('/etc/pve/nodes')
ALLOCATION_LOCK = Path('/run/lock/proxmenux-private-network.lock')
MANAGED_FIELDS = ('bridge', 'ip', 'gw', 'tag', 'firewall', 'host-managed')


def fields(value):
    return dict(part.split('=', 1) for part in (value or '').split(',') if '=' in part)


def joined(values):
    return ','.join(f'{key}={value}' for key, value in values.items())


def _settings(config):
    """The settings of a configuration, without its pending section."""
    text = config.decode(errors='ignore') if isinstance(config, bytes) else config
    return parse_config(text.split('\n[', 1)[0].encode())


def eligible(record):
    """Only a standalone application: the members of a stack and of the Arr
    suite get their second device from their installer."""
    deployment = record.get('deployment') or {}
    return not (any(record.get(key) for key in ('stack', 'stack_member', 'native_stack_intent'))
                or deployment.get('stack_managed') is not None or deployment.get('host_monitor'))


def current(config):
    """The fields of net1, or None when the container has none."""
    value = _settings(config).get(KEY)
    return fields(value) if value is not None else None


def unmanaged(config):
    """Whether net1 exists without host-managed=1: Proxmox does not give it
    its address, and nothing inside an application container does."""
    net = current(config)
    return net is not None and net.get('host-managed') != '1'


def main_gateways(config):
    """The gateway keys (gw, gw6) of net0: the default routes are its own."""
    net0 = fields(_settings(config).get('net0'))
    return {key for key in ('gw', 'gw6') if net0.get(key)}


def dropped_gateways(config):
    """The gateways of net1 that Modify leaves out: Proxmox adds the gateway
    of a host-managed device as a default route, and a second one stops the
    container from starting."""
    net = current(config) or {}
    return sorted(key for key in main_gateways(config) if net.get(key))


def bridge_exists(bridge):
    """A Linux bridge, or an Open vSwitch bridge, of this node."""
    if (SYS_NET / bridge / 'bridge').is_dir():
        return True
    if not (SYS_NET / bridge).exists():
        return False
    try:
        return subprocess.run(['ovs-vsctl', 'br-exists', bridge], capture_output=True,
                              timeout=10, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def vlan_capable(bridge):
    """Proxmox tags a device on a VLAN-aware bridge or through a VLAN of a
    port of the bridge: one with neither, such as a private network of
    applications, cannot carry a tag. An Open vSwitch bridge tags the port."""
    import oci_remove
    link = SYS_NET / bridge
    if not (link / 'bridge').is_dir():
        return True
    with contextlib.suppress(OSError):
        if (link / 'bridge' / 'vlan_filtering').read_text().strip() == '1':
            return True
    try:
        return any(not oci_remove.GUEST_LINK.fullmatch(port.name) for port in (link / 'brif').iterdir())
    except OSError:
        return True


def registry(root):
    try:
        value = json.loads((Path(root) / REGISTRY).read_text())
    except (OSError, ValueError):
        return {}
    bridges = value.get('bridges') if isinstance(value, dict) else None
    if not isinstance(bridges, dict):
        return {}
    return {name: subnet for name, subnet in bridges.items()
            if isinstance(name, str) and re.fullmatch(r'vmbr[0-9]+', name) and isinstance(subnet, str)}


def _save_registry(root, bridges):
    path = Path(root) / REGISTRY
    if bridges:
        instances.write(path, {'schema_version': 1, 'bridges': dict(sorted(bridges.items()))})
    else:
        path.unlink(missing_ok=True)


def host_networks(bridge):
    """The IPv4 addresses the host has on a bridge."""
    try:
        shown = subprocess.run(['ip', '-j', '-4', 'address', 'show', 'dev', bridge],
                               capture_output=True, text=True, timeout=10, check=False)
        items = json.loads(shown.stdout or '[]') if shown.returncode == 0 else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    found = []
    for item in items if isinstance(items, list) else []:
        for address in item.get('addr_info') or []:
            if address.get('family') == 'inet':
                try:
                    found.append(ipaddress.ip_interface(f"{address['local']}/{address['prefixlen']}"))
                except (KeyError, ValueError):
                    continue
    return found


def main_networks(config):
    """The IPv4 network of net0: its fixed address or, on DHCP without a
    VLAN, the network the host has on its bridge. Empty when unknown."""
    net0 = fields(_settings(config).get('net0'))
    try:
        interface = ipaddress.ip_interface(net0.get('ip', ''))
        if interface.version == 4:
            return [interface.network]
    except ValueError:
        pass
    if net0.get('ip') == 'dhcp' and net0.get('bridge') and not net0.get('tag'):
        return [interface.network for interface in host_networks(net0['bridge'])]
    return []


def _guest_sections(path):
    try:
        text = path.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return {}
    return parse_config(text.split('\n[', 1)[0].encode())


def used_addresses(bridge, tag, vmid):
    """The IPv4 addresses guests of the cluster and the host have on the
    bridge and VLAN, other than net1 of this container: {address: who}."""
    used = {}
    tag = str(tag) if tag else None
    for path in GUESTS.glob('*/lxc/*.conf'):
        for key, value in _guest_sections(path).items():
            if not re.fullmatch(r'net[0-9]+', key) or (path.stem == str(vmid) and key == KEY):
                continue
            net = fields(value)
            if net.get('bridge') != bridge or net.get('tag') != tag:
                continue
            with contextlib.suppress(ValueError):
                used[ipaddress.ip_interface(net.get('ip', '')).ip] = f'CT {path.stem}'
    for path in GUESTS.glob('*/qemu-server/*.conf'):
        settings = _guest_sections(path)
        for key, value in settings.items():
            index = re.fullmatch(r'net([0-9]+)', key)
            net = fields(value)
            if not index or net.get('bridge') != bridge or net.get('tag') != tag:
                continue
            with contextlib.suppress(ValueError):
                address = fields(settings.get(f'ipconfig{index.group(1)}')).get('ip', '')
                used[ipaddress.ip_interface(address).ip] = f'VM {path.stem}'
    if tag is None:
        for interface in host_networks(bridge):
            used[interface.ip] = translate('this host')
    return used


def usable(interface):
    network = interface.network
    return (interface.version == 4 and not interface.ip.is_multicast and not interface.ip.is_unspecified
            and not interface.ip.is_loopback
            and (network.prefixlen >= 31 or interface.ip not in (network.network_address, network.broadcast_address)))


def propose_private(root):
    """The private bridge and /24 a new private network would take."""
    return free_network(existing_bridges() | set(registry(root)), existing_networks())


def suggested_address(bridge, subnet, tag, vmid):
    """A free address of a private network for this container: the host
    keeps the first one."""
    network = ipaddress.ip_network(subnet)
    taken = used_addresses(bridge, tag, vmid)
    for host in list(network.hosts())[1:]:
        if host not in taken:
            return f'{host}/{network.prefixlen}'
    return ''


def check_address(vmid, config, bridge, tag, address, subnet=None):
    """A fixed address for net1, as an interface. `subnet` is the one of a
    private network being created, which the address must be in."""
    try:
        interface = ipaddress.ip_interface(address) if '/' in str(address) else None
    except ValueError:
        interface = None
    if interface is None or interface.version != 4 or not usable(interface):
        raise ValueError(translate('Invalid IPv4 address'))
    if subnet is not None:
        network = ipaddress.ip_network(subnet)
        if interface.network != network or interface.ip == network.network_address + 1:
            raise ValueError(f"{translate('The address must be in the new private network, other than its first address:')} {network}")
    if any(interface.network.overlaps(network) for network in main_networks(config)):
        raise ValueError(translate('The address is in the network of the main network device (net0); choose another network'))
    owner = used_addresses(bridge, tag, vmid).get(interface.ip)
    if owner:
        raise ValueError(f"{translate('The address is already used on this bridge:')} {interface.ip} ({owner})")
    return interface


def _name(settings):
    """The interface name a new net1 takes inside the container."""
    taken = {fields(value).get('name') for key, value in settings.items() if re.fullmatch(r'net[0-9]+', key)}
    return next(f'eth{n}' for n in range(1, 64) if f'eth{n}' not in taken)


def desired(root, vmid, config, request):
    """The net1 line the request asks for (None to remove it) and the private
    network to create for it, as (bridge, subnet) or None."""
    settings = _settings(config)
    existing = settings.get(KEY)
    action = request.get('action')
    if action in ('remove', 'host-managed') and existing is None:
        raise ValueError(translate('The container has no second network device'))
    if action == 'remove':
        return None, None
    if action == 'host-managed':
        dropped = dropped_gateways(config)
        return joined({**{key: value for key, value in fields(existing).items() if key not in dropped},
                       'host-managed': '1'}), None
    if action != 'set':
        raise ValueError(translate('Unsupported network settings'))
    bridge = request.get('bridge')
    if not isinstance(bridge, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,15}', bridge):
        raise ValueError(translate('Invalid bridge'))
    created = None
    tag = request.get('vlan_tag')
    if tag is not None and (isinstance(tag, bool) or not isinstance(tag, int) or not 1 <= tag <= 4094):
        raise ValueError(translate('The VLAN tag must be a number from 1 to 4094'))
    if request.get('create'):
        try:
            subnet = ipaddress.ip_network(str(request.get('subnet')))
        except ValueError:
            subnet = None
        if (subnet is None or subnet.prefixlen != 24 or not subnet.subnet_of(PRIVATE)
                or not re.fullmatch(r'vmbr[0-9]+', bridge) or tag):
            raise ValueError(translate('Unsupported network settings'))
        if bridge in existing_bridges() | set(registry(root)) or any(subnet.overlaps(n) for n in existing_networks()):
            raise ValueError(translate('The proposed private network is no longer free; open Modify again'))
        created = (bridge, subnet)
    elif not bridge_exists(bridge):
        raise ValueError(translate('The selected bridge does not exist'))
    elif tag and (bridge in registry(root) or not vlan_capable(bridge)):
        raise ValueError(translate('This bridge has no physical port and is not VLAN-aware, so it cannot carry a VLAN tag'))
    address = request.get('ipv4')
    gateway = request.get('gateway') or None
    if gateway is not None and not isinstance(gateway, str):
        raise ValueError(translate('Invalid IPv4 gateway'))
    if gateway is not None and 'gw' in main_gateways(config):
        raise ValueError(translate('The main network device (net0) already has the IPv4 gateway, and a second '
                                   'default route stops the container from starting; leave this gateway empty'))
    if address == 'dhcp':
        if created or gateway:
            raise ValueError(translate('Unsupported network settings'))
    else:
        interface = check_address(vmid, config, bridge, tag, address, created[1] if created else None)
        address = str(interface)
        if gateway is not None:
            try:
                router = ipaddress.ip_address(gateway)
            except ValueError:
                router = None
            if router is None or router == interface.ip or router not in interface.network:
                raise ValueError(translate('The gateway must be another usable address in the same subnet.'))
    firewall = request.get('firewall', True)
    if not isinstance(firewall, bool):
        raise ValueError(translate('Unsupported network settings'))
    # What Proxmox or the user set besides (its MAC address, name, MTU, rate) stays.
    values = {key: value for key, value in fields(existing).items()
              if key not in MANAGED_FIELDS and key not in main_gateways(config)}
    values.setdefault('name', _name(settings))
    values['bridge'] = bridge
    values['firewall'] = '1' if firewall else '0'
    if gateway:
        values['gw'] = gateway
    values['host-managed'] = '1'
    values['ip'] = address
    if tag:
        values['tag'] = str(tag)
    values.setdefault('type', 'veth')
    return joined(values), created


@contextlib.contextmanager
def allocation_lock(timeout=None):
    """The lock the stack installers take, before the registry, while they
    choose and create a private network."""
    ALLOCATION_LOCK.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + (instances.OPERATION_WAIT if timeout is None else timeout)
    with open(ALLOCATION_LOCK, 'w') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)
        yield


def create_bridge(root, bridge, subnet):
    """Create a private bridge, listed first so that a failure halfway never
    leaves one nobody releases."""
    import oci_instance_transaction as transaction
    saved = registry(root)
    saved[bridge] = str(subnet)
    _save_registry(root, saved)
    host = f'{subnet.network_address + 1}/{subnet.prefixlen}'
    try:
        transaction.run('pvesh', 'create', f'/nodes/{instances.local_node()}/network', '--iface', bridge,
                        '--type', 'bridge', '--autostart', '1', '--cidr', host)
        transaction.run('ip', 'link', 'add', 'name', bridge, 'type', 'bridge')
        transaction.run('ip', 'address', 'add', host, 'dev', bridge)
        transaction.run('ip', 'link', 'set', bridge, 'up')
    except BaseException:
        release_unused(root, quiet=True)
        raise
    msg_ok(f"{translate('Private network:')} {bridge} ({subnet})")


def bridges_of(config):
    """The bridges the network devices of a configuration are on."""
    if not config:
        return set()
    return {fields(value).get('bridge') for key, value in _settings(config).items()
            if re.fullmatch(r'net[0-9]+', key)} - {None}


def _defined(bridge):
    """Whether the network configuration of the node, with its pending
    changes, still has the bridge; None when it cannot be read."""
    try:
        shown = subprocess.run(['pvesh', 'get', f'/nodes/{instances.local_node()}/network', '--output-format', 'json'],
                               capture_output=True, text=True, timeout=60, check=False)
        rows = json.loads(shown.stdout or '[]') if shown.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if not isinstance(rows, list):
        return None
    return any(isinstance(row, dict) and row.get('iface') == bridge for row in rows)


def release_unused(root, removed=(), quiet=False, own=None):
    """Release each private bridge created here that no guest uses any longer.
    One given a port or another address in Proxmox is the user's now and is
    only forgotten. False when one could not be released: it stays listed
    and the next removal or menu visit tries again. `own` limits what is
    reported, and the result, to those bridges; the rest go quietly."""
    import oci_remove
    saved = registry(root)
    if not saved:
        return True
    kept, completed = {}, True
    for bridge, subnet in saved.items():
        link = SYS_NET / bridge
        counted = own is None or bridge in own
        try:
            if oci_remove.bridge_in_use(bridge, set(removed)) or (link.exists() and any((link / 'brif').iterdir())):
                kept[bridge] = subnet
                continue
            if oci_remove.foreign_bridge(bridge, subnet):
                continue
        except (OSError, ValueError, subprocess.SubprocessError):
            kept[bridge] = subnet
            completed = completed and not counted
            continue
        released = oci_remove.release_bridge(bridge)
        # A link already gone from an earlier attempt still needs its definition removed.
        if link.exists() or not (released or _defined(bridge) is False):
            kept[bridge] = subnet
            completed = completed and not counted
            if counted and not quiet:
                msg_warn(f"{translate('Could not complete private network release:')} {bridge}")
        elif counted and not quiet:
            msg_ok(f"{translate('Private network of the application released:')} {bridge}")
    if kept != saved:
        _save_registry(root, kept)
    return completed


def _write(vmid, installation_id, config, value):
    """Set or delete net1 through the Proxmox API, only on the configuration
    that was read, and check what Proxmox wrote."""
    import oci_native_modify as native
    values, delete = ({KEY: value}, []) if value is not None else ({}, [KEY])
    native.set_config(vmid, installation_id, config, values, delete)
    updated = instances.command('pct', 'config', str(vmid))
    native.verify_values(updated, {'values': values, 'delete': delete})
    if not native.untouched(config, updated, [KEY]):
        raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
    return updated


def apply(root, vmid, request, restart=False):
    """Apply the request to net1 of the container and save what Proxmox has
    in its record. A running container is restarted only when asked; the
    previous net1 comes back when it does not start or answer with the new one."""
    import oci_instance_transaction as transaction
    import oci_operation_notice
    # A new private network is chosen under the lock of the stack installers,
    # taken before the registry as they do.
    allocating = allocation_lock() if request.get('create') else contextlib.nullcontext()
    with allocating, instances.locked(root, timeout=instances.OPERATION_WAIT):
        record = instances.read(root, vmid)
        if record['status'] != 'installed' or record.get('pending_transaction') or record.get('pending_stack_transaction'):
            raise ValueError(translate('The instance is not ready to be updated'))
        if not eligible(record):
            raise ValueError(translate('Only a standalone application has a second network device managed here'))
        instances.await_watchdog_start([vmid])
        config = instances.command('pct', 'config', str(vmid))
        if instances.identity(config) != record['installation_id']:
            raise ValueError(translate('The container identity does not match'))
        if request.get('base_config_sha256') not in (None, sha(config)):
            raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
        previous = _settings(config).get(KEY)
        running = transaction.run('pct', 'status', str(vmid)).strip() == b'status: running'
        restart = bool(restart and running)
        value, created = desired(root, vmid, config, request)
        if value == previous:
            msg_ok(translate('Nothing was changed.'))
            return False
        if restart:
            transaction.refuse_high_availability(vmid)
        from oci_update_current import application_name
        with oci_operation_notice.operation([vmid], 'modify', application_name(record, vmid)):
            if created:
                create_bridge(root, *created)
            _apply(root, record, config, previous, value, restart)
    return True


def _apply(root, record, config, previous, value, restart):
    """Journaled as the other in-place changes of Modify: an operation cut
    short leaves the record pending, and Recover puts net1 back."""
    import oci_instance_transaction as transaction
    vmid, installation_id = record['vmid'], record['installation_id']
    location = instances.location(root, vmid)
    probed = None
    try:
        if restart:
            # Asked before it stops: how it answers now is how it is checked.
            _, probed = transaction.learn_before_stop(vmid, record['template'], config)
        folder = location.parent / 'modifications' / uuid.uuid4().hex
        operation = {'values': {KEY: value} if value is not None else {}, 'delete': [] if value is not None else [KEY],
                     'restart': restart, 'changed': ['network']}
        journal = {'kind': 'native-modify', 'id': folder.name, 'vmid': vmid, 'operation': 'recreate',
                   'record': record, 'config': config.decode(), 'operation_plan': operation, 'phase': 'prepared',
                   'was_running': restart, 'original_host_sources': {}}
        if probed is not None:
            journal['probed_healthcheck'] = probed
        instances.write(folder / 'before.json', journal)
        transaction.open_log(folder)
        transaction._run['journal'] = folder / 'before.json'
        pending = copy.deepcopy(record)
        pending.update(status='updating', transaction_id=folder.name, pending_transaction=str(folder / 'before.json'))
        instances.write(location, pending)
    except BaseException:
        with contextlib.suppress(Exception):
            release_unused(root, quiet=True)
        raise
    msg_info(translate('Applying the second network device...'))
    written, updated, started = False, None, False
    try:
        if restart:
            transaction.stop(vmid)
            if instances.command('pct', 'config', str(vmid)) != config:
                raise ValueError(translate('The instance changed while it was being edited; open Modify again'))
        written = True  # Proxmox may write net1 before an error.
        updated = _write(vmid, installation_id, config, value)
        journal.update(phase='configured', after_config=updated.decode())
        instances.write(folder / 'before.json', journal)
        if restart:
            started = True
            transaction.run('pct', 'start', str(vmid))
            transaction.healthcheck(vmid, record['template'], check=probed, modified=True)
        instances.write(location, _observed(record))
        journal['phase'] = 'committed'
        instances.write(folder / 'before.json', journal)
    except BaseException as error:
        transaction.log(f'second network device: {error}')
        if started:
            msg_warn(translate('The application did not start or answer with the new network device; the previous one is put back.'))
        _roll_back(root, record, config, previous, written, updated, restart, probed, folder, journal)
        raise
    _carry(root, vmid)
    release_unused(root)
    if value is None:
        msg_ok(translate('Second network device removed'))
    else:
        msg_ok(f"{translate('Second network device saved:')} {value}")
    if not restart and transaction.run('pct', 'status', str(vmid)).strip() == b'status: running':
        msg_info(translate('The container keeps running; the change takes full effect when it restarts.'))


def _roll_back(root, record, config, previous, written, updated, restart, probed, folder, journal):
    """Put the previous net1 back, only when nothing else of the container
    changed meanwhile, and start the container again. When it cannot, the
    record stays pending for Recover."""
    import oci_instance_transaction as transaction
    import oci_native_modify as native
    vmid = record['vmid']
    try:
        now = instances.command('pct', 'config', str(vmid))
        if written and now != config:
            if not native.untouched(config, now, [KEY]) or (updated is not None and now != updated):
                raise ValueError('concurrent edit; rollback refused')
            if restart:
                transaction.stop(vmid)
            _write(vmid, record['installation_id'], now, previous)
        if restart:
            native.restored_healthcheck(vmid, record, probed)
        instances.write(instances.location(root, vmid), _observed(record))
        journal['phase'] = 'rolled-back'
        instances.write(folder / 'before.json', journal)
    except Exception as failure:
        transaction.log(f'second network device not restored: {failure}')
        msg_warn(translate('The previous network device could not be restored. Review net1 of the container in Proxmox.'))
    with contextlib.suppress(Exception):
        release_unused(root, quiet=True)


def _observed(record):
    """The record with the configuration Proxmox has now: an update keeps
    net1 exactly as it is. One left unobserved is taken from Proxmox by the
    next operation, which keeps net1 as it is too."""
    import oci_instance_transaction as transaction
    result = copy.deepcopy(record)
    observed = record['observed']
    try:
        result['observed'] = instances.observe(record['vmid'], record['installation_id'], observed['archive_path'],
                                               observed['resolved_registry_digest'], observed['image'])
        transaction.host_mounts.keep_recorded(observed, result['observed'])
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        transaction.log(f'record not refreshed: {error}')
    return result


def _carry(root, vmid):
    try:
        import oci_carried_record
        oci_carried_record.carry(root, vmid, mount_stopped=False)
    except (ImportError, OSError, ValueError, RuntimeError):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['apply'])
    parser.add_argument('vmid', type=int)
    parser.add_argument('--request', type=Path, required=True)
    parser.add_argument('--restart', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error(translate('Root privileges are required'))
    import oci_instance_transaction as transaction
    try:
        request = json.loads(args.request.read_text())
        if not isinstance(request, dict):
            raise ValueError(translate('Unsupported network settings'))
        apply(instances.ROOT, args.vmid, request, args.restart)
        return 0
    except BlockingIOError as error:
        msg_error(instances.busy_reason(
            error, translate('Another OCI operation is using the registry. This operation was not started.')))
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        transaction.report_error(error, f'network-{args.vmid}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
