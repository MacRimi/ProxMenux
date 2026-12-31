"""Fixed reads only for VMs explicitly selected for this assessment."""
import hashlib
import json
from pathlib import Path
import re

import audit_lxc
import audit_lxc_activity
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
TLS = "guests.vm_tls"
SSH_ROOT = "guests.vm_ssh_root"
SSH_FAILURES = "guests.vm_ssh_failures"
SHUTDOWN = "guests.vm_previous_shutdown"
EMPTY = "guests.vm_empty_passwords"
CHECKS = frozenset((SUPPORT, FAILED, RESTART, LYNIS, TCP, NFT, OOM, TLS, SSH_ROOT, SSH_FAILURES, SHUTDOWN, EMPTY))
KEYS = "guests.vm_root_keys"
SUDO = "guests.vm_sudo_tags"
CHECKS |= {KEYS, SUDO}


def selection(items, profile, areas):
    return audit_lxc.selection(items, profile, areas, options=("lynis_report", "tls", "ssh_root", "ssh_failures", "access"))


def _target(node, vmid, config, *, with_session=False):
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
    if with_session:
        session = hashlib.sha256(f"{node}:{vmid}:{pid}:".encode() + ticks).hexdigest()
        return {"identity": identity, "session": session}
    name = props.get("name", "")
    return {"vmid": vmid, "name": name if re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", name) else "",
            "os": "Linux", "identity": identity}


# Deliberately omit credentials, cloud-init, free-form arguments and comments.
_CONFIG_KEYS = re.compile(
    r"(?:(?:ide|scsi|sata|virtio|hostpci|usb|net|serial|parallel|virtiofs)[0-9]+|"
    r"efidisk0|tpmstate0|scsihw|vga|memory|balloon|cores|sockets|cpu|cpulimit|cpuunits|"
    r"vcpus|numa|onboot|startup|protection|agent|bios|boot|machine|hotplug|watchdog)")


def config_sample(node, vmid, identity):
    """Fingerprint only the active PVE settings of the exact selected process."""
    try:
        text = (Path(pve_mirror.PVE_DIR) / "qemu-server" / f"{vmid}.conf").read_text()
        target = _target(node, vmid, text, with_session=True)
        if not target or target["identity"] != identity:
            return None
        keys = {}
        for line in text.split("\n"):
            if line.startswith("["):
                break
            key, sep, value = line.partition(":")
            if sep and _CONFIG_KEYS.fullmatch(key):
                if key in keys:
                    return None
                keys[key] = hashlib.sha256(f"{key}:{value.strip()}".encode()).hexdigest()
        return {"session": target["session"], "keys": keys}
    except (OSError, ValueError, IndexError):
        return None


def compare_config(base, other):
    """A VMID alone is never evidence of continuity, even on the same host."""
    before, after = [(run or {}).get("metadata") or {} for run in (base, other)]
    targets = [meta.get("vm_targets") for meta in (before, after)]
    if not all(isinstance(t, dict) for t in targets):
        return {}
    result = {}
    for vmid in targets[0].keys() & targets[1].keys():
        if not isinstance(vmid, str) or not re.fullmatch(r"[1-9][0-9]{2,8}", vmid):
            continue
        result[vmid] = None  # The UI must not describe a missing comparison as unchanged.
        if not all(before.get(k) and before[k] == after.get(k) for k in ("host", "boot_id")):
            continue
        samples = [meta.get("vm_activity") for meta in (before, after)]
        if not all(isinstance(s, dict) and isinstance(s.get(vmid), dict) for s in samples):
            continue
        old, now = (s[vmid] for s in samples)
        if not all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
                   for value in (old.get("session"), targets[0][vmid], targets[1][vmid])):
            continue
        if old["session"] != now.get("session") or not old.get("keys") or not now.get("keys"):
            continue
        changes = audit_lxc_activity.setting_changes(old, now, _CONFIG_KEYS.fullmatch)
        if changes:
            result[vmid] = changes
        elif changes == {}:
            del result[vmid]
    return result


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
    return _agent(ctx.node, vmid, identity, command, min(ctx._check_deadline, ctx._run_deadline), output_bytes)


