"""
Authentication Manager Module
Handles all authentication-related operations including:
- Loading/saving auth configuration
- Password hashing and verification
- JWT token generation and validation
- Auth status checking
- Two-Factor Authentication (2FA/TOTP)
"""

import os
import json
import hashlib
import hmac
import re
import secrets
import base64
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import permissions

try:
    import jwt
    JWT_AVAILABLE = True
except ImportError:
    JWT_AVAILABLE = False
    print("Warning: PyJWT not available. Authentication features will be limited.")

try:
    import pyotp
    import segno
    import io
    import base64
    TOTP_AVAILABLE = True
except ImportError:
    TOTP_AVAILABLE = False
    print("Warning: pyotp/segno not available. 2FA features will be disabled.")

# Configuration
CONFIG_DIR = Path.home() / ".config" / "proxmenux-monitor"
AUTH_CONFIG_FILE = CONFIG_DIR / "auth.json"

# User profile — Fase 2 (v1.2.2). Avatar stored as a binary file next
# to auth.json so the JSON stays small and the image can be served
# unmodified. Display name is kept inside auth.json as an optional
# string; empty/missing falls back to the username at render time.
AVATAR_FILE = CONFIG_DIR / "avatar.bin"
AVATAR_CONTENT_TYPE_FILE = CONFIG_DIR / "avatar.type"
AVATAR_MAX_BYTES = 2 * 1024 * 1024  # 2 MB hard cap on uploads
AVATAR_ALLOWED_CONTENT_TYPES = {
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
}
# Sentinel for legacy installs that started under the hardcoded JWT_SECRET.
# The audit (Tier 4 #22) flagged that constant — anyone with access to the
# public repo could forge JWTs against any deployment. We now generate a
# random per-install secret on first use and persist it in auth.json. Tokens
# issued under the legacy secret stop verifying once the migration runs;
# users have to log in once. That's intentional and accepted by the audit.
_LEGACY_JWT_SECRET = "proxmenux-monitor-secret-key-change-in-production"
JWT_ALGORITHM = "HS256"
TOKEN_EXPIRATION_HOURS = 24
# Audit Tier 5: bind tokens to issuer/audience so they can't be cross-used
# against another deployment / service that happens to share the same
# JWT_SECRET. Verified in `verify_token` with a permissive fallback for
# tokens issued before the rollout.
JWT_ISSUER = "proxmenux-monitor"
JWT_AUDIENCE = "api"

# Password-hashing format: pbkdf2_sha256 with 600k iterations (OWASP 2023+
# baseline). Uses only stdlib (`hashlib.pbkdf2_hmac`), no external deps.
# Format on disk: "pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>".
# Legacy SHA-256 (single-line 64 hex chars) is still recognized for one final
# verify and re-hashed on the next successful login (lazy migration).
_PWD_PBKDF2_ITERS = 600000
_PWD_PBKDF2_PREFIX = "pbkdf2_sha256$"


def ensure_config_dir():
    """Ensure the configuration directory exists"""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)


# Marker of a configuration returned for an existing auth.json that could not
# be read or did not have the expected structure. It is never saved to disk:
# it tells every caller to fail closed instead of treating the install as new.
_INVALID_CONFIG_KEY = "_invalid_auth_config"
INVALID_CONFIG_MESSAGE = "Authentication configuration (auth.json) is invalid"


def _empty_auth_config():
    return {
        "enabled": False,
        "username": None,
        "password_hash": None,
        "declined": False,
        "configured": False,
        "totp_enabled": False,
        "totp_secret": None,
        "backup_codes": [],
        "api_tokens": [],
        "revoked_tokens": [],
        "display_name": None,
        "users": [],
    }


def _invalid_auth_config():
    config = _empty_auth_config()
    config[_INVALID_CONFIG_KEY] = True
    return config


def is_auth_config_invalid(config=None):
    """Whether `config` represents an auth.json that exists but is invalid."""
    if config is None:
        config = load_auth_config()
    return not isinstance(config, dict) or config.get(_INVALID_CONFIG_KEY) is True


def _validate_auth_config(config):
    """Refuse configurations whose known fields have the wrong structure."""
    if not isinstance(config, dict):
        raise ValueError("auth.json must contain an object")
    for key in ("enabled", "declined", "configured", "totp_enabled", "pve_auth"):
        if key in config and not isinstance(config[key], bool):
            raise ValueError(f"field {key} in auth.json is not a boolean")
    for key in ("username", "password_hash", "display_name", "totp_secret",
                "jwt_secret", "access_mode"):
        if key in config and config[key] is not None and not isinstance(config[key], str):
            raise ValueError(f"field {key} in auth.json is not a string")
    for key in ("backup_codes", "api_tokens", "revoked_tokens", "pve_profiles"):
        if key in config and not isinstance(config[key], list):
            raise ValueError(f"field {key} in auth.json is not a list")
    if "previous_admin" in config and config["previous_admin"] is not None \
            and not isinstance(config["previous_admin"], dict):
        raise ValueError("field previous_admin in auth.json is not an object")
    if "users" in config:
        users = config["users"]
        if not isinstance(users, list):
            raise ValueError("users list in auth.json is invalid")
        usernames, uids, collection_owners = set(), set(), set()
        for user in users:
            if (not isinstance(user, dict)
                    or not isinstance(user.get("username"), str)
                    or not user["username"]
                    or not isinstance(user.get("uid"), str)
                    or not user["uid"]):
                raise ValueError("users list in auth.json is invalid")
            username = user["username"].lower()
            uid = user["uid"]
            # Los archivos anteriores no tienen collection_owner: su owner
            # legítimo es el uid que ya utilizaban las colecciones.
            collection_owner = user.get("collection_owner", uid)
            if not isinstance(collection_owner, str) or not collection_owner:
                raise ValueError("users list in auth.json is invalid")
            if (username in usernames or uid in uids
                    or collection_owner in collection_owners):
                raise ValueError("users list in auth.json contains duplicates")
            usernames.add(username)
            uids.add(uid)
            collection_owners.add(collection_owner)
    return config


def _auth_config_file_is_invalid():
    """Check the file on disk without normalising or rewriting it."""
    try:
        raw = AUTH_CONFIG_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return AUTH_CONFIG_FILE.is_symlink()
    except (OSError, UnicodeError):
        return True
    try:
        _validate_auth_config(json.loads(raw))
        return False
    except Exception:
        return True


def load_auth_config():
    """
    Load authentication configuration from file.

    The local accounts live in `users` (see _normalize_users); `username`,
    `password_hash` and the 2FA fields at the top level repeat the main
    administrator, so an older version and the menu keep finding it.
    API tokens, the revocation list and the JWT secret are shared.

    Returns the configuration with missing known fields filled in. A missing
    file (and no dangling symlink) is a new installation and returns an empty
    configuration with authentication disabled. An existing file that cannot
    be read, is a dangling symlink, is not valid JSON or has an invalid
    structure returns a configuration marked by ``is_auth_config_invalid``
    (see ``_invalid_auth_config``), never the empty configuration of a new
    installation. Callers must treat that marked result as ``invalid`` (see
    ``access_mode``) and fail closed: do not overwrite it or treat it as a
    Monitor without accounts. ``save_auth_config`` refuses to overwrite it.
    """
    try:
        raw = AUTH_CONFIG_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        if AUTH_CONFIG_FILE.is_symlink():
            return _invalid_auth_config()
        return _empty_auth_config()
    except Exception as e:
        print(f"Error loading auth config: {e}")
        return _invalid_auth_config()

    try:
        config = _validate_auth_config(json.loads(raw))
        # Ensure all required fields exist
        config.setdefault("declined", False)
        config.setdefault("configured", config.get("enabled", False) or config.get("declined", False))
        config.setdefault("totp_enabled", False)
        config.setdefault("totp_secret", None)
        config.setdefault("backup_codes", [])
        config.setdefault("api_tokens", [])
        config.setdefault("revoked_tokens", [])
        config.setdefault("display_name", None)
        if _normalize_users(config):
            save_auth_config(config)
        return config
    except Exception as e:
        print(f"Error loading auth config: {e}")
        return _invalid_auth_config()


# ── Local accounts ────────────────────────────────────────────────────
# Each user has a password, an optional second factor, a display name, an
# avatar and a profile (permissions.py). A token names its user by `uid`, so
# a user removed and created again under the same name gets none of the old
# sessions back. Tokens from before users existed carry no `uid`: they belong
# to the user marked `legacy`, the account the Monitor had then (or the first
# one created afterwards), as they always belonged to the only account.
USER_FIELDS = ("username", "password_hash", "display_name", "totp_enabled",
               "totp_secret", "backup_codes", "last_totp_counter")
# Removing the password (here or with the menu's password reset) removes the
# users and keeps the uid and session version of the main administrator: the
# next account set up takes that uid, so its API tokens keep working, and a
# newer session version, so its browser sessions do not.
PREVIOUS_ADMIN = "previous_admin"
_NEW_USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")


def _collection_owner_id(user):
    """Identificador de colecciones; los usuarios antiguos usan su uid."""
    if not isinstance(user, dict):
        return None
    owner = user.get("collection_owner", user.get("uid"))
    return owner if isinstance(owner, str) and owner else None


# Los espacios de identidad del servidor quedan reservados para las altas nuevas.
# La validación estructural de auth.json no aplica esta regla: una cuenta local
# antigua con uno de estos nombres sigue siendo válida y conserva su owner de
# colecciones mediante _collection_owner_id.
_RESERVED_USERNAME_PREFIXES = ("oidc:", "plugin:", "local:", "proxmox:", "account:", "orphan:")
_USERNAME_ERROR = "The username can have up to 32 letters, digits, dots, dashes and underscores"


def _new_username_error(username):
    """Devuelve el error de un nombre reservado para una cuenta nueva."""
    if (not isinstance(username, str) or not _NEW_USERNAME.fullmatch(username)
            or username.lower().startswith(_RESERVED_USERNAME_PREFIXES)):
        return _USERNAME_ERROR
    return None


def _new_user(username, password_hash, profile, legacy=False, **fields):
    uid = fields.pop("uid", None) or secrets.token_hex(8)
    # El owner de colecciones es independiente incluso cuando el uid se
    # reutiliza.
    collection_owner = fields.pop("collection_owner", None) or secrets.token_hex(8)
    user = {"uid": uid, "collection_owner": collection_owner,
            "username": username, "password_hash": password_hash,
            "display_name": None, "totp_enabled": False, "totp_secret": None, "backup_codes": [],
            "last_totp_counter": None, "profile": profile, "legacy": legacy,
            "created_at": datetime.utcnow().isoformat() + "Z"}
    user.update(fields)
    return user


def _user_from_top_level(config):
    user = _new_user(config["username"], config["password_hash"], "admin", legacy=True,
                     display_name=config.get("display_name"),
                     totp_enabled=bool(config.get("totp_enabled")),
                     totp_secret=config.get("totp_secret"),
                     backup_codes=config.get("backup_codes") or [],
                     last_totp_counter=config.get("last_totp_counter"))
    # Al normalizar una cuenta existente no se inventa un owner nuevo: el
    # campo ausente conserva el fallback local:<uid> sin migración de owner.
    user.pop("collection_owner")
    return user


def _primary(config):
    """The main administrator: the one repeated at the top level, so an
    older version signs in with an active administrator."""
    admins = _admins(config) or [u for u in config.get("users") or [] if u.get("profile") == "admin"]
    return next((u for u in admins if u.get("legacy")), admins[0] if admins else None)


