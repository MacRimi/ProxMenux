"""Where plugins come from: the official ones and the repositories added.

The official plugins are the plugins/ folder of ProxMenux: the installer copies
them to PLUGINS_DIR/official with every version, as it does with the OCI
catalog. Any other repository is a git repository with a repository.json and
one folder per plugin under plugins/, added by the administrator; the Monitor
keeps a shallow clone of each one under PLUGINS_DIR/repositories. Installing a
plugin copies its folder to PLUGINS_DIR/<id> and records where it came from.
Nothing runs until the administrator installs a plugin.
"""
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
import uuid
from urllib.parse import urlsplit

import plugins

REPOS_DIRNAME = "repositories"
OFFICIAL = "official"
# Repositories of other developers wait for the published plugin format: until
# then the Catalog offers only the official plugins and none can be added.
THIRD_PARTY = False
VERSION_FILE = "/usr/local/share/proxmenux/version.txt"
REFRESH_SECONDS = 6 * 3600
GIT_TIMEOUT = 300
# Integrated first: the mode a plugin is installed in unless the
# administrator chooses standalone.
SUPPORTED_MODES = ("integrated", "standalone")
CONFIRM_PERMISSIONS = ("host:service", "root")

_URL_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]{1,250}$")
_refreshing = threading.Lock()


def _repos_dir():
    return os.path.join(plugins.PLUGINS_DIR, REPOS_DIRNAME)


def _official_dir():
    return os.path.join(plugins.PLUGINS_DIR, OFFICIAL)


def _registry_file():
    return os.path.join(plugins.PLUGINS_DIR, "repositories.json")


def normalise_url(url):
    """The canonical form of a repository address, or None when it is not a
    plain HTTPS address without credentials, query or fragment."""
    if not isinstance(url, str) or len(url) > 300:
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    if parts.query or parts.fragment or not _URL_PATH_RE.match(parts.path or ""):
        return None
    if ".." in parts.path.split("/"):
        return None
    path = parts.path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    if not path:
        return None
    host = parts.hostname.lower() + (f":{port}" if port else "")
    return f"https://{host}{path}"


def repository_key(url):
    """The folder name of a repository: its host and path, readable."""
    key = re.sub(r"[^a-z0-9]+", "-", url.split("://", 1)[1].lower()).strip("-")
    return key[:80].strip("-")


def _git(args, cwd=None, timeout=GIT_TIMEOUT):
    """git with no prompts, hooks, symlinks or protocols other than HTTPS."""
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C"})
    command = ["git", "-c", "core.symlinks=false", "-c", "core.hooksPath=" + os.devnull,
               "-c", "submodule.recurse=false", "-c", "protocol.allow=never",
               "-c", "protocol.https.allow=always", *args]
    try:
        result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise plugins.PluginError("git is not installed")
    except subprocess.TimeoutExpired:
        raise plugins.PluginError("the repository took too long to answer")
    if result.returncode != 0:
        lines = [line for line in (result.stderr or "").strip().splitlines() if line.strip()]
        raise plugins.PluginError(lines[-1][:300] if lines else "git failed")
    return result.stdout.strip()


def _read_registry():
    if not THIRD_PARTY:
        return {}
    try:
        with open(_registry_file()) as handle:
            data = json.load(handle)
        registry = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        registry = {}
    registry.pop(OFFICIAL, None)
    return registry


def _write_registry(registry):
    os.makedirs(plugins.PLUGINS_DIR, exist_ok=True)
    temp = _registry_file() + ".tmp"
    with open(temp, "w") as handle:
        json.dump(registry, handle, indent=2, sort_keys=True)
    os.chmod(temp, 0o600)
    os.replace(temp, _registry_file())


def _read_repository_json(folder):
    try:
        with open(os.path.join(folder, "repository.json")) as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        raise plugins.PluginError("the repository has no valid repository.json")
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise plugins.PluginError("repository.json must have schema 1")
    for field in ("name", "maintainer"):
        value = data.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > 64:
            raise plugins.PluginError(f"repository.json has no valid {field}")
    return {"name": data["name"].strip(), "maintainer": data["maintainer"].strip()}


