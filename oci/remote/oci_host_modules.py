#!/usr/bin/env python3
"""Load the host kernel modules an OCI container needs, before it starts.

The installer loads them once, and a reboot of the host unloads them: an
application that needs them, such as a PPTP client, would not connect again.
The pre-start hook of the container runs this on every start and loads the
modules its saved record names, nothing else. Nothing is written on the host.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path('/usr/local/share/proxmenux/oci/instances')
NAME = re.compile(r'[A-Za-z0-9_-]{1,64}')


def modules(vmid: int, root: Path = ROOT) -> list[str]:
    """The modules the record of the container names."""
    try:
        record = json.loads((root / str(vmid) / 'oci-compose.json').read_text())
    except (OSError, ValueError):
        return []
    names = (((record.get('deployment') or {}).get('security') or {}).get('host_modules') or []
             if isinstance(record, dict) else [])
    return [name for name in names if isinstance(name, str) and NAME.fullmatch(name)]


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not argv[0].isdigit():
        return 0
    for name in modules(int(argv[0])):
        # One that does not load leaves the start to the application, as before.
        subprocess.run(['modprobe', name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