def _agent(node, vmid, identity, command, deadline, output_bytes, *, empty_ok=False, tool=False):
    """Fixed commands only. An explicit tool action can succeed with no stdout."""
    try:
        if not _matches(node, vmid, identity):
            return None
        # Leave time for qm startup on busy hosts. Explicit tools still share
        # one 15 s deadline and never retry writes. Audit probes keep their limits.
        raw = native.bounded_run(
            ["/usr/sbin/qm", "guest", "exec", str(vmid), "--timeout", "4" if tool else "2", "--", *command],
            deadline, output_bytes=output_bytes, **({"max_seconds": 6} if tool else {}))
        reply = json.loads(raw)
        if (not isinstance(reply, dict) or type(reply.get("exited")) is not int or reply["exited"] != 1
                or type(reply.get("exitcode")) is not int or reply["exitcode"] != 0
                or reply.get("out-truncated") or reply.get("err-truncated") or reply.get("signal") or reply.get("err-data")
                or not _matches(node, vmid, identity)):
            return None
        text = reply.get("out-data")
        if empty_ok and text in (None, ""):
            return ""
        if not isinstance(text, str) or not text.endswith("\n") or "\0" in text:
            return None
        return text
    except (OSError, ValueError, IndexError, RecursionError, native.ProbeError):
        return None


def policy(ctx, check):
    command, parse, normal, observed, unknown = {
        EMPTY: (audit_lxc._EMPTY, audit_lxc._password_count, "none", "lxcEmptyPassword", "lxcEmptyPasswordUnknown"),
        TCP: (audit_lxc._SS, audit_lxc._tcp_listeners, "none", "lxcTcpWildcard", "lxcTcpWildcardUnknown"),
        NFT: (audit_lxc._NFT, audit_lxc._nft_input, "present", "lxcNftEmpty", "lxcNftUnknown"),
    }[check]

    def read(vmid, identity):
        data = _read(ctx, vmid, identity, command, output_bytes=1024 if check == EMPTY else 131072)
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


def _shared_release(ctx, vmid, identity):
    # Share only the parsed OS identity, never guest-provided text.
    if vmid in getattr(ctx, "vm_ssh_failures", ()) or vmid in getattr(ctx, "vm_ssh_root", ()):
        return ctx._once(f"vm:{vmid}:{identity}:release", lambda: _release(ctx, vmid, identity))
    return _release(ctx, vmid, identity)


# Reduce package lookups inside the VM. Only fixed package names are used.
_DPKG_CHECK = r"""
use strict;
%ENV = (PATH => '/usr/bin:/bin', LC_ALL => 'C');
open STDERR, '>', '/dev/null' or exit 1;
open my $packages, '-|', '/usr/bin/dpkg-query', '-W', '-f=${db:Status-Status} ${Package}\n' or exit 1;
my ($dpkg, $server);
while (<$packages>) {
    /\A(installed|not-installed|config-files|half-installed|unpacked|half-configured|triggers-awaited|triggers-pending)
       \x20([a-z0-9][a-z0-9+.-]{0,254})\n\z/x or exit 1;
    $dpkg = 1 if $1 eq 'installed' && $2 eq 'dpkg';
    if ($2 eq $package) {
        exit 1 if defined $server;
        $server = $1;
    }
}
close $packages && $dpkg or exit 1;
if (!defined $server || $server eq 'not-installed' || $server eq 'config-files') {
    print "absent\n";
    exit 0;
}
$server eq 'installed' or exit 1;
"""

FAIL2BAN = "guests.vm_fail2ban"
CHECKS |= {FAIL2BAN}
_FAIL2BAN = ("/usr/bin/perl", "-T", "-e", "my $package = 'fail2ban';" + _DPKG_CHECK + r"""
exec '/usr/bin/systemctl', 'show', '--no-pager',
    '--property=LoadState,ActiveState,SubState', 'fail2ban.service';
exit 1;
""")


def fail2ban(ctx):
    def read(vmid, identity):
        if not _shared_release(ctx, vmid, identity):
            return None
        command = ("/usr/bin/timeout", "-k", "0.2", "1.5", *_FAIL2BAN)
        state = _read(ctx, vmid, identity, command, output_bytes=1024)
        if state == "absent\n":
            return "absent"

        def counts():
            raw = _read(ctx, vmid, identity, ("/usr/bin/timeout", "-k", "0.2", "1.5",
                        "/usr/bin/fail2ban-client", "banned"), output_bytes=131072)
            return audit_lxc._jail_counts(raw) if raw else None

        return audit_lxc.fail2ban_state(state, counts) if state else None

    return audit_lxc.fail2ban_summary(getattr(ctx, "vm_targets", {}), "qemu", read)


