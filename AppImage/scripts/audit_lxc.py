"""One assessment's explicit LXC selection. No guest commands at discovery time."""
from __future__ import annotations

import hashlib
import re
import time

import guest_exec
import native_app_discovery as native
import audit_store

CHECK = "guests.lxc_kernel_images"
LIMIT = 8
_RELEASE = ("/bin/cat", "/etc/os-release")
_PACKAGES = ("/usr/bin/dpkg-query", "-W", r"-f=${db:Status-Status} ${Package}\n")
_ROW = re.compile(r"(installed|not-installed|config-files|half-installed|unpacked|"
                  r"half-configured|triggers-awaited|triggers-pending) ([a-z0-9][a-z0-9+.-]{0,254})")


def _target(node, vmid, text):
    # Never derive eligibility or identity from a snapshot or pending section.
    config = re.split(r"^\[", text, maxsplit=1, flags=re.M)[0]
    systems = re.findall(r"^ostype:[ \t]*(\S+)[ \t]*$", config, re.M)
    if (systems not in (["debian"], ["ubuntu"]) or
            re.search(r"^(?:template:[ \t]*1\b|lock:|entrypoint:|lxc\.environment\.runtime:|"
                      r"#.*proxmenux-instance=)", config, re.M)):
        return None
    name = re.search(r"^hostname:[ \t]*([a-zA-Z0-9.-]{1,253})[ \t]*$", config, re.M)
    identity = hashlib.sha256(f"{node}\0{vmid}\0{config}".encode()).hexdigest()
    return {"vmid": vmid, "name": name[1] if name else "", "os": systems[0], "identity": identity}


def choices(ctx):
    return [target for vmid, text in sorted(ctx.lxc_configs.items())
            if 100 <= vmid <= 999999999 and (target := _target(ctx.node, vmid, text))]


def selection(items, profile, areas):
    """Validate the request before starting a worker. No 'all' or saved choices."""
    if (profile not in ("full", "diagnostic") or (areas is not None and "guests" not in areas)
            or not isinstance(items, list) or not 1 <= len(items) <= LIMIT):
        raise ValueError
    selected = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {"vmid", "identity"}:
            raise ValueError
        vmid, identity = item["vmid"], item["identity"]
        if (type(vmid) is not int or not 100 <= vmid <= 999999999 or vmid in selected
                or not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{64}", identity)):
            raise ValueError
        selected[vmid] = identity
    return selected


def _verify(node, vmid, identity):
    with (native.LOCAL_CONFIG / f"{vmid}.conf").open("rb") as source:
        raw = source.read(native.OUTPUT_BYTES + 1)
    target = _target(node, vmid, raw.decode("utf-8"))
    if len(raw) > native.OUTPUT_BYTES or not target or target["identity"] != identity:
        raise native.ProbeError("changed")
    return target["os"]


def _has_kernel(text):
    # A missing dpkg entry, partial line or unexpected output cannot count
    # as a clean CT. Leave all guest-provided text out of the report.
    found = dpkg = False
    if not text.endswith("\n"):
        raise native.ProbeError("invalid_data")
    for line in text[:-1].split("\n"):
        match = _ROW.fullmatch(line)
        if not match:
            raise native.ProbeError("invalid_data")
        status, package = match.groups()
        dpkg |= status == "installed" and package == "dpkg"
        if package.startswith("linux-image-") and not package.endswith(("-dbg", "-dbgsym")):
            if status == "installed":
                found = True
            elif status not in ("not-installed", "config-files"):
                raise native.ProbeError("partial_package")
    if not dpkg:
        raise native.ProbeError("invalid_data")
    return found


def _read(vmid, argv, deadline):
    # guest_exec matches pct's --keep-env. Drop the Monitor's environment
    # before the wrapper starts so no credentials are inherited by the CT.
    command = ["/usr/bin/env", "-i", *guest_exec.command(vmid, argv)]
    return native.bounded_run(command, deadline)


def _inspect(ctx, vmid, identity):
    # Share the Monitor's local-CT, OCI, state and update-lock guards. Each
    # read has a 3 s / 64 KiB cap and shares the check's overall deadline.
    deadline = min(ctx._check_deadline, time.monotonic() + 8)
    run = native.bounded_run
    system = _verify(ctx.node, vmid, identity)
    # Refuse outstanding control tasks before the guard can reconcile them.
    with native._scan_reservation(vmid):
        native._guard(vmid, deadline, run)
        _verify(ctx.node, vmid, identity)
        release = _read(vmid, _RELEASE, deadline)
        if re.findall(r"^ID=(.*)$", release, re.M) not in ([system], [f'"{system}"'], [f"'{system}'"]):
            raise native.ProbeError("unsupported_guest")
        _verify(ctx.node, vmid, identity)
        found = _has_kernel(_read(vmid, _PACKAGES, deadline))
        native._guard(vmid, deadline, run)
        _verify(ctx.node, vmid, identity)
        return found


def kernel_images(ctx):
    targets = getattr(ctx, "lxc_targets", {})
    if not targets:
        return None
    affected = []
    warnings = unread = 0
    for vmid, identity in targets.items():
        ctx.source(f"lxc:{vmid}:kernel-images")
        row = {"type": "lxc", "vmid": vmid, "guest_identity": identity}
        try:
            if not _inspect(ctx, vmid, identity):
                continue
            warnings += 1
            row.update(classification=audit_store.CLASS_WARNING, reason_key="lxcKernelImage")
        except (native.ProbeError, OSError, UnicodeError) as exc:
            # Only fixed codes reach the report. Never forward diagnostics.
            unread += 1
            stopped = isinstance(exc, native.ProbeError) and str(exc) == "guest_stopped"
            row.update(classification=audit_store.CLASS_UNVERIFIED,
                       reason_key="lxcStopped" if stopped else "lxcUnreadable")
        affected.append(row)
    return {"classification": audit_store.CLASS_WARNING if warnings else
            audit_store.CLASS_UNVERIFIED if unread else audit_store.CLASS_CONFORMANT,
            "summary_key": "result", "incomplete": bool(unread), "affected": affected,
            "summary_params": {"selected": ", ".join(map(str, sorted(targets))),
                               "found": warnings, "unread": unread}}
