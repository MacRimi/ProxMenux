"""One assessment's explicit LXC selection. No guest commands at discovery time."""
from __future__ import annotations

import csv
from datetime import date
import hashlib
import ipaddress
import json
import re
import time
from pathlib import Path

import audit_lxc_activity
import guest_exec
import native_app_discovery as native
import audit_store

CHECK = "guests.lxc_kernel_images"
DOCKER = "guests.lxc_privileged_docker"
PARTIAL = "guests.lxc_partial_packages"
SUPPORT = "guests.lxc_release_support"
CHECKS = frozenset((CHECK, DOCKER, PARTIAL, SUPPORT))
SSH = "guests.lxc_ssh_root"
SSH_FAILURES = "guests.lxc_ssh_failures"
CHECKS |= {SSH, SSH_FAILURES}
_SSHD = ("/usr/sbin/sshd", "-T")
TCP = "guests.lxc_wildcard_tcp"
CHECKS |= {TCP}
_SS = ("/usr/bin/ss", "-ltnO")
EMPTY = "guests.lxc_empty_passwords"
CHECKS |= {EMPTY}
# passwd -Sa emits statuses, not password material. Reduce them inside the
# guest, including the exit status, so no account names leave it.
_EMPTY = ("/usr/bin/awk", r"""
BEGIN {
    cmd = "LC_ALL=C /usr/bin/passwd -Sa 2>/dev/null"
    while ((rc = (cmd | getline)) > 0) {
        if (NF != 7 || $2 !~ /^(P|L|NP)$/) invalid = 1
        if ($1 == "root") roots++
        if ($2 == "NP") empty++
    }
    if (close(cmd) != 0 || rc != 0 || invalid || roots != 1) exit 1
    print empty + 0
}""")
NFT = "guests.lxc_nft_input"
CHECKS |= {NFT}
_NFT = ("/usr/sbin/nft", "-j", "list", "ruleset")
FAILED = "guests.lxc_failed_services"
RESTART = "guests.lxc_restart_attempts"
CHECKS |= {FAILED, RESTART}
_SERVICES = ("/usr/bin/systemctl", "show", "--no-pager",
             "--property=ActiveState,SubState,Result,NRestarts", "*.service")
OOM = "guests.lxc_oom_kills"
CHECKS |= {OOM}
KEYS = "guests.lxc_root_keys"
SUDO = "guests.lxc_sudo_tags"
CHECKS |= {KEYS, SUDO}
_CGROUP = Path("/sys/fs/cgroup/lxc")
LIMIT = 8
# Whichever selected check runs first pays the shared inventory of every target.
BUDGET = 60
_RELEASE = ("/bin/cat", "/etc/os-release")
_CALENDARS = {"debian": "/usr/share/distro-info/debian.csv",
              "ubuntu": "/usr/share/distro-info/ubuntu.csv"}
_PACKAGES = ("/usr/bin/dpkg-query", "-W", r"-f=${db:Status-Status} ${Package}\n")
FAIL2BAN = "guests.lxc_fail2ban"
CHECKS |= {FAIL2BAN}
_SERVICE = ("/usr/bin/systemctl", "show", "--no-pager",
            "--property=LoadState,ActiveState,SubState", "fail2ban.service")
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


def selection(items, profile, areas, *, options=("tls", "access")):
    """Validate the request before starting a worker. No 'all' or saved choices."""
    if (profile not in ("full", "diagnostic", "guests") or (areas is not None and "guests" not in areas)
            or not isinstance(items, list) or not 1 <= len(items) <= LIMIT):
        raise ValueError
    selected = {}
    for item in items:
        if (not isinstance(item, dict) or set(item).difference(options) != {"vmid", "identity"}
                or any(not isinstance(item.get(key, False), bool) for key in options)):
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
    found = {FAIL2BAN: "absent", SSH_FAILURES: "absent"}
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
        if package == "systemd" and status == "installed":
            found[FAILED] = found[RESTART] = "installed"
        if package == "fail2ban" and status not in ("not-installed", "config-files"):
            found[FAIL2BAN] = "installed" if status == "installed" else "lxcUnreadable"
        if package == "openssh-server" and status not in ("not-installed", "config-files"):
            found[SSH] = found[SSH_FAILURES] = "installed" if status == "installed" else "lxcUnreadable"
        if package == "iproute2" and status not in ("not-installed", "config-files"):
            found[TCP] = "installed" if status == "installed" else "lxcUnreadable"
        if package == "passwd" and status not in ("not-installed", "config-files"):
            found[EMPTY] = "installed" if status == "installed" else "lxcUnreadable"
        if package == "nftables" and status not in ("not-installed", "config-files"):
            found[NFT] = "installed" if status == "installed" else "lxcUnreadable"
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


