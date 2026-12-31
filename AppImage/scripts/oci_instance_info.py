"""What the VM & LXC modal needs to know about an OCI instance.

Read-only view of the installation record OCI manager Apps keeps for every
container it created: whether the container is one, whether it belongs to a
multi-container application, whether it uses host directories (which its
backup does not revert), whether an operation is pending, whether it is
restarted when it stops on its own, whether it was restored from a backup
and is not registered on this host yet, whether its second network device
lacks the host-managed setting it needs, whether its installation did not
complete and the snapshots replacing it would delete. Nothing here
changes the record or runs inside the container; restore_mark only puts the
ProxMenux mark back in the Notes of a container confirmed as the application.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
import time

import oci_console_logs

ROOT = "/usr/local/share/proxmenux/oci/instances"
ENGINE_REMOTE = "/usr/local/share/proxmenux/oci/engine/remote"


def _record(vmid: int) -> dict | None:
    path = os.path.join(ROOT, str(int(vmid)), "oci-compose.json")
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _conf_dir() -> Path:
    return Path(f"/etc/pve/nodes/{socket.gethostname().split('.', 1)[0]}/lxc")


def _config(vmid: int, conf_dir: Path | None = None) -> str | None:
    try:
        with open(Path(conf_dir or _conf_dir()) / f"{int(vmid)}.conf", encoding="utf-8", errors="ignore") as handle:
            return handle.read()
    except OSError:
        return None


def _installation(vmid: int) -> str | None:
    """The installation the container says it belongs to: the mark OCI manager
    Apps leaves in its notes, which a backup keeps."""
    text = _config(vmid)
    return installation_marker(text) if text is not None else None


def valid_record(vmid: int, root=None) -> dict | None:
    """The record of the container at this VMID, when it is one the engine
    reads as such."""
    path = Path(root or ROOT) / str(int(vmid)) / "oci-compose.json"
    try:
        if path.is_symlink() or path.parent.is_symlink():
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(record, dict) or record.get("schema_version") != 1
            or record.get("vmid") != int(vmid)
            or not re.fullmatch(r"[0-9a-f-]{36}", str(record.get("installation_id") or ""))):
        return None
    return record


def copy_of(vmid: int, installation: str | None, root=None, conf_dir=None) -> int | None:
    """The container of this node a guest is a copy of: a clone, or a backup
    restored beside the original, carries the mark of an installation whose
    record names another container that still carries it. The engine's
    recovery of restored applications follows the same rule."""
    if not installation:
        return None
    try:
        names = sorted(entry.name for entry in os.scandir(root or ROOT))
    except OSError:
        return None
    for name in names:
        if not name.isdecimal() or int(name) == int(vmid):
            continue
        record = valid_record(int(name), root)
        if not record or record.get("installation_id") != installation:
            continue
        text = _config(int(name), conf_dir)
        if text is not None and installation_marker(text) == installation:
            return int(name)
    return None


def _engine():
    if ENGINE_REMOTE not in sys.path:
        sys.path.insert(0, ENGINE_REMOTE)
    import oci_instances
    return oci_instances


def _mark_verdict(record: dict, config: str) -> str | None:
    """What the engine makes of a container whose Notes lost the mark:
    'confirmed' when its disks, mount points, network and image are those
    its record saw, 'other' when they differ, None when it cannot tell."""
    try:
        engine = _engine()
        if engine.lost_mark(record, config.encode()):
            return "confirmed"
        if engine.other_guest(record, config.encode()):
            return "other"
    except Exception:
        pass
    return None


def restore_mark(vmid: int) -> bool:
    """Put the ProxMenux mark back at the end of the Notes of a container
    that lost it, as OCI manager Apps does: only when the live configuration
    still confirms it as the application's, keeping the Notes it has now.
    Returns False, and writes nothing, for any other container."""
    vmid = int(vmid)
    if valid_record(vmid) is None:
        return False
    engine = _engine()
    root = Path(ROOT)
    with engine.locked(root, timeout=engine.OPERATION_WAIT):
        record = valid_record(vmid, root)
        if not record or record.get("status") != "installed" or engine.operation_pending(record):
            return False
        config = engine.command("pct", "config", str(vmid))
        if engine.identity(config) is not None or not engine.lost_mark(record, config):
            return False
        engine.restore_mark(vmid, record["installation_id"], config)
        return True


_MARK = re.compile(r"proxmenux-instance=([0-9a-f-]{36})(?![0-9a-f-])")
_MARK_COMMENT = re.compile(r"[ \t]*<!--\s*proxmenux-instance=[0-9a-f-]{36}\s*-->[ \t]*\n?")


def notes_of_copy(vmid: int, previous: str) -> bool:
    """Whether the Notes of a container carry the mark of another container
    of this node it is a copy of, and not the one of its own record. A
    guest of another node is never one: its own node may hold its record."""
    found = _MARK.search(previous or "")
    if not found or _installation(vmid) != found.group(1):
        return False
    record = valid_record(vmid)
    return ((record is None or record.get("installation_id") != found.group(1))
            and copy_of(vmid, found.group(1)) is not None)


def keep_mark(previous: str, description: str, copy: bool = False) -> str:
    """Notes saved from the Monitor keep the ProxMenux mark the previous
    Notes carried: without it OCI manager Apps no longer recognises its
    container. A different mark typed in its place is not taken. The Notes
    of a copy, which carry the mark of the container it was copied from,
    are the user's and are saved as written."""
    found = _MARK.search(previous or "")
    if not found or copy:
        return description
    first = _MARK.search(description or "")
    if first and first.group(1) == found.group(1):
        return description
    text = _MARK.sub("", _MARK_COMMENT.sub("", description or "")).rstrip()
    mark = f"<!-- proxmenux-instance={found.group(1)} -->"
    return f"{text}\n{mark}" if text else mark


