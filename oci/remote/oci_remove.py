#!/usr/bin/env python3
"""Removes an OCI installation: its containers with the volumes they own, the
private network of a multi-container application or the one created from
Modify once no guest uses it, its saved record and what
it left on the host for those containers. Host directories are left exactly
as they are."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys

from allocate_private_network import private_networks
import oci_image_cache as image_cache
import oci_work_backup as work_backup
import oci_instances as instances
import oci_mount_lock
import oci_operation_notice
import oci_compose_jobs as compose_jobs
import oci_stack_public_routes as public_routes
from oci_installation_state import parse_config
import oci_console
import oci_extra_network as extra_network
import oci_runtime_settings as runtime_settings
import oci_usb_passthrough as usb_passthrough
from oci_ui import translate, msg_info, msg_ok, msg_warn, msg_error

# The private networks ProxMenux creates for multi-container applications.
PRIVATE_STACK_NETWORK = ipaddress.ip_network('10.77.0.0/16')
CLUSTER_NODES = Path('/etc/pve/nodes')
SNIPPETS = Path('/var/lib/vz/snippets')
# The App tab of ProxMenux Monitor keeps one file per VMID.
MONITOR_APPS = Path('/etc/proxmenux/apps')
CLUSTER_RECORDS = Path('/etc/pve/priv/proxmenux/oci')
APP_COPY_KIND = 'proxmenux.app-watch'
APP_COPY_LIMIT = 1024 * 1024
HOST_MONITOR_INCLUDES = (Path('/etc/pve/proxmenux/host-monitor'), Path('/etc/pve/lxc/proxmenux-host-monitor'))
STACK_HOOK = 'proxmenux-stack-dependencies.sh'
# Where the start contract of a multi-container application lives.
STACK_CONTRACTS = Path('/etc/pve/priv')
SYS_NET = Path('/sys/class/net')


def run(*args):
    subprocess.run(args, check=True, capture_output=True)


def guest_config(vmid):
    try:
        return instances.command('pct', 'config', str(vmid))
    except (subprocess.CalledProcessError, RuntimeError, OSError):
        return None


def leftover_member(record):
    """Whether the record is a member of a stack whose main container is not
    the one it names any more: it is removed as an application of its own."""
    return bool(record.get('stack_member')) and not record.get('stack')


def members_of(root, vmid):
    """Every container of the installation: one, or the whole stack when the
    selected container belongs to one. The main container is removed last.
    A member whose main container is gone or now another installation is
    removed on its own."""
    record = instances.read(root, vmid)
    primary = instances.stack_primary(root, record)
    if primary is None:
        return vmid, record, [vmid]
    primary_id = primary['vmid']
    members = []
    for member in (primary.get('stack') or {}).get('members') or []:
        try:
            members.append(int(member['vmid']))
        except (KeyError, TypeError, ValueError):
            continue
    if primary_id not in members:
        members.append(primary_id)
    if vmid not in members:
        members.append(vmid)
    ordered = [member for member in members if member != primary_id] + [primary_id]
    return primary_id, primary, ordered


def member_record(root, member, primary_id, primary):
    """The record of a container of the installation, or None when it is
    missing, retired, unreadable or another installation's now."""
    if member == primary_id:
        return primary
    try:
        record = instances.read(root, member)
    except (OSError, ValueError, KeyError):
        return None
    belongs = record.get('stack_member') or {}
    if belongs.get('stack_id') != primary.get('installation_id') or belongs.get('primary_vmid') != primary_id:
        return None
    return record


def host_directories_of(records):
    """The host directories the containers were using, which are kept."""
    paths = []
    for record in records:
        for mount in record.get('deployment', {}).get('mounts', []):
            if mount.get('type') == 'host-bind' and mount.get('source') not in paths:
                paths.append(mount['source'])
    return paths


def granted_directories_of(records):
    """The host directories the installation was given access to with an ACL."""
    paths = []
    for record in records:
        for mount in record.get('deployment', {}).get('mounts', []):
            if mount.get('grant_access') is True and mount.get('source') not in paths:
                paths.append(mount['source'])
    return paths


def private_network(primary, config=None):
    """The private network the installation created, as (bridge, subnet), or
    None: the one allocated for its stack, or the one an application of the
    Arr suite or a member left without its stack is attached to. An ordinary
    application never created one, whatever its address."""
    if instances.unpublished_member(primary):
        # A plan alone is not evidence. The orphan sweep has no live member.
        if not config:
            return None
        live = _private_interface(config.decode())
        if not live:
            return None
        bridge, address = live
        network = bridge, str(address.network)
        deployment = primary.get('deployment') or {}
        if primary.get('observed') or deployment.get('native_config'):
            return network if _private_leg(primary) == network else None
        # The installer saved the allocated bridge and member address before
        # creating the CT. A failed first start can precede its first observation.
        plan = deployment.get('network')
        if (isinstance(plan, dict) and plan.get('bridge') == bridge and plan.get('ipv4') == str(address)
                and (bridge, address.network) in private_networks()):
            return network
        return None
    network = ((primary.get('stack') or {}).get('deployment') or {}).get('network') or {}
    bridge = network.get('private_bridge')
    subnet = network.get('private_subnet')
    if not bridge:
        # An application of the Arr suite has no stack record: each one is
        # independent, and its own leg is on the network the suite shares.
        deployment = primary.get('deployment') or {}
        if not (leftover_member(primary) or deployment.get('stack_managed') is False):
            return None
        own = deployment.get('network') or {}
        bridge = own.get('bridge')
        try:
            subnet = str(ipaddress.ip_interface(own.get('ipv4')).network)
        except (TypeError, ValueError):
            subnet = None
        if not (bridge and subnet) and leftover_member(primary):
            # A member of a dedicated stack names its legs only in its configuration.
            bridge, subnet = _private_leg(primary) or (None, None)
        if subnet is None:
            return None
    if not isinstance(bridge, str) or not re.fullmatch(r'vmbr[0-9]+', bridge):
        return None
    try:
        if not ipaddress.ip_network(subnet).subnet_of(PRIVATE_STACK_NETWORK):
            return None
    except (TypeError, ValueError):
        return None
    return bridge, str(ipaddress.ip_network(subnet))


