"""Monitor adapter for the installed engine that creates virtual machines
from official cloud images (scripts/vm/cloud_vm.py)."""

from datetime import datetime, timezone
from functools import wraps
from hashlib import sha256
import json
import re
import subprocess
from uuid import uuid4

from flask import Blueprint, g, jsonify, request
from itsdangerous import BadData, URLSafeTimedSerializer

from auth_manager import _get_jwt_secret
from jwt_middleware import require_admin_scope
from pbs_manager import is_pbs_host


cloud_vm_bp = Blueprint("cloud_vm", __name__, url_prefix="/api/cloud-vm/v1")
ENGINE = "/usr/local/share/proxmenux/scripts/vm/cloud_vm.py"
PLAN_AGE = 300
ENGINE_TIMEOUT = 120
RECEIPT_AGE = 7 * 24 * 3600
SPEC_FIELDS = {
    "node", "vmid", "image", "mode", "name", "cores", "memory_mib", "disk_gib", "cpu", "storage",
    "bridge", "vlan", "network", "user", "access", "ssh_keys", "agent", "start", "onboot", "add_content",
}
CLONE_FIELDS = {
    "node", "vmid", "template", "name", "cores", "memory_mib", "disk_gib", "storage", "bridge", "vlan", "network",
    "user", "access", "ssh_keys", "start", "onboot",
}
PHASES = ("queued", "download", "create", "clone", "configure", "resize", "template", "start")
# Phases that run as a native Proxmox task, with a task log.
LOGGED = ("download", "create", "clone", "template", "start")
REJECTED = {
    "bridge_unavailable", "cpu_too_old_for_image", "image_unavailable", "import_storage_unavailable",
    "invalid_field", "node_not_local", "plan_changed", "request_conflict", "storage_unavailable",
    "target_operation_pending", "vlan_unsupported", "vmid_in_use", "warnings_unaccepted",
    "template_unavailable", "disk_too_small", "password_too_weak", "vm_running", "vm_not_prepared",
}


class EngineError(Exception):
    def __init__(self, code, field=None):
        super().__init__(code)
        self.field = field if isinstance(field, str) else None


def _error(code, status, field=None):
    return jsonify(error=code, field=field), status


def _admin(view):
    @wraps(view)
    def protected(*args, **kwargs):
        identity = getattr(g, "identity", None)
        if not identity or "admin" not in identity["permissions"]:
            return _error("admin_required", 403)
        if is_pbs_host():
            return _error("pve_required", 404)
        return view(identity["username"], *args, **kwargs)
    return protected


def _ticket(kind):
    return URLSafeTimedSerializer(_get_jwt_secret(), salt="proxmenux-cloud-vm-" + kind,
                                  signer_kwargs={"digest_method": sha256})


def _decode(kind, token, actor, max_age, *, timestamp=False):
    if not isinstance(token, str) or not token or len(token) > 131072:
        raise BadData("Invalid ticket")
    payload, issued = _ticket(kind).loads(token, max_age=max_age, return_timestamp=True)
    if payload["actor"] != actor:
        raise BadData("Invalid ticket owner")
    return (payload, issued) if timestamp else payload


def _engine(action, **body):
    try:
        output = subprocess.run(
            ["/usr/bin/python3", "-I", "-B", ENGINE],
            input=json.dumps({"schema_version": 1, "action": action, **body}).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=ENGINE_TIMEOUT,
        )
        response = json.loads(output.stdout)
        if type(response) is not dict:
            raise ValueError("Invalid engine envelope")
        if response.get("ok") is False and isinstance(response.get("error"), str):
            raise EngineError(response["error"], response.get("field"))
        if output.returncode or response.get("ok") is not True or type(response.get("data")) is not dict:
            raise ValueError("Invalid engine response")
        return response["data"]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise EngineError("engine_unavailable") from None


def _engine_failure(error):
    code = str(error)
    return _error(code, 422, error.field) if code in REJECTED else _error("engine_unavailable", 503)


@cloud_vm_bp.after_request
def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@cloud_vm_bp.get("/context")
@require_admin_scope
@_admin
def context(_actor):
    try:
        data = _engine("context")
        return jsonify(
            node=data["node"], architecture=data["architecture"], next_vmid=data["next_vmid"],
            defaults=data["defaults"], images=data["images"],
            storages=[{"id": s["id"], "type": s["type"], "avail": s["avail"]} for s in data["storages"]],
            import_storage=data["import_storage"], snippet_storage=data["snippet_storage"],
            can_add_content=data["can_add_content"], bridges=data["bridges"],
            # An engine older than the Monitor lists no templates.
            templates=[{key: item[key] for key in ("vmid", "name", "os", "user", "disk_gib", "cores", "memory_mib",
                                                    "bridge", "vlan", "storage")} for item in data.get("templates", [])],
            prepared=[{key: item[key] for key in ("vmid", "name", "status")} for item in data.get("prepared", [])],
        )
    except EngineError as error:
        return _engine_failure(error)
    except (KeyError, TypeError, AttributeError):
        return _error("engine_unavailable", 503)