def installation_marker(config: str) -> str | None:
    text = re.split(r"(?m)^\[", config, maxsplit=1)[0]
    match = re.search(r"^#.*proxmenux-instance=([0-9a-f-]{36})(?![0-9a-f-])", text, re.MULTILINE)
    return match.group(1) if match else None


OCI_JOURNAL_BYTES = 2 * 1024 * 1024
MAX_OCI_JOURNALS = 256


class OciStateError(Exception):
    """A plain guest action is unsafe until the OCI state is known."""


def check_plain_lxc(config: str, instance: Path, deadline: float) -> None:
    if installation_marker(config):
        raise OciStateError('managed_oci')
    if re.search(r'^#.*proxmenux-instance=|^\s*lxc\.environment\.runtime:', config, re.M):
        raise OciStateError('oci_unknown')

    try:
        instance_mode = instance.lstat().st_mode
    except FileNotFoundError:
        return
    except OSError:
        raise OciStateError('oci_unknown') from None
    if not stat.S_ISDIR(instance_mode):
        raise OciStateError('oci_unknown')
    try:
        for name in ('oci-compose.json', 'stack-assembly.json'):
            try:
                (instance / name).lstat()
            except FileNotFoundError:
                continue
            # An active record without a live marker needs review. This also
            # rejects incomplete installations and broken records or symlinks.
            raise OciStateError('oci_unknown')

        # OCI keeps journals after successful work and rollback. Only these
        # terminal phases prove that the directory contains history.
        checked = 0
        for name in ('transactions', 'stack-transactions'):
            directory = instance / name
            try:
                mode = directory.lstat().st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(mode):
                raise OciStateError('oci_unknown')
            with os.scandir(directory) as entries:
                for entry in entries:
                    checked += 1
                    if checked > MAX_OCI_JOURNALS or time.monotonic() >= deadline:
                        raise OciStateError('oci_unknown')
                    if not entry.is_dir(follow_symlinks=False):
                        raise OciStateError('oci_unknown')
                    journal = Path(entry.path) / 'transaction.json'
                    fd = os.open(journal, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, 'rb') as handle:
                        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                            raise OciStateError('oci_unknown')
                        raw = handle.read(OCI_JOURNAL_BYTES + 1)
                    if len(raw) > OCI_JOURNAL_BYTES:
                        raise OciStateError('oci_unknown')
                    state = json.loads(raw)
                    if not isinstance(state, dict) or state.get('schema_version') != 1:
                        raise OciStateError('oci_unknown')
                    if state.get('phase') not in ('committed', 'rolled-back'):
                        raise OciStateError('guest_busy')
    except (OSError, ValueError, RecursionError):
        raise OciStateError('oci_unknown') from None


