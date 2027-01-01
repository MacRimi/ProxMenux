"""Read Debian and Ubuntu package updates through the QEMU Guest Agent.

A VM identity keeps enrollment valid across restarts. An instance identifies
one running QEMU process and its configuration, and guards a live read. A
session is that process alone: a saved result stays valid when a snapshot or
the notes change the configuration. An enrollment generation
changes on each opt-in, so a late reply cannot undo a user's opt-out.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import re
import secrets
import threading
import time

import lxc_update_schedule
import managed_installs
import pve_mirror
import vm_journal
from lxc_files import Unavailable
from native_app_discovery import ProbeError, bounded_run

_CHECK_INTERVAL_SECONDS = 60
# Longer than the widest check interval, as container checks allow.
_OBSERVATION_TTL_SECONDS = managed_installs.LXC_UPDATE_STALE_AFTER_SECONDS
# Age of the publication, not of the guest's last refresh. Debian can go almost
# two days without publishing security, and a guest refreshes its lists daily.
_PUBLICATION_STALE_SECONDS = 72 * 60 * 60

# Read only configured APT targets. Unchanged Packages files can be years
# older than the release that still advertises them. Never source guest files.
# Disable writable apt caches and bound the process inside the guest too.
# APT warnings, as a repository listed twice, leave its answer complete. A real
# error ends the script.
_COMMAND = ("/usr/bin/timeout", "-k", "1", "6", "/bin/sh", "-ec", r"""
export LC_ALL=C PATH=/usr/bin:/bin
grep -Ex 'ID=(debian|ubuntu|"debian"|"ubuntu")' /etc/os-release
targets=$(apt-get -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= \
    indextargets --format '$(FILENAME)|$(RELEASE)|$(SUITE)|$(ORIGIN)' 'Identifier: Packages' 2>/dev/null)
