"""Collectors of the plugins that add blocks to the Monitor pages.

A collector is a program of the plugin that the Monitor runs every
`collector.interval` seconds in a transient systemd unit: read-only system,
private /tmp, no network unless the plugin declares it, limits of memory, CPU
and time, and a dynamic unprivileged user unless the plugin declares `root`.
It writes one JSON object to its standard output; the Monitor keeps the last
valid one and draws the plugin blocks from it with its own components.
"""
import json
import os
import re
import subprocess
import threading
import time
import uuid

import plugins

RESULTS_DIRNAME = ".results"
MAX_OUTPUT = 1024 * 1024
MAX_ROWS = 500
STATUSES = ("ok", "warning", "error")
_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_lock = threading.Lock()
_results = {}
_last_run = {}
_thread = None


def _results_dir():
    return os.path.join(plugins.PLUGINS_DIR, RESULTS_DIRNAME)


def _scalar(value):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:500]
    return None


def parse(output):
    """The result of a collector, or raises ValueError with the reason."""
    if len(output) > MAX_OUTPUT:
        raise ValueError("the collector wrote more than 1 MB")
    try:
        data = json.loads(output)
    except ValueError:
        raise ValueError("the collector did not write JSON")
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("the result must have schema 1")
    status = data.get("status", "ok")
    if status not in STATUSES:
        raise ValueError("invalid status")
    values = data.get("values") or {}
    rows = data.get("rows") or {}
    if not isinstance(values, dict) or not isinstance(rows, dict):
        raise ValueError("values and rows must be objects")
    result = {"status": status, "message": _scalar(data.get("message")) or "", "values": {}, "rows": {}}
    for key, value in values.items():
        if _KEY_RE.match(str(key)):
            result["values"][key] = _scalar(value)
    for key, items in rows.items():
        if not _KEY_RE.match(str(key)) or not isinstance(items, list):
            continue
        result["rows"][key] = [{str(k)[:64]: _scalar(v) for k, v in item.items()}
                               for item in items[:MAX_ROWS] if isinstance(item, dict)]
    return result


def _argv(folder, command):
    program = os.path.realpath(os.path.join(folder, command[0]))
    if os.path.commonpath([program, os.path.realpath(folder)]) != os.path.realpath(folder) or not os.path.isfile(program):
        raise ValueError("the collector program is not in the plugin folder")
    runner = {".sh": ["/bin/bash"], ".py": ["/usr/bin/python3"]}.get(os.path.splitext(program)[1], [])
    return runner + [program] + list(command[1:])


def _properties(plugin_id, manifest, folder, timeout):
    permissions_list = manifest.get("permissions") or []
    properties = [
        "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "NoNewPrivileges=yes",
        "ProtectKernelTunables=yes", "ProtectControlGroups=yes", "RestrictSUIDSGID=yes",
        "MemoryMax=256M", "CPUQuota=50%", f"RuntimeMaxSec={timeout}",
        f"WorkingDirectory={folder}", f"Environment=PROXMENUX_PLUGIN_ID={plugin_id}",
        "Environment=PYTHONDONTWRITEBYTECODE=1",
    ]
    if "root" not in permissions_list:
        properties.append("DynamicUser=yes")
    if not any(p.startswith("network:") for p in permissions_list):
        properties.append("PrivateNetwork=yes")
    return properties


def _run_command(plugin_id, argv, properties, timeout):
    """Run a collector in a transient unit: (exit code, stdout, stderr)."""
    unit = f"proxmenux-plugin-{plugin_id}-{uuid.uuid4().hex[:8]}"
    command = ["systemd-run", "--wait", "--pipe", "--quiet", "--collect", f"--unit={unit}"]
    for prop in properties:
        command += ["-p", prop]
    completed = subprocess.run(command + ["--"] + argv, capture_output=True, timeout=timeout + 10,
                               stdin=subprocess.DEVNULL)
    return completed.returncode, completed.stdout, completed.stderr


