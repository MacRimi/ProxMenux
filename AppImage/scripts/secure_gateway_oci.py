#!/usr/bin/env python3
"""Secure Gateway on a Tailscale OCI container.

Two recipes are managed as gateways: the hidden one the Security page
installs, on the official image with its containerboot ("official"), and
the Tailscale app of the catalog ("catalog"). Both are installed and updated
by OCI manager Apps. This module finds them, reports their state, and logs
their tailscale in with the settings of the Secure Gateway, reusing the
login helpers of the LXC gateway. The settings of a login are kept, bound
to the installation, to bring the node back up with them when it was
stopped or lost them. It never removes or recreates a container.
"""

import ipaddress
import json
import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import oci_manager

logger = logging.getLogger("proxmenux.secure_gateway_oci")

# Template id of each recipe managed as a gateway, and its variant.
TEMPLATE_IDS = {"image-tailscale-gateway": "official", "image-tailscale": "catalog"}
DEFAULT_IMAGE = "tailscale/tailscale:latest"
ACTIVE_STATUSES = ("installed", "updating", "recovering")
# States of a node that holds a login, connected or not.
LOGGED_IN_STATES = ("Running", "NeedsMachineAuth", "Starting", "Stopped")
EXIT_ROUTES = ("0.0.0.0/0", "::/0")
HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9-]{1,63}$")
MAX_ROUTES = 64
MAX_KEY_LENGTH = 512
# Status reads, two seconds apart, for tailscaled to answer after a start.
DAEMON_CHECKS = 10
# Seconds pct reboot waits for the container to stop before it kills it.
REBOOT_TIMEOUT = 30
# Settings of each gateway login, one file per VMID. Never the auth key.
SETTINGS_DIR = "/usr/local/share/proxmenux/secure-gateway-oci"
SETTINGS_FIELDS = ("hostname", "advertise_routes", "exit_node", "accept_routes")
# Seconds "tailscale up" waits for the node to come up without an auth key.
UP_TIMEOUT = 30

_OPERATION_LOCK = threading.Lock()


