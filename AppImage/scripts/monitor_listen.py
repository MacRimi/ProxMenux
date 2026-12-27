"""Addresses the ProxMenux Monitor listens on.

config.json may name one in `monitor_listen`: an IP address of the host, or
"localhost" for a dashboard reached only through a reverse proxy. Without it
the Monitor listens on every interface. A chosen address keeps 127.0.0.1 as
well, because the ProxMenux scripts on the host call the Monitor there.
"""

import ipaddress
import json
import socket

CONFIG_FILE = '/usr/local/share/proxmenux/config.json'
ALL = '::'
LOOPBACK = '127.0.0.1'


def configured(config_file=CONFIG_FILE):
    try:
        with open(config_file, encoding='utf-8') as stream:
            value = json.load(stream).get('monitor_listen')
    except (OSError, ValueError, AttributeError):
        return ''
    return value.strip() if isinstance(value, str) else ''


def _on_host(address):
    family = socket.AF_INET6 if ':' in address else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.bind((address, 0))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def addresses(config_file=CONFIG_FILE, on_host=_on_host, log=print):
    """The addresses to listen on, first the main one."""
    value = configured(config_file)
    if not value:
        return [ALL]
    if value == 'localhost':
        return [LOOPBACK]
    try:
        address = str(ipaddress.ip_address(value))
    except ValueError:
        log(f"[ProxMenux] WARN: monitor_listen '{value}' is not an IP address; listening on all interfaces")
        return [ALL]
    if address in (ALL, '0.0.0.0'):
        return [ALL]
    if address == LOOPBACK:
        return [LOOPBACK]
    if not on_host(address):
        # The address left the host (a new DHCP lease, a renamed bridge). The
        # restriction stays: the dashboard is reachable from the host only
        # until the address is changed in the ProxMenux menu.
        log(f"[ProxMenux] WARN: {address} is not an address of this host; "
            f"listening on {LOOPBACK} only. Change it in ProxMenux > Settings.")
        return [LOOPBACK]
    return [address, LOOPBACK]