def _clone(url, key):
    """A fresh shallow clone of `url` in its folder, replacing the old one
    only once the new one is complete and valid."""
    os.makedirs(_repos_dir(), exist_ok=True)
    staging = os.path.join(_repos_dir(), f".clone-{uuid.uuid4().hex}")
    try:
        _git(["clone", "--depth", "1", "--no-tags", "--single-branch", "--", url, staging])
        info = _read_repository_json(staging)
        info["commit"] = _git(["rev-parse", "HEAD"], cwd=staging)
        target = os.path.join(_repos_dir(), key)
        old = None
        if os.path.exists(target):
            old = os.path.join(_repos_dir(), f".old-{uuid.uuid4().hex}")
            os.rename(target, old)
        os.rename(staging, target)
        staging = None
        if old:
            shutil.rmtree(old, ignore_errors=True)
        return info
    finally:
        if staging:
            shutil.rmtree(staging, ignore_errors=True)


def _official():
    """The official plugins, when this installation brings them."""
    if not os.path.isdir(_official_dir()):
        return None
    try:
        with open(VERSION_FILE) as handle:
            version = handle.read().strip()[:32]
    except OSError:
        version = ""
    return {"key": OFFICIAL, "url": "", "name": "ProxMenux", "maintainer": "ProxMenux", "official": True,
            "commit": version, "fetched_at": 0, "error": ""}


def repositories():
    """Where plugins come from: the official ones first, then the
    repositories added on this host."""
    registry = _read_registry()
    official = _official()
    result = [official] if official else []
    for key, entry in registry.items():
        result.append({"key": key, "url": entry.get("url", ""), "name": entry.get("name") or entry.get("url", ""),
                       "maintainer": entry.get("maintainer", ""), "official": False,
                       "commit": entry.get("commit", ""), "fetched_at": entry.get("fetched_at", 0),
                       "error": entry.get("error", "")})
    return result[:1 if official else 0] + sorted(result[1 if official else 0:], key=lambda r: r["name"].lower())


def add_repository(url):
    if not THIRD_PARTY:
        raise plugins.PluginError("plugin repositories are not available yet")
    normal = normalise_url(url)
    if not normal:
        raise plugins.PluginError("only HTTPS repository addresses are accepted")
    key = repository_key(normal)
    with plugins._lock:
        registry = _read_registry()
        if key in registry and os.path.isdir(os.path.join(_repos_dir(), key)):
            raise plugins.PluginError("the repository is already added")
    info = _clone(normal, key)
    with plugins._lock:
        registry = _read_registry()
        registry[key] = {**registry.get(key, {}), "url": normal, **info, "fetched_at": int(time.time()), "error": ""}
        _write_registry(registry)
    return key


def remove_repository(key):
    """Forget a repository. Its installed plugins keep working, without updates."""
    with plugins._lock:
        registry = _read_registry()
        if key == OFFICIAL:
            raise plugins.PluginError("the official plugins cannot be removed")
        if key not in registry:
            raise plugins.PluginError("repository not found")
        del registry[key]
        _write_registry(registry)
    shutil.rmtree(os.path.join(_repos_dir(), key), ignore_errors=True)


def refresh(key=None):
    """Fetch the newest commit of one repository, or of every one. The
    official plugins come with ProxMenux updates."""
    registry = _read_registry()
    if key == OFFICIAL:
        return
    keys = [key] if key else list(registry)
    for name in keys:
        entry = registry.get(name)
        if entry is None:
            raise plugins.PluginError("repository not found")
        try:
            info = _clone(entry["url"], name)
            changes = {**info, "error": ""}
        except plugins.PluginError as exc:
            changes = {"error": str(exc)}
        with plugins._lock:
            current = _read_registry()
            if name in current:
                current[name].update(changes, fetched_at=int(time.time()))
                _write_registry(current)