def _private_interface(text):
    """The single private interface in the active configuration, if unambiguous."""
    found = None
    for line in text.splitlines():
        if line.startswith('['):
            break
        key, separator, value = line.partition(': ')
        if not (separator and re.fullmatch(r'net[0-9]+', key)):
            continue
        options = dict(item.split('=', 1) for item in value.split(',') if '=' in item)
        try:
            address = ipaddress.ip_interface(options.get('ip', ''))
        except ValueError:
            continue
        if address.version == 4 and re.fullmatch(r'vmbr[0-9]+', options.get('bridge', '')) \
                and address.network.subnet_of(PRIVATE_STACK_NETWORK):
            if found:
                return None
            found = options['bridge'], address
    return found


def _private_leg(record):
    """The (bridge, subnet) the record observed, never inferred from a plan."""
    text = (record.get('observed') or {}).get('config') or (record.get('deployment') or {}).get('native_config')
    leg = _private_interface(text) if isinstance(text, str) else None
    return (leg[0], str(leg[1].network)) if leg else None


GUEST_LINK = re.compile(r'(?:veth|tap|fwpr|fwln)[0-9].*')


def foreign_bridge(bridge, subnet):
    """Whether the bridge is more than the private network ProxMenux created:
    it has a physical port, carries the default route or an address outside
    the subnet it was given. Such a bridge is never released. Raises OSError
    or subprocess.SubprocessError when it cannot be read."""
    network = ipaddress.ip_network(subnet)
    result = subprocess.run(['pvesh', 'get', f'/nodes/{this_node()}/network/{bridge}', '--output-format', 'json'],
                            check=False, capture_output=True, text=True)
    # A bridge that is not in the configuration of the node is judged by what runs.
    config = json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else {}
    if not isinstance(config, dict):
        raise OSError('unreadable bridge configuration')
    if [port for port in str(config.get('bridge_ports') or '').split() if port != 'none']:
        return True
    if config.get('cidr6') or config.get('address6'):
        return True
    addresses = [config['cidr']] if config.get('cidr') else []
    link = SYS_NET / bridge
    if link.exists():
        if any(not GUEST_LINK.fullmatch(port.name) for port in (link / 'brif').iterdir()):
            return True
        shown = subprocess.run(['ip', '-j', 'address', 'show', 'dev', bridge],
                               check=True, capture_output=True, text=True)
        for item in json.loads(shown.stdout or '[]'):
            for address in item.get('addr_info') or []:
                if address.get('family') == 'inet6' and address.get('scope') != 'link':
                    return True
                if address.get('family') == 'inet':
                    addresses.append(f"{address['local']}/{address['prefixlen']}")
    try:
        if any(ipaddress.ip_interface(address).ip not in network for address in addresses):
            return True
    except ValueError:
        return True
    routes = subprocess.run(['ip', '-4', 'route', 'show', 'default'], check=True, capture_output=True, text=True)
    return bool(re.search(rf'(?:^|\s)dev {re.escape(bridge)}(?:\s|$)', routes.stdout, re.MULTILINE))


def guest_node(vmid):
    """The cluster node that holds the container's configuration, if any.
    `pct config` sees only the local node; a migrated container is elsewhere."""
    for path in CLUSTER_NODES.glob(f'*/lxc/{int(vmid)}.conf'):
        return path.parent.parent.name
    return None


def _unlink(path):
    try:
        if path.is_file() and not path.is_symlink():
            path.unlink()
    except OSError:
        pass


def app_copies():
    """Where the Monitor keeps, for every node of the cluster, a copy of each
    App tab registration: beside the copies of the OCI records."""
    return CLUSTER_RECORDS.with_name('apps')


def _watch_id(path):
    """The identity of an App tab registration, or None."""
    try:
        if path.is_symlink() or path.stat().st_size > APP_COPY_LIMIT:
            return None
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    watch_id = value.get('watch_id') if isinstance(value, dict) else None
    return watch_id if isinstance(watch_id, str) and watch_id else None


def _app_copy(vmid):
    """The copy of the App tab registration of a VMID the cluster keeps, or None."""
    path = app_copies() / f'{int(vmid)}.json'
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > APP_COPY_LIMIT:
            return None
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if (not isinstance(value, dict) or value.get('kind') != APP_COPY_KIND or not isinstance(value.get('apps'), list)
            or not isinstance(value.get('watch_id'), str) or not value['watch_id']):
        return None
    return value


def _oci_app_copy(vmid):
    """The copy of an App tab registration that holds only OCI applications,
    with no registration on this node it could still be the copy of."""
    copy = _app_copy(vmid)
    if copy is None or (MONITOR_APPS / f'{int(vmid)}.json').exists():
        return None
    apps = copy['apps']
    return copy if apps and all(isinstance(app, dict) and app.get('installed_via') == 'oci_image'
                                for app in apps) else None


def _release_app_copy(vmid, watch_id):
    """The copy of the registration just removed: the one with its identity
    or, with the registration already gone, one of OCI applications only."""
    copy = _app_copy(vmid)
    if copy is not None and (copy['watch_id'] == watch_id or (watch_id is None and _oci_app_copy(vmid))):
        _unlink(app_copies() / f'{int(vmid)}.json')


def remove_host_state(vmid, shared=True, apps=True):
    """What the installation kept on the host for a container that is gone:
    its sysctl include, its seccomp profile, the Rclone mount hookscript and
    the views it published, and its registration in the App tab of ProxMenux
    Monitor with its copy in the cluster. Without `shared`, the files every
    node of the cluster reads are left alone; without `apps`, the App tab
    registration is."""
    for include in (runtime_settings.legacy_include_path(vmid), runtime_settings.seccomp_path(vmid),
                    *((runtime_settings.include_path(vmid), runtime_settings.cluster_seccomp_path(vmid))
                      if shared else ())):
        _unlink(include)
    usb_passthrough.remove(vmid)
    hook = SNIPPETS / f'proxmenux-rclone-{int(vmid)}-fuse-hook.sh'
    if hook.is_file() and not hook.is_symlink():
        unit = f'proxmenux-rclone-publish-{int(vmid)}.service'
        for action in ('stop', 'reset-failed'):
            subprocess.run(['systemctl', action, unit], check=False, capture_output=True)
        views = re.findall(r'^published(?:_ro)?=(/\S+)$', hook.read_text(errors='ignore'), re.MULTILINE)
        for view in views:
            # Only an empty directory that is no longer a mount point.
            if os.path.isdir(view) and not os.path.ismount(view):
                try:
                    os.rmdir(view)
                except OSError:
                    pass
        _unlink(hook)
    if shared:
        _unlink(CLUSTER_RECORDS / f'{int(vmid)}.json')
    if not apps:
        return
    registration = MONITOR_APPS / f'{int(vmid)}.json'
    watch_id = _watch_id(registration)
    _unlink(registration)
    if shared:
        _release_app_copy(vmid, watch_id)
    dismissed = MONITOR_APPS / '.oci-dismissed.json'
    try:
        entries = json.loads(dismissed.read_text())
    except (OSError, ValueError):
        return
    if isinstance(entries, dict) and entries.pop(str(int(vmid)), None) is not None:
        temporary = dismissed.with_name(dismissed.name + '.tmp')
        temporary.write_text(json.dumps(entries, indent=2))
        os.replace(temporary, dismissed)