def _remember_primary(config):
    """Conserva la identidad del administrador antes de eliminar los usuarios.

    El uid mantiene los tokens API. Username y collection_owner solo se usan
    para recuperar colecciones cuando el alta posterior aporta la misma
    continuidad explícita; un previous_admin antiguo no la demuestra.
    """
    users = config.get("users")
    primary = _primary(config) if isinstance(users, list) and users else None
    if primary and primary.get("uid"):
        config[PREVIOUS_ADMIN] = {"uid": primary["uid"],
                                  "username": primary.get("username"),
                                  "collection_owner": _collection_owner_id(primary),
                                  "session_version": int(primary.get("session_version") or 0)}


def _normalize_users(config):
    """Bring `users` in line with the rest of the file; True when they changed.

    Local accounts exist only while the password is on: turning it off, here
    or with the menu's password reset, leaves none. An account from before
    users existed becomes the first administrator. When something else wrote
    the top-level account (an older version, or a reset and a new setup), it
    is the account the Monitor follows."""
    users = config.get("users")
    if not config.get("enabled"):
        _remember_primary(config)
        config["users"] = []
        return bool(users)
    top, top_hash = config.get("username"), config.get("password_hash")
    if not isinstance(users, list) or not users:
        config["users"] = [_user_from_top_level(config)] if top and top_hash else []
        return bool(config["users"])
    if not (top and top_hash):
        return False
    if not any(u.get("username") == top for u in users):
        config["users"] = [_user_from_top_level(config)]
        return True
    primary = _primary(config)
    changed = False
    if primary and primary.get("username") == top:
        if config.get("password_hash") != primary.get("password_hash"):
            primary["session_version"] = int(primary.get("session_version") or 0) + 1
        for field in ("password_hash", "totp_enabled", "totp_secret", "backup_codes"):
            if config.get(field) != primary.get(field):
                primary[field] = config.get(field)
                changed = True
    return changed


def find_user(username, config=None):
    """The local user called `username`, or None."""
    config = load_auth_config() if config is None else config
    if not isinstance(username, str):
        return None
    return next((u for u in config.get("users") or [] if u.get("username") == username), None)


def _admins(config):
    """The active administrators: the Monitor always keeps one."""
    return [u for u in config.get("users") or [] if u.get("profile") == "admin" and not u.get("disabled")]


def list_users():
    """The local users, as an administrator sees them: never a secret."""
    config = load_auth_config()
    primary = _primary(config)
    return [{"username": u.get("username"), "display_name": u.get("display_name"),
             "profile": u.get("profile"), "totp_enabled": bool(u.get("totp_enabled")),
             "custom": u.get("custom") if u.get("profile") == permissions.CUSTOM else None,
             "disabled": bool(u.get("disabled")),
             "created_at": u.get("created_at"), "primary": u is primary}
            for u in config.get("users") or []]


def _profile_fields(profile, custom):
    """(fields to store, error) for a profile choice: a custom one names its
    areas and actions."""
    if profile == permissions.CUSTOM:
        custom = custom if isinstance(custom, dict) else {}
        areas, actions = custom.get("areas"), custom.get("actions")
        if (not isinstance(areas, list) or not isinstance(actions, list)
                or not permissions.custom_profile(areas, actions)
                or set(areas) - set(permissions.AREAS) or set(actions) - set(permissions.CUSTOM_ACTIONS)):
            return None, "Choose at least one area, and only the listed areas and actions"
        return {"profile": profile, "custom": {
            "areas": [a for a in permissions.AREAS if a in areas],
            "actions": [a for a in permissions.CUSTOM_ACTIONS if a in actions]}}, None
    if profile not in permissions.PROFILES:
        return None, "Unknown profile"
    return {"profile": profile, "custom": None}, None


def create_user(username, password, profile, custom=None):
    """Add a local user. Returns (success, message)."""
    config = load_auth_config()
    if not config.get("enabled"):
        return False, "Set up the local account first"
    username_error = _new_username_error(username)
    if username_error:
        return False, username_error
    if any(u.get("username", "").lower() == username.lower() for u in config["users"]):
        return False, "That username is already in use"
    fields, error = _profile_fields(profile, custom)
    if error:
        return False, error
    if not isinstance(password, str):
        return False, "Password is required"
    pw_err = _validate_password_strength(password)
    if pw_err:
        return False, pw_err
    config["users"].append(_new_user(username, hash_password(password), **fields))
    if save_auth_config(config):
        return True, "User created"
    return False, "Failed to save configuration"


def update_user(username, profile=None, password=None, reset_totp=False, custom=None, disabled=None):
    """Change another user's profile, set a new password for them, or remove
    their second factor when they lost it. Returns (success, message)."""
    config = load_auth_config()
    user = find_user(username, config)
    if not user:
        return False, "User not found"
    if profile is not None:
        fields, error = _profile_fields(profile, custom)
        if error:
            return False, error
        if user.get("profile") == "admin" and profile != "admin" and _admins(config) == [user]:
            return False, "The Monitor needs at least one administrator"
        user.update(fields)
    if password is not None:
        pw_err = _validate_password_strength(password) if isinstance(password, str) else "Password is required"
        if pw_err:
            return False, pw_err
        user["password_hash"] = hash_password(password)
        user["session_version"] = int(user.get("session_version") or 0) + 1
    if reset_totp:
        user.update(totp_enabled=False, totp_secret=None, backup_codes=[])
    # A deactivated user keeps everything but cannot sign in, and their
    # sessions and API tokens stop working until they are active again.
    if disabled is not None:
        if disabled and _admins(config) == [user]:
            return False, "The Monitor needs at least one administrator"
        user["disabled"] = bool(disabled)
    if save_auth_config(config):
        return True, "User updated"
    return False, "Failed to save configuration"


def delete_user(username):
    """Remove a local user with its sessions, API tokens and avatar."""
    config = load_auth_config()
    user = find_user(username, config)
    if not user:
        return False, "User not found"
    if _admins(config) == [user]:
        return False, "The Monitor needs at least one administrator"
    owned = [t for t in config.get("api_tokens", []) if _token_owner(t, config) is user]
    config.setdefault("revoked_tokens", [])
    for token in owned:
        if token.get("token_hash") and token["token_hash"] not in config["revoked_tokens"]:
            config["revoked_tokens"].append(token["token_hash"])
    config["api_tokens"] = [t for t in config.get("api_tokens", []) if t not in owned]
    config["users"] = [u for u in config["users"] if u is not user]
    if not save_auth_config(config):
        return False, "Failed to save configuration"
    _invalidate_revoked_cache()
    if not user.get("legacy"):
        for path in _avatar_paths(user):
            try:
                path.unlink()
            except OSError:
                pass
    return True, "User removed"


def _token_owner(entry, config):
    """The user an API token belongs to: tokens from before users existed
    belong to the legacy user, and the token of a plugin to nobody."""
    if entry.get("plugin"):
        return None
    uid = entry.get("owner_uid")
    users = config.get("users") or []
    if uid:
        return next((u for u in users if u.get("uid") == uid), None)
    return next((u for u in users if u.get("legacy")), None)


def save_auth_config(config):
    """Save authentication configuration to file, with the main administrator
    repeated at the top level (see load_auth_config)."""
    if is_auth_config_invalid(config):
        print("Error saving auth config: refusing to overwrite an invalid auth.json")
        return False
    if _auth_config_file_is_invalid():
        print("Error saving auth config: refusing to overwrite an invalid auth.json")
        return False
    ensure_config_dir()
    primary = _primary(config)
    if primary:
        for field in USER_FIELDS:
            config[field] = primary.get(field)
    try:
        with open(AUTH_CONFIG_FILE, 'w') as f:
            json.dump(config, f, indent=2)
        return True
    except Exception as e:
        print(f"Error saving auth config: {e}")
        return False


# ── Access to the Monitor ─────────────────────────────────────────────
# undecided  nobody has chosen yet: only the first-run screen is served.
# password   an account: everything, after signing in.
# proxmox    no local account: Proxmox VE accounts sign in (pve_auth.py).
# read_only  no account: anyone who reaches it can look; nothing runs or changes.
# open       no account and no limits, chosen knowing the risk.
# invalid    auth.json exists but is unreadable or invalid: everything is closed.
ACCESS_MODES = ("undecided", "password", "proxmox", "read_only", "open", "invalid")

# A new installation writes a one-time code here and shows it in the console;
# the first-run screen asks for it before anyone can decide for the owner.
SETUP_CODE_FILE = Path("/usr/local/share/proxmenux/monitor-setup-code")



def access_mode(config=None):
    """The access mode the configuration describes."""
    config = load_auth_config() if config is None else config
    if is_auth_config_invalid(config):
        return "invalid"
    # Enabled without credentials stays closed: nobody can sign in.
    if config.get("enabled"):
        return "password"
    if config.get("pve_auth"):
        return "proxmox"
    if config.get("access_mode") in ("read_only", "open"):
        return config["access_mode"]
    # Declining the password, before the access modes existed, left the
    # Monitor open: that choice stays as it was.
    if config.get("declined"):
        return "open"
    return "undecided"


def profile_for(mode, username=None, scope=None, config=None, user=None):
    """Devuelve el perfil de la identidad verificada de la petición.

    Una cuenta local verificada tiene prioridad sobre cualquier prefijo de su
    nombre. Una identidad OIDC verificada conserva su propio tipo para no ser
    confundida con una cuenta local antigua de nombre idéntico.
    """
    if mode == "open":
        return "admin"
    if mode == "read_only":
        return "observer"
    if mode not in ("password", "proxmox") or not username:
        return None
    verified = user if isinstance(user, dict) else getattr(username, "_verified_user", None)
    if isinstance(verified, dict):
        return _stored_profile(verified, scope)
    oidc_identity = _verified_oidc_identity(username)
    if oidc_identity is not None:
        import oidc_manager
        choice = oidc_manager.subject_choice(oidc_identity["sub"],
                                             issuer=oidc_identity["issuer"])
        return _stored_profile(choice, scope)
    # Solo las cadenas sin identidad verificada necesitan esta búsqueda de
    # compatibilidad; así una cuenta local antigua conserva su perfil.
    account = find_user(username, config)
    if account is not None:
        return _stored_profile(account, scope)
    if username.startswith(PLUGIN_PREFIX):
        return "observer"
    if username.startswith(OIDC_PREFIX):
        import oidc_manager
        return _stored_profile(oidc_manager.subject_choice(username[len(OIDC_PREFIX):]), scope)
    # A Proxmox VE account: a rule of the Monitor, else what its privileges
    # give. The rule is an administrator's explicit choice and applies whole:
    # its scope here comes from the privileges, not from a read-only token.
    rule = pve_rule_for(username, config)
    if rule is not None:
        return _stored_profile(rule)
    if scope == "full_admin":
        return "admin"
    if scope == "read_only":
        return "observer"
    return None


def _stored_profile(choice, scope=None):
    """The session profile of a stored choice ({profile, custom}): a token
    with read-only scope never does more than observe."""
    if not isinstance(choice, dict):
        return None
    profile = choice.get("profile")
    if profile == permissions.CUSTOM:
        custom = choice.get("custom") or {}
        actions = [] if scope == "read_only" else custom.get("actions")
        return permissions.custom_profile(custom.get("areas"), actions)
    if profile not in permissions.PROFILES:
        return None
    return "observer" if scope == "read_only" else profile


# ── Profiles of Proxmox VE accounts ───────────────────────────────────
# An ordered list of rules, user or group → profile: the rule of the user
# wins, then the first rule of one of their groups. Without one, the
# privileges on / decide (pve_auth.scope_of).
_PVE_NAME = re.compile(r"^[^\s:,]{1,128}$")


