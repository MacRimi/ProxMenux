#!/usr/bin/env python3

# ==========================================================
# ProxMenux - Virtual machines from official cloud images
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# ==========================================================
# Description:
# Privileged JSON entry point, shared by the console menu and ProxMenux
# Monitor, that creates a virtual machine or a template from the cloud
# image a Linux distribution publishes. A plan is checked and pinned to the
# image's published checksum; a confirmed plan is recorded before Proxmox is
# contacted, runs as native tasks (download, creation, start or template)
# in a unit of its own, and is never replayed or rolled back on its own.
# ==========================================================
"""Virtual machines from official cloud images: context, plan, create, status."""

from contextlib import closing, contextmanager
import fcntl
import hashlib
import html
import json
import math
import os
from pathlib import Path
import platform
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import time
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloud_images  # noqa: E402
sys.path.append(str(Path(__file__).resolve().parents[1] / 'global'))
from docs_locale import docs_locale  # noqa: E402

STATE = Path('/usr/local/share/proxmenux/state/cloud-vm')
RUNTIME = Path('/run/proxmenux-cloud-vm')
BRIDGE = Path(__file__).with_name('cloud_vm_pve.pl')
ENGINE = Path(__file__).resolve()
SNIPPET_NAME = 'proxmenux-qemu-guest-agent.yaml'
AGENT_CONFIG = """packages:
  - qemu-guest-agent
runcmd:
  - [sh, -c, "systemctl enable --now qemu-guest-agent 2>/dev/null || { rc-update add qemu-guest-agent default && rc-service qemu-guest-agent start; }"]
"""
SNIPPET = ("#cloud-config\n# Written by ProxMenux: installs the QEMU guest agent at the first boot.\n"
           + AGENT_CONFIG)
MAX_BODY = 65536
PENDING = ('running', 'unknown')
PHASE_SECONDS = {'download': 3600, 'create': 1800, 'resize': 600, 'template': 600, 'start': 600, 'remove': 120,
                 'clone': 3600}
TASK_KINDS = {'download': 'download', 'create': 'qmcreate', 'resize': 'resize', 'template': 'qmtemplate',
              'start': 'qmstart', 'clone': 'qmclone'}
# A Windows virtual machine being prepared as a template carries this tag
# until it becomes one.
PREPARED_TAG = 'cloudbase-init'
DISK_KEY = r'(?:scsi(?:[0-9]|[12][0-9]|30)|virtio(?:[0-9]|1[0-5])|sata[0-5]|ide[0-3])'
WINDOWS_USER = r'[A-Za-z0-9][A-Za-z0-9._-]{0,19}'
LOG_PAGE = 50

NODE = r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
STORAGE = r'[A-Za-z][A-Za-z0-9_.-]{0,63}'
BRIDGE_NAME = r'[A-Za-z][A-Za-z0-9_.-]{0,14}'
HOSTNAME = r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
USER = r'[a-z_][a-z0-9_-]{0,31}'
REQUEST_ID = r'[a-f0-9]{32}'
IPV4 = r'(?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]{1,2})\.){3}(?:25[0-5]|2[0-4][0-9]|1?[0-9]{1,2})'
SSH_KEY = r'(?:ssh-(?:rsa|ed25519|dss)|ecdsa-sha2-[a-z0-9-]+|sk-[A-Za-z0-9@.-]+) [A-Za-z0-9+/=]+(?: [^\x00-\x1f\x7f]{0,200})?'
CPUS = ('', 'x86-64-v2-AES', 'x86-64-v3', 'host')
DEFAULTS = {'cores': 2, 'memory_mib': 2048, 'disk_gib': 16, 'bridge': 'vmbr0'}


class CloudError(Exception):
    def __init__(self, code, field=None):
        super().__init__(code)
        self.code, self.field = code, field


# ==========================================================
# Requests
# ==========================================================
def strict_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise CloudError('invalid_json')
            result[key] = value
        return result

    def constant(value):
        raise CloudError('invalid_json')
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise CloudError('invalid_json') from None


def fields(value, required, optional='', field='request'):
    if type(value) is not dict:
        raise CloudError('invalid_field', field)
    need, allow = set(required.split()), set(required.split()) | set(optional.split())
    if not need <= set(value) or not set(value) <= allow:
        raise CloudError('invalid_field', field)


def text(value, pattern, field, size=255):
    if type(value) is not str or len(value) > size or not re.fullmatch(pattern, value):
        raise CloudError('invalid_field', field)
    return value


def number(value, low, high, field):
    if type(value) is not int or not low <= value <= high:
        raise CloudError('invalid_field', field)
    return value


def boolean(value, field):
    if type(value) is not bool:
        raise CloudError('invalid_field', field)
    return value


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def host_arch():
    return {'x86_64': 'amd64', 'aarch64': 'arm64'}.get(platform.machine(), platform.machine())


def checked_network(network):
    if type(network) is dict and network.get('mode') == 'static':
        fields(network, 'mode cidr gateway', 'nameservers', field='spec.network')
        text(network['cidr'], IPV4 + r'/(?:[0-9]|[12][0-9]|3[0-2])', 'spec.network.cidr', 18)
        text(network['gateway'], IPV4, 'spec.network.gateway', 15)
        servers = network.get('nameservers', [])
        if type(servers) is not list or len(servers) > 3:
            raise CloudError('invalid_field', 'spec.network.nameservers')
        for server in servers:
            text(server, IPV4, 'spec.network.nameservers', 15)
    else:
        fields(network, 'mode', field='spec.network')
        if network['mode'] != 'dhcp':
            raise CloudError('invalid_field', 'spec.network')
    return network


def checked_access(spec):
    access = text(spec['access'], r'ssh_key|password|both', 'spec.access')
    keys = spec['ssh_keys']
    if type(keys) is not list or len(keys) > 10 or (access != 'password') != bool(keys):
        raise CloudError('invalid_field', 'spec.ssh_keys')
    for key in keys:
        text(key, SSH_KEY, 'spec.ssh_keys', 16384)
    return access, keys