def _oom_kills(vmid):
    # The host's hierarchical cgroup v2 counter includes child services.
    # An allocation failure ("oom") alone is not evidence of a killed task.
    try:
        with (_CGROUP / str(vmid) / "memory.events").open("rb") as source:
            data = source.read(4097)
    except OSError:
        return "lxcOomUnknown"
    rows = [line for line in data.splitlines() if line.startswith(b"oom_kill ")]
    if (len(data) > 4096 or not data.endswith(b"\n") or len(rows) != 1
            or not re.fullmatch(rb"oom_kill [0-9]{1,20}", rows[0])):
        return "lxcOomUnknown"
    return "lxcOomKilled" if int(rows[0].split()[1]) else None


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
            found = dict.fromkeys((CHECK, DOCKER, PARTIAL, SSH, SSH_FAILURES, TCP, EMPTY, NFT,
                                   FAILED, RESTART, FAIL2BAN), "lxcUnreadable")
        found[OOM] = _oom_kills(vmid)
        _probes(ctx, vmid, identity, found, min(ctx._check_deadline, time.monotonic() + 12))
        native._guard(vmid, min(ctx._check_deadline, time.monotonic() + 8), run)
        _verify(ctx.node, vmid, identity)
        found[SUPPORT] = (system, _version(release))
        return found


def _probe(ctx, vmid, identity, argv, parse, deadline, failure="lxcUnreadable"):
    # Neither the raw output nor diagnostic messages enter the audit cache.
    try:
        _verify(ctx.node, vmid, identity)
        return parse(_read(vmid, argv, deadline))
    except (native.ProbeError, OSError, UnicodeError):
        return failure


def _probes(ctx, vmid, identity, found, deadline):
    # Fixed reads inside the inventory's reservation and guards, so each one
    # costs a single attach. A failed probe leaves only its own check unverified.
    for check, argv, parse in ((SSH, _SSHD, _ssh_root), (TCP, _SS, _tcp_listeners),
                               (EMPTY, _EMPTY, _password_count), (NFT, _NFT, _nft_input)):
        if found.get(check) == "installed":
            found[check] = _probe(ctx, vmid, identity, argv, parse, deadline)
    if vmid in getattr(ctx, "access_targets", ()):
        found[KEYS], found[SUDO] = _probe(ctx, vmid, identity, _ACCESS, access_states, deadline,
                                         ("unknown", "unknown"))
    if found.get(FAILED) == "installed":
        found[FAILED] = found[RESTART] = _probe(ctx, vmid, identity, _SERVICES, _service_states,
                                                deadline, "lxcServiceUnknown")
    if found[FAIL2BAN] == "installed":
        found[FAIL2BAN] = _probe(ctx, vmid, identity, _SERVICE,
                                 lambda data: _fail2ban_unit(ctx, vmid, identity, data, deadline), deadline)
    found[LYNIS] = _probe(ctx, vmid, identity, _LYNIS, _report_counts, deadline)
    if found.get(SSH_FAILURES) == "installed":
        found[SSH_FAILURES] = _probe(ctx, vmid, identity, _SSH_FAILURES, _ssh_counts, deadline)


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


