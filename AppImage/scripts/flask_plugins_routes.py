"""Monitor plugins: app tabs of the pages, their repositories and their
administration."""
from flask import Blueprint, g, jsonify, request

import os

import permissions
import plugin_collector
import plugin_gateway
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
        if "tab" in body:
            plugins.set_tab(plugin_id, bool(body["tab"]))
    except plugins.PluginError as exc:
        return _error(exc)
    plugin_gateway.reconcile()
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
        run = plugin_repos.install(body.get("repository"), plugin_id, body.get("mode"),
                                   bool(body.get("tab")), body.get("confirmation") or "", _username())
    except plugins.PluginError as exc:
        return _error(exc)
    plugin_gateway.reconcile()
    return jsonify({"run": run, "plugin": _summary(plugin_id)})


@plugins_bp.route("/api/plugins/<plugin_id>/update", methods=["POST"])
@require_admin_scope
def update_plugin_version(plugin_id):
    body = request.get_json(silent=True) or {}
    try:
        run = plugin_repos.update(plugin_id, body.get("confirmation") or "", _username())
    except plugins.PluginError as exc:
        return _error(exc)
    plugin_gateway.reconcile()
    return jsonify({"run": run, "plugin": _summary(plugin_id)})


@plugins_bp.route("/api/plugins/<plugin_id>/uninstall", methods=["POST"])
@require_admin_scope
def uninstall_plugin(plugin_id):
    body = request.get_json(silent=True) or {}
    try:
        run = plugins.uninstall(plugin_id, force=body.get("force") is True)
    except plugins.PluginError as exc:
        return _error(exc)
    plugin_gateway.reconcile()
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
    if plugins.finish_run(params.get("ITEM"), params.get("ACTION"), int(exit_code)):
        plugin_gateway.reconcile()
