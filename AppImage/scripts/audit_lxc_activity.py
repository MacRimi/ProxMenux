"""One observation per selected LXC, never a scan of all containers."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
import re
import time

import guest_exec
from native_app_discovery import ProbeError

# No addresses, certificates, paths or shell fragments come from the request.
# Parse the default certificate in the guest. Only its expiry crosses the boundary.
_TLS = ("/bin/sh", "-c",
        "LC_ALL=C; export LC_ALL; /usr/bin/openssl s_client -connect 127.0.0.1:443 "
        "-noservername </dev/null 2>/dev/null | /usr/bin/openssl x509 -noout -enddate")
_GROUPS = {
    "storage": r"rootfs|mp[0-9]+|lxc\.mount\.entry",
    "devices": r"dev[0-9]+|lxc\.cgroup2?\.devices\.(allow|deny)",
    "network": r"net[0-9]+|nameserver|searchdomain",
    "resources": r"cores|cpulimit|cpuunits|memory|swap",
    "access": r"unprivileged|features|lxc\.idmap|lxc\.apparmor\.profile",
}


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _config(config):
    # Active config only. Do not retain raw bind paths, device or network settings.
    values = {group: [] for group in _GROUPS}
    for line in config.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            for group, pattern in _GROUPS.items():
                if re.fullmatch(pattern, key):
                    values[group].append(f"{key}:{value.strip()}")
                    break
    return {group: _digest("\n".join(sorted(lines))) for group, lines in values.items()}


def _instance(vmid, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    running, pid = guest_exec.status(vmid, timeout=min(remaining, 1))
    if not running or not pid.isdecimal() or int(pid) <= 1:
        return None
    # Field 22, following the command name which can itself contain parentheses.
    stat = Path(f"/proc/{pid}/stat").read_bytes()
    ticks = stat.rsplit(b") ", 1)[-1].split()[19]
    if not ticks.isdigit():
        return None
    return _digest(f"{vmid}:{pid}:{ticks.decode()}")


def _kills(vmid):
    try:
        text = Path(f"/sys/fs/cgroup/lxc/{vmid}/memory.events").read_text()
        value, = re.findall(r"^oom_kill ([0-9]{1,15})$", text, re.M)
        return int(value)
    except (OSError, ValueError):
        return None


def _certificate(vmid, read, deadline):
    try:
        text = read(vmid, _TLS, min(deadline, time.monotonic() + 1.5))
        match = re.fullmatch(r"notAfter=([A-Z][a-z]{2}) +([0-9]{1,2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) ([0-9]{4}) GMT\n?", text)
        if not match:
            return None
        month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(match[1]) + 1
        day, hour, minute, second, year = map(int, match.groups()[1:])
        expires = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
        left = expires.timestamp() - time.time()
        return {"date": expires.date().isoformat(),
                "state": "expired" if left <= 0 else "soon" if left <= 30 * 86400 else "later"}
    except (OSError, ValueError, OverflowError, ProbeError):
        return None


def sample(vmid, config, read, tls, deadline):
    try:
        session = _instance(vmid, deadline)
        if not session:
            return None
        record = {"config": _config(config), "session": session, "kills": _kills(vmid)}
        if tls:
            record["tls"] = _certificate(vmid, read, deadline)
        return record if _instance(vmid, deadline) == session else None
    except (OSError, ValueError, IndexError):
        return None


def changes(base, other):
    """Compare the same VMID on this node, without assuming it was not reused."""
    before = (base or {}).get("metadata") or {}
    after = (other or {}).get("metadata") or {}
    if not before.get("host") or before["host"] != after.get("host"):
        return {}
    result = {}
    previous, current = before.get("lxc_activity"), after.get("lxc_activity")
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return result
    for vmid, now in current.items():
        old = previous.get(vmid)
        if not all(isinstance(item, dict) and item.get("session")
                   and isinstance(item.get("config"), dict) and _GROUPS.keys() <= item["config"].keys()
                   for item in (old, now)):
            continue
        changed = [key for key in _GROUPS if old["config"][key] != now["config"][key]]
        if before.get("boot_id") and before.get("boot_id") == after.get("boot_id"):
            if old["session"] != now["session"]:
                changed.append("session")
        elif before.get("boot_id") and after.get("boot_id"):
            changed.append("nodeBoot")
        if changed:
            result[vmid] = changed
    return result