def _service_states(text):
    # A fixed unit glob, no shell and no guest-provided names in the report.
    # An empty or partial reply must not be interpreted as a healthy system.
    if not text.endswith("\n"):
        return "lxcServiceUnknown"
    failed = restarting = incomplete = False
    for block in text[:-1].split("\n\n"):
        fields = {}
        for row in block.split("\n"):
            key, _, value = row.partition("=")
            if (key in fields or key not in ("ActiveState", "SubState", "Result", "NRestarts")
                    or not re.fullmatch(r"[a-z0-9-]{1,64}", value)):
                return "lxcServiceUnknown"
            fields[key] = value
        active = fields.get("ActiveState")
        if active not in ("active", "failed", "inactive", "activating", "deactivating",
                          "reloading", "refreshing", "maintenance"):
            return "lxcServiceUnknown"
        failed |= active == "failed"
        # Older systemd versions may omit restart properties. A missing
        # counter does not invalidate independent ActiveState evidence.
        if len(fields) != 4 or not re.fullmatch(r"[0-9]{1,10}", fields["NRestarts"]):
            incomplete = True
            continue
        # A long-running service can retain a large historical restart count.
        # Require a current retry AND a failure in the very same record.
        if active == "activating" and fields["SubState"] in ("auto-restart", "auto-restart-queued"):
            if fields["Result"] in ("exit-code", "signal", "core-dump", "timeout",
                                    "watchdog", "oom-kill", "resources", "protocol"):
                restarting |= int(fields["NRestarts"]) >= 3
            elif fields["Result"] != "success":
                incomplete = True
    # One verified hit suffices for presence, even if a different unit
    # did not expose a counter. Absence needs complete evidence.
    retry = "lxcServiceUnknown" if incomplete else None
    return {FAILED: "lxcServiceFailed" if failed else None,
            RESTART: "lxcRestartAttempts" if restarting else retry}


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
        if check in (FAILED, RESTART) and reason not in ("lxcStopped", "lxcUnreadable"):
            reason = reason[check] if isinstance(reason, dict) else "lxcServiceUnknown"
        if not reason:
            continue
        if reason in ("lxcStopped", "lxcUnreadable", "lxcSupportUnknown", "lxcOomUnknown",
                      "lxcServiceUnknown"):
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


LYNIS = "guests.lxc_lynis_report"
CHECKS |= {LYNIS}
# Reduce the report inside the guest. Even a warning can include account names,
# addresses or paths. No guest text is interpreted on the host.
_LYNIS = ("/usr/bin/perl", "-T", "-e", r"""
use strict;
use Fcntl qw(O_RDONLY O_NOFOLLOW O_NONBLOCK);
my $path = '/var/log/lynis-report.dat';
exit 1 if -l '/var' || -l '/var/log';
my $fh;
unless (sysopen($fh, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)) {
    if ($!{ENOENT}) { print "absent\n"; exit 0 }
    exit 1;
}
my @before = stat $fh;
exit 1 unless -f _ && $before[7] > 0 && $before[7] <= 4194304;
my $data;
my $n = sysread($fh, $data, $before[7] + 1);
my @after = lstat $path;
exit 1 unless defined $n && $n == $before[7] && @after &&
    "@before[0,1,7,9,10]" eq "@after[0,1,7,9,10]";
exit 1 if $data =~ /\0/ || $data !~ /\n\z/;
my %fields;
my $warnings = 0;
for (split /\n/, $data) {
    if (/^(hardening_index|lynis_tests_done|finish)=(.*)$/) {
        exit 1 if exists $fields{$1};
        $fields{$1} = $2;
    }
    if (/^warning\[\]/) {
        exit 1 unless /^warning\[\]=.+/;
        $warnings++;
    }
}
exit 1 unless $fields{finish} eq "true" && $fields{lynis_tests_done} =~ /^[1-9][0-9]{0,6}$/
    && $fields{hardening_index} =~ /^[0-9]{1,3}$/;
print "$before[9] $fields{hardening_index} $warnings\n";
""")


def _report_counts(data):
    if data == "absent\n":
        return "absent"
    match = re.fullmatch(r"([1-9][0-9]{0,10}) ([0-9]{1,3}) ([0-9]{1,6})\n", data)
    if not match or int(match[2]) > 100 or int(match[1]) > time.time() + 300:
        return "lxcUnreadable"
    return tuple(map(int, match.groups()))


