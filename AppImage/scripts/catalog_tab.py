"""Items of the Monitor's Catalog tab.

The tab lists, in one place, the applications of the OCI catalog the engine is
using and the scripts of Community Scripts, and opens a sheet for each one.
Nothing here installs anything: the sheet's button runs the same terminal flow
as the menu.
"""
from __future__ import annotations

import copy
import fcntl
from functools import lru_cache
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

import lxc_apps
import managed_installs

# Two spellings the OCI index still carries for categories that Community
# Scripts names in full, and the categories of Community Scripts that ProxMenux
# lists under one of its own, as its menu does. An installed script keeps the
# category Community Scripts gives it.
_CATEGORY_ALIASES = {"Monitoring": "Monitoring & Analytics", "Media": "Media & Streaming",
                     "ZigBee, Z-Wave & Matter": "IoT & Smart Home",
                     "Messaging & Queues": "Messaging & Notifications",
                     # An OCI catalog not yet refreshed names its download clients so.
                     "Files & Downloads": "Downloads"}
# Community Scripts files storage and sharing together with download clients;
# the tab lists that category as storage and sharing, and its download
# clients where the OCI image of the same application is, or where the
# `community_scripts` entries of categories.json put them.
_CS_CATEGORY_ALIASES = {"Files & Downloads": "Files & Sharing"}
_SCRIPT_TYPES = {"lxc": "lxc", "vm": "vm", "pve": "host", "addon": "addon", "turnkey": "lxc"}
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_scripts_lock = threading.Lock()
_scripts_cache: tuple[float, list] | None = None
_scripts_renewing = False
_SCRIPTS_TTL = 6 * 3600
_SCRIPTS_DISK = "/var/lib/proxmenux/catalog_scripts.json"


_LANG_DIR = "/usr/local/share/proxmenux/lang"
_lang_lock = threading.Lock()
_lang_cache: dict[str, tuple[float, dict]] = {}


def _translations(language: str) -> dict:
    """The translations the ProxMenux menu uses for the catalog texts, so the
    tab shows a tagline in the same words as the menu."""
    if language == "en" or not re.fullmatch(r"[a-z]{2}(?:_[A-Z]{2})?", str(language or "")):
        return {}
    # The refreshed catalog carries the translations of its own texts, newer
    # than the installed language file for the applications it added.
    catalog = lxc_apps.oci_catalog_dir()
    key = f"{language}:{catalog}"
    with _lang_lock:
        cached = _lang_cache.get(key)
        if cached and time.time() - cached[0] < 600:
            return cached[1]
    loaded = _read_json(os.path.join(_LANG_DIR, f"{language}.json"))
    table = dict(loaded) if isinstance(loaded, dict) else {}
    refreshed = _read_json(os.path.join(catalog, "lang", f"{language}.json"))
    if isinstance(refreshed, dict):
        table.update({k: v for k, v in refreshed.items() if isinstance(k, str) and isinstance(v, str) and v})
    with _lang_lock:
        _lang_cache[key] = (time.time(), table)
    return table


def _tr(table: dict, text) -> str:
    text = str(text or "").strip()
    value = table.get(text)
    return value.strip() if isinstance(value, str) and value.strip() else text


def _category(value) -> str:
    value = str(value or "").strip()
    return _CATEGORY_ALIASES.get(value, value) or "Miscellaneous"


_TAG = re.compile(r"<[^>]+>")


def _plain(value) -> str:
    """Community Scripts writes some texts in HTML; the sheet shows plain text."""
    text = html.unescape(_TAG.sub(" ", str(value or "")))
    return re.sub(r"[ \t]+", " ", text).strip()


def _web_link(value) -> str:
    """A link of Community Scripts as an absolute web address. Some entries
    write a GitHub path without its host; anything else that is not a web
    address is left out, since the sheet would open it inside the Monitor."""
    url = str(value or "").strip()
    if url.startswith(("https://", "http://")):
        return url
    if re.fullmatch(r"[\w.-]+/[\w.-]+/(?:blob|tree)/\S+", url):
        return f"https://github.com/{url}"
    return ""


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# OCI catalog
# ---------------------------------------------------------------------------

def _oci_index() -> list:
    data = _read_json(os.path.join(lxc_apps.oci_catalog_dir(), "index.json")) or {}
    return [item for item in data.get("applications", []) if isinstance(item, dict)]


def _publisher(item: dict) -> dict:
    """Who publishes the image: the project itself, LinuxServer.io or another
    publisher, by the same rule as the OCI menu."""
    provider = str(item.get("provider") or "")
    app_id = str(item.get("id") or "").casefold()
    if provider == "official" or (provider and app_id.startswith(provider.casefold())):
        return {"kind": "official", "name": ""}
    if provider in ("linuxserver.io", "linuxserver"):
        return {"kind": "linuxserver", "name": "LinuxServer.io"}
    return {"kind": "other", "name": provider}


def _oci_architectures(declared) -> list:
    if not isinstance(declared, list):
        return []
    return [a for a in ("amd64", "arm64") if a in declared]


def _oci_item(item: dict, table: dict | None = None) -> dict:
    containers, architectures = _catalog_recipes()[2].get(item["id"], (1, item.get("architectures") or []))
    verification = lxc_apps.oci_verification_details(item, lxc_apps.oci_catalog_verification_entries())
    return {
        "key": f"oci:{item['id']}",
        "kind": "oci",
        "id": item["id"],
        "name": item.get("title") or item["id"],
        "summary": _tr(table or {}, item.get("description")),
        "icon": item.get("icon") or "",
        "category": _category(item.get("category_label")),
        "architectures": architectures,
        "group": "app",
        # An application of several services installs one LXC for each.
        "containers": containers,
        "multi": bool(item.get("multi_container")) or containers > 1,
        "publisher": _publisher(item),
        "shot": _shot(f"oci:{item['id']}"),
        "tested": verification is not None,
        "verification": verification,
        "privileged": bool(item.get("requires_privileged_lxc")),
    }


def _deep_merge(target: dict, overlay: dict) -> None:
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def _recipe_paths(root: str, item: dict) -> tuple[str, str]:
    relative = item.get("template") or ""
    if not relative and str(item.get("curated_path") or "").startswith("catalog/"):
        relative = item["curated_path"][len("catalog/"):]
    return (os.path.join(root, relative) if relative else "",
            os.path.join(root, "overlays", f"{item['id']}.json"))


def _oci_template(item: dict) -> dict:
    """The recipe of an application with its overlay applied, as the engine
    composes it, limited to what the sheet shows."""
    source, override = _recipe_paths(lxc_apps.oci_catalog_dir(), item)
    template = _read_json(source) if source else None
    template = template if isinstance(template, dict) else {}
    overlay = _read_json(override)
    if isinstance(overlay, dict):
        overlay = {k: v for k, v in overlay.items() if k not in ("environment_overrides", "environment_additions")}
        _deep_merge(template, overlay)
    return template


