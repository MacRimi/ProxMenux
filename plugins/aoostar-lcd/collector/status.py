#!/usr/bin/env python3
"""Collector of the AOOSTAR LCD plugin: the state of its service and panel,
and the cards its configuration shows, for the Hardware page."""
import json
import os
import re
import subprocess

CONFIG = "/etc/aoostar-lcd/config.yaml"
BIN = "/usr/local/bin/aoostar-lcd"


def run(command):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def main():
    service = run(["systemctl", "is-active", "aoostar-lcd.service"]) or "unknown"
    since = run(["systemctl", "show", "aoostar-lcd.service", "-p", "ActiveEnterTimestamp", "--value"])
    device = next((d for d in ("/dev/aoostar-lcd", "/dev/ttyACM0") if os.path.exists(d)), "")
    cards = []
    if os.path.exists(BIN) and os.path.exists(CONFIG):
        for line in run([BIN, "check", "-c", CONFIG]).splitlines():
            match = re.match(r"^\s*\[(on |off)\]\s+(\S+)\s+(\S+)\s+(\d+) s", line)
            if match:
                cards.append({"name": match.group(2), "type": match.group(3),
                              "duration": int(match.group(4)), "status": "ok" if match.group(1) == "on " else "off"})
    problems = []
    if service != "active":
        problems.append(f"the service is {service}")
    if not device:
        problems.append("the panel is not connected")
    print(json.dumps({
        "schema": 1, "status": "warning" if problems else "ok", "message": "; ".join(problems),
        "values": {"service": "ok" if service == "active" else service, "since": since or None,
                   "device": device or None, "config": CONFIG,
                   "cards_on": sum(1 for c in cards if c["status"] == "ok"), "cards_total": len(cards)},
        "rows": {"cards": [{"name": c["name"], "detail": f'{c["type"]} · {c["duration"]} s',
                            "status": c["status"]} for c in cards]},
    }))


if __name__ == "__main__":
    main()
