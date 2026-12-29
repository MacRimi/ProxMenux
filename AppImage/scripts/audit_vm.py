"""Fixed reads only for VMs explicitly selected for this assessment."""
import hashlib
import json
from pathlib import Path
import re

import audit_lxc
import audit_store
import native_app_discovery as native
import pve_mirror

SUPPORT = "guests.vm_release_support"
FAILED = "guests.vm_failed_services"
RESTART = "guests.vm_restart_attempts"
LYNIS = "guests.vm_lynis_report"
TCP = "guests.vm_wildcard_tcp"
NFT = "guests.vm_nft_input"
OOM = "guests.vm_oom_kills"
CHECKS = frozenset((SUPPORT, FAILED, RESTART, LYNIS, TCP, NFT, OOM))


def selection(items, profile, areas):
    return audit_lxc.selection(items, profile, areas, option="lynis_report")


def _target(node, vmid, config):
    props = pve_mirror.config_properties(config, ("ostype", "agent", "lock", "template", "name"))
    if ("lock" in props or props.get("template") == "1" or props.get("ostype") != "l26"
            or not pve_mirror.agent_enabled(props.get("agent")) or not pve_mirror.qemu_running(vmid)):
        return None
    # Bind the opt-in to a local QEMU process, including its start time.
    pid = (Path(pve_mirror.QEMU_RUN_DIR) / f"{vmid}.pid").read_text().strip()
    if not pid.isdecimal() or int(pid) <= 1:
        return None
    stat = (Path(pve_mirror.PROC_DIR) / pid / "stat").read_bytes()
    ticks = stat.rsplit(b") ", 1)[-1].split()[19]
    if not ticks.isdigit():
        return None
    identity = hashlib.sha256(f"{node}:{vmid}:{pid}:{config}".encode() + b":" + ticks).hexdigest()
    name = props.get("name", "")
    return {"vmid": vmid, "name": name if re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", name) else "",
            "os": "Linux", "identity": identity}


def choices(ctx):
    targets = []
    for vmid, text in sorted(ctx.qemu_configs.items()):
        try:
            if 100 <= vmid <= 999999999 and (target := _target(ctx.node, vmid, text)):
                targets.append(target)
        except (IndexError, ValueError, OSError):
            continue  # VM stopped during discovery.
    return targets


def _matches(node, vmid, identity):
    config = (Path(pve_mirror.PVE_DIR) / "qemu-server" / f"{vmid}.conf").read_text(errors="replace")
    target = _target(node, vmid, config)
    return target and target["identity"] == identity


def _read(ctx, vmid, identity, command, output_bytes=16384):
    try:
        if not _matches(ctx.node, vmid, identity):
            return None
        raw = native.bounded_run(
            ["/usr/sbin/qm", "guest", "exec", str(vmid), "--timeout", "2", "--", *command],
            min(ctx._check_deadline, ctx._run_deadline), output_bytes=output_bytes)
        reply = json.loads(raw)
        if (not isinstance(reply, dict) or type(reply.get("exited")) is not int or reply["exited"] != 1
                or type(reply.get("exitcode")) is not int or reply["exitcode"] != 0
                or reply.get("out-truncated") or reply.get("signal") or reply.get("err-data")
                or not _matches(ctx.node, vmid, identity)):
            return None
        text = reply.get("out-data")
        if not isinstance(text, str) or not text.endswith("\n") or "\0" in text:
            return None
        return text
    except (OSError, ValueError, IndexError, RecursionError, native.ProbeError):
        return None


def network(ctx, check):
    command, parse, normal, observed, unknown = {
        TCP: (audit_lxc._SS, audit_lxc._tcp_listeners, "none", "lxcTcpWildcard", "lxcTcpWildcardUnknown"),
        NFT: (audit_lxc._NFT, audit_lxc._nft_input, "present", "lxcNftEmpty", "lxcNftUnknown"),
    }[check]

    def read(vmid, identity):
        data = _read(ctx, vmid, identity, command, output_bytes=131072)
        return parse(data) if data else unknown

    return audit_lxc.policy_summary(getattr(ctx, "vm_targets", {}), "qemu", read,
                                    (normal,), observed, unknown)


def lynis(ctx):
    targets = {vmid: identity for vmid, identity in getattr(ctx, "vm_targets", {}).items()
               if vmid in getattr(ctx, "vm_lynis", ())}
    if not targets:
        return None

    def read(vmid, identity):
        text = _read(ctx, vmid, identity, audit_lxc._LYNIS)
        return audit_lxc._report_counts(text) if text else "lxcUnreadable"

    return audit_lxc.lynis_summary(ctx, targets, "qemu", read)


def _release(ctx, vmid, identity):
    text = _read(ctx, vmid, identity, audit_lxc._RELEASE)
    if text:
        ids = re.findall(r"^ID=(.*)$", text, re.M)
        for system in ("debian", "ubuntu"):
            if ids in ([system], [f'"{system}"'], [f"'{system}'"]):
                return system, audit_lxc._version(text)


def _service_states(ctx, vmid, identity):
    text = _read(ctx, vmid, identity, audit_lxc._SERVICES, output_bytes=131072)
    states = audit_lxc._service_states(text) if text else None
    return states if isinstance(states, dict) else None


def services(ctx, check=FAILED):
    state = {FAILED: audit_lxc.FAILED, RESTART: audit_lxc.RESTART}[check]

    def reason(vmid, identity, row):
        # Cache only parsed states, scoped to this assessment and VM instance.
        states = ctx._once(f"vm:{vmid}:{identity}:services", lambda: _service_states(ctx, vmid, identity))
        return states.get(state, "lxcServiceUnknown") if states else "lxcServiceUnknown"
    return _evaluate(ctx, reason, "lxcServiceUnknown")


def oom_kills(ctx):
    def reason(vmid, identity, row):
        # Ask only for the kernel's cumulative counter for this boot.
        data = _read(ctx, vmid, identity, ("/bin/grep", "^oom_kill", "/proc/vmstat"))
        match = re.fullmatch(r"oom_kill ([0-9]{1,20})\n", data or "")
        if not match or int(match[1]) >= 2**64:
            return "lxcOomUnknown"
        return "lxcOomKilled" if int(match[1]) else None

    return _evaluate(ctx, reason, "lxcOomUnknown")


def release_support(ctx):
    def reason(vmid, identity, row):
        release = _release(ctx, vmid, identity)
        return audit_lxc._support(ctx, *release, row) if release else "lxcSupportUnknown"
    return _evaluate(ctx, reason, "lxcSupportUnknown")


def _evaluate(ctx, evaluate, unknown):
    targets = getattr(ctx, "vm_targets", {})
    if not targets:
        return None
    affected = []
    found = unread = 0
    for vmid, identity in targets.items():
        row = {"type": "qemu", "vmid": vmid, "guest_identity": identity}
        reason = evaluate(vmid, identity, row)
        if reason is None:
            continue
        if reason == unknown:
            unread += 1
            row.update(classification=audit_store.CLASS_UNVERIFIED, reason_key=reason)
        else:
            found += 1
            row.update(classification=audit_store.CLASS_WARNING, reason_key=reason)
        affected.append(row)
    return {"classification": audit_store.CLASS_WARNING if found else
            audit_store.CLASS_UNVERIFIED if unread else audit_store.CLASS_CONFORMANT,
            "summary_key": "result", "incomplete": bool(unread), "affected": affected,
            "summary_params": {"selected": ", ".join(map(str, sorted(targets))),
                               "found": found, "unread": unread}}
