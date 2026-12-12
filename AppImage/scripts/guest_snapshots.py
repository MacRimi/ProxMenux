"""Local PVE snapshot metadata for the guest dialog, health monitor and audit."""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re


def snapshot_sections(text: str):
    """Skip live settings and reserved sections such as [pve:pending]."""
    for section in re.split(r"(?m)^\[", text)[1:]:
        header, _, body = section.partition("\n")
        match = re.fullmatch(r"([a-zA-Z][a-zA-Z0-9_-]*)\]\s*", header)
        if match and match[1] not in ("current", "PENDING"):
            yield match[1], body


def completed(text: str) -> list[dict]:
    """Only the public name and creation time leave this function."""
    rows = []
    for name, body in snapshot_sections(text):
        if re.search(r"(?m)^snapstate:", body):
            continue  # prepare/delete are handled by Audit & Report
        stamp = re.search(r"(?m)^snaptime:[ \t]*([0-9]{1,12})[ \t]*\r?$", body)
        created = int(stamp[1]) if stamp else 0
        # Show a missing/invalid date as unknown, never as 1970.
        rows.append({"name": name, "snaptime": created if 0 < created <= 253402300799 else None})
    return sorted(rows, key=lambda row: (row["snaptime"] is None, row["snaptime"], row["name"]))


def age_limit():
    import health_thresholds
    value = health_thresholds.get("guest_snapshots", "days", default=0)
    return int(value) if 0 < value <= 3650 and int(value) == value else 0


def check_age(days, now, active_errors, persistence, root=Path("/etc/pve")):
    """Scan only this node's guests, including stopped guests. No guest agent or pvesh."""
    checks = {}
    previous = {err["error_key"] for err in active_errors
                if err.get("error_key", "").startswith("guest_snapshot_")}
    if not days:
        for key in previous:
            persistence.clear_error(key)
        return None

    for directory, kind in (("lxc", "CT"), ("qemu-server", "VM")):
        prefix = f"guest_snapshot_{kind}_"
        try:
            files = list((root / directory).iterdir())
        except OSError:
            continue  # A temporarily unavailable pmxcfs is not a deletion.
        stale = {key for key in previous if key.startswith(prefix)}
        unreadable = set()
        for path in files:
            if not re.fullmatch(r"[1-9][0-9]{2,8}\.conf", path.name):
                continue
            vmid = path.stem
            guest_prefix = f"{prefix}{vmid}_"
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if not text.strip():
                unreadable.add(vmid)
                continue
            for row in completed(text):
                stamp = row["snaptime"]
                if not stamp or now - stamp <= days * 86400:
                    continue
                name = row["name"]
                # A user-supplied name such as "disk_sda" must not be
                # mistaken for a device by the storage cleanup rules.
                identity = sha256(name.encode()).hexdigest()[:16]
                key = f"{guest_prefix}{identity}_{stamp}"
                stale.discard(key)
                label = f"{kind} {vmid} / {name}"
                metadata = {
                    "guest": f"{kind} {vmid}", "vmid": int(vmid), "snapshot": name,
                    "created": datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                    "days": days,
                }
                detail = f"Snapshot created {metadata['created']} (limit: {days} d)"
                reason = f"{label}: {detail}"
                persistence.record_error(key, "storage", "WARNING", reason, details=metadata)
                checks[label] = {"status": "WARNING", "detail": detail, "error_key": key,
                                 "dismissable": True, **metadata}
        for key in stale:
            if key[len(prefix):].partition("_")[0] not in unreadable:
                persistence.clear_error(key)
    if checks:
        return {"status": "WARNING", "reason": f"Snapshots older than {days} days: {len(checks)}",
                "checks": checks}
    return None


def with_warnings(storage, snapshots):
    """Keep regular storage failures and their notification switches independent."""
    checks = snapshots["checks"]
    merged = dict(storage, checks={**(storage.get("checks") or {}), **checks})
    active = [row for row in checks.values() if not row.get("dismissed")]
    if active and storage.get("status") not in ("WARNING", "CRITICAL"):
        # The poller reports each snapshot once. Do not send the same warning
        # through 'storage_unavailable' or mask a later storage degradation.
        merged.pop("all_dismissed", None)
        merged.update(status="WARNING", snapshot_only=True,
                      reason=f"Snapshots older than {active[0]['days']} days: {len(active)}")
    return merged