def refresh_if_stale():
    """Start a background refresh when a repository was not fetched for a
    while. Returns whether one is running."""
    now = time.time()
    stale = any(now - (entry.get("fetched_at") or 0) > REFRESH_SECONDS for entry in _read_registry().values())
    if not stale:
        return _refreshing.locked()
    if not _refreshing.acquire(blocking=False):
        return True

    def run():
        try:
            refresh()
        finally:
            _refreshing.release()

    threading.Thread(target=run, daemon=True, name="plugin-repositories").start()
    return True


def version_key(text):
    match = re.match(r"^v?(\d+(?:\.\d+){0,3})(?:-([0-9A-Za-z.-]+))?(?:\+\S*)?$", (text or "").strip())
    if not match:
        return None
    numbers = tuple(int(part) for part in match.group(1).split("."))
    numbers += (0,) * (4 - len(numbers))
    return numbers, 0 if match.group(2) else 1, match.group(2) or ""


def newer(candidate, current):
    a, b = version_key(candidate), version_key(current)
    return a is not None and b is not None and a > b


def package_problems(folder):
    """What makes a plugin folder unsafe to copy: links and special files."""
    problems = []
    for root, dirs, files in os.walk(folder):
        for name in dirs + files:
            mode = os.lstat(os.path.join(root, name)).st_mode
            relative = os.path.relpath(os.path.join(root, name), folder)
            if stat.S_ISLNK(mode):
                problems.append(f"{relative} is a link")
            elif not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                problems.append(f"{relative} is not a regular file")
    return problems[:5]


def _size(folder):
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def _product():
    try:
        import pbs_manager
        return "pbs" if pbs_manager.is_pbs_host() else "pve"
    except Exception:
        return "pve"


def _architecture():
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, "amd64")


UNSUPPORTED = {"product": "the plugin is not for this Proxmox product",
               "architecture": "the plugin is not for this architecture",
               "hardware": "the plugin is not for the hardware of this server",
               "monitor": "the plugin needs a newer ProxMenux Monitor"}
# A plugin that cannot run on this server for these reasons is not offered.
# One for other hardware is shown, with the hardware it needs, so whoever has
# that hardware finds it.
NOT_OFFERED = ("product", "architecture")
DMI_DIR = "/sys/class/dmi/id"
USB_DIR = "/sys/bus/usb/devices"


def _dmi():
    """Vendor and product names of the board, as the firmware reports them."""
    values = {"dmi_vendor": [], "dmi_product": []}
    for key, names in (("dmi_vendor", ("sys_vendor", "board_vendor")), ("dmi_product", ("product_name", "board_name"))):
        for name in names:
            try:
                with open(os.path.join(DMI_DIR, name)) as handle:
                    text = handle.read().strip()
            except OSError:
                continue
            if text:
                values[key].append(text.lower())
    return values


def _usb_ids():
    """The vendor:product id of every USB device connected."""
    found = set()
    try:
        devices = os.listdir(USB_DIR)
    except OSError:
        return found
    for device in devices:
        try:
            with open(os.path.join(USB_DIR, device, "idVendor")) as vendor, \
                 open(os.path.join(USB_DIR, device, "idProduct")) as product:
                found.add(f"{vendor.read().strip().lower()}:{product.read().strip().lower()}")
        except OSError:
            continue
    return found


def hardware_matches(requires):
    """Whether this server has the hardware a plugin requires: every kind of
    condition it lists, each one met by any of its values. DMI names match
    by substring, without case."""
    if not requires:
        return True
    dmi = _dmi()
    for key in ("dmi_vendor", "dmi_product"):
        wanted = [v.lower() for v in requires.get(key) or []]
        if wanted and not any(w in name for w in wanted for name in dmi[key]):
            return False
    usb = [v.lower() for v in requires.get("usb") or []]
    return not usb or bool(set(usb) & _usb_ids())