def pve_rules(config=None):
    config = load_auth_config() if config is None else config
    rules = config.get("pve_profiles")
    return rules if isinstance(rules, list) else []


def set_pve_rules(rules, keep_admin=None):
    """Save the rules (see above). `keep_admin` names the Proxmox VE user
    saving them: rules that would take their administration away are
    refused, so the Monitor never ends without one. Returns (success, message)."""
    if not isinstance(rules, list) or len(rules) > 256:
        return False, "Invalid rules"
    clean, seen = [], set()
    for rule in rules:
        if not isinstance(rule, dict) or rule.get("kind") not in ("user", "group"):
            return False, "Invalid rules"
        name = rule.get("name")
        if not isinstance(name, str) or not _PVE_NAME.match(name.strip()):
            return False, "Invalid user or group name"
        name = name.strip()
        if rule["kind"] == "user" and "@" not in name:
            return False, "Name the user with its realm, such as user@pve"
        if (rule["kind"], name) in seen:
            return False, "Each user or group can have one rule"
        seen.add((rule["kind"], name))
        fields, error = _profile_fields(rule.get("profile"), rule.get("custom"))
        if error:
            return False, error
        clean.append({"kind": rule["kind"], "name": name, **fields})
    config = load_auth_config()
    config["pve_profiles"] = clean
    if keep_admin and not keep_admin.startswith(OIDC_PREFIX) and find_user(keep_admin) is None:
        rule = pve_rule_for(keep_admin, config)
        if rule is not None and _stored_profile(rule) != "admin":
            return False, "These rules would remove your administrator access"
    if save_auth_config(config):
        return True, "Rules saved"
    return False, "Failed to save configuration"


def pve_rule_for(userid, config=None):
    """The rule that gives a Proxmox VE user their profile, or None."""
    rules = pve_rules(config)
    if not rules:
        return None
    for rule in rules:
        if rule.get("kind") == "user" and rule.get("name") == userid:
            return rule
    import pve_auth
    groups = pve_auth.groups_of(userid)
    for rule in rules:
        if rule.get("kind") == "group" and rule.get("name") in groups:
            return rule
    return None


def capabilities(mode, scope=None, profile=None, signed_in=None):
    """What a request can do, permission by permission: `scope` is the scope
    of its valid token, if any. `self` follows the same rule as the routes:
    a signed-in account or an open Monitor may change its own state, except
    with a token whose scope is read_only."""
    if profile is None:
        profile = profile_for(mode, "session" if scope else None, scope)
    granted = permissions.permissions_of(profile)
    result = {name: name in granted for name in permissions.PERMISSIONS}
    result["areas"] = {area: "area." + area in granted for area in permissions.AREAS}
    if signed_in is None:
        signed_in = mode in ("password", "proxmox") and profile is not None
    result["self"] = permissions.allows(
        granted, permissions.SELF, signed_in=bool(signed_in), scope=scope)
    return result


def setup_code_required(config=None):
    """Choosing how to reach a Monitor without an account asks for the setup
    code: on a new installation, which has one, and to leave read-only mode."""
    mode = access_mode(config)
    if mode == "invalid":
        return False
    if mode == "undecided":
        return SETUP_CODE_FILE.is_file()
    return mode == "read_only"


def check_setup_code(code):
    """Whether `code` is the setup code, ignoring case, spaces and dashes."""
    try:
        stored = SETUP_CODE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    normalize = lambda value: "".join(ch for ch in str(value or "").upper() if ch.isalnum())
    return bool(normalize(stored)) and hmac.compare_digest(normalize(code), normalize(stored))


def consume_setup_code():
    """The code is used once: a decision taken with it removes it."""
    try:
        SETUP_CODE_FILE.unlink()
    except FileNotFoundError:
        pass


def choose_access_mode(mode):
    """Leave the Monitor without an account, read-only or open. Every local
    user and their second factor are removed, as disabling the password
    always did."""
    if mode not in ("read_only", "open"):
        return False, "Unknown access mode"
    config = load_auth_config()
    if is_auth_config_invalid(config):
        return False, INVALID_CONFIG_MESSAGE
    _remember_primary(config)
    config.update({
        "enabled": False,
        "declined": mode == "open",
        "configured": True,
        "access_mode": mode,
        "pve_auth": False,
        "username": None,
        "password_hash": None,
        "totp_enabled": False,
        "totp_secret": None,
        "backup_codes": [],
        "users": [],
    })
    # API tokens and the revocation list are kept, as before: a revoked
    # token must stay revoked if a password is set again later.
    _invalidate_revoked_cache()
    if save_auth_config(config):
        return True, "Access mode saved"
    return False, "Failed to save configuration"


def _get_jwt_secret(config=None):
    """Return the per-install JWT signing secret, generating one on first use.

    The secret lives in `auth.json` under the `jwt_secret` key. On a fresh
    install or when migrating from the legacy hardcoded constant, we mint
    a new `secrets.token_urlsafe(32)`-derived value and persist it. Once
    persisted it never changes (rotation would log out every active session).
    Audit Tier 4 #22.
    """
    config = load_auth_config() if config is None else config
    if is_auth_config_invalid(config):
        return None
    sec = config.get("jwt_secret")
    if isinstance(sec, str) and len(sec) >= 32:
        _audit_api_tokens_against_jwt_secret(sec, config)
        return sec
    new_secret = secrets.token_urlsafe(48)
    config["jwt_secret"] = new_secret
    save_auth_config(config)
    _audit_api_tokens_against_jwt_secret(new_secret, config)
    return new_secret


# One-shot startup audit: warn the operator (in journal) when stored
# api_tokens were minted under a previous jwt_secret. Those tokens
# remain in `api_tokens` metadata but their JWTs no longer verify, so
# the user's HTTP client (Home Assistant, custom script, …) gets a 401
# while the token "looks valid" in the UI. We log once per process to
# make the failure mode searchable in journalctl without spamming.
_TOKEN_AUDIT_DONE = False
_TOKEN_AUDIT_LOCK = threading.Lock()


def _audit_api_tokens_against_jwt_secret(current_secret: str, config=None) -> None:
    """One-time warning when stored api_tokens were signed under a
    previous jwt_secret. Cheap: returns immediately after the first
    successful run. Logs to stdout/stderr so the message lands in the
    Monitor's journalctl output.
    """
    global _TOKEN_AUDIT_DONE
    with _TOKEN_AUDIT_LOCK:
        if _TOKEN_AUDIT_DONE:
            return
        _TOKEN_AUDIT_DONE = True

    try:
        config = load_auth_config() if config is None else config
        tokens = config.get("api_tokens", [])
        if not tokens:
            return
        current_fp = hashlib.sha256(current_secret.encode()).hexdigest()[:16]
        stale = [t for t in tokens
                 if t.get("signed_with") is not None
                 and t.get("signed_with") != current_fp]
        legacy = [t for t in tokens if t.get("signed_with") is None]
        if stale:
            ids = ", ".join(t.get("id", "?") for t in stale)
            print(f"[ProxMenux][auth] WARNING: {len(stale)} API token(s) "
                  f"signed with a previous jwt_secret — they will return "
                  f"401 'Invalid or expired token'. Revoke and regenerate "
                  f"from Settings → API Tokens. Affected IDs: {ids}")
        if legacy:
            ids = ", ".join(t.get("id", "?") for t in legacy)
            print(f"[ProxMenux][auth] NOTE: {len(legacy)} API token(s) "
                  f"have no signing-secret fingerprint (created before "
                  f"the tracking field was added). Their validity can "
                  f"only be confirmed by an actual auth attempt. "
                  f"Legacy IDs: {ids}")
    except Exception as e:
        # Audit is best-effort — failure must never break startup.
        print(f"[ProxMenux][auth] token audit skipped: {e}")


# Server-side mirror of the frontend's `validatePasswordStrength`. Defense
# in depth: the UI enforces these rules but a direct API caller (curl,
# scripted setup, custom client) bypasses the JS — so the same minimum has
# to be enforced here. Audit Tier 6 — Política de password débil.
_OBVIOUS_PASSWORDS = {
    "password", "password1", "password123",
    "12345678", "123456789", "1234567890",
    "qwerty", "qwertyuiop", "letmein", "welcome",
    "admin", "administrator", "root", "proxmox", "proxmenux",
    "changeme", "abcdefgh",
}


def _validate_password_strength(pw):
    """Return None if `pw` passes policy, otherwise a human-readable reason."""
    if not isinstance(pw, str) or len(pw) < 10:
        return "Password must be at least 10 characters"
    categories = sum([
        any(c.islower() for c in pw),
        any(c.isupper() for c in pw),
        any(c.isdigit() for c in pw),
        any(not c.isalnum() for c in pw),
    ])
    if categories < 3:
        return "Password must mix at least 3 of: lowercase, uppercase, digits, symbols"
    if pw.lower() in _OBVIOUS_PASSWORDS:
        return "That password is in the common-passwords list — pick something else"
    return None


def hash_password(password):
    """Hash a password with PBKDF2-HMAC-SHA256.

    Format: `pbkdf2_sha256$<iters>$<salt_b64>$<hash_b64>`. Per-password 16-byte
    random salt; 600k iterations (OWASP 2023+ baseline). Stdlib only — no
    bcrypt / argon2-cffi dependency added to the AppImage build. See audit
    Tier 4 #23.
    """
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, _PWD_PBKDF2_ITERS, dklen=32)
    return (
        f"{_PWD_PBKDF2_PREFIX}{_PWD_PBKDF2_ITERS}$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(derived).decode('ascii')}"
    )


def _verify_pbkdf2(password, stored):
    """Verify a PBKDF2 hash. Returns True on match, False on any failure."""
    try:
        # `pbkdf2_sha256$<iters>$<salt_b64>$<hash_b64>`
        body = stored[len(_PWD_PBKDF2_PREFIX):]
        iters_str, salt_b64, hash_b64 = body.split('$', 2)
        iters = int(iters_str)
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
    except Exception:
        return False
    derived = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iters, dklen=len(expected))
    return hmac.compare_digest(derived, expected)


def _is_legacy_sha256(stored):
    """True if `stored` looks like the old unsalted SHA-256 hex digest."""
    if not isinstance(stored, str):
        return False
    if len(stored) != 64:
        return False
    return all(c in '0123456789abcdef' for c in stored.lower())


def verify_password(password, password_hash):
    """Verify a password against its hash.

    Recognizes both the new PBKDF2 format and the legacy unsalted SHA-256.
    The legacy path is kept around for one final verify so existing accounts
    can log in once and trigger a rehash via `_maybe_rehash_password` —
    see lazy migration in `authenticate()`.
    """
    if not isinstance(password, str) or not password:
        return False
    if not isinstance(password_hash, str) or not password_hash:
        return False
    if password_hash.startswith(_PWD_PBKDF2_PREFIX):
        return _verify_pbkdf2(password, password_hash)
    if _is_legacy_sha256(password_hash):
        legacy = hashlib.sha256(password.encode('utf-8')).hexdigest()
        return hmac.compare_digest(legacy, password_hash)
    return False


def _maybe_rehash_password(password, current_hash):
    """If the stored hash is legacy SHA-256, return a fresh PBKDF2 hash to persist.

    Returns None when no rehash is needed (already PBKDF2 or unrecognized).
    Caller is responsible for saving the new hash back to auth.json.
    """
    if _is_legacy_sha256(current_hash):
        return hash_password(password)
    return None


OIDC_PREFIX = "oidc:"
# The identity a plugin token reads the Monitor API with (plugin_access.py).
PLUGIN_PREFIX = "plugin:"

