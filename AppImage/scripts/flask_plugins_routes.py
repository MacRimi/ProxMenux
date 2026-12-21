"""Monitor plugins: the integrated apps in the tabs of the pages, their
repositories and their administration."""
from flask import Blueprint, g, jsonify, request

import os

import permissions
import plugin_collector
import plugin_proxy
import plugin_repos
import plugins
from jwt_middleware import require_admin_scope, require_auth

plugins_bp = Blueprint("plugins", __name__)

CATALOG_RUN_SCRIPT = "/usr/local/share/proxmenux/scripts/catalog/run_item.sh"


def _may_read_area(area):
    identity = getattr(g, "identity", None)
    if identity is None:
        return True  # Internal calls and the open access mode.
    return permissions.allows(identity["permissions"], "view", areas=(area,))


def _error(exc):
    return jsonify({"error": str(exc)}), 400


def _username():
    identity = getattr(g, "identity", None) or {}
    return identity.get("username")


def _summary(plugin_id):
    plugin = next((p for p in plugins.installed() if p["id"] == plugin_id), None)
    return plugins.summary(plugin) if plugin else None


@plugins_bp.route("/api/plugins/pages/<page>")
@require_auth
def page_tabs(page):
    if page not in plugins.PAGES:
        return jsonify({"tabs": []})
    return jsonify({"tabs": plugins.page_tabs(page, _may_read_area)})


@plugins_bp.route("/api/plugins/pages/<page>/open/<plugin_id>")
@require_auth
def open_app(page, plugin_id):
    """Open the integrated app of a tab: the browser gets the session cookie
    of the app's path, with the role the caller has in its area."""
    target = plugins.app_target(plugin_id) if plugins.valid_id(plugin_id) else None
    if target is None or target["page"] != page:
        return jsonify({"error": "app not available"}), 404
    identity = getattr(g, "identity", None) or {}
    granted = identity.get("permissions") or permissions.permissions_of("admin")
    role = plugin_proxy.role_of(granted, target["area"])
    if role is None:
        return jsonify({"error": "not allowed"}), 403
    path = plugin_proxy.base_path(plugin_id)
    response = jsonify({"path": path, "role": role})
    # A session cookie: the signed expiry ends it on the server, and closing
    # the browser or signing out of the Monitor removes it.
    response.set_cookie(plugin_proxy.COOKIE, plugin_proxy.issue(plugin_id, identity.get("username"), role),
                        path=path, secure=_https(), httponly=True, samesite="Strict")
    return response