def belongs_to_guest(vmid: int, record: dict) -> bool:
    installation = _installation(vmid)
    return bool(installation and installation == record.get("installation_id"))


def record_signature(vmid: int):
    try:
        info = os.stat(os.path.join(ROOT, str(int(vmid)), "oci-compose.json"))
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size
    except FileNotFoundError:
        return None

def _unrecoverable(vmid: int, installation: str) -> bool:
    """A restored container that carries no copy of its record: the menu
    found nothing to recover it from and left it as an ordinary container."""
    try:
        with open(os.path.join(ROOT, ".unrecoverable.json"), encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get(str(int(vmid))) == installation


def _mounted(text: str | None) -> set:
    """Container paths the current settings of a configuration mount."""
    main = (text or "").split("\n[", 1)[0]
    return set(re.findall(r"^mp[0-9]+: [^\n]*?[:,]?\bmp=([^,\n]+)", main, re.MULTILINE))


def _refused(vmid: int, installation: str) -> str | None:
    """Why the menu did not register a restored container, while it still
    lacks the data volumes its record describes; the same check the engine
    makes before listing it."""
    try:
        with open(os.path.join(ROOT, ".refused-registrations.json"), encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None

    def own(other: int, mark: str | None) -> str | None:
        entry = value.get(str(int(other)))
        if (isinstance(entry, dict) and mark and entry.get("installation_id") == mark
                and isinstance(entry.get("missing"), list) and isinstance(entry.get("reason"), str)
                and set(entry["missing"]) - _mounted(_config(other))):
            return entry["reason"]
        return None

    reason = own(vmid, installation)
    if reason:
        return reason
    entry = value.get(str(int(vmid)))
    if (isinstance(entry, dict) and entry.get("installation_id") == installation
            and isinstance(entry.get("with"), list) and isinstance(entry.get("reason"), str)
            and any(own(other, _installation(other)) for other in entry["with"] if str(other).isdigit())):
        return entry["reason"]
    return None


def _snapshots(vmid: int) -> list:
    """The snapshots of the user the container has in Proxmox, newest first,
    as the engine reads them before an update replaces the container."""
    text = _config(vmid)
    if text is None:
        return []
    try:
        _engine()
        import oci_installation_state
        return oci_installation_state.listed_snapshots(text)
    except Exception:
        return []


def _check_again(vmid: int) -> bool:
    """Whether the installation was kept when its start check ran out of
    time, and can be checked again."""
    try:
        engine = _engine()
        return engine.resume_state(Path(ROOT), int(vmid)) is not None
    except Exception:
        return False


def _registration_interrupted(vmid: int) -> bool:
    """Whether the installation of the stack ended and only its records were
    left to save."""
    try:
        return _engine().interrupted_assembly(Path(ROOT), int(vmid)) is not None
    except Exception:
        return False


def _database_upgrade(primary: dict, records: list) -> dict | None:
    """The newer major version the database of the application can move to,
    an action of its own that no update does."""
    try:
        _engine()
        import oci_stack_adapters
        versions = oci_stack_adapters.offered_database_upgrade(primary, records)
    except Exception:
        return None  # Also with an older OCI engine.
    return {"from": versions[0], "to": versions[1]} if versions else None


def _host_dirs(record: dict) -> bool:
    mounts = (record.get("deployment") or {}).get("mounts") or []
    return any(isinstance(m, dict) and m.get("type") == "host-bind" for m in mounts)


def update_protection_script() -> str:
    return os.path.join(ENGINE_REMOTE, "oci_update_protection.py")


def _updates_blocked(record: dict, primary: dict, supported: bool) -> bool | None:
    """Only the main record owns the setting. Never borrow it from an
    unrelated installation that has taken the main container's VMID."""
    member = record.get("stack_member") or {}
    if not primary or member and member.get("stack_id") != primary.get("installation_id"):
        return None
    deployment = primary.get("deployment") or {}
    if "updates_blocked" not in deployment and not supported:
        # A newer Monitor can be used with an older OCI engine.
        return None
    # As in the engine, do not treat a damaged setting as permission to update.
    return deployment.get("updates_blocked", False) is not False


def unmanaged_network(record: dict, config: str | None) -> bool:
    """Whether the second network device (net1) of a standalone application
    is not host-managed: Proxmox does not give it its address then, and
    nothing inside an application container does. Modify offers the fix."""
    if not config:
        return False
    try:
        if ENGINE_REMOTE not in sys.path:
            sys.path.insert(0, ENGINE_REMOTE)
        import oci_extra_network
        return bool(oci_extra_network.eligible(record) and oci_extra_network.unmanaged(config))
    except Exception:
        return False


def _pipeline_status(vmid: int, record: dict) -> dict | None:
    """Optional, local build report for the modal only. Never feed an update check."""
    observed = record.get("observed")
    image = observed.get("image") if isinstance(observed, dict) else None
    installed = image.get("manifest_digest") if isinstance(image, dict) else None
    sha = r"sha256:[0-9a-f]{64}"
    if (record.get("status") != "installed" or record.get("vmid") != vmid
            or record.get("schema_version") != 1 or record.get("stack") or record.get("stack_member")
            or not re.fullmatch(r"[0-9a-f-]{36}", str(record.get("installation_id") or ""))
            or not isinstance(installed, str) or not re.fullmatch(sha, installed)):
        return None

    # Installation markers have already been checked against the local LXC.
    # Open only this fixed directory and that marker's file. Reject links,
    # non-regular files (including FIFOs) and untrusted writers.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        folder = os.open(Path(ROOT).parent / "pipeline-status", flags | os.O_DIRECTORY)
        try:
            directory = os.fstat(folder)
            if directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
                return None
            fd = os.open(record["installation_id"] + ".json", flags, dir_fd=folder)
            try:
                meta = os.fstat(fd)
                if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                        or meta.st_mode & 0o022 or meta.st_size > 4096):
                    return None
                raw = os.read(fd, 4097)
                if len(raw) != meta.st_size:
                    return None
            finally:
                os.close(fd)
        finally:
            os.close(folder)
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None

    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1 or data.get("installed_digest") != installed
            or type(data.get("reported_at")) is not int
            or not 0 <= int(time.time()) - data["reported_at"] < 86400):
        return None
    tag = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
    patterns = {"candidate_digest": sha, "source": r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}",
                "stable": tag, "candidate": tag}
    if not all(isinstance(data.get(key), str) and re.fullmatch(pattern, data[key])
               for key, pattern in patterns.items()):
        return None
    report = {key: data[key] for key in (*patterns, "installed_digest", "reported_at")}
    checks = data.get("checks")
    if (isinstance(checks, dict) and checks.get("digest") == data["candidate_digest"]
            and checks.get("result") in ("passed", "failed", "pending")):
        report["checks"] = checks["result"]
    window = data.get("window_utc")
    clock = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
    if isinstance(window, str) and re.fullmatch(f"{clock}-{clock}", window):
        report["window_utc"] = window
    return report


