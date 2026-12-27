"""Access of a plugin to the Monitor API.

A plugin that declares `monitor:api:read` gets, when it is installed, a token
of its own with read-only scope, listed with the other API tokens as
"Plugin <id>". The token belongs to the plugin, whatever account installs it
(local, Proxmox VE or single sign-on), and lasts until the plugin is
uninstalled, which revokes it. Its commands receive the token and the address
of the Monitor in their environment, never through the browser.
"""
import datetime

PERMISSION = "monitor:api:read"
MONITOR_PORT = 8008
_monitor = {"https": False}


def configure(https):
    """Whether the Monitor serves HTTPS with its own certificate."""
    _monitor["https"] = bool(https)


def monitor_url():
    """The address of the Monitor from the server itself."""
    scheme = "https" if _monitor["https"] else "http"
    return f"{scheme}://127.0.0.1:{MONITOR_PORT}"


def needs_token():
    """Whether the Monitor has accounts, so a plugin needs a token to read it."""
    import auth_manager
    return auth_manager.access_mode(auth_manager.load_auth_config()) in ("password", "proxmox")


def grant(plugin_id, username):
    """What the plugin state keeps: the Monitor address and, when the Monitor
    has accounts, a read-only token of the plugin. `username` is the
    administrator who installs it, for the access log."""
    import auth_manager
    import jwt
    access = {"monitor_url": monitor_url()}
    if not needs_token():
        return access  # An open or read-only Monitor needs no token.
    name = f"Plugin {plugin_id}"
    token = jwt.encode({
        "plugin": plugin_id, "token_name": name, "iat": datetime.datetime.utcnow(),
        "iss": auth_manager.JWT_ISSUER, "aud": auth_manager.JWT_AUDIENCE, "scope": "read_only",
    }, auth_manager._get_jwt_secret(), algorithm="HS256")
    entry = auth_manager.store_api_token_metadata(token, name, scope="read_only", plugin=plugin_id)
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
