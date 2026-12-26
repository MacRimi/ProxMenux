"""One assessment's explicit LXC selection. No guest commands at discovery time."""
from __future__ import annotations

import csv
from datetime import date
import hashlib
import re
import time

import audit_lxc_activity
import guest_exec
import native_app_discovery as native
import audit_store

CHECK = "guests.lxc_kernel_images"
DOCKER = "guests.lxc_privileged_docker"
PARTIAL = "guests.lxc_partial_packages"
SUPPORT = "guests.lxc_release_support"
CHECKS = frozenset((CHECK, DOCKER, PARTIAL, SUPPORT))
LIMIT = 8
_RELEASE = ("/bin/cat", "/etc/os-release")
_CALENDARS = {"debian": "/usr/share/distro-info/debian.csv",
              "ubuntu": "/usr/share/distro-info/ubuntu.csv"}
_PACKAGES = ("/usr/bin/dpkg-query", "-W", r"-f=${db:Status-Status} ${Package}\n")
_ROW = re.compile(r"(installed|not-installed|config-files|half-installed|unpacked|"
                  r"half-configured|triggers-awaited|triggers-pending) ([a-z0-9][a-z0-9+.-]{0,254})")


def _active(text):
    # Never derive eligibility or identity from a snapshot or pending section.
    return re.split(r"^\[", text, maxsplit=1, flags=re.M)[0]


def _target(node, vmid, text):
    config = _active(text)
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
        if (not isinstance(item, dict) or set(item) - {"tls"} != {"vmid", "identity"}
                or not isinstance(item.get("tls", False), bool)):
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
    text = raw.decode("utf-8")
    target = _target(node, vmid, text)
    if len(raw) > native.OUTPUT_BYTES or not target or target["identity"] != identity:
        raise native.ProbeError("changed")
    return target["os"], _active(text)


def privileged(config):
    # PVE defaults to privileged when the setting is absent. Avoid guessing
    # if an option is duplicated or its value cannot be read.
    flags = re.findall(r"^unprivileged:(.*)$", config, re.M)
    if not flags:
        return True
    if len(flags) == 1:
        flag = flags[0].strip().lower()
        if flag in ("0", "no", "false", "off"):
            return True
        if flag in ("1", "yes", "true", "on"):
            return False
    return None


def _packages(text, config):
    # A missing dpkg entry, partial line or unexpected output cannot count
    # as a clean CT. Leave all guest-provided text out of the report.
    found = {}
    dpkg = False
    if not text.endswith("\n"):
        raise native.ProbeError("invalid_data")
    for line in text[:-1].split("\n"):
        match = _ROW.fullmatch(line)
        if not match:
            raise native.ProbeError("invalid_data")
        status, package = match.groups()
        dpkg |= status == "installed" and package == "dpkg"
        if status in ("half-installed", "half-configured"):
            found[PARTIAL] = "lxcPartialPackages"
        if package.startswith("linux-image-") and not package.endswith(("-dbg", "-dbgsym")):
            if status == "installed":
                found.setdefault(CHECK, "lxcKernelImage")
            elif status not in ("not-installed", "config-files"):
                found[CHECK] = "lxcUnreadable"
        # A client, a Compose plugin or leftover configuration is not an engine.
        if package in ("docker.io", "docker-ce") and status not in ("not-installed", "config-files"):
            is_privileged = privileged(config)
            if is_privileged is None or (is_privileged and status != "installed"):
                found[DOCKER] = "lxcUnreadable"
            elif is_privileged:
                found.setdefault(DOCKER, "lxcPrivilegedDocker")
    if not dpkg:
        raise native.ProbeError("invalid_data")
    return found


def _version(release):
    # Accept only a single literal VERSION_ID. Never source the guest's file.
    values = re.findall(r"^VERSION_ID=(.*)$", release, re.M)
    if len(values) == 1:
        match = re.fullmatch(r"""(["']?)([0-9]{1,2}(?:\.[0-9]{2})?)\1""", values[0])
        if match:
            return match[2]
    return None


