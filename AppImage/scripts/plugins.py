"""Monitor plugins: installed manifests, their state and what the pages show.

A plugin is a folder under PLUGINS_DIR with a plugin.json manifest. Nothing a
plugin ships runs inside the Monitor: app tabs are served through a gateway on
their own port (plugin_gateway.py) and the icon is only shown as an image.
"""
import base64
import http.client
import json
import os
import re
import shutil
import socket
import threading
import time

import permissions

PLUGINS_DIR = "/usr/local/share/proxmenux/plugins"
STATE_FILE = os.path.join(PLUGINS_DIR, "state.json")

MONITOR_API = 1
PAGES = ("overview", "apps", "storage", "network", "hardware", "vms", "backup", "logs", "datastores")
# Where an app runs. Only `host` installs today; the others are accepted so
# a plugin made for them reads "needs a newer Monitor" instead of invalid.
RUNTIMES = ("host", "oci", "lxc", "vm")
MODES = ("integrated", "standalone")
RESERVED_PORTS = frozenset({8006, 8007, 8008})
GATEWAY_FIRST_PORT = 8100
GATEWAY_LAST_PORT = 8199
ICON_MAX_BYTES = 65536

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
# Folders of PLUGINS_DIR that are not plugins.
_RESERVED_IDS = frozenset({"repositories", "official"})
# What a plugin may ask for, as the README describes it.
PERMISSIONS = ("host:service", "root", "network:any", "monitor:api:read")
# The areas a plugin can fall under: those of a page. The Catalog area
# (menux) holds no page.
PLUGIN_AREAS = tuple(area for area in permissions.AREAS if area != "menux")
BUSY = ("installing", "updating", "uninstalling")
_USB_ID_RE = re.compile(r"^[0-9a-f]{4}:[0-9a-f]{4}$")
_PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]{0,62}$")
REQUIRES_KEYS = ("dmi_vendor", "dmi_product", "usb")
# Screenshots of the app, published by its project and linked from there.
MAX_SCREENSHOTS = 10
_SCREENSHOT_RE = re.compile(r"^https://[^\s\"'<>]{1,500}$")
# The pieces a block is drawn with, and the formats of their values.
PIECES = ("stat", "key_value", "table", "status_list", "progress", "badge", "text")
FORMATS = ("bytes", "percent", "number", "date", "duration", "boolean")
_BLOCK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def _short(value, limit=100):
    return isinstance(value, str) and 0 < len(value) <= limit


def _fields_ok(item, required, optional=("unit", "format")):
    if not isinstance(item, dict) or any(not _short(item.get(f)) for f in required):
        return False
    if item.get("format") is not None and item.get("format") not in FORMATS:
        return False
    return all(item.get(f) is None or _short(item.get(f)) for f in optional)


def _piece_ok(piece):
    kind = piece.get("piece") if isinstance(piece, dict) else None
    if kind == "stat":
        return _fields_ok(piece, ("label", "value"))
    if kind == "key_value":
        items = piece.get("items")
        return isinstance(items, list) and 0 < len(items) <= 40 and all(_fields_ok(i, ("label", "value")) for i in items)
    if kind == "table":
        columns = piece.get("columns")
        return (_short(piece.get("rows")) and isinstance(columns, list) and 0 < len(columns) <= 12
                and all(_fields_ok(c, ("key", "label")) for c in columns))
    if kind == "status_list":
        return _short(piece.get("rows"))
    if kind == "progress":
        maximum = piece.get("max")
        return (_fields_ok(piece, ("label", "value")) and
                (_short(maximum) or (isinstance(maximum, (int, float)) and not isinstance(maximum, bool) and maximum > 0)))
    if kind in ("badge", "text"):
        return _fields_ok(piece, ("value",), ("label",))
    return False