def normalize(spec, arch):
    fields(spec, 'node vmid image mode name cores memory_mib disk_gib cpu storage bridge vlan network user '
                 'access ssh_keys agent start onboot add_content', field='spec')
    images = {image['id']: image for image in cloud_images.images() if arch in image['arch']}
    image = text(spec['image'], r'[a-z0-9][a-z0-9.-]{0,40}', 'spec.image', 41)
    if image not in images:
        raise CloudError('image_unavailable', 'spec.image')
    mode = text(spec['mode'], r'vm|template', 'spec.mode')
    cpu = spec['cpu']
    if cpu not in CPUS or (arch != 'amd64' and cpu) or (arch == 'amd64' and not cpu):
        raise CloudError('invalid_field', 'spec.cpu')
    if images[image].get('cpu') == 'x86-64-v3' and cpu == 'x86-64-v2-AES':
        raise CloudError('cpu_too_old_for_image', 'spec.cpu')
    network, access, keys = checked_network(spec['network']), *checked_access(spec)
    add = spec['add_content']
    if type(add) is not list or len(set(add)) != len(add) or not set(add) <= {'import', 'snippets'}:
        raise CloudError('invalid_field', 'spec.add_content')
    user = text(spec['user'], USER, 'spec.user', 32)
    if user == 'root':
        raise CloudError('invalid_field', 'spec.user')
    vlan = spec['vlan']
    if vlan is not None:
        number(vlan, 1, 4094, 'spec.vlan')
    start = boolean(spec['start'], 'spec.start')
    if mode == 'template' and start:
        raise CloudError('invalid_field', 'spec.start')
    return {
        'node': text(spec['node'], NODE, 'spec.node', 63), 'vmid': number(spec['vmid'], 100, 999999999, 'spec.vmid'),
        'image': image, 'mode': mode, 'name': text(spec['name'], HOSTNAME, 'spec.name', 63),
        'cores': number(spec['cores'], 1, 512, 'spec.cores'),
        'memory_mib': number(spec['memory_mib'], 256, 4194304, 'spec.memory_mib'),
        'disk_gib': number(spec['disk_gib'], 4, 65536, 'spec.disk_gib'), 'cpu': cpu,
        'storage': text(spec['storage'], STORAGE, 'spec.storage', 64),
        'bridge': text(spec['bridge'], BRIDGE_NAME, 'spec.bridge', 15), 'vlan': vlan, 'network': network,
        'user': user, 'access': access, 'ssh_keys': keys, 'agent': boolean(spec['agent'], 'spec.agent'),
        'start': start, 'onboot': boolean(spec['onboot'], 'spec.onboot'), 'add_content': sorted(add),
    }