def info(vmid: int, *, with_pipeline: bool = False) -> dict:
    vmid = int(vmid)
    result = {
        "vmid": vmid,
        "oci_instance": False,
        "console_log": oci_console_logs.configured_log(vmid) is not None,
        "stack": False,
        "primary_vmid": vmid,
        "members": [],
        "host_directories": False,
        "pending": False,
        "restored": False,
        "watchdog": False,
    }
    record = _record(vmid)
    installation = _installation(vmid)
    if installation and (record is None or record.get("installation_id") != installation):
        original = copy_of(vmid, installation)
        if original is not None:
            # A clone, or a backup restored beside the original: the
            # application is the original's, never recovered here.
            result["copy_of"] = original
        else:
            # Restored from a backup: the record stayed on the host it came from.
            refused = _refused(vmid, installation)
            if refused:
                result["restored_refused"] = refused
            else:
                result["restored"] = not _unrecoverable(vmid, installation)
        return result
    if record is None or not installation:
        result["console_log"] = False
        own = valid_record(vmid) if record is not None else None
        if own and (own.get("status") != "installed" or own.get("pending_transaction")
                    or own.get("pending_stack_transaction")):
            own = None
        config = _config(vmid) if own else None
        if own and config is not None:
            # Its Notes lost the mark: it is still the application's when
            # its configuration is the one the record saw.
            verdict = _mark_verdict(own, config)
            result.update(mark_missing=True, installation_id=own["installation_id"],
                          mark_confirmed=verdict == "confirmed",
                          mark_other_guest=verdict == "other")
        return result
    primary_id = int((record.get("stack_member") or {}).get("primary_vmid") or vmid)
    primary = record if primary_id == vmid else (_record(primary_id) or {})
    if primary_id != vmid and not belongs_to_guest(primary_id, primary):
        primary = {}
    members = [int(m["vmid"]) for m in (primary.get("stack") or {}).get("members") or []
               if isinstance(m, dict) and str(m.get("vmid", "")).isdigit()]
    records = [record] if not members else [r for m in members
                                            if (r := _record(m)) and belongs_to_guest(m, r)]
    # A restored block is visible but read-only until the host engine can
    # edit it. The editor requires the installation ID for a guarded write.
    supported = os.path.isfile(update_protection_script())
    if supported:
        result["installation_id"] = installation
    unpublished = unregistered = False
    if record.get("status") in ("assembling", "installing", "failed"):
        try:
            unpublished = _engine().unpublished_member(record)
        except (ImportError, AttributeError):
            pass  # The host may still be running an older OCI engine.
        unregistered = unpublished and _registration_interrupted(vmid)
    result.update(
        oci_instance=True,
        updates_blocked=_updates_blocked(record, primary, supported),
        stack=bool(members) or bool(record.get("stack_member")),
        primary_vmid=primary_id,
        members=members,
        host_directories=any(_host_dirs(r) for r in records),
        pending=bool(record.get("pending_transaction") or primary.get("pending_stack_transaction")),
        watchdog=len(records) == (len(members) or 1)
        and all((r.get("deployment") or {}).get("watchdog") is True for r in records),
        # An installation that did not complete keeps its container.
        incomplete=record.get("status") == "failed" or unpublished,
        check_again=record.get("status") == "failed" and not unpublished and _check_again(vmid),
        # The application is installed; the same action saves its records.
        registration_interrupted=unregistered,
        snapshots=_snapshots(vmid),
    )
    if not result["stack"] and unmanaged_network(record, _config(vmid)):
        result["unmanaged_network"] = True
    if members and primary_id == vmid and not result["pending"] and not result["incomplete"]:
        upgrade = _database_upgrade(primary, records)
        if upgrade:
            result["database_upgrade"] = upgrade
    if with_pipeline and not result["stack"] and not result["pending"] and not result["incomplete"]:
        report = _pipeline_status(vmid, record)
        if report:
            result["pipeline"] = report
    return result


def operation_in_progress(vmid: int) -> bool:
    """Whether an OCI operation is working on the container, or one was
    interrupted and waits for its recovery: a start or a stop from the
    Monitor would interfere with either."""
    try:
        import oci_operations
        return oci_operations.active(vmid, grace=0) or bool(info(vmid).get("pending"))
    except Exception:
        return False


if __name__ == "__main__":
    # Native worker runs the same check after acquiring Proxmox's config lock.
    if len(sys.argv) != 3:
        sys.exit(2)
    try:
        with open(sys.argv[2], "rb") as handle:
            raw = handle.read(65537)
        if len(raw) > 65536:
            sys.exit(1)
        check_plain_lxc(raw.decode("utf-8").split("\n[", 1)[0], Path(sys.argv[1]),
                        time.monotonic() + 3)
    except (OciStateError, OSError, UnicodeError):
        sys.exit(1)
