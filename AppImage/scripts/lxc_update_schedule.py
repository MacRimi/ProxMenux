"""When the automatic LXC and registered-app update check runs.

The check is PollingCollector._check_managed_installs_updates. It runs every
`interval_hours`, counted from the start of the previous check or, with an
anchor, at that local time of day and every interval after it. Its start is
persisted, so restarting the Monitor neither moves nor repeats it; a check
missed while the Monitor was stopped runs once, on its first cycle.
"Check now" asks the collector to run the same check on its next cycle.
"""
import datetime
import re
import time

INTERVALS = (6, 12, 24)
DEFAULT_INTERVAL = 24
CHECK_NOW_COOLDOWN_SEC = 300
_ANCHOR = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

_INTERVAL_KEY = "lxc_updates.check_interval_hours"
_ANCHOR_KEY = "lxc_updates.check_anchor"
_STARTED_KEY = "lxc_updates.last_check_started_at"
_FINISHED_KEY = "lxc_updates.last_check_finished_at"
_REQUESTED_KEY = "lxc_updates.check_requested_at"
_SAVED_KEY = "lxc_updates.schedule_saved_at"

# The collector and the Flask routes share this process.
_running = False


def _settings():
    from health_persistence import health_persistence
    return health_persistence


def _read(key):
    try:
        return _settings().get_setting(key)
    except Exception:
        return None


def _write(key, value):
    try:
        _settings().set_setting(key, str(value))
    except Exception as exc:
        print(f"[ProxMenux] lxc_update_schedule: could not store {key}: {exc}")


def _epoch(key):
    value = _read(key)
    try:
        return None if value is None else float(value)
    except ValueError:
        return None


def _iso(epoch):
    if epoch is None:
        return None
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def interval_hours() -> int:
    value = _read(_INTERVAL_KEY)
    return int(value) if value in {str(hours) for hours in INTERVALS} else DEFAULT_INTERVAL


def anchor() -> str:
    value = _read(_ANCHOR_KEY) or ""
    return value if _ANCHOR.fullmatch(value) else ""


def next_check_at(last_start, hours, anchor_hhmm, now, saved_at=None):
    """Epoch of the next automatic check.

    Anchored checks use the host's local time of each day (time.mktime), so
    they follow daylight-saving changes: a time skipped by the change runs
    once the clock passes it, and a repeated one runs once. A check that
    started less than CHECK_NOW_COOLDOWN_SEC before a slot counts for it, so
    "Check now" or a catch-up run never starts a second check minutes later.
    A start time saved after a slot of the day does not make that slot due.
    """
    if last_start is None or last_start > now:
        return now
    if not anchor_hhmm:
        return last_start + hours * 3600
    hour, minute = (int(part) for part in anchor_hhmm.split(":"))
    times = sorted({(hour * 60 + minute + k * hours * 60) % 1440 for k in range(24 // hours)})
    since = last_start + CHECK_NOW_COOLDOWN_SEC
    if saved_at is not None and since < saved_at <= now:
        since = saved_at
    day = datetime.date.fromtimestamp(since)
    for offset in range(3):
        date = day + datetime.timedelta(days=offset)
        for minutes in times:
            slot = time.mktime((date.year, date.month, date.day,
                                minutes // 60, minutes % 60, 0, 0, 0, -1))
            if slot >= since:
                return slot
    return last_start + hours * 3600


def _state(fallback_start=None):
    started = _epoch(_STARTED_KEY)
    # An in-memory start covers a database that cannot store it.
    if fallback_start and (started is None or fallback_start > started):
        started = fallback_start
    return {"started": started, "finished": _epoch(_FINISHED_KEY),
            "requested": _epoch(_REQUESTED_KEY), "saved": _epoch(_SAVED_KEY),
            "interval": interval_hours(), "anchor": anchor()}


def _queued(state):
    return state["requested"] is not None and (state["started"] is None
                                               or state["requested"] > state["started"])


def due(now, fallback_start=None) -> bool:
    state = _state(fallback_start)
    return _queued(state) or next_check_at(state["started"], state["interval"], state["anchor"], now,
                                           state["saved"]) <= now


_VM_STARTED_KEY = "vm_updates.last_check_started_at"


def vm_due(now: float, fallback_start: float) -> bool:
    """Share the interval and local anchor but keep manual CT requests separate."""
    last = max(_epoch(_VM_STARTED_KEY) or 0, fallback_start) or None
    return next_check_at(last, interval_hours(), anchor(), now, _epoch(_SAVED_KEY)) <= now


def mark_vm_started(now: float) -> None:
    _write(_VM_STARTED_KEY, now)


def requested(fallback_start=None) -> bool:
    """Whether "Check now" asked for the check that is about to run."""
    return _queued(_state(fallback_start))


def mark_started(now):
    global _running
    _running = True
    _write(_STARTED_KEY, now)
    # The request is served by this check. Clearing it keeps a clock that
    # steps back past the request from queueing it again on every cycle.
    _write(_REQUESTED_KEY, "")


def mark_finished(now):
    global _running
    _running = False
    _write(_FINISHED_KEY, now)


def _cooldown(state, now):
    """Seconds until "Check now" accepts another request, 0 when it does."""
    if state["started"] is None:
        return 0
    elapsed = now - state["started"]
    return int(CHECK_NOW_COOLDOWN_SEC - elapsed) + 1 if 0 <= elapsed < CHECK_NOW_COOLDOWN_SEC else 0


def status(now) -> dict:
    state = _state()
    return {
        "interval_hours": state["interval"],
        "anchor": state["anchor"],
        "last_check_started_at": _iso(state["started"]),
        "last_check_finished_at": _iso(state["finished"]),
        "next_check_at": _iso(next_check_at(state["started"], state["interval"], state["anchor"], now,
                                            state["saved"])),
        "state": "running" if _running else "queued" if _queued(state) else "idle",
        "cooldown_seconds": _cooldown(state, now),
    }


def request_check_now(now):
    """Queue the automatic check for the collector's next cycle.

    Returns ``(http_status, payload)``. The cooldown keeps repeated clicks
    from spending the GitHub API quota on checks seconds apart.
    """
    state = _state()
    if _running or _queued(state):
        return 409, {"message": "An update check is already queued or running"}
    retry = _cooldown(state, now)
    if retry:
        return 429, {"message": "An update check ran less than 5 minutes ago", "retry_after": retry}
    _settings().set_setting(_REQUESTED_KEY, str(now))
    return 202, status(now)


def save(interval_value, anchor_value):
    """Store a schedule sent by the UI. Returns an error message, or None."""
    if isinstance(interval_value, bool) or str(interval_value) not in {str(hours) for hours in INTERVALS}:
        return "interval_hours must be 6, 12 or 24"
    if anchor_value is None:
        anchor_value = ""
    if not isinstance(anchor_value, str) or (anchor_value and not _ANCHOR.fullmatch(anchor_value)):
        return "anchor must be empty or a time between 00:00 and 23:59 (HH:MM)"
    changed = (str(interval_value), anchor_value) != (str(interval_hours()), anchor())
    store = _settings()
    store.set_setting(_INTERVAL_KEY, str(interval_value))
    store.set_setting(_ANCHOR_KEY, anchor_value)
    if changed:
        store.set_setting(_SAVED_KEY, str(time.time()))
    return None