class GatewayError(ValueError):
    """A request refused before anything was changed."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# =================================================================
# Detection
# =================================================================
def _instance_root() -> str:
    import lxc_apps
    return lxc_apps._OCI_INSTANCE_ROOT


def is_gateway_record(record: Any) -> bool:
    """A single-service installation of a Tailscale recipe managed as a gateway."""
    if not isinstance(record, dict) or record.get("status") not in ACTIVE_STATUSES:
        return False
    if record.get("stack") is not None or record.get("stack_member") is not None:
        return False
    if (record.get("deployment") or {}).get("stack_managed"):
        return False
    template = record.get("template")
    if not isinstance(template, dict) or template.get("id") not in TEMPLATE_IDS:
        return False
    return not (template.get("proxmox") or {}).get("custom_definition")


def variant(record: Dict[str, Any]) -> str:
    """Variant of a gateway record, from its template id: "official" or "catalog"."""
    return TEMPLATE_IDS[record["template"]["id"]]


def _gateway_record(vmid: Any) -> Optional[Dict[str, Any]]:
    """The record of the container when it is a Tailscale gateway of this
    node: the mark in its Notes must match the installation."""
    import lxc_apps
    try:
        record = lxc_apps._read_oci_record(int(vmid))
    except (TypeError, ValueError):
        return None
    return record if is_gateway_record(record) else None


def _found() -> List[Tuple[int, Dict[str, Any]]]:
    """Every Tailscale gateway of this node: the official ones first, then
    by VMID."""
    try:
        names = os.listdir(_instance_root())
    except OSError:
        return []
    found = []
    for vmid in sorted(int(name) for name in names if name.isdigit()):
        record = _gateway_record(vmid)
        if record:
            found.append((vmid, record))
    return sorted(found, key=lambda item: (variant(item[1]) != "official", item[0]))


def _find() -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
    found = _found()
    return found[0] if found else (None, None)


def find_vmid() -> Optional[int]:
    """VMID of the preferred Tailscale gateway of this node, or None: an
    official one before a catalog one, the lowest VMID within each."""
    return _find()[0]


# =================================================================
# State
# =================================================================
def _ct_state(vmid: int) -> str:
    rc, out, _ = oci_manager._run_pve_cmd(["pct", "status", str(vmid)], timeout=30)
    if rc != 0:
        return "unknown"
    text = out.lower()
    if "running" in text:
        return "running"
    if "stopped" in text:
        return "stopped"
    return "unknown"


def _config(vmid: int) -> Dict[str, Any]:
    try:
        text = oci_manager._read_lxc_config(vmid)
    except (OSError, ValueError):
        text = None
    return oci_manager._parse_lxc_config(text) if text else {"hostname": "", "lines": set()}


def _image(record: Dict[str, Any]) -> str:
    image = ((record.get("template") or {}).get("container_contract") or {}).get("image") or {}
    repository = str(image.get("repository") or "")
    if not repository:
        return DEFAULT_IMAGE
    return f"{repository}:{image.get('tag') or 'latest'}"


def _updates_blocked(vmid: int) -> bool:
    try:
        import oci_instance_info
        return bool(oci_instance_info.info(vmid).get("updates_blocked"))
    except Exception as e:
        logger.warning(f"Could not read the update protection of CT {vmid}: {e}")
        return False


def _tailscale_prefs(vmid: int) -> Dict[str, Any]:
    """``tailscale debug prefs`` of the container, or an empty dict."""
    _, out, _ = oci_manager._run_pve_cmd(["pct", "exec", str(vmid), "--", "tailscale", "debug", "prefs"],
                                         timeout=30)
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _strings(value: Any) -> List[str]:
    return [str(item) for item in value if item] if isinstance(value, list) else []


def logged_in(status: Dict[str, Any]) -> bool:
    """Whether the node holds a login, connected or not."""
    return (str(status.get("BackendState") or "") in LOGGED_IN_STATES
            and not oci_manager._tailscale_logged_out(status))


def project_tailscale(status: Dict[str, Any], prefs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The fields of the node the page shows. Login links, user accounts,
    peers and keys are never passed on."""
    if not status and not prefs:
        return None
    node = status.get("Self") if isinstance(status.get("Self"), dict) else {}
    advertised = _strings(prefs.get("AdvertiseRoutes"))
    # AllowedIPs holds every approved route, PrimaryRoutes only those this
    # node is the active router for.
    allowed = set(_strings(node.get("AllowedIPs"))) | set(_strings(node.get("PrimaryRoutes")))
    version = str(status.get("Version") or "").split("-", 1)[0]
    backend_state = str(status.get("BackendState") or "")
    return {
        "backend_state": backend_state,
        "logged_in": logged_in(status),
        "needs_approval": backend_state == oci_manager.TAILSCALE_NEEDS_APPROVAL,
        "online": node.get("Online") is True,
        "version": version or None,
        "node_name": str(node.get("HostName") or prefs.get("Hostname") or "") or None,
        "dns_name": str(node.get("DNSName") or "").rstrip(".") or None,
        "ips": _strings(node.get("TailscaleIPs")),
        "advertised_routes": [route for route in advertised if route not in EXIT_ROUTES],
        "approved_routes": [route for route in advertised if route not in EXIT_ROUTES and route in allowed],
        "exit_node": {
            "advertised": any(route in EXIT_ROUTES for route in advertised),
            "approved": node.get("ExitNodeOption") is True or any(route in allowed for route in EXIT_ROUTES),
        },
        "accept_routes": prefs.get("RouteAll") is True,
        "key_expiry": str(node.get("KeyExpiry") or "") or None,
    }


def _registered_app(sidecar: Any, template_id: str) -> Optional[Dict[str, Any]]:
    if not isinstance(sidecar, dict):
        return None
    for app in sidecar.get("apps") or []:
        if (isinstance(app, dict) and app.get("installed_via") == "oci_image"
                and app.get("helper_slug") == template_id and app.get("id")):
            return app
    return None


