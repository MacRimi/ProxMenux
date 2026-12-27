"""On-demand previews of selected files and the journal in a local running LXC."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time

import guest_exec
from native_app_discovery import OUTPUT_BYTES, ProbeError, bounded_run

_CONFIG = Path("/etc/pve/local/lxc")
_FILES = {
    "os": "/usr/lib/os-release",
    "hostname": "/etc/hostname",
    "hosts": "/etc/hosts",
    "resolvers": "/etc/resolv.conf",
    "timezone": "/etc/timezone",
    "debian": "/etc/debian_version",
    "alpine": "/etc/alpine-release",
    "locale": "/etc/locale.conf",
    "shells": "/etc/shells",
    "syslog": "/var/log/syslog",
    "messages": "/var/log/messages",
    "daemon": "/var/log/daemon.log",
    "kernel": "/var/log/kern.log",
    "apk": "/var/log/apk.log",
    "pacman": "/var/log/pacman.log",
    "aptterm": "/var/log/apt/term.log",
    "dpkg": "/var/log/dpkg.log",
    "apt": "/var/log/apt/history.log",
}

# The host never opens a guest path. Both operations use the same fixed
# checks inside the guest, including on each read after listing.
_CHECK = r"""
PATH=/usr/bin:/bin
export PATH
readable() {
    part=$1
    while [ -n "$part" ]; do
        [ ! -L "$part" ] || return 1
        part=${part%/*}
    done
    [ -f "$1" ] && [ -r "$1" ]
}
"""
_LIST = _CHECK + """
for file do
    if readable "$file"; then printf '%s\\n' "$file"; fi
done
"""
# Discover journal support without reading any messages until the admin selects it.
_SOURCES = _LIST + """
if [ -x /usr/bin/journalctl ] && { [ -d /run/log/journal ] || [ -d /var/log/journal ]; }; then
    echo journalctl
fi
"""
JOURNAL = ["/usr/bin/journalctl", "--no-pager", "--quiet", "--output=json", "--lines=200",
            "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,UNIT,SYSLOG_IDENTIFIER"]
_READ = _CHECK + """
readable "$1" || exit 1
case "$1" in
    /var/log/*) exec tail -n 200 "$1" ;;
    *) exec head -n 200 "$1" ;;
esac
"""


class Unavailable(Exception):
    """No guest output or host paths in the error response."""


def _plain(text):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "�", text)


def journal_preview(output):
    """Keep one visible line per record. Never expose raw journal metadata."""
    lines, journal = [], []
    try:
        for record in output.removesuffix("\n").split("\n") if output else ():
            if len(lines) >= 200:
                raise Unavailable
            entry = json.loads(record)
            if not isinstance(entry, dict) or not entry:
                raise Unavailable
            # systemd itself logs changes to other units from init.scope.
            unit = entry.get("_SYSTEMD_UNIT")
            service = next((name for name in (unit, entry.get("UNIT"), entry.get("SYSLOG_IDENTIFIER"))
                            if isinstance(name, str) and name != "init.scope"
                            and re.fullmatch(r"[a-zA-Z0-9_.:@+\\-]{1,255}", name)), "")
            priority = entry.get("PRIORITY")
            if not isinstance(priority, str) or not re.fullmatch("[0-7]", priority):
                priority = ""
            stamp = entry.get("__REALTIME_TIMESTAMP")
            prefix = ""
            if isinstance(stamp, str) and re.fullmatch("[0-9]{1,18}", stamp):
                prefix = datetime.fromtimestamp(int(stamp) // 1000000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ ")
            # journalctl may return arrays or null for binary or oversized fields.
            message = entry.get("MESSAGE")
            body = _plain(message).replace("\n", r"\n") if isinstance(message, str) and message else "…"
            lines.append(prefix + (service + ": " if service else "") + body)
            journal.append({"service": service, "priority": priority})
        text = "\n".join(lines)
        if len(text.encode("utf-8")) > OUTPUT_BYTES:
            raise Unavailable
    except (ValueError, OSError, OverflowError, RecursionError):
        raise Unavailable from None
    return {"text": text, "journal": journal}


def _instance(vmid):
    # A CT can be restarted or its ID reused between opening the tab and
    # selecting a file. Bind each read to the same live init and config.
    config = (_CONFIG / f"{vmid}.conf").read_bytes()
    if re.search(rb"^lock:", config, re.M):
        raise Unavailable
    running, pid = guest_exec.status(vmid, timeout=1)
    if not running or not pid.isdecimal() or int(pid) <= 1:
        raise Unavailable
    stat = Path(f"/proc/{pid}/stat").read_bytes()
    started = stat.rsplit(b") ", 1)[-1].split()[19]
    return hashlib.sha256(f"{vmid}:{pid}:".encode() + started + b":" + config).hexdigest()


# dpkg logs local wall time, so convert the server-validated archive timestamp
# inside the same CT. Never send a caller-supplied path, command or date.
# Status and configure lines would push older actions out of a plain tail.
_DPKG = _CHECK + """
date -d "@$2" '+%F %T' || exit 1
date '+%F %T' || exit 1
readable "$1" || exit 1
{ grep -a -E '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8} (install|upgrade|remove|purge) ' "$1" ||
    [ $? -eq 1 ] || echo '!'; } | tail -n 200
"""
_ACTION = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (install|upgrade|remove|purge) "
                     r"([a-z0-9][a-z0-9+.-]{0,254}(?::[a-z0-9-]{1,32})?) ", re.ASCII)


def dpkg_since(vmid, config, timestamp):
    """Return bounded action records, never raw log text or versions."""
    try:
        instance = _instance(vmid)
        if (_CONFIG / f"{vmid}.conf").read_text(encoding="utf-8") != config:
            raise Unavailable
        output = bounded_run([guest_exec.LXC_ATTACH, "-n", str(vmid), "--clear-env", "--",
                              "/bin/sh", "-c", _DPKG, "read", _FILES["dpkg"], str(timestamp)],
                             time.monotonic() + 3, output_bytes=OUTPUT_BYTES)
        if _instance(vmid) != instance or "\x00" in output:
            raise Unavailable
        start, end, *lines = output.splitlines()
        if (len(lines) > 200 or "!" in lines
                or not all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8}", s) for s in (start, end)) or
                datetime.fromisoformat(start) > datetime.fromisoformat(end)):
            raise Unavailable
        events = []
        for line in lines:
            match = _ACTION.match(line)
            if match and start < match[1] <= end:
                datetime.fromisoformat(match[1])
                events.append({"time": match[1], "action": match[2], "package": match[3]})
        return events
    except (OSError, ProbeError, IndexError, ValueError):
        raise Unavailable from None


def preview(vmid, key=None, instance=None):
    """List allowed sources or read one by key. No caller-supplied path or command."""
    if not 100 <= vmid <= 999999999 or (key not in (None, "journal") and key not in _FILES):
        raise ValueError
    if (key is None) != (instance is None):
        raise ValueError
    try:
        current = _instance(vmid)
        if key is not None and instance != current:
            raise Unavailable
        if key is None:
            command = ["/bin/sh", "-c", _SOURCES, "list", *_FILES.values()]
        elif key == "journal":
            command = JOURNAL
        else:
            command = ["/bin/sh", "-c", _READ, "read", _FILES[key]]
        output = bounded_run([guest_exec.LXC_ATTACH, "-n", str(vmid), "--clear-env",
                              "--", *command], time.monotonic() + 3,
                             # JSON includes mandatory cursor, boot and sequence fields
                             # even with --output-fields. Keep the preview at 64 KiB.
                             output_bytes=192 * 1024 if key == "journal" else OUTPUT_BYTES)
        if _instance(vmid) != current or "\x00" in output:
            raise Unavailable
    except (OSError, ProbeError, IndexError):
        raise Unavailable from None

    if key is None:
        present = set(output.splitlines())
        sources = [
            {"key": name, "path": path} for name, path in _FILES.items() if path in present
        ]
        if "journalctl" in present:
            sources.append({"key": "journal", "path": "journalctl"})
        return {"instance": current, "files": sources}
    if key == "journal":
        return journal_preview(output)
    # dpkg output in apt/term.log ends lines with CRLF.
    return {"text": _plain(output.replace("\r\n", "\n")).rstrip("\n")}