# Claves estables del estado del servidor separado por cuenta (colecciones
# del catálogo y cualquier estado futuro que siga la misma regla). Se derivan
# de la cuenta verificada, nunca de la petición: las cuentas locales usan
# collection_owner (con uid solo como fallback de registros antiguos), OIDC usa
# la pareja (emisor, sujeto) con formato ``oidc:v2:<sha256(emisor)>:<sha256(sujeto)>``
# y Proxmox su user id con el realm. Los resúmenes OIDC evitan delimitadores
# ambiguos y no exponen emisor o sujeto en las claves almacenadas.
LOCAL_OWNER_PREFIX = "local:"
OIDC_OWNER_PREFIX = "oidc:v2:"
PROXMOX_OWNER_PREFIX = "proxmox:"
EXTERNAL_OWNER_PREFIX = "account:"
_PROXMOX_USERID = re.compile(r"^[^\s:@/]{1,64}@[A-Za-z][A-Za-z0-9._-]{0,31}$")


def _verified_oidc_identity(username):
    """Devuelve ``(emisor, sujeto)`` solo si proceden de un JWT verificado."""
    identity = getattr(username, "_oidc_identity", None)
    if not isinstance(identity, dict):
        return None
    issuer, subject = identity.get("issuer"), identity.get("sub")
    if not all(isinstance(value, str) and value for value in (issuer, subject)):
        return None
    return {"issuer": issuer, "sub": subject}


def oidc_owner_key(issuer, subject):
    """Deriva la clave versionada de una identidad OIDC ``(issuer, sub)``."""
    if not all(isinstance(value, str) and value for value in (issuer, subject)):
        return None
    issuer_hash = hashlib.sha256(issuer.encode("utf-8")).hexdigest()
    subject_hash = hashlib.sha256(subject.encode("utf-8")).hexdigest()
    return f"{OIDC_OWNER_PREFIX}{issuer_hash}:{subject_hash}"


def account_owner_key(username, config=None, user=None):
    """Devuelve la clave estable del propietario de la cuenta verificada.

    La cuenta local se resuelve mediante ``_collection_owner_id`` antes de
    interpretar prefijos: usa ``collection_owner`` y, solo en registros
    antiguos que carecen de él, conserva el fallback basado en ``uid`` sin
    reescribir ``auth.json``. OIDC exige la pareja verificada ``(emisor, sub)``
    y usa ``oidc:v2:<sha256(emisor)>:<sha256(sujeto)>``; una cadena
    ``oidc:<sub>`` sin emisor devuelve ``None`` en lugar de heredar datos.
    """
    if not isinstance(username, str) or not username:
        return None
    verified = user if isinstance(user, dict) else getattr(username, "_verified_user", None)
    if isinstance(verified, dict):
        owner = _collection_owner_id(verified)
        if owner:
            return LOCAL_OWNER_PREFIX + owner
        return None
    oidc_identity = _verified_oidc_identity(username)
    if oidc_identity is not None:
        return oidc_owner_key(oidc_identity["issuer"], oidc_identity["sub"])
    # Compatibilidad con cuentas locales ya existentes cuyo nombre parece
    # externo: no se invalidan ni se migran por aplicar las reglas de alta.
    account = find_user(username, config)
    if account is not None:
        owner = _collection_owner_id(account)
        if owner:
            return LOCAL_OWNER_PREFIX + owner
        return None
    if username.startswith(OIDC_PREFIX):
        return None
    if _PROXMOX_USERID.match(username):
        return PROXMOX_OWNER_PREFIX + username
    # Unknown identities (for example a mocked session) still stay isolated
    # in their own server-derived namespace, never in the shared local one.
    digest = hashlib.sha256(username.encode("utf-8")).hexdigest()
    return EXTERNAL_OWNER_PREFIX + digest


def generate_token(username=None, *, oidc_identity=None):
    """Genera un JWT local o para la identidad OIDC ``(emisor, sujeto)``."""
    if not JWT_AVAILABLE:
        return None
    payload = {
        'exp': datetime.utcnow() + timedelta(hours=TOKEN_EXPIRATION_HOURS),
        'iat': datetime.utcnow(),
        'iss': JWT_ISSUER,
        'aud': JWT_AUDIENCE,
    }
    if oidc_identity is not None:
        if not isinstance(oidc_identity, dict):
            return None
        issuer = oidc_identity.get("issuer")
        subject = oidc_identity.get("sub")
        revision = oidc_identity.get("revision")
        if not all(isinstance(value, str) and value for value in (issuer, subject, revision)):
            return None
        payload.update(username=OIDC_PREFIX + subject, auth_method='oidc',
                       oidc_sub=subject, oidc_issuer=issuer, oidc_revision=revision)
    else:
        user = find_user(username)
        if user is None:
            return None
        # A new password ends the sessions signed in with the previous one.
        payload.update(username=username, uid=user['uid'], sv=int(user.get('session_version') or 0))

    try:
        token = jwt.encode(payload, _get_jwt_secret(), algorithm=JWT_ALGORITHM)
        return token
    except Exception as e:
        print(f"Error generating token: {e}")
        return None


# Caché en memoria de revoked_tokens para no leer el disco en cada petición.
# La TTL y la revisión de auth.json permiten propagar revocaciones de otros
# procesos; con una instantánea proporcionada, también debe coincidir su
# contenido.
_REVOKED_CACHE = {'set': None, 'mtime': 0.0, 'fetched_at': 0.0}
_REVOKED_TTL = 30.0


def _get_revoked_tokens_cached(config=None):
    """Devuelve los hashes revocados, reutilizando solo entradas coherentes."""
    import time
    now = time.monotonic()
    try:
        mtime = AUTH_CONFIG_FILE.stat().st_mtime
    except OSError:
        mtime = 0.0
    cache_valid = (
        _REVOKED_CACHE['set'] is not None
        and now - _REVOKED_CACHE['fetched_at'] < _REVOKED_TTL
        and mtime == _REVOKED_CACHE['mtime']
    )
    if config is not None:
        revoked = frozenset(config.get("revoked_tokens", []))
        if cache_valid and revoked == _REVOKED_CACHE['set']:
            return _REVOKED_CACHE['set']
        # La revisión que originó esta instantánea es desconocida: se usa en
        # la petición actual, pero nunca se etiqueta con el mtime actual.
        return revoked
    if cache_valid:
        return _REVOKED_CACHE['set']

    config = load_auth_config()
    revoked = frozenset(config.get("revoked_tokens", []))
    try:
        current_mtime = AUTH_CONFIG_FILE.stat().st_mtime
    except OSError:
        current_mtime = 0.0
    if current_mtime != mtime:
        _invalidate_revoked_cache()
        return revoked
    _REVOKED_CACHE['set'] = revoked
    _REVOKED_CACHE['mtime'] = mtime
    _REVOKED_CACHE['fetched_at'] = now
    return revoked


def _invalidate_revoked_cache():
    """Force a re-read on the next verify_token call."""
    _REVOKED_CACHE['set'] = None


class _VerifiedUsername(str):
    """Nombre de sesión con la identidad local u OIDC ya verificada."""


def _token_user(payload, config=None):
    """The active local user a verified token belongs to, or None (see USER_FIELDS)."""
    config = load_auth_config() if config is None else config
    uid = payload.get('uid')
    for user in config.get("users") or []:
        if (user.get("uid") == uid) if uid else user.get("legacy"):
            return None if user.get("disabled") else user
    return None


def verify_token_full(token, config=None):
    """Like `verify_token` but also returns the `scope` claim.

    Returns `(username, scope)` on success, `(None, None)` otherwise.
    Tokens issued before scope was added (no claim) get `'full_admin'`
    so legacy sessions keep working unchanged. Audit Tier 6 — Tokens
    API JWT 365 días sin scope. The username is that of the local user
    the token belongs to; a removed user's tokens are no longer valid.
    """
    config = load_auth_config() if config is None else config
    if is_auth_config_invalid(config):
        _log_auth_failure_throttled("Session rejected: invalid auth configuration")
        return None, None
    pve_session = _pve_ticket_session(token, config) if token else None
    if pve_session is not None:
        return pve_session
    if not JWT_AVAILABLE or not token:
        _log_auth_failure_throttled("Session rejected: missing token or verifier unavailable")
        return None, None
    try:
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        if token_hash in _get_revoked_tokens_cached(config):
            _log_auth_failure_throttled("Session rejected: revoked")
            return None, None
        try:
            payload = jwt.decode(
                token, _get_jwt_secret(config),
                algorithms=[JWT_ALGORITHM],
                audience=JWT_AUDIENCE, issuer=JWT_ISSUER,
            )
        except (jwt.MissingRequiredClaimError, jwt.InvalidAudienceError, jwt.InvalidIssuerError):
            payload = jwt.decode(token, _get_jwt_secret(config), algorithms=[JWT_ALGORITHM])
        if not _session_is_current(payload):
            return None, None
        if payload.get('plugin'):
            # The token of an installed plugin: valid while it is listed,
            # and it only ever reads.
            if not _plugin_token_listed(token_hash, payload['plugin'], config):
                _log_auth_failure_throttled("Session rejected: unknown plugin token")
                return None, None
            return PLUGIN_PREFIX + str(payload['plugin']), 'read_only'
        if payload.get('auth_method') == 'oidc':
            subject = payload.get('oidc_sub')
            issuer = payload.get('oidc_issuer')
            if not all(isinstance(value, str) and value for value in (subject, issuer)):
                _log_auth_failure_throttled("Session rejected: incomplete OIDC identity")
                return None, None
            verified_username = _VerifiedUsername(OIDC_PREFIX + subject)
            verified_username._oidc_identity = {"issuer": issuer, "sub": subject}
            return verified_username, 'full_admin'
        user = _token_user(payload, config)
        if user is None:
            _log_auth_failure_throttled("Session rejected: no such user")
            return None, None
        # Browser sessions end when the password changes; API tokens (named
        # when generated) belong to integrations and are revoked on their own.
        if 'token_name' not in payload and \
                int(payload.get('sv') or 0) != int(user.get('session_version') or 0):
            _log_auth_failure_throttled("Session rejected: the password changed")
            return None, None
        # Carry the user verified by uid with the username so callers resolve
        # the profile and owner of this account without a second lookup by
        # name. The value is still a string for every existing caller.
        verified_username = _VerifiedUsername(user['username'])
        verified_username._verified_user = user
        return verified_username, payload.get('scope', 'full_admin')
    except jwt.ExpiredSignatureError:
        _log_auth_failure_throttled("Session rejected: expired")
        return None, None
    except jwt.InvalidTokenError:
        _log_auth_failure_throttled("Session rejected: invalid")
        return None, None


_AUTH_LOG_RATE = {'last_ts': 0.0, 'suppressed': 0, 'last_msg': ''}
_AUTH_LOG_LOCK = threading.Lock()


def _log_auth_failure_throttled(msg):
    """Log a JWT verification failure at most once every 30 seconds.

    A browser whose token was invalidated by a jwt_secret rotation can
    fire dozens of authenticated requests per page load (SWR fetches +
    WebSocket reconnects); without throttling this floods the journal
    with hundreds of identical 'Invalid token: Signature verification
    failed' lines per second and stalls journald. We keep the first
    occurrence verbatim and emit one summary line every 30s with the
    suppressed count, so the operator still has visibility of the
    issue without the cascade.
    """
    now = time.time()
    with _AUTH_LOG_LOCK:
        elapsed = now - _AUTH_LOG_RATE['last_ts']
        if elapsed >= 30:
            if _AUTH_LOG_RATE['suppressed']:
                print(f"[auth] {_AUTH_LOG_RATE['last_msg']} "
                      f"(+{_AUTH_LOG_RATE['suppressed']} more in last "
                      f"{int(elapsed)}s)", flush=True)
            else:
                print(f"[auth] {msg}", flush=True)
            _AUTH_LOG_RATE['last_ts'] = now
            _AUTH_LOG_RATE['suppressed'] = 0
            _AUTH_LOG_RATE['last_msg'] = msg
        else:
            _AUTH_LOG_RATE['suppressed'] += 1
            _AUTH_LOG_RATE['last_msg'] = msg


