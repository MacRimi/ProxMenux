"""Monitor plugins: installed manifests, their state and what the pages show.

A plugin is a folder under PLUGINS_DIR with a plugin.json manifest. Nothing a
plugin ships runs inside the Monitor: app tabs are served through a gateway on
their own port (plugin_gateway.py) and the icon is only shown as an image.
"""
import base64
import json
import os
import re
import socket
import threading
import time

import permissions

PLUGINS_DIR = "/usr/local/share/proxmenux/plugins"
STATE_FILE = os.path.join(PLUGINS_DIR, "state.json")

MONITOR_API = 1
PAGES = ("overview", "storage", "network", "hardware", "vms", "backup", "logs", "datastores")
RUNTIMES = ("host", "lxc")
MODES = ("integrated", "standalone")
RESERVED_PORTS = frozenset({8006, 8007, 8008})
GATEWAY_FIRST_PORT = 8100
GATEWAY_LAST_PORT = 8199
ICON_MAX_BYTES = 65536

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
_RANGE_RE = re.compile(r"^(>=|<=|>|<|=)?(\d+)$")
_lock = threading.RLock()
_tabs_cache = {"at": 0.0, "entries": None}
TABS_CACHE_SECONDS = 5


class PluginError(Exception):
    pass


def api_supported(spec, version=MONITOR_API):
    """Whether `spec` (for example ">=1 <2") accepts this contract version."""
    if not isinstance(spec, str) or not spec.strip():
        return False
    for token in spec.split():
        match = _RANGE_RE.match(token)
        if not match:
            return False
        op, value = match.group(1) or "=", int(match.group(2))
        ok = {">=": version >= value, "<=": version <= value, ">": version > value,
              "<": version < value, "=": version == value}[op]
        if not ok:
            return False
    return True


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit


def _path(value):
    return isinstance(value, str) and value.startswith("/") and len(value) <= 256 and " " not in value


def validate(manifest, folder):
    """The problems of a manifest, empty when it can be used."""
    if not isinstance(manifest, dict):
        return ["plugin.json is not an object"]
    problems = []
    if manifest.get("schema") != 1:
        problems.append("schema must be 1")
    plugin_id = manifest.get("id")
    if not isinstance(plugin_id, str) or not _ID_RE.match(plugin_id):
        problems.append("invalid id")
    elif plugin_id != folder:
        problems.append("id does not match its folder")
    for field, limit in (("name", 64), ("version", 32)):
        if not _text(manifest.get(field), limit):
            problems.append(f"invalid {field}")
    if not api_supported(manifest.get("monitor_api")):
        problems.append("monitor_api does not include this Monitor")
    if manifest.get("page") not in PAGES:
        problems.append("unknown page")
    if manifest.get("area") not in permissions.AREAS:
        problems.append("unknown area")
    for field, allowed in (("products", ("pve", "pbs")), ("architectures", ("amd64", "arm64"))):
        values = manifest.get(field)
        if not isinstance(values, list) or not values or any(v not in allowed for v in values):
            problems.append(f"invalid {field}")
    app = manifest.get("app")
    if app is not None:
        if not isinstance(app, dict):
            problems.append("app is not an object")
        else:
            if app.get("runtime") not in RUNTIMES:
                problems.append("invalid app.runtime")
            port = app.get("port")
            if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
                problems.append("invalid app.port")
            elif port in RESERVED_PORTS:
                problems.append("app.port is reserved")
            modes = app.get("modes")
            if not isinstance(modes, list) or not modes or any(m not in MODES for m in modes):
                problems.append("invalid app.modes")
            for field in ("health", "version"):
                if app.get(field) is not None and not _path(app.get(field)):
                    problems.append(f"invalid app.{field}")
    return problems


def _read_state():
    try:
        with open(STATE_FILE) as handle:
            state = json.load(handle)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state):
    _tabs_cache["entries"] = None
    os.makedirs(PLUGINS_DIR, exist_ok=True)
    temp = STATE_FILE + ".tmp"
    with open(temp, "w") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.chmod(temp, 0o600)
    os.replace(temp, STATE_FILE)


def _load(folder):
    try:
        with open(os.path.join(PLUGINS_DIR, folder, "plugin.json")) as handle:
            manifest = json.load(handle)
    except (OSError, ValueError) as exc:
        return None, [f"plugin.json unreadable: {exc.__class__.__name__}"]
    return manifest, validate(manifest, folder)


def installed():
    """Every plugin folder with its manifest, problems and state."""
    try:
        folders = sorted(name for name in os.listdir(PLUGINS_DIR)
                         if not name.startswith(".") and os.path.isdir(os.path.join(PLUGINS_DIR, name)))
    except OSError:
        return []
    state = _read_state()
    result = []
    for folder in folders:
        if not _ID_RE.match(folder):
            continue
        manifest, problems = _load(folder)
        entry = dict(state.get(folder) or {})
        result.append({"id": folder, "manifest": manifest if not problems else None,
                       "problems": problems, "state": entry})
    return result


