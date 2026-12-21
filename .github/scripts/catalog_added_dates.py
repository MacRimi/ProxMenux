#!/usr/bin/env python3
"""Give every application of the OCI catalog index the day it was added.

Without options, an application that has no `added` date gets today's (UTC):
it has just been added. With --history, the date comes from the first commit
of the repository whose index has the application, for the ones that have no
date yet; the ones the history does not know get today's.

The index keeps its format: two spaces of indentation, ASCII escapes.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = "oci/catalog/index.json"


def first_dates(root: Path) -> dict[str, str]:
    """The date of the first commit whose index has each application."""
    log = subprocess.run(["git", "-C", str(root), "log", "--reverse", "--format=%H %cs", "--", INDEX],
                         capture_output=True, text=True, check=True).stdout
    found: dict[str, str] = {}
    for line in log.splitlines():
        commit, day = line.split()
        shown = subprocess.run(["git", "-C", str(root), "show", f"{commit}:{INDEX}"],
                               capture_output=True, text=True)
        try:
            applications = json.loads(shown.stdout).get("applications", [])
        except ValueError:
            continue
        for item in applications:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                found.setdefault(item["id"], day)
    return found


def date_index(path: Path, known: dict[str, str], today: str) -> int:
    index = json.loads(path.read_text(encoding="utf-8"))
    dated = 0
    for item in index.get("applications", []):
        if not item.get("added"):
            item["added"] = known.get(item["id"], today)
            dated += 1
    if dated:
        path.write_text(json.dumps(index, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    return dated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true", help="date from the git history")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    today = datetime.now(timezone.utc).date().isoformat()
    known = first_dates(args.root) if args.history else {}
    dated = date_index(args.root / INDEX, known, today)
    print(f"Dated {dated} application(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
