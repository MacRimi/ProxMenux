"""On-demand storage breakdowns for the local node and its guests.

The root scan is separate from the totals Docker reports for its own store.
They can overlap and they need not even live on the same filesystem.
"""
import json
import os
import re
import selectors
import signal
import subprocess
import threading
import time

import guest_exec


_scan_lock = threading.Lock()
_TRACKED = ("/var/cache/apt/archives", "/var/log/journal", "/var/lib/docker", "/var/lib/containerd")
_DOCKER = ["docker", "--host=unix:///var/run/docker.sock"]


class Unavailable(Exception):
    """Missing tool, incomplete data or a limit reached."""


def _run(vmid, argv, deadline, limit=256 * 1024):
    # No shell, arbitrary paths from the API or inherited Docker contexts.
    cmd = guest_exec.command(vmid, argv) if vmid else argv
    env = {"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
    data = bytearray()
    if time.monotonic() >= deadline:
        raise Unavailable
    try:
        # A prune can print thousands of deleted layers. Status-only callers
        # must not kill a successful operation because its output is large.
        output = subprocess.DEVNULL if limit is None else subprocess.PIPE
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=output,
                              stderr=subprocess.DEVNULL, env=env, start_new_session=True) as proc:
            try:
                if proc.stdout is None:
                    if proc.wait(timeout=max(0, deadline - time.monotonic())):
                        raise Unavailable
                    return ""
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            raise Unavailable
                        chunk = os.read(proc.stdout.fileno(), 65536)
                        if not chunk:
                            break
                        data.extend(chunk)
                        if len(data) > limit:
                            raise Unavailable
                if proc.wait(timeout=max(0, deadline - time.monotonic())):
                    raise Unavailable
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable from exc
    return data.decode("utf-8", errors="replace")


def _mounts(text):
    """Exclude even same-device binds. Avoid walking a guest's NAS."""
    paths = set()
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 10 or "-" not in fields:
            raise Unavailable
        path = re.sub(r"\\(040|011|012|134)", lambda m: chr(int(m.group(1), 8)), fields[4])
        if not path.startswith("/") or "\ufffd" in path or len(path) > 4096:
            raise Unavailable
        paths.add(path)
        if len(paths) > 8192:
            raise Unavailable
    if "/" not in paths:
        raise Unavailable
    paths.remove("/")
    # Only the outermost mount points have to be skipped.
    excluded = set()
    for path in sorted(paths, key=len):
        if not _external(path, excluded):
            excluded.add(path)
    return excluded


def _external(path, mounts):
    while path:
        if path in mounts:
            return True
        path = path.rpartition("/")[0]
    return False


def _df(text):
    for line in reversed(text.splitlines()):
        fields = line.split()
        if len(fields) >= 6 and fields[-1] == "/" and all(v.isascii() and v.isdigit() and len(v) <= 16 for v in fields[-5:-3]):
            total, used = (int(v) * 1024 for v in fields[-5:-3])
            if 0 <= used <= total and total > 0:
                return {"used": used, "total": total}
    raise Unavailable


def _breakdown(text, mounts):
    # One traversal: du counts hard links once. Return only the first level
    # and the named categories, never a listing of personal files.
    directories = []
    sizes = {}
    root_seen = False
    for row in text.split("\0"):
        size, sep, path = row.partition("\t")
        if not sep or not size.isascii() or not size.isdigit() or len(size) > 16:
            continue
        if path == "/":
            root_seen = True
        elif path in _TRACKED and not _external(path, mounts):
            sizes[path] = int(size) * 1024
        elif re.fullmatch(r"/[^/\x00-\x1f\x7f]{1,255}", path) and path not in mounts:
            directories.append({"path": path, "bytes": int(size) * 1024})
    if not root_seen:
        raise Unavailable
    return {"largest": sorted(directories, key=lambda x: -x["bytes"])[:8], "sizes": sizes}


def _docker_estimates(text):
    # Keep Docker's own precision. Never count volumes, containers or
    # the whole image store as reclaimable.
    result = {}
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        kind = item.get("Type")
        if kind not in ("Images", "Build Cache"):
            continue
        amount = str(item.get("Reclaimable", "")).split(" ", 1)[0]
        if re.fullmatch(r"\d{1,15}(?:\.\d{1,6})?[kKMGTPE]?i?B", amount):
            result["images" if kind == "Images" else "build"] = amount
    return result