def collect(plugin):
    """Run the collector of one plugin and keep its result."""
    manifest = plugin["manifest"]
    collector = manifest["collector"]
    folder = os.path.join(plugins.PLUGINS_DIR, plugin["id"])
    timeout = collector.get("timeout", 10)
    started = time.time()
    try:
        argv = _argv(folder, collector["command"])
        code, out, err = _run_command(plugin["id"], argv, _properties(plugin["id"], manifest, folder, timeout), timeout)
        if code != 0:
            tail = (err or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
            raise ValueError(f"the collector exited with code {code}" + (f": {tail[0][:200]}" if tail[0] else ""))
        reading = parse((out or b"").decode("utf-8", "replace"))
    except subprocess.TimeoutExpired:
        reading = {"status": "error", "message": "the collector took too long", "values": {}, "rows": {}}
    except (OSError, ValueError) as exc:
        reading = {"status": "error", "message": str(exc)[:300], "values": {}, "rows": {}}
    reading["at"] = int(started)
    # The last result, read back from disk after a restart of the Monitor.
    previous = result(plugin["id"])
    with _lock:
        # A failure keeps the last good values on screen, with its reason,
        # however many failures follow it. `at` stays that of the reading.
        good = previous and (previous.get("status") != "error" or previous.get("failed_at"))
        if reading["status"] == "error" and good:
            reading = dict(previous, status="error", message=reading["message"], failed_at=reading["at"])
        _results[plugin["id"]] = reading
    _save(plugin["id"], reading)
    return reading


def _save(plugin_id, result):
    try:
        os.makedirs(_results_dir(), mode=0o700, exist_ok=True)
        temp = os.path.join(_results_dir(), f".{plugin_id}.tmp")
        with open(temp, "w") as handle:
            json.dump(result, handle)
        os.replace(temp, os.path.join(_results_dir(), f"{plugin_id}.json"))
    except OSError:
        pass


def result(plugin_id):
    with _lock:
        if plugin_id in _results:
            return _results[plugin_id]
    try:
        with open(os.path.join(_results_dir(), f"{plugin_id}.json")) as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return None
    with _lock:
        _results.setdefault(plugin_id, loaded)
    return loaded


def forget(plugin_id):
    with _lock:
        _results.pop(plugin_id, None)
        _last_run.pop(plugin_id, None)
    try:
        os.unlink(os.path.join(_results_dir(), f"{plugin_id}.json"))
    except OSError:
        pass


def _due():
    """The enabled plugins with a collector whose turn has come."""
    now = time.monotonic()
    due = []
    for plugin in plugins.installed():
        manifest, state = plugin["manifest"], plugin["state"]
        if not manifest or not manifest.get("collector") or not state.get("enabled"):
            continue
        if plugins.status(plugin) not in ("installed", "update_failed"):
            continue
        interval = manifest["collector"].get("interval", 300)
        if now - _last_run.get(plugin["id"], -1e9) >= interval:
            _last_run[plugin["id"]] = now
            due.append(plugin)
    return due


def _loop():
    while True:
        try:
            for plugin in _due():
                collect(plugin)
        except Exception as exc:
            print(f"[ProxMenux] Plugin collectors: {exc}")
        time.sleep(5)


def start():
    """Run the collectors in the background, once per Monitor process."""
    global _thread
    if _thread is None:
        _thread = threading.Thread(target=_loop, daemon=True, name="plugin-collectors")
        _thread.start()


_TEXT_FIELDS = ("title", "label")


def _translate(value, table):
    if isinstance(value, dict):
        return {k: (table.get(v, v) if k in _TEXT_FIELDS and isinstance(v, str) else _translate(v, table))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_translate(v, table) for v in value]
    return value


def page_blocks(page, may_read_area, language="en"):
    """The blocks of the enabled plugins of a page, with their texts in
    `language` and the last result of each collector."""
    language = language if re.match(r"^[a-z]{2}$", language or "") else "en"
    blocks = []
    for plugin in plugins.installed():
        manifest, state = plugin["manifest"], plugin["state"]
        if not manifest or manifest.get("page") != page or not manifest.get("contributes"):
            continue
        if not state.get("enabled") or not may_read_area(manifest["area"]):
            continue
        table = plugins.texts(plugin["id"], language)
        data = result(plugin["id"])
        for block in manifest["contributes"]:
            blocks.append({"plugin": plugin["id"], "plugin_name": manifest["name"],
                           "icon": plugins.icon(plugin["id"]), "id": block["id"],
                           "title": table.get(block["title"], block["title"]),
                           "layout": _translate(block["layout"], table), "result": data})
    return blocks
