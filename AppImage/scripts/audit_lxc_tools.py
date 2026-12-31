"""Explicit, per-container administrative actions, never invoked by an assessment."""
import re
import threading
import time

import audit_lxc
import audit_vm
import guest_exec
import native_app_discovery as native

# The named transient unit survives a browser disconnect. It also excludes
# competing installers inside the container. Never replay a request on timeout.
# The package defaults of Debian 12 and Ubuntu 22.04 need auth.log and iptables:
# take those of Debian 13. The jail.local of the user still overrides them.
# No "$" or "%" in the script: systemd-run expands them.
_INSTALL = r"""
set -eu
export DEBIAN_FRONTEND=noninteractive
if ! dpkg-query -s fail2ban 2>/dev/null | grep -qx 'Status: install ok installed'; then
    apt-get -o Acquire::Retries=1 update
    mkdir -p /etc/fail2ban/jail.d
    [ -e /etc/fail2ban/jail.d/proxmenux.conf ] || printf '[DEFAULT]\nbanaction = nftables\nbanaction_allports = nftables[type=allports]\n\n[sshd]\nbackend = systemd\njournalmatch = _SYSTEMD_UNIT=ssh.service + _COMM=sshd\n' > /etc/fail2ban/jail.d/proxmenux.conf
    apt-get -y --no-install-recommends --no-remove install fail2ban nftables python3-systemd
fi
systemctl enable --now fail2ban.service
# The unit is Type=simple: only a reply proves that its configuration loaded.
for attempt in 1 2 3 4 5 6 7 8 9 10; do
    sleep 1
    if fail2ban-client ping >/dev/null 2>&1; then exit 0; fi
done
exit 1
"""
_JOB = "proxmenux-install-fail2ban.service"
_F2B = "fail2ban.service"
_TIMER = "lynis.timer"
_LYNIS = "lynis.service"
_ACTIONS = {
    "scan": ("/usr/bin/systemctl", "start", "--no-block", _LYNIS),
    "install": ("/usr/bin/systemd-run", "--quiet", "--no-block", "--unit=" + _JOB,
                "--property=Type=oneshot", "--property=TimeoutStartSec=15min", "/bin/sh", "-ec", _INSTALL),
    "enable": ("/usr/bin/systemctl", "enable", "--now", _TIMER),
    "disable": ("/usr/bin/systemctl", "disable", "--now", _TIMER),
}
_lock = threading.Lock()


def _state(read, unit):
    output = read(("/usr/bin/systemctl", "show", "--no-pager",
                   "--property=LoadState,ActiveState,UnitFileState", unit))
    fields = dict(line.split("=", 1) for line in output.splitlines())
    if fields.get("LoadState") == "not-found":
        return "missing"
    if fields.get("LoadState") != "loaded":
        return "unknown"
    state = fields.get("ActiveState")
    if state == "failed":
        return "failed"
    # The static service can run independently of its timer.
    if unit == _LYNIS:
        if state in ("activating", "active", "deactivating", "reloading"):
            return "scanning"
        return "idle" if state == "inactive" else "unknown"
    if unit == _JOB and state in ("activating", "active"):
        return "pending"
    if state in ("active", "inactive"):
        if unit != _JOB and fields.get("UnitFileState") != ("enabled" if state == "active" else "disabled"):
            return "partial"
        return state
    return "unknown"