def _text(value) -> str:
    if isinstance(value, dict):
        return str(value.get("en_US") or next(iter(value.values()), "") or "").strip()
    return str(value or "").strip()


_shots_lock = threading.Lock()
_shots_cache: tuple[str, dict, dict, dict] = ("", {}, {}, {})


def _app_key(name: str) -> str:
    """The name of an application compared across sources: without case,
    accents or punctuation, nor "Media Server" or "Dashboard" at the end, as
    the tab compares them to offer the same application from another source."""
    key = "".join(c for c in unicodedata.normalize("NFKD", str(name).casefold()) if not unicodedata.combining(c))
    key = re.sub(r"[^a-z0-9]", "", key)
    # Community Scripts names its Alpine builds "Alpine-<application>".
    if key.startswith("alpine") and len(key) > len("alpine") + 2:
        key = key[len("alpine"):]
    for suffix in ("mediaserver", "dashboard"):
        if key.endswith(suffix) and len(key) > len(suffix) + 2:
            key = key[:-len(suffix)]
    return key


def _catalog_recipes() -> tuple[dict, dict, dict]:
    """What the cards need from the recipes, read once for each version of
    the catalog: the screenshots of every application that has them, the
    applications by their compared name, and the number of containers and
    supported architectures of each recipe."""
    global _shots_cache
    root = lxc_apps.oci_catalog_dir()
    with _shots_lock:
        if _shots_cache[0] == root:
            return _shots_cache[1], _shots_cache[2], _shots_cache[3]
    shots: dict = {}
    by_name: dict = {}
    recipes: dict = {}
    for item in _oci_index():
        if not item.get("id") or item.get("hidden") or not item.get("automatic_install_candidate"):
            continue
        template = _oci_template(item)
        ui = template.get("catalog_ui") or {}
        services = [x for x in (template.get("compose_stack") or {}).get("services") or [] if isinstance(x, dict)]
        # As in the OCI menu, the recipe with its overlay takes precedence
        # over the imported index, even when it removes ARM support.
        declared = ui.get("architectures", item.get("architectures"))
        recipes[item["id"]] = (max(len(services), 1), _oci_architectures(declared))
        listed = [u for u in ui.get("screenshots") or [] if isinstance(u, str) and u.startswith("https://")]
        if listed:
            shots[item["id"]] = listed
        by_name.setdefault(_app_key(item.get("title") or item["id"]), []).append(item)
    # The project's own image first, as the tab lists them.
    rank = {"official": 0, "linuxserver": 1, "other": 2}
    for items in by_name.values():
        items.sort(key=lambda i: rank[_publisher(i)["kind"]])
    with _shots_lock:
        _shots_cache = (root, shots, {key: [i["id"] for i in items] for key, items in by_name.items()}, recipes)
        return shots, _shots_cache[2], recipes


@lru_cache(maxsize=2048)
def _recipe_key(path: str, stamp: tuple) -> str:
    with open(path, encoding="utf-8") as handle:
        key = json.load(handle).get("id")
    return key if isinstance(key, str) else ""


def _file_key(path: str) -> str:
    # A host upgrade can replace a catalog at the same path. Cache only the
    # id from each unchanged file, never whether it is installed.
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return ""
    return _recipe_key(path, (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size))


@lxc_apps.oci_catalog_snapshot()
def installed_oci() -> dict:
    """Only public ids for this catalog and the containers of each one,
    fresh even on an unchanged catalog.
    Run the same reader as the wizard, also after a host engine upgrade."""
    helper = os.path.join(lxc_apps._OCI_ENGINE_DIR, "remote", "oci_catalog_installed.py")
    try:
        os.stat(helper)
    except FileNotFoundError:
        return {"installed": [], "supported": False}  # Older host engine.
    result = subprocess.run([sys.executable, helper, "--guests"], capture_output=True, timeout=10, check=True)
    # An engine before --guests ignores it and prints only the recipe ids.
    keys = json.loads(result.stdout)
    guests = keys if isinstance(keys, dict) else None
    if (not isinstance(keys, (list, dict)) or not all(isinstance(key, str) and key for key in keys)
            or guests and not all(isinstance(ids, list) and all(type(vmid) is int for vmid in ids)
                                  for ids in guests.values())):
        raise ValueError("Invalid OCI inventory")
    if not keys:
        return {"installed": []}
    installed = set(keys)
    root = lxc_apps.oci_catalog_dir()
    found = {}
    with open(os.path.join(root, "index.json"), encoding="utf-8") as handle:
        items = json.load(handle)["applications"]
    for item in items:
        if not item.get("id") or item.get("hidden") or not item.get("automatic_install_candidate"):
            continue
        # Some entries have no template_id. Use the same files as the sheet,
        # with the overlay taking precedence over the original recipe.
        source, override = _recipe_paths(root, item)
        key = _file_key(override) or _file_key(source)
        if key in installed:
            found[item["id"]] = guests[key] if guests else []
    reply = {"installed": sorted(found)}
    return reply if guests is None else {**reply, "guests": found}


def valid_oci_selection(keys: list[str]) -> bool:
    return 1 <= len(keys) <= 50 and all(key.startswith("oci:") and _SAFE_ID.fullmatch(key[4:]) for key in keys)


def _pve_supports_oci() -> bool:
    # Same gate as scripts/oci/oci_manager_apps.sh. The menu can install
    # skopeo on first use and a preview must not install dependencies.
    version = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", "pve-manager"],
                                      text=True, timeout=3, stderr=subprocess.DEVNULL)
    match = re.match(r"^(\d+)\.(\d+)", version)
    return bool(match and (int(match[1]), int(match[2])) >= (9, 1))


def oci_install_plan(keys: list[str]) -> dict:
    """Preview only. The wizard still checks the installation under its lock."""
    if _product() != "pve" or not _pve_supports_oci():
        raise RuntimeError("OCI inventory unavailable")
    # Keep the host engine and its registry configuration out of the Monitor.
    helper = os.path.join(os.path.dirname(__file__), "catalog_oci_plan.py")
    result = subprocess.run([sys.executable, "-B", helper, lxc_apps._OCI_ENGINE_DIR, *(key[4:] for key in keys)],
                            capture_output=True, timeout=15, check=True)
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or len(rows) != len(keys):
        raise ValueError("Invalid OCI installation plan")
    items = []
    for key, row in zip(keys, rows):
        if (not isinstance(row, dict)
                or row.get("status") not in ("installed", "unavailable", "duplicate", "needs_input")
                or not isinstance(row.get("queue_modes"), list)
                or any(mode not in ("custom", "unattended") for mode in row["queue_modes"])):
            raise ValueError("Invalid OCI installation plan")
        items.append({"key": key, "status": row["status"], "queue_modes": row["queue_modes"]})
    return {"items": items, "interactive": [row["key"] for row in items if row["status"] == "needs_input"]}