def _guest_configs():
    texts = []
    for pattern in ('*/lxc/*.conf', '*/qemu-server/*.conf'):
        for path in CLUSTER_NODES.glob(pattern):
            texts.append(path.read_text(encoding='utf-8', errors='ignore'))
    return '\n'.join(texts)


def release_shared_host_files(hookscripts):
    """Files several installations share, once no guest of the cluster uses
    them: the host-monitor include and the stack dependency hookscript."""
    remaining = _guest_configs()
    for include in HOST_MONITOR_INCLUDES:
        if include.is_file() and f'lxc.include: {include}' not in remaining:
            _unlink(include)
    for volume in set(hookscripts):
        if STACK_HOOK not in volume or f'hookscript: {volume}' in remaining:
            continue
        try:
            path = Path(instances.command('pvesm', 'path', volume).decode().strip())
        except (subprocess.CalledProcessError, RuntimeError, OSError):
            continue
        if path.name == STACK_HOOK:
            _unlink(path)


def _leftovers(vmid, shared=True):
    """Whether anything of the container is still on the host; without
    `shared`, only what this node keeps for itself counts."""
    paths = [runtime_settings.legacy_include_path(vmid), runtime_settings.seccomp_path(vmid),
             usb_passthrough.rule_path(vmid), SNIPPETS / f'proxmenux-rclone-{int(vmid)}-fuse-hook.sh',
             MONITOR_APPS / f'{int(vmid)}.json', *oci_console.LOG_DIR.glob(f'{int(vmid)}.console.log*')]
    if shared:
        paths += [runtime_settings.include_path(vmid), runtime_settings.cluster_seccomp_path(vmid),
                  CLUSTER_RECORDS / f'{int(vmid)}.json',
                  public_routes.include_path(vmid), public_routes.contract_path(vmid)]
        if _oci_app_copy(vmid):
            return True
    return any(path.exists() for path in paths)


def _is_installation(record, owner, config):
    """Whether the container of a configuration is the installation a udev
    rule was written for: it carries it or, with Notes edited in Proxmox, its
    record still names the VMID and it is the container that record saw."""
    live = instances.identity(config)
    if live is not None:
        return live == owner['installation_id']
    return (record is not None and record['installation_id'] == owner['installation_id']
            and instances.lost_mark(record, config))


def release_replaced_usb_rule(root, vmid):
    """The udev rule of an OCI container whose VMID another guest holds now:
    a reconnection would restart that guest and its devices would stay open
    to every container. The container of the installation keeps its rule,
    and one written before rules named their installation names it now."""
    if not usb_passthrough.rule_path(vmid).exists():
        return False
    owner = usb_passthrough.rule_owner(root, vmid)
    if owner is None:
        return False
    try:
        record = instances.read(root, vmid)
    except (OSError, ValueError, KeyError):
        record = None
    if record is not None and (record.get('status') in instances.ACTIVE or record.get('pending_transaction')
                               or record.get('pending_stack_transaction')):
        return False
    config = guest_config(vmid)
    if config is None:
        # Only a VM proves the container is gone; one on another node may come back.
        if not any(CLUSTER_NODES.glob(f'*/qemu-server/{int(vmid)}.conf')):
            return False
    elif _is_installation(record, owner, config):
        if (usb_passthrough.rule_instance(vmid) is None and record is not None
                and record['installation_id'] == owner['installation_id']
                and instances.identity(config) == owner['installation_id']):
            try:
                usb_passthrough.write_rules(vmid, record['deployment'], record['installation_id'])
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        return False
    return usb_passthrough.release(vmid, owner['installation_id'], owner.get('deployment'), config)


def this_node():
    return socket.gethostname().split('.', 1)[0]