_SSH_ROOT = ("/usr/bin/perl", "-T", "-e", "my $package = 'openssh-server';" + _DPKG_CHECK + r"""
open my $sshd, '-|', '/usr/sbin/sshd', '-T' or exit 1;
my $policy;
while (<$sshd>) {
    next unless /^\s*permitrootlogin/i;
    exit 1 if defined $policy;
    /\Apermitrootlogin (yes|no|without-password|prohibit-password|forced-commands-only)\n\z/ or exit 1;
    $policy = $1 eq 'yes' ? 'enabled' : $1 eq 'no' ? 'disabled' : 'restricted';
}
close $sshd && defined $policy or exit 1;
print "$policy\n";
""")


def ssh_root(ctx):
    selected = {i: identity for i, identity in getattr(ctx, "vm_targets", {}).items()
                if i in getattr(ctx, "vm_ssh_root", ())}
    command = ("/usr/bin/timeout", "-k", "0.2", "1.5", *_SSH_ROOT)

    def read(vmid, identity):
        if not _shared_release(ctx, vmid, identity):
            return None
        data = _read(ctx, vmid, identity, command, output_bytes=1024)
        return {"enabled\n": "lxcSshRootYes", "disabled\n": "disabled", "restricted\n": "restricted",
                "absent\n": "absent"}.get(data)

    return audit_lxc.policy_summary(selected, "qemu", read, ("absent", "disabled", "restricted"),
                                    "lxcSshRootYes", "lxcSshUnknown")


def ssh_failures(ctx):
    selected = {i: identity for i, identity in getattr(ctx, "vm_targets", {}).items()
                if i in getattr(ctx, "vm_ssh_failures", ())}
    # Unlike LXC, we have no package inventory here. Only the two counts
    # cross QGA. Keep journalctl bounded even if qm stops waiting for it.
    command = ("/usr/bin/timeout", "-k", "0.2", "1.5", *audit_lxc._SSH_FAILURES)

    def read(vmid, identity):
        if not _shared_release(ctx, vmid, identity):
            return None
        data = _read(ctx, vmid, identity, command, output_bytes=1024)
        return audit_lxc._ssh_counts(data) if data else None

    return audit_lxc.ssh_failure_summary(selected, "qemu", read)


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


def previous_shutdown(ctx):
    # Last startup or shutdown marker of the previous retained boot. logind
    # announces a shutdown; PID 1 reaching shutdown.target covers the ones that
    # bypass it. Only the fixed message ID crosses the guest agent boundary.
    startup = "b07a249cd024414a82dd00cd181378ff"
    shutdown = "98268866d1d54a499c4e98921d93bc40"
    reached = "39f53479d3a045ac8e11786248231fbf"
    command = ("/usr/bin/journalctl", "--boot=-1", "--lines=1", "--output=cat",
               "--output-fields=MESSAGE_ID", "--no-pager",
               "_PID=1", "MESSAGE_ID=" + startup, "+",
               "_SYSTEMD_UNIT=systemd-logind.service", "MESSAGE_ID=" + shutdown, "+",
               "_PID=1", "UNIT=shutdown.target", "MESSAGE_ID=" + reached)

    def reason(vmid, identity, row):
        data = _read(ctx, vmid, identity, command)
        if data in (shutdown + "\n", reached + "\n"):
            return None
        return "vmMissingShutdown" if data == startup + "\n" else "vmShutdownUnknown"

    return _evaluate(ctx, reason, "vmShutdownUnknown")


def tls(ctx):
    # qm may stop waiting before a blocked guest command exits.
    command = ("/usr/bin/timeout", "-k", "0.2", "1.5", *audit_lxc_activity._TLS)

    def reason(vmid, identity, row):
        data = _read(ctx, vmid, identity, command)
        expiry = audit_lxc_activity.certificate_expiry(data) if data else None
        if not expiry:
            return "vmTlsUnknown"
        if expiry["state"] != "later":
            row["tls_date"] = expiry["date"]
            return "vmTlsExpired" if expiry["state"] == "expired" else "vmTlsSoon"
        return None

    selected = {i: identity for i, identity in getattr(ctx, "vm_targets", {}).items()
                if i in getattr(ctx, "vm_tls", ())}
    return _evaluate(ctx, reason, "vmTlsUnknown", targets=selected)


def release_support(ctx):
    def reason(vmid, identity, row):
        release = _shared_release(ctx, vmid, identity)
        return audit_lxc._support(ctx, *release, row) if release else "lxcSupportUnknown"
    return _evaluate(ctx, reason, "lxcSupportUnknown")


def _evaluate(ctx, evaluate, unknown, *, targets=None):
    if targets is None:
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