def _unsupported(manifest):
    """Why this host cannot install a valid plugin (a key of UNSUPPORTED),
    empty when it can."""
    if _product() not in manifest["products"]:
        return "product"
    if _architecture() not in manifest["architectures"]:
        return "architecture"
    if not hardware_matches(manifest.get("requires")):
        return "hardware"
    app = manifest.get("app")
    if app and (app["runtime"] != "host" or not any(mode in SUPPORTED_MODES for mode in app["modes"])):
        return "monitor"
    return ""


def _entries():
    """Every plugin folder of every cloned repository: (repository, folder)."""
    for repo in repositories():
        base = _official_dir() if repo["official"] else os.path.join(_repos_dir(), repo["key"], "plugins")
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for name in names:
            folder = os.path.join(base, name)
            if plugins.valid_id(name) and os.path.isdir(folder) and not os.path.islink(folder):
                yield repo, folder


def _load(folder):
    name = os.path.basename(folder)
    try:
        with open(os.path.join(folder, "plugin.json")) as handle:
            manifest = json.load(handle)
    except (OSError, ValueError):
        return None, ["plugin.json unreadable"]
    return manifest, plugins.validate(manifest, name) + package_problems(folder)


def _describe(plugin_id, manifest, folder):
    """What the Catalog shows of a plugin folder; only the id and empty
    fields when its manifest is not valid."""
    item = {"name": plugin_id, "version": "", "author": "", "license": "", "homepage": "", "description": "",
            "page": "", "permissions": [], "packages": [], "requires": "", "app": None, "size": _size(folder),
            "screenshots": [], "screenshot_credits": [],
            "icon": plugins.icon_at(folder), "unsupported": "", "confirmation": False}
    if manifest is None:
        return item
    app = manifest.get("app")
    item.update({
        "name": manifest["name"], "version": manifest["version"],
        "author": manifest.get("author", ""), "license": manifest.get("license", ""),
        "homepage": manifest.get("homepage", ""), "description": manifest.get("description", ""),
        "page": manifest["page"], "permissions": manifest.get("permissions") or [],
        "packages": manifest.get("packages") or [], "requires": (manifest.get("requires") or {}).get("label", ""),
        "app": {"runtime": app["runtime"], "port": app.get("port"), "modes": app["modes"],
                "data": app.get("data") or [], "installs": bool(app.get("install")),
                "uninstalls": bool(app.get("uninstall"))} if app else None,
        "unsupported": _unsupported(manifest),
        "confirmation": needs_confirmation(manifest),
    })
    item["screenshots"], item["screenshot_credits"] = _screenshots(manifest)
    return item


def _screenshots(manifest):
    """The screenshots of the plugin and where each comes from, cited as the
    Catalog cites those of its other apps."""
    shots = manifest.get("screenshots") or []
    try:
        import catalog_tab
        return catalog_tab._screens(shots, manifest.get("homepage", ""))
    except ImportError:
        return list(shots), [{"label": "", "url": ""} for _ in shots]


def _installed_state(plugin, here):
    state = plugin["state"]
    return {"version": (plugin["manifest"] or {}).get("version", ""), "status": plugins.status(plugin),
            "from_here": here, "enabled": bool(state.get("enabled")), "mode": state.get("mode") or "",
            "integrated": plugins.integrated(plugin),
            "error": state.get("error", ""), "app_version": plugins.app_version(plugin)}