# ==========================================================
# Proxmox
# ==========================================================
class Proxmox:
    def run(self, command, body=None, timeout=20):
        try:
            return subprocess.run(command, input=body if body is not None else b'', stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=timeout, check=True,
                                  env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C.UTF-8'}).stdout
        except (OSError, subprocess.SubprocessError):
            raise CloudError('pve_unavailable') from None

    def read(self, path, **params):
        command = ['/usr/bin/pvesh', '--noproxy', 'get', path, '--output-format', 'json']
        for key, value in params.items():
            command.extend((f'--{key}', str(value)))
        return strict_json(self.run(command))

    def dispatch(self, action, node, params):
        body = json.dumps({'action': action, 'node': node, 'params': params}).encode()
        reply = strict_json(self.run(['/usr/bin/perl', str(BRIDGE)], body, timeout=60))
        if type(reply) is not dict or set(reply) != {'result'}:
            raise CloudError('pve_output_invalid')
        return reply['result']

    def path(self, volume):
        raw = self.run(['/usr/sbin/pvesm', 'path', volume]).decode().strip()
        if not raw.startswith('/') or '\n' in raw:
            raise CloudError('pve_output_invalid')
        return Path(raw)


def rows(value):
    if type(value) is not list or any(type(item) is not dict for item in value):
        raise CloudError('pve_output_invalid')
    return value


def local_node(api):
    nodes = [row for row in rows(api.read('/cluster/status')) if row.get('type') == 'node' and row.get('local')]
    if len(nodes) != 1 or type(nodes[0].get('name')) is not str:
        raise CloudError('pve_output_invalid')
    return nodes[0]['name']


def inventory(api, node):
    storages = {}
    for row in rows(api.read(f'/nodes/{node}/storage')):
        name = row.get('storage')
        if type(name) is not str or not re.fullmatch(STORAGE, name):
            continue
        content = set(str(row.get('content', '')).split(','))
        storages[name] = {'id': name, 'type': row.get('type'), 'content': sorted(content - {''}),
                          'active': bool(row.get('active')) and bool(row.get('enabled', 1)),
                          'shared': bool(row.get('shared')), 'avail': int(row.get('avail') or 0)}
    bridges = {}
    for row in rows(api.read(f'/nodes/{node}/network')):
        if row.get('type') in ('bridge', 'OVSBridge') and row.get('active'):
            name = row.get('iface')
            if type(name) is str and re.fullmatch(BRIDGE_NAME, name):
                bridges[name] = {'id': name, 'vlan_supported': row.get('type') == 'OVSBridge'
                                 or bool(row.get('bridge_vlan_aware'))}
    guests = {row.get('vmid') for row in rows(api.read('/cluster/resources', type='vm'))}
    local = storages.get('local')
    return {'node': node, 'storages': storages, 'bridges': bridges, 'guests': guests,
            'local_dir': bool(local and local['type'] == 'dir')}


def import_storage(context):
    candidates = [s for s in context['storages'].values() if s['active'] and 'import' in s['content']]
    candidates.sort(key=lambda s: s['id'] != 'local')
    return candidates[0]['id'] if candidates else None


def snippet_storage(context):
    candidates = [s for s in context['storages'].values() if s['active'] and 'snippets' in s['content']]
    candidates.sort(key=lambda s: not s['shared'])
    return candidates[0]['id'] if candidates else None


def vendor_snippet(spec):
    """The cloud-init file ProxMenux adds to a machine, as (name, content):
    the QEMU guest agent, and SSH sign-in with the password when the user has
    one, which cloud images keep off. None when neither is asked for."""
    agent, password = spec['agent'], spec['access'] != 'ssh_key'
    if not password:
        return (SNIPPET_NAME, SNIPPET) if agent else None
    content = ('#cloud-config\n# Written by ProxMenux: allows SSH sign-in with the password of the user'
               + (' and installs the QEMU guest agent at the first boot.\n' if agent else '.\n')
               + 'ssh_pwauth: true\n' + (AGENT_CONFIG if agent else ''))
    name = 'proxmenux-qemu-guest-agent-ssh-password.yaml' if agent else 'proxmenux-ssh-password.yaml'
    return name, content


def next_vmid(api):
    raw = api.read('/cluster/nextid')
    if type(raw) is str and raw.isdigit():
        raw = int(raw)
    if type(raw) is not int or raw < 100:
        raise CloudError('pve_output_invalid')
    return raw


# ==========================================================
# Plan
# ==========================================================
def checked_plan(api, spec, arch):
    node = local_node(api)
    if spec['node'] != node:
        raise CloudError('node_not_local', 'spec.node')
    context = inventory(api, node)
    if spec['vmid'] in context['guests']:
        raise CloudError('vmid_in_use', 'spec.vmid')
    storage = context['storages'].get(spec['storage'])
    if not storage or not storage['active'] or 'images' not in storage['content']:
        raise CloudError('storage_unavailable', 'spec.storage')
    bridge = context['bridges'].get(spec['bridge'])
    if not bridge:
        raise CloudError('bridge_unavailable', 'spec.bridge')
    if spec['vlan'] is not None and not bridge['vlan_supported']:
        raise CloudError('vlan_unsupported', 'spec.vlan')
    warnings, add = [], []
    imports = import_storage(context)
    if imports is None:
        if 'import' not in spec['add_content'] or not context['local_dir']:
            raise CloudError('import_storage_unavailable', 'spec.add_content')
        imports, add = 'local', add + ['import']
    vendor = vendor_snippet(spec)
    snippets = snippet_storage(context) if vendor else None
    if vendor and snippets is None:
        if 'snippets' in spec['add_content'] and context['local_dir']:
            snippets, add = 'local', add + ['snippets']
        else:
            warnings += (['agent_not_installed'] if spec['agent'] else []) + (
                ['ssh_password_off'] if spec['access'] != 'ssh_key' else [])
    if storage['avail'] and storage['avail'] < spec['disk_gib'] * 1024 ** 3:
        warnings.append('storage_space_low')
    try:
        image = cloud_images.resolve(spec['image'], arch)
    except (OSError, ValueError, KeyError):
        raise CloudError('image_unavailable', 'spec.image') from None
    return {'spec': spec, 'arch': arch,
            'image': {key: image[key] for key in ('id', 'name', 'url', 'file', 'algo', 'hash', 'firmware')},
            'import_storage': imports, 'snippet_storage': snippets, 'add_content': add, 'warnings': warnings}


def hashed_password(password):
    result = subprocess.run(['/usr/bin/openssl', 'passwd', '-6', '-stdin'], input=password.encode() + b'\n',
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    value = result.stdout.decode().strip()
    if result.returncode or not re.fullmatch(r'\$6\$[A-Za-z0-9./]{1,16}\$[A-Za-z0-9./]{86}', value):
        raise CloudError('password_unavailable')
    return value


def notes_html(plan):
    spec, esc = plan['spec'], html.escape
    access = {'ssh_key': 'SSH key', 'password': 'password', 'both': 'SSH key &middot; password'}[spec['access']]
    agent = 'installed at the first boot' if plan['snippet_storage'] and spec['agent'] else 'not installed'
    kind = 'Template' if spec['mode'] == 'template' else 'VM'
    rows_html = ''.join(f'<p>{line}</p>' for line in (
        f'Cloud image: {esc(plan["image"]["name"])} &middot; <code>{esc(plan["image"]["file"])}</code>',
        f'Cloud-init: user <code>{esc(spec["user"])}</code> &middot; {access}'
        + (' &middot; SSH with password' if plan['snippet_storage'] and spec['access'] != 'ssh_key' else ''),
        f'QEMU guest agent: {agent}'))
    badges = ' '.join(
        f'<a href="{url}" target="_blank" rel="noopener noreferrer"><img src="{badge}" alt="{label}"></a>'
        for label, url, badge in (
            ('Docs', f'https://macrimi.github.io/ProxMenux/{docs_locale()}/docs/create-vm/cloud-image',
             'https://img.shields.io/badge/%F0%9F%93%9A_Docs-blue'),
            ('Code', 'https://github.com/MacRimi/ProxMenux/tree/main/scripts/vm',
             'https://img.shields.io/badge/%F0%9F%92%BB_Code-green'),
            ('Ko-fi', 'https://ko-fi.com/macrimi', 'https://img.shields.io/badge/%E2%98%95_Ko--fi-red')))
    return f"""<div align="center">
<table style="width: 100%; border-collapse: collapse;"><tr>
<td style="width: 100px; vertical-align: middle;"><img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/logo_desc.png" alt="ProxMenux Logo" style="height: 100px;"></td>
<td style="vertical-align: middle;"><h1 style="margin: 0;">{esc(spec["name"])} {kind}</h1><p style="margin: 0;">Created with ProxMenux</p></td>
</tr></table>
<p>{badges}</p>
{rows_html}
</div>"""


def create_params(plan, request_id, import_volume, password_hash):
    spec, storage = plan['spec'], plan['spec']['storage']
    image_family = spec['image'].split('-', 1)[0]
    params = {
        'vmid': spec['vmid'], 'name': spec['name'], 'ostype': 'l26', 'cores': spec['cores'],
        'memory': spec['memory_mib'], 'net0': f"virtio,bridge={spec['bridge']}" + (f",tag={spec['vlan']}" if spec['vlan'] else ''),
        'serial0': 'socket', 'scsihw': 'virtio-scsi-single', 'agent': 'enabled=1,fstrim_cloned_disks=1',
        'tags': f'proxmenux;linux;{image_family}', 'scsi0': f'{storage}:0,import-from={import_volume},discard=on,iothread=1',
        'boot': 'order=scsi0', 'ciuser': spec['user'], 'onboot': int(spec['onboot']),
        'description': 'ProxMenux request ' + request_id,
        'ipconfig0': 'ip=dhcp' if spec['network']['mode'] == 'dhcp'
        else f"ip={spec['network']['cidr']},gw={spec['network']['gateway']}",
    }
    params['scsi1' if plan['arch'] != 'amd64' else 'ide2'] = f'{storage}:cloudinit'
    if spec['cpu']:
        params['cpu'] = spec['cpu']
    if plan['image']['firmware'] == 'uefi':
        params.update(bios='ovmf', efidisk0=f'{storage}:1,efitype=4m,pre-enrolled-keys=0')
    if spec['network'].get('nameservers'):
        params['nameserver'] = ' '.join(spec['network']['nameservers'])
    if spec['ssh_keys']:
        params['sshkeys'] = quote('\n'.join(spec['ssh_keys']) + '\n', safe='')
    if password_hash:
        params['cipassword'] = password_hash
    if plan['snippet_storage']:
        params['cicustom'] = f"vendor={plan['snippet_storage']}:snippets/{vendor_snippet(spec)[0]}"
    return params


# ==========================================================
# Templates and clones
# ==========================================================
def config_number(value, default):
    try:
        return int(str(value))
    except ValueError:
        return default


def size_gib(value):
    """The size of a disk line ("...,size=16G"), in whole GiB rounded up."""
    found = re.search(r'(?:^|,)size=([0-9]+(?:\.[0-9]+)?)([KMGT]?)(?:,|$)', value)
    if not found:
        return 0
    factor = {'': 1 / 1024 ** 3, 'K': 1 / 1024 ** 2, 'M': 1 / 1024, 'G': 1, 'T': 1024}[found.group(2)]
    return math.ceil(float(found.group(1)) * factor)


def cdrom(value):
    return type(value) is str and 'media=cdrom' in value


def cloudinit_drive(config):
    return next((key for key, value in sorted(config.items()) if re.fullmatch(DISK_KEY, key)
                 and cdrom(value) and re.search(r'(?:^|[:/])(?:vm|base)-[0-9]+-cloudinit', value)), None)


def boot_disk(config):
    """The disk the machine boots from: the first disk of its boot order, or
    its first disk when the order names none."""
    disks = [key for key, value in config.items() if re.fullmatch(DISK_KEY, key) and type(value) is str
             and not cdrom(value)]
    order = re.search(r'order=([^,]+)', str(config.get('boot', '')))
    for key in (order.group(1).split(';') if order else []):
        if key in disks:
            return key
    rank = ('scsi', 'virtio', 'sata', 'ide')
    disks.sort(key=lambda key: (rank.index(re.sub(r'[0-9]+', '', key)), int(re.sub(r'[^0-9]', '', key))))
    return disks[0] if disks else None


def config_tags(value):
    return [tag for tag in re.split(r'[;, ]+', str(value or '')) if tag]


def vm_config(api, node, vmid):
    config = api.read(f'/nodes/{node}/qemu/{vmid}/config')
    if type(config) is not dict:
        raise CloudError('pve_output_invalid')
    return config


def node_guests(api, node):
    return [row for row in rows(api.read('/cluster/resources', type='vm'))
            if row.get('node') == node and row.get('type') == 'qemu' and type(row.get('vmid')) is int]


def templates(api, node):
    """The templates of this node with a cloud-init drive: a clone of one of
    them takes its user, password, keys and network from Proxmox."""
    found = []
    for row in node_guests(api, node):
        if not row.get('template'):
            continue
        config = vm_config(api, node, row['vmid'])
        disk = boot_disk(config)
        if not disk or not cloudinit_drive(config):
            continue
        net = str(config.get('net0', ''))
        bridge, vlan = re.search(r'(?:^|,)bridge=([^,]+)', net), re.search(r'(?:^|,)tag=([0-9]+)', net)
        found.append({'vmid': row['vmid'], 'name': str(config.get('name') or f"VM{row['vmid']}"),
                      'os': 'windows' if str(config.get('ostype', '')).startswith('win') else 'linux',
                      'user': str(config.get('ciuser', '')), 'disk': disk, 'disk_gib': size_gib(str(config[disk])),
                      'storage': str(config[disk]).split(':', 1)[0],
                      'cores': config_number(config.get('cores'), 1),
                      'memory_mib': config_number(config.get('memory'), 512),
                      'bridge': bridge.group(1) if bridge else None, 'vlan': int(vlan.group(1)) if vlan else None})
    return sorted(found, key=lambda item: item['vmid'])


def prepared(api, node):
    """Windows machines prepared as templates with Cloudbase-Init that are not
    templates yet; they carry the tag until they become one."""
    return sorted(({'vmid': row['vmid'], 'name': str(row.get('name') or ''), 'status': str(row.get('status') or '')}
                   for row in node_guests(api, node)
                   if not row.get('template') and PREPARED_TAG in config_tags(row.get('tags'))),
                  key=lambda item: item['vmid'])


def ipconfig(network):
    return ('ip=dhcp' if network['mode'] == 'dhcp'
            else f"ip={network['cidr']},gw={network['gateway']}")


def normalize_clone(spec):
    fields(spec, 'node vmid template name cores memory_mib disk_gib storage bridge vlan network user access ssh_keys '
                 'start onboot', field='spec')
    network, (access, keys) = checked_network(spec['network']), checked_access(spec)
    vlan = spec['vlan']
    if vlan is not None:
        number(vlan, 1, 4094, 'spec.vlan')
    return {
        'node': text(spec['node'], NODE, 'spec.node', 63), 'vmid': number(spec['vmid'], 100, 999999999, 'spec.vmid'),
        'template': number(spec['template'], 100, 999999999, 'spec.template'),
        'name': text(spec['name'], HOSTNAME, 'spec.name', 63), 'cores': number(spec['cores'], 1, 512, 'spec.cores'),
        'memory_mib': number(spec['memory_mib'], 256, 4194304, 'spec.memory_mib'),
        'disk_gib': number(spec['disk_gib'], 1, 65536, 'spec.disk_gib'),
        'storage': text(spec['storage'], STORAGE, 'spec.storage', 64),
        'bridge': text(spec['bridge'], BRIDGE_NAME, 'spec.bridge', 15), 'vlan': vlan, 'network': network,
        'user': text(spec['user'], r'[A-Za-z0-9_][A-Za-z0-9._-]{0,31}', 'spec.user', 32), 'access': access,
        'ssh_keys': keys, 'start': boolean(spec['start'], 'spec.start'),
        'onboot': boolean(spec['onboot'], 'spec.onboot'),
    }


def checked_clone_plan(api, spec):
    node = local_node(api)
    if spec['node'] != node:
        raise CloudError('node_not_local', 'spec.node')
    context = inventory(api, node)
    if spec['vmid'] in context['guests']:
        raise CloudError('vmid_in_use', 'spec.vmid')
    template = next((item for item in templates(api, node) if item['vmid'] == spec['template']), None)
    if template is None:
        raise CloudError('template_unavailable', 'spec.template')
    storage = context['storages'].get(spec['storage'])
    if not storage or not storage['active'] or 'images' not in storage['content']:
        raise CloudError('storage_unavailable', 'spec.storage')
    bridge = context['bridges'].get(spec['bridge'])
    if not bridge:
        raise CloudError('bridge_unavailable', 'spec.bridge')
    if spec['vlan'] is not None and not bridge['vlan_supported']:
        raise CloudError('vlan_unsupported', 'spec.vlan')
    if template['os'] == 'linux':
        text(spec['user'], USER, 'spec.user', 32)
        if spec['user'] == 'root':
            raise CloudError('invalid_field', 'spec.user')
    elif spec['user'] != template['user']:
        # Cloudbase-Init creates the user the template was prepared with.
        raise CloudError('invalid_field', 'spec.user')
    if spec['disk_gib'] < template['disk_gib']:
        raise CloudError('disk_too_small', 'spec.disk_gib')
    warnings = []
    if storage['avail'] and storage['avail'] < spec['disk_gib'] * 1024 ** 3:
        warnings.append('storage_space_low')
    if template['os'] == 'windows' and spec['access'] != 'ssh_key':
        warnings.append('password_kept_in_config')
    return {'kind': 'clone', 'spec': spec, 'warnings': warnings,
            'template': {key: template[key] for key in ('vmid', 'name', 'os', 'user', 'disk', 'disk_gib')}}


def windows_password(password):
    """Windows refuses a password below its default complexity, and the clone
    would start without its user: at least 8 characters of 3 kinds."""
    kinds = sum(bool(re.search(pattern, password)) for pattern in (r'[a-z]', r'[A-Z]', r'[0-9]', r'[^A-Za-z0-9]'))
    if len(password) < 8 or kinds < 3:
        raise CloudError('password_too_weak', 'secret.password')
    return password


def clone_steps(plan):
    spec = plan['spec']
    return (['clone', 'configure'] + (['resize'] if spec['disk_gib'] > plan['template']['disk_gib'] else [])
            + (['start'] if spec['start'] else []))


def clone_notes(plan):
    spec, template, esc = plan['spec'], plan['template'], html.escape
    access = {'ssh_key': 'SSH key', 'password': 'password', 'both': 'SSH key &middot; password'}[spec['access']]
    tool = 'Cloudbase-Init' if template['os'] == 'windows' else 'Cloud-init'
    return f"""<div align="center">
<table style="width: 100%; border-collapse: collapse;"><tr>
<td style="width: 100px; vertical-align: middle;"><img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/logo_desc.png" alt="ProxMenux Logo" style="height: 100px;"></td>
<td style="vertical-align: middle;"><h1 style="margin: 0;">{esc(spec["name"])} VM</h1><p style="margin: 0;">Created with ProxMenux</p></td>
</tr></table>
<p>Clone of template {template["vmid"]} &middot; {esc(template["name"])}</p>
<p>{tool}: user <code>{esc(spec["user"])}</code> &middot; {access}</p>
</div>"""


def normalize_convert(spec):
    fields(spec, 'node vmid', field='spec')
    return {'node': text(spec['node'], NODE, 'spec.node', 63), 'vmid': number(spec['vmid'], 100, 999999999, 'spec.vmid')}


def checked_convert_plan(api, spec):
    """A prepared Windows machine, stopped after Sysprep, becomes a template:
    its installation and driver discs go, a cloud-init drive takes their
    place on the storage of its disk, and it boots from that disk."""
    node = local_node(api)
    if spec['node'] != node:
        raise CloudError('node_not_local', 'spec.node')
    machine = next((item for item in prepared(api, node) if item['vmid'] == spec['vmid']), None)
    if machine is None:
        raise CloudError('vm_not_prepared', 'spec.vmid')
    if machine['status'] != 'stopped':
        raise CloudError('vm_running', 'spec.vmid')
    config = vm_config(api, node, spec['vmid'])
    disk = boot_disk(config)
    if not str(config.get('ostype', '')).startswith('win') or not disk:
        raise CloudError('vm_not_prepared', 'spec.vmid')
    # A Cloud-Init drive already there is kept; the other discs go.
    existing = cloudinit_drive(config)
    discs = sorted(key for key, value in config.items() if re.fullmatch(DISK_KEY, key) and cdrom(value)
                   and key != existing)
    slot = existing or next(key for key in ('ide2', 'ide0', 'ide1', 'ide3', 'sata5')
                            if key in discs or key not in config)
    # The disc ProxMenux built for this machine goes with it, also when an
    # earlier attempt already took it out of the machine.
    tools = f"local:iso/proxmenux-windows-template-{spec['vmid']}.iso"
    return {'kind': 'convert', 'spec': spec, 'name': str(config.get('name') or ''), 'disk': disk,
            'storage': str(config[disk]).split(':', 1)[0], 'remove': discs, 'cloudinit': slot,
            'user': str(config.get('ciuser', '')), 'digest': str(config.get('digest', '')), 'tools_iso': tools,
            'warnings': []}


# ==========================================================
# Operations journal
# ==========================================================
def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise CloudError('operation_store_unavailable')


class Operations:
    """Records an operation before Proxmox is contacted, one pending
    operation per VMID, and keeps it after it ends."""

    def __init__(self, directory=STATE):
        self.directory = directory
        self.path = directory / 'operations.sqlite3'

    def connect(self):
        private_directory(self.directory)
        if self.path.is_symlink():
            raise CloudError('operation_store_unavailable')
        db = sqlite3.connect(self.path, timeout=10)
        os.chmod(self.path, 0o600)
        db.execute("""CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, target TEXT NOT NULL,
                      pending INTEGER NOT NULL, data TEXT NOT NULL)""")
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS pending_target ON operations(target) WHERE pending = 1')
        return db

    def admit(self, operation):
        with closing(self.connect()) as db, db:
            try:
                db.execute('INSERT INTO operations VALUES (?, ?, 1, ?)',
                           (operation['request_id'], f"vmid:{operation['vmid']}", json.dumps(operation)))
                return True
            except sqlite3.IntegrityError:
                return False

    def save(self, operation):
        with closing(self.connect()) as db, db:
            db.execute('UPDATE operations SET pending = ?, data = ? WHERE id = ?',
                       (int(operation['status'] in PENDING), json.dumps(operation), operation['request_id']))

    def get(self, request_id):
        if not self.path.exists():
            return None
        with closing(self.connect()) as db:
            row = db.execute('SELECT data FROM operations WHERE id = ?', (request_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def pending(self):
        if not self.path.exists():
            return []
        with closing(self.connect()) as db:
            return [json.loads(row[0]) for row in db.execute('SELECT data FROM operations WHERE pending = 1')]


@contextmanager
def controller(request_id):
    private_directory(RUNTIME)
    fd = os.open(RUNTIME / f'{request_id}.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CloudError('operation_controller_active') from None
        yield
    finally:
        os.close(fd)


PRIVATE = ('plan', 'password_hash', 'password', 'fingerprint', 'upids', 'import_volume')


def reply(operation, **changes):
    merged = {**operation, **changes}
    public = {key: value for key, value in merged.items() if key not in PRIVATE}
    public['upids'] = sorted(merged.get('upids', {}))
    return public


# ==========================================================
# Native tasks
# ==========================================================
def task_id(raw, node, kind):
    if type(raw) is str and re.fullmatch(rf'UPID:{re.escape(node)}:[0-9A-Fa-f]{{8}}:[0-9A-Fa-f]{{8,9}}:'
                                         rf'[0-9A-Fa-f]{{8}}:{kind}:[^:]*:root@pam:', raw):
        return raw
    raise CloudError('task_identity_unknown')


def task_progress(api, node, upid):
    try:
        lines = rows(api.read(f'/nodes/{node}/tasks/{upid}/log', start=0, limit=2000))
    except CloudError:
        return None
    shares = [float(found) for row in lines if isinstance(row.get('t'), str)
              for found in re.findall(r'([0-9]{1,3}(?:\.[0-9]+)?)%', row['t'])]
    return min(int(shares[-1]), 100) if shares else None


def wait_task(api, node, upid, seconds, on_progress=None):
    """The exit status of a native task, waited for up to its phase's limit."""
    deadline = time.monotonic() + seconds
    while True:
        status = api.read(f'/nodes/{node}/tasks/{upid}/status')
        if type(status) is not dict or status.get('upid') != upid:
            raise CloudError('task_status_unavailable')
        if status.get('status') == 'stopped':
            exit_status = status.get('exitstatus')
            return exit_status if type(exit_status) is str else 'unknown'
        if on_progress:
            on_progress(task_progress(api, node, upid))
        if time.monotonic() >= deadline:
            return None
        time.sleep(2)


def task_log(api, operation, phase, offset):
    upid = operation.get('upids', {}).get(phase)
    if not upid:
        raise CloudError('task_log_unavailable')
    lines = rows(api.read(f"/nodes/{operation['node']}/tasks/{upid}/log", start=offset, limit=LOG_PAGE + 1))
    text_lines = [''.join(c if c.isprintable() else ' ' for c in str(row.get('t', ''))[:2048]) for row in lines[:LOG_PAGE]]
    return {'phase': phase, 'lines': text_lines, 'next_offset': offset + LOG_PAGE if len(lines) > LOG_PAGE else None}


# ==========================================================
# Execution
# ==========================================================
def steps_for(plan):
    steps = ['download', 'create']
    if plan['spec']['mode'] == 'template':
        steps.append('template')
    elif plan['spec']['start']:
        steps.append('start')
    return steps


def run_phases(api, store, operation, emit=None):
    plan, node, vmid = operation['plan'], operation['node'], operation['vmid']
    marker = 'ProxMenux request ' + operation['request_id']

    def phase(name):
        operation.update(phase=name, progress=None)
        store.save(operation)
        if emit:
            emit(name)

    def native(name, action, params):
        upid = task_id(api.dispatch(action, node, params), node, TASK_KINDS[name])
        operation.setdefault('upids', {})[name] = upid
        store.save(operation)

        def progress(value):
            if value is not None and value != operation.get('progress'):
                operation['progress'] = value
                store.save(operation)
        result = wait_task(api, node, upid, PHASE_SECONDS[name], progress if name == 'download' else None)
        if result is None:
            raise CloudError(f'{name}_timeout')
        if result != 'OK' and not re.fullmatch(r'WARNINGS: [0-9]+', result):
            raise CloudError(f'{name}_failed')
        if result != 'OK':
            operation.setdefault('task_warnings', []).append(name)

    def finish(status, reason=None):
        operation.update(status=status, reason=reason, progress=None, finished_at=time.time())
        store.save(operation)

    try:
        for content in plan['add_content']:
            api.dispatch('content', node, {'storage': 'local', 'content': content})
        if plan['snippet_storage']:
            name, content = vendor_snippet(plan['spec'])
            target = api.path(f"{plan['snippet_storage']}:snippets/{name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.read_text() != content:
                target.write_text(content)
                os.chmod(target, 0o644)
        phase('download')
        image = plan['image']
        native('download', 'download', {'storage': plan['import_storage'], 'url': image['url'],
                                        'filename': operation['import_volume'].split('/', 1)[1],
                                        'checksum': image['hash'], 'algorithm': image['algo']})
        phase('create')
        try:
            native('create', 'create', create_params(plan, operation['request_id'], operation['import_volume'],
                                                     operation.get('password_hash')))
        except CloudError:
            operation['created'] = vmid in inventory(api, node)['guests']
            raise
        operation['created'] = True
        store.save(operation)
        try:
            raw = api.dispatch('resize', node, {'vmid': vmid, 'description': marker,
                                                'size': f"{plan['spec']['disk_gib']}G"})
            if type(raw) is str and raw.startswith('UPID:'):
                wait_task(api, node, raw, PHASE_SECONDS['resize'])
        except CloudError:
            operation.setdefault('task_warnings', []).append('resize')
        if plan['spec']['mode'] == 'template':
            phase('template')
            native('template', 'template', {'vmid': vmid, 'description': marker})
        elif plan['spec']['start']:
            phase('start')
            native('start', 'start', {'vmid': vmid, 'description': marker})
        finish('succeeded')
    except CloudError as error:
        finish('partial' if operation.get('created') else 'failed', error.code)
    finally:
        try:
            api.dispatch('remove_import', node, {'volume': operation['import_volume']})
        except CloudError:
            pass
        if operation.get('created'):
            try:
                api.dispatch('notes', node, {'vmid': vmid, 'description': marker, 'notes': notes_html(plan)})
            except CloudError:
                pass
    return reply(operation)


def native_phase(api, store, operation, name, action, params):
    """Runs one native task of an operation and records its UPID and result."""
    node = operation['node']
    upid = task_id(api.dispatch(action, node, params), node, TASK_KINDS[name])
    operation.setdefault('upids', {})[name] = upid
    store.save(operation)
    result = wait_task(api, node, upid, PHASE_SECONDS[name])
    if result is None:
        raise CloudError(f'{name}_timeout')
    if result != 'OK' and not re.fullmatch(r'WARNINGS: [0-9]+', result):
        raise CloudError(f'{name}_failed')
    if result != 'OK':
        operation.setdefault('task_warnings', []).append(name)


def enter_phase(store, operation, name, emit):
    operation.update(phase=name, progress=None)
    store.save(operation)
    if emit:
        emit(name)


def finish_operation(store, operation, status, reason=None):
    operation.update(status=status, reason=reason, progress=None, finished_at=time.time())
    store.save(operation)


def run_clone(api, store, operation, emit=None):
    plan, node, vmid = operation['plan'], operation['node'], operation['vmid']
    spec, template = plan['spec'], plan['template']
    marker = 'ProxMenux request ' + operation['request_id']
    try:
        enter_phase(store, operation, 'clone', emit)
        try:
            native_phase(api, store, operation, 'clone', 'clone', {
                'template': template['vmid'], 'vmid': vmid, 'name': spec['name'], 'storage': spec['storage'],
                'description': marker})
        except CloudError:
            operation['created'] = vmid in inventory(api, node)['guests']
            raise
        operation['created'] = True
        enter_phase(store, operation, 'configure', emit)
        settings = {'vmid': vmid, 'description': marker, 'cores': spec['cores'], 'memory': spec['memory_mib'],
                    'onboot': int(spec['onboot']), 'bridge': spec['bridge'], 'vlan': spec['vlan'] or 0,
                    'ipconfig0': ipconfig(spec['network']), 'ciuser': spec['user'],
                    'nameserver': ' '.join(spec['network'].get('nameservers', [])),
                    'sshkeys': quote('\n'.join(spec['ssh_keys']) + '\n', safe='') if spec['ssh_keys'] else ''}
        if operation.get('password'):
            settings['cipassword'] = operation['password']
        try:
            api.dispatch('configure', node, settings)
        except CloudError:
            raise CloudError('configure_failed') from None
        operation.pop('password', None)
        store.save(operation)
        if 'resize' in operation['steps']:
            enter_phase(store, operation, 'resize', emit)
            try:
                raw = api.dispatch('resize', node, {'vmid': vmid, 'description': marker, 'disk': template['disk'],
                                                    'size': f"{spec['disk_gib']}G"})
                if type(raw) is str and raw.startswith('UPID:'):
                    if wait_task(api, node, raw, PHASE_SECONDS['resize']) not in ('OK', None):
                        operation.setdefault('task_warnings', []).append('resize')
            except CloudError:
                operation.setdefault('task_warnings', []).append('resize')
        if spec['start']:
            enter_phase(store, operation, 'start', emit)
            native_phase(api, store, operation, 'start', 'start', {'vmid': vmid, 'description': marker})
        finish_operation(store, operation, 'succeeded')
    except CloudError as error:
        finish_operation(store, operation, 'partial' if operation.get('created') else 'failed', error.code)
    finally:
        # The password reached Proxmox or was never used: it is not kept.
        operation.pop('password', None)
        store.save(operation)
        if operation.get('created'):
            try:
                api.dispatch('notes', node, {'vmid': vmid, 'description': marker, 'notes': clone_notes(plan)})
            except CloudError:
                pass
    return reply(operation)


def run_convert(api, store, operation, emit=None):
    plan, node, vmid = operation['plan'], operation['node'], operation['vmid']
    try:
        enter_phase(store, operation, 'configure', emit)
        try:
            api.dispatch('prepare_template', node, {'vmid': vmid, 'digest': plan['digest'], 'remove': plan['remove'],
                                                    'cloudinit': plan['cloudinit'], 'storage': plan['storage'],
                                                    'disk': plan['disk']})
        except CloudError:
            raise CloudError('configure_failed') from None
        operation['created'] = True
        enter_phase(store, operation, 'template', emit)
        native_phase(api, store, operation, 'template', 'template_prepared', {'vmid': vmid})
        try:
            api.dispatch('untag_prepared', node, {'vmid': vmid})
        except CloudError:
            operation.setdefault('task_warnings', []).append('template')
        if plan['tools_iso']:
            try:
                api.dispatch('remove_tools_iso', node, {'vmid': vmid, 'volume': plan['tools_iso']})
            except CloudError:
                pass
        finish_operation(store, operation, 'succeeded')
    except CloudError as error:
        finish_operation(store, operation, 'partial' if operation.get('created') else 'failed', error.code)
    return reply(operation)


def runner_active(request_id):
    result = subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', f'proxmenux-cloud-vm-{request_id}'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


def observe(api, store, operation):
    """The operation as its runner records it. A pending operation whose
    runner is gone is unknown: nothing is submitted again."""
    if operation['status'] in PENDING and operation.get('detached') and not runner_active(operation['request_id']):
        time.sleep(0.5)
        operation = store.get(operation['request_id'])
        if operation['status'] in PENDING:
            operation.update(status='unknown', reason='runner_stopped')
            store.save(operation)
    return reply(operation)


# ==========================================================
# Entry
# ==========================================================
def execute(request, api, store, emit=None):
    fields(request, 'schema_version action', 'spec plan plan_hash accepted_warnings secret request_id confirmed '
                                              'detach phase offset')
    if request['schema_version'] != 1:
        raise CloudError('unsupported_schema')
    action, arch = request['action'], host_arch()
    if action == 'context':
        fields(request, 'schema_version action')
        node = local_node(api)
        context = inventory(api, node)
        return {'node': node, 'architecture': arch, 'next_vmid': next_vmid(api), 'defaults': DEFAULTS,
                'images': [{'id': i['id'], 'name': i['name'], 'user': i['user'], 'cpu': i.get('cpu', ''),
                            'icon': i.get('icon', '')} for i in cloud_images.images() if arch in i['arch']],
                'storages': [s for s in context['storages'].values() if s['active'] and 'images' in s['content']],
                'import_storage': import_storage(context), 'snippet_storage': snippet_storage(context),
                'can_add_content': context['local_dir'], 'bridges': context['bridges'],
                'templates': templates(api, node), 'prepared': prepared(api, node),
                'operations': [reply(o) for o in store.pending()]}
    if action in ('plan', 'clone_plan', 'convert_plan'):
        fields(request, 'schema_version action spec')
        if action == 'clone_plan':
            plan = checked_clone_plan(api, normalize_clone(request['spec']))
        elif action == 'convert_plan':
            plan = checked_convert_plan(api, normalize_convert(request['spec']))
        else:
            plan = checked_plan(api, normalize(request['spec'], arch), arch)
        return {'plan': plan, 'plan_hash': digest(plan)}
    if action in ('status', 'task_log'):
        fields(request, 'schema_version action request_id', 'phase offset')
        operation = store.get(text(request['request_id'], REQUEST_ID, 'request_id', 32))
        if operation is None:
            raise CloudError('request_not_found')
        if action == 'task_log':
            phase = text(request.get('phase', ''), r'download|create|clone|template|start', 'phase')
            return task_log(api, operation, phase, number(request.get('offset', 0), 0, 1000000, 'offset'))
        return observe(api, store, operation)
    if action in ('clone', 'convert'):
        return admit_template_operation(request, api, store, action, emit)
    if action != 'create':
        raise CloudError('invalid_action')

    fields(request, 'schema_version action request_id plan plan_hash accepted_warnings confirmed', 'secret detach')
    if request['confirmed'] is not True:
        raise CloudError('confirmation_required')
    request_id = text(request['request_id'], REQUEST_ID, 'request_id', 32)
    previous = store.get(request_id)
    if previous is not None:
        if previous.get('fingerprint') != request['plan_hash']:
            raise CloudError('request_conflict')
        return observe(api, store, previous)
    plan = request['plan']
    fields(plan, 'spec arch image import_storage snippet_storage add_content warnings', field='plan')
    if digest(plan) != request['plan_hash']:
        raise CloudError('plan_changed')
    if request['accepted_warnings'] != plan['warnings']:
        raise CloudError('warnings_unaccepted')
    spec = normalize(plan['spec'], arch)
    if digest(checked_plan(api, spec, arch)) != request['plan_hash']:
        raise CloudError('plan_changed')
    password_hash = None
    if spec['access'] in ('password', 'both'):
        secret = request.get('secret')
        fields(secret, 'password', field='secret')
        password_hash = hashed_password(text(secret['password'], r'[^\x00-\x1f\x7f]{5,256}', 'secret.password', 256))
    elif 'secret' in request:
        raise CloudError('invalid_field', 'secret')
    detach = request.get('detach', False) is True
    operation = {'request_id': request_id, 'action': 'create', 'node': spec['node'], 'vmid': spec['vmid'],
                 'name': spec['name'], 'mode': spec['mode'], 'image': plan['image']['name'], 'status': 'running',
                 'phase': 'queued', 'steps': steps_for(plan), 'progress': None, 'created': False,
                 'detached': detach, 'admitted_at': time.time(), 'fingerprint': request['plan_hash'],
                 'plan': plan, 'password_hash': password_hash, 'upids': {},
                 'import_volume': f"{plan['import_storage']}:import/proxmenux-{request_id[:12]}-{spec['image']}.qcow2"}
    if not store.admit(operation):
        raise CloudError('target_operation_pending', 'spec.vmid')
    if not detach:
        with controller(request_id):
            return run_phases(api, store, operation, emit)
    started = subprocess.run(['/usr/bin/systemd-run', '--quiet', '--collect', f'--unit=proxmenux-cloud-vm-{request_id}',
                              '--property=KillMode=process', '/usr/bin/python3', '-I', '-B', str(ENGINE),
                              '--run', request_id], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    if started.returncode:
        operation.update(status='failed', reason='runner_not_started')
        store.save(operation)
    return reply(operation)


def admit_template_operation(request, api, store, action, emit=None):
    """A clone of a template, or a prepared Windows machine made a template:
    the confirmed plan is checked again against Proxmox and recorded before
    anything changes, as a creation from an image is."""
    fields(request, 'schema_version action request_id plan plan_hash accepted_warnings confirmed', 'secret detach')
    if request['confirmed'] is not True:
        raise CloudError('confirmation_required')
    request_id = text(request['request_id'], REQUEST_ID, 'request_id', 32)
    previous = store.get(request_id)
    if previous is not None:
        if previous.get('fingerprint') != request['plan_hash']:
            raise CloudError('request_conflict')
        return observe(api, store, previous)
    plan = request['plan']
    if type(plan) is not dict or plan.get('kind') != action:
        raise CloudError('invalid_field', 'plan')
    if digest(plan) != request['plan_hash']:
        raise CloudError('plan_changed')
    if request['accepted_warnings'] != plan.get('warnings'):
        raise CloudError('warnings_unaccepted')
    if action == 'clone':
        fields(plan, 'kind spec warnings template', field='plan')
        fresh = checked_clone_plan(api, normalize_clone(plan['spec']))
    else:
        fields(plan, 'kind spec name disk storage remove cloudinit user digest tools_iso warnings', field='plan')
        fresh = checked_convert_plan(api, normalize_convert(plan['spec']))
    if digest(fresh) != request['plan_hash']:
        raise CloudError('plan_changed')
    spec, password = fresh['spec'], None
    if action == 'clone' and spec['access'] in ('password', 'both'):
        secret = request.get('secret')
        fields(secret, 'password', field='secret')
        password = text(secret['password'], r'[^\x00-\x1f\x7f]{5,256}', 'secret.password', 256)
        # Cloudbase-Init needs the password itself; cloud-init takes its hash.
        password = windows_password(password) if fresh['template']['os'] == 'windows' else hashed_password(password)
    elif 'secret' in request:
        raise CloudError('invalid_field', 'secret')
    detach = request.get('detach', False) is True
    operation = {'request_id': request_id, 'action': action, 'node': spec['node'], 'vmid': spec['vmid'],
                 'name': spec['name'] if action == 'clone' else fresh['name'],
                 'mode': 'vm' if action == 'clone' else 'template',
                 'image': fresh['template']['name'] if action == 'clone' else fresh['name'], 'status': 'running',
                 'phase': 'queued', 'steps': clone_steps(fresh) if action == 'clone' else ['configure', 'template'],
                 'progress': None, 'created': False, 'detached': detach, 'admitted_at': time.time(),
                 'fingerprint': request['plan_hash'], 'plan': fresh, 'upids': {}}
    if password:
        operation['password'] = password
    if not store.admit(operation):
        raise CloudError('target_operation_pending', 'spec.vmid')
    runner = run_clone if action == 'clone' else run_convert
    if not detach:
        with controller(request_id):
            return runner(api, store, operation, emit)
    started = subprocess.run(['/usr/bin/systemd-run', '--quiet', '--collect', f'--unit=proxmenux-cloud-vm-{request_id}',
                              '--property=KillMode=process', '/usr/bin/python3', '-I', '-B', str(ENGINE),
                              '--run', request_id], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    if started.returncode:
        operation.pop('password', None)
        operation.update(status='failed', reason='runner_not_started')
        store.save(operation)
    return reply(operation)


def run_admitted(request_id):
    """The detached runner of an admitted operation: it runs once, under
    the operation's lock, and only an operation that has not started."""
    text(request_id, REQUEST_ID, 'request_id', 32)
    store, api = Operations(), Proxmox()
    with controller(request_id):
        operation = store.get(request_id)
        if operation is None or operation['status'] != 'running' or operation['phase'] != 'queued':
            raise CloudError('request_not_runnable')
        runner = {'clone': run_clone, 'convert': run_convert}.get(operation.get('action'), run_phases)
        return runner(api, store, operation)


def main():
    os.umask(0o077)
    progress = sys.argv[1:] == ['--progress']

    def emit(phase):
        try:
            print(json.dumps({'event': 'phase', 'phase': phase}), flush=True)
        except OSError:
            pass
    try:
        if os.geteuid() != 0:
            raise CloudError('root_required')
        if len(sys.argv) == 3 and sys.argv[1] == '--run':
            result = run_admitted(sys.argv[2])
        elif sys.argv[1:] in ([], ['--progress']):
            raw = sys.stdin.buffer.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise CloudError('body_too_large')
            request = strict_json(raw)
            if type(request) is not dict:
                raise CloudError('invalid_request')
            result = execute(request, Proxmox(), Operations(), emit if progress else None)
        else:
            raise CloudError('invalid_request')
        print(json.dumps({'ok': True, 'data': result}))
    except CloudError as error:
        print(json.dumps({'ok': False, 'error': error.code, 'field': error.field}))
        return 1
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        print(json.dumps({'ok': False, 'error': 'local_operation_error'}))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