@cloud_vm_bp.post("/plan")
@require_admin_scope
@_admin
def plan(actor):
    body = request.get_json(silent=True)
    spec = body.get("spec") if type(body) is dict and set(body) == {"spec"} else None
    if type(spec) is not dict or set(spec) != SPEC_FIELDS:
        return _error("invalid_field", 422)
    try:
        checked = _engine("plan", spec=spec)
        canonical = checked["plan"]
        normalized = canonical["spec"]
        operation = {"actor": actor, "node": normalized["node"], "vmid": normalized["vmid"], "id": uuid4().hex,
                     "action": "create"}
        summary = {**{key: value for key, value in normalized.items() if key != "ssh_keys"},
                   "ssh_keys": len(normalized["ssh_keys"]), "image_name": canonical["image"]["name"],
                   "image_file": canonical["image"]["file"], "import_storage": canonical["import_storage"],
                   "agent_installed": normalized["agent"] and canonical["snippet_storage"] is not None,
                   "added_content": canonical["add_content"]}
        return jsonify(
            summary=summary, warnings=canonical["warnings"],
            check=_ticket("plan").dumps({**operation, "plan": canonical, "hash": checked["plan_hash"]}),
            receipt=_ticket("operation").dumps(operation),
        )
    except EngineError as error:
        return _engine_failure(error)
    except (KeyError, TypeError, AttributeError):
        return _error("engine_unavailable", 503)


def _operation_status(result, operation):
    state, phase = result.get("status"), result.get("phase")
    steps = result.get("steps")
    if (result.get("request_id") != operation["id"] or result.get("node") != operation["node"]
            or result.get("vmid") != operation["vmid"]
            or state not in ("running", "unknown", "succeeded", "failed", "partial") or phase not in PHASES
            or type(steps) is not list or not steps or any(step not in PHASES[1:] for step in steps)):
        return _error("engine_unavailable", 503)
    progress = result.get("progress")
    if type(progress) is not int or not 0 <= progress <= 100 or phase != "download":
        progress = None
    warned = result.get("task_warnings", [])
    if type(warned) is not list or any(step not in PHASES for step in warned):
        warned = []
    return jsonify(vmid=operation["vmid"], status=state, phase=phase, steps=steps, progress=progress,
                   reason=result.get("reason"), created=result.get("created") is True,
                   mode=result.get("mode"), name=result.get("name"), warned=sorted(set(warned)))


@cloud_vm_bp.post("/create")
@require_admin_scope
@_admin
def create(actor):
    body = request.get_json(silent=True)
    if (type(body) is not dict or set(body) - {"check", "confirmed", "accepted_warnings", "password"}
            or body.get("confirmed") is not True):
        return _error("confirmation_required", 422)
    try:
        operation = _decode("plan", body.get("check"), actor, PLAN_AGE)
    except BadData:
        return _error("plan_changed", 409)
    if operation.get("action", "create") != "create":
        return _error("plan_changed", 409)
    canonical = operation["plan"]
    if body.get("accepted_warnings") != canonical["warnings"]:
        return _error("warnings_unaccepted", 422)
    arguments = {}
    if canonical["spec"]["access"] in ("password", "both"):
        password = body.get("password")
        if not isinstance(password, str):
            return _error("invalid_field", 422, "secret.password")
        arguments["secret"] = {"password": password}
    elif "password" in body:
        return _error("invalid_field", 422, "secret.password")
    try:
        result = _engine("create", request_id=operation["id"], plan=canonical, plan_hash=operation["hash"],
                         confirmed=True, accepted_warnings=canonical["warnings"], detach=True, **arguments)
        return _operation_status(result, operation)
    except EngineError as error:
        return _engine_failure(error)
    except (KeyError, TypeError, AttributeError):
        return _error("engine_unavailable", 503)


@cloud_vm_bp.get("/status")
@require_admin_scope
@_admin
def status(actor):
    try:
        operation, issued = _decode("operation", request.headers.get("X-ProxMenux-Cloud-VM-Receipt"),
                                    actor, RECEIPT_AGE, timestamp=True)
    except BadData:
        return _error("receipt_invalid", 403)
    try:
        return _operation_status(_engine("status", request_id=operation["id"]), operation)
    except EngineError as error:
        if str(error) == "request_not_found":
            age = datetime.now(timezone.utc) - issued
            state = "awaiting" if age.total_seconds() <= PLAN_AGE + ENGINE_TIMEOUT else "not_submitted"
            steps = {"clone": ["clone", "configure"], "convert": ["configure", "template"]}.get(
                operation.get("action"), ["download", "create"])
            return jsonify(vmid=operation["vmid"], status=state, phase="queued", steps=steps,
                           progress=None, reason=None, created=False, mode=None, name=None, warned=[])
        return _engine_failure(error)
    except (KeyError, TypeError, AttributeError):
        return _error("engine_unavailable", 503)


