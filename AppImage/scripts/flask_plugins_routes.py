"""Monitor plugins: app tabs of the pages and their administration."""
from flask import Blueprint, g, jsonify, request

import permissions
import plugin_gateway
import plugins
from jwt_middleware import require_admin_scope, require_auth

plugins_bp = Blueprint("plugins", __name__)


def _may_read_area(area):
    identity = getattr(g, "identity", None)
    if identity is None:
        return True  # Internal calls and the open access mode.
    return permissions.allows(identity["permissions"], "view", areas=(area,))


@plugins_bp.route("/api/plugins/pages/<page>")
@require_auth
def page_tabs(page):
    if page not in plugins.PAGES:
        return jsonify({"tabs": []})
    return jsonify({"tabs": plugins.page_tabs(page, _may_read_area)})


@plugins_bp.route("/api/plugins")
@require_admin_scope
def list_plugins():
    return jsonify({"plugins": [plugins.summary(p) for p in plugins.installed()]})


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
        return jsonify({"error": str(exc)}), 400
    plugin_gateway.reconcile()
    plugin = next((p for p in plugins.installed() if p["id"] == plugin_id), None)
    return jsonify({"plugin": plugins.summary(plugin) if plugin else None})