_same_lock = threading.Lock()
_same_cache: tuple[str, dict, dict, dict, dict, dict] = ("", {}, {}, {}, {}, {})


def _same_apps() -> tuple[dict, dict, dict, dict, dict]:
    """Which items are the same application, read once for each version of
    the catalog. Names compared as `_app_key` does join most of them; the
    `same_application` groups of categories.json join those whose names
    differ. Returns the group of each listed item, the group of each name
    those groups cover, the category of each group that has an OCI image
    (the one the tab files it under, whatever the other sources say), the
    OCI images of each group in the order the tab lists them, and the
    category of each script categories.json files apart from Community
    Scripts when no OCI image is the same application."""
    global _same_cache
    root = lxc_apps.oci_catalog_dir()
    with _same_lock:
        if _same_cache[0] == root:
            return _same_cache[1:]
    oci = [i for i in _oci_index() if i.get("id") and not i.get("hidden") and i.get("automatic_install_candidate")]
    titles = {i["id"]: i.get("title") or i["id"] for i in oci}
    listed: dict = {}
    names: dict = {}
    data = _read_json(os.path.join(root, "categories.json")) or {}
    for group in data.get("same_application") or []:
        keys = [k for k in group if isinstance(k, str)] if isinstance(group, list) else []
        if not keys:
            continue
        for key in keys:
            listed.setdefault(key, keys[0])
            if key.startswith("oci:") and key[4:] in titles:
                names.setdefault(_app_key(titles[key[4:]]), keys[0])
    # Applications that share a name with another one and are not the same.
    for key in data.get("distinct_application") or []:
        if isinstance(key, str):
            listed[key] = key
    rank = {"official": 0, "linuxserver": 1, "other": 2}
    members: dict = {}
    for item in oci:
        key = f"oci:{item['id']}"
        name = _app_key(titles[item["id"]])
        group = listed.get(key) or names.get(name) or name
        members.setdefault(group, []).append(item)
    categories = {}
    for group, items in members.items():
        # The first image a group of categories.json names sets its
        # category; otherwise the project's own image, as the tab lists them.
        first = next((i for i in items if f"oci:{i['id']}" == group), None)
        items.sort(key=lambda i: rank[_publisher(i)["kind"]])
        categories[group] = _category((first or items[0]).get("category_label"))
    labels = data.get("labels") if isinstance(data.get("labels"), dict) else {}
    scripts = data.get("community_scripts") if isinstance(data.get("community_scripts"), dict) else {}
    filed = {slug: labels[key] for slug, key in scripts.items() if isinstance(key, str) and isinstance(labels.get(key), str)}
    result = (listed, names, categories, {group: [i["id"] for i in items] for group, items in members.items()}, filed)
    with _same_lock:
        _same_cache = (root, *result)
    return result


def _same_group(key: str, name: str) -> str:
    listed, names, _, _, _ = _same_apps()
    name_key = _app_key(name)
    return listed.get(key) or names.get(name_key) or name_key


def _as_same_app(item: dict) -> dict:
    """An application with the group of the same one from other sources and,
    when an OCI image is among them, the category of that image."""
    if item.get("group") != "app":
        return item
    group = _same_group(item["key"], item["name"])
    # The OCI image sets the category; without one, the VM the menu creates.
    category = _same_apps()[2].get(group)
    if not category and item.get("kind") == "cs":
        category = _menu_vm_categories().get(group) or _same_apps()[4].get(item["id"])
    return {**item, "same": group, **({"category": category} if category else {})}


_menu_vm_cache: tuple = (None, None, {})


def _menu_vm_categories() -> dict:
    """The category of each VM the menu creates itself, by its group; worked
    out again only when the options or the catalog change."""
    global _menu_vm_cache
    options, root = _options("en"), lxc_apps.oci_catalog_dir()
    if _menu_vm_cache[0] is options and _menu_vm_cache[1] == root:
        return _menu_vm_cache[2]
    result: dict = {}
    for option in options:
        if option.get("group") == "app" and option.get("via") != "community-scripts" and option.get("category"):
            name = option.get("name") or option.get("title") or ""
            result.setdefault(_same_group(f"pmx:{option['key']}", name), option["category"])
    _menu_vm_cache = (options, root, result)
    return result


def _catalog_shots() -> tuple[dict, dict]:
    shots, by_name, _ = _catalog_recipes()
    return shots, by_name


def _oci_screens(app_id: str) -> list:
    """The screenshots of an OCI application, from its recipe."""
    return _catalog_shots()[0].get(app_id, [])


def _cs_screens(slug: str, name: str) -> list:
    """The screenshots of a Community Scripts script: those of the same
    application in the OCI catalog."""
    for app_id in _same_apps()[3].get(_same_group(f"cs:{slug}", name), []):
        screens = _oci_screens(app_id)
        if screens:
            return screens
    return []