def _blocks_problems(manifest):
    problems = []
    collector = manifest.get("collector")
    contributes = manifest.get("contributes")
    if collector is not None:
        shape = isinstance(collector, dict)
        interval = collector.get("interval", 300) if shape else None
        timeout = collector.get("timeout", 10) if shape else None
        if (not shape or not _command(collector.get("command"))
                or not isinstance(interval, int) or not 30 <= interval <= 86400
                or not isinstance(timeout, int) or not 1 <= timeout <= 60):
            problems.append("invalid collector")
    if contributes is not None:
        ids = set()
        if not isinstance(contributes, list) or len(contributes) > 10:
            return problems + ["invalid contributes"]
        for block in contributes:
            if (not isinstance(block, dict) or block.get("type") != "block"
                    or not isinstance(block.get("id"), str) or not _BLOCK_ID_RE.match(block["id"])
                    or block["id"] in ids or not _short(block.get("title"))
                    or not isinstance(block.get("layout"), list) or not 0 < len(block["layout"]) <= 10
                    or not all(_piece_ok(piece) for piece in block["layout"])):
                problems.append("invalid contributes")
                break
            ids.add(block["id"])
        if contributes and collector is None:
            problems.append("blocks need a collector")
    return problems
# The state of a plugin while the terminal runs each app command.
_RUNNING = {"install": "installing", "update": "updating", "uninstall": "uninstalling"}
APP_VERSION_SECONDS = 60
_app_versions = {}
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


def valid_id(value):
    return isinstance(value, str) and bool(_ID_RE.match(value)) and value not in _RESERVED_IDS


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit


def _path(value):
    return isinstance(value, str) and value.startswith("/") and len(value) <= 256 and " " not in value


def _command(value):
    """A command of the plugin: a program inside its folder and its arguments."""
    if not isinstance(value, list) or not value or len(value) > 32:
        return False
    if any(not isinstance(part, str) or not part or len(part) > 256 or "\0" in part for part in value):
        return False
    program = value[0]
    return not program.startswith("/") and ".." not in program.split("/")


def validate(manifest, folder):
    """The problems of a manifest, empty when it can be used."""
    if not isinstance(manifest, dict):
        return ["plugin.json is not an object"]
    problems = []
    if manifest.get("schema") != 1:
        problems.append("schema must be 1")
    plugin_id = manifest.get("id")
    if not valid_id(plugin_id):
        problems.append("invalid id")
    elif plugin_id != folder:
        problems.append("id does not match its folder")
    for field, limit in (("name", 64), ("version", 32)):
        if not _text(manifest.get(field), limit):
            problems.append(f"invalid {field}")
    if not api_supported(manifest.get("monitor_api")):
        problems.append("monitor_api does not include this Monitor")
    if manifest.get("description") is not None and not _text(manifest.get("description"), 300):
        problems.append("invalid description")
    permissions_list = manifest.get("permissions", [])
    if not isinstance(permissions_list, list) or any(p not in PERMISSIONS for p in permissions_list):
        problems.append("invalid permissions")
    if manifest.get("page") not in PAGES:
        problems.append("unknown page")
    if manifest.get("area") not in PLUGIN_AREAS:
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
            # An app without a web interface (a service) has no port.
            port = app.get("port")
            if port is not None and (not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535):
                problems.append("invalid app.port")
            elif port in RESERVED_PORTS:
                problems.append("app.port is reserved")
            modes = app.get("modes")
            if not isinstance(modes, list) or not modes or any(m not in MODES for m in modes):
                problems.append("invalid app.modes")
            for field in ("health", "version"):
                if app.get(field) is not None and not _path(app.get(field)):
                    problems.append(f"invalid app.{field}")
            for field in ("install", "update", "uninstall", "standalone"):
                command = app.get(field)
                if command is not None and not _command(command):
                    problems.append(f"invalid app.{field}")
            data = app.get("data", [])
            if not isinstance(data, list) or any(not _path(p) for p in data):
                problems.append("invalid app.data")
    problems += _blocks_problems(manifest)
    packages = manifest.get("packages", [])
    if not isinstance(packages, list) or any(not isinstance(p, str) or not _PACKAGE_RE.match(p) for p in packages):
        problems.append("invalid packages")
    screenshots = manifest.get("screenshots", [])
    if (not isinstance(screenshots, list) or len(screenshots) > MAX_SCREENSHOTS
            or any(not isinstance(u, str) or not _SCREENSHOT_RE.match(u) for u in screenshots)):
        problems.append("invalid screenshots")
    requires = manifest.get("requires")
    if requires is not None:
        if (not isinstance(requires, dict) or not _text(requires.get("label"), 100)
                or not any(key in requires for key in REQUIRES_KEYS)
                or set(requires) - set(REQUIRES_KEYS) - {"label"}):
            problems.append("invalid requires")
        else:
            for key in REQUIRES_KEYS:
                values = requires.get(key, [])
                pattern = _USB_ID_RE if key == "usb" else None
                if (not isinstance(values, list) or any(not _text(v, 64) for v in values)
                        or (pattern and any(not pattern.match(v) for v in values))):
                    problems.append(f"invalid requires.{key}")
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