def _execute(read, action, jails=None):
    job = _state(read, _JOB)
    if action != "inspect" and job in ("pending", "unknown"):
        return {"result": "busy"}
    if action == "scan":
        state = _state(read, _LYNIS)
        if state == "scanning":
            return {"result": "busy"}
        if state not in ("idle", "failed"):
            return {"result": "noService"}
        read(_ACTIONS[action])
        return {"result": "submitted"}
    fail2ban = _state(read, _F2B)
    timer = _state(read, _TIMER) if action != "install" else None
    if action == "inspect":
        try:
            lynis = _state(read, _LYNIS)
        except (native.ProbeError, ValueError):
            lynis = "unknown"
        bans = None
        if fail2ban in ("active", "partial"):
            try:
                bans = audit_lxc.banned_addresses(read(("/usr/bin/fail2ban-client", "banned")), jails)
            except native.ProbeError:
                pass
        return {"job": job, "fail2ban": fail2ban, "timer": timer, "lynis": lynis, "bans": bans}
    if action == "install":
        if fail2ban == "active":
            # Never restart an enabled unit to recover an unresponsive client.
            try:
                if read(("/usr/bin/fail2ban-client", "ping")).strip() == "Server replied: pong":
                    return {"result": "unchanged"}
            except native.ProbeError:
                pass
            return {"result": "noReply"}
        if job == "failed":
            read(("/usr/bin/systemctl", "reset-failed", _JOB))
        read(_ACTIONS[action])
        return {"result": "submitted"}
    if timer in ("missing", "unknown"):
        return {"result": "noTimer"}
    expected = "active" if action == "enable" else "inactive"
    if timer == expected:
        return {"result": "unchanged"}
    read(_ACTIONS[action])
    return {"result": "done" if _state(read, _TIMER) == expected else "failed"}


def validate(body):
    if (not isinstance(body, dict) or set(body) != {"target", "action", "confirm"}
            or not isinstance(body["action"], str) or body["action"] not in (*_ACTIONS, "inspect")
            or body["confirm"] is not (body["action"] != "inspect")
            or not isinstance(body["target"], dict) or set(body["target"]) != {"vmid", "identity"}):
        raise ValueError
    return next(iter(audit_lxc.selection([body["target"]], "full", None).items()))


def run(node, vmid, identity, action):
    if not _lock.acquire(blocking=False):
        return {"result": "busy"}
    try:
        deadline = time.monotonic() + 12
        with native._scan_reservation(vmid):
            system, config = audit_lxc._verify(node, vmid, identity)
            writable = audit_lxc.privileged(config) is False
            if action != "inspect" and not writable:
                return {"result": "unknown"}
            native._guard(vmid, deadline, native.bounded_run)
            running, pid = guest_exec.status(vmid)
            if not running or not pid:
                raise native.ProbeError("stopped")

            def check():
                audit_lxc._verify(node, vmid, identity)
                if guest_exec.status(vmid) != (True, pid):
                    raise native.ProbeError("changed")

            def read(argv):
                check()
                return audit_lxc._read(vmid, argv, deadline)

            release = read(audit_lxc._RELEASE)
            if re.findall(r"^ID=(.*)$", release, re.M) not in ([system], [f'"{system}"'], [f"'{system}'"]):
                raise native.ProbeError("unsupported")
            jails = []
            result = _execute(read, action, jails)
            check()
            if action == "inspect":
                result["writable"] = writable
                result["jails"] = jails if result["bans"] is not None else None
            return result
    except (OSError, ValueError, native.ProbeError):
        return {"result": "unknown"}
    finally:
        _lock.release()


def run_vm(node, vmid, identity, action):
    """Same explicit actions as for LXCs, scoped to a running Linux VM."""
    if not _lock.acquire(blocking=False):
        return {"result": "busy"}
    try:
        deadline = time.monotonic() + 15

        def read(argv):
            # systemctl enable/disable report symlink changes on stderr.
            writing = argv in _ACTIONS.values() or argv[1:2] == ("reset-failed",)
            if writing and argv[0] == "/usr/bin/systemctl":
                argv = (argv[0], "--quiet", *argv[1:])
            text = audit_vm._agent(node, vmid, identity, argv, deadline, 65536, empty_ok=writing, tool=True)
            if text is None:
                raise native.ProbeError("unavailable")
            return text

        release = read(audit_lxc._RELEASE)
        ids = re.findall(r"^ID=(.*)$", release, re.M)
        if not any(ids in ([system], [f'"{system}"'], [f"'{system}'"]) for system in ("debian", "ubuntu")):
            return {"result": "unknown"}
        jails = []
        result = _execute(read, action, jails)
        if not audit_vm._matches(node, vmid, identity):
            return {"result": "unknown"}
        if action == "inspect":
            result["writable"] = True
            result["jails"] = jails if result["bans"] is not None else None
        return result
    except (OSError, ValueError, IndexError, native.ProbeError):
        return {"result": "unknown"}
    finally:
        _lock.release()
