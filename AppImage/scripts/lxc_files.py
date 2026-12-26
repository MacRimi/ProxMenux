"""On-demand previews of selected files and the journal in a local running LXC."""
import hashlib
from pathlib import Path
import re
import time

import guest_exec
from native_app_discovery import ProbeError, bounded_run

_CONFIG = Path("/etc/pve/local/lxc")
_FILES = {
    "os": "/usr/lib/os-release",
    "hostname": "/etc/hostname",
    "hosts": "/etc/hosts",
    "resolvers": "/etc/resolv.conf",
    "timezone": "/etc/timezone",
    "syslog": "/var/log/syslog",
    "messages": "/var/log/messages",
    "daemon": "/var/log/daemon.log",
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
_JOURNAL = ["/usr/bin/journalctl", "--no-pager", "--quiet", "--output=short-iso", "--lines=200"]
_READ = _CHECK + """
readable "$1" || exit 1
case "$1" in
    /var/log/*) exec tail -n 200 "$1" ;;
    *) exec head -n 200 "$1" ;;
esac
"""


class Unavailable(Exception):
    """No guest output or host paths in the error response."""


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
            command = _JOURNAL
        else:
            command = ["/bin/sh", "-c", _READ, "read", _FILES[key]]
        output = bounded_run([guest_exec.LXC_ATTACH, "-n", str(vmid), "--clear-env",
                              "--", *command], time.monotonic() + 3)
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
    # Return plain text only. Keep tabs and line breaks, never terminal controls.
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "�", output)
    return {"text": text.rstrip("\n")}