def _plugin_token_listed(token_hash, plugin_id, config=None):
    config = load_auth_config() if config is None else config
    return any(t.get("token_hash") == token_hash and t.get("plugin") == plugin_id
               for t in config.get("api_tokens", []))


def _session_is_current(payload):
    if payload.get('auth_method') != 'oidc':
        return True
    from oidc_manager import is_current_session
    # Las sesiones anteriores no tienen emisor: no se puede derivar su owner
    # con seguridad y deben iniciar sesión de nuevo.
    return is_current_session(payload.get('oidc_sub'), payload.get('oidc_revision'),
                              payload.get('oidc_issuer'))


def verify_token(token):
    """
    Verify a JWT token or a Proxmox VE ticket.
    Returns the username if valid, None otherwise; a revoked token, or one
    whose user was removed, is not valid.
    """
    return verify_token_full(token)[0] if token else None


def _jwt_secret_fingerprint(secret: str = None) -> str:
    """Stable fingerprint of the active jwt_secret.

    First 16 hex chars of SHA256(secret). Used to detect whether a stored
    api-token was minted under the *current* jwt_secret or under a
    previous one (in which case the JWT can no longer be verified).
    Never returns the secret itself.
    """
    sec = secret if secret is not None else _get_jwt_secret()
    if not sec:
        return ""
    return hashlib.sha256(sec.encode()).hexdigest()[:16]


def store_api_token_metadata(token, token_name="API Token", scope="read_only", owner=None, plugin=None):
    """
    Store API token metadata (hash, name, scope, owner, creation date) for
    listing and revocation. The actual token is never stored - only a hash
    for identification.

    Also records the fingerprint of the jwt_secret that minted this token
    (`signed_with`). At list time we compare this against the current
    fingerprint so the UI can flag tokens whose signing secret has been
    rotated since — those JWTs no longer verify and the operator needs
    to regenerate them (see `list_api_tokens`).

    The token of a plugin belongs to the plugin, not to a user, and lasts
    until the plugin is uninstalled.
    """
    config = load_auth_config()
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    token_id = token_hash[:16]
    user = None if plugin else find_user(owner, config)

    token_entry = {
        "id": token_id,
        "name": token_name,
        "token_hash": token_hash,
        "token_prefix": token[:12] + "...",
        "scope": scope,
        "owner_uid": user["uid"] if user else None,
        "created_at": datetime.utcnow().isoformat() + "Z",
        "expires_at": None if plugin else (datetime.utcnow() + timedelta(days=365)).isoformat() + "Z",
        "signed_with": _jwt_secret_fingerprint(),
    }
    if plugin:
        token_entry["plugin"] = plugin

    config.setdefault("api_tokens", [])
    config["api_tokens"].append(token_entry)
    save_auth_config(config)
    return token_entry


def list_api_tokens(owner=None):
    """List stored API token metadata (no actual tokens are returned): those
    of the user `owner`, or every one when it is None.

    Each entry carries:
      * `owner`    — the user it belongs to.
      * `revoked`  — token hash is in the revocation list.
      * `valid`    — JWT can still be verified with the current secret.
                     `True` when `signed_with` matches the current
                     fingerprint, `False` when it doesn't (jwt_secret
                     rotated → JWT signature broken), `None` for legacy
                     entries created before this field existed (status
                     can only be confirmed by attempting a verify with
                     the real token, which we never see at list time).
      * `invalidation_reason` — human-readable explanation when
                                `valid is False`, otherwise absent.

    The UI uses these flags to flag tokens that look stored but no
    longer authenticate — preventing the "I have the token but it
    returns 401" rabbit hole.
    """
    config = load_auth_config()
    tokens = config.get("api_tokens", [])
    revoked = set(config.get("revoked_tokens", []))
    current_fp = _jwt_secret_fingerprint()

    result = []
    for t in tokens:
        user = _token_owner(t, config)
        if owner is not None and (user is None or user.get("username") != owner):
            continue
        signed_with = t.get("signed_with")
        if signed_with is None:
            valid = None  # legacy entry — unknown
            reason = None
        elif signed_with == current_fp:
            valid = True
            reason = None
        else:
            valid = False
            reason = ("Signed with a previous jwt_secret. The signing "
                      "secret has been rotated since this token was "
                      "issued — its JWT can no longer be verified. "
                      "Revoke this token and generate a new one.")

        entry = {
            "id": t.get("id"),
            "name": t.get("name", "API Token"),
            # Tokens issued before scope existed carry no claim and verify
            # as full_admin, so the list reflects that rather than the
            # read-only default a new token gets.
            "scope": t.get("scope", "full_admin"),
            "owner": user.get("username") if user else None,
            "token_prefix": t.get("token_prefix", "***"),
            "created_at": t.get("created_at"),
            "expires_at": t.get("expires_at"),
            "plugin": t.get("plugin"),
            "revoked": t.get("token_hash") in revoked,
            "valid": valid,
        }
        if reason:
            entry["invalidation_reason"] = reason
        result.append(entry)
    return result


def revoke_api_token(token_id, owner=None):
    """
    Revoke an API token by its ID: one of the user `owner`, or any when it
    is None. Adds the token hash to the revoked list so it fails verification.
    Returns (success: bool, message: str)
    """
    config = load_auth_config()
    tokens = config.get("api_tokens", [])

    target = None
    for t in tokens:
        if t.get("id") == token_id:
            target = t
            break

    if target and owner is not None:
        user = _token_owner(target, config)
        if user is None or user.get("username") != owner:
            target = None
    if not target:
        return False, "Token not found"

    token_hash = target.get("token_hash")
    config.setdefault("revoked_tokens", [])

    if token_hash in config["revoked_tokens"]:
        return False, "Token is already revoked"

    config["revoked_tokens"].append(token_hash)

    # Remove from the active tokens list
    config["api_tokens"] = [t for t in tokens if t.get("id") != token_id]

    if save_auth_config(config):
        _invalidate_revoked_cache()
        return True, "Token revoked successfully"
    else:
        return False, "Failed to save configuration"


def get_auth_status():
    """
    Get current authentication status
    Returns dict with:
    {
        "auth_enabled": bool,
        "auth_configured": bool,
        "declined": bool,
        "username": str or None,
        "authenticated": bool,
        "totp_enabled": bool  # 2FA status
    }
    """
    config = load_auth_config()
    mode = access_mode(config)
    invalid = mode == "invalid"
    return {
        # An invalid configuration is closed: treat it as requiring
        # authentication so old clients never render an open dashboard.
        "auth_enabled": mode in ("password", "proxmox", "invalid"),
        "local_account": mode == "password",
        "pve_auth": bool(config.get("pve_auth")) and not invalid,
        "auth_configured": mode != "undecided",
        "auth_config_invalid": invalid,
        "declined": mode == "open",
        "access_mode": mode,
        "setup_code_required": setup_code_required(config),
        # The account name is told only to a signed-in session (see the route).
        "username": None,
        "authenticated": False,
        "profile": profile_for(mode),
        "capabilities": capabilities(mode),
        "totp_enabled": config.get("totp_enabled", False)  # Include 2FA status
    }


def setup_auth(username, password):
    """
    Set up the first local account, an administrator.
    Returns (success: bool, message: str)
    """
    # Refuse if real credentials already exist. Without this guard an
    # unauthenticated POST to /api/auth/setup would let an attacker overwrite
    # the existing admin credentials and take over the account. A declined
    # setup is marked configured but deliberately has no credentials, so it
    # must remain possible to finish setup later. See audit Tier 1 #4.
    existing = load_auth_config()
    if is_auth_config_invalid(existing):
        return False, INVALID_CONFIG_MESSAGE
    if existing.get("users") or (existing.get("username") and existing.get("password_hash")):
        return False, "Authentication is already configured"

    if not username or not password:
        return False, "Username and password are required"
    # Validar antes de consumir PREVIOUS_ADMIN: un alta rechazada no debe
    # alterar la identidad que otra versión podría reutilizar después.
    username_error = _new_username_error(username)
    if username_error:
        return False, username_error

    pw_err = _validate_password_strength(password)
    if pw_err:
        return False, pw_err

    # Es la cuenta del Monitor, como la única que había antes de que existieran
    # usuarios: conserva el nombre visible y el avatar del modo sin cuenta.
    # El uid se reutiliza únicamente para mantener la continuidad deliberada de
    # los tokens API; las sesiones del navegador terminan por session_version.
    # Solo un previous_admin completo y con el mismo username demuestra
    # continuidad de colecciones. Uno antiguo, incompleto o de otro username
    # recibe un owner aleatorio nuevo, aunque conserve el uid para los tokens.
    previous = existing.pop(PREVIOUS_ADMIN, None)
    identity = {}
    if isinstance(previous, dict) and isinstance(previous.get("uid"), str) and previous["uid"]:
        identity = {"uid": previous["uid"],
                    "session_version": int(previous.get("session_version") or 0) + 1}
        previous_owner = previous.get("collection_owner")
        if previous.get("username") == username and isinstance(previous_owner, str) and previous_owner:
            identity["collection_owner"] = previous_owner
    existing["users"] = [_new_user(username, hash_password(password), "admin", legacy=True,
                                   display_name=existing.get("display_name"), **identity)]
    existing.update({
        "enabled": True,
        "declined": False,
        "configured": True,
        "access_mode": "password",
    })

    if save_auth_config(existing):
        return True, "Authentication configured successfully"
    else:
        return False, "Failed to save authentication configuration"


def set_pve_auth(enabled):
    """Let Proxmox VE accounts sign in to the Monitor, with or without a local
    account. Without one, turning them off goes through choose_access_mode."""
    config = load_auth_config()
    if is_auth_config_invalid(config):
        return False, INVALID_CONFIG_MESSAGE
    if not enabled and access_mode(config) == "proxmox":
        return False, "Choose another way to reach the Monitor first"
    config["pve_auth"] = bool(enabled)
    if enabled:
        config.update({"configured": True, "declined": False})
        if not config.get("enabled"):
            config["access_mode"] = "proxmox"
    _invalidate_revoked_cache()
    if save_auth_config(config):
        return True, "Proxmox accounts saved"
    return False, "Failed to save configuration"


def _pve_ticket_session(token, config=None):
    """(username, scope) of a Proxmox VE ticket when those accounts may sign
    in, else None: the token is not a ticket."""
    import pve_auth
    if not pve_auth.is_ticket(token):
        return None
    config = load_auth_config() if config is None else config
    if not config.get("pve_auth"):
        return (None, None)
    return pve_auth.validate(token)


def decline_auth():
    """
    Mark authentication as declined by user: the Monitor stays open.
    Returns (success: bool, message: str)
    """
    success, message = choose_access_mode("open")
    return success, ("Authentication declined" if success else message)


def disable_auth(mode="read_only"):
    """
    Remove the password, leaving the Monitor read-only or open: never back
    to the undecided state of a new installation.
    Returns (success: bool, message: str)
    """
    success, message = choose_access_mode(mode)
    return success, ("Authentication disabled" if success else message)