def _update(vmid: int, template_id: str, force: bool) -> Optional[Dict[str, Any]]:
    """The image update state the App tab of the container shows, or None
    when the user removed its registration."""
    import lxc_apps
    app = _registered_app(lxc_apps.load_sidecar(vmid), template_id)
    if not app:
        try:
            lxc_apps.ensure_oci_registration(vmid)
        except Exception as e:
            logger.warning(f"Could not register the app of CT {vmid}: {e}")
        app = _registered_app(lxc_apps.load_sidecar(vmid), template_id)
    if not app:
        return None
    if force:
        try:
            lxc_apps.check_app(vmid, app["id"], force=True)
        except Exception as e:
            logger.warning(f"Could not check the image of CT {vmid}: {e}")
        app = _registered_app(lxc_apps.load_sidecar(vmid), template_id) or app
    state = app.get("state") if isinstance(app.get("state"), dict) else {}
    return {
        "app_id": app["id"],
        "available": state.get("update_available"),
        "installed_version": state.get("installed_version"),
        "latest_version": state.get("latest_version"),
        "checked_at": state.get("checked_at"),
        "error": state.get("error"),
    }


def node_stopped(status: Dict[str, Any], prefs: Dict[str, Any]) -> bool:
    """The node holds its login but was taken down ("tailscale down", or a
    logout that never finished): it waits for "tailscale up"."""
    return (str(status.get("BackendState") or "") == "Stopped" and prefs.get("WantRunning") is not True
            and logged_in(status))


def _state(vmid: int, record: Dict[str, Any], force: bool) -> Dict[str, Any]:
    config = _config(vmid)
    state = _ct_state(vmid)
    stored = stored_settings(vmid, record)
    tailscale = None
    stopped = False
    drift = None
    if state == "running":
        status, prefs = oci_manager._tailscale_status(vmid), _tailscale_prefs(vmid)
        tailscale = project_tailscale(status, prefs)
        stopped = node_stopped(status, prefs)
        # Bringing a stopped node up applies the stored settings anyway.
        if not stopped and logged_in(status):
            drift = settings_drift(stored, prefs)
    try:
        update = _update(vmid, record["template"]["id"], force)
    except Exception as e:
        logger.warning(f"Could not read the update state of CT {vmid}: {e}")
        update = None
    return {
        "kind": "oci",
        "variant": variant(record),
        "vmid": vmid,
        "hostname": config["hostname"] or str((record.get("deployment") or {}).get("hostname") or ""),
        "image": _image(record),
        "state": state,
        "onboot": "onboot: 1" in config["lines"],
        "updates_blocked": _updates_blocked(vmid),
        "tailscale": tailscale,
        "stopped": stopped,
        "settings_drift": drift,
        # What the last successful connect used, to pre-fill the next one.
        "saved_settings": stored,
        "update": update,
    }


def gateways(force: bool = False) -> List[Dict[str, Any]]:
    """State of every Tailscale gateway of this node, the preferred one
    first. ``force`` checks their images against the registry again."""
    _prune_settings()
    return [_state(vmid, record, force) for vmid, record in _found()]


def gateway(force: bool = False) -> Optional[Dict[str, Any]]:
    """State of the preferred Tailscale gateway of this node, or None."""
    _prune_settings()
    vmid, record = _find()
    return _state(vmid, record, force) if vmid is not None and record is not None else None


# =================================================================
# Stored settings
# =================================================================
def _settings_path(vmid: int) -> str:
    return os.path.join(SETTINGS_DIR, f"{int(vmid)}.json")


def _remove_settings(vmid: int) -> None:
    try:
        os.unlink(_settings_path(vmid))
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning(f"Could not remove the stored gateway settings of CT {vmid}: {e}")


