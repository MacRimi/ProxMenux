"""Read-only NUT client inventory. Never expose a MONITOR login or a shutdown command."""

from pathlib import Path
import re
import shlex
import subprocess


_CONFIG = Path("/etc/nut/upsmon.conf")
_ROLES = {"primary": "primary", "secondary": "secondary", "master": "primary", "slave": "secondary"}
_LIMIT = 256 * 1024


def _service():
    try:
        reply = subprocess.run(
            ["systemctl", "show", "nut-monitor.service", "-p", "LoadState", "-p", "ActiveState"],
            capture_output=True, text=True, timeout=2, check=True,
        )
        fields = dict(line.split("=", 1) for line in reply.stdout.splitlines())
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown"
    if fields.get("LoadState") == "not-found":
        return "missing"
    state = fields.get("ActiveState")
    return state if state in ("active", "inactive", "failed") else "unknown"


def read_client():
    try:
        with _CONFIG.open("r", encoding="utf-8") as file:
            data = file.read(_LIMIT + 1)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        return {"error": True}

    # Only summarize settings with unambiguous single-line values. Never
    # echo a failing line: even a parser error may contain a password.
    if len(data) > _LIMIT or "\\\n" in data or "\x00" in data:
        return {"error": True}
    settings = {}
    invalid = set()
    sources = {}
    partial = False
    for line in data.split("\n"):
        directive = line.strip().split(maxsplit=1)
        if not directive or directive[0] not in ("MONITOR", "MINSUPPLIES", "HOSTSYNC", "FINALDELAY"):
            continue
        try:
            # NUT only quotes with ", an apostrophe is an ordinary character.
            lexer = shlex.shlex(line, posix=True)
            lexer.whitespace_split = True
            lexer.quotes = '"'
            row = list(lexer)
            if directive[0] != "MONITOR":
                key, value = row
                if key in settings or not re.fullmatch(r"[0-9]{1,9}", value):
                    raise ValueError()
                settings[key] = int(value)
                continue
            _, spec, power, username, password, role = row
            if (not username or not password or role not in _ROLES
                    or not re.fullmatch(r"[0-9]{1,9}", power)
                    or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]*(?:@[a-zA-Z0-9._:%\[\]-]+)?", spec)
                    or spec in sources):
                partial = True
                continue
            sources[spec] = {"role": _ROLES[role], "power": int(power), "reading": False}
        except ValueError:
            partial = True
            invalid.add(directive[0])
    for key in invalid:
        settings.pop(key, None)
    if not sources and not partial:
        return None
    return {"service": _service(), "settings": settings, "sources": sources, "partial": partial}