def _excludes(mounts):
    # Both GNU and uutils du accept bracket expressions. A backslash
    # before a glob character is not interpreted the same way by both.
    quote = str.maketrans({"*": "[*]", "?": "[?]", "[": "[[]", "\\": r"[\\]"})
    return ["--exclude=" + path.translate(quote) for path in sorted(mounts)]


def _vm_read(vmid, argv, deadline, limit):
    """Only invoked for an explicit scan. Bound the job inside the VM too."""
    seconds = int(deadline - time.monotonic()) - 1
    if seconds < 1 or argv[0] not in ("df", "cat", "docker", "du"):
        raise Unavailable
    return _vm_exec(vmid, argv, deadline, limit)


def _vm_exec(vmid, argv, deadline, limit, *, allow_empty=False):
    """Transport for fixed commands selected by the analyzer or cleanup."""
    seconds = int(deadline - time.monotonic()) - 1
    if seconds < 1:
        raise Unavailable
    cmd = ["qm", "guest", "exec", str(vmid), "--timeout", str(seconds + 1), "--",
           "/usr/bin/timeout", "-k", "1", str(seconds), "/usr/bin/" + argv[0], *argv[1:]]
    try:
        # qm serializes the result as JSON. NULs from du are escaped.
        reply = json.loads(_run(0, cmd, deadline, 2 * limit + 4096))
    except (ValueError, RecursionError) as exc:
        raise Unavailable from exc
    if (not isinstance(reply, dict) or reply.get("exited") != 1
            or reply.get("exitcode") != 0 or reply.get("out-truncated")):
        raise Unavailable
    data = reply.get("out-data", "" if allow_empty else None)
    if not isinstance(data, str) or len(data.encode("utf-8", "replace")) > limit:
        raise Unavailable
    return data


def _inspect(vmid, *, vm=False):
    deadline = time.monotonic() + 24

    def read(argv, seconds=2, limit=256 * 1024):
        if vm:
            return _vm_read(vmid, argv, min(deadline, time.monotonic() + seconds + 2), limit)
        return _run(vmid, argv, min(deadline, time.monotonic() + seconds), limit)

    result = {}
    try:
        result["filesystem"] = _df(read(["df", "-Pk", "/"]))
    except Unavailable:
        if vm:
            # Missing/disabled agent or Linux tools. Don't try further commands.
            return result
        pass
    try:
        mounts = _mounts(read(["cat", "/proc/self/mountinfo"], limit=2 * 1024 * 1024))
    except Unavailable:
        # Without the mount table we cannot safely start du.
        return result

    docker_root = None
    try:
        location = read(_DOCKER + ["info", "--format", "{{.DockerRootDir}}"]).strip()
        if location.startswith("/") and "\n" not in location:
            docker_root = location
            result["docker"] = _docker_estimates(read(
                _DOCKER + ["system", "df", "--format", "{{json .}}"], seconds=4))
    except Unavailable:
        pass
    try:
        # On an unprivileged ext4 CT the filesystem's recovery directory
        # belongs to the host. Don't walk it or change its ownership.
        skipped = mounts | {"/lost+found"} if vmid and not vm else mounts
        report = read(["du", "-kx", "--null", "--max-depth=4", *_excludes(skipped), "--", "/"],
                      seconds=18, limit=4 * 1024 * 1024)
        result.update(_breakdown(report, skipped))
        if docker_root and _external(docker_root, mounts) and result["sizes"].get("/var/lib/containerd", 0) > 0:
            result["split_store"] = True
    except Unavailable:
        pass
    return result


def analyze(kind, vmid, local_type, status, cached_disk, *, scan_vm=False):
    """Return a short error key or a report. Never start or wake a guest."""
    if kind == "host":
        if vmid != 0:
            return {"error": "target"}
    elif kind in ("lxc", "qemu") and 100 <= vmid <= 999999999 and local_type(vmid) == kind:
        if status(vmid, kind) != "running":
            return {"error": "stopped"}
        if kind == "qemu" and not scan_vm:
            usage = cached_disk(vmid)
            if not usage:
                return {"error": "agent"}
            return {"filesystem": {"used": usage[0], "total": usage[1]}}
    else:
        return {"error": "target"}

    if not _scan_lock.acquire(blocking=False):
        return {"error": "busy"}
    try:
        if kind == "qemu":
            result = _inspect(vmid, vm=True)
            if not result:
                cached = cached_disk(vmid)
                if not cached:
                    return {"error": "vmUnavailable"}
                return {"filesystem": {"used": cached[0], "total": cached[1]}, "cached_only": True}
            result["scanned"] = True
        else:
            result = _inspect(vmid)
        if not any(k in result for k in ("filesystem", "largest", "docker")):
            return {"error": "unavailable"}
        return result
    finally:
        _scan_lock.release()