def _cluster_copy(vmid):
    """The copy of the record of a container that the cluster keeps, or None."""
    try:
        value = json.loads((CLUSTER_RECORDS / f'{int(vmid)}.json').read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _hookscripts(record):
    observed = (record.get('observed') or {}).get('config')
    return re.findall(r'^hookscript: (\S+)$', observed, re.MULTILINE) if isinstance(observed, str) else []


def _release_private_bridge(root, record, removed, hold=True):
    """The private network of an installation whose record is retired: that
    of its multi-container application, or the one the Arr suite shares. A
    stack keeps its record while a guest uses its network or something is
    attached to it, so a later sweep releases it; without `hold` the record
    goes and the network is left to the members still on it, each of which
    releases it once its main container is gone. The network of the Arr
    suite is left to the last application on it. A bridge that is more than
    that network is left alone. False also when releasing it failed."""
    if record.get('stack_member') and not record.get('stack') and instances.stack_primary(root, record) is not None:
        # The main container of the stack releases its network.
        return True
    network = private_network(record)
    if not network:
        return True
    bridge, subnet = network
    stack_network = ((record.get('stack') or {}).get('deployment') or {}).get('network') or {}
    owned = stack_network.get('private_bridge') == bridge
    link = SYS_NET / bridge
    try:
        if not link.exists():
            return True
        if foreign_bridge(bridge, subnet):
            return True
        if bridge_in_use(bridge, removed) or any((link / 'brif').iterdir()):
            return not (owned and hold)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    release_bridge(bridge)
    return not link.exists()


def release_host_resources(root, record, removed, hold=True):
    """What a removal releases on the host for an installation whose container
    is gone, read from its record: the host firewall rule it added and its
    private network. False when a step failed or, with `hold`, the network of
    its stack is still in use: the record is kept so the next sweep tries
    again."""
    released = remove_owned_host_firewall(record, quiet=True)
    return _release_private_bridge(root, record, removed, hold) and released


def _alone(node):
    """Whether this node is the only one of the cluster."""
    try:
        return [path.name for path in CLUSTER_NODES.iterdir()] == [node]
    except OSError:
        return False


def _release_empty_stack_contract(vmid):
    """The start contract a removal left, naming no dependency, for a main
    container it kept: no record owns it once that container is gone."""
    path = STACK_CONTRACTS / f'proxmenux-stack-{int(vmid)}.json'
    if not path.is_file() or path.is_symlink():
        return False
    try:
        dependencies = json.loads(path.read_text()).get('dependencies')
    except (OSError, ValueError, AttributeError):
        return False
    if dependencies != []:
        return False
    _unlink(path)
    return True


def _sweep_absent(root, vmid, node, hookscripts, hold=True):
    """A VMID no guest of the cluster holds. Another node that wrote the
    cluster copy of its record may be recreating the container right now:
    it is left to that node. The files every node reads are removed only
    when the cluster copy names this node or no other node exists: a record
    of this node stays live after its container moves to another one.
    Without `hold`, a network a guest still uses does not keep the record."""
    owner = (_cluster_copy(vmid) or {}).get('node')
    if isinstance(owner, str) and owner and owner != node:
        return False
    shared = owner == node or _alone(node)
    record = instances.read(root, vmid) if instances.has_contract(root, vmid) else None
    route_identity = None
    if record is not None:
        if instances.unpublished_member(record) and _assembling(record):
            return False
        if instances.operation_pending(record) or not release_host_resources(root, record, {vmid}, hold):
            return False
        if shared:
            contract = STACK_CONTRACTS / f'proxmenux-stack-{int(vmid)}.json'
            # The contract at the VMID of a member is the main container's there.
            if instances.stack_primary(root, record) is record and contract.is_file() and not contract.is_symlink():
                contract.unlink()
            hookscripts += _hookscripts(record)
            if public_routes.contract_path(vmid).exists() or public_routes.include_path(vmid).exists():
                route_identity = record['installation_id']
        if not instances.release_orphan(root, vmid):
            return False
    elif not (_release_empty_stack_contract(vmid) or _leftovers(vmid, shared)):
        return False
    if shared:
        try:
            public_routes.remove(vmid, route_identity)
        except (ValueError, OSError):
            # Changed or unowned assets remain for inspection, never guessed.
            return False
    oci_console.remove_log(vmid)
    remove_host_state(vmid, shared)
    return True


def _stack_bound(root, vmid, record):
    """Whether other live records of the stack still name this one: removing
    the stack reads every record it lists. A record at the main container's
    VMID, or at a member's, that is another installation's names nothing."""
    if record.get('stack_member') and not isinstance(record['stack_member'], dict):
        return True
    primary = instances.stack_primary(root, record)
    if primary is not None and primary is not record:
        return True
    for item in (record.get('stack') or {}).get('members') or []:
        try:
            other = int(item.get('vmid'))
        except (AttributeError, TypeError, ValueError):
            continue
        if other == vmid or not instances.has_contract(root, other):
            continue
        try:
            belongs = instances.read(root, other).get('stack_member') or {}
        except (OSError, ValueError, KeyError):
            continue
        if isinstance(belongs, dict) and belongs.get('stack_id') == record['installation_id'] \
                and str(belongs.get('primary_vmid')) == str(vmid):
            return True
    return False


def _oci_registrations_only(vmid):
    """Whether the App tab registration of a VMID holds only OCI applications,
    or there is none."""
    path = MONITOR_APPS / f'{int(vmid)}.json'
    if not path.exists():
        return True
    try:
        apps = json.loads(path.read_text()).get('apps') or []
    except (OSError, ValueError, AttributeError):
        return False
    return all(isinstance(app, dict) and app.get('installed_via') == 'oci_image' for app in apps)


def _sweep_replaced(root, vmid, guests, hookscripts, unmarked=False):
    """A VMID a guest holds. The record of an installation whose VMID is held
    now by a VM, or by a container that carries another installation, is
    retired with what is provably its own; with `unmarked`, as a person asked
    to forget it, also one whose container carries no installation and
    differs from the one it saw in its disks, mount points, network or
    image. What is keyed only by the VMID may belong to the container there
    now and is kept; a VM can own none of it. A record other records of its
    stack still name is kept with them."""
    release_replaced_usb_rule(root, vmid)
    if not instances.has_contract(root, vmid):
        return False
    record = instances.read(root, vmid)
    if instances.operation_pending(record) or record.get('status') in instances.ACTIVE:
        return False
    if instances.unpublished_member(record) and _assembling(record):
        return False
    if _stack_bound(root, vmid, record):
        return False
    vm = guests.get(vmid) == 'qemu' or any(CLUSTER_NODES.glob(f'*/qemu-server/{int(vmid)}.conf'))
    if not vm:
        config = guest_config(vmid)
        if config is None:
            return False
        live = instances.identity(config)
        if live == record['installation_id']:
            return False
        if live is None and not (unmarked and instances.other_guest(record, config)):
            return False
    if not release_host_resources(root, record, set()):
        return False
    if ((_cluster_copy(vmid) or {}).get('record') or {}).get('installation_id') == record['installation_id']:
        _unlink(CLUSTER_RECORDS / f'{int(vmid)}.json')
    try:
        public_routes.remove(vmid, record['installation_id'])
    except (ValueError, OSError):
        pass  # the routes of the guest there now
    hookscripts += _hookscripts(record)
    if not instances.release_orphan(root, vmid, replaced=True):
        return False
    if vm:
        oci_console.remove_log(vmid)
        remove_host_state(vmid, apps=_oci_registrations_only(vmid))
    return True


def retire_replaced(root, vmid):
    """Retire the record of an installation whose VMID another guest holds
    now: a container carrying another installation, or one without the mark
    whose disks, mount points, network or image differ from those it saw.
    What the sweep would is released with it. False when the record is kept."""
    if vmid in instances.pending_assembly_members(root):
        return False
    hookscripts = []
    if not _sweep_replaced(root, vmid, {}, hookscripts, unmarked=True):
        return False
    release_shared_host_files(hookscripts)
    return True


def retire_absent(root, vmid):
    """Retire the record left at a VMID no guest of the cluster holds, before
    a new installation takes it, releasing on the host what the sweep would.
    The network of a stack whose members still use it does not hold the
    VMID: those members release it. False when the record is kept."""
    guests = instances.cluster_guests()
    if guests is None or vmid in guests or instances.guest_exists(vmid):
        return False
    hookscripts = []
    try:
        if vmid in instances.pending_assembly_members(root):
            return False
        if _sweep_absent(root, vmid, this_node(), hookscripts, hold=False):
            release_shared_host_files(hookscripts)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        return False
    return not instances.has_contract(root, vmid)


def sweep_orphans(root, *, warnings=None):
    """Leftovers of containers that exist on no node of the cluster: the
    record of one deleted from the Proxmox interface, and files an earlier
    removal left behind; and records whose VMID another guest holds now. A
    record with an operation left halfway is kept, because its backup may
    still be needed. Nothing is swept when the cluster cannot list its
    guests. Returns the VMIDs cleaned."""
    guests = instances.cluster_guests()
    if guests is None:
        return []
    found = {int(d.name) for d in root.iterdir() if d.name.isdecimal()} if root.is_dir() else set()
    for directory, pattern in ((runtime_settings.include_path(0).parent, r'([0-9]+)\.sysctls'),
                               (runtime_settings.legacy_include_path(0).parent, r'([0-9]+)\.proxmenux-sysctls'),
                               (runtime_settings.seccomp_path(0).parent, r'([0-9]+)\.proxmenux-seccomp'),
                               (runtime_settings.cluster_seccomp_path(0).parent, r'([0-9]+)\.seccomp'),
                               (usb_passthrough.RULES, r'99-proxmenux-oci-([0-9]+)\.rules'),
                               (oci_console.LOG_DIR, r'([0-9]+)\.console\.log.*'),
                               (SNIPPETS, r'proxmenux-rclone-([0-9]+)-fuse-hook\.sh'),
                               (CLUSTER_RECORDS, r'([0-9]+)\.json'),
                               (public_routes.DIRECTORY, r'([0-9]+)\.(?:conf|json)'),
                               (STACK_CONTRACTS, r'proxmenux-stack-([0-9]+)\.json')):
        if directory.is_dir():
            found.update(int(m.group(1)) for m in (re.fullmatch(pattern, p.name) for p in directory.iterdir()) if m)
    # Only the App tab registrations of OCI installs; the other ones belong to
    # ordinary containers.
    for path in MONITOR_APPS.glob('*.json') if MONITOR_APPS.is_dir() else []:
        try:
            apps = json.loads(path.read_text()).get('apps') or []
        except (OSError, ValueError, AttributeError):
            continue
        if path.stem.isdecimal() and any(app.get('installed_via') == 'oci_image' for app in apps):
            found.add(int(path.stem))
    # The cluster copy of one of those registrations, left after the
    # registration itself was removed.
    for path in app_copies().glob('*.json') if app_copies().is_dir() else []:
        if path.stem.isdecimal() and _oci_app_copy(int(path.stem)):
            found.add(int(path.stem))
    node = this_node()
    cleaned, hookscripts = [], []
    try:
        pending = instances.pending_assembly_members(root) if root.is_dir() else set()
    except (OSError, ValueError, KeyError, TypeError) as error:
        if warnings is not None:
            warnings.append(str(error))
        return []
    for vmid in sorted(found - pending):
        try:
            if vmid in guests or instances.guest_exists(vmid):
                done = _sweep_replaced(root, vmid, guests, hookscripts)
            else:
                done = _sweep_absent(root, vmid, node, hookscripts)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
            continue
        if done:
            cleaned.append(vmid)
    if cleaned:
        release_shared_host_files(hookscripts)
    try:
        extra_network.release_unused(root, quiet=True)
    except (OSError, ValueError):
        pass
    return cleaned


def bridge_in_use(bridge, removed):
    """Whether a guest that is not being removed still uses the bridge."""
    for path in Path('/etc/pve/nodes').glob('*/lxc/*.conf'):
        if int(path.stem) in removed:
            continue
        if re.search(rf'(?:^|[,\s])bridge={re.escape(bridge)}(?:[,\s]|$)',
                     path.read_text(encoding='utf-8', errors='ignore'), re.MULTILINE):
            return True
    for path in Path('/etc/pve/nodes').glob('*/qemu-server/*.conf'):
        if re.search(rf'(?:^|[,\s])bridge={re.escape(bridge)}(?:[,\s]|$)',
                     path.read_text(encoding='utf-8', errors='ignore'), re.MULTILINE):
            return True
    return False


def release_bridge(bridge):
    node = socket.gethostname().split('.', 1)[0]
    succeeded = []
    for command in (['ip', 'link', 'delete', bridge, 'type', 'bridge'],
                    ['pvesh', 'delete', f'/nodes/{node}/network/{bridge}']):
        try:
            succeeded.append(subprocess.run(command, check=False, capture_output=True).returncode == 0)
        except (OSError, subprocess.CalledProcessError):
            succeeded.append(False)
    return all(succeeded)


def remove_owned_host_firewall(record, quiet=False):
    """Remove only the narrowly scoped rule created by this installation.

    A matching port alone is never evidence of ownership: administrators and
    other applications may legitimately use it.  Older CT-number comments are
    deliberately left alone as well. `quiet` reports nothing, for the sweep
    that runs before the menu opens.
    """
    warn = (lambda text: None) if quiet else msg_warn
    ok = (lambda text: None) if quiet else msg_ok
    plan = record.get('deployment', {}).get('host_firewall') or {}
    if not plan:
        return True
    installation_id = record.get('installation_id', '')
    if not isinstance(plan, dict) or not re.fullmatch(r'[0-9a-f-]{36}', installation_id):
        warn(translate('Could not verify removal of the managed host firewall rule.'))
        return False
    source, port = plan.get('source'), plan.get('port')
    if not isinstance(source, str) or not isinstance(port, int):
        warn(translate('Could not verify removal of the managed host firewall rule.'))
        return False
    comment = f'ProxMenux OCI firewall {installation_id}'
    node = socket.gethostname().split('.', 1)[0]
    try:
        result = subprocess.run(['pvesh', 'get', f'/nodes/{node}/firewall/rules', '--output-format', 'json'],
                                check=True, capture_output=True, text=True)
        rules = json.loads(result.stdout)
        matches = [rule for rule in rules if rule.get('comment') == comment
                   and str(rule.get('dport')) == str(port)
                   and rule.get('source') == source
                   and str(rule.get('proto', '')).lower() == 'tcp'
                   and str(rule.get('type', '')).lower() == 'in'
                   and str(rule.get('action', '')).upper() == 'ACCEPT']
        if not matches:
            return True
        if len(matches) != 1 or not isinstance(matches[0].get('pos'), int):
            warn(translate('Could not verify removal of the managed host firewall rule.'))
            return False
        subprocess.run(['pvesh', 'delete', f"/nodes/{node}/firewall/rules/{matches[0]['pos']}"],
                       check=True, capture_output=True)
        ok(f"{translate('Host firewall rule removed:')} TCP {port} {translate('from')} {source}")
        return True
    except (OSError, ValueError, subprocess.CalledProcessError, json.JSONDecodeError):
        # A firewall API failure must not abort remaining record cleanup;
        # report the unverified outcome without claiming the rule survived.
        warn(translate('Could not verify removal of the managed host firewall rule.'))
        return False


def current_settings(config):
    """The current settings of a container configuration, without its snapshots."""
    values = {}
    for line in config.decode(errors='ignore').splitlines():
        if line.startswith('['):
            break
        key, separator, value = line.partition(': ')
        if separator:
            values[key] = value.strip()
    return values


def _blocked(member, config):
    """Why Proxmox would refuse to destroy the container, before anything is removed."""
    settings = current_settings(config)
    if settings.get('protection') == '1':
        return (f"{translate('The container is protected in Proxmox; turn off its protection in Options to remove the application:')} "
                f"CT {member}")
    if settings.get('lock') and not oci_mount_lock.clear_stale(member, instances.command):
        return (f"{translate('The container is locked in Proxmox; wait for that task to finish, or unlock it if no task is running, to remove the application:')} "
                f"CT {member} (lock: {settings['lock']})")
    return None


def _high_availability():
    """The guests HA manages, as `ct:<vmid>`. Proxmox leaves the stop of
    such a container to the HA manager, which acts later, so its destroy
    would fail with the container still running."""
    unreadable = translate('The high availability resources of the cluster could not be read; nothing was removed.')
    try:
        resources = json.loads(instances.command('pvesh', 'get', '/cluster/ha/resources', '--output-format', 'json'))
    except FileNotFoundError:
        return set()  # Not a Proxmox VE node: there is no HA manager.
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError(unreadable) from error
    if not isinstance(resources, list):
        raise ValueError(unreadable)
    return {resource.get('sid') for resource in resources if isinstance(resource, dict)}


def _drop_stack_contract(primary_id, records, keep_rest=False):
    """Remove the start contract at the VMID of a main container when it
    names one of `records` as it is recorded: it is this installation's.
    With `keep_rest`, for a guest there that starts through the stack hook,
    only those dependencies go, so it still starts. False when the contract
    could not be changed."""
    path = STACK_CONTRACTS / f'proxmenux-stack-{primary_id}.json'
    if not path.is_file() or path.is_symlink():
        return True
    try:
        contract = json.loads(path.read_text())
        dependencies = contract.get('dependencies') or []
    except (OSError, ValueError, AttributeError):
        return True
    owned = {(record['vmid'], record['installation_id']) for record in records}
    rest = [item for item in dependencies
            if not (isinstance(item, dict) and (item.get('vmid'), item.get('installation_id')) in owned)]
    if len(rest) == len(dependencies):
        return True
    if not keep_rest:
        path.unlink()
        return True
    from oci_stack_native import write_hook_contract
    try:
        write_hook_contract(path, {**contract, 'dependencies': rest})
    except (OSError, ValueError):
        return False
    return True


def _stale_stack_contract(record):
    """The start contract a member left without its stack shares with the
    rest of it: removed once no guest holds the main container's VMID and the
    contract names this member as it is recorded."""
    try:
        primary_id = int((record.get('stack_member') or {}).get('primary_vmid'))
    except (TypeError, ValueError):
        return
    if not instances.guest_exists(primary_id):
        _drop_stack_contract(primary_id, [record])


def _listed(primary, member):
    """The installations the stack of `primary` lists at the VMID `member`."""
    listed = set()
    for item in (primary.get('stack') or {}).get('members') or []:
        if isinstance(item, dict) and str(item.get('vmid')) == str(member) and item.get('installation_id'):
            listed.add(item['installation_id'])
    return listed


class Unconfirmed(ValueError):
    """Containers of the installation whose Notes lost the mark and whose
    configuration changed since it was recorded: only a person can say
    whether each one, given as (vmid, role), is still part of it."""

    def __init__(self, members):
        self.members = members
        lines = [f"{translate('CT {vmid} lacks the ProxMenux mark in its Notes and its configuration changed since it was recorded.').format(vmid=member)} "
                 f"{translate('It cannot be confirmed as the {role} of this application.').format(role=role)}"
                 for member, role in members]
        super().__init__('\n'.join(lines + [translate(
            'Nothing was removed. Remove the application from OCI manager Apps in the ProxMenux menu, '
            'which asks whether each of these containers is still part of it.')]))


def _role(member, primary_id, members, record):
    """What a container is in its application, for a person to recognise it."""
    if len(members) == 1:
        return translate('container')
    if member == primary_id:
        return translate('main container')
    name = (record.get('stack_member') or {}).get('name')
    return translate('{name} container').format(name=name) if name else translate('container')


def incomplete_token(record, config):
    """Tie confirmation to the member, its state, disks and private network."""
    settings = {k: v for k, v in current_settings(config).items()
                if re.fullmatch(r'rootfs|hostname|(?:mp|unused|net)[0-9]+', k)}
    return instances.sha(json.dumps([record['vmid'], record['installation_id'], record['status'],
                                     settings, private_network(record, config)], sort_keys=True).encode())


def _assembling(record):
    """The stack coordinator outlives each individual installer's registry lock."""
    owner = record['deployment'].get('stack_installer')
    if oci_operation_notice.alive(record.get('installer')) or oci_operation_notice.alive(owner):
        return True
    if isinstance(owner, dict) and owner.get('start') is not None:
        return False
    # Older generic installs did not save their coordinator. Wait for any
    # such installer to finish rather than guessing which VMIDs it owns.
    for path in oci_operation_notice.PROC.glob('[0-9]*/cmdline'):
        try:
            args = path.read_bytes().split(b'\0', 2)
        except (FileNotFoundError, ProcessLookupError):
            continue
        if len(args) > 1 and os.path.basename(args[1]) == b'install_generic_stack.py':
            return True
    return False


def _required_by(record):
    """A startup hook may already be installed before the first health check."""
    for path in STACK_CONTRACTS.glob('proxmenux-stack-*.json'):
        match = re.fullmatch(r'proxmenux-stack-([0-9]+)\.json', path.name)
        if not match or path.is_symlink():
            continue
        primary = int(match[1])
        if primary == record['vmid']:
            continue
        contract = json.loads(path.read_text())
        if not isinstance(contract, dict) or not isinstance(contract.get('dependencies'), list):
            raise ValueError(translate('Invalid stack contract'))
        dependencies = contract['dependencies']
        if any(isinstance(item, dict) and item.get('vmid') == record['vmid']
               and item.get('installation_id', record['installation_id']) == record['installation_id']
               for item in dependencies):
            config = instances.guest_config(primary)
            if config and STACK_HOOK in current_settings(config.encode()).get('hookscript', ''):
                return primary
    return None


def removal_plan(root, vmid, reader=None, answers=None, incomplete=None):
    """What a removal does with each container of the installation, checked
    before anything is touched: 'destroy' its container, 'gone' when no guest
    holds the VMID (or a VM does), 'other' when another container holds it
    now, 'kept' when a person said a container is not part of it any more.
    A container whose Notes lost the mark is the installation's when its
    disks, mount points, network and image are those its record saw; when
    they changed, `answers` ({vmid: bool}) says whether it still is, and
    without an answer the removal refuses with Unconfirmed. Refuses, naming
    the container, when one of its own has no usable record or Proxmox would
    refuse to destroy it. `reader` reads the configuration of a container,
    None when it has none on this node."""
    reader = reader or guest_config
    answers = answers or {}
    primary_id, primary, members = members_of(root, vmid)
    unpublished = instances.unpublished_member(primary)
    if incomplete is not None and (not unpublished or members != [vmid]):
        raise ValueError(translate('The selected CT does not match its OCI record. Its configuration will not be modified or deleted.'))
    if unpublished and _assembling(primary):
        raise ValueError(translate('The OCI record was kept: an operation of this application is under way.'))
    if unpublished or primary.get('stack') or primary.get('stack_member'):
        if instances.pending_assembly_members(root).intersection(members):
            raise ValueError(translate('Stack registration is pending. Its containers cannot be removed separately.'))
    if unpublished:
        required = _required_by(primary)
        if required is not None:
            raise ValueError(translate('CT {vmid} needs this container to start. Review that CT first.').format(vmid=required))
    plan, unconfirmed = [], []
    for member in members:
        record = member_record(root, member, primary_id, primary)
        if record is not None and (record.get('pending_transaction') or record.get('pending_stack_transaction')):
            raise ValueError(translate('An operation of this installation has not finished; '
                                       'recover it from the management menu before removing it'))
        config = reader(member)
        if unpublished and (not config or instances.identity(config) != primary['installation_id']
                            or incomplete != incomplete_token(primary, config)):
            raise ValueError(translate('The selected CT does not match its OCI record. Its configuration will not be modified or deleted.'))
        if record is None:
            if config is not None and member != primary_id and instances.identity(config) in _listed(primary, member):
                raise ValueError(f"{translate('The container belongs to this application but its saved record is missing or unreadable; delete the container in Proxmox, or restore its record, to remove the application:')} "
                                 f"CT {member}")
            # Nothing at the VMID is confirmed as this installation's: a guest
            # anywhere, or the record of another installation, is left alone.
            held = config is not None or instances.has_contract(root, member) or instances.guest_exists(member)
            plan.append((member, None, config, 'other' if held else 'gone'))
            continue
        node = guest_node(member) if config is None else None
        if node:
            raise ValueError(f"{translate('The container runs on another node of the cluster; migrate it back to this node to remove it:')} "
                             f"CT {member} ({node})")
        if config is None:
            plan.append((member, record, None, 'gone'))
            continue
        live = instances.identity(config)
        if live is not None and live != record['installation_id']:
            plan.append((member, record, config, 'other'))
            continue
        if live is None and not instances.lost_mark(record, config):
            answer = answers.get(member)
            if answer is None:
                unconfirmed.append((member, _role(member, primary_id, members, record)))
                continue
            if not answer:
                plan.append((member, record, config, 'kept'))
                continue
        blocked = _blocked(member, config)
        if blocked:
            raise ValueError(blocked)
        plan.append((member, record, config, 'destroy'))
    if unconfirmed:
        raise Unconfirmed(unconfirmed)
    return primary_id, primary, plan


def refuse_high_availability(plan):
    """Refuses, before any container is touched, the removal of one that HA
    manages."""
    destroyed = [member for member, _, _, state in plan if state == 'destroy']
    managed = _high_availability() if destroyed else set()
    for member in destroyed:
        if f'ct:{member}' in managed:
            raise ValueError(translate(
                'This container is managed by high availability. Remove ct:{vmid} from HA (Datacenter → HA, '
                'or ha-manager remove ct:{vmid}) and remove the application again; nothing was removed.'
            ).replace('{vmid}', str(member)))


def _destroy(member):
    subprocess.run(['pct', 'stop', str(member)], check=False, capture_output=True)
    try:
        run('pct', 'destroy', str(member), '--purge', '1', '--destroy-unreferenced-disks', '1')
    except subprocess.CalledProcessError as error:
        output = error.stderr or error.stdout or b''
        detail = (output.decode(errors='replace') if isinstance(output, bytes) else str(output)).strip()
        raise RuntimeError(f"{translate('Could not remove the container:')} CT {member}: "
                           f"{detail or f'exit {error.returncode}'}") from error


def _remove_routes(member, identity):
    try:
        public_routes.remove(member, identity)
        return True
    except (ValueError, OSError):
        # Changed or unowned assets remain for inspection, never guessed.
        msg_warn(f"{translate('Could not remove the public routes of the container:')} CT {member}")
        return False


def remove(root, vmid, answers=None, incomplete=None):
    if incomplete is not None:
        # The approval is for one VMID only. Re-read its configuration after
        # waiting for the watchdog, not before a potentially long wait.
        instances.await_watchdog_start([vmid])
    primary_id, primary, plan = removal_plan(root, vmid, answers=answers, incomplete=incomplete)
    refuse_high_availability(plan)
    if incomplete is None:
        instances.await_watchdog_start([member for member, _, _, _ in plan])
    owned = [record for _, record, _, _ in plan if record is not None]
    kept = host_directories_of(owned)
    granted = granted_directories_of(owned)
    network = private_network(primary, plan[0][2] if incomplete else None)
    leftover = leftover_member(primary)
    for member, record, config, state in plan:
        if state == 'destroy' and instances.identity(config) is None:
            # Its own container: it carries the mark again until it is gone.
            try:
                instances.restore_mark(member, record['installation_id'], config)
                msg_ok(f"{translate('ProxMenux mark restored in the Notes of the container:')} CT {member}")
            except (OSError, subprocess.SubprocessError):
                msg_warn(f"{translate('Could not restore the ProxMenux mark in the Notes of the container:')} CT {member}")
    msg_info(translate('Removing the container...') if incomplete else translate('Removing the containers...'))
    incomplete = False
    hookscripts, removed = [], set()
    # The private networks created from Modify that these containers were on.
    own_bridges = set().union(*(extra_network.bridges_of(config) for _, _, config, state in plan
                                if state in ('destroy', 'gone')))
    for member, record, config, state in plan:
        identity = record['installation_id'] if record is not None else None
        if state == 'destroy':
            hookscripts += re.findall(r'^hookscript: (\S+)$', config.decode(errors='ignore'), re.MULTILINE)
            _destroy(member)
            removed.add(member)
            oci_console.remove_log(member)
            incomplete |= not _remove_routes(member, identity)
            remove_host_state(member)
            msg_ok(f"{translate('Container removed:')} CT {member}")
        elif state == 'gone':
            msg_warn(f"{translate('The container no longer exists:')} CT {member}")
            incomplete = True
            removed.add(member)
            oci_console.remove_log(member)
            incomplete |= not _remove_routes(member, identity)
            if instances.guest_exists(member):
                # A VM holds the VMID: only its App tab registration may be its own.
                remove_host_state(member, apps=_oci_registrations_only(member))
            else:
                remove_host_state(member)
        else:
            if state == 'kept':
                msg_warn(f"{translate('Kept as you chose, with its configuration unchanged; what in it points to the removed containers, such as its network gateway, stays as it is:')} CT {member}")
            else:
                msg_warn(f"{translate('The VMID belongs to another container now and is not touched:')} CT {member}")
            incomplete = True
            if record is not None:
                usb_passthrough.release(member, identity, record.get('deployment'), config)
    if network:
        bridge, subnet = network
        link = SYS_NET / bridge
        try:
            in_use = bridge_in_use(bridge, removed) or (link.exists() and any((link / 'brif').iterdir()))
            foreign = not in_use and foreign_bridge(bridge, subnet)
        except (OSError, ValueError, subprocess.SubprocessError):
            in_use, foreign = False, None
        if in_use:
            msg_info(f"{translate('The private network is still used by another guest and is kept:')} {bridge}")
        elif foreign:
            msg_info(f"{translate('The network is kept, because it has a physical port, the default route or an address ProxMenux did not assign:')} {bridge}")
        elif foreign is None or not release_bridge(bridge):
            msg_warn(f"{translate('Could not complete private network release:')} {bridge}")
            incomplete = True
        else:
            msg_ok(f"{translate('Private network of the application released:')} {bridge}")
    # A private network created from Modify goes with the last guest on it.
    try:
        if not extra_network.release_unused(root, removed, own=own_bridges):
            incomplete = True
    except (OSError, ValueError):
        unreleased = sorted(own_bridges & set(extra_network.registry(root)))
        if unreleased:
            msg_warn(f"{translate('Could not complete private network release:')} {', '.join(unreleased)}")
            incomplete = True
    if not remove_owned_host_firewall(primary):
        incomplete = True
    release_shared_host_files(hookscripts)
    if leftover:
        _stale_stack_contract(primary)
    elif primary_id in removed:
        lifecycle = STACK_CONTRACTS / f'proxmenux-stack-{primary_id}.json'
        if lifecycle.is_file() and not lifecycle.is_symlink():
            lifecycle.unlink()
    else:
        # The guest at the main container's VMID stays: the contract no longer
        # names the other containers of this installation, and a guest that
        # starts through the stack hook keeps the rest of it, so it still starts.
        config = next(config for member, _, config, _ in plan if member == primary_id)
        started = any(STACK_HOOK in volume
                      for volume in re.findall(r'^hookscript: (\S+)$', (config or b'').decode(errors='ignore'), re.MULTILINE))
        if not _drop_stack_contract(primary_id, [record for member, record, _, _ in plan
                                                 if record is not None and member != primary_id], keep_rest=started):
            msg_warn(f"{translate('Could not update the start dependencies of the container:')} CT {primary_id}")
            incomplete = True
    for member, record, _, state in plan:
        if record is None:
            continue
        if state in ('other', 'kept'):
            # Its container was not destroyed: the record stays as history.
            instances.retire(root, member, record)
            continue
        image_cache.keep_for_reinstall(record)
        compose_jobs.forget_completed(member, record['installation_id'])
        directory = instances.location(root, member).parent
        if work_backup.forget(root, member) is False:
            # Never erase the only description of a retained recovery point.
            instances.discard_resume(root, member)
            instances.location(root, member).unlink(missing_ok=True)
            incomplete = True
            continue
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory)
    msg_ok(translate('Saved record removed'))
    for path, size in image_cache.prune(root, lock=False):
        msg_ok(f"{translate('Unused image removed from the cache:')} {path.name}")
    for path in kept:
        msg_info(f"{translate('Host directory listed in saved records (not targeted for removal):')} {path}")
    for path in granted:
        # Another container may write to it with the same identity.
        msg_info(f"{translate('The access rule added to this host directory is kept:')} {path}")
    return incomplete


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int)
    parser.add_argument('--root', type=Path, default=instances.ROOT)
    parser.add_argument('--incomplete', metavar='TOKEN')
    # Containers without the mark whose configuration changed, as a person
    # answered whether each one is still part of the application.
    parser.add_argument('--confirmed', type=int, action='append', default=[], metavar='VMID')
    parser.add_argument('--kept', type=int, action='append', default=[], metavar='VMID')
    args = parser.parse_args()
    if set(args.confirmed) & set(args.kept):
        parser.error('--confirmed and --kept name the same container')
    if os.geteuid() != 0:
        parser.error(translate('Root privileges are required'))
    try:
        with instances.locked(args.root, timeout=instances.OPERATION_WAIT):
            answers = {**dict.fromkeys(args.kept, False), **dict.fromkeys(args.confirmed, True)}
            if args.incomplete is None:
                incomplete = remove(args.root, args.vmid, answers)
            else:
                incomplete = remove(args.root, args.vmid, answers, incomplete=args.incomplete)
    except BlockingIOError as error:
        msg_error(instances.busy_reason(error, translate('Another OCI operation is using the instance registry')))
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        msg_error(str(error) or type(error).__name__)
        return 1
    if incomplete:
        msg_ok(translate('Removal command finished; review any warnings above.'))
    elif args.incomplete:
        msg_ok(translate('The selected container was removed'))
    else:
        msg_ok(translate('The application was removed'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