def texts(plugin_id, language):
    """The texts of a plugin in `language`, falling back to English."""
    table = {}
    for code in ("en", language):
        try:
            with open(os.path.join(PLUGINS_DIR, plugin_id, "lang", f"{code}.json")) as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            table.update({k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)})
    return table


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
        if not valid_id(folder):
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
    return icon_at(os.path.join(PLUGINS_DIR, plugin_id))


def icon_at(folder):
    """The icon.svg of a plugin folder as a data URI, empty when missing or
    too large."""
    try:
        with open(os.path.join(folder, "icon.svg"), "rb") as handle:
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


def _gateway_scheme():
    import plugin_gateway
    return plugin_gateway.scheme()


def page_tabs(page, may_read_area):
    """The app tabs of a page that the caller may see."""
    scheme = _gateway_scheme()
    return [{"id": e["id"], "name": e["name"], "version": e["version"],
             "port": e["gateway_port"], "scheme": scheme, "icon": icon(e["id"])}
            for e in tab_entries() if e["page"] == page and may_read_area(e["area"])]


def frame_sources(host):
    """CSP frame-src sources for the gateways, on the host the browser used
    and with the scheme of the gateways, whatever a reverse proxy in front
    of the Monitor uses."""
    scheme = _gateway_scheme()
    if host.startswith("["):
        hostname = host[:host.index("]") + 1]
    else:
        hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return [f"{scheme}://{hostname}:{e['gateway_port']}" for e in tab_entries()]


