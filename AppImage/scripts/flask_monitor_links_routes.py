"""Links between ProxMenux Monitors for the node selector in the header."""

from flask import Blueprint, g, jsonify, request
import monitor_links
from jwt_middleware import require_auth, require_admin_scope

monitor_links_bp = Blueprint("monitor_links", __name__)


def link_error(exc):
    payload = {"error": str(exc), "code": exc.code}
    if exc.params:
        payload["params"] = exc.params
    return jsonify(payload), 400


@monitor_links_bp.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@monitor_links_bp.route("/api/monitor-links")
@require_auth
def list_links():
    return jsonify(monitor_links.cached_links(include_hidden=request.args.get("all") == "1"))


@monitor_links_bp.route("/api/monitor-links/infrastructure")
@require_admin_scope
def infrastructure():
    # Open mode has admin permissions but no signed-in account.
    if not (getattr(g, "identity", None) or {}).get("username"):
        return jsonify(error="admin_required"), 403
    if monitor_links.pbs_manager.is_pbs_host():
        return jsonify(error="pve_required"), 404
    if request.args or request.content_length or request.headers.get("Transfer-Encoding"):
        return jsonify(error="invalid_request"), 400
    snapshot = monitor_links.infrastructure()
    if snapshot["nodes"] is None and snapshot["guests"] is None:
        return jsonify(error="infrastructure_unavailable"), 503
    return jsonify(snapshot)


@monitor_links_bp.route("/api/monitor-links", methods=["POST"])
@require_admin_scope
def add_link():
    try:
        key = monitor_links.add_link(request.get_json(silent=True))
        monitor_links.refresh()
        return jsonify(success=True, key=key)
    except monitor_links.LinkError as exc:
        return link_error(exc)
    except OSError:
        return jsonify(error="Could not save the node list.", code="monitor_links_save_failed"), 500


@monitor_links_bp.route("/api/monitor-links/<path:key>", methods=["PATCH"])
@require_admin_scope
def update_link(key):
    try:
        monitor_links.update_link(key, request.get_json(silent=True))
        monitor_links.refresh()
        return jsonify(success=True)
    except monitor_links.LinkError as exc:
        return link_error(exc)
    except OSError:
        return jsonify(error="Could not save the node list.", code="monitor_links_save_failed"), 500


@monitor_links_bp.route("/api/monitor-links/<path:key>", methods=["DELETE"])
@require_admin_scope
def delete_link(key):
    try:
        monitor_links.delete_link(key)
        monitor_links.refresh()
        return jsonify(success=True)
    except monitor_links.LinkError as exc:
        return link_error(exc)
    except OSError:
        return jsonify(error="Could not save the node list.", code="monitor_links_save_failed"), 500