def lynis(ctx):
    targets = getattr(ctx, "lxc_targets", {})
    if not targets:
        return None

    def read(vmid, identity):
        results = ctx._once(f"lxc:{vmid}:packages", lambda: _findings(ctx, vmid, identity))
        return results.get(LYNIS, "lxcUnreadable") if results is not None else "lxcUnreadable"

    return lynis_summary(ctx, targets, "lxc", read)


def lynis_summary(ctx, targets, guest_type, read):
    """Apply the same freshness and warning rules to LXC and VM snapshots."""
    reports, affected = [], []
    found = unread = absent = 0
    for vmid, identity in sorted(targets.items()):
        state = read(vmid, identity)
        reason = "lxcStopped" if state == "lxcStopped" else "lxcLynisUnknown"
        level = audit_store.CLASS_UNVERIFIED
        if isinstance(state, tuple):
            stamp, score, warnings = state
            days = max(0, int((time.time() - stamp) / 86400))
            reports.append(f"{vmid} ({score}/{warnings}/{days})")
            if days >= ctx.policy.threshold("lynis_report_days"):
                reason = "lxcLynisOld"
            elif warnings:
                reason, level = "lxcLynisWarnings", audit_store.CLASS_WARNING
            else:
                continue
        elif state == "absent":
            absent += 1
            reason = "lxcLynisMissing"
        if level == audit_store.CLASS_WARNING:
            found += 1
        else:
            unread += 1
        affected.append({"type": guest_type, "vmid": vmid, "guest_identity": identity,
                         "classification": level, "reason_key": reason})
    if absent == len(targets):
        return None
    return {"classification": audit_store.CLASS_WARNING if found else
            audit_store.CLASS_UNVERIFIED if unread else audit_store.CLASS_CONFORMANT,
            "summary_key": "result", "incomplete": bool(unread), "affected": affected,
            "summary_params": {"selected": ", ".join(map(str, sorted(targets))),
                               "reports": ", ".join(reports) or "—", "found": found, "unread": unread}}


def _jail_counts(text):
    return _parse_bans(text, None)


def banned_addresses(text, jails=None):
    # For the administrator's live view only. Never include these in an audit.
    # Publish only a fully validated sample, never the prefix of a bad one.
    rows = []
    if _parse_bans(text, rows) is None:
        return None
    if jails is not None:
        jails.extend(rows)
    return sorted({address for row in rows for address in row["bans"]})


def _parse_bans(text, rows):
    # The client prints a list of single-entry dictionaries, not JSON.
    # Accept only that flat format. Never evaluate guest text, invoke a
    # command with a returned name, or keep names/addresses in the report.
    if text == "[]\n":
        return (0, 0)
    if not text.startswith("[{") or not text.endswith("}]\n"):
        return None
    names = set()
    bans = 0
    for jail in text[2:-3].split("}, {"):
        match = re.fullmatch(r"'([a-zA-Z0-9._-]{1,128})': \[(.*)\]", jail)
        if not match or match[1] in names:
            return None
        names.add(match[1])
        seen = set()
        if match[2]:
            for address in match[2].split(", "):
                if not re.fullmatch(r"'[0-9a-fA-F.:/]{1,49}'", address):
                    return None
                try:
                    network = ipaddress.ip_network(address[1:-1])
                except ValueError:
                    return None
                if network in seen:
                    return None
                seen.add(network)
                bans += 1
        if rows is not None:
            addresses = sorted(str(net.network_address if net.prefixlen == net.max_prefixlen else net)
                               for net in seen)
            rows.append({"name": match[1], "bans": addresses})
    return (len(names), bans)


def _ssh_root(data):
    # -T expands Include and defaults, without simulating a client for Match.
    lines = [line for line in data.split("\n") if line.lstrip().lower().startswith("permitrootlogin")]
    if len(lines) != 1 or not data.endswith("\n"):
        return "lxcUnreadable"
    return {"permitrootlogin no": "disabled", "permitrootlogin yes": "lxcSshRootYes",
            "permitrootlogin without-password": "restricted", "permitrootlogin prohibit-password": "restricted",
            "permitrootlogin forced-commands-only": "restricted"}.get(lines[0], "lxcUnreadable")


