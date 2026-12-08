"""Access of a plugin to the Monitor API.

A plugin that declares `monitor:api:read` gets, when it is installed, a token
of its own with read-only scope, owned by the administrator who installs it
and listed with the other API tokens as "Plugin <id>". Its commands receive
the token and the address of the Monitor in their environment, never through
the browser; uninstalling the plugin revokes the token.
"""
import datetime

PERMISSION = "monitor:api:read"
TOKEN_DAYS = 365


def monitor_url():
    """The address of the Monitor from the server itself."""
    import plugin_gateway
    scheme = "https" if plugin_gateway._tls.get("cert") else "http"
    return f"{scheme}://127.0.0.1:{plugin_gateway._monitor_port}"


def grant(plugin_id, username):
    """What the plugin state keeps: the Monitor address and, when the Monitor
    has accounts, a read-only token owned by `username`."""
    import auth_manager
    import jwt
    access = {"monitor_url": monitor_url()}
    config = auth_manager.load_auth_config()
    if auth_manager.access_mode(config) not in ("password", "proxmox"):
        return access  # An open or read-only Monitor needs no token.
    user = auth_manager.find_user(username, config) if username else None
    if user is None:
        return access  # Only local accounts own API tokens.
    now = datetime.datetime.utcnow()
    name = f"Plugin {plugin_id}"
    token = jwt.encode({
        "username": username, "uid": user["uid"], "token_name": name,
        "exp": now + datetime.timedelta(days=TOKEN_DAYS), "iat": now,
        "iss": auth_manager.JWT_ISSUER, "aud": auth_manager.JWT_AUDIENCE, "scope": "read_only",
    }, auth_manager._get_jwt_secret(), algorithm="HS256")
    entry = auth_manager.store_api_token_metadata(token, name, scope="read_only", owner=username)
    try:
        import access_log
        access_log.record("api_token.created", username, name, {"scope": "read_only", "plugin": plugin_id})
    except Exception:
        pass
    access.update(monitor_token=token, monitor_token_id=entry["id"])
    return access


def revoke(token_id):
    if not token_id:
        return
    import auth_manager
    auth_manager.revoke_api_token(token_id)
