"""One observation per selected LXC, never a scan of all containers."""
from __future__ import annotations

import hashlib
import json
import os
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
    fields, firewall = {}, {}
    for line in config.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            for group, pattern in _GROUPS.items():
                if re.fullmatch(pattern, key):
                    entry = f"{key}:{value.strip()}"
                    values[group].append(entry)
                    fields.setdefault(key, []).append(entry)
                    if re.fullmatch(r"net[0-9]+", key):
                        # This is the NIC flag, not the effective guest or node firewall.
                        flags = [opt[9:] for opt in value.strip().split(",") if opt.startswith("firewall=")]
                        if flags in ([], ["0"], ["1"]) and len(fields[key]) == 1:
                            firewall[key] = flags == ["1"]
                        else:
                            firewall.pop(key, None)
                    break
    result = {group: _digest("\n".join(sorted(lines))) for group, lines in values.items()}
    result["keys"] = {key: _digest("\n".join(sorted(lines))) for key, lines in fields.items()}
    result["firewall"] = firewall
    return result


def _key_changes(old, now):
    """Old reports only have group fingerprints. Never infer removals from missing data."""
    before, after = old.get("keys"), now.get("keys")
    for fields in (before, after):
        if not isinstance(fields, dict) or not all(
                isinstance(key, str) and any(re.fullmatch(pattern, key) for pattern in _GROUPS.values())
                and isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                for key, value in fields.items()):
            return {}
    modified = sorted(key for key in before.keys() & after.keys() if before[key] != after[key])
    changes = {"added": sorted(after.keys() - before.keys()),
               "removed": sorted(before.keys() - after.keys()), "modified": modified}
    previous, current = old.get("firewall"), now.get("firewall")
    if isinstance(previous, dict) and isinstance(current, dict):
        for key in modified:
            if re.fullmatch(r"net[0-9]+", key):
                a, b = previous.get(key), current.get(key)
                if isinstance(a, bool) and isinstance(b, bool) and a != b:
                    changes.setdefault("firewallOn" if b else "firewallOff", []).append(key)
    return {label: keys for label, keys in changes.items() if keys}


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
    return _digest(f"{vmid}:{pid}:{ticks.decode()}"), int(ticks)


_TASK_INDEX = Path("/var/log/pve/tasks/index")
_START_TASK = re.compile(
    rb"UPID:[^: ]+:[0-9A-F]+:[0-9A-F]+:([0-9A-F]{8}):(vzstart|vzreboot):([0-9]+):[^: ]+: "
    rb"([0-9A-F]{8}) (?:OK|WARNINGS: [0-9]+)\n")


