"""Links between ProxMenux Monitors for the node selector in the header."""

import http.client
import sqlite3

from flask import Blueprint, g, jsonify, request
import monitor_links
import monitor_peers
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
    sources = list(monitor_peers.peers())
    if sources:
        snapshot["peers"] = sources
    if request.is_secure:
        try:
            pairing = monitor_peers.pairing()
            if pairing:
                members = monitor_links.pve_mirror.read_members()
                snapshot["pairing"] = dict(pairing, canIssue=bool(members and not members.get("nodelist")))
        except (OSError, sqlite3.Error, ValueError):
            pass
    if not sources and "pairing" not in snapshot and snapshot["nodes"] is None and snapshot["guests"] is None:
        return jsonify(error="infrastructure_unavailable"), 503
    return jsonify(snapshot)


def _pair_request(redeem):
    from auth_manager import access_mode
    if (not request.is_secure or request.args or not request.is_json
            or not 0 < (request.content_length or 0) <= 1024 or request.headers.get("Transfer-Encoding")
            or monitor_links.pbs_manager.is_pbs_host() or access_mode() not in ("password", "proxmox")):
        return jsonify(error="forbidden"), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="invalid_request"), 400
    if redeem or payload.get("action") == "issue":
        members = monitor_links.pve_mirror.read_members()
        if not members or members.get("nodelist"):
            return jsonify(error="standalone_required"), 409
    try:
        return jsonify(monitor_peers.redeem(payload) if redeem else monitor_peers.change(payload))
    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error, http.client.HTTPException):
        return jsonify(error="pairing_failed"), 409


@monitor_links_bp.route("/api/monitor-links/pairing", methods=["POST"])
@require_admin_scope
def manage_pairing():
    if not (getattr(g, "identity", None) or {}).get("username"):
        return jsonify(error="admin_required"), 403
    return _pair_request(False)


@monitor_links_bp.route("/api/monitor-links/redeem", methods=["POST"])
def redeem_pairing():
    # Only an unexpired one-time secret can authorize this machine request.
    return _pair_request(True)


@monitor_links_bp.route("/api/monitor-links/infrastructure/<name>")
@require_admin_scope
def peer_inventory(name):
    if not (getattr(g, "identity", None) or {}).get("username"):
        return jsonify(error="admin_required"), 403
    if monitor_links.pbs_manager.is_pbs_host():
        return jsonify(error="pve_required"), 404
    if request.args or request.content_length or request.headers.get("Transfer-Encoding"):
        return jsonify(error="invalid_request"), 400
    data = monitor_peers.read(name)
    if not data:
        return jsonify(error="infrastructure_unavailable"), 503
    return jsonify(data)


@monitor_links_bp.route("/api/monitor-links/export")
def export_local():
    """Dedicated machine grant. Never accepts a Monitor session or follows links."""
    from auth_manager import access_mode
    if (not request.is_secure or request.args or request.content_length
            or request.headers.get("Transfer-Encoding") or monitor_links.pbs_manager.is_pbs_host()
            or access_mode() not in ("password", "proxmox")):
        return jsonify(error="forbidden"), 403
    header = request.headers.get("Authorization", "")
    grant = monitor_peers.grant(header)
    if not grant:
        return jsonify(error="forbidden"), 403
    members = monitor_links.pve_mirror.read_members()
    if not members or members.get("nodelist"):
        return jsonify(error="standalone_required"), 409
    identity, scope = grant
    data = monitor_links.infrastructure()
    if (any(row["node"] != members["nodename"] for row in data["guests"] or [])
            or any(row["name"] != members["nodename"] for row in data["nodes"] or [])):
        return jsonify(error="standalone_required"), 409
    if scope == "metrics":
        data.update(guests=None, truncated=False)
    elif scope == "inventory":
        data.update(nodes=None)
    if (monitor_links.pve_mirror.read_members() != members or access_mode() not in ("password", "proxmox")
            or monitor_peers.grant(header, activate=True) != grant):
        return jsonify(error="forbidden"), 403
    return jsonify(dict(data, id=identity, scope=scope))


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
