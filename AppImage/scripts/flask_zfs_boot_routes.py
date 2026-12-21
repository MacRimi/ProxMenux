"""Monitor adapter for the installed engine that keeps the ZFS root pool of the
host bootable from every disk (scripts/storage/zfs_boot_disk.py): replace a
disk, add a mirror, grow the pool. The engine checks every plan against the
pool as it is when it runs, so a plan changed in the browser is refused."""

from functools import wraps
import json
import re
import subprocess

from flask import Blueprint, g, jsonify, request

from jwt_middleware import require_admin_scope


zfs_boot_bp = Blueprint("zfs_boot", __name__, url_prefix="/api/zfs-boot/v1")
ENGINE = "/usr/local/share/proxmenux/scripts/storage/zfs_boot_disk.py"
ENGINE_TIMEOUT = 120
OPERATIONS = ("replace", "attach", "grow")
# Answers that describe the pool or the request, shown to the user as they are.
REJECTED = {
    "boot_mode_unknown", "confirmation_required", "disk_too_small", "disk_unavailable", "invalid_field",
    "no_healthy_disk", "operation_not_found", "operation_running", "operation_unavailable", "plan_changed",
    "pool_busy", "sector_size_unsupported",
}
# A host without a ZFS root pool booted with proxmox-boot-tool has nothing to show.
NOT_APPLICABLE = {"root_not_zfs", "boot_tool_not_used"}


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
        return view(*args, **kwargs)
    return protected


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
        if response.get("ok") is not True or type(response.get("data")) is not dict:
            raise ValueError("Invalid engine response")
        return response["data"]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise EngineError("engine_unavailable") from None


def _failure(error):
    code = str(error)
    if code in REJECTED:
        return _error(code, 409 if code in ("operation_running", "plan_changed", "pool_busy") else 422, error.field)
    return _error("engine_unavailable", 503)


@zfs_boot_bp.after_request
def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@zfs_boot_bp.get("/context")
@require_admin_scope
@_admin
def context():
    try:
        data = _engine("context")
    except EngineError as error:
        if str(error) in NOT_APPLICABLE:
            return jsonify(available=False, reason=str(error))
        return _failure(error)
    try:
        return jsonify(
            available=True, pool=data["pool"], state=data["state"], layout=data["layout"],
            booted=data["booted"], boot_mode=data["boot_mode"], resilvering=data["resilvering"],
            progress=data["progress"], grow_size=data["grow_size"], operations=data["operations"],
            members=[{key: member.get(key) for key in ("id", "state", "present", "name", "serial", "model", "size",
                                                       "boot", "was")} for member in data["members"]],
            candidates=[{key: disk.get(key) for key in ("name", "serial", "model", "size", "transport")}
                        for disk in data["candidates"]],
        )
    except (KeyError, TypeError):
        return _error("engine_unavailable", 503)


@zfs_boot_bp.post("/plan")
@require_admin_scope
@_admin
def plan():
    body = request.get_json(silent=True)
    spec = body.get("spec") if type(body) is dict and set(body) == {"spec"} else None
    if (type(spec) is not dict or not set(spec) <= {"operation", "old", "new"}
            or spec.get("operation") not in OPERATIONS
            or any(value is not None and (type(value) is not str or len(value) > 255)
                   for value in (spec.get("old"), spec.get("new")))):
        return _error("invalid_field", 422)
    try:
        return jsonify(_engine("plan", spec=spec))
    except EngineError as error:
        return _failure(error)


@zfs_boot_bp.post("/run")
@require_admin_scope
@_admin
def run():
    body = request.get_json(silent=True)
    if (type(body) is not dict or set(body) - {"plan", "plan_hash", "confirm"}
            or type(body.get("plan")) is not dict or type(body.get("plan_hash")) is not str
            or not isinstance(body.get("confirm", ""), str)):
        return _error("invalid_field", 422)
    try:
        return jsonify(_engine("run", plan=body["plan"], plan_hash=body["plan_hash"],
                               confirm=body.get("confirm", ""), detach=True))
    except EngineError as error:
        return _failure(error)


@zfs_boot_bp.get("/status")
@require_admin_scope
@_admin
def status():
    operation_id = request.args.get("id", "")
    if not re.fullmatch(r"[a-f0-9]{32}", operation_id):
        return _error("invalid_field", 422)
    try:
        return jsonify(_engine("status", id=operation_id))
    except EngineError as error:
        if str(error) == "operation_not_found":
            return _error("operation_not_found", 404)
        return _failure(error)
