"""Fixed QEMU Guest Agent reads for journal requests and opt-in VM checks."""
import hashlib
import json
from pathlib import Path
import time

import pve_mirror
from lxc_files import JOURNAL, BackupLocked, JournalTooLarge, Unavailable, dpkg_actions, dpkg_command, journal_preview
from native_app_discovery import bounded_run, ProbeError


def _local_config(vmid: int) -> str:
    return (Path(pve_mirror.PVE_DIR) / "local/qemu-server" / f"{vmid}.conf").read_text()


def _process(vmid: int) -> str:
    """The running QEMU process: its PID and when it started."""
    pid = (Path(pve_mirror.QEMU_RUN_DIR) / f"{vmid}.pid").read_text().strip()
    if not pid.isdecimal() or int(pid) <= 1:
        raise Unavailable
    stat = (Path(pve_mirror.PROC_DIR) / pid / "stat").read_bytes()
    ticks = stat.rsplit(b") ", 1)[-1].split()[19]
    if not ticks.isdigit():
        raise Unavailable
    return f"{pid}:{ticks.decode()}"


def _instance(vmid, expected=None):
    # The config must still be local, active and for the same QEMU process.
    config = _local_config(vmid)
    if expected is not None and config != expected:
        raise Unavailable
    props = pve_mirror.config_properties(config, ("ostype", "agent", "lock", "template"))
    if props.get("lock") == "backup":
        raise BackupLocked
    if ("lock" in props or props.get("template") == "1" or props.get("ostype") != "l26"
            or not pve_mirror.agent_enabled(props.get("agent")) or not pve_mirror.qemu_running(vmid)):
        raise Unavailable
    return hashlib.sha256(f"{vmid}:{_process(vmid)}:{config}".encode()).hexdigest()


def _read(vmid: int, current: str, command, *, qm_timeout: int = 4) -> str:
    limit = qm_timeout + 2
    # Never forward stderr, job IDs, unfinished jobs or a partial response.
    raw = bounded_run(["/usr/sbin/qm", "guest", "exec", str(vmid), "--timeout", str(qm_timeout), "--", *command],
                      time.monotonic() + limit, max_seconds=limit, output_bytes=384 * 1024)
    result = json.loads(raw)
    if command is JOURNAL and isinstance(result, dict) and result.get("out-truncated"):
        raise JournalTooLarge
    if (not isinstance(result, dict) or result.get("exited") != 1
            or type(result.get("exitcode")) is not int or result["exitcode"] != 0
            or result.get("out-truncated") or result.get("err-truncated")
            or result.get("signal") or result.get("err-data")):
        raise Unavailable
    output = result.get("out-data", "")
    if not isinstance(output, str):
        raise Unavailable
    # qm prints the guest's bytes as Latin-1 characters in UTF-8 JSON.
    try:
        output = output.encode("latin-1").decode("utf-8")
    except UnicodeError:
        pass
    if len(output.encode()) > 192 * 1024:
        raise JournalTooLarge if command is JOURNAL else Unavailable
    if _instance(vmid) != current:
        raise Unavailable
    return output


def dpkg_since(vmid, config, timestamp):
    try:
        current = _instance(vmid, config)
        output = _read(vmid, current, dpkg_command(timestamp, vm=True))
        if not output.endswith("\n"):
            raise Unavailable
        return dpkg_actions(output)
    except (OSError, ProbeError, IndexError, ValueError, RecursionError):
        raise Unavailable from None


def preview(vmid, key=None, instance=None):
    """Listing uses only local files. Never pass a request argument to the guest."""
    if (type(vmid) is not int or not 100 <= vmid <= 999999999 or key not in (None, "journal")
            or (key is None) != (instance is None)):
        raise ValueError
    try:
        current = _instance(vmid)
        if key is None:
            return {"instance": current, "files": [{"key": "journal", "path": "journalctl"}]}
        if instance != current:
            raise Unavailable
        return journal_preview(_read(vmid, current, JOURNAL), vmid, vm=True)
    except ProbeError as error:
        if error.args == ("output_limit",):
            raise JournalTooLarge from None
        raise Unavailable from None
    except (OSError, IndexError, ValueError, RecursionError):
        raise Unavailable from None