# Count failure messages in journal entries tagged as OpenSSH. PAM diagnostics and
# invalid-user notices can accompany the same attempt. Do not copy any of
# those messages, names or addresses to the Monitor, even on failure.
_SSH_FAILURES = ("/usr/bin/perl", "-T", "-e", r"""
use strict;
%ENV = (PATH => '/usr/bin:/bin', LC_ALL => 'C');
open STDERR, '>', '/dev/null' or exit 1;
my @journal = ('/usr/bin/journalctl', '--boot=0', '--no-pager', '--quiet');
open my $fh, '-|', @journal, '--since=-24h', '--until=now', '--reverse', '--lines=201',
    '--output=export', '--output-fields=MESSAGE', '-t', 'sshd', '-t', 'sshd-session',
    '-t', 'sshd-auth' or exit 1;
my $data = '';
while (1) {
    my $n = sysread $fh, $data, 16384, length $data;
    exit 1 unless defined $n && length($data) <= 1048576;
    last unless $n;
}
close $fh or exit 1;
if (!length $data) {
    # An empty selection means nothing unless the journal itself is readable.
    open my $boot, '-|', @journal, '--lines=1', '--output=cat', '--output-fields=_BOOT_ID' or exit 1;
    my $id = <$boot>;
    exit 1 unless close($boot) && defined $id && $id =~ /^[0-9a-f]{32}\n\z/;
    print "0 0\n";
    exit 0;
}
exit 1 unless $data =~ /\n\n\z/;
my ($failed, $seen) = (0, 0);
for my $record (split /\n\n/, $data) {
    my @fields = split /\n/, $record;
    # Binary export fields have no '='. Never split their payload into log lines.
    exit 1 if grep { !/^[A-Z_0-9]+=.+/ } @fields;
    my @messages = grep { /^MESSAGE=/ } @fields;
    exit 1 unless @messages == 1 && (grep { /^__CURSOR=/ } @fields) == 1;
    exit 1 if ++$seen > 201;
    next if $seen > 200;  # The extra record only signals a limited sample.
    $failed++ if $messages[0] =~ m{^MESSAGE=Failed (?:password|publickey|keyboard-interactive(?:/pam)?|hostbased|gssapi-with-mic) for };
}
exit 1 unless $seen;
print "$failed $seen\n";
""")


def _ssh_counts(data):
    match = re.fullmatch(r"(0|[1-9][0-9]{0,2}) (0|[1-9][0-9]{0,2})\n", data)
    if not match or int(match[2]) > 201 or int(match[1]) > min(200, int(match[2])):
        return "lxcUnreadable"
    return tuple(map(int, match.groups()))


def ssh_failures(ctx):
    def read(vmid, identity):
        results = ctx._once(f"lxc:{vmid}:packages", lambda: _findings(ctx, vmid, identity))
        return results.get(SSH_FAILURES) if results is not None else None

    return ssh_failure_summary(getattr(ctx, "lxc_targets", {}), "lxc", read)


def ssh_failure_summary(targets, kind, read):
    selected, counts, affected = [], [], []
    unread = found = 0
    for vmid, identity in sorted(targets.items()):
        state = read(vmid, identity)
        if state == "absent":
            continue
        selected.append(str(vmid))
        level = audit_store.CLASS_UNVERIFIED
        reason = "lxcStopped" if state == "lxcStopped" else "lxcSshJournalUnknown"
        partial = True
        if state == (0, 0):
            reason = "lxcSshNoEntries"
        elif isinstance(state, tuple):
            failed, seen = state
            counts.append(f"{vmid} ({failed}/{min(seen, 200)})")
            # Failures in a limited sample are proven; only their absence is not.
            partial = seen > 200
            if failed:
                found += 1
                level, reason = audit_store.CLASS_OBSERVATION, "lxcSshFailures"
            elif partial:
                reason = "lxcSshLimited"
            else:
                continue
        unread += partial
        affected.append({"type": kind, "vmid": vmid, "guest_identity": identity,
                         "classification": level, "reason_key": reason})
    if not selected:
        return None
    return {"classification": audit_store.CLASS_OBSERVATION if found else
            audit_store.CLASS_UNVERIFIED if unread else audit_store.CLASS_CONFORMANT,
            "summary_key": "result", "incomplete": bool(unread), "affected": affected,
            "summary_params": {"selected": ", ".join(selected), "counts": ", ".join(counts) or "—",
                               "found": found if counts else "—", "unread": unread}}