# What each Proxmox storage holds, by guest and by kind of content. Proxmox
# lists the volumes itself; nothing is walked and nothing is changed.
_contents_lock = threading.Lock()
_STORAGE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,99}")
_CONTENT_KINDS = ("iso", "vztmpl", "backup", "snippets", "import")


def _storage_config(name, text):
    """The type and options of one storage in storage.cfg."""
    current = found = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            kind, _, ident = line.partition(":")
            current = {"type": kind.strip(), "name": ident.strip()} if ident.strip() == name else None
            if current:
                found = current
            continue
        if current is not None:
            key, _, value = line.strip().partition(" ")
            current[key] = value.strip()
    return found


def _guest_names(root="/etc/pve/nodes"):
    """VMID → (name, type) for every guest of the cluster: a shared storage
    can hold disks and backups of guests on other nodes."""
    guests = {}
    try:
        nodes = os.listdir(root)
    except OSError:
        return guests
    for node in nodes:
        for folder, kind, key in (("qemu-server", "qemu", "name"), ("lxc", "lxc", "hostname")):
            path = os.path.join(root, node, folder)
            try:
                files = os.listdir(path)
            except OSError:
                continue
            for file in files:
                vmid = file[:-5]
                if not file.endswith(".conf") or not vmid.isdigit():
                    continue
                name = ""
                try:
                    with open(os.path.join(path, file), encoding="utf-8", errors="replace") as handle:
                        for line in handle:
                            if line.startswith("["):
                                break
                            if line.startswith(key + ":"):
                                name = line.split(":", 1)[1].strip()[:128]
                except OSError:
                    pass
                guests[int(vmid)] = (name, kind)
    return guests


def _volumes(text):
    """Rows of `pvesm list`: (volid, content, size, vmid)."""
    rows = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or not fields[3].isdigit():
            continue
        vmid = int(fields[4]) if len(fields) > 4 and fields[4].isdigit() else None
        rows.append((fields[0], fields[2], int(fields[3]), vmid))
    return rows


def _thin_usage(vgname, thinpool, text):
    """Bytes in use of each thin volume of the pool, snapshots apart:
    {lv: used} and {vmid: snapshot bytes}. A volume Proxmox has not
    activated reports no usage and is left out."""
    used, snapshots = {}, {}
    try:
        report = json.loads(text)["report"][0]["lv"]
    except (ValueError, KeyError, IndexError, TypeError):
        return used, snapshots
    for lv in report:
        if lv.get("vg_name") != vgname or lv.get("pool_lv") != thinpool:
            continue
        try:
            size, percent = int(lv["lv_size"]), float(lv["data_percent"])
        except (KeyError, TypeError, ValueError):
            continue
        bytes_used = int(size * percent / 100)
        name = lv.get("lv_name", "")
        match = re.fullmatch(r"snap_(?:vm|base)-(\d+)-disk-\d+_.+", name)
        if match:
            snapshots[int(match.group(1))] = snapshots.get(int(match.group(1)), 0) + bytes_used
        else:
            used[name] = bytes_used
    return used, snapshots


def _zfs_usage(pool, text):
    """{volume name: (used, used by snapshots)} under a ZFS pool."""
    usage = {}
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 3 or not fields[0].startswith(pool + "/"):
            continue
        try:
            usage[fields[0][len(pool) + 1:]] = (int(fields[1]), int(fields[2]))
        except ValueError:
            continue
    return usage


def _available_bytes(storage, text):
    """The space `pvesm status` gives as available. It is not the total less
    the used: the filesystem of a datastore can keep part of it reserved."""
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 6 and fields[0] == storage and fields[2] == "active" and fields[5].isdigit():
            return int(fields[5]) * 1024
    return None