def _find(plugin_id):
    for plugin in installed():
        if plugin["id"] == plugin_id:
            return plugin
    raise PluginError("plugin not found")


def icon(plugin_id):
    """The plugin's icon.svg as a data URI, empty when missing or too large."""
    try:
        with open(os.path.join(PLUGINS_DIR, plugin_id, "icon.svg"), "rb") as handle:
            data = handle.read(ICON_MAX_BYTES + 1)
    except OSError:
        return ""
    if len(data) > ICON_MAX_BYTES:
        return ""
    return "data:image/svg+xml;base64," + base64.b64encode(data).decode("ascii")


def _port_free(port):
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((address, port))
        except OSError:
            if family == socket.AF_INET:
                return False
        finally:
            sock.close()
    return True


def _pick_gateway_port(state, plugin_id):
    taken = {entry.get("gateway_port") for key, entry in state.items() if key != plugin_id}
    for port in range(GATEWAY_FIRST_PORT, GATEWAY_LAST_PORT + 1):
        if port not in taken and _port_free(port):
            return port
    raise PluginError("no free gateway port")


def tab_entries():
    """Plugins whose app shows in a tab: id, page, area, gateway port and app port.
    Read on every Monitor response for its CSP, so kept for a few seconds."""
    now = time.monotonic()
    cached = _tabs_cache["entries"]
    if cached is not None and now - _tabs_cache["at"] < TABS_CACHE_SECONDS:
        return [dict(e) for e in cached]
    entries = _read_tab_entries()
    _tabs_cache.update(at=now, entries=entries)
    return [dict(e) for e in entries]


def _read_tab_entries():
    entries = []
    for plugin in installed():
        manifest, state = plugin["manifest"], plugin["state"]
        if not manifest or not state.get("enabled") or not state.get("tab"):
            continue
        app = manifest.get("app") or {}
        port = state.get("gateway_port")
        if not isinstance(port, int) or app.get("runtime") != "host":
            continue
        entries.append({"id": plugin["id"], "name": manifest["name"], "version": manifest["version"],
                        "page": manifest["page"], "area": manifest["area"],
                        "gateway_port": port, "app_port": app["port"]})
    return entries


def page_tabs(page, may_read_area):
    """The app tabs of a page that the caller may see."""
    return [{"id": e["id"], "name": e["name"], "version": e["version"],
             "port": e["gateway_port"], "icon": icon(e["id"])}
            for e in tab_entries() if e["page"] == page and may_read_area(e["area"])]


def frame_sources(scheme, host):
    """CSP frame-src sources for the gateways, on the host the browser used."""
    if host.startswith("["):
        hostname = host[:host.index("]") + 1]
    else:
        hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return [f"{scheme}://{hostname}:{e['gateway_port']}" for e in tab_entries()]


def set_enabled(plugin_id, enabled):
    with _lock:
        plugin = _find(plugin_id)
        if enabled and plugin["problems"]:
            raise PluginError("the plugin manifest is not valid")
        state = _read_state()
        entry = dict(state.get(plugin_id) or {})
        entry["enabled"] = bool(enabled)
        if enabled and entry.get("tab") and not entry.get("gateway_port"):
            entry["gateway_port"] = _pick_gateway_port(state, plugin_id)
        state[plugin_id] = entry
        _write_state(state)
        return entry


def set_tab(plugin_id, tab):
    with _lock:
        plugin = _find(plugin_id)
        manifest = plugin["manifest"]
        if not manifest or not manifest.get("app"):
            raise PluginError("the plugin has no app")
        if manifest["app"].get("runtime") != "host":
            raise PluginError("tabs for apps in a container are not available yet")
        state = _read_state()
        entry = dict(state.get(plugin_id) or {})
        entry["tab"] = bool(tab)
        if tab and not entry.get("gateway_port"):
            entry["gateway_port"] = _pick_gateway_port(state, plugin_id)
        state[plugin_id] = entry
        _write_state(state)
        return entry


def summary(plugin):
    """What Administration → Plugins shows of an installed plugin."""
    manifest, state = plugin["manifest"] or {}, plugin["state"]
    app = manifest.get("app") or {}
    return {
        "id": plugin["id"],
        "name": manifest.get("name", plugin["id"]),
        "version": manifest.get("version", ""),
        "author": manifest.get("author", ""),
        "homepage": manifest.get("homepage", ""),
        "page": manifest.get("page", ""),
        "problems": plugin["problems"],
        "enabled": bool(state.get("enabled")),
        "tab": bool(state.get("tab")),
        "app": {"runtime": app.get("runtime"), "port": app.get("port")} if app else None,
        "icon": icon(plugin["id"]),
    }
