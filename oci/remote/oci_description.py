#!/usr/bin/env python3
"""Render the Proxmox Notes for one ProxMenux OCI container."""
from __future__ import annotations

import argparse
import html
import ipaddress
import json
from pathlib import Path
from urllib.parse import urlparse

from oci_ui import docs_locale

DOCS = 'https://macrimi.github.io/ProxMenux/{locale}/docs/oci-manager'
CODE = 'https://github.com/MacRimi/ProxMenux/tree/main/oci'
LOGO = 'https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/logo_desc.png'


def safe_url(value):
    if not isinstance(value, str):
        return ''
    parsed = urlparse(value.strip())
    return value.strip() if parsed.scheme in ('http', 'https') and parsed.netloc else ''


def link(label, url):
    url = safe_url(url)
    if not url:
        return ''
    return (f'<a href="{html.escape(url, quote=True)}" target="_blank" '
            f'rel="noopener noreferrer">{html.escape(label)}</a>')


def image_page(reference):
    name = reference.split('@', 1)[0]
    if ':' in name.rsplit('/', 1)[-1]:
        name = name.rsplit(':', 1)[0]
    if name.startswith('lscr.io/linuxserver/'):
        return 'https://docs.linuxserver.io/images/docker-' + name.rsplit('/', 1)[-1] + '/'
    if name.startswith('ghcr.io/'):
        parts = name.split('/')
        if len(parts) >= 3:
            return f'https://github.com/{parts[1]}/' + '/'.join(parts[2:])
    if name.startswith('docker.io/'):
        name = name[len('docker.io/'):]
    if '/' not in name and name and '.' not in name:
        return 'https://hub.docker.com/_/' + name
    if '/' in name and '.' not in name.split('/', 1)[0]:
        return 'https://hub.docker.com/r/' + name
    return ''


def deployment_environment(deployment):
    """The variables a deployment gives its container, by name."""
    return {item.get('name'): item.get('value') for item in (deployment or {}).get('environment', [])
            if isinstance(item, dict)}


def web_endpoints(template, environment=None, notes=True):
    """The web addresses of the application, each on the port the container
    was told to use when a port variable of the recipe moves it. The notes
    name both addresses of AdGuard Home."""
    from oci_installation_state import told_port
    ui = template.get('catalog_ui') or {}
    endpoints = (template.get('first_run') or {}).get('endpoints') or []
    if not endpoints and ui.get('launch'):
        endpoints = [dict(ui['launch'], label='Web UI')]
    if notes and template.get('id') == 'image-adguard-home':
        endpoints = [{'label': 'Setup (first run)', 'scheme': 'http', 'port': 3000, 'path': '/'},
                     {'label': 'Web UI (after setup)', 'scheme': 'http', 'port': 80, 'path': '/'}]
    result = []
    for endpoint in endpoints:
        port = told_port(template, endpoint.get('port'), environment)
        result.append(dict(endpoint, port=port) if port else endpoint)
    return result


def endpoint_url(endpoint, address):
    """The address of one endpoint; '' when it is not a web address."""
    scheme = endpoint.get('scheme')
    port = endpoint.get('port')
    path = endpoint.get('path') or '/'
    if scheme not in ('http', 'https') or not isinstance(port, int) or not 1 <= port <= 65535:
        return ''
    if not isinstance(path, str) or not path.startswith('/'):
        path = '/'
    return f'{scheme}://{address}:{port}{path}'


def urls(template, ip='', environment=None):
    """The web addresses shown once the installation ends."""
    try:
        address = str(ipaddress.ip_address(ip)) if ip else ''
    except ValueError:
        address = ''
    found = []
    for endpoint in web_endpoints(template, environment, notes=False) if address else []:
        url = endpoint_url(endpoint, address)
        if url:
            found.append({'label': endpoint.get('label') or 'Web UI', 'url': url})
    return found


def render(template, digest, instance_id, ip='', environment=None):
    ui = template.get('catalog_ui') or {}
    contract = template.get('container_contract') or {}
    image = contract.get('image') or {}
    title = ui.get('title') or {}
    if isinstance(title, dict):
        title = title.get('en_US') or next(iter(title.values()), '')
    title = str(title or contract.get('service_name') or template.get('id') or 'OCI')
    reference = str(image.get('reference') or '')
    source = template.get('source') or {}
    image_url = (source.get('image_repository_url') or image_page(reference)
                 or ui.get('repository') or source.get('repository'))
    resources = [('Image', image_url), ('App', ui.get('website'))]
    resources = [link(label, url) for label, url in resources]
    resources = [item for item in resources if item]
    try:
        address = str(ipaddress.ip_address(ip)) if ip else ''
    except ValueError:
        address = ''
    access = []
    if address:
        for endpoint in web_endpoints(template, environment):
            url = endpoint_url(endpoint, address)
            if not url:
                continue
            item = f'&#127760; {link(str(endpoint.get("label") or "Web UI"), url)}: {link(url, url)}'
            if item:
                access.append(item)
        if not access:
            # With no web address, the application is reached on its ports.
            for item in (template.get('container_contract') or {}).get('ports') or []:
                port = item.get('container_port')
                if isinstance(port, int) and 1 <= port <= 65535:
                    protocol = '/udp' if item.get('protocol') == 'udp' else ''
                    access.append(f'&#128268; <code>{address}:{port}{protocol}</code>')
    badges = (
        ('Docs', DOCS.format(locale=docs_locale()), 'https://img.shields.io/badge/%F0%9F%93%9A_Docs-blue'),
        ('Code', CODE, 'https://img.shields.io/badge/%F0%9F%92%BB_Code-green'),
        ('Ko-fi', 'https://ko-fi.com/macrimi', 'https://img.shields.io/badge/%E2%98%95_Ko--fi-red'),
    )
    badge_links = ' '.join(
        f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">'
        f'<img src="{badge}" alt="{label}"></a>'
        for label, url, badge in badges
    )
    return f'''<div align="center">
<table style="width: 100%; border-collapse: collapse;"><tr>
<td style="width: 100px; vertical-align: middle;"><img src="{LOGO}" alt="ProxMenux Logo" style="height: 100px;"></td>
<td style="vertical-align: middle;"><h1 style="margin: 0;">{html.escape(title)} OCI</h1><p style="margin: 0;">Created with ProxMenux</p></td>
</tr></table>
<p>{badge_links}</p>
<p>Image: <code>{html.escape(reference)}</code> {' &middot; '.join(resources)}</p>
{''.join(f'<p>{item}</p>' for item in access)}
</div>
<!-- proxmenux-instance={html.escape(instance_id, quote=True)} -->'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--template', required=True, type=Path)
    parser.add_argument('--digest', default='')
    parser.add_argument('--instance')
    parser.add_argument('--ip', default='')
    parser.add_argument('--deployment', type=Path)
    parser.add_argument('--urls', action='store_true', help='print the web addresses as JSON')
    args = parser.parse_args()
    template = json.loads(args.template.read_text())
    environment = deployment_environment(json.loads(args.deployment.read_text()) if args.deployment else {})
    if args.urls:
        print(json.dumps(urls(template, args.ip, environment)))
    else:
        print(render(template, args.digest, args.instance or '', args.ip, environment))


if __name__ == '__main__':
    main()