def _credit(url: str, repository: str = "", given: dict | None = None) -> dict:
    """Where a screenshot comes from, cited under the image: its repository,
    the site of the project, or the author and license a file carries."""
    if given:
        parts = ["Wikimedia Commons" if "wikimedia.org" in url else "", given.get("author") or "", given.get("license") or ""]
        return {"label": " · ".join(p for p in parts if p), "url": given.get("page") or url}
    match = re.match(r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/", url)
    if match:
        return {"label": f"github.com/{match.group(1)}/{match.group(2)}",
                "url": f"https://github.com/{match.group(1)}/{match.group(2)}"}
    if re.match(r"https://(user-images\.githubusercontent\.com|private-user-images\.githubusercontent\.com|github\.com/user-attachments)/", url):
        # Attached to a README: the project's repository, when the sheet
        # links the project and not the image that packages it.
        found = re.match(r"https://github\.com/([^/]+)/([^/#?]+)", repository or "")
        if found and found.group(1).lower() not in ("linuxserver", "hotio", "jlesage"):
            return {"label": f"github.com/{found.group(1)}/{found.group(2)}",
                    "url": f"https://github.com/{found.group(1)}/{found.group(2)}"}
        return {"label": "GitHub", "url": url}
    host = urllib.parse.urlparse(url).netloc
    return {"label": host[4:] if host.startswith("www.") else host, "url": f"https://{host}/"}


def _screens(entries, repository: str = "") -> tuple[list, list]:
    """The screenshots of a sheet and the credit of each one. An entry is its
    address, or an object with the address and its own credit."""
    shots, credits = [], []
    for entry in entries or []:
        given = entry if isinstance(entry, dict) else None
        url = given.get("url") if given else entry
        if isinstance(url, str) and url.startswith("https://") and url not in shots:
            shots.append(url)
            credits.append(_credit(url, repository, given))
    return shots, credits


def _shot(key: str, name: str = "") -> str:
    """The first screenshot of an item, for the featured banner."""
    kind, _, item_id = key.partition(":")
    screens = _oci_screens(item_id) if kind == "oci" else _cs_screens(item_id, name)
    return screens[0] if screens else ""


def _gpu_need(template: dict) -> str:
    """What the recipe says about a GPU: "nvidia" when the application
    cannot run without an NVIDIA GPU, "optional" when the installation offers
    one for acceleration, or "" when it does not use any."""
    proxmox = template.get("proxmox") or {}
    passthrough = str((proxmox.get("deployment_profile") or {}).get("gpu_passthrough") or "")
    requests = [r for r in (proxmox.get("installer_profile") or {}).get("device_requests") or [] if isinstance(r, dict)]
    if passthrough == "required-nvidia" or any(r.get("kind") == "nvidia-runtime" and r.get("required_for_runtime")
                                               for r in requests):
        return "nvidia"
    if passthrough == "installer-selection":
        return "optional"
    return ""


def _oci_detail(app_id: str, language: str = "en") -> dict | None:
    item = next((i for i in _oci_index() if i.get("id") == app_id and not i.get("hidden")), None)
    if not item:
        return None
    template = _oci_template(item)
    table = _translations(language)
    ui = template.get("catalog_ui") or {}
    contract = template.get("container_contract") or {}
    defaults = (template.get("proxmox") or {}).get("defaults") or {}
    stack = template.get("compose_stack") or {}
    services = [s for s in stack.get("services") or [] if isinstance(s, dict)]
    volumes = []
    for volume in contract.get("volumes") or []:
        if not isinstance(volume, dict) or not volume.get("container_path"):
            continue
        volumes.append({
            "path": volume["container_path"],
            "mode": volume.get("default") or "",
            "size_gb": (volume.get("managed_volume") or {}).get("default_size_gb"),
            "choices": volume.get("installation_choice") or [],
        })
    # A suite installs the applications the user picks, each in its own LXC:
    # what the recipe says of its first container is not the suite's.
    profile = (template.get("proxmox") or {}).get("installer_profile") or {}
    suite = None
    if profile.get("stack_driver") == "arr-suite":
        titles = {i.get("id"): i.get("title") for i in _oci_index()}
        defaults = set(profile.get("default_applications") or [])
        players = (profile.get("media_players") or {}).get("choices") or ["jellyfin", "plex", "emby"]
        suite = {
            "applications": [{"name": titles.get(a) or a.capitalize(), "default": a in defaults}
                             for a in profile.get("applications") or [] if isinstance(a, str)],
            "players": [titles.get(a) or a.capitalize() for a in players if isinstance(a, str) and a != "none"],
        }
        contract, defaults, volumes = {}, {}, []
    # An amd64 host lists even ARM-only recipes. Installing, unlike listing,
    # requires explicit support in the recipe itself on both architectures.
    architectures = _oci_architectures(ui.get("architectures"))
    detail = {
        **_oci_item(item, table),
        "architectures": architectures,
        "suite": suite,
        "tagline": _tr(table, _text(ui.get("tagline"))),
        "about": _tr(table, _text(ui.get("description")) or item.get("description")),
        "notes": [_tr(table, t) for t in ui.get("tips") or [] if str(t).strip()],
        **dict(zip(("screenshots", "screenshot_credits"),
                   _screens(ui.get("screenshots"), ui.get("repository") or item.get("repository") or ""))),
        "links": {
            "website": ui.get("website") or item.get("website") or "",
            "documentation": ui.get("documentation") or "",
            "repository": ui.get("repository") or item.get("repository") or "",
        },
        "image": "" if suite else ((contract.get("image") or {}).get("reference")) or item.get("main_image") or "",
        "ports": [{"port": p.get("container_port"), "protocol": p.get("protocol") or "tcp"}
                  for p in contract.get("ports") or [] if isinstance(p, dict) and p.get("container_port")],
        "resources": {
            "cores": defaults.get("cores"),
            "memory_mb": defaults.get("memory_mb"),
            "swap_mb": defaults.get("swap_mb"),
            "disk_gb": defaults.get("rootfs_size_gb"),
        },
        "unprivileged": defaults.get("unprivileged", True) is not False,
        "volumes": volumes,
        "services": [{"name": s.get("name"), "role": s.get("role") or ("main" if s.get("is_main") else ""),
                      "main": bool(s.get("is_main")), "image": str(s.get("image") or "")}
                     for s in sorted(services, key=lambda x: (not x.get("is_main"), x.get("vmid_offset") or 0))],
        "credentials": [c.get("label") for c in (template.get("first_run") or {}).get("credentials") or []
                        if isinstance(c, dict) and c.get("label")],
        "installable": bool(item.get("automatic_install_candidate")) and _host_architecture() in architectures,
        "gpu": _gpu_need(template),
    }
    return detail


# ---------------------------------------------------------------------------
# Community Scripts
# ---------------------------------------------------------------------------

def _download_scripts(timeout: int) -> list:
    request = urllib.request.Request(managed_installs._HELPERS_CACHE_URL,
                                     headers={"User-Agent": "ProxMenux-Monitor"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = json.loads(response.read().decode("utf-8"))
    if not isinstance(raw, list):
        raise ValueError("unexpected catalog")
    return raw


def _keep_scripts(raw: list) -> None:
    """The new catalog in memory and on disk, for the next start."""
    global _scripts_cache
    now = time.time()
    _scripts_cache = (now, raw)
    try:
        os.makedirs(os.path.dirname(_SCRIPTS_DISK), exist_ok=True)
        tmp = f"{_SCRIPTS_DISK}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"ts": now, "scripts": raw}, handle)
        os.replace(tmp, _SCRIPTS_DISK)
    except OSError:
        pass


def _renew_scripts() -> None:
    global _scripts_renewing, _scripts_cache
    try:
        raw = _download_scripts(20)
        with _scripts_lock:
            _keep_scripts(raw)
    except Exception:
        with _scripts_lock:
            # Try again in five minutes, still serving the copy there is.
            if _scripts_cache:
                _scripts_cache = (time.time() - _SCRIPTS_TTL + 300, _scripts_cache[1])
    finally:
        _scripts_renewing = False


def _scripts_raw() -> list:
    """The full Community Scripts catalog ProxMenux publishes, the same file
    the menu reads. The copy there is, in memory or on disk, is served at once
    and renewed in the background after six hours; only a host that never had
    one waits for the download."""
    global _scripts_cache, _scripts_renewing
    with _scripts_lock:
        if _scripts_cache is None:
            disk = _read_json(_SCRIPTS_DISK) or {}
            if isinstance(disk.get("scripts"), list):
                _scripts_cache = (float(disk.get("ts") or 0), disk["scripts"])
        if _scripts_cache is not None:
            if time.time() - _scripts_cache[0] >= _SCRIPTS_TTL and not _scripts_renewing:
                _scripts_renewing = True
                threading.Thread(target=_renew_scripts, daemon=True).start()
            return _scripts_cache[1]
        try:
            raw = _download_scripts(5)
            _keep_scripts(raw)
            return raw
        except Exception:
            # Nothing to show yet: try again in five minutes.
            _scripts_cache = (time.time() - _SCRIPTS_TTL + 300, [])
            return []


def warm() -> None:
    """Prepare the list once when the Monitor starts, in English and in the
    language of ProxMenux, so the first visit to the tab finds it ready."""
    config = _read_json("/usr/local/share/proxmenux/config.json") or {}
    for language in dict.fromkeys(["en", _language(config.get("language") or "en")]):
        try:
            list_items(language)
        except Exception:
            pass


def _script_entries() -> dict:
    """One entry per script; a script with several OS variants is listed once."""
    entries: dict = {}
    for entry in _scripts_raw():
        if isinstance(entry, dict) and entry.get("slug") and entry.get("slug") not in entries:
            entries[entry["slug"]] = entry
    return entries


# Tools of Community Scripts: the scripts that manage the host itself, the ones
# Community Scripts files under Host Management or has not filed yet. A host
# script filed under another category, such as a monitoring collector, is an
# application of that category.
_CS_SECTION_PREFIX = "cs:"
_CS_UNFILED_TOOLS = "Host Management"


def _script_item(entry: dict) -> dict:
    names = entry.get("category_names") or []
    kind = _SCRIPT_TYPES.get(str(entry.get("type") or ""), "lxc")
    # A host management script is a tool; any other script, an add-on or a
    # host script filed under another category included, is an application.
    tool = kind == "host" and (not names or names[0] == _CS_UNFILED_TOOLS)
    return {
        "key": f"cs:{entry['slug']}",
        "kind": "cs",
        "id": entry["slug"],
        "name": entry.get("name") or entry["slug"],
        "summary": _plain(entry.get("desc")),
        "icon": entry.get("logo") or "",
        "category": _category(_CS_CATEGORY_ALIASES.get(names[0], names[0]) if names else ""),
        "architectures": ["amd64", "arm64"] if entry.get("has_arm") else ["amd64"],
        "type": kind,
        "group": "tool" if tool else "app",
        "section": f"{_CS_SECTION_PREFIX}{names[0] if names else _CS_UNFILED_TOOLS}" if tool else "",
        "runs_in": [str(x) for x in entry.get("execute_in") or [] if isinstance(x, str)],
        "shot": _shot(f"cs:{entry['slug']}", entry.get("name") or entry["slug"]),
        "updateable": bool(entry.get("updateable")),
        "privileged": bool(entry.get("privileged")),
    }


def _script_detail(slug: str) -> dict | None:
    entry = _script_entries().get(slug)
    if not entry:
        return None
    # Resources, version and dates come from the published catalog: the
    # Community Scripts API is only queried by ProxMenux's own GitHub Action.
    resources = entry.get("resources") if isinstance(entry.get("resources"), dict) else {}
    notes = [{"type": "warning", "text": _plain(n)} for n in entry.get("warnings") or [] if _plain(n)]
    notes += [{"type": "info", "text": _plain(n)} for n in entry.get("notes") or [] if _plain(n)]
    credentials = entry.get("default_credentials") if isinstance(entry.get("default_credentials"), dict) else {}
    script = entry.get("script") or ""
    return {
        **_script_item(entry),
        "about": _plain(entry.get("desc")),
        "notes": notes,
        # Their texts are kept; only the application's own screenshots are added.
        **dict(zip(("screenshots", "screenshot_credits"), _screens(_cs_screens(slug, entry.get("name") or slug)))),
        "links": {
            "community": f"https://community-scripts.org/scripts/{urllib.parse.quote(slug)}",
            "website": _web_link(entry.get("website")),
            "documentation": _web_link(entry.get("documentation")),
            "repository": _web_link(entry.get("repository")),
            "script": f"https://github.com/community-scripts/ProxmoxVE/blob/main/{script}" if script else "",
        },
        "ports": [{"port": entry.get("port"), "protocol": "tcp"}] if entry.get("port") else [],
        "resources": {
            "cores": resources.get("cpu"),
            "memory_mb": resources.get("ram"),
            "disk_gb": resources.get("hdd"),
            "os": " ".join(str(v) for v in (resources.get("os"), resources.get("version")) if v),
        },
        "config_path": entry.get("config_path") or entry.get("method_config_path") or "",
        "version": entry.get("version") or "",
        "last_change": entry.get("last_update_commit") or "",
        "updated": entry.get("script_updated") or "",
        "default_login": ({"username": str(credentials.get("username") or ""),
                           "password": str(credentials.get("password") or "")}
                          if credentials.get("username") or credentials.get("password") else None),
    }


# ---------------------------------------------------------------------------
# ProxMenux options: the same list the menu search uses
# ---------------------------------------------------------------------------

_MENUS = "/usr/local/share/proxmenux/scripts/menus"
_options_lock = threading.Lock()
_options_cache: dict[str, tuple[float, list]] = {}
_OPTIONS_TTL = 600
_DOCS_BASE = "https://proxmenux.com"


def _language(value) -> str:
    value = str(value or "en").split("-", 1)[0].lower()
    return value if re.fullmatch(r"[a-z]{2}", value) else "en"


def _options(language: str) -> list:
    """The menu's own options, as the menu search lists them, in a language."""
    with _options_lock:
        cached = _options_cache.get(language)
        if cached and time.time() - cached[0] < _OPTIONS_TTL:
            return cached[1]
    options: list = []
    try:
        result = subprocess.run([sys.executable, os.path.join(_MENUS, "search_menu.py"), "--list", "--language", language],
                                capture_output=True, text=True, timeout=20)
        if result.returncode == 0:
            loaded = json.loads(result.stdout)
            options = [o for o in loaded if isinstance(o, dict) and o.get("key")]
    except (OSError, subprocess.SubprocessError, ValueError):
        options = []
    with _options_lock:
        _options_cache[language] = (time.time(), options)
    return options


_sections_lock = threading.Lock()
_sections_cache: dict[str, tuple[float, list]] = {}


def _sections(language: str) -> list:
    """The sections of the main menu the tab shows, in the menu's order, with
    the Community Scripts scripts each menu offers itself."""
    with _sections_lock:
        cached = _sections_cache.get(language)
        if cached and time.time() - cached[0] < _OPTIONS_TTL:
            return cached[1]
    sections: list = []
    try:
        result = subprocess.run([sys.executable, os.path.join(_MENUS, "search_menu.py"), "--sections", "--language", language],
                                capture_output=True, text=True, timeout=20)
        if result.returncode == 0:
            loaded = json.loads(result.stdout)
            sections = [s for s in loaded if isinstance(s, dict) and s.get("name")]
    except (OSError, subprocess.SubprocessError, ValueError):
        sections = []
    with _sections_lock:
        _sections_cache[language] = (time.time(), sections)
    return sections


_docs_cache: tuple[float, dict] = (0.0, {})


def _docs_text(page: str, language: str) -> str:
    """The short description of a documentation page, in a language."""
    global _docs_cache
    path = os.path.join(_MENUS, "option_docs.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return ""
    if mtime != _docs_cache[0]:
        loaded = _read_json(path)
        _docs_cache = (mtime, loaded if isinstance(loaded, dict) else {})
    texts = _docs_cache[1].get(page) or {}
    return texts.get(language) or texts.get("en") or ""


def _option_text(option: dict, language: str) -> str:
    """What the docs say of an option: the section that explains it, or else
    its page."""
    return _docs_text(option.get("explains") or "", language) or _docs_text(option.get("docs") or "", language)


def _includes(option: dict) -> list:
    """The names of the settings a script applies or offers, by group."""
    groups = []
    for group in option.get("includes") or []:
        if not isinstance(group, dict):
            continue
        items = [i for i in group.get("items") or [] if isinstance(i, str) and i.strip()]
        if items:
            groups.append({"group": str(group.get("group") or ""), "items": items})
    return groups


def _maintainer(value) -> dict | None:
    if not isinstance(value, dict) or not value.get("name"):
        return None
    url = str(value.get("url") or "")
    return {"name": str(value["name"]), "url": url if url.startswith("https://") else ""}


def _option_item(option: dict, language: str = "en") -> dict:
    # A VM the menu creates is an application, with its logo and category;
    # any other option is a task, shown with its menu as category.
    app = option.get("group") == "app"
    icon = str(option.get("icon") or "")
    return {
        "key": f"pmx:{option['key']}",
        "kind": "pmx",
        "id": option["key"],
        "name": option.get("name") or option.get("title") or "",
        "summary": option.get("description") or _option_text(option, language),
        "icon": icon if icon.startswith("https://") else "",
        "category": (option.get("category") if app else "") or option.get("kind") or "",
        # Only an option that cannot run everywhere declares its architectures.
        "architectures": [a for a in option.get("architectures") or [] if a in ("amd64", "arm64")],
        "type": option.get("type") or "",
        "group": "app" if app else "tool",
        # The section of the main menu it belongs to; opening the section
        # lists it when its menu does, a search finds it anyway. A VM its
        # menu lists, as macOS, is there as well as in its category.
        "section": option.get("section") or "",
        "browse": bool(option.get("browse")),
        "order": option.get("order") if isinstance(option.get("order"), int) else 0,
        # Listed apart, as the menu lists its external scripts; and who
        # maintains it, when the script is not in the ProxMenux repository.
        "apart": bool(option.get("apart")),
        "third_party": _maintainer(option.get("third_party")),
        "terms": option.get("terms") or "",
        # Opened at once instead of its sheet: in the terminal, or with the
        # Monitor's own LXC wizard.
        "opens": option.get("catalog_opens") if option.get("catalog_opens") in ("terminal", "plain-lxc", "cloud-vm", "cloud-vm-template") else "",
        # A symbol of the Catalog that says what a tool is, beside the mark of ProxMenux.
        "symbol": symbol if re.fullmatch(r"[a-z][a-z-]{0,31}", symbol := str(option.get("symbol") or "")) else "",
    }


def _option_detail(key: str, language: str) -> dict | None:
    option = next((o for o in _options(language) if o.get("key") == key), None)
    if not option:
        return None
    page = option.get("docs") or ""
    explained = _option_text(option, language)
    resources = option.get("resources") if isinstance(option.get("resources"), dict) else {}
    return {
        **_option_item(option, language),
        # A VM says what the system is, then what ProxMenux does; the page of
        # the documentation is shared by every system of its kind, so it stays
        # a link. Any other option is explained by its page.
        "about": option.get("about") or option.get("description") or explained,
        "explained": option.get("description") if option.get("about")
        else ("" if option.get("group") == "app" else explained if option.get("description") else ""),
        "notes": [{"type": "info", "text": n} for n in option.get("notes") or [] if isinstance(n, str) and n.strip()],
        "releases": [r for r in option.get("releases") or [] if isinstance(r, str)],
        # Third-party scripts it runs in one of its steps.
        "uses_third_party": [m for m in (_maintainer(u) for u in option.get("uses") or []) if m],
        # The settings of the automated and of the customizable post-install.
        "includes": _includes(option),
        "includes_kind": "applies" if page == "post-install/automated" else "offers",
        **dict(zip(("screenshots", "screenshot_credits"),
                   _screens(option.get("screenshots"), str((option.get("links") or {}).get("repository") or "")))),
        # The system's own pages, then the ProxMenux page of the option.
        "links": {
            **{key: url for key, url in (option.get("links") if isinstance(option.get("links"), dict) else {}).items()
               if key in ("website", "documentation", "repository") and isinstance(url, str) and url.startswith("https://")},
            "proxmenux": f"{_DOCS_BASE}/{language}/docs/{re.sub(r'/?index$', '', page)}" if page else "",
        },
        "ports": [],
        "resources": {k: v for k, v in resources.items() if k in ("cores", "memory_mb", "disk_gb") and isinstance(v, int)},
        # Where an option lives in the menu helps to find it there; a system
        # is opened from its card.
        "menu": "" if option.get("group") == "app" else option.get("kind") or "",
    }


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------

def _product() -> str:
    """The Proxmox product of this host: pve, or pbs for a Backup Server."""
    try:
        import pbs_manager
        return "pbs" if pbs_manager.is_pbs_host() else "pve"
    except Exception:
        return "pve"


def _host_architecture() -> str:
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, "amd64")


def _for_this_architecture(architectures, architecture: str) -> bool:
    """On an ARM host only what declares ARM support is offered: anything
    else would fail to install. An amd64 host keeps every item."""
    return architecture != "arm64" or "arm64" in (architectures or [])


def _runs_here(entry: dict, product: str) -> bool:
    """Whether a Community Scripts script is meant for this host: PVE runs the
    ones for itself and the ones installed in its containers and VMs; a PBS,
    PMG or PDM script is left out on any other product."""
    where = {str(x) for x in entry.get("execute_in") or [] if isinstance(x, str)}
    if not where:
        return product == "pve"
    return product in where or (product == "pve" and bool(where & {"lxc", "vm"}))


# The tab refreshes the OCI catalog the way the OCI menu does: the engine's
# own worker runs on its own, at most once every six hours, and the tab keeps
# showing the current catalog meanwhile. A newer catalog replaces it quietly.
# The refresh button forces the same worker, bypassing the throttle and the
# conditional check, while the engine lock keeps publication serialized.
_REFRESH_EVERY = 6 * 3600
_REFRESH_RETRY_AFTER_FAILURE = 3600
_FORCE_START_GRACE = 5
_FORCE_MARKER = "monitor-force.pending"
_REFRESH_LOCK = "refresh.lock"
_refresh_lock = threading.RLock()
_refresh_processes: list[tuple[subprocess.Popen, bool]] = []
_REFRESH_CODE = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1] + '/src'); "
                 "from proxmenux_oci import catalog_refresh as c; "
                 "root = Path(sys.argv[1]); c.worker(root, c.channel_for(root), sys.argv[2] == '1')")