def enable_auth():
    """
    Enable authentication (must already be configured)
    Returns (success: bool, message: str)
    """
    config = load_auth_config()
    if is_auth_config_invalid(config):
        return False, INVALID_CONFIG_MESSAGE

    if not config.get("users") and not (config.get("username") and config.get("password_hash")):
        return False, "Authentication not configured. Please set up username and password first."

    config["enabled"] = True
    config["declined"] = False
    config["access_mode"] = "password"

    if save_auth_config(config):
        return True, "Authentication enabled"
    else:
        return False, "Failed to save configuration"


def change_password(username, old_password, new_password, totp_code=None):
    """
    Change the password of the local user `username`.

    When 2FA is enabled on the account, a valid TOTP code (or backup code) is
    REQUIRED in addition to the current password — otherwise an attacker who
    obtained the password (e.g. via shoulder-surfing or phishing) could rotate
    it without the second factor and lock the legitimate user out. See audit
    Tier 1 #10.

    Returns (success: bool, message: str).
    """
    config = load_auth_config()
    if not config.get("enabled"):
        return False, "Authentication is not enabled"
    user = find_user(username, config)
    if user is None:
        return False, "This account has no local password"

    if not verify_password(old_password, user.get("password_hash", "")):
        return False, "Current password is incorrect"

    pw_err = _validate_password_strength(new_password)
    if pw_err:
        return False, f"New {pw_err[0].lower()}{pw_err[1:]}"

    # 2FA gate: if the account has TOTP enabled, the caller must prove they
    # also hold the second factor.
    if user.get("totp_enabled"):
        if not totp_code:
            return False, "2FA code required to change password"
        # Try TOTP first, then fall back to backup code (same UX as login).
        ok, _ = verify_totp(username, totp_code, use_backup=False)
        if not ok:
            ok, _ = verify_totp(username, totp_code, use_backup=True)
        if not ok:
            return False, "Invalid 2FA code"
        # Reload after possible backup-code consumption inside verify_totp.
        config = load_auth_config()
        user = find_user(username, config)

    user["password_hash"] = hash_password(new_password)
    user["session_version"] = int(user.get("session_version") or 0) + 1

    if save_auth_config(config):
        return True, "Password changed successfully"
    else:
        return False, "Failed to save new password"


def generate_totp_secret():
    """Generate a new TOTP secret key"""
    if not TOTP_AVAILABLE:
        return None
    return pyotp.random_base32()


def generate_totp_qr(username, secret):
    """
    Generate a QR code for TOTP setup
    Returns base64 encoded SVG image
    """
    if not TOTP_AVAILABLE:
        return None
    
    try:
        # Create TOTP URI
        totp = pyotp.TOTP(secret)
        uri = totp.provisioning_uri(
            name=username,
            issuer_name="ProxMenux Monitor"
        )
        
        qr = segno.make(uri)
        
        # Convert to SVG string
        buffer = io.BytesIO()
        qr.save(buffer, kind='svg', scale=4, border=2)
        svg_bytes = buffer.getvalue()
        svg_content = svg_bytes.decode('utf-8')
        
        # Return as data URL
        svg_base64 = base64.b64encode(svg_content.encode()).decode('utf-8')
        return f"data:image/svg+xml;base64,{svg_base64}"
    except Exception as e:
        print(f"Error generating QR code: {e}")
        return None


def generate_backup_codes(count=8):
    """Generate backup codes for 2FA recovery"""
    codes = []
    for _ in range(count):
        # Generate 8-character alphanumeric code
        code = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(8))
        # Format as XXXX-XXXX for readability
        formatted = f"{code[:4]}-{code[4:]}"
        codes.append({
            "code": hashlib.sha256(formatted.encode()).hexdigest(),
            "used": False
        })
    return codes


def setup_totp(username):
    """
    Set up TOTP for a user
    Returns (success: bool, secret: str, qr_code: str, backup_codes: list, message: str)
    """
    if not TOTP_AVAILABLE:
        return False, None, None, None, "2FA is not available (pyotp/segno not installed)"

    config = load_auth_config()

    if not config.get("enabled"):
        return False, None, None, None, "Authentication must be enabled first"

    user = find_user(username, config)
    if user is None:
        return False, None, None, None, "Invalid username"

    # Generate new secret and backup codes
    secret = generate_totp_secret()
    qr_code = generate_totp_qr(username, secret)
    backup_codes_plain = []
    backup_codes_hashed = generate_backup_codes()

    # Generate plain text backup codes for display (only returned once)
    for i in range(8):
        code = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(8))
        formatted = f"{code[:4]}-{code[4:]}"
        backup_codes_plain.append(formatted)
        backup_codes_hashed[i]["code"] = hashlib.sha256(formatted.encode()).hexdigest()

    # Store secret and hashed backup codes (not enabled yet until verified)
    user["totp_secret"] = secret
    user["backup_codes"] = backup_codes_hashed

    if save_auth_config(config):
        return True, secret, qr_code, backup_codes_plain, "2FA setup initiated"
    else:
        return False, None, None, None, "Failed to save 2FA configuration"


def verify_totp(username, token, use_backup=False):
    """
    Verify a TOTP token or backup code of the local user `username`
    Returns (success: bool, message: str)
    """
    if not TOTP_AVAILABLE and not use_backup:
        return False, "2FA is not available"

    config = load_auth_config()
    user = find_user(username, config)
    if user is None:
        return False, "Invalid username"

    if not user.get("totp_enabled"):
        return False, "2FA is not enabled"

    # Check backup code
    if use_backup:
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        for backup_code in user.get("backup_codes", []):
            if backup_code["code"] == token_hash and not backup_code["used"]:
                backup_code["used"] = True
                save_auth_config(config)
                return True, "Backup code accepted"
        return False, "Invalid or already used backup code"

    # Check TOTP token. `valid_window=1` accepts the previous, current and
    # next 30s timesteps, which is friendly to clock skew but lets a leaked
    # OTP be replayed for up to ~90s. Track the last successfully-used
    # timestep counter per account and reject anything <= that.
    import time as _time
    totp = pyotp.TOTP(user.get("totp_secret"))
    if not totp.verify(token, valid_window=1):
        return False, "Invalid 2FA code"

    # Find which counter the OTP corresponds to (one of current ± 1).
    # CRITICAL: `pyotp.TOTP.at(t)` takes a UNIX timestamp (seconds), NOT
    # a counter — passing the counter makes `at()` interpret it as a
    # tiny timestamp near the epoch and the same OTP comes back for
    # every step, so this loop never matched and verify_totp always
    # fell into the "fail closed" branch below, locking every 2FA user
    # out. We pass timestamps spaced by `interval` seconds and derive
    # the counter from the matched timestamp.
    interval = getattr(totp, 'interval', 30)
    now_ts = _time.time()
    matched_counter = None
    for delta_steps in (-1, 0, 1):
        probe_ts = now_ts + delta_steps * interval
        try:
            if totp.at(int(probe_ts)) == token:
                matched_counter = int(probe_ts) // interval
                break
        except Exception:
            continue
    if matched_counter is None:
        # `verify()` succeeded but we couldn't map to a counter — fail closed.
        return False, "Invalid 2FA code"

    # `last_totp_counter` may be stored as `null` for accounts that haven't
    # authenticated since the anti-replay tracking was introduced; it means
    # "no previous counter".
    last_counter = user.get("last_totp_counter")
    if last_counter is None:
        last_counter = -1
    if matched_counter <= last_counter:
        return False, "2FA code already used; wait for the next one"

    user["last_totp_counter"] = matched_counter
    save_auth_config(config)
    return True, "2FA verification successful"


def enable_totp(username, verification_token):
    """
    Enable TOTP after successful verification
    Returns (success: bool, message: str)
    """
    if not TOTP_AVAILABLE:
        return False, "2FA is not available"

    config = load_auth_config()
    user = find_user(username, config)
    if user is None:
        return False, "Invalid username"

    if not user.get("totp_secret"):
        return False, "2FA has not been set up. Please set up 2FA first."

    # Verify the token before enabling
    totp = pyotp.TOTP(user.get("totp_secret"))
    if not totp.verify(verification_token, valid_window=1):
        return False, "Invalid verification code. Please try again."

    user["totp_enabled"] = True

    if save_auth_config(config):
        return True, "2FA enabled successfully"
    else:
        return False, "Failed to enable 2FA"


def disable_totp(username, password, totp_code=None):
    """
    Disable TOTP (requires password confirmation AND a valid 2FA code).

    Previously this endpoint only required the password, which meant an
    attacker who phished or replayed the password could turn off the user's
    second factor entirely. Per audit Tier 1 #10 and the related frontend
    finding ("Disable 2FA solo password"), we now also demand a valid TOTP
    code (or backup code) to disable the protection it represents.

    Returns (success: bool, message: str).
    """
    config = load_auth_config()
    user = find_user(username, config)
    if user is None:
        return False, "Invalid username"

    if not verify_password(password, user.get("password_hash", "")):
        return False, "Invalid password"

    # If TOTP is currently active, require the second factor to disable it.
    if user.get("totp_enabled"):
        if not totp_code:
            return False, "2FA code required to disable 2FA"
        ok, _ = verify_totp(username, totp_code, use_backup=False)
        if not ok:
            ok, _ = verify_totp(username, totp_code, use_backup=True)
        if not ok:
            return False, "Invalid 2FA code"
        # Reload in case a backup code was consumed.
        config = load_auth_config()
        user = find_user(username, config)

    user["totp_enabled"] = False
    user["totp_secret"] = None
    user["backup_codes"] = []

    if save_auth_config(config):
        return True, "2FA disabled successfully"
    else:
        return False, "Failed to disable 2FA"


# -------------------------------------------------------------------
# SSL/HTTPS Certificate Management
# -------------------------------------------------------------------

SSL_CONFIG_FILE = Path(os.environ.get("PROXMENUX_SSL_CONFIG", "/etc/proxmenux/ssl_config.json"))

# Default Proxmox certificate paths
PROXMOX_CERT_PATH = "/etc/pve/local/pve-ssl.pem"
PROXMOX_KEY_PATH = "/etc/pve/local/pve-ssl.key"
# When the admin uploads a custom certificate via the PVE UI, it's written
# to `pveproxy-ssl.pem` instead and PVE itself prefers it. We do the same so
# `detect_proxmox_certificates` reflects the cert the user actually wants
# served. Issue #181.
PROXMOX_CUSTOM_CERT_PATH = "/etc/pve/local/pveproxy-ssl.pem"
PROXMOX_CUSTOM_KEY_PATH = "/etc/pve/local/pveproxy-ssl.key"

_SSL_RUNTIME_LOCK = threading.RLock()
_SSL_RUNTIME_REFRESH_LOCK = threading.Lock()
_SSL_RUNTIME_CONTEXT = None
_SSL_RUNTIME_FINGERPRINT = ""
_SSL_RUNTIME_CERT_PATH = ""
_SSL_RUNTIME_KEY_PATH = ""
_SSL_RUNTIME_SOURCE = "none"
_SSL_RUNTIME_LAST_REFRESH_ERROR = ""


def load_ssl_config():
    """Load SSL configuration from file"""
    if not SSL_CONFIG_FILE.exists():
        return {
            "enabled": False,
            "cert_path": "",
            "key_path": "",
            "source": "none"  # "none", "proxmox", "custom"
        }
    
    try:
        with open(SSL_CONFIG_FILE, 'r') as f:
            config = json.load(f)
            config.setdefault("enabled", False)
            config.setdefault("cert_path", "")
            config.setdefault("key_path", "")
            config.setdefault("source", "none")
            return config
    except Exception:
        return {
            "enabled": False,
            "cert_path": "",
            "key_path": "",
            "source": "none"
        }