def _read_settings(vmid: int) -> Optional[Dict[str, Any]]:
    """The settings file of a VMID once valid, or None."""
    try:
        with open(_settings_path(vmid), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("installation_id"), str):
        return None
    hostname = data.get("hostname")
    if not isinstance(hostname, str) or (hostname and not HOSTNAME_RE.match(hostname)):
        return None
    try:
        routes = _valid_routes(data.get("advertise_routes"))
    except GatewayError:
        return None
    if not all(isinstance(data.get(name), bool) for name in ("exit_node", "accept_routes")):
        return None
    return {"installation_id": data["installation_id"], "hostname": hostname, "advertise_routes": routes,
            "exit_node": data["exit_node"], "accept_routes": data["accept_routes"]}


def save_settings(vmid: int, record: Dict[str, Any], settings: Dict[str, Any]) -> bool:
    """Keep the settings of a login for the installation of the container.
    Only the setting fields are written, never the auth key."""
    installation = record.get("installation_id")
    if not isinstance(installation, str) or not installation:
        return False
    data = {"installation_id": installation, **{name: settings[name] for name in SETTINGS_FIELDS}}
    path = _settings_path(vmid)
    tmp = f"{path}.tmp.{os.getpid()}"
    try:
        os.makedirs(SETTINGS_DIR, mode=0o700, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        return True
    except OSError as e:
        logger.warning(f"Could not store the gateway settings of CT {vmid}: {e}")
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def stored_settings(vmid: int, record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The settings stored for this installation of the container, or None.
    Settings of another installation on the same VMID are removed."""
    stored = _read_settings(vmid)
    if stored is None:
        return None
    if stored["installation_id"] != record.get("installation_id"):
        _remove_settings(vmid)
        return None
    return {name: stored[name] for name in SETTINGS_FIELDS}


def _prune_settings() -> None:
    """Remove the settings of gateways that are gone: no installation record
    under the VMID, a record of another installation or of another recipe."""
    try:
        names = os.listdir(SETTINGS_DIR)
    except OSError:
        return
    for name in names:
        stem = name[:-len(".json")] if name.endswith(".json") else ""
        if not stem.isdigit():
            continue
        vmid = int(stem)
        try:
            with open(os.path.join(_instance_root(), str(vmid), "oci-compose.json"), encoding="utf-8") as handle:
                record = json.load(handle)
        except FileNotFoundError:
            record = None
        except (OSError, ValueError):
            continue
        stored = _read_settings(vmid)
        template = (record or {}).get("template") if isinstance(record, dict) else None
        if (stored is None or not isinstance(record, dict)
                or record.get("installation_id") != stored["installation_id"]
                or not isinstance(template, dict) or template.get("id") not in TEMPLATE_IDS):
            _remove_settings(vmid)


def _live_routes(prefs: Dict[str, Any]) -> Tuple[List[str], bool]:
    """(advertised networks without the exit routes, advertises an exit node)."""
    routes: List[str] = []
    exit_node = False
    for item in _strings(prefs.get("AdvertiseRoutes")):
        try:
            network = str(ipaddress.ip_network(item.strip(), strict=False))
        except ValueError:
            continue
        if network in EXIT_ROUTES:
            exit_node = True
        elif network not in routes:
            routes.append(network)
    return routes, exit_node


def live_settings(prefs: Dict[str, Any]) -> Dict[str, Any]:
    """The gateway settings the node has now, from its prefs."""
    routes, exit_node = _live_routes(prefs)
    return {"hostname": str(prefs.get("Hostname") or ""), "advertise_routes": routes,
            "exit_node": exit_node, "accept_routes": prefs.get("RouteAll") is True}


def settings_drift(stored: Optional[Dict[str, Any]], prefs: Dict[str, Any]) -> Optional[Dict[str, List[str]]]:
    """Which stored settings the node no longer has, or None when it has
    them all or there is nothing to compare."""
    if not stored or not prefs:
        return None
    live = live_settings(prefs)
    fields = []
    if live["hostname"] != stored["hostname"]:
        fields.append("hostname")
    if set(live["advertise_routes"]) != set(stored["advertise_routes"]):
        fields.append("routes")
    if live["exit_node"] != stored["exit_node"]:
        fields.append("exit_node")
    if live["accept_routes"] != stored["accept_routes"]:
        fields.append("accept_routes")
    return {"fields": fields} if fields else None


# =================================================================
# Login
# =================================================================
def _valid_key(auth_key: Any) -> str:
    if (not isinstance(auth_key, str) or not auth_key.startswith("tskey-")
            or len(auth_key) > MAX_KEY_LENGTH or any(c.isspace() for c in auth_key)):
        raise GatewayError("invalid_input", "Invalid auth key format. It should start with 'tskey-'.")
    if oci_manager.is_tailscale_api_token(auth_key):
        raise GatewayError("invalid_input", oci_manager.TAILSCALE_API_TOKEN_REFUSAL)
    return auth_key


def _valid_flag(config: Dict[str, Any], name: str) -> bool:
    value = config.get(name, False)
    if not isinstance(value, bool):
        raise GatewayError("invalid_input", f"'{name}' must be true or false.")
    return value


def _valid_routes(value: Any) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ROUTES:
        raise GatewayError("invalid_input", "'advertise_routes' must be a list of networks.")
    routes: List[str] = []
    for item in value:
        try:
            network = ipaddress.ip_network(str(item).strip(), strict=False) if isinstance(item, str) else None
        except ValueError:
            network = None
        if network is None:
            raise GatewayError("invalid_input", f"'{str(item)[:64]}' is not a valid network.")
        if network.prefixlen == 0:
            raise GatewayError("invalid_input", "Use the exit node option to route all traffic.")
        if str(network) not in routes:
            routes.append(str(network))
    return routes


def validate_config(config: Any) -> Dict[str, Any]:
    """The login settings of a request, normalised, or GatewayError."""
    if not isinstance(config, dict):
        raise GatewayError("invalid_input", "The request body must be a JSON object.")
    hostname = config.get("hostname") or ""
    if not isinstance(hostname, str) or (hostname and not HOSTNAME_RE.match(hostname)):
        raise GatewayError("invalid_input", "The hostname may only contain letters, numbers and hyphens.")
    return {
        "auth_key": _valid_key(config.get("auth_key")),
        "hostname": hostname,
        "advertise_routes": _valid_routes(config.get("advertise_routes")),
        "exit_node": _valid_flag(config, "exit_node"),
        "accept_routes": _valid_flag(config, "accept_routes"),
    }


def _ready_gateway(vmid: Any) -> Tuple[int, Dict[str, Any]]:
    """VMID and record of a Tailscale gateway once it can be logged in, or
    GatewayError."""
    record = _gateway_record(vmid)
    if not record:
        raise GatewayError("not_a_gateway", f"Container {vmid} is not a Tailscale gateway of this node.")
    vmid = int(vmid)
    if record.get("status") != "installed":
        raise GatewayError("busy", "The container is being updated or recovered. Try again when it finishes.")
    try:
        import oci_instance_info
        busy = oci_instance_info.operation_in_progress(vmid)
    except Exception:
        busy = False
    if busy:
        raise GatewayError("busy", "An OCI operation is in progress on the container. Try again when it finishes.")
    if _ct_state(vmid) != "running":
        raise GatewayError("not_running", "The container must be running.")
    return vmid, record


def _await_daemon(vmid: int) -> Dict[str, Any]:
    """Status of tailscaled once it has loaded its state, or an empty dict.
    NoState comes before the saved login is read."""
    for attempt in range(DAEMON_CHECKS):
        status = oci_manager._tailscale_status(vmid)
        if str(status.get("BackendState") or "") not in ("", "NoState"):
            return status
        if attempt < DAEMON_CHECKS - 1:
            time.sleep(2)
    return {}


def _restart_tailscaled(vmid: int) -> None:
    """Restart tailscaled by restarting the container. The image has no
    service manager: tailscaled is a child of the entrypoint, which starts
    it again with its saved state. containerboot ends, and its container
    stops, when the node leaves Running: a stopped container is started."""
    if _ct_state(vmid) == "stopped":
        command = ["pct", "start", str(vmid)]
    else:
        command = ["pct", "reboot", str(vmid), "--timeout", str(REBOOT_TIMEOUT)]
    rc, _, err = oci_manager._run_pve_cmd(command, timeout=REBOOT_TIMEOUT + 90)
    if rc != 0:
        logger.warning(f"Could not restart CT {vmid}: {err.strip()[:200]}")
        return
    _await_daemon(vmid)


def _enable_onboot(vmid: int) -> bool:
    """Start the gateway with the host. Returns whether it starts with it."""
    if "onboot: 1" in _config(vmid)["lines"]:
        return True
    rc, _, err = oci_manager._run_pve_cmd(["pct", "set", str(vmid), "--onboot", "1"], timeout=30)
    if rc != 0:
        logger.warning(f"Could not set CT {vmid} to start with the host: {err[:200]}")
    return rc == 0


def _exclusive():
    if not _OPERATION_LOCK.acquire(blocking=False):
        raise GatewayError("busy", "Another Tailscale login is in progress. Try again when it finishes.")


def connect(vmid: Any, config: Any) -> Dict[str, Any]:
    """Log a Tailscale gateway in with the settings of the Secure Gateway
    and set it to start with the host. A node that already holds a login
    is refused: a new login would reset settings made in the container.
    Nothing is removed when the login fails."""
    settings = validate_config(config)
    _exclusive()
    try:
        vmid, record = _ready_gateway(vmid)
        status = _await_daemon(vmid)
        if not status:
            raise GatewayError("tailscale_not_answering", "Tailscale is not answering in the container.")
        if logged_in(status):
            if variant(record) == "official":
                raise GatewayError("already_logged_in",
                                   "Tailscale is already logged in. To log it in with another account, remove "
                                   "the device in the Tailscale admin console, then use Connect.")
            raise GatewayError("already_logged_in",
                               "Tailscale is already logged in. Use the auth key option to log in again.")
        logger.info(f"Logging the Tailscale gateway of CT {vmid} in")
        failure, pending, registered = oci_manager._tailscale_up(vmid, settings, settings["auth_key"],
                                                                 _restart_tailscaled)
        if failure and not registered:
            return {"success": False, "code": "tailscale_login_failed", "vmid": vmid,
                    "message": f"Tailscale could not log in: {failure}"}
        # The node took these settings with the key.
        save_settings(vmid, record, settings)
        onboot = _enable_onboot(vmid)
        if failure:
            return {"success": False, "code": "tailscale_not_connected", "vmid": vmid, "onboot": onboot,
                    "message": ("The auth key was accepted, but the gateway did not connect to the "
                                f"Tailscale control server{oci_manager._disconnection_detail(failure)}.")}
        return {
            "success": True, "vmid": vmid, "needs_approval": pending, "onboot": onboot,
            "message": ("Tailscale logged in. Approve the device in the Tailscale admin console to connect it."
                        if pending else "Tailscale logged in."),
        }
    finally:
        _OPERATION_LOCK.release()


def update_auth_key(vmid: Any, auth_key: Any) -> Dict[str, Any]:
    """Log a catalog Tailscale gateway in again with a new key, keeping
    every setting it has, as the LXC gateway does. The first login goes
    through connect(). The official image logs in once: a forced login
    would end containerboot and stop its container midway, so it is
    refused while the node holds a login."""
    auth_key = _valid_key(auth_key)
    _exclusive()
    try:
        vmid, record = _ready_gateway(vmid)
        status = _await_daemon(vmid)
        if not status:
            raise GatewayError("tailscale_not_answering", "Tailscale is not answering in the container.")
        if not logged_in(status):
            raise GatewayError("not_logged_in", "Tailscale is not logged in on this container. "
                                                "Use Connect to set it up as the gateway.")
        if variant(record) == "official":
            raise GatewayError("login_once", "This gateway logs in once. To log it in again, remove the "
                                             "device in the Tailscale admin console, then use Connect.")
        logger.info(f"Updating the auth key of the Tailscale gateway of CT {vmid}")
        return oci_manager._reauth_node(vmid, auth_key, {"success": False, "message": "", "vmid": vmid},
                                        _restart_tailscaled)
    finally:
        _OPERATION_LOCK.release()


# =================================================================
# Settings
# =================================================================
def _settings_args(settings: Dict[str, Any]) -> List[str]:
    """Every gateway setting as a flag, so none is left as it was."""
    return [f"--hostname={settings['hostname']}",
            f"--advertise-routes={','.join(settings['advertise_routes'])}",
            f"--advertise-exit-node={'true' if settings['exit_node'] else 'false'}",
            f"--accept-routes={'true' if settings['accept_routes'] else 'false'}"]


def _command_detail(out: str, err: str) -> str:
    """The first line tailscale printed, unless it holds a link."""
    for line in f"{err}\n{out}".splitlines():
        line = line.strip()
        if line:
            return "" if "://" in line else f": {line[:200]}"
    return ""


NOT_LOGGED_IN = "Tailscale is not logged in on this container. Use Connect to log it in."


def apply_settings(vmid: Any) -> Dict[str, Any]:
    """Give a gateway that holds its login the stored settings, or its
    current ones when none are stored. A running node gets them with
    "tailscale set", which leaves it running; a stopped one is brought up
    with them, without an auth key, which works while its node key is
    valid. A node that needs a login is sent to Connect."""
    _exclusive()
    try:
        vmid, record = _ready_gateway(vmid)
        status = _await_daemon(vmid)
        if not status:
            raise GatewayError("tailscale_not_answering", "Tailscale is not answering in the container.")
        if not logged_in(status):
            raise GatewayError("not_logged_in", NOT_LOGGED_IN)
        prefs = _tailscale_prefs(vmid)
        desired = stored_settings(vmid, record) or (live_settings(prefs) if prefs else None)
        if not desired:
            raise GatewayError("no_settings", "No gateway settings are stored for this container, and its "
                                              "current settings could not be read.")
        stopped = node_stopped(status, prefs)
        if stopped:
            logger.info(f"Bringing the Tailscale gateway of CT {vmid} up")
            command = ["tailscale", "up", "--reset", f"--timeout={UP_TIMEOUT}s", *_settings_args(desired)]
        else:
            logger.info(f"Applying the settings of the Tailscale gateway of CT {vmid}")
            command = ["tailscale", "set", *_settings_args(desired)]
        rc, out, err = oci_manager._run_pve_cmd(["pct", "exec", str(vmid), "--", *command],
                                                timeout=UP_TIMEOUT + 30)
        status = oci_manager._tailscale_status(vmid)
        if stopped and str(status.get("BackendState") or "") == "Running":
            status = oci_manager._tailscale_await_connection(vmid)
        backend_state = str(status.get("BackendState") or "")
        if status and not logged_in(status):
            return {"success": False, "code": "not_logged_in", "vmid": vmid, "message": NOT_LOGGED_IN,
                    "state": _state(vmid, record, False)}
        left = settings_drift(desired, _tailscale_prefs(vmid))
        if rc != 0 or not status or (stopped and backend_state == "Stopped") or left:
            if rc != 0:
                detail = _command_detail(out, err)
            elif left:
                detail = f": {', '.join(left['fields'])} not applied"
            else:
                detail = f" (state: {backend_state or 'unknown'})"
            return {"success": False, "code": "apply_failed", "vmid": vmid,
                    "message": f"Tailscale could not apply the gateway settings{detail}.",
                    "state": _state(vmid, record, False)}
        return {"success": True, "vmid": vmid,
                "message": ("Tailscale is up with the gateway settings." if stopped
                            else "The gateway settings were applied."),
                "state": _state(vmid, record, False)}
    finally:
        _OPERATION_LOCK.release()
