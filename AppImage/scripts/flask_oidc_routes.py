"""OIDC configuration and browser login endpoints."""

import logging
import os
from flask import Blueprint, jsonify, request, redirect, g
import auth_manager
import oidc_manager as oidc
from jwt_middleware import require_admin_scope

oidc_bp = Blueprint("oidc", __name__)


def _client_ip():
    peer = request.remote_addr or "unknown"
    if os.environ.get("PROXMENUX_TRUST_PROXY", "0") == "1":
        peer = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
                or request.headers.get("X-Real-IP", "").strip() or peer)
    return peer


def _private(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@oidc_bp.route("/api/auth/oidc/status")
def status():
    try:
        config = oidc.enabled_config()
        return _private(jsonify(enabled=True, provider_name=config["provider_name"],
                                login_url=config["public_url"] + "/api/auth/oidc/start"))
    except oidc.OIDCError:
        return _private(jsonify(enabled=False))


@oidc_bp.route("/api/auth/oidc/config", methods=["GET", "PUT"])
@require_admin_scope
def configuration():
    local = auth_manager.load_auth_config()
    if not local.get("enabled") or not local.get("password_hash") or local.get("declined"):
        return jsonify(error="Configure and enable local password authentication first."), 409
    if request.method == "PUT" and auth_manager.oidc_only():
        return jsonify(error="Restore password sign-in before editing the provider."), 409
    try:
        data = oidc.save_config(request.get_json(silent=True)) if request.method == "PUT" else oidc.public_config()
        if request.method == "PUT":
            import access_log
            identity = getattr(g, "identity", None) or {}
            access_log.record("oidc.config", identity.get("username"),
                              detail={"enabled": data.get("enabled"), "subjects": len(data.get("allowed_subjects", []))})
        return _private(jsonify(success=True, oidc_only=auth_manager.oidc_only(),
                                oidc_session=_oidc_session(), **data))
    except oidc.OIDCError as exc:
        return _private(jsonify(error=str(exc))), 400
    except OSError:
        return _private(jsonify(error="Could not save OIDC configuration.")), 500


def _oidc_session():
    # Prove this provider and this revision have actually signed in an
    # administrator. A successful discovery request alone is not enough.
    token = request.headers.get("Authorization", "").split()
    username = (getattr(g, "identity", None) or {}).get("username") or ""
    if len(token) != 2 or not username.startswith(auth_manager.OIDC_PREFIX):
        return False
    user, _ = auth_manager.verify_token_full(token[1], require_oidc=True)
    return bool(user and user == g.identity["username"])


@oidc_bp.route("/api/auth/oidc/login-policy", methods=["PUT"])
@require_admin_scope
def login_policy():
    """Keep local users, their 2FA and their API tokens available for recovery."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("oidc_only"), bool):
        return jsonify(error="An oidc_only flag is required."), 400
    only = data["oidc_only"]
    with auth_manager.LOGIN_POLICY_LOCK:
        local = auth_manager.load_auth_config()
        if not local.get("enabled") or not local.get("password_hash") or local.get("declined"):
            return jsonify(error="Configure and enable local password authentication first."), 409
        if only and not _oidc_session():
            return jsonify(error="Sign in as an administrator through OpenID Connect first."), 403
        if auth_manager.oidc_only() != only:
            path = auth_manager.CONFIG_DIR / "oidc-only"
            try:
                if only:
                    path.touch(mode=0o600, exist_ok=False)
                else:
                    path.unlink()
            except OSError:
                return jsonify(error="Could not save the sign-in policy."), 500
            import access_log
            access_log.record("oidc.config", g.identity["username"], detail={"oidc_only": only})
    return _private(jsonify(success=True, oidc_only=only))


@oidc_bp.route("/api/auth/oidc/start")
def start():
    try:
        location, binding = oidc.begin_login()
        response = redirect(location, code=302)
        response.set_cookie(oidc.COOKIE, binding, max_age=oidc.FLOW_TTL,
                            secure=True, httponly=True, samesite="Lax", path="/")
        return _private(response)
    except oidc.OIDCError as exc:
        return _private(jsonify(error=str(exc))), 400


@oidc_bp.route("/api/auth/oidc/callback")
def callback():
    try:
        if request.args.get("error"):
            raise oidc.OIDCError("Provider declined sign-in.")
        location = oidc.finish_login(request.args.get("state"), request.cookies.get(oidc.COOKIE),
                                     request.args.get("code"))
        return _private(redirect(location, code=303))
    except oidc.OIDCError:
        logging.getLogger("proxmenux-auth").warning(
            "OIDC authentication failure; rhost=%s", _client_ip())
        import access_log
        access_log.record("login", None, detail={"method": "oidc"}, ok=False)
        config = oidc.load_config()
        response = redirect(config["public_url"] + "/#oidc_error=login_failed", code=303) if config.get("public_url") else jsonify(error="OIDC sign-in failed.")
        response.delete_cookie(oidc.COOKIE, secure=True, httponly=True, samesite="Lax", path="/")
        return _private(response)


@oidc_bp.route("/api/auth/oidc/exchange", methods=["POST"])
def exchange():
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            raise oidc.OIDCError("Invalid sign-in exchange.")
        token = oidc.exchange(data.get("code"), request.cookies.get(oidc.COOKIE))
        response = jsonify(success=True, token=token)
        response.delete_cookie(oidc.COOKIE, secure=True, httponly=True, samesite="Lax", path="/")
        return _private(response)
    except oidc.OIDCError as exc:
        return _private(jsonify(error=str(exc))), 401