def _refresh_cache(engine: str) -> str:
    return os.path.join(os.path.dirname(engine), "catalog-cache")


def _reap_refresh_process(process, marker: str | None = None) -> None:
    process.wait()
    if marker:
        try:
            os.unlink(marker)
        except OSError:
            pass


def _forced_refresh_pending(engine: str) -> bool:
    """Whether a forced worker was already queued or is still running, even
    across a Monitor restart. A stale marker is removed once the lock is free."""
    marker = os.path.join(_refresh_cache(engine), _FORCE_MARKER)
    try:
        age = time.time() - os.path.getmtime(marker)
    except OSError:
        return False
    if age < _FORCE_START_GRACE or _refresh_lock_busy(engine):
        return True
    try:
        os.unlink(marker)
    except OSError:
        pass
    return False


def _last_refresh_failed(engine: str, stamp: str) -> bool:
    cache = _refresh_cache(engine)
    try:
        stamp_time = os.path.getmtime(stamp)
        results = [os.path.join(cache, name) for name in os.listdir(cache)
                   if name.endswith("-result.json")]
        if not results:
            return False
        newest = max(results, key=os.path.getmtime)
        if os.path.getmtime(newest) < stamp_time:
            return False
        return (_read_json(newest) or {}).get("ok") is False
    except OSError:
        return False