def save_ssl_config(config):
    """Save SSL configuration to file"""
    try:
        SSL_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(SSL_CONFIG_FILE, 'w') as f:
            json.dump(config, f, indent=2)
        return True
    except Exception as e:
        print(f"Error saving SSL config: {e}")
        return False


def _detect_proxmox_certificate_paths():
    """Return the certificate pair currently preferred by Proxmox."""
    if os.path.isfile(PROXMOX_CUSTOM_CERT_PATH) and os.path.isfile(PROXMOX_CUSTOM_KEY_PATH):
        return PROXMOX_CUSTOM_CERT_PATH, PROXMOX_CUSTOM_KEY_PATH
    if os.path.isfile(PROXMOX_CERT_PATH) and os.path.isfile(PROXMOX_KEY_PATH):
        return PROXMOX_CERT_PATH, PROXMOX_KEY_PATH
    pbs_cert, pbs_key = "/etc/proxmox-backup/proxy.pem", "/etc/proxmox-backup/proxy.key"
    if os.path.isfile(pbs_cert) and os.path.isfile(pbs_key):
        return pbs_cert, pbs_key
    return "", ""


def detect_proxmox_certificates():
    """
    Detect available Proxmox certificates.
    Returns dict with detection results.

    Prefers the custom-uploaded `pveproxy-ssl.pem` (what PVE itself uses
    when the admin uploaded a Let's Encrypt / commercial cert via the UI)
    and falls back to the default self-signed `pve-ssl.pem`. Issue #181 —
    detector solo encontraba pve-ssl.pem.
    """
    result = {
        "proxmox_available": False,
        "proxmox_cert": PROXMOX_CERT_PATH,
        "proxmox_key": PROXMOX_KEY_PATH,
        "cert_info": None
    }

    cert_path, key_path = _detect_proxmox_certificate_paths()
    if cert_path and key_path:
        result["proxmox_cert"] = cert_path
        result["proxmox_key"] = key_path
        result["proxmox_available"] = True

    if result["proxmox_available"]:
        # Try to get certificate info from whichever cert we picked.
        try:
            import subprocess
            cert_output = subprocess.run(
                ["openssl", "x509", "-in", result["proxmox_cert"], "-noout", "-subject", "-enddate", "-issuer"],
                capture_output=True, text=True, timeout=5
            )
            if cert_output.returncode == 0:
                lines = cert_output.stdout.strip().split('\n')
                info = {}
                for line in lines:
                    if line.startswith("subject="):
                        info["subject"] = line.replace("subject=", "").strip()
                    elif line.startswith("notAfter="):
                        info["expires"] = line.replace("notAfter=", "").strip()
                    elif line.startswith("issuer="):
                        issuer = line.replace("issuer=", "").strip()
                        info["issuer"] = issuer
                        info["is_self_signed"] = info.get("subject", "") == issuer
                result["cert_info"] = info
        except Exception:
            pass
    
    return result


def validate_certificate_files(cert_path, key_path):
    """
    Validate that cert and key files exist and are readable.
    Returns (valid: bool, message: str)
    """
    if not cert_path or not key_path:
        return False, "Certificate and key paths are required"
    
    if not os.path.isfile(cert_path):
        return False, f"Certificate file not found: {cert_path}"
    
    if not os.path.isfile(key_path):
        return False, f"Key file not found: {key_path}"
    
    # Verify files are readable
    try:
        with open(cert_path, 'r') as f:
            content = f.read(100)
            if "BEGIN CERTIFICATE" not in content and "BEGIN TRUSTED CERTIFICATE" not in content:
                return False, "Certificate file does not appear to be a valid PEM certificate"
        
        with open(key_path, 'r') as f:
            content = f.read(100)
            if "BEGIN" not in content or "KEY" not in content:
                return False, "Key file does not appear to be a valid PEM key"
    except PermissionError:
        return False, "Cannot read certificate files. Check file permissions."
    except Exception as e:
        return False, f"Error reading certificate files: {str(e)}"
    
    # Parse the complete chain and verify that the private key matches it.
    try:
        import ssl
        test_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        test_context.load_cert_chain(cert_path, key_path)
    except Exception as e:
        return False, f"Certificate or private key is invalid: {str(e)}"
    
    return True, "Certificate files are valid"


