"""Modify: the second network device (net1) of a standalone OCI application,
for applications that reach each other on a bridge of their own. It is
applied to the container at once, apart from the other changes of Modify."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import sys
import tempfile
from pathlib import Path

from .i18n import translate
from .ui import ReadableTags, UserCancelled

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NEW = 'new'


def _engine():
    remote = str(PROJECT_ROOT / 'remote')
    if remote not in sys.path:
        sys.path.insert(0, remote)
    import oci_extra_network
    return oci_extra_network


def allowed(permission):
    """Whether the account that runs Modify from ProxMenux Monitor has this
    permission; on the host, its menu has them all."""
    granted = os.environ.get('PROXMENUX_MONITOR_PERMISSIONS')
    return granted is None or permission in granted.split()


def offered(record):
    return _engine().eligible(record)


def title():
    return translate('Second network (net1)')


def summary(config):
    """How net1 is, for the list of Modify."""
    if not config:
        return '-'
    net = _engine().current(config)
    if net is None:
        return translate('none')
    address = net.get('ip') or '-'
    text = f"{net.get('bridge', '-')} · {'DHCP' if address == 'dhcp' else address}"
    if net.get('tag'):
        text += f" · VLAN {net['tag']}"
    if net.get('host-managed') != '1':
        text += f" · {translate('not host-managed')}"
    return text


def bridge_options(root):
    """The bridges of the node, with the private networks created from
    Modify; those of multi-container applications are theirs alone."""
    from . import host
    engine = _engine()
    ours = engine.registry(root)
    options, seen = [], set()
    for row in host.bridges(include_private=True):
        name = row['iface']
        if name in ours:
            options.append((name, f"{ours[name]} · {translate('private network of applications')}"))
        elif not host._private_stack_bridge(row):
            options.append((name, row.get('cidr') or (row.get('comments') or '').strip() or '-'))
        seen.add(name)
    for name, subnet in sorted(ours.items()):
        if name not in seen and (engine.SYS_NET / name).exists():
            options.append((name, f"{subnet} · {translate('private network of applications')}"))
    return options


def _ask_vlan(ui, current):
    from . import network
    while True:
        try:
            return network.ask_vlan_tag(ui, current)
        except ValueError as error:
            ui.message(str(error), title())


def _ask_address(ui, engine, vmid, config, bridge, tag, default, subnet=None):
    from . import host
    example = default or '192.168.10.20/24'
    text = f"{translate('Static IPv4 address')} ({translate('with prefix, e.g.')} {example})"
    while True:
        value = ui.ask(text, default).strip()
        try:
            interface = engine.check_address(vmid, config, bridge, tag, value, subnet)
        except ValueError as error:
            ui.message(str(error), title())
            continue
        if subnet is None and tag is None and value != default and host.address_answers(str(interface.ip), bridge):
            ui.message(f"{translate('Another device of the network already answers on this address:')} {interface.ip}",
                       title())
            continue
        return interface


def _ask_gateway(ui, interface):
    while True:
        value = ui.ask(translate('IPv4 gateway of this device (empty = none; the default route stays on the main network)'),
                       '', required=False).strip()
        if not value:
            return None
        try:
            gateway = ipaddress.ip_address(value)
        except ValueError:
            gateway = None
        if gateway is not None and gateway != interface.ip and gateway in interface.network:
            return str(gateway)
        ui.message(translate('The gateway must be another usable address in the same subnet.'), title())


def ask_settings(ui, engine, root, vmid, config, net):
    """Bridge, address, VLAN, gateway and firewall of net1. From ProxMenux
    Monitor, a new bridge on the host needs what installing an application
    needs, and the firewall of the device what the firewall of a guest
    needs: without it, the device keeps its firewall, on when it is new."""
    options = bridge_options(root)
    if allowed('admin') or allowed('execute'):
        options.append((NEW, translate('New private network for applications')))
    names = [name for name, _ in options]
    if not names:
        raise ValueError(translate('No bridges found in system'))
    default = net.get('bridge') if net.get('bridge') in names else names[0]
    bridge = ui.choose(translate('Bridge of the second network device'), ReadableTags(options), default, title=title())
    if bridge is None:
        raise UserCancelled(title())
    request = {'action': 'set', 'firewall': True}
    subnet = None
    same = bridge == net.get('bridge')
    if bridge == NEW:
        proposal = engine.propose_private(root)
        if proposal is None:
            raise ValueError(translate('No free ProxMenux private /24 network is available'))
        bridge, network = proposal
        subnet = str(network)
        request.update(create=True, subnet=subnet)
        tag = None
        mode = 'static'
    else:
        # A private network of applications has no port to carry a VLAN.
        tag = (_ask_vlan(ui, int(net['tag']) if same and str(net.get('tag', '')).isdigit() else None)
               if bridge not in engine.registry(root) and engine.vlan_capable(bridge) else None)
        mode = ui.choose(translate('IPv4 address of the second network device'),
                         [('static', translate('Static IP')), ('dhcp', translate('DHCP (automatic)'))],
                         'dhcp' if same and net.get('ip') == 'dhcp' else 'static', title=title())
        if mode is None:
            raise UserCancelled(title())
    request.update(bridge=bridge, vlan_tag=tag)
    if mode == 'dhcp':
        request['ipv4'] = 'dhcp'
    else:
        private = engine.registry(root).get(bridge) or subnet
        if same and net.get('ip') not in (None, 'dhcp', 'manual'):
            default = net['ip']
        elif private:
            default = engine.suggested_address(bridge, private, tag, vmid)
        else:
            default = ''
        interface = _ask_address(ui, engine, vmid, config, bridge, tag, default, subnet)
        request['ipv4'] = str(interface)
        # net0 keeps the default route when it has the gateway.
        if not request.get('create') and 'gw' not in engine.main_gateways(config):
            request['gateway'] = _ask_gateway(ui, interface)
    if allowed('admin'):
        request['firewall'] = ui.confirm(translate('Turn on the Proxmox firewall of this network device?'),
                                         net.get('firewall', '1') == '1')
    else:
        request['firewall'] = net.get('firewall', '1') == '1'
    return request


def describe(request, dropped=()):
    """`dropped` are the gateways of net1 left out because net0 has them."""
    note = ('\n' + translate('Its gateway is removed, so the default route stays on the main network device (net0).')
            if dropped else '')
    if request['action'] == 'remove':
        return translate('The second network device is removed from the container.')
    if request['action'] == 'host-managed':
        return translate('The second network device becomes host-managed, so Proxmox gives it its address.') + note
    lines = [f"{translate('Bridge:')} {request['bridge']}"
             + (f" ({translate('new private network')} {request['subnet']})" if request.get('create') else ''),
             f"IPv4: {'DHCP' if request['ipv4'] == 'dhcp' else request['ipv4']}"]
    if request.get('vlan_tag'):
        lines.append(f"VLAN: {request['vlan_tag']}")
    lines.append(f"{translate('Gateway:')} {request['gateway']}" if request.get('gateway') else translate('Gateway: none'))
    lines.append(translate('Firewall: on') if request['firewall'] else translate('Firewall: off'))
    lines.append(translate('Host-managed: Proxmox gives the device its address on every start.'))
    return '\n'.join(lines) + note


def edit(ui, record, action=None, runner=None):
    """Ask what to do with net1 and apply it: None when nothing ran, else
    whether the operation succeeded."""
    import oci_instances as instances
    engine = _engine()
    vmid = record['vmid']
    config = instances.command('pct', 'config', str(vmid))
    net = engine.current(config)
    if action is None and net is None:
        action = 'set'
    elif action is None:
        options = []
        text = f"net1: {summary(config)}"
        if engine.unmanaged(config):
            text += '\n\n' + translate('Proxmox gives this device its address only when it is host-managed; '
                                       'without it, the device stays down in the application.')
            options.append(('host-managed', translate('Make it host-managed (recommended)')))
        options += [('set', translate('Change its bridge, address or VLAN')),
                    ('remove', translate('Remove the second network device'))]
        action = ui.choose(text, options, options[0][0], title=title())
        if action is None:
            return None
    request = {'action': action}
    if action == 'set':
        request.update(ask_settings(ui, engine, instances.ROOT, vmid, config, net or {}))
    request['base_config_sha256'] = hashlib.sha256(config).hexdigest()
    if not ui.review(describe(request, engine.dropped_gateways(config)), title(),
                     question=translate('Apply this change now?'), default=True):
        return None
    restart = False
    if instances.command('pct', 'status', str(vmid)).strip() == b'status: running':
        restart = ui.confirm(translate('The container is running. Restart it now so the application uses the change?'), True)
    command = [sys.executable, str(PROJECT_ROOT / 'remote' / 'oci_extra_network.py'), 'apply', str(vmid)]
    if restart:
        command.append('--restart')
    if runner is None:
        from .management import _run_lifecycle as runner
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json') as file:
        json.dump(request, file)
        file.flush()
        return bool(runner(command + ['--request', file.name], translate('Modify OCI')))