def _tcp_listeners(data):
    # Keep the header so an empty/failed read is distinct from zero sockets.
    # Inspect the local endpoint only. Never return addresses or port numbers.
    lines = data.split("\n")
    # iproute2 before 6.15 prints "Peer Address:PortProcess" without a space.
    if not data.endswith("\n") or not re.fullmatch(
            r"State +Recv-Q +Send-Q +Local Address:Port +Peer Address:Port *(?:Process)? *", lines[0]):
        return "lxcUnreadable"
    wildcard = ambiguous = False
    for line in lines[1:-1]:
        fields = line.split()
        if (len(fields) != 5 or fields[0] != "LISTEN"
                or not all(re.fullmatch(r"[0-9]{1,10}", q) for q in fields[1:3])):
            return "lxcUnreadable"
        address, _, port = fields[3].rpartition(":")
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
            return "lxcUnreadable"
        # A device-bound unspecified address is not evidence of an
        # all-interface bind. Loopback or specific addresses never are.
        address, _, device = address.partition("%")
        if address != "*":
            try:
                ip = ipaddress.ip_address(address[1:-1] if address.startswith("[") and address.endswith("]") else address)
            except ValueError:
                return "lxcUnreadable"
            if not ip.is_unspecified:
                continue
        if device:
            ambiguous = True
        else:
            wildcard = True
    if wildcard:
        return "lxcTcpWildcard"
    return "lxcUnreadable" if ambiguous else "none"


def wildcard_tcp(ctx):
    return _policy(ctx, TCP, ("none",), "lxcTcpWildcard", "lxcTcpWildcardUnknown")


def _password_count(data):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})\n", data):
        return "lxcUnreadable"
    return "none" if data == "0\n" else "lxcEmptyPassword"


def empty_passwords(ctx):
    return _policy(ctx, EMPTY, ("none",), "lxcEmptyPassword", "lxcEmptyPasswordUnknown")


def _nft_input(data):
    # Read only structural evidence. A rule can be a counter or an accept
    # verdict, so its presence says nothing about effective protection.
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        return "lxcUnreadable"
    entries = doc.get("nftables") if isinstance(doc, dict) else None
    if (not isinstance(entries, list) or not entries or not isinstance(entries[0], dict)
            or not isinstance(entries[0].get("metainfo"), dict)
            or entries[0]["metainfo"].get("json_schema_version") != 1):
        return "lxcUnreadable"
    inputs, rules = set(), set()
    drop = False
    for entry in entries[1:]:
        if not isinstance(entry, dict) or len(entry) != 1:
            return "lxcUnreadable"
        kind, obj = next(iter(entry.items()))
        if not isinstance(obj, dict):
            return "lxcUnreadable"
        if kind not in ("chain", "rule"):
            continue
        key = (obj.get("family"), obj.get("table"), obj.get("name" if kind == "chain" else "chain"))
        if not all(isinstance(part, str) and part for part in key):
            return "lxcUnreadable"
        if key[0] not in ("ip", "ip6", "inet"):
            continue
        if kind == "rule":
            if not isinstance(obj.get("expr"), list) or not obj["expr"]:
                return "lxcUnreadable"
            rules.add(key)
        elif obj.get("hook") == "input":
            if obj.get("type") == "nat":
                continue
            if obj.get("type") != "filter" or obj.get("policy") not in ("accept", "drop"):
                return "lxcUnreadable"
            drop |= obj["policy"] == "drop"
            inputs.add(key)
    return "present" if drop or inputs & rules else "lxcNftEmpty"


def ssh_root(ctx):
    return _policy(ctx, SSH, ("absent", "disabled", "restricted"),
                   "lxcSshRootYes", "lxcSshUnknown")