def _support(ctx, system, version, row):
    # Local distro-info-data only. Its eol is the standard support boundary,
    # not the end of Debian LTS/ELTS or Ubuntu Pro coverage.
    unknown = "lxcSupportUnknown"
    if not version:
        return unknown
    data = ctx.read(_CALENDARS[system], optional=True)
    try:
        calendar = csv.DictReader(data.splitlines(), strict=True)
        if not calendar.fieldnames or len(set(calendar.fieldnames)) != len(calendar.fieldnames):
            return unknown
        valid = (version, version + " LTS") if system == "ubuntu" else (version,)
        entry, = [item for item in calendar if item["version"] in valid]
        start = date.fromisoformat(entry["release"])
        end = date.fromisoformat(entry["eol"])
    except (csv.Error, ValueError, TypeError, KeyError):
        return unknown
    today = ctx._once("lxc:support-date", date.today)
    if start > today or end <= start:
        return unknown
    if (end - today).days > 90:
        return None
    row.update(release=f"{system.capitalize()} {version}", support_end=end.isoformat())
    return "lxcSupportEnded" if end < today else "lxcSupportSoon"


def _read(vmid, argv, deadline):
    # guest_exec matches pct's --keep-env. Drop the Monitor's environment
    # before the wrapper starts so no credentials are inherited by the CT.
    command = ["/usr/bin/env", "-i", *guest_exec.command(vmid, argv)]
    return native.bounded_run(command, deadline)


def _inspect(ctx, vmid, identity, observations):
    # Share the Monitor's local-CT, OCI, state and update-lock guards. Each
    # read has a 3 s / 64 KiB cap and shares the check's overall deadline.
    deadline = min(ctx._check_deadline, time.monotonic() + 8)
    run = native.bounded_run
    system, config = _verify(ctx.node, vmid, identity)
    # Refuse outstanding control tasks before the guard can reconcile them.
    with native._scan_reservation(vmid):
        native._guard(vmid, deadline, run)
        _verify(ctx.node, vmid, identity)
        release = _read(vmid, _RELEASE, deadline)
        if re.findall(r"^ID=(.*)$", release, re.M) not in ([system], [f'"{system}"'], [f"'{system}'"]):
            raise native.ProbeError("unsupported_guest")
        if str(vmid) in ctx.lxc_activity:
            _verify(ctx.node, vmid, identity)
            observations[str(vmid)] = audit_lxc_activity.sample(
                vmid, config, _read, vmid in ctx.lxc_tls, deadline)
        _verify(ctx.node, vmid, identity)
        try:
            found = _packages(_read(vmid, _PACKAGES, deadline), config)
        except (native.ProbeError, OSError, UnicodeError):
            # A broken package query need not hide a known release. Always
            # recheck the container identity before using either result.
            found = dict.fromkeys((CHECK, DOCKER, PARTIAL), "lxcUnreadable")
        native._guard(vmid, deadline, run)
        _verify(ctx.node, vmid, identity)
        found[SUPPORT] = (system, _version(release))
        return found


def _findings(ctx, vmid, identity):
    try:
        # Publish only after the final identity and state checks succeed.
        observations = {}
        findings = _inspect(ctx, vmid, identity, observations)
        ctx.lxc_activity.update(observations)
        return findings
    except (native.ProbeError, OSError, UnicodeError) as exc:
        # Only fixed codes reach the report. Never forward diagnostics.
        stopped = isinstance(exc, native.ProbeError) and str(exc) == "guest_stopped"
        return dict.fromkeys(CHECKS, "lxcStopped" if stopped else "lxcUnreadable")


def packages(ctx, check):
    targets = getattr(ctx, "lxc_targets", {})
    if not targets:
        return None
    affected = []
    found = unread = 0
    level = audit_store.CLASS_OBSERVATION if check == DOCKER else audit_store.CLASS_WARNING
    for vmid, identity in targets.items():
        # A single bounded read per selected guest for this assessment. Only
        # fixed codes and a validated OS version are kept, never raw output.
        results = ctx._once(f"lxc:{vmid}:packages", lambda: _findings(ctx, vmid, identity))
        reason = results.get(check) if results is not None else "lxcUnreadable"
        row = {"type": "lxc", "vmid": vmid, "guest_identity": identity}
        if check == SUPPORT:
            if isinstance(reason, tuple):
                reason = _support(ctx, *reason, row)
            elif reason == "lxcUnreadable":
                reason = "lxcSupportUnknown"
        if not reason:
            continue
        if reason in ("lxcStopped", "lxcUnreadable", "lxcSupportUnknown"):
            unread += 1
            row.update(classification=audit_store.CLASS_UNVERIFIED, reason_key=reason)
        else:
            found += 1
            row.update(classification=level, reason_key=reason)
        affected.append(row)
    return {"classification": level if found else
            audit_store.CLASS_UNVERIFIED if unread else audit_store.CLASS_CONFORMANT,
            "summary_key": "result", "incomplete": bool(unread), "affected": affected,
            "summary_params": {"selected": ", ".join(map(str, sorted(targets))),
                               "found": found, "unread": unread}}