while IFS='|' read -r file release suite origin; do
    case "$origin:$suite" in
        Debian:*-updates|Ubuntu:*-updates) channel=updates ;;
        Debian:*-security|Ubuntu:*-security) channel=security ;;
        *) continue ;;
    esac
    case "$release" in ''|*[!a-zA-Z0-9._-]*) echo unknown; continue ;; esac
    case "$file" in /var/lib/apt/lists/*_dists_*_Packages*) ;; *) echo unknown; continue ;; esac
    prefix=${file%_dists_*}_dists_$release
    meta=${prefix}_InRelease
    [ -s "$meta" ] || meta=${prefix}_Release
    if [ ! -s "$file" ] || [ ! -s "$meta" ]; then echo unknown; continue; fi
    awk -v channel="$channel" '
        /^Date:/ { date=substr($0,6); dates++ }
        /^Valid-Until:/ { expiry=substr($0,13); expires++ }
        /^(MD5Sum|SHA256|SHA512):/ { exit }
        END {
            if (dates != 1 || expires > 1 || (expires && expiry !~ /[0-9]/)) print "unknown"
            else print channel "|" date "|" expiry
        }' "$meta"
done <<TARGETS
$targets
TARGETS
apt -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= \
    -o APT::Cmd::Disable-Script-Warning=1 list --upgradable 2>/dev/null
echo END
""")
_ROW = re.compile(
    r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?/[a-zA-Z0-9.,_+/-]+ "
    r"[a-zA-Z0-9.+:~-]+ [a-z0-9-]+ \[upgradable from: [a-zA-Z0-9.+:~-]+\]"
)


def _release_time(value: str) -> int:
    # Ubuntu sometimes pads single-digit hours with a space.
    value = " ".join(value.split())
    if not re.fullmatch(r"[A-Za-z]{3}, \d{1,2} [A-Za-z]{3} \d{4} \d{1,2}:\d\d:\d\d (UTC|GMT)", value):
        raise ValueError
    return int(parsedate_to_datetime(value).timestamp())


def _publication(lines: list[str], now: int) -> tuple[int | None, int | None]:
    """Return the oldest publication's age and the earliest advertised expiry."""
    channels = set()
    dates, deadlines = [], []
    try:
        for line in lines:
            channel, date, expiry = line.split("|")
            channels.add(channel)
            dates.append(_release_time(date))
            if expiry:
                deadlines.append(_release_time(expiry))
    except (ValueError, OverflowError, OSError):
        return None, None
    # A recent mirror cannot establish freshness for a missing or older one.
    if channels != {"updates", "security"}:
        return None, None
    if min(dates) <= 0 or max(dates) > now:
        return None, None
    return now - min(dates), min(deadlines, default=None)


def _freshness(age: int | None, deadline: int | None, now: int) -> str:
    if age is None:
        return "unknown"
    if deadline is not None and deadline <= now:
        return "expired"
    if age >= _PUBLICATION_STALE_SECONDS:
        return "stale"
    return "fresh"


def _parse(output: str, now: int) -> dict:
    # The guest emits its OS, release metadata, APT's listing and an END
    # marker. Reject truncated output even when every received row is valid.
    lines = output.splitlines()
    if (len(lines) < 3 or "Listing..." not in lines or lines[-1] != "END"
            or not re.fullmatch(r'ID=(debian|ubuntu|"debian"|"ubuntu")', lines[0])):
        raise Unavailable
    start = lines.index("Listing...")
    rows = lines[start + 1:-1]
    if not all(_ROW.fullmatch(row) for row in rows):
        raise Unavailable
    age, deadline = _publication(lines[1:start], now)
    # The shared parser skips unrecognized lines. Require a complete match
    # here so a change in APT output cannot silently lower the count.
    packages = managed_installs._parse_apt_list_upgradable("\n".join(rows))
    if len(packages) != len(rows):
        raise Unavailable
    checked = datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z")
    return _observation(lines[0][3:].strip('"'), checked, packages, age, deadline, now)


def _observation(os_id: str, checked: str, packages: list[dict],
                 age: int | None, deadline: int | None, now: int) -> dict:
    """Apply the same freshness rules to new and cached package lists."""
    status = _freshness(age, deadline, now)
    # Stale indexes can identify candidates but cannot confirm zero updates.
    counts_known = bool(packages) or status == "fresh"
    return {
        "os": os_id,
        "checked_at": checked,
        "package_lists_age_seconds": age,
        "package_lists_valid_until": deadline,
        "package_lists_status": status,
        "package_lists_stale": status != "fresh",
        "available": bool(packages) if counts_known else None,
        "count": len(packages) if counts_known else None,
        "security_count": sum(p["security"] for p in packages) if counts_known else None,
        "packages": packages,
    }


def _validate(vmid: int) -> None:
    if type(vmid) is not int or not 100 <= vmid <= 999999999:
        raise ValueError


def _validate_instance(instance: str) -> None:
    if not isinstance(instance, str) or not re.fullmatch("[0-9a-f]{64}", instance):
        raise ValueError


def _instance(vmid: int) -> str:
    _validate(vmid)
    try:
        return vm_journal._instance(vmid)
    except (OSError, ValueError, IndexError):
        raise Unavailable from None


def _session(vmid: int) -> str | None:
    try:
        return hashlib.sha256(f"{_identity(vmid)}:{vm_journal._process(vmid)}".encode()).hexdigest()
    except (OSError, ValueError, IndexError, Unavailable):
        return None


class Unsupported(Unavailable):
    """The guest agent identified an OS outside the supported families."""


def _guest_os(vmid: int, instance: str) -> str:
    """Only ask QGA for metadata on unsupported guests. Never run a shell there."""
    try:
        raw = bounded_run(["/usr/sbin/qm", "guest", "cmd", str(vmid), "get-osinfo"],
                          time.monotonic() + 4, max_seconds=4, output_bytes=16384)
        info = json.loads(raw)
    except (OSError, ProbeError, ValueError, RecursionError):
        raise Unavailable from None
    if _instance(vmid) != instance:
        raise Unavailable
    family = info.get("id") if isinstance(info, dict) else None
    if not isinstance(family, str) or not re.fullmatch(r"[a-z0-9._-]{1,64}", family):
        raise Unavailable
    if family not in ("debian", "ubuntu"):
        raise Unsupported
    return family


def _probe(vmid: int, instance: str, selected: str | None) -> dict:
    """Read the reserved VM and cross-check both sources of OS identity."""
    try:
        family = _guest_os(vmid, instance)
        # Selection may have changed while get-osinfo was waiting for QGA.
        if selected is not None and (_selection(vmid) or {}).get("generation") != selected:
            raise Unavailable
        # Reading the registry can wait behind a running LXC check.
        if _instance(vmid) != instance:
            raise Unavailable
        # Allow for both APT scans, timeout kill grace and qm status polling.
        output = vm_journal._read(vmid, instance, _COMMAND, qm_timeout=8)
        result = _parse(output, int(time.time()))
        if result["os"] != family:
            raise Unavailable
        return {"vmid": vmid, "update_check": result}
    except (OSError, ProbeError, ValueError, IndexError, RecursionError):
        raise Unavailable from None


class Busy(Exception):
    """A recent or in-flight check already covers this VM."""


_guard = threading.Lock()
_pending = set()
_attempts = {}


def _identity(vmid: int) -> str | None:
    """Stable across QEMU restarts. Never bind consent to the numeric ID alone."""
    _validate(vmid)
    try:
        config = vm_journal._local_config(vmid)
        props = pve_mirror.config_properties(config, ("meta", "vmgenid", "smbios1"))
        generation = props.get("vmgenid", "")
        uuid = pve_mirror.meta_value(props.get("smbios1"), "uuid")
        created = pve_mirror.meta_value(props.get("meta"), "ctime")
        # A snapshot rollback gives the same VM a new generation ID, so that one
        # only identifies a VM without an SMBIOS UUID.
        unique = next((value for value in (uuid, generation) if value and re.fullmatch(
            r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", value)), None)
        if unique is None:
            return None
        return hashlib.sha256(f"{vmid}:{unique}:{created}".encode()).hexdigest()
    except (OSError, UnicodeError):
        return None


def _selection(vmid: int, entries: dict | None = None) -> dict | None:
    if entries is None:
        entries = managed_installs.vm_update_entries()
    row = entries.get(str(vmid))
    if (isinstance(row, dict) and row.get("generation") and row.get("identity")
            and row["identity"] == _identity(vmid)):
        return row
    return None


def _aged(row: dict | None, session: str | None) -> dict | None:
    """Recheck the cached result at read time without modifying the registry."""
    if not row or not session or row.get("session") != session:
        return None
    if type(row.get("observed")) is not int or not isinstance(row.get("update_check"), dict):
        return None
    result = row["update_check"]
    now = int(time.time())
    elapsed = now - row["observed"]
    # Expire the observation itself separately from the guest's APT metadata.
    if not 0 <= elapsed < _OBSERVATION_TTL_SECONDS:
        return None
    age = result.get("package_lists_age_seconds")
    deadline = result.get("package_lists_valid_until")
    packages = result.get("packages")
    if result.get("os") not in ("debian", "ubuntu") or not isinstance(result.get("checked_at"), str):
        return None
    if "package_lists_valid_until" not in result or (deadline is not None and type(deadline) is not int):
        return None
    if age is not None and (type(age) is not int or age < 0):
        return None
    if not isinstance(packages, list) or not all(
        isinstance(p, dict) and isinstance(p.get("security"), bool) for p in packages
    ):
        return None
    return _observation(result["os"], result["checked_at"], packages,
                        age + elapsed if age is not None else None, deadline, now)


def status(vmid: int, *, entries: dict | None = None) -> dict:
    """No guest commands on GET, including when a VM is stopped."""
    try:
        instance = _instance(vmid)
    except Unavailable:
        instance = None
    row = _selection(vmid, entries)
    return {"vmid": vmid, "instance": instance, "enabled": bool(row),
            "update_check": _aged(row, _session(vmid) if row and instance else None)}


def summaries() -> dict[str, dict | None]:
    """Only expose counts and freshness in the shared API, never registry internals."""
    entries = managed_installs.vm_update_entries()
    out = {}
    for key in entries:
        if not re.fullmatch(r"[1-9][0-9]{2,8}", key):
            continue
        state = status(int(key), entries=entries)
        if not state["enabled"]:
            continue
        result = state["update_check"]
        out[key] = None if result is None else {
            "last_check": result["checked_at"],
            **{name: result[name] for name in (
                "available", "count", "security_count", "package_lists_age_seconds",
                "package_lists_stale", "package_lists_status"
            )},
        }
    return out


def enable(vmid: int, instance: str) -> dict:
    _validate_instance(instance)
    identity = _identity(vmid)
    state = status(vmid)
    if not identity or state["instance"] != instance:
        raise Unavailable
    if state["enabled"]:
        return state
    if _instance(vmid) != instance:
        raise Unavailable
    _guest_os(vmid, instance)
    if _identity(vmid) != identity:
        raise Unavailable

    def select(old):
        if isinstance(old, dict) and old.get("generation") and old.get("identity") == identity:
            return old
        # A re-enable while an old read is in flight must not inherit its result.
        return {"identity": identity, "generation": secrets.token_hex(16)}

    managed_installs.change_vm_update(vmid, select)
    return status(vmid)


def disable(vmid: int) -> dict:
    _validate(vmid)
    managed_installs.change_vm_update(vmid, lambda old: None)
    return {"vmid": vmid, "enabled": False, "update_check": None}


def forget(vmid: int) -> threading.Thread:
    """Drop a destroyed VM in the background: an update check holds the
    registry lock while it visits every container."""
    def run():
        try:
            disable(vmid)
        except (OSError, ValueError):
            print("[ProxMenux] Failed to remove VM update selection")

    thread = threading.Thread(target=run, daemon=True, name=f"vm-updates-forget-{vmid}")
    thread.start()
    return thread


def _store_observation(vmid: int, generation: str, session: str | None,
                       result: dict | None, *, scheduled: bool) -> None:
    """Save a completed check or clear the previous result after a failed read."""
    # The write may wait for the registry lock. Age from the actual read.
    check = result["update_check"] if result else None
    observed = int(datetime.fromisoformat(check["checked_at"]).timestamp()) if check else None

    def store(current):
        # The registry lock was released while QGA ran. Check consent again
        # inside the atomic edit, including a possible disable/enable cycle.
        if not current or current.get("generation") != generation:
            return current
        return dict(
            current,
            session=session,
            observed=observed,
            scheduled=scheduled,
            update_check=check,
        )

    managed_installs.change_vm_update(vmid, store)


@contextmanager
def _reserve(vmid: int) -> Iterator[None]:
    """Hold the reservation through the registry write, even on failure."""
    with _guard:
        now = time.monotonic()
        for key, stamp in list(_attempts.items()):
            if now - stamp >= _CHECK_INTERVAL_SECONDS:
                _attempts.pop(key)
        if vmid in _pending or vmid in _attempts:
            raise Busy
        _pending.add(vmid)
        _attempts[vmid] = now

    try:
        yield
    finally:
        with _guard:
            _pending.discard(vmid)


def refresh(vmid: int, instance: str, *, selected: str | None = None) -> dict:
    """Explicit reads work without enrollment. Only opted-in results persist."""
    _validate_instance(instance)
    _validate(vmid)
    row = _selection(vmid)
    if _instance(vmid) != instance:
        raise Unavailable
    if selected is not None and (not row or row["generation"] != selected):
        raise Unavailable

    session = _session(vmid) if row else None
    with _reserve(vmid):
        result = None
        try:
            result = _probe(vmid, instance, selected)
            return result
        finally:
            if row:
                _store_observation(vmid, row["generation"], session, result, scheduled=selected is not None)


def _refresh_one(entry: tuple[str, dict]) -> str | None:
    key, row = entry
    try:
        if not re.fullmatch(r"[1-9][0-9]{2,8}", key) or not isinstance(row, dict):
            return
        vmid = int(key)
        if row.get("generation"):
            refresh(vmid, _instance(vmid), selected=row["generation"])
            return key
    except (Busy, Unavailable, OSError, ValueError, TypeError):
        return  # A stopped or busy VM must not interrupt the remaining checks.


def refresh_selected(entries: dict[str, dict]) -> dict[str, str]:
    """Return enrollment generations only for successful scheduled reads."""
    if not entries:
        return {}
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="vm-updates") as pool:
        completed = pool.map(_refresh_one, entries.items())
        return {key: entries[key]["generation"] for key in completed if key is not None}


_sweep_lock = threading.Lock()
_last_start = 0.0


def start_if_due(
    now: float, on_complete: Callable[[dict[str, str]], None] | None = None,
) -> threading.Thread | None:
    """Dispatch at most one sweep. The collector never waits on the registry or QGA."""
    if not lxc_update_schedule.vm_due(now, _last_start) or not _sweep_lock.acquire(False):
        return None

    def run():
        global _last_start
        try:
            entries = managed_installs.vm_update_entries()
            if entries:
                _last_start = now
                lxc_update_schedule.mark_vm_started(now)
                completed = refresh_selected(entries)
                if on_complete and completed:
                    on_complete(completed)
        except OSError:
            print("[ProxMenux] VM update registry unavailable")
        finally:
            _sweep_lock.release()

    worker = threading.Thread(target=run, daemon=True, name="vm-update-sweep")
    try:
        worker.start()
    except RuntimeError:
        _sweep_lock.release()
        raise
    return worker