def app_version(plugin):
    """The version the installed app reports on its `app.version` endpoint,
    which answers without a sign-in with {"version": "..."}; empty when it
    does not answer. The manifest version is that of the plugin package: the
    app may update itself."""
    manifest = plugin["manifest"] or {}
    app = manifest.get("app") or {}
    if not app.get("version") or not app.get("port") or app.get("runtime") != "host" or status(plugin) != "installed":
        return ""
    key = (plugin["id"], app["port"], app["version"])
    now = time.monotonic()
    cached = _app_versions.get(key)
    if cached and now - cached[0] < APP_VERSION_SECONDS:
        return cached[1]
    version = ""
    connection = http.client.HTTPConnection("127.0.0.1", app["port"], timeout=2)
    try:
        connection.request("GET", app["version"], headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status == 200:
            value = json.loads(response.read(4096) or b"{}").get("version")
            if isinstance(value, str) and re.match(r"^v?[0-9A-Za-z.+-]{1,32}$", value.strip()):
                version = value.strip()
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    _app_versions[key] = (now, version)
    return version


def status(plugin):
    """installed, installing, updating, install_failed or update_failed."""
    return plugin["state"].get("status") or "installed"


def set_enabled(plugin_id, enabled):
    with _lock:
        plugin = _find(plugin_id)
        if enabled and plugin["problems"]:
            raise PluginError("the plugin manifest is not valid")
        if enabled and status(plugin) in BUSY + ("install_failed", "uninstall_failed"):
            raise PluginError("the app of the plugin is not installed")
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
        if tab and not manifest["app"].get("port"):
            raise PluginError("the app has no web interface")
        state = _read_state()
        entry = dict(state.get(plugin_id) or {})
        entry["tab"] = bool(tab)
        if tab and not entry.get("gateway_port"):
            entry["gateway_port"] = _pick_gateway_port(state, plugin_id)
        state[plugin_id] = entry
        _write_state(state)
        return entry


def finish_run(plugin_id, action, exit_code):
    """Record the end of the app command the terminal ran for a plugin.
    Returns whether the state changed."""
    expected = _RUNNING.get(action)
    with _lock:
        state = _read_state()
        entry = state.get(plugin_id)
        if not expected or not isinstance(entry, dict) or entry.get("status") != expected:
            return False
        if action == "uninstall" and exit_code == 0:
            _remove(plugin_id, state)
            return True
        entry = dict(entry)
        if exit_code == 0:
            entry["status"] = "installed"
            entry.pop("error", None)
            if action == "install":
                entry["enabled"] = True
                if entry.get("tab") and not entry.get("gateway_port"):
                    try:
                        entry["gateway_port"] = _pick_gateway_port(state, plugin_id)
                    except PluginError:
                        entry["tab"] = False
        else:
            entry["status"] = f"{action}_failed"
            # A negative code is a signal: the terminal was closed, or the
            # command interrupted, before it ended.
            entry["error"] = (f"the terminal was closed before the {action} command ended"
                              if exit_code < 0 or exit_code == 130
                              else f"the {action} command exited with code {exit_code}")
        state[plugin_id] = entry
        _write_state(state)
        return True


def retry_run(plugin_id):
    """Mark an installation or update that failed, or whose terminal was
    closed, to run its command again."""
    with _lock:
        plugin = _find(plugin_id)
        current = status(plugin)
        action = {"install_failed": "install", "update_failed": "update", "uninstall_failed": "uninstall",
                  "installing": "install", "updating": "update", "uninstalling": "uninstall"}.get(current)
        if not action:
            raise PluginError("nothing to retry")
        state = _read_state()
        entry = dict(state.get(plugin_id) or {})
        entry["status"] = _RUNNING[action]
        entry.pop("error", None)
        state[plugin_id] = entry
        _write_state(state)
        return action


def _remove(plugin_id, state):
    """Delete an installed plugin: its folder and its state. The data its
    app keeps outside the folder is never touched."""
    if not valid_id(plugin_id):
        raise PluginError("invalid plugin id")
    token_id = (state.get(plugin_id) or {}).get("monitor_token_id")
    if token_id:
        import plugin_access
        plugin_access.revoke(token_id)
    import plugin_collector
    plugin_collector.forget(plugin_id)
    shutil.rmtree(os.path.join(PLUGINS_DIR, plugin_id), ignore_errors=True)
    state.pop(plugin_id, None)
    _write_state(state)


def uninstall(plugin_id, force=False):
    """Start uninstalling a plugin. Returns the app command the terminal has
    to run next ("uninstall"), or None when the plugin is already gone.
    `force` removes a plugin whose uninstaller failed without running it
    again: what its app installed stays on the server."""
    with _lock:
        plugin = _find(plugin_id)
        if status(plugin) in ("installing", "updating"):
            raise PluginError("the plugin is busy")
        if force and status(plugin) != "uninstall_failed":
            raise PluginError("only a plugin whose uninstaller failed can be removed without it")
        app = (plugin["manifest"] or {}).get("app") or {}
        state = _read_state()
        if force or not app.get("uninstall"):
            _remove(plugin_id, state)
            return None
        entry = dict(state.get(plugin_id) or {})
        entry.update(status="uninstalling", enabled=False)
        entry.pop("error", None)
        state[plugin_id] = entry
        _write_state(state)
        return "uninstall"


def summary(plugin):
    """What the Monitor shows of an installed plugin."""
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
        "status": status(plugin),
        "error": state.get("error", ""),
        "mode": state.get("mode"),
        "repository": (state.get("source") or {}).get("repository", ""),
        "app": {"runtime": app.get("runtime"), "port": app.get("port")} if app else None,
        "icon": icon(plugin["id"]),
    }
