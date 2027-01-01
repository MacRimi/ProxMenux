"""Applications new in the catalog, the same for the OCI menu and the Monitor.

An application is new for 30 days from the later of two dates: the day it was
added to the catalog (`added` in the index) and the day this host first had it
in its catalog. The first one is the same everywhere; the second one keeps an
application new on a stable installation that receives it weeks after it was
added, with the next release. What a host already has the first time this
runs counts from its catalog date only, so a new installation does not show
its whole catalog as new.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .catalog_refresh import cache_root, channel_for, read_json, refresh_status, write_json

WINDOW_DAYS = 30
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _valid(value: Any) -> str | None:
    if isinstance(value, str) and DATE.fullmatch(value):
        try:
            date.fromisoformat(value)
            return value
        except ValueError:
            return None
    return None


def _listed(applications: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The applications the menu and the Monitor offer."""
    return [item for item in applications if isinstance(item, dict) and isinstance(item.get("id"), str)
            and not item.get("hidden") and item.get("automatic_install_candidate")]


def first_seen_path(root) -> Path:
    return cache_root(root) / f"{channel_for(root)}-first-seen.json"


def dates(root, applications: list[dict[str, Any]], today: str | None = None) -> dict[str, str]:
    """The date each application became new on this host, by id. Records the
    applications this host has not had before."""
    today = today or date.today().isoformat()
    listed = _listed(applications)
    path = first_seen_path(root)
    stored = read_json(path).get("applications")
    changed = False
    if not isinstance(stored, dict):
        # The first run: what the catalog already holds is not new here.
        stored = {item["id"]: None for item in listed}
        changed = True
    for item in listed:
        if item["id"] not in stored:
            stored[item["id"]] = today
            changed = True
    if changed:
        try:
            write_json(path, {"version": 1, "applications": stored})
        except OSError:
            pass  # A read-only cache must never prevent listing the catalog.
    result = {}
    for item in listed:
        known = [value for value in (_valid(item.get("added")), _valid(stored.get(item["id"]))) if value]
        if known:
            result[item["id"]] = max(known)
    return result


def recent(root, applications: list[dict[str, Any]], today: str | None = None,
           days: int = WINDOW_DAYS) -> list[tuple[dict[str, Any], str]]:
    """The applications new in the last `days` days, newest first."""
    today = today or date.today().isoformat()
    since = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    when = dates(root, applications, today)
    listed = [(item, when[item["id"]]) for item in _listed(applications)
              if when.get(item["id"], "") > since]
    return sorted(listed, key=lambda pair: (pair[1], str(pair[0].get("title") or pair[0]["id"]).casefold()),
                  reverse=True)


def stamp(applications: list[dict[str, Any]], previous: list[dict[str, Any]], today: str | None = None) -> int:
    """Give each application of a new index the date it was added: the one the
    previous index had, or today for one it did not have. How many were dated."""
    today = today or date.today().isoformat()
    known = {item.get("id"): _valid(item.get("added")) for item in previous if isinstance(item, dict)}
    dated = 0
    for item in applications:
        value = known.get(item.get("id")) or _valid(item.get("added"))
        if not value:
            value = today
            dated += 1
        item["added"] = value
    return dated


def main(argv: list[str]) -> int:
    """For the Monitor: the dates of the active catalog, as JSON."""
    from .catalog import Catalog

    root = Path(argv[0])
    applications = Catalog(root).load_index()["applications"]
    status = refresh_status(root)
    print(json.dumps({
        "days": WINDOW_DAYS,
        "dates": dates(root, applications),
        "updated_at": status["updated_at"],
        "refresh": {"ok": status["ok"], "error": status["error"], "finished_at": status["finished_at"]},
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