def _refresh_throttled(engine: str, stamp: str) -> bool:
    try:
        age = time.time() - os.path.getmtime(stamp)
    except OSError:
        return False
    if age >= _REFRESH_EVERY:
        return False
    # A failed automatic refresh is retried after an hour instead of six: an
    # older engine fails every time, and each try spends GitHub requests.
    return not (_last_refresh_failed(engine, stamp) and age >= _REFRESH_RETRY_AFTER_FAILURE)


def _prune_refresh_processes() -> None:
    global _refresh_processes
    _refresh_processes = [(process, forced) for process, forced in _refresh_processes
                          if process.poll() is None]


def _refresh_lock_busy(engine: str) -> bool:
    lock_path = os.path.join(_refresh_cache(engine), _REFRESH_LOCK)
    if not os.path.exists(lock_path):
        return False
    try:
        with open(lock_path, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


def _refresh_running() -> bool:
    engine = lxc_apps._OCI_ENGINE_DIR
    if not os.path.isdir(os.path.join(engine, "src")):
        return False
    with _refresh_lock:
        _prune_refresh_processes()
        if _refresh_processes:
            return True
        if _forced_refresh_pending(engine):
            return True
    return _refresh_lock_busy(engine)


def _refresh_catalog(force: bool = False) -> bool:
    """Start a catalog refresh when needed, or say one is already running so
    every tab follows its result. A forced refresh bypasses the throttle and
    queues behind an automatic or CLI worker; it is not queued twice."""
    engine = lxc_apps._OCI_ENGINE_DIR
    if not os.path.isdir(os.path.join(engine, "src")):
        return False
    # The engine keeps its catalog cache beside it; the marks live there too.
    stamp = os.path.join(_refresh_cache(engine), "monitor-refresh.stamp")
    marker = os.path.join(_refresh_cache(engine), _FORCE_MARKER)
    with _refresh_lock:
        _prune_refresh_processes()
        running = bool(_refresh_processes) or _refresh_lock_busy(engine)
        if force:
            if any(forced for _, forced in _refresh_processes) or _forced_refresh_pending(engine):
                return False
        elif running:
            return True
        elif _refresh_throttled(engine, stamp):
            return False
        try:
            os.makedirs(os.path.dirname(stamp), exist_ok=True)
            with open(stamp, "w", encoding="utf-8") as handle:
                handle.write(str(int(time.time())))
            if force:
                with open(marker, "w", encoding="utf-8") as handle:
                    handle.write(str(int(time.time())))
            process = subprocess.Popen(
                [sys.executable, "-c", _REFRESH_CODE, engine, "1" if force else "0"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            _refresh_processes.append((process, force))
        except OSError:
            if force:
                try:
                    os.unlink(marker)
                except OSError:
                    pass
            return False
    # Reaped when it ends, so no finished worker is left behind.
    threading.Thread(target=_reap_refresh_process,
                     args=(process, marker if force else None), daemon=True).start()
    return True


def refresh_catalog_now() -> dict:
    """Force a refresh for the Monitor button, reusing the engine worker."""
    engine = lxc_apps._OCI_ENGINE_DIR
    if _product() != "pve" or not os.path.isdir(os.path.join(engine, "src")):
        return {"started": False, "refreshing": False, "unavailable": True}
    started = _refresh_catalog(force=True)
    refreshing = started or _refresh_running()
    if started:
        return {"started": True, "refreshing": True}
    if refreshing:
        return {"started": False, "refreshing": True}
    return {"started": False, "refreshing": False, "error": "spawn_failed"}


# Which OCI applications are new is the engine's rule, the same the OCI menu
# shows: the later of the day an application was added to the catalog and the
# day this host first had it, for the days the engine says. The same answer
# carries the last successful check and the result of the latest worker.
_NEWS_CODE = """import inspect, json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1] + '/src')
from proxmenux_oci import catalog_news
from proxmenux_oci.catalog import Catalog
root, snapshot = Path(sys.argv[1]), Path(sys.argv[2])
catalog = Catalog(root)
if catalog.catalog_dir != snapshot:
    catalog = Catalog(root, catalog_dir=snapshot)
if 'local_only' in inspect.signature(catalog.load_index).parameters:
    index = catalog.load_index(local_only=True)
else:
    # v1.3.0 may sync over the network when loading a missing local file.
    index = json.loads((snapshot / 'index.json').read_text(encoding='utf-8'))
dates = catalog_news.dates(root, index['applications'])
result = {'days': catalog_news.WINDOW_DAYS, 'dates': dates}
try:
    from proxmenux_oci import catalog_refresh as refresh
    if hasattr(refresh, 'refresh_status'):
        value = refresh.refresh_status(root)
        result['updated_at'] = value.get('updated_at', '')
        result['refresh'] = {k: value.get(k) for k in ('ok', 'error', 'finished_at')}
    else:
        # An engine older than this rule keeps the same files.
        from datetime import datetime, timezone
        cache, channel = refresh.cache_root(root), refresh.channel_for(root)
        last = refresh.read_json(cache / f'{channel}-result.json') or {}
        result['refresh'] = {'ok': last.get('ok')}
        pointer = cache / f'{channel}-current.json'
        if pointer.is_file():
            when = datetime.fromtimestamp(pointer.stat().st_mtime, timezone.utc)
            result['updated_at'] = when.isoformat(timespec='seconds').replace('+00:00', 'Z')
except Exception:
    pass
print(json.dumps(result))
"""
_news_cache: tuple | None = None


def _catalog_cache_stamp() -> int:
    cache = _refresh_cache(lxc_apps._OCI_ENGINE_DIR)
    try:
        return max((os.stat(os.path.join(cache, name)).st_mtime_ns
                    for name in os.listdir(cache)
                    if name.endswith(("-current.json", "-result.json"))), default=0)
    except OSError:
        return 0


def _news() -> dict:
    """The new applications, the last successful update and the latest worker
    result; no window when the engine cannot say, as an older engine."""
    global _news_cache
    key = (lxc_apps.oci_catalog_dir(), time.strftime("%Y-%m-%d"), _catalog_cache_stamp())
    if _news_cache and _news_cache[0] == key:
        return _news_cache[1]
    engine = lxc_apps._OCI_ENGINE_DIR
    empty = {"days": 0, "dates": {}}
    if not os.path.isfile(os.path.join(engine, "src", "proxmenux_oci", "catalog_news.py")):
        return empty
    try:
        result = subprocess.run([sys.executable, "-c", _NEWS_CODE, engine, key[0]],
                                capture_output=True, text=True, timeout=30)
        answer = json.loads(result.stdout) if result.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        answer = {}
    if not (isinstance(answer, dict) and isinstance(answer.get("days"), int)
            and isinstance(answer.get("dates"), dict)):
        return empty
    normalized = {"days": answer["days"], "dates": answer["dates"]}
    if "updated_at" in answer or "refresh" in answer:
        updated = answer.get("updated_at")
        refresh = answer.get("refresh") if isinstance(answer.get("refresh"), dict) else {}
        normalized["updated_at"] = updated if isinstance(updated, str) else ""
        normalized["refresh"] = {
            "ok": refresh.get("ok") if isinstance(refresh.get("ok"), bool) else None,
            "error": refresh.get("error") if isinstance(refresh.get("error"), str) else "",
            "finished_at": refresh.get("finished_at") if isinstance(refresh.get("finished_at"), str) else "",
        }
    _news_cache = (key, normalized)
    return normalized


@lxc_apps.oci_catalog_snapshot()
def list_items(language: str = "en", known: str | None = None) -> dict:
    """Every item of the tab and the sections of its tools, with what the
    search, the cards and the tiles need. `catalog` names the OCI catalog in
    use, and `refreshing` says a newer one may arrive shortly. A page that
    already shows the catalog `known` only learns that nothing changed."""
    language = _language(language)
    product = _product()
    # A worker may finish while we read the previous index. Check it before
    # taking the snapshot so the browser still follows up in that case.
    refreshing = _refresh_catalog() if product == "pve" else False
    if known and product == "pve" and known == os.path.basename(lxc_apps.oci_catalog_dir()):
        news = _news()
        refresh = news.get("refresh") if isinstance(news.get("refresh"), dict) else {}
        return {"catalog": known, "unchanged": True, "new_days": news["days"],
                "updated_at": news.get("updated_at") or "",
                "refresh_failed": refresh.get("ok") is False,
                "refreshing": refreshing}
    architecture = _host_architecture()
    scripts = [_script_item(e) for e in _script_entries().values() if _runs_here(e, product)]
    scripts = [i for i in scripts if _for_this_architecture(i["architectures"], architecture)]
    cs_sections = sorted({i["section"] for i in scripts if i["group"] == "tool" and i["section"]})
    cs = [{"key": key, "kind": "cs", "title": key[len(_CS_SECTION_PREFIX):], "external": []} for key in cs_sections]
    if product != "pve":
        # A Backup Server runs no containers: only its own scripts.
        return {"items": [i for i in scripts if i["group"] == "tool"], "sections": cs}
    table = _translations(language)
    oci = [_oci_item(i, table) for i in _oci_index()
           if i.get("id") and not i.get("hidden") and i.get("automatic_install_candidate")]
    oci = [i for i in oci if _for_this_architecture(i["architectures"], architecture)]
    news = _news()
    for item in oci:
        if news["dates"].get(item["id"]):
            item["added"] = news["dates"][item["id"]]
    # A VM the menu creates with a Community Scripts installer, or an option
    # that runs one, is already listed as that script.
    sections = _sections(language)
    shown = {section["name"] for section in sections}
    options = [_option_item(o, language) for o in _options(language)
               if o.get("via") != "community-scripts" and (o.get("group") == "app" or o.get("section") in shown)]
    options = [i for i in options if _for_this_architecture(i["architectures"] or [architecture], architecture)]
    pmx = [{"key": section["name"], "kind": "pmx", "title": section.get("title") or section["name"],
            "external": [key for key in section.get("external") or []
                         if isinstance(key, str) and key.startswith(("cs:", "pmx:"))]}
           for section in sections]
    # The same application keeps one category in every source: that of its
    # OCI image. An installed script keeps the one Community Scripts gives it.
    items = [_as_same_app(item) for item in oci + scripts + options]
    refresh = news.get("refresh") if isinstance(news.get("refresh"), dict) else {}
    return {"items": items, "sections": pmx + cs, "new_days": news["days"],
            "updated_at": news.get("updated_at") or "",
            "refresh_failed": refresh.get("ok") is False,
            "refreshable": os.path.isdir(os.path.join(lxc_apps._OCI_ENGINE_DIR, "src")),
            "catalog": os.path.basename(lxc_apps.oci_catalog_dir()), "refreshing": refreshing}


@lxc_apps.oci_catalog_snapshot()
def item_detail(kind: str, item_id: str, language: str = "en") -> dict | None:
    if not _SAFE_ID.match(item_id or ""):
        return None
    if kind == "oci":
        detail = _oci_detail(item_id, _language(language))
    elif kind == "cs":
        detail = _script_detail(item_id)
    elif kind == "pmx":
        detail = _option_detail(item_id, _language(language))
    else:
        return None
    return _as_same_app(detail) if detail else None
