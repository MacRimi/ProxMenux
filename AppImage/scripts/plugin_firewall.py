"""Proxmox firewall rules for the plugin gateways.

A gateway port is opened to the same sources as the Monitor port: the rule
copies the Monitor's own rule with the port changed. Without a Monitor rule
nothing is added, because then the firewall does not stand between the
browser and the Monitor either.
"""
import os
import re

import security_manager

_COMMENT = "ProxMenux plugin"
_DPORT_RE = re.compile(r"(-dport\s+)8008\b")


def _host_fw():
    return os.path.join(security_manager.HOST_FW_DIR, "host.fw")


def _read_lines(path):
    try:
        with open(path) as handle:
            return handle.read().splitlines()
    except OSError:
        return None


def _write_lines(path, lines):
    with open(path, "w") as handle:
        handle.write("\n".join(lines).rstrip("\n") + "\n")


def _monitor_rule():
    for path in (_host_fw(), security_manager.CLUSTER_FW):
        for line in _read_lines(path) or []:
            stripped = line.strip()
            if (stripped.upper().startswith("IN ACCEPT") and _DPORT_RE.search(stripped)
                    and _COMMENT not in stripped):
                return stripped.split("#", 1)[0].strip()
    return None


def _is_ours(line, port):
    stripped = line.strip()
    return _COMMENT in stripped and re.search(rf"-dport\s+{int(port)}\b", stripped) is not None


def open_port(port, plugin_id):
    """Allow the gateway port like the Monitor port. False when not needed."""
    base = _monitor_rule()
    if base is None:
        return False
    rule = f"{_DPORT_RE.sub(lambda m: m.group(1) + str(int(port)), base)} # {_COMMENT} {plugin_id}"
    host_fw = _host_fw()
    with security_manager._exclusive_file_lock(host_fw):
        lines = _read_lines(host_fw) or []
        if any(_is_ours(line, port) for line in lines):
            return True
        stripped = [line.strip() for line in lines]
        if "[RULES]" in stripped:
            lines.insert(stripped.index("[RULES]") + 1, rule)
        else:
            lines += ["", "[RULES]", rule]
        _write_lines(host_fw, lines)
    security_manager._pve_firewall_apply()
    return True


def close_port(port):
    host_fw = _host_fw()
    with security_manager._exclusive_file_lock(host_fw):
        lines = _read_lines(host_fw)
        if lines is None:
            return False
        kept = [line for line in lines if not _is_ours(line, port)]
        if len(kept) == len(lines):
            return False
        _write_lines(host_fw, kept)
    security_manager._pve_firewall_apply()
    return True