def _https():
    """Whether the browser uses HTTPS, here or at a proxy in front."""
    return request.is_secure or (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower() == "https"


@plugins_bp.route("/api/plugins/sign-out", methods=["POST"])
def sign_out_apps():
    """Signing out of the Monitor ends the sessions of the integrated apps
    in this browser. It only removes cookies, so it needs no account."""
    response = jsonify({"ok": True})
    for plugin in plugins.installed():
        response.delete_cookie(plugin_proxy.COOKIE, path=plugin_proxy.base_path(plugin["id"]),
                               secure=_https(), httponly=True, samesite="Strict")
    return response


def _unavailable():
    return plugin_proxy.refused(404, "This app is not available.")


@plugins_bp.route("/plugins/<plugin_id>/", defaults={"rest": ""},
                  methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
@plugins_bp.route("/plugins/<plugin_id>/<path:rest>",
                  methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def app_request(plugin_id, rest):
    """A request of an integrated app, with the session of its tab."""
    target = plugins.app_target(plugin_id) if plugins.valid_id(plugin_id) else None
    if target is None:
        return _unavailable()
    return plugin_proxy.proxy(plugin_id, target["port"], target["secret"])


@plugins_bp.route("/plugins/<plugin_id>/", defaults={"rest": ""}, websocket=True)
@plugins_bp.route("/plugins/<plugin_id>/<path:rest>", websocket=True)
def app_websocket(plugin_id, rest):
    """A WebSocket of an integrated app, with the session of its tab."""
    target = plugins.app_target(plugin_id) if plugins.valid_id(plugin_id) else None
    if target is None:
        return _unavailable()
    return plugin_proxy.tunnel(plugin_id, target["port"], target["secret"])


@plugins_bp.route("/api/plugins/blocks/<page>")
@require_auth
def page_blocks(page):
    if page not in plugins.PAGES:
        return jsonify({"blocks": []})
    return jsonify({"blocks": plugin_collector.page_blocks(page, _may_read_area, request.args.get("lang", "en"))})


@plugins_bp.route("/api/plugins")
@require_admin_scope
def list_plugins():
    updates = plugin_repos.available_updates()
    result = []
    for plugin in plugins.installed():
        item = plugins.summary(plugin)
        item["update"] = updates.get(plugin["id"], "")
        result.append(item)
    return jsonify({"plugins": result})


@plugins_bp.route("/api/plugins/<plugin_id>", methods=["PATCH"])
@require_admin_scope
def update_plugin(plugin_id):
    body = request.get_json(silent=True) or {}
    try:
        if "enabled" in body:
            plugins.set_enabled(plugin_id, bool(body["enabled"]))
    except plugins.PluginError as exc:
        return _error(exc)
    return jsonify({"plugin": _summary(plugin_id)})


@plugins_bp.route("/api/plugins/catalog")
@require_admin_scope
def plugin_catalog():
    refreshing = plugin_repos.refresh_if_stale()
    return jsonify({"plugins": plugin_repos.catalog(), "repositories": plugin_repos.repositories(),
                    "refreshing": refreshing, "third_party": plugin_repos.THIRD_PARTY})


@plugins_bp.route("/api/plugins/repositories")
@require_admin_scope
def list_repositories():
    return jsonify({"repositories": plugin_repos.repositories(), "third_party": plugin_repos.THIRD_PARTY})


@plugins_bp.route("/api/plugins/repositories", methods=["POST"])
@require_admin_scope
def add_repository():
    body = request.get_json(silent=True) or {}
    try:
        key = plugin_repos.add_repository(body.get("url"))
    except plugins.PluginError as exc:
        return _error(exc)
    return jsonify({"key": key, "repositories": plugin_repos.repositories()})


@plugins_bp.route("/api/plugins/repositories/<key>", methods=["DELETE"])
@require_admin_scope
def remove_repository(key):
    try:
        plugin_repos.remove_repository(key)
    except plugins.PluginError as exc:
        return _error(exc)
    return jsonify({"repositories": plugin_repos.repositories()})


@plugins_bp.route("/api/plugins/repositories/refresh", methods=["POST"])
@require_admin_scope
def refresh_repositories():
    body = request.get_json(silent=True) or {}
    try:
        plugin_repos.refresh(body.get("key") or None)
    except plugins.PluginError as exc:
        return _error(exc)
    return jsonify({"repositories": plugin_repos.repositories()})


@plugins_bp.route("/api/plugins/install", methods=["POST"])
@require_admin_scope
def install_plugin():
    body = request.get_json(silent=True) or {}
    plugin_id = body.get("id")
    try:
        run = plugin_repos.install(body.get("repository"), plugin_id, body.get("mode") or None,
                                   body.get("confirmation") or "", _username())
    except plugins.PluginError as exc:
        return _error(exc)
    return jsonify({"run": run, "plugin": _summary(plugin_id)})


@plugins_bp.route("/api/plugins/<plugin_id>/update", methods=["POST"])
@require_admin_scope
def update_plugin_version(plugin_id):
    body = request.get_json(silent=True) or {}
    try:
        run = plugin_repos.update(plugin_id, body.get("confirmation") or "", _username())
    except plugins.PluginError as exc:
        return _error(exc)
    return jsonify({"run": run, "plugin": _summary(plugin_id)})


@plugins_bp.route("/api/plugins/<plugin_id>/uninstall", methods=["POST"])
@require_admin_scope
def uninstall_plugin(plugin_id):
    body = request.get_json(silent=True) or {}
    try:
        run = plugins.uninstall(plugin_id, force=body.get("force") is True)
    except plugins.PluginError as exc:
        return _error(exc)
    return jsonify({"run": run, "plugin": _summary(plugin_id)})


@plugins_bp.route("/api/plugins/<plugin_id>/retry", methods=["POST"])
@require_admin_scope
def retry_plugin_run(plugin_id):
    try:
        run = plugins.retry_run(plugin_id)
    except plugins.PluginError as exc:
        return _error(exc)
    return jsonify({"run": run, "plugin": _summary(plugin_id)})


def terminal_finished(*, script_path, params, exit_code, duration_seconds):
    """The terminal of the Catalog ran the app command of a plugin."""
    if params.get("KIND") != "plugin" or os.path.realpath(script_path) != os.path.realpath(CATALOG_RUN_SCRIPT):
        return
    plugins.finish_run(params.get("ITEM"), params.get("ACTION"), int(exit_code))