def catalog():
    """The plugins the official folder and the repositories offer, and the
    installed ones that no longer come from any of them, with what the
    Catalog shows."""
    installed = {p["id"]: p for p in plugins.installed()}
    result, offered = [], set()
    for repo, folder in _entries():
        manifest, problems = _load(folder)
        plugin_id = os.path.basename(folder)
        item = {"repository": repo["key"], "repository_name": repo["name"], "official": repo["official"],
                "id": plugin_id, "problems": problems, "orphan": False,
                **_describe(plugin_id, None if problems else manifest, folder)}
        mine = installed.get(plugin_id)
        if mine:
            source = mine["state"].get("source") or {}
            current = (mine["manifest"] or {}).get("version", "")
            same = source.get("repository") == repo["key"]
            if same:
                offered.add(plugin_id)
            item["installed"] = _installed_state(mine, same)
            # Only a version this server can install is offered.
            item["update"] = bool(same and not problems and newer(manifest["version"], current)
                                  and not item["unsupported"])
            if item["update"]:
                item["update_confirmation"] = update_needs_confirmation(mine["manifest"] or {}, manifest)
        elif item["unsupported"] in NOT_OFFERED:
            continue
        result.append(item)
    # An installed plugin whose repository was removed, or that was copied by
    # hand, keeps working without updates and is managed from here too.
    for plugin_id, mine in installed.items():
        if plugin_id in offered:
            continue
        folder = os.path.join(plugins.PLUGINS_DIR, plugin_id)
        source = mine["state"].get("source") or {}
        result.append({"repository": source.get("repository", ""), "repository_name": "", "official": False,
                       "id": plugin_id, "problems": mine["problems"], "orphan": True,
                       **_describe(plugin_id, mine["manifest"], folder),
                       "installed": _installed_state(mine, True), "update": False})
    return result


def _catalog_entry(repository, plugin_id):
    for repo, folder in _entries():
        if repo["key"] == repository and os.path.basename(folder) == plugin_id:
            manifest, problems = _load(folder)
            if problems:
                raise plugins.PluginError("the plugin is not valid: " + "; ".join(problems))
            return repo, folder, manifest
    raise plugins.PluginError("plugin not found in the repository")


