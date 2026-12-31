# ==========================================================
# ProxMenux Monitor - Guest backup archives
# Author      : Jonatan
# GitHub      : github.com/jcastro
# Maintainer  : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# Last Updated: 27/12/2026
# ==========================================================
# Description:
# Compares selected VM/CT backup settings with the current configuration.
# Deletes explicitly selected VM/CT backups through the native Proxmox
# storage API after a fresh inventory/protection check. Tracks native
# deletion tasks so an accepted operation is not mistaken for completion.
# No filesystem paths or cached inventory authorize deletion.
# ==========================================================

import json
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


MAX_SELECTION = 20
BUILTIN_BACKUP_TYPES = {"dir", "nfs", "cifs", "cephfs", "btrfs", "glusterfs", "pbs"}
REMOVED_RE = re.compile(r"Removed volume '[^'\n]+'")
STORAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
NODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}")
_tasks = {}
_lock = threading.Lock()


def backup_guest(volid, sid, *, pbs=False, subtype=None):
    """Match the queried storage, VMID and archive kind for inventory reads."""
    prefix = f"{sid}:backup/"
    if not isinstance(volid, str) or not volid.startswith(prefix):
        return None
    name = volid[len(prefix):]
    if pbs:
        match = re.fullmatch(r"(ct|vm)/([1-9][0-9]{0,8})/([^/\x00-\x1f\x7f]+)", name)
        if not match or match[3] in (".", ".."):
            return None
    else:
        match = re.fullmatch(
            r"vzdump-(lxc|openvz|qemu)-([1-9][0-9]{0,8})-[^/\x00-\x1f\x7f]+"
            r"\.(?:tgz|(tar|vma)(?:\.(?:gz|lzo|zst|bz2))?)", name)
        if not match or (match[1] == "qemu") != (match[3] == "vma"):
            return None
    kind = "qemu" if match[1] in ("qemu", "vm") else "lxc"
    if subtype not in (None, "", kind, match[1]):
        return None
    return kind, int(match[2])


class BackupArchiveError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