def _certificate_pair_fingerprint(cert_path, key_path):
    digest = hashlib.sha256()
    for path in (cert_path, key_path):
        with open(path, "rb") as source:
            for chunk in iter(lambda: source.read(65536), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _build_server_ssl_context(cert_path, key_path):
    import ssl

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context


def _record_ssl_refresh_error(error):
    """Log one warning per distinct automatic-refresh failure."""
    global _SSL_RUNTIME_LAST_REFRESH_ERROR

    message = str(error)
    with _SSL_RUNTIME_LOCK:
        if message == _SSL_RUNTIME_LAST_REFRESH_ERROR:
            return
        _SSL_RUNTIME_LAST_REFRESH_ERROR = message
    print(
        "[ProxMenux] TLS certificate refresh skipped; "
        f"the active certificate remains unchanged: {message}",
        flush=True,
    )


def _persist_active_proxmox_certificate_paths(cert_path, key_path):
    """Keep the selected Proxmox pair in sync for the next service start."""
    config = load_ssl_config()
    if not config.get("enabled") or config.get("source") != "proxmox":
        return
    if config.get("cert_path") == cert_path and config.get("key_path") == key_path:
        return

    updated_config = dict(config)
    updated_config["cert_path"] = cert_path
    updated_config["key_path"] = key_path
    if not save_ssl_config(updated_config):
        print(
            "[ProxMenux] Warning: the renewed Proxmox certificate is active, "
            "but its paths could not be saved for the next service start",
            flush=True,
        )


_RELOADABLE_SSL_SOURCES = ("proxmox", "custom")


def _refresh_ssl_context_for_handshake():
    """Activate a renewed certificate pair just before a TLS handshake.

    The Proxmox source follows the pair Proxmox prefers; a custom source
    follows the files it was configured with, so a certificate renewed on
    disk (Proxmox ACME, certbot or any other tool) is used without a restart.
    This deliberately has no timer and does not depend on inotify (pmxcfs can
    update /etc/pve without emitting a local event).  The small PEM pair is
    inspected only when a client starts a new TLS connection.  Any missing,
    partial or mismatched pair leaves the already-active context untouched.
    """
    global _SSL_RUNTIME_LAST_REFRESH_ERROR

    with _SSL_RUNTIME_LOCK:
        if _SSL_RUNTIME_SOURCE not in _RELOADABLE_SSL_SOURCES or _SSL_RUNTIME_CONTEXT is None:
            return False

    # Several browser connections can arrive together. Only one of them may
    # validate/swap a newly written pair; the others reuse its result.
    with _SSL_RUNTIME_REFRESH_LOCK:
        with _SSL_RUNTIME_LOCK:
            if _SSL_RUNTIME_SOURCE not in _RELOADABLE_SSL_SOURCES or _SSL_RUNTIME_CONTEXT is None:
                return False
            source = _SSL_RUNTIME_SOURCE
            active_fingerprint = _SSL_RUNTIME_FINGERPRINT
            active_cert_path = _SSL_RUNTIME_CERT_PATH
            active_key_path = _SSL_RUNTIME_KEY_PATH

        if source == "proxmox":
            cert_path, key_path = _detect_proxmox_certificate_paths()
            if not cert_path or not key_path:
                raise RuntimeError("No complete Proxmox certificate/key pair was detected")
        else:
            cert_path, key_path = active_cert_path, active_key_path
            if not (os.path.isfile(cert_path) and os.path.isfile(key_path)):
                raise RuntimeError("The configured certificate/key pair is not complete")

        candidate_fingerprint = _certificate_pair_fingerprint(cert_path, key_path)
        paths_changed = cert_path != active_cert_path or key_path != active_key_path
        if candidate_fingerprint == active_fingerprint and not paths_changed:
            return False

        # reload_server_ssl_context builds and validates the replacement first
        # and checks that neither PEM changed while it was being loaded. The
        # global context is swapped only after all of those checks succeed.
        changed = reload_server_ssl_context(cert_path, key_path)
        _persist_active_proxmox_certificate_paths(cert_path, key_path)
        with _SSL_RUNTIME_LOCK:
            _SSL_RUNTIME_LAST_REFRESH_ERROR = ""

        if changed:
            print(
                f"[ProxMenux] Renewed TLS certificate activated from {cert_path}",
                flush=True,
            )
        return changed


def create_reloadable_ssl_context(cert_path, key_path):
    """Create the stable server context used by automatic and manual reloads."""
    global _SSL_RUNTIME_CONTEXT
    global _SSL_RUNTIME_FINGERPRINT
    global _SSL_RUNTIME_CERT_PATH
    global _SSL_RUNTIME_KEY_PATH
    global _SSL_RUNTIME_SOURCE
    global _SSL_RUNTIME_LAST_REFRESH_ERROR

    context = _build_server_ssl_context(cert_path, key_path)
    fingerprint = _certificate_pair_fingerprint(cert_path, key_path)
    config = load_ssl_config()
    source = config.get("source", "none") if config.get("enabled") else "none"

    def _select_active_context(ssl_socket, _server_name, _initial_context):
        try:
            _refresh_ssl_context_for_handshake()
        except Exception as error:
            # Never fail a client handshake because Proxmox is between the
            # certificate and key writes. The previously validated context
            # remains authoritative until a later connection can load both.
            _record_ssl_refresh_error(error)
        with _SSL_RUNTIME_LOCK:
            active_context = _SSL_RUNTIME_CONTEXT
        if active_context is not None and ssl_socket.context is not active_context:
            ssl_socket.context = active_context

    context.sni_callback = _select_active_context
    with _SSL_RUNTIME_LOCK:
        _SSL_RUNTIME_CONTEXT = context
        _SSL_RUNTIME_FINGERPRINT = fingerprint
        _SSL_RUNTIME_CERT_PATH = cert_path
        _SSL_RUNTIME_KEY_PATH = key_path
        _SSL_RUNTIME_SOURCE = source
        _SSL_RUNTIME_LAST_REFRESH_ERROR = ""
    return context


def reload_server_ssl_context(cert_path, key_path):
    """Validate and activate a new certificate for subsequent TLS handshakes."""
    global _SSL_RUNTIME_CONTEXT
    global _SSL_RUNTIME_FINGERPRINT
    global _SSL_RUNTIME_CERT_PATH
    global _SSL_RUNTIME_KEY_PATH

    before_fingerprint = _certificate_pair_fingerprint(cert_path, key_path)
    replacement = _build_server_ssl_context(cert_path, key_path)
    after_fingerprint = _certificate_pair_fingerprint(cert_path, key_path)
    if before_fingerprint != after_fingerprint:
        raise RuntimeError("Certificate files changed while they were being loaded")

    with _SSL_RUNTIME_LOCK:
        if _SSL_RUNTIME_CONTEXT is None:
            raise RuntimeError("The HTTPS runtime is not initialized")
        changed = after_fingerprint != _SSL_RUNTIME_FINGERPRINT
        if changed:
            _SSL_RUNTIME_CONTEXT = replacement
            _SSL_RUNTIME_FINGERPRINT = after_fingerprint
        _SSL_RUNTIME_CERT_PATH = cert_path
        _SSL_RUNTIME_KEY_PATH = key_path
    return changed


def configure_ssl(cert_path, key_path, source="custom"):
    """
    Configure SSL with given certificate and key paths.
    Returns (success: bool, message: str)
    """
    valid, message = validate_certificate_files(cert_path, key_path)
    if not valid:
        return False, message
    
    config = {
        "enabled": True,
        "cert_path": cert_path,
        "key_path": key_path,
        "source": source
    }
    
    if save_ssl_config(config):
        return True, "SSL configured successfully. Restart the monitor service to apply changes."
    else:
        return False, "Failed to save SSL configuration"


def disable_ssl():
    """Disable SSL and return to HTTP"""
    config = {
        "enabled": False,
        "cert_path": "",
        "key_path": "",
        "source": "none"
    }
    
    if save_ssl_config(config):
        return True, "SSL disabled. Restart the monitor service to apply changes."
    else:
        return False, "Failed to save SSL configuration"


def get_ssl_context():
    """
    Get SSL context for Flask if SSL is configured and enabled.
    Returns tuple (cert_path, key_path) or None
    """
    config = load_ssl_config()
    
    if not config.get("enabled"):
        return None
    
    cert_path = config.get("cert_path", "")
    key_path = config.get("key_path", "")
    
    if cert_path and key_path and os.path.isfile(cert_path) and os.path.isfile(key_path):
        return (cert_path, key_path)
    
    return None


def authenticate(username, password, totp_token=None):
    """
    Authenticate a local user with username, password, and optional TOTP
    Returns (success: bool, token: str or None, requires_totp: bool, message: str)
    """
    config = load_auth_config()

    if not config.get("enabled"):
        return False, None, False, "Authentication is not enabled"

    user = find_user(username, config)
    # A deactivated user reads as a wrong password: nobody learns it exists.
    if user is None or user.get("disabled"):
        return False, None, False, "Invalid username or password"

    if not verify_password(password, user.get("password_hash", "")):
        return False, None, False, "Invalid username or password"

    # Lazy migration: if the stored hash is the legacy unsalted SHA-256, replace
    # it with a fresh PBKDF2 hash now that we have the cleartext in hand. The
    # next login uses the new hash; the legacy code path stays around only as
    # the recognition entry in `verify_password`. Audit Tier 4 #23.
    upgraded = _maybe_rehash_password(password, user.get("password_hash", ""))
    if upgraded:
        user["password_hash"] = upgraded
        try:
            save_auth_config(config)
        except Exception as e:
            # Don't block login if persistence fails — the user is still
            # authenticated and we can rehash on a future login attempt.
            print(f"[auth] Failed to persist rehashed password: {e}")

    if user.get("totp_enabled"):
        if not totp_token:
            # First step: password OK, now request TOTP code (not a failure)
            return False, None, True, "2FA code required"

        # Verify TOTP token or backup code
        success, message = verify_totp(username, totp_token, use_backup=len(totp_token) == 9)  # Backup codes are formatted XXXX-XXXX
        if not success:
            # TOTP code is wrong: return requires_totp=False so the caller
            # logs it as a real authentication failure for Fail2Ban
            return False, None, False, "Invalid 2FA code"

    token = generate_token(username)
    if token:
        return True, token, False, "Authentication successful"
    else:
        return False, None, False, "Failed to generate authentication token"


# ---------------------------------------------------------------------------
# User profile (Fase 2, v1.2.2)
# ---------------------------------------------------------------------------
#
# Display name + avatar. Both are optional decorations on top of the
# existing username + password. The display name lives inside auth.json
# (one extra string field). The avatar is stored as a binary file next
# to auth.json so the JSON stays small and the image can be served
# without re-encoding.
#
# No email field — the Monitor doesn't send mail (no password reset, no
# confirmation), and the operator-of-PVE-as-root use case never benefits
# from one. If OIDC lands in v1.3.0 we'll surface whatever the issuer
# claims, but we don't ask the operator for an email manually.


def get_user_profile(username=None):
    """Return the profile decorations of the signed-in user `username`.

    Returns a dict with:
      {
        "username":        str | None,
        "display_name":    str | None,  # may equal username
        "profile":         str | None,  # admin, observer, operator...
        "local":           bool,        # a local user, who can edit them
        "has_avatar":      bool,
        "avatar_mtime":    float | None,  # for cache-busting URLs
        "avatar_content_type": str | None,
      }
    Without a local user (an open Monitor, or a Proxmox VE account), the
    display name and avatar kept for the Monitor itself are shown.
    """
    config = load_auth_config()
    user = find_user(username, config)
    external = username is not None and user is None
    # An account from outside the Monitor has its own decorations, kept by
    # its sign-in; that of the Monitor belongs to whoever reaches it without
    # an account. A subject of the OpenID Connect provider shows the name
    # given to it until it sets one.
    avatar_file, type_file = _avatar_paths({"external": username} if external else user)
    if external:
        display_name = ((config.get("external_profiles") or {}).get(username) or {}).get("display_name") or None
    else:
        display_name = (user or config).get("display_name") or None
    if external and not display_name and username.startswith(OIDC_PREFIX):
        import oidc_manager
        display_name = (oidc_manager.subject_choice(username[len(OIDC_PREFIX):]) or {}).get("name")

    has_avatar = avatar_file.exists() and avatar_file.stat().st_size > 0
    avatar_mtime = None
    avatar_content_type = None
    if has_avatar:
        try:
            avatar_mtime = avatar_file.stat().st_mtime
        except OSError:
            avatar_mtime = None
        try:
            if type_file.exists():
                avatar_content_type = type_file.read_text().strip() or None
        except OSError:
            avatar_content_type = None

    return {
        "username": username,
        "display_name": display_name,
        "profile": user.get("profile") if user else None,
        "local": user is not None,
        "has_avatar": has_avatar,
        "avatar_mtime": avatar_mtime,
        "avatar_content_type": avatar_content_type,
    }


def _avatar_paths(user):
    """(image, content type) files of a user's avatar. The account the
    Monitor had before users existed keeps the files it used then, which are
    also shown without a local user."""
    if user is None or user.get("legacy"):
        return AVATAR_FILE, AVATAR_CONTENT_TYPE_FILE
    folder = CONFIG_DIR / "avatars"
    if user.get("external"):
        # A Proxmox or OpenID Connect account is named by its sign-in, which
        # may hold characters a file name should not.
        key = hashlib.sha256(user["external"].encode("utf-8")).hexdigest()[:24]
        return folder / f"ext-{key}.bin", folder / f"ext-{key}.type"
    return folder / f"{user['uid']}.bin", folder / f"{user['uid']}.type"


def _profile_owner(username):
    """(user, error) for the profile decorations of `username`. An account
    signed in from outside the Monitor (Proxmox, OpenID Connect) keeps its
    display name and avatar here too, by its sign-in: they only decorate the
    header, its identity and permissions still come from where it signs in."""
    if username is None:
        return None, None
    user = find_user(username)
    return (user if user is not None else {"external": username}), None


def set_display_name(display_name, username=None):
    """Persist (or clear) the display name of the local user `username`,
    or of the Monitor itself without one.

    Accepts any string up to 64 chars. An empty / whitespace-only value
    clears the field — the dropdown then falls back to the raw username
    when rendering. Returns (success: bool, message: str).
    """
    cleaned = (display_name or "").strip()
    if len(cleaned) > 64:
        return False, "Display name must be 64 characters or less"
    # Disallow control characters — a display name with embedded \n
    # would break the avatar dropdown layout.
    if any(ord(ch) < 0x20 for ch in cleaned):
        return False, "Display name contains control characters"

    owner, error = _profile_owner(username)
    if error:
        return False, error
    config = load_auth_config()
    if owner and owner.get("external"):
        target = config.setdefault("external_profiles", {}).setdefault(username, {})
    else:
        target = find_user(username, config) if owner else config
    target["display_name"] = cleaned or None
    if not save_auth_config(config):
        return False, "Failed to save profile"
    return True, "Display name updated"


def save_avatar(content_bytes, content_type, username=None):
    """Persist a new avatar image for the local user `username`. Best-effort
    validation:

      • Content-Type must be one of `AVATAR_ALLOWED_CONTENT_TYPES`.
      • Size must be <= `AVATAR_MAX_BYTES` (2 MB).
      • Magic-number check — first few bytes must match a supported image
        format. This blocks a `.png`-renamed `.exe` from being served as
        an image to other browsers.

    Returns (success: bool, message: str). Does not resize — the
    frontend always renders the avatar inside a `rounded-full` with
    `object-cover`, so any aspect ratio displays correctly. Operators
    who want a smaller file can compress before upload.
    """
    owner, error = _profile_owner(username)
    if error:
        return False, error
    if not isinstance(content_bytes, (bytes, bytearray)) or not content_bytes:
        return False, "No image data"
    if len(content_bytes) > AVATAR_MAX_BYTES:
        return False, f"Image exceeds {AVATAR_MAX_BYTES // (1024 * 1024)} MB limit"
    if content_type not in AVATAR_ALLOWED_CONTENT_TYPES:
        return False, f"Unsupported image type: {content_type}"

    # Magic-number sniffing: trust the Content-Type but verify.
    head = bytes(content_bytes[:12])
    looks_valid = (
        head.startswith(b"\x89PNG\r\n\x1a\n") or          # PNG
        head.startswith(b"\xff\xd8\xff") or               # JPEG
        (head[:4] == b"RIFF" and head[8:12] == b"WEBP") or  # WebP
        head.startswith(b"GIF87a") or head.startswith(b"GIF89a")  # GIF
    )
    if not looks_valid:
        return False, "Image bytes don't match a supported format"

    avatar_file, type_file = _avatar_paths(owner)
    try:
        ensure_config_dir()
        avatar_file.parent.mkdir(parents=True, exist_ok=True)
        # Write atomically — tmp + rename so a crashed write never leaves
        # a half-written avatar file that the GET endpoint would serve as
        # corrupt bytes.
        tmp_avatar = avatar_file.with_suffix(avatar_file.suffix + ".tmp")
        with open(tmp_avatar, "wb") as f:
            f.write(content_bytes)
        os.replace(tmp_avatar, avatar_file)
        type_file.write_text(content_type)
        try:
            os.chmod(avatar_file, 0o600)
        except OSError:
            # Best-effort permission tighten; not fatal if the FS doesn't
            # support it (e.g. some bind-mounted scenarios).
            pass
        return True, "Avatar saved"
    except Exception as e:
        return False, f"Failed to save avatar: {e}"


def delete_avatar(username=None):
    """Remove the stored avatar file of the local user `username`. Returns
    (success, message). No-op when there's nothing to delete (still returns
    success)."""
    owner, error = _profile_owner(username)
    if error:
        return False, error
    try:
        for path in _avatar_paths(owner):
            if path.exists():
                path.unlink()
        return True, "Avatar removed"
    except Exception as e:
        return False, f"Failed to remove avatar: {e}"


def get_avatar_bytes(username=None):
    """Return (bytes, content_type) for the avatar of `username`, or
    (None, None) if no avatar is set or the file is unreadable. The caller is
    responsible for the HTTP response; this only handles the I/O."""
    user, _ = _profile_owner(username)
    avatar_file, type_file = _avatar_paths(user)
    if not avatar_file.exists():
        return None, None
    try:
        data = avatar_file.read_bytes()
    except OSError:
        return None, None
    content_type = "application/octet-stream"
    try:
        if type_file.exists():
            ct = type_file.read_text().strip()
            if ct in AVATAR_ALLOWED_CONTENT_TYPES:
                content_type = ct
    except OSError:
        pass
    return data, content_type