def nft_input(ctx):
    return _policy(ctx, NFT, ("present",), "lxcNftEmpty", "lxcNftUnknown")


# Only two status codes leave the guest. Do not follow includes or
# resolve effective login rights. Limit both file count and total input.
_ACCESS = ("/usr/bin/perl", "-T", "-e", r"""
use strict;
use Fcntl qw(O_RDONLY O_NOFOLLOW O_NONBLOCK);
alarm 2;
my $remaining = 524288;
sub content {
    my ($path) = @_;
    my @pre = lstat $path;
    return '' if !@pre && $!{ENOENT};
    die unless @pre && -f _ && $pre[7] <= $remaining;
    sysopen(my $fh, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die;
    my $n = sysread($fh, my $data, $pre[7]+1);
    my @now = stat $fh;
    die unless defined $n && $n == $pre[7] && @now &&
        "@pre[0,1,7,9,10]" eq "@now[0,1,7,9,10]" && $data !~ /\0/;
    $remaining -= $n;
    return $data;
}
my $keys = eval {
    die if -l '/root' || -l '/root/.ssh';
    content('/root/.ssh/authorized_keys') =~ /^[ \t]*[^#\s]/m ? 1 : 0;
};
my $sudo = eval {
    die if -l '/etc' || -l '/etc/sudoers.d';
    my @files = ('/etc/sudoers');
    my @dir = lstat '/etc/sudoers.d';
    die if !@dir && !$!{ENOENT};
    if (@dir) {
        opendir(my $dir, '/etc/sudoers.d') or die;
        my $entries = 0;
        while (defined(my $name = readdir $dir)) {
            die if ++$entries > 256;
            next if $name =~ /\.|~\z/;
            die if @files > 64;
            push @files, '/etc/sudoers.d/' . $name;
        }
    }
    my $matched = 0;
    for my $file (@files) {
        my $data = content($file);
        $matched = 1 if $data =~ /^(?:[^#\n]|#-?\d)*\bNOPASSWD[ \t]*:/m;
    }
    $matched;
};
print (($keys // '?'), "\n", ($sudo // '?'), "\n");
""")


def access_states(text):
    if not re.fullmatch(r"[01?]\n[01?]\n", text or ""):
        return "unknown", "unknown"
    return tuple(text.splitlines())


def access_summary(ctx, *, vm_read=None, sudo=False):
    if not getattr(ctx, "access_targets", None):
        return None
    targets = ctx.vm_targets if vm_read else ctx.lxc_targets
    opted = {k: v for k, v in targets.items() if k in ctx.access_targets}

    def read(vmid, identity):
        if vm_read:
            values = ctx._once(f"vm:{vmid}:{identity}:access", lambda: access_states(
                vm_read(ctx, vmid, identity, _ACCESS, output_bytes=1024)))
            value = values[int(sudo)] if values else "unknown"
        else:
            result = ctx._once(f"lxc:{vmid}:packages", lambda: _findings(ctx, vmid, identity))
            value = (result or {}).get(SUDO if sudo else KEYS)
        return observed if value == "1" else "none" if value == "0" else value

    observed, unknown = ("sudoTag", "sudoTagUnknown") if sudo else ("rootKeys", "rootKeysUnknown")
    return policy_summary(opted, "qemu" if vm_read else "lxc", read, ("none",), observed, unknown)


def _policy(ctx, check, normal, observation, unknown):
    def read(vmid, identity):
        results = ctx._once(f"lxc:{vmid}:packages", lambda: _findings(ctx, vmid, identity))
        return results.get(check, "absent") if results is not None else "lxcUnreadable"

    return policy_summary(getattr(ctx, "lxc_targets", {}), "lxc", read, normal, observation, unknown)