def _pvesh(args, timeout=20):
    try:
        result = subprocess.run(["pvesh", *args, "--output-format", "json"],
                                capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BackupArchiveError("Proxmox command unavailable or timed out; outcome unconfirmed", 502) from error
    if result.returncode:
        raise BackupArchiveError((result.stderr or "Proxmox command failed").strip()[:1000], 502)
    output = result.stdout.strip()
    try:
        # pvesh can print no bytes for the API's successful null result.
        return json.loads(output or "null")
    except (ValueError, TypeError) as error:
        # With --delay, a deletion that ends in time prints the line of its
        # task log instead of JSON. Only that exact line is accepted.
        if args[0] == "delete" and REMOVED_RE.fullmatch(output):
            return output
        raise BackupArchiveError("Invalid Proxmox response; outcome unconfirmed", 502) from error


def _node():
    # Same local storage/node scope as the guest's existing backup list.
    node = socket.gethostname().split(".")[0]
    if not NODE_RE.fullmatch(node):
        raise BackupArchiveError("Invalid local node name", 502)
    return node


def _volume(storage, volid):
    if not isinstance(storage, str) or not STORAGE_RE.fullmatch(storage):
        raise BackupArchiveError("Invalid backup storage")
    if (not isinstance(volid, str) or not volid.startswith(storage + ":")
            or len(volid) > 512 or not re.fullmatch(r"[A-Za-z0-9_:./+@-]+", volid)
            or any(part in ("", ".", "..") for part in volid.split(":", 1)[1].split("/"))):
        raise BackupArchiveError("Invalid backup volume ID")


def _selection(vmid, data):
    if not 100 <= vmid <= 999999999:
        raise BackupArchiveError("Invalid VM/CT ID")
    if not isinstance(data, dict) or data.get("confirm") is not True:
        raise BackupArchiveError("Explicit confirmation is required")
    selected = data.get("backups")
    if not isinstance(selected, list) or not 1 <= len(selected) <= MAX_SELECTION:
        raise BackupArchiveError(f"Select between 1 and {MAX_SELECTION} backups")
    seen = set()
    for item in selected:
        if not isinstance(item, dict):
            raise BackupArchiveError("Invalid backup selection")
        storage, volid = item.get("storage"), item.get("volid")
        _volume(storage, volid)
        if volid in seen:
            raise BackupArchiveError("Duplicate backup selection")
        seen.add(volid)
    return [{"storage": item["storage"], "volid": item["volid"]} for item in selected]


def _inventory(node, storage, vmid):
    entries = _pvesh(["get", f"/nodes/{node}/storage/{storage}/content",
                      "--content", "backup", "--vmid", str(vmid)])
    if not isinstance(entries, list):
        raise BackupArchiveError("Invalid backup inventory", 502)
    return [item for item in entries if isinstance(item, dict) and item.get("content") == "backup"
            and isinstance(item.get("volid"), str)]


_LOCAL = Path("/etc/pve/local")
_SETTINGS = re.compile(
    r"cores|cpu|cpulimit|cpuunits|sockets|vcpus|memory|balloon|swap|numa|hotplug|"
    r"boot|bootdisk|onboot|startup|bios|machine|agent|features|unprivileged|"
    r"nameserver|searchdomain|net[0-9]+|ipconfig[0-9]+|rootfs|mp[0-9]+|"
    r"(?:dev|scsi|sata|virtio|ide|hostpci|usb)[0-9]+|scsihw|efidisk0|tpmstate0"
)


def _settings(text):
    """Keep only active PVE settings. Snapshot and pending sections follow them."""
    if not isinstance(text, str):
        raise BackupArchiveError("Invalid guest configuration", 502)
    fields = {}
    for line in text.split("\n"):
        if line.startswith("["):
            break
        key, sep, value = line.partition(":")
        if key == "meta" or _SETTINGS.fullmatch(key):
            if not sep or not value.strip() or key in fields:
                raise BackupArchiveError("Invalid guest configuration", 502)
            fields[key] = value.strip()
    meta = fields.pop("meta", "")
    identity = {}
    for part in meta.split(","):
        key, _, value = part.partition("=")
        if key in ("uid", "ctime"):
            if key in identity or not re.fullmatch(r"[a-z2-7]{20}" if key == "uid" else r"[1-9][0-9]*", value):
                raise BackupArchiveError("Guest identity unavailable", 422)
            identity[key] = value
    if not fields:
        raise BackupArchiveError("No comparable settings", 502)
    return identity, fields


def _same_guest(left, right):
    # PVE keeps uid across restores, unlike rtime. Earlier releases only recorded ctime.
    key = "uid" if "uid" in left and "uid" in right else "ctime"
    if key not in left or key not in right:
        raise BackupArchiveError("Guest identity unavailable", 422)
    if left[key] != right[key]:
        raise BackupArchiveError("Guest identity changed", 409)


def compare_guest_backup(vmid, kind, storage, volid, *, target_storage=None, target_volid=None):
    """Compare a backup to the current guest or another backup. Only return setting names."""
    before, after, _, _ = _checked_settings(vmid, kind, storage, volid, target_storage, target_volid)
    return {"added": sorted(after.keys() - before.keys()),
            "removed": sorted(before.keys() - after.keys()),
            "modified": sorted(k for k in before.keys() & after.keys() if before[k] != after[k])}


def _checked_settings(vmid, kind, storage, volid, target_storage=None, target_volid=None, *, for_restore=False):
    if not 100 <= vmid <= 999999999 or kind not in ("lxc", "qemu"):
        raise BackupArchiveError("Invalid guest")
    selected = [(storage, volid)]
    if target_storage is not None or target_volid is not None:
        if volid == target_volid:
            raise BackupArchiveError("Select two distinct backups")
        selected.append((target_storage, target_volid))
    group = "ct" if kind == "lxc" else "vm"
    for store, volume in selected:
        _volume(store, volume)
        if not volume.startswith((f"{store}:backup/vzdump-{kind}-{vmid}-",
                                  f"{store}:backup/{group}/{vmid}/")):
            raise BackupArchiveError("Backup does not match the guest", 409)
    node = _node()
    path = _LOCAL / ("lxc" if kind == "lxc" else "qemu-server") / f"{vmid}.conf"
    try:
        current = path.read_text(encoding="utf-8")
        inventories = {}
        for store, volume in selected:
            if store not in inventories:
                inventories[store] = _inventory(node, store, vmid)
            matches = [item for item in inventories[store] if item["volid"] == volume]
            if (len(matches) != 1 or str(matches[0].get("vmid")) != str(vmid)
                    or matches[0].get("subtype") != kind):
                raise BackupArchiveError("Backup no longer matches the guest", 409)
            verified = matches[0].get("verification")
            if for_restore and isinstance(verified, dict) and str(verified.get("state")).lower() == "failed":
                raise BackupArchiveError("Backup verification failed", 409)
        archived = [_pvesh(["get", f"/nodes/{node}/vzdump/extractconfig", "--volume", volume])
                    for _, volume in selected]
        if path.read_text(encoding="utf-8") != current:
            raise BackupArchiveError("Guest configuration changed", 409)
    except FileNotFoundError:
        raise BackupArchiveError("Guest no longer present on this node", 409) from None
    except (OSError, UnicodeError, BackupArchiveError) as error:
        if isinstance(error, BackupArchiveError) and error.code == 409:
            raise
        raise BackupArchiveError("Cannot read backup or current guest configuration", 502) from None
    before_id, before = _settings(archived[0])
    current_id, after = _settings(current)
    if for_restore and ("uid" in before_id) != ("uid" in current_id):
        raise BackupArchiveError("Cannot establish guest identity", 409)
    _same_guest(before_id, current_id)
    if len(archived) == 2:
        after_id, after = _settings(archived[1])
        _same_guest(after_id, current_id)
        # A legacy current config can only check ctime. Compare both archive UIDs too.
        _same_guest(before_id, after_id)
    # Only single-archive callers consume the last verified volume’s timestamp.
    return before, after, current, matches[0].get("ctime")


def _history_source(vmid, storage, volid, kind="lxc"):
    """The same archive and guest checks as Compare, before any read inside a guest."""
    _, _, config, stamp = _checked_settings(vmid, kind, storage, volid)
    if type(stamp) is not int or not 0 < stamp <= time.time():
        raise BackupArchiveError("Backup time unavailable", 422)
    if kind == "qemu":
        return config, stamp  # vm_journal checks Linux, QGA and the running instance.
    active = config.split("\n[", 1)[0]
    if (re.findall(r"^ostype:[ \t]*(\S+)[ \t]*$", active, re.M) not in (["debian"], ["ubuntu"])
            or re.search(r"^(?:entrypoint:|lxc\.environment\.runtime:|#.*proxmenux-instance=)", active, re.M)):
        raise BackupArchiveError("Requires a Debian or Ubuntu system container", 422)
    return config, stamp


def package_history(vmid, storage, volid, kind="lxc"):
    import lxc_files

    config, stamp = _history_source(vmid, storage, volid, kind)
    if kind == "qemu":
        import vm_journal
        read = vm_journal.dpkg_since
    else:
        read = lxc_files.dpkg_since
    try:
        return {"timestamp": stamp, "events": read(vmid, config, stamp)}
    except lxc_files.Unavailable:
        raise BackupArchiveError("Package history unavailable", 409) from None


# The guest enumerates metadata on its root mount only. It never follows
# symlinks, reads a configuration file or receives a path from the browser.
_MODIFIED_CONFIGS = r"""
import json, os, re, stat, sys, time

def mount(fd):
    with open('/proc/self/fdinfo/%d' % fd) as info:
        return next(line for line in info if line.startswith('mnt_id:'))

def scan(directory, path, depth):
    global remaining, limited
    with os.scandir(directory) as entries:
        for entry in entries:
            if not remaining:
                limited = True
                break
            remaining -= 1
            if not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.+@-]{0,127}', entry.name):
                continue
            name = path + '/' + entry.name
            try:
                fd = os.open(entry.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
                try:
                    info = os.fstat(fd)
                    if stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or mount(fd) != root_mount:
                        continue
                    if info.st_mode & 0o022:
                        # Skip entries others can write. Report folders and newer configuration files.
                        if stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode)
                                and name.endswith(('.conf', '.cfg', '.ini', '.toml')) and int(info.st_mtime) > stamp):
                            limited = True
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= 12:
                            limited = True
                            continue
                        sub = os.open('.', os.O_DIRECTORY | os.O_RDONLY, dir_fd=fd)
                        try:
                            scan(sub, name, depth + 1)
                        finally:
                            os.close(sub)
                    elif (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                          and name.endswith(('.conf', '.cfg', '.ini', '.toml'))
                          and int(info.st_mtime) > stamp):
                        if len(name) > 480 or info.st_mtime > now:
                            limited = True
                        else:
                            rows.append([int(info.st_mtime), name])
                finally:
                    os.close(fd)
            except OSError:
                limited = True

stamp = int(sys.argv[1])
now = time.time()
remaining, limited, rows = 4096, False, []
root_mount = mount(os.open('/', os.O_DIRECTORY))
folder = os.open('/etc', os.O_DIRECTORY | os.O_NOFOLLOW)
info = os.fstat(folder)
if (info.st_uid != 0 or info.st_mode & 0o022 or mount(folder) != root_mount
        or (sys.argv[2] != 'qemu' and os.stat('/proc/self/ns/pid').st_ino != int(sys.argv[2]))):
    sys.exit(1)
scan(folder, '/etc', 1)
rows.sort(reverse=True)
print(json.dumps({'files': rows[:100], 'limited': limited or len(rows) > 100}))
"""


def _validate_files(output, stamp):
    data = json.loads(output)
    if (not isinstance(data, dict) or type(data.get("limited")) is not bool
            or not isinstance(data.get("files"), list) or len(data["files"]) > 100):
        raise ValueError
    paths = set()
    files = []
    now, limited = time.time(), data["limited"]
    for row in data["files"]:
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError
        modified, path = row
        if (type(modified) is not int or not stamp < modified <= now + 86400
                or not isinstance(path, str) or len(path) > 480 or path in paths
                or not re.fullmatch(r"/etc(?:/[a-zA-Z0-9_][a-zA-Z0-9_.+@-]{0,127}){1,12}", path)
                or not path.endswith((".conf", ".cfg", ".ini", ".toml"))):
            raise ValueError
        paths.add(path)
        if modified > now:
            # The clock of a VM can run ahead of the host.
            limited = True
            continue
        files.append({"path": path, "modified": modified})
    return {"timestamp": stamp, "files": files, "limited": limited}


def changed_files(vmid, storage, volid, kind="lxc"):
    """Report newer mtimes only. No backup contents or file bodies are read."""
    import lxc_files

    config, stamp = _history_source(vmid, storage, volid, kind)
    try:
        if kind == "qemu":
            import vm_journal

            # QEMU identity replaces the LXC PID namespace check. Bound the
            # guest process too, since qm can stop waiting before it exits.
            instance = vm_journal._instance(vmid, config)
            command = ("/usr/bin/timeout", "-k", "1", "2", "/usr/bin/python3", "-ISB", "-c",
                       _MODIFIED_CONFIGS, str(stamp), "qemu")
            return _validate_files(vm_journal._read(vmid, instance, command), stamp)
        if not lxc_files._editable(vmid):
            raise lxc_files.Unavailable
        instance = lxc_files._instance(vmid)
        running, pid = lxc_files.guest_exec.status(vmid, timeout=1)
        if not running or not pid.isdecimal():
            raise lxc_files.Unavailable
        namespace = Path(f"/proc/{pid}/ns/pid").stat().st_ino
        if (lxc_files._instance(vmid) != instance or
                (_LOCAL / "lxc" / f"{vmid}.conf").read_text(encoding="utf-8") != config):
            raise lxc_files.Unavailable
        output = lxc_files.bounded_run([lxc_files.guest_exec.LXC_ATTACH, "-n", str(vmid), "--clear-env", "--",
                                        "/usr/bin/python3", "-ISB", "-c", _MODIFIED_CONFIGS,
                                        str(stamp), str(namespace)], time.monotonic() + 3)
        if lxc_files._instance(vmid) != instance:
            raise lxc_files.Unavailable
        return _validate_files(output, stamp)
    except (OSError, ValueError, IndexError, RecursionError, lxc_files.ProbeError, lxc_files.Unavailable):
        raise BackupArchiveError("File metadata unavailable", 409) from None


def _protected(value):
    # Fail closed for an unexpected protection value, including the text 'true'.
    return value not in (None, False, 0, "0", "")


def _remember_task(task, vmid, node, volid):
    # These are server-returned task IDs, never arbitrary client paths.
    if (not isinstance(task, str) or not task.startswith(f"UPID:{node}:")
            or ":imgdel:" not in task or "/" in task or len(task) > 1024):
        raise BackupArchiveError("Unexpected deletion task; outcome unconfirmed", 502)
    with _lock:
        now = time.monotonic()
        expired = [key for key, entry in _tasks.items() if now - entry["created"] > 3600]
        for key in expired:
            del _tasks[key]
        # Bound even failed/unpolled jobs; expiry does not cancel a PVE task.
        if len(_tasks) >= 512:
            del _tasks[min(_tasks, key=lambda key: _tasks[key]["created"])]
        _tasks[task] = {"vmid": vmid, "node": node, "volid": volid, "created": now}


def delete_guest_backups(vmid, data):
    selected = _selection(vmid, data)
    node = _node()
    inventory = {}
    # Preflight the entire batch before deleting anything. An unavailable
    # storage or a protected/stale/cross-guest selection fails the whole batch.
    for storage in sorted({item["storage"] for item in selected}):
        for entry in _inventory(node, storage, vmid):
            inventory[(storage, entry["volid"])] = entry
    for item in selected:
        entry = inventory.get((item["storage"], item["volid"]))
        if entry is None or str(entry.get("vmid")) != str(vmid):
            raise BackupArchiveError("Backup no longer exists or does not belong to this VM/CT", 409)
        if _protected(entry.get("protected")):
            raise BackupArchiveError("Protected backups cannot be deleted", 409)

    def remove(item):
        try:
            # Proxmox also enforces protection at deletion time. It removes
            # associated notes/log files and returns null only after success.
            task = _pvesh(["delete", f'/nodes/{node}/storage/{item["storage"]}/content/{item["volid"]}',
                            "--delay", "1"])
            if isinstance(task, str) and task.startswith("UPID:"):
                _remember_task(task, vmid, node, item["volid"])
                return {**item, "status": "pending", "task": task}
            if task is None or task == f"Removed volume '{item['volid']}'":
                return {**item, "status": "deleted"}
            return {**item, "status": "unconfirmed", "error": "Invalid Proxmox response; outcome unconfirmed"}
        except BackupArchiveError as error:
            return {**item, "status": "unconfirmed", "error": str(error)}

    with ThreadPoolExecutor(max_workers=min(4, len(selected)), thread_name_prefix="backup-delete") as pool:
        results = list(pool.map(remove, selected))
    return {"results": results}


def guest_backup_deletion_status(vmid, task):
    with _lock:
        entry = _tasks.get(task) if isinstance(task, str) else None
        if not entry or entry["vmid"] != vmid or time.monotonic() - entry["created"] > 3600:
            raise BackupArchiveError("Deletion task unknown or expired; refresh the backup list", 409)
        entry = entry.copy()
    status = _pvesh(["get", f'/nodes/{entry["node"]}/tasks/{task}/status'])
    if not isinstance(status, dict) or status.get("status") not in ("running", "stopped"):
        raise BackupArchiveError("Invalid deletion task status", 502)
    result = {"volid": entry["volid"], "status": "pending"}
    if status["status"] == "stopped":
        if status.get("exitstatus") == "OK":
            result["status"] = "deleted"
        else:
            result.update(status="unconfirmed", error=status.get("exitstatus") or "Deletion outcome unconfirmed")
    return result
