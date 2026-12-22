"""Local PBS maintenance information and remote, read-only PBS monitoring."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote, urlencode, urlsplit

import auth_manager

try:
    from proxmox_platform import detect_platform
except ModuleNotFoundError:
    # Development checkout; AppImage bundles the canonical shared detector.
    _path = Path(__file__).resolve().parents[2] / "scripts/global/proxmox_platform.py"
    _spec = importlib.util.spec_from_file_location("proxmox_platform", _path)
    _platform_module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_platform_module)
    detect_platform = _platform_module.detect_platform

_lock = threading.RLock()
_platform_cache = (0, {})
_status_cache = {}
PBS_SERVICES = ("proxmox-backup", "proxmox-backup-proxy")
MAX_RESPONSE = 4 * 1024 * 1024


class PBSError(ValueError):
    def __init__(self, message, *, code="pbs_unknown", params=None):
        super().__init__(message)
        self.code = code
        self.params = params

    def problem(self):
        return {"code": self.code, **({"params": self.params} if self.params else {})}


def get_platform():
    global _platform_cache
    with _lock:
        if _platform_cache[0] <= time.monotonic():
            _platform_cache = (time.monotonic() + 60, detect_platform())
        return dict(_platform_cache[1])


def is_pbs_host():
    return get_platform().get("product") == "pbs"


def local_available():
    """This host runs PBS: as its product, or installed next to PVE."""
    if is_pbs_host():
        return True
    return bool(shutil.which("proxmox-backup-manager")) and any(
        Path(folder, "proxmox-backup-proxy.service").exists()
        for folder in ("/lib/systemd/system", "/usr/lib/systemd/system"))


def _local_version():
    if is_pbs_host():
        return get_platform().get("version")
    try:
        result = subprocess.run(["dpkg-query", "-W", "-f=${Version}", "proxmox-backup-server"],
                                capture_output=True, text=True, timeout=5)
        return result.stdout.strip() or None if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _servers_path():
    return auth_manager.CONFIG_DIR / "pbs_servers.json"


def _load_servers():
    try:
        data = json.loads(_servers_path().read_text())
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise ValueError()
        return data
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise PBSError("Could not read the PBS server configuration.", code="pbs_config_read") from exc


def _save_servers(servers):
    auth_manager.ensure_config_dir()
    descriptor, temporary = tempfile.mkstemp(prefix=".pbs-servers-", dir=auth_manager.CONFIG_DIR)
    try:
        with os.fdopen(descriptor, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(servers, handle, indent=2)
        os.replace(temporary, _servers_path())
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    _status_cache.clear()


def public_servers():
    fields = ("id", "name", "url", "token_id", "fingerprint")
    with _lock:
        return [{**{key: row.get(key, "") for key in fields}, "has_token": bool(row.get("token_secret"))}
                for row in _load_servers()]


def _validate_server(data, previous=None, fields=("name", "url", "token_id", "token_secret", "fingerprint")):
    if not isinstance(data, dict):
        raise PBSError("Invalid PBS server configuration.", code="pbs_invalid_config")
    previous = previous or {}
    row = {field: data.get(field, previous.get(field, "")) for field in fields}
    if any(not isinstance(value, str) or len(value) > 4096 for value in row.values()):
        raise PBSError("Invalid PBS connection field.", code="pbs_invalid_field")
    row["name"] = row["name"].strip()
    row["url"] = row["url"].strip().rstrip("/")
    try:
        parts = urlsplit(row["url"])
        parts.port
        if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment):
            raise ValueError()
    except ValueError as exc:
        raise PBSError("Use an HTTPS PBS URL without embedded credentials, query or fragment.", code="pbs_invalid_url") from exc
    if not row["name"] or len(row["name"]) > 128:
        raise PBSError("A server name of at most 128 characters is required.", code="pbs_name_required")
    # A saved token only goes back to the server and certificate it was saved for.
    if previous and "token_secret" in row and "token_secret" not in data:
        fingerprint = row["fingerprint"].strip().lower().replace(":", "")
        if row["url"] != previous.get("url", "") or fingerprint != previous.get("fingerprint", ""):
            row["token_secret"] = ""
    if "token_id" not in row:
        return _validated_fingerprint(row)
    row["token_id"] = row["token_id"].strip()
    if not re.fullmatch(r"[^\s:!]+@[^\s:!]+![^\s:!]+", row["token_id"]):
        raise PBSError("Enter a PBS API token ID in user@realm!token format.", code="pbs_token_id_format")
    if (not row["token_secret"] or not row["token_secret"].isascii()
            or any(char.isspace() or ord(char) < 32 for char in row["token_secret"])):
        raise PBSError("A valid API token secret is required.", code="pbs_token_secret")
    if not row["token_id"].isascii():
        raise PBSError("Invalid API token ID.", code="pbs_invalid_token_id")
    return _validated_fingerprint(row)


def _validated_fingerprint(row):
    fingerprint = row["fingerprint"].strip().lower().replace(":", "")
    if fingerprint and not re.fullmatch("[a-f0-9]{64}", fingerprint):
        raise PBSError("The certificate fingerprint must be SHA256 (64 hex characters).", code="pbs_invalid_fingerprint")
    row["fingerprint"] = fingerprint
    return row


def _remote_get(server, endpoint):
    """Validate the TLS peer BEFORE transmitting the PBS token (no redirects)."""
    return _remote_request(server, "GET", endpoint, {
        "Authorization": "PBSAPIToken=" + server["token_id"] + ":" + server["token_secret"]})


def _remote_request(server, method, endpoint, headers, form=None,
                    rejected="PBS rejected the API token or its permissions. Check both the user and token ACLs.",
                    *, rejected_code="pbs_token_rejected"):
    """One request to PBS; credentials leave only after the certificate is checked."""
    parts = urlsplit(server["url"])
    fingerprint = server.get("fingerprint")
    if fingerprint:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # Authenticated by the explicit pin below.
    else:
        context = ssl.create_default_context()
    connection = http.client.HTTPSConnection(parts.hostname, parts.port or 443,
                                              timeout=5, context=context)
    try:
        connection.connect()
        if fingerprint:
            actual = hashlib.sha256(connection.sock.getpeercert(binary_form=True)).hexdigest()
            if not hmac.compare_digest(actual, fingerprint):
                raise PBSError("PBS certificate fingerprint does not match. No credentials were sent.", code="pbs_fingerprint_mismatch")
        path = parts.path.rstrip("/") + "/api2/json" + endpoint
        body = urlencode(form) if form is not None else None
        request_headers = {"Accept": "application/json", **headers}
        if body is not None:
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        content = response.read(MAX_RESPONSE + 1)
        if response.status in (401, 403):
            raise PBSError(rejected, code=rejected_code)
        if response.status != 200 or len(content) > MAX_RESPONSE:
            raise PBSError("PBS returned an invalid response. Redirects are not followed.", code="pbs_invalid_response")
        document = json.loads(content)
        if not isinstance(document, dict) or "data" not in document:
            raise PBSError("PBS returned an invalid JSON document.", code="pbs_invalid_json")
        return document["data"]
    except PBSError:
        raise
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise PBSError("Could not connect to PBS over verified HTTPS. Check the address, certificate and service.", code="pbs_connect_failed") from exc
    finally:
        connection.close()


def save_server(data):
    identifier = data.get("id") if isinstance(data, dict) else None
    if identifier is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(identifier)):
        raise PBSError("Invalid PBS server ID.", code="pbs_invalid_id")
    with _lock:
        previous = next((row for row in _load_servers() if row["id"] == identifier), None)
    row = _validate_server(data, previous)
    # /version may be public; validate credentials on the protected status API.
    usage = _remote_get(row, "/status/datastore-usage")
    if not isinstance(usage, list):
        raise PBSError("PBS returned an invalid datastore list.", code="pbs_invalid_datastores")
    row.update(id=identifier or "pbs-" + secrets.token_hex(6), revision=secrets.token_hex(16))
    with _lock:
        servers = _load_servers()
        if previous is None and len(servers) >= 32:
            raise PBSError("At most 32 PBS connections may be configured.", code="pbs_connection_limit", params={"count": 32})
        servers = [existing for existing in servers if existing["id"] != row["id"]]
        _save_servers([*servers, row])
    return row["id"]


def connect_with_password(data):
    """Sign in once and create a read-only token for this Monitor. The password
    is used for that sign-in only and is never stored."""
    endpoint = _validate_server(data, fields=("name", "url", "fingerprint"))
    username = data.get("username") if isinstance(data, dict) else None
    password = data.get("password") if isinstance(data, dict) else None
    if not isinstance(username, str) or not re.fullmatch(r"[^\s:!@]+@[^\s:!@]+", username.strip()):
        raise PBSError("Enter the PBS user as user@realm, for example root@pam.", code="pbs_username")
    if not isinstance(password, str) or not password or len(password) > 4096:
        raise PBSError("Enter the password of the PBS user.", code="pbs_password")
    ticket = _remote_request(endpoint, "POST", "/access/ticket", {},
                             {"username": username.strip(), "password": password},
                             rejected="PBS rejected the user name or password.", rejected_code="pbs_login_rejected")
    if not isinstance(ticket, dict) or not ticket.get("ticket") or not ticket.get("CSRFPreventionToken"):
        raise PBSError("PBS returned an invalid sign-in response.", code="pbs_invalid_login")
    session = {"Cookie": "PBSAuthCookie=" + quote(ticket["ticket"], safe=""),
               "CSRFPreventionToken": ticket["CSRFPreventionToken"]}
    user = str(ticket.get("username") or username.strip())
    name = "proxmenux-" + secrets.token_hex(4)
    token_path = f"/access/users/{quote(user, safe='')}/token/{name}"
    created = _remote_request(endpoint, "POST", token_path, session, {"comment": "ProxMenux Monitor, read-only"},
                              rejected="This PBS user cannot create API tokens.", rejected_code="pbs_token_create_denied")
    if not isinstance(created, dict) or not created.get("tokenid") or not created.get("value"):
        raise PBSError("PBS returned an invalid API token.", code="pbs_invalid_token")
    try:
        _remote_request(endpoint, "PUT", "/access/acl", session,
                        {"path": "/", "role": "Audit", "auth-id": created["tokenid"], "propagate": "1"},
                        rejected="This PBS user cannot grant the Audit role. Sign in with root@pam or an administrator.", rejected_code="pbs_audit_role_denied")
        return save_server({**endpoint, "token_id": created["tokenid"], "token_secret": created["value"]})
    except PBSError:
        try:
            _remote_request(endpoint, "DELETE", token_path, session)
        except PBSError:
            pass
        raise


def delete_server(identifier):
    with _lock:
        servers = _load_servers()
        remaining = [row for row in servers if row["id"] != identifier]
        if len(remaining) == len(servers):
            raise PBSError("PBS server not found.", code="pbs_not_found")
        _save_servers(remaining)


def _cli(*arguments):
    try:
        result = subprocess.run(["proxmox-backup-manager", *arguments, "--output-format", "json"],
                                check=True, text=True, capture_output=True, timeout=8)
        data = json.loads(result.stdout)
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise ValueError()
        return data
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise PBSError("Could not read PBS " + " ".join(arguments[:2]) + ". Check its service and permissions.", code="pbs_read_failed") from exc


def _local_api(path):
    """The local PBS API, which reports what the job configuration lacks: the
    state of the last run and the next one."""
    try:
        result = subprocess.run(["proxmox-backup-debug", "api", "get", path, "--output-format", "json"],
                                check=True, text=True, capture_output=True, timeout=8)
        data = json.loads(result.stdout)
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise ValueError()
        return data
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise PBSError("Could not read PBS " + path + ". Check its service and permissions.", code="pbs_read_failed") from exc


def _local_datastores():
    stores = _cli("datastore", "list")
    result = []
    for store in stores:
        row = {"name": store.get("name"), "path": store.get("path"),
               "maintenance_mode": store.get("maintenance-mode"), "total": None, "used": None, "avail": None}
        path = store.get("path")
        # A removable datastore directory may survive unmounting. Do not report
        # its underlying root filesystem as the missing datastore's capacity.
        inactive = store.get("backing-device") and not (path and os.path.ismount(path))
        if not path or inactive or store.get("maintenance-mode"):
            row["error"] = "Datastore is offline, in maintenance or has no mounted backing device."
            row["error_code"] = "pbs_datastore_offline"
        else:
            try:
                capacity = shutil.disk_usage(path)
                row.update(total=capacity.total, used=capacity.used, avail=capacity.free)
            except OSError:
                row["error"] = "Datastore filesystem is not available."
                row["error_code"] = "pbs_datastore_unavailable"
        result.append(row)
    return result


def _local_services():
    result = {}
    for service in PBS_SERVICES:
        try:
            check = subprocess.run(["systemctl", "is-active", service], capture_output=True, text=True, timeout=3)
            result[service] = check.stdout.strip() if check.returncode == 0 else "inactive"
        except (OSError, subprocess.SubprocessError):
            result[service] = "unknown"
    return result


def get_status(identifier):
    with _lock:
        cached = _status_cache.get(identifier)
        if cached and cached[0] > time.monotonic():
            return cached[1]
    errors, error_details = {}, {}
    if identifier == "local":
        if not local_available():
            raise PBSError("The local host is not a PBS server.", code="pbs_local_unavailable")
        name, version = get_platform().get("hostname") or socket.gethostname(), _local_version()
        services = _local_services()
        operations = {"datastores": _local_datastores,
                      "tasks": lambda: _cli("task", "list", "--all", "true", "--limit", "20"),
                      "sync": lambda: _local_api("/admin/sync"),
                      "verify": lambda: _local_api("/admin/verify"),
                      "prune": lambda: _local_api("/admin/prune")}
    else:
        with _lock:
            server = next((row for row in _load_servers() if row["id"] == identifier), None)
        if not server:
            raise PBSError("PBS server not found.", code="pbs_not_found")
        metadata = _remote_get(server, "/version")
        name, version = server["name"], metadata.get("version") if isinstance(metadata, dict) else None
        services = {}
        endpoints = {"datastores": "/status/datastore-usage", "tasks": "/nodes/localhost/tasks?limit=20",
                     "sync": "/admin/sync", "verify": "/admin/verify", "prune": "/admin/prune"}
        operations = {key: (lambda endpoint=path: _remote_get(server, endpoint)) for key, path in endpoints.items()}
    result = {"server": identifier, "name": name, "version": version, "services": services,
              "fetched_at": int(time.time()), "errors": errors, "error_details": error_details}
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {key: executor.submit(operation) for key, operation in operations.items()}
        for key, future in futures.items():
            try:
                data = future.result()
                if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
                    raise PBSError("PBS returned an invalid list.", code="pbs_invalid_list")
                result[key] = [{**row, "name": row.get("store", row.get("name"))} for row in data] if key == "datastores" else data
            except PBSError as exc:
                result[key] = None  # Unknown/forbidden is never presented as zero.
                errors[key] = str(exc)
                error_details[key] = exc.problem()
    with _lock:
        if len(_status_cache) >= 33:
            _status_cache.clear()
        _status_cache[identifier] = (time.monotonic() + 15, result)
    return result