def policy_summary(targets, guest_type, read, normal, observation, unknown):
    if not targets:
        return None
    groups = {name: [] for name in normal}
    affected = []
    found = unread = 0
    for vmid, identity in sorted(targets.items()):
        state = read(vmid, identity)
        if state in groups:
            groups[state].append(str(vmid))
            continue
        if state == observation:
            found += 1
            level = audit_store.CLASS_OBSERVATION
        else:
            unread += 1
            level = audit_store.CLASS_UNVERIFIED
            if state != "lxcStopped":
                state = unknown
        affected.append({"type": guest_type, "vmid": vmid, "guest_identity": identity,
                         "classification": level, "reason_key": state})
    return {"classification": audit_store.CLASS_OBSERVATION if found else
            audit_store.CLASS_UNVERIFIED if unread else audit_store.CLASS_CONFORMANT,
            "summary_key": "result", "incomplete": bool(unread), "affected": affected,
            "summary_params": {"selected": ", ".join(map(str, sorted(targets))),
                               **{k: ", ".join(v) or "—" for k, v in groups.items()},
                               "found": found, "unread": unread}}


def _fail2ban_unit(ctx, vmid, identity, data, deadline):
    return fail2ban_state(data, lambda: _probe(
        ctx, vmid, identity, ("/usr/bin/fail2ban-client", "banned"), _jail_counts, deadline, None))


def fail2ban_state(data, read_counts):
    # systemctl show returns the same machine-readable fields even for an
    # inactive unit. Reject missing units, transitions and unexpected output.
    lines = data.split("\n")
    if data.endswith("\n") and sorted(lines[:-1]) == [
            "ActiveState=active", "LoadState=loaded", "SubState=running"]:
        counts = read_counts()
        return counts if counts is not None else "lxcFail2banCountsUnknown"
    if len(lines) == 4 and lines[-1] == "" and "LoadState=loaded" in lines:
        for active, sub, code in (("inactive", "dead", "lxcFail2banInactive"),
                                  ("failed", "failed", "lxcFail2banFailed")):
            if f"ActiveState={active}" in lines and f"SubState={sub}" in lines:
                return code
    return "lxcUnreadable"


def fail2ban(ctx):
    def read(vmid, identity):
        results = ctx._once(f"lxc:{vmid}:packages", lambda: _findings(ctx, vmid, identity))
        return (results or {}).get(FAIL2BAN)

    return fail2ban_summary(getattr(ctx, "lxc_targets", {}), "lxc", read)


def fail2ban_summary(targets, guest_type, read):
    if not targets:
        return None
    affected = []
    readings = []
    running, absent = [], []
    found = unread = 0
    for vmid, identity in sorted(targets.items()):
        state = read(vmid, identity)
        # Keep the affected list and its risk semantics unchanged. Only
        # normalized states and counts go into the per-guest view.
        reading = {"vmid": vmid, "classification": audit_store.CLASS_CONFORMANT}
        readings.append(reading)
        if state == "absent":
            reading["reason_key"] = "lxcFail2banAbsent"
            absent.append(str(vmid))
            continue
        if isinstance(state, tuple):
            reading.update(reason_key="lxcFail2banRunning", jails=state[0], bans=state[1])
            running.append(f"{vmid} ({state[0]}/{state[1]})")
            continue
        if state == "lxcFail2banCountsUnknown":
            running.append(f"{vmid} (?)")
        if state in ("lxcFail2banInactive", "lxcFail2banFailed"):
            found += 1
            level = audit_store.CLASS_OBSERVATION
        else:
            unread += 1
            level = audit_store.CLASS_UNVERIFIED
            if state not in ("lxcStopped", "lxcFail2banCountsUnknown"):
                state = "lxcFail2banUnknown"
        reading.update(reason_key=state, classification=level)
        affected.append({"type": guest_type, "vmid": vmid, "guest_identity": identity,
                         "classification": level, "reason_key": state})
    return {"classification": audit_store.CLASS_OBSERVATION if found else
            audit_store.CLASS_UNVERIFIED if unread else audit_store.CLASS_CONFORMANT,
            "evidence": json.dumps(readings),
            "summary_key": "counts", "incomplete": bool(unread), "affected": affected,
            "summary_params": {"selected": ", ".join(map(str, sorted(targets))),
                               "running": ", ".join(running) or "—", "absent": ", ".join(absent) or "—",
                               "found": found, "unread": unread}}