def contents(storage):
    """Return a short error key or what the storage holds."""
    if not isinstance(storage, str) or not _STORAGE_NAME.fullmatch(storage):
        return {"error": "target"}
    try:
        with open("/etc/pve/storage.cfg", encoding="utf-8", errors="replace") as handle:
            config = _storage_config(storage, handle.read())
    except OSError:
        config = None
    if not config:
        return {"error": "target"}
    # One listing at a time; a second tab waits for the first instead of failing.
    if not _contents_lock.acquire(timeout=60):
        return {"error": "busy"}
    try:
        deadline = time.monotonic() + 45
        try:
            rows = _volumes(_run(0, ["pvesm", "list", storage], deadline, limit=16 * 1024 * 1024))
        except Unavailable:
            return {"error": "unavailable"}
        kind = config["type"]
        thin, thin_snapshots, zfs, available = {}, {}, {}, None
        try:
            if kind == "lvmthin" and config.get("vgname") and config.get("thinpool"):
                thin, thin_snapshots = _thin_usage(config["vgname"], config["thinpool"], _run(
                    0, ["lvs", "--reportformat", "json", "--units", "b", "--nosuffix",
                        "-o", "lv_name,vg_name,lv_size,data_percent,pool_lv", config["vgname"]],
                    min(deadline, time.monotonic() + 15), limit=8 * 1024 * 1024))
            elif kind == "zfspool" and config.get("pool"):
                zfs = _zfs_usage(config["pool"], _run(
                    0, ["zfs", "list", "-Hp", "-t", "filesystem,volume", "-o", "name,used,usedbysnapshots",
                        "-r", config["pool"]], min(deadline, time.monotonic() + 15), limit=8 * 1024 * 1024))
            elif kind == "pbs":
                available = _available_bytes(storage, _run(
                    0, ["pvesm", "status", "--storage", storage], min(deadline, time.monotonic() + 15)))
        except Unavailable:
            pass  # Allocated sizes are still shown.

        names = _guest_names()
        guests, other = {}, {}
        for volid, content, size, vmid in rows:
            volume = volid.split(":", 1)[-1]
            if content in ("images", "rootdir") and vmid is not None:
                guest = guests.setdefault(vmid, {"disks": 0, "allocated": 0, "used": 0, "used_known": True,
                                                 "snapshots": None, "backups": 0, "backup_bytes": 0})
                guest["disks"] += 1
                guest["allocated"] += size
                if kind == "lvmthin":
                    if volume in thin:
                        guest["used"] += thin[volume]
                    else:
                        guest["used_known"] = False
                elif kind == "zfspool":
                    if volume in zfs:
                        guest["used"] += zfs[volume][0]
                        guest["snapshots"] = (guest["snapshots"] or 0) + zfs[volume][1]
                    else:
                        guest["used_known"] = False
                else:
                    guest["used_known"] = False
            elif content == "backup" and vmid is not None:
                guest = guests.setdefault(vmid, {"disks": 0, "allocated": 0, "used": 0, "used_known": True,
                                                 "snapshots": None, "backups": 0, "backup_bytes": 0})
                guest["backups"] += 1
                guest["backup_bytes"] += size
            else:
                key = content if content in _CONTENT_KINDS else "other"
                entry = other.setdefault(key, {"count": 0, "bytes": 0})
                entry["count"] += 1
                entry["bytes"] += size
        for vmid, snapshot_bytes in thin_snapshots.items():
            guest = guests.setdefault(vmid, {"disks": 0, "allocated": 0, "used": 0, "used_known": True,
                                             "snapshots": None, "backups": 0, "backup_bytes": 0})
            guest["snapshots"] = (guest["snapshots"] or 0) + snapshot_bytes

        result = []
        for vmid, guest in guests.items():
            name, guest_type = names.get(vmid, ("", ""))
            used = guest["used"] if guest["disks"] and guest["used_known"] else None
            result.append({"vmid": vmid, "name": name, "type": guest_type, "disks": guest["disks"],
                           "allocated": guest["allocated"], "used": used, "snapshots": guest["snapshots"],
                           "backups": guest["backups"], "backup_bytes": guest["backup_bytes"]})
        result.sort(key=lambda g: -((g["used"] if g["used"] is not None else g["allocated"])
                                    + (g["snapshots"] or 0) + g["backup_bytes"]))
        return {"storage": storage, "type": kind, "guests": result, "content": other,
                "thin": kind == "lvmthin", "zfs": kind == "zfspool",
                **({"available": available} if available is not None else {})}
    finally:
        _contents_lock.release()
