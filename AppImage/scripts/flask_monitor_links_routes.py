"""Links between ProxMenux Monitors for the node selector in the header."""

import http.client
import sqlite3

import access_log
from auth_manager import PLUGIN_PREFIX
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


def _access():
    identity = getattr(g, "identity", None) or {}
    if not identity.get("username") or identity["username"].startswith(PLUGIN_PREFIX):
        return False, {}
    rights = identity["permissions"]
    if "admin" in rights:
        return True, {}
    return False, monitor_peers.reader_scopes(rights) if request.is_secure else {}


def _limit(data, scope):
    remote = data.get("scope", "both")
    metrics = scope in ("both", "metrics") and remote in ("both", "metrics")
    inventory = scope in ("both", "inventory") and remote in ("both", "inventory")
    if not metrics:
        data["nodes"] = None
    if not inventory:
        data.update(guests=None, truncated=False)
    data["scope"] = "both" if metrics and inventory else "metrics" if metrics else "inventory" if inventory else "none"


@monitor_links_bp.route("/api/monitor-links")
@require_auth
def list_links():
    links = monitor_links.cached_links(include_hidden=request.args.get("all") == "1")
    admin, scopes = _access()
    # A standalone host that shares nothing has no other infrastructure to show.
    members = monitor_links.pve_mirror.read_members() if admin else None
    cluster = len((members or {}).get("nodelist") or {}) > 1
    show = bool(scopes) or cluster or admin and monitor_peers.configured()
    # Do not put an account-specific flag in the shared snapshot.
    return jsonify(dict(links, infrastructure=True) if show else links)


@monitor_links_bp.route("/api/monitor-links/infrastructure")
@require_auth
def infrastructure():
    admin, scopes = _access()
    if not admin and not scopes:
        return jsonify(error="forbidden"), 403
    if monitor_links.pbs_manager.is_pbs_host():
        return jsonify(error="pve_required"), 404
    if request.args or request.content_length or request.headers.get("Transfer-Encoding"):
        return jsonify(error="invalid_request"), 400
    snapshot = monitor_links.infrastructure()
    if not admin:
        _limit(snapshot, scopes.get("local"))
    sources = [name for name, peer in monitor_peers.peers().items() if admin or peer["id"] in scopes]
    if sources:
        snapshot["peers"] = sources
    if admin and request.is_secure:
        try:
            pairing = monitor_peers.pairing()
            if pairing:
                members = monitor_links.pve_mirror.read_members()
                snapshot["pairing"] = dict(pairing, canIssue=bool(members and not members.get("nodelist")))
        except (OSError, sqlite3.Error, ValueError):
            pass
    if not admin and _access()[1] != scopes:
        return jsonify(error="forbidden"), 403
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
        result = monitor_peers.redeem(payload) if redeem else monitor_peers.change(payload)
    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error, http.client.HTTPException):
        return jsonify(error="pairing_failed"), 409
    # Never record the code or the token.
    if redeem:
        access_log.record("monitor.redeem")
    else:
        access_log.record("monitor." + payload["action"], g.identity["username"], payload["name"],
                          {"scope": payload["scope"]} if payload["action"] == "issue" else None)
    return jsonify(result)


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
@require_auth
def peer_inventory(name):
    admin, scopes = _access()
    if not admin and not scopes:
        return jsonify(error="forbidden"), 403
    if monitor_links.pbs_manager.is_pbs_host():
        return jsonify(error="pve_required"), 404
    if request.args or request.content_length or request.headers.get("Transfer-Encoding"):
        return jsonify(error="invalid_request"), 400
    if admin:
        data = monitor_peers.read(name)
    else:
        identity = monitor_peers.peers().get(name, {}).get("id")
        if identity not in scopes:
            return jsonify(error="forbidden"), 403
        data = monitor_peers.read(name, reader_id=identity)
        if data:
            if _access()[1].get(identity) != scopes[identity]:
                return jsonify(error="forbidden"), 403
            _limit(data, scopes[identity])
            if data["scope"] == "none":
                return jsonify(error="forbidden"), 403
    if not data:
        return jsonify(error="infrastructure_unavailable"), 503
    return jsonify(data)


@monitor_links_bp.route("/api/monitor-links/export")
def export_local():
    """Dedicated machine grant. Never accepts a Monitor session or follows links."""
    from auth_manager import access_mode
    reader = request.query_string == b"audience=readers"
    if (not request.is_secure or (request.query_string and not reader) or request.content_length
            or request.headers.get("Transfer-Encoding") or monitor_links.pbs_manager.is_pbs_host()
            or access_mode() not in ("password", "proxmox")):
        return jsonify(error="forbidden"), 403
    header = request.headers.get("Authorization", "")
    grant = monitor_peers.grant(header, reader=reader)
    if not grant:
        return jsonify(error="forbidden"), 403
    members = monitor_links.pve_mirror.read_members()
    if not members or members.get("nodelist"):
        return jsonify(error="standalone_required"), 409
    identity, scope = grant
    data = monitor_links.infrastructure()
    if any(row["name"] != members["nodename"] for row in data["nodes"] or []):
        return jsonify(error="standalone_required"), 409
    # A renamed host can keep guest files under its former name.
    if data["guests"]:
        data["guests"] = [row for row in data["guests"] if row["node"] == members["nodename"]]
    if scope == "metrics":
        data.update(guests=None, truncated=False)
    elif scope == "inventory":
        data.update(nodes=None)
    if (monitor_links.pve_mirror.read_members() != members or access_mode() not in ("password", "proxmox")
            or monitor_peers.grant(header, activate=True, reader=reader) != grant):
        return jsonify(error="forbidden"), 403
    if reader:
        data["audience"] = "readers"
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