def _port_user(port):
    """The process that listens on a TCP port, for the error message."""
    try:
        output = subprocess.run(["ss", "-Hltnp", f"sport = :{port}"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    match = re.search(r'users:\(\("([^"]+)"', output)
    return match.group(1) if match else ""


def _copy(folder, plugin_id):
    """Put a copy of `folder` at PLUGINS_DIR/<id>, replacing the old one."""
    staging = os.path.join(plugins.PLUGINS_DIR, f".staging-{uuid.uuid4().hex}")
    target = os.path.join(plugins.PLUGINS_DIR, plugin_id)
    try:
        shutil.copytree(folder, staging, symlinks=True)
        old = None
        if os.path.exists(target):
            old = os.path.join(plugins.PLUGINS_DIR, f".old-{uuid.uuid4().hex}")
            os.rename(target, old)
        os.rename(staging, target)
        staging = None
        if old:
            shutil.rmtree(old, ignore_errors=True)
    finally:
        if staging:
            shutil.rmtree(staging, ignore_errors=True)


def needs_confirmation(manifest):
    return any(p in CONFIRM_PERMISSIONS for p in manifest.get("permissions") or [])


def update_needs_confirmation(old, new):
    """Whether a new version asks for new permissions, or moves its app to
    another port or runtime, so the administrator confirms it again."""
    old_app, new_app = old.get("app") or {}, new.get("app") or {}
    added = set(new.get("permissions") or []) - set(old.get("permissions") or [])
    added |= set(new.get("packages") or []) - set(old.get("packages") or [])
    return bool(added) or new_app.get("port") != old_app.get("port") \
        or new_app.get("runtime") != old_app.get("runtime")


def _access(plugin_id, manifest, entry, username):
    """The Monitor address and token a plugin that reads the Monitor API
    receives, kept once given. A plugin installed while the Monitor had no
    accounts gets its token at its next install or update once they are on."""
    import plugin_access
    if plugin_access.PERMISSION not in (manifest.get("permissions") or []):
        return
    if "monitor_url" not in entry or (not entry.get("monitor_token") and plugin_access.needs_token()):
        entry.update(plugin_access.grant(plugin_id, username))


def default_mode(app):
    """The mode an app is installed in unless the administrator chooses:
    integrated when it supports it."""
    return next((mode for mode in SUPPORTED_MODES if mode in app["modes"]), None)


def install(repository, plugin_id, mode=None, confirmation="", username=None):
    """Copy a plugin from its repository. Returns the app command the
    terminal has to run next ("install"), or None when nothing is left."""
    repo, folder, manifest = _catalog_entry(repository, plugin_id)
    reason = _unsupported(manifest)
    if reason:
        raise plugins.PluginError(UNSUPPORTED[reason])
    app = manifest.get("app")
    if app:
        mode = mode or default_mode(app)
        if mode not in app["modes"] or mode not in SUPPORTED_MODES:
            raise plugins.PluginError("this installation mode is not available")
    if needs_confirmation(manifest) and confirmation != plugin_id:
        raise plugins.PluginError("type the plugin id to confirm")
    with plugins._lock:
        if os.path.exists(os.path.join(plugins.PLUGINS_DIR, plugin_id)):
            raise plugins.PluginError("a plugin with this id is already installed")
        if app and app.get("port") and not plugins._port_free(app["port"]):
            user = _port_user(app["port"])
            raise plugins.PluginError(f"port {app['port']} is in use" + (f" by {user}" if user else ""))
        _copy(folder, plugin_id)
        run = "install" if app and app.get("install") else None
        state = plugins._read_state()
        entry = {"source": {"repository": repo["key"], "url": repo["url"], "commit": repo["commit"]},
                 "installed_at": int(time.time()), "mode": mode if app else None,
                 "enabled": run is None, "status": "installing" if run else "installed"}
        if app and mode == "integrated":
            # The key that signs, for the app, who opens it from the Monitor.
            entry["app_secret"] = secrets.token_hex(32)
        _access(plugin_id, manifest, entry, username)
        state[plugin_id] = entry
        plugins._write_state(state)
    return run


def update(plugin_id, confirmation="", username=None):
    """Replace an installed plugin with the newer version of its repository.
    Returns the app command the terminal has to run next ("update") or None."""
    with plugins._lock:
        plugin = plugins._find(plugin_id)
        source = plugin["state"].get("source") or {}
        if not source.get("repository"):
            raise plugins.PluginError("the plugin was not installed from a repository")
        if plugins.status(plugin) in ("installing", "updating"):
            raise plugins.PluginError("the plugin is busy")
    repo, folder, manifest = _catalog_entry(source["repository"], plugin_id)
    old = plugin["manifest"] or {}
    if not newer(manifest["version"], old.get("version", "")):
        raise plugins.PluginError("there is no newer version")
    reason = _unsupported(manifest)
    if reason:
        raise plugins.PluginError(UNSUPPORTED[reason])
    app = manifest.get("app")
    if app and plugin["state"].get("mode") not in app["modes"]:
        raise plugins.PluginError("the new version does not support the installed mode")
    if update_needs_confirmation(old, manifest) and confirmation != plugin_id:
        raise plugins.PluginError("the new version asks for new permissions or packages, or moves its app: "
                                  "type the plugin id to confirm")
    with plugins._lock:
        _copy(folder, plugin_id)
        run = "update" if app and app.get("update") else None
        state = plugins._read_state()
        entry = dict(state.get(plugin_id) or {})
        entry["source"] = {"repository": repo["key"], "url": repo["url"], "commit": repo["commit"]}
        entry["updated_at"] = int(time.time())
        entry["status"] = "updating" if run else "installed"
        entry.pop("error", None)
        if entry.get("mode") == "integrated" and not entry.get("app_secret"):
            entry["app_secret"] = secrets.token_hex(32)
        _access(plugin_id, manifest, entry, username)
        state[plugin_id] = entry
        plugins._write_state(state)
    return run


def available_updates():
    """The newer version each installed plugin has in its repository."""
    return {item["id"]: item["version"] for item in catalog() if item.get("update")}