@cloud_vm_bp.get("/log")
@require_admin_scope
@_admin
def log(actor):
    try:
        operation = _decode("operation", request.headers.get("X-ProxMenux-Cloud-VM-Receipt"), actor, RECEIPT_AGE)
    except BadData:
        return _error("receipt_invalid", 403)
    phase, offset = request.args.get("phase"), request.args.get("offset", "0")
    if phase not in LOGGED or re.fullmatch(r"[0-9]{1,7}", offset or "") is None:
        return _error("invalid_field", 422)
    try:
        result = _engine("task_log", request_id=operation["id"], phase=phase, offset=int(offset))
        lines, following = result["lines"], result["next_offset"]
        if (type(lines) is not list or any(type(line) is not str for line in lines)
                or not (following is None or type(following) is int)):
            return _error("engine_unavailable", 503)
        return jsonify(lines=lines, next_offset=following)
    except EngineError as error:
        if str(error) in ("task_log_unavailable", "request_not_found"):
            return _error("task_log_unavailable", 404)
        return _engine_failure(error)
    except (KeyError, TypeError):
        return _error("engine_unavailable", 503)


# ==========================================================
# Templates: clones, and prepared Windows machines made templates
# ==========================================================
def _ticketed_plan(actor, action, spec, summary_of):
    checked = _engine(action + "_plan", spec=spec)
    canonical = checked["plan"]
    normalized = canonical["spec"]
    operation = {"actor": actor, "node": normalized["node"], "vmid": normalized["vmid"], "id": uuid4().hex,
                 "action": action}
    return jsonify(
        summary=summary_of(canonical), warnings=canonical["warnings"],
        check=_ticket("plan").dumps({**operation, "plan": canonical, "hash": checked["plan_hash"]}),
        receipt=_ticket("operation").dumps(operation),
    )


def _clone_summary(canonical):
    spec, template = canonical["spec"], canonical["template"]
    return {**{key: value for key, value in spec.items() if key != "ssh_keys"}, "ssh_keys": len(spec["ssh_keys"]),
            "template_name": template["name"], "template_os": template["os"], "template_disk_gib": template["disk_gib"]}


def _convert_summary(canonical):
    return {"node": canonical["spec"]["node"], "vmid": canonical["spec"]["vmid"], "name": canonical["name"],
            "user": canonical["user"], "disk": canonical["disk"], "storage": canonical["storage"],
            "remove": canonical["remove"]}


@cloud_vm_bp.post("/template/plan")
@require_admin_scope
@_admin
def template_plan(actor):
    body = request.get_json(silent=True)
    spec = body.get("spec") if type(body) is dict and set(body) == {"spec"} else None
    if type(spec) is not dict or set(spec) != CLONE_FIELDS:
        return _error("invalid_field", 422)
    try:
        return _ticketed_plan(actor, "clone", spec, _clone_summary)
    except EngineError as error:
        return _engine_failure(error)
    except (KeyError, TypeError, AttributeError):
        return _error("engine_unavailable", 503)


@cloud_vm_bp.post("/convert/plan")
@require_admin_scope
@_admin
def convert_plan(actor):
    body = request.get_json(silent=True)
    spec = body.get("spec") if type(body) is dict and set(body) == {"spec"} else None
    if type(spec) is not dict or set(spec) != {"node", "vmid"}:
        return _error("invalid_field", 422)
    try:
        return _ticketed_plan(actor, "convert", spec, _convert_summary)
    except EngineError as error:
        return _engine_failure(error)
    except (KeyError, TypeError, AttributeError):
        return _error("engine_unavailable", 503)


def _run_ticketed(actor, action, body):
    if (type(body) is not dict or set(body) - {"check", "confirmed", "accepted_warnings", "password"}
            or body.get("confirmed") is not True):
        return _error("confirmation_required", 422)
    try:
        operation = _decode("plan", body.get("check"), actor, PLAN_AGE)
    except BadData:
        return _error("plan_changed", 409)
    if operation.get("action") != action:
        return _error("plan_changed", 409)
    canonical = operation["plan"]
    if body.get("accepted_warnings") != canonical["warnings"]:
        return _error("warnings_unaccepted", 422)
    arguments = {}
    if action == "clone" and canonical["spec"]["access"] in ("password", "both"):
        password = body.get("password")
        if not isinstance(password, str):
            return _error("invalid_field", 422, "secret.password")
        arguments["secret"] = {"password": password}
    elif "password" in body:
        return _error("invalid_field", 422, "secret.password")
    try:
        result = _engine(action, request_id=operation["id"], plan=canonical, plan_hash=operation["hash"],
                         confirmed=True, accepted_warnings=canonical["warnings"], detach=True, **arguments)
        return _operation_status(result, operation)
    except EngineError as error:
        return _engine_failure(error)
    except (KeyError, TypeError, AttributeError):
        return _error("engine_unavailable", 503)


@cloud_vm_bp.post("/template/create")
@require_admin_scope
@_admin
def template_create(actor):
    return _run_ticketed(actor, "clone", request.get_json(silent=True))


@cloud_vm_bp.post("/convert/run")
@require_admin_scope
@_admin
def convert_run(actor):
    return _run_ticketed(actor, "convert", request.get_json(silent=True))