def _start_info(vmid, ticks):
    """Estimate init start in UTC and match only completed local PVE task intervals."""
    try:
        # /proc/PID/stat uses boot time including suspend. Wall clock corrections
        # can shift this estimate, so task overlap is context only.
        age = time.clock_gettime(time.CLOCK_BOOTTIME) - ticks / os.sysconf("SC_CLK_TCK")
        if age < 0:
            return {}
        started = int(time.time() - age)
        result = {"started": datetime.fromtimestamp(started, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}
    except (AttributeError, OSError, ValueError, OverflowError):
        return {}
    try:
        # Never spawn pvesh, scan rotated logs or return task IDs and accounts.
        with _TASK_INDEX.open("rb") as source:
            offset = max(0, source.seek(0, os.SEEK_END) - 65536)
            # One look-behind byte distinguishes a cut line from a full first line.
            source.seek(max(0, offset - 1))
            data = source.read(65537 if offset else 65536)
    except OSError:
        return result
    matches = set()
    for line in (data.partition(b"\n")[2] if offset else data).splitlines(keepends=True):
        match = _START_TASK.fullmatch(line)
        if match and match[3] == str(vmid).encode() and int(match[1], 16) <= started <= int(match[4], 16):
            matches.add(match[2].decode())
    if len(matches) == 1:
        result["task"] = matches.pop()
    return result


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


# Do not infer crashes from "last" (some LXC boots share the host boot
# timestamp) or a missing PVE task. Look for adjacent journal records only.
_JOURNAL = ("/bin/sh", "-ec", """
/bin/cat /proc/sys/kernel/random/boot_id
/usr/bin/journalctl --no-pager -q -b -1 -n 32 -o json --output-fields=MESSAGE_ID
/usr/bin/journalctl --no-pager -q -b 0 -n +1 -o json --output-fields=MESSAGE_ID
""")
_JOURNAL_START = "f77379a8490b408bbe5f6940505a777b"
_JOURNAL_STOP = "d93fb3c9c24d451a97cea615ce59c00b"


def _missing_stop(vmid, read, deadline):
    """Only note a missing marker where the journal sequence spans both boots."""
    def unique(pairs):
        row = dict(pairs)
        if len(row) != len(pairs):
            raise ValueError
        return row

    try:
        text = read(vmid, _JOURNAL, min(deadline, time.monotonic() + 1.5))
        # One boot ID, 32 previous entries, one current entry and a final newline.
        lines = text.split("\n")
        if len(lines) != 35 or lines[-1] or not re.fullmatch(
                r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", lines[0]):
            return False
        current = lines[0].replace("-", "")
        rows = [json.loads(line, object_pairs_hook=unique) for line in lines[1:-1]]
        previous, stream = rows[0]["_BOOT_ID"], rows[0]["__SEQNUM_ID"]
        if previous == current or not all(re.fullmatch(r"[a-f0-9]{32}", key) for key in (previous, stream)):
            return False
        for i, row in enumerate(rows):
            if (row["__SEQNUM_ID"] != stream or row["_BOOT_ID"] != (current if i == 32 else previous)
                    or not re.fullmatch(r"[1-9][0-9]{0,19}", row["__SEQNUM"])
                    or int(row["__SEQNUM"]) != int(rows[0]["__SEQNUM"]) + i
                    or "MESSAGE_ID" in row and not re.fullmatch(r"[a-f0-9]{32}", row["MESSAGE_ID"])):
                return False
        return (rows[-1].get("MESSAGE_ID") == _JOURNAL_START and
                all(row.get("MESSAGE_ID") != _JOURNAL_STOP for row in rows[:-1]))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, ProbeError):
        return False


def sample(vmid, config, read, tls, deadline):
    try:
        session = _instance(vmid, deadline)
        if not session:
            return None
        fingerprint, ticks = session
        record = {"config": _config(config), "session": fingerprint, "kills": _kills(vmid),
                  **_start_info(vmid, ticks)}
        if tls:
            record["tls"] = _certificate(vmid, read, deadline)
        if _missing_stop(vmid, read, deadline):
            record["journal_no_stop"] = True
        return record if _instance(vmid, deadline) == session else None
    except (OSError, ValueError, IndexError):
        return None


def compare(base, other):
    """Compare the same VMID on this node, without assuming it was not reused."""
    before = (base or {}).get("metadata") or {}
    after = (other or {}).get("metadata") or {}
    result = {"lxc_changes": {}, "lxc_keys": {}}
    if not before.get("host") or before["host"] != after.get("host"):
        return result
    previous, current = before.get("lxc_activity"), after.get("lxc_activity")
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return result
    # A reference run can be newer than the report being viewed.
    end, start = base.get("finished_at"), other.get("started_at")
    ordered = type(end) is int and type(start) is int and 0 < end <= start
    for vmid, now in current.items():
        old = previous.get(vmid)
        if not all(isinstance(item, dict) and item.get("session")
                   and isinstance(item.get("config"), dict) and _GROUPS.keys() <= item["config"].keys()
                   for item in (old, now)):
            continue
        changed = [key for key in _GROUPS if old["config"][key] != now["config"][key]]
        if changed and (details := _key_changes(old["config"], now["config"])):
            result["lxc_keys"][vmid] = details
        if before.get("boot_id") and before.get("boot_id") == after.get("boot_id"):
            if old["session"] != now["session"]:
                changed.append("session")
            elif ordered:
                # The cgroup counter is cumulative. A reset or a missing
                # sample cannot tell us how many kills occurred in between.
                prior, count = old.get("kills"), now.get("kills")
                if type(prior) is int and type(count) is int and 0 <= prior < count < 10**15:
                    result.setdefault("lxc_oom_increases", {})[vmid] = count - prior
        elif before.get("boot_id") and after.get("boot_id"):
            changed.append("nodeBoot")
        if changed:
            result["lxc_changes"][vmid] = changed
    return result
