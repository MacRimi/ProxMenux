"""Explicit, single-target maintenance after a short-lived, read-only preview."""
import hashlib
import os
from pathlib import Path
import re
import secrets
import time
from uuid import UUID

import storage_usage as usage
from storage_usage import Unavailable

# All executable names, paths and flags come from this module.
_DOCKER = ["docker", "--host=unix:///var/run/docker.sock"]
_COMMANDS = {
    # clean also removes partial index downloads. Pin both directories and
    # disable removal of independently configurable binary caches.
    "apt": ["apt-get", "-o", "RootDir=", "-o", "Dir::Cache=/var/cache/apt",
            "-o", "Dir::Cache::archives=archives/", "-o", "Dir::State::lists=/var/lib/apt/lists/",
            "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=", "clean"],
    "journal": ["journalctl", "--vacuum-time=30d"],
    "images": [*_DOCKER, "image", "prune", "--force"],
    "builder": [*_DOCKER, "builder", "prune", "--force"],
}
_JOURNAL = "/var/log/journal"
_ON_DISK = "/var/hdd.journal"
_VOLATILE = "/run/log/journal"
# Keep Buildx from persisting its state in /nonexistent/buildx. Only the
# confirmed builder command gets a private, short-lived working directory.
_BUILDER = """
BUILDX_CONFIG=$(/usr/bin/mktemp -d /run/proxmenux-buildx.XXXXXXXX) || exit 1
export BUILDX_CONFIG
trap '/usr/bin/rm -rf --one-file-system -- "$BUILDX_CONFIG"' EXIT
"$@" >/dev/null 2>&1
"""
# journalctl follows machine-ID directories. Never follow a redirected one.
# A missing persistent or runtime journal is normal. A failed probe isn't.
_JOURNAL_ROOTS = r"""
for root do
    [ -d "$root" ] || continue
    echo "$root"
    /usr/bin/find "$root" -maxdepth 1 -type l -printf 'link\n' -quit || exit 1
done
"""
_pending = {}


class Locked(Unavailable):
    """The guest is reserved by a Proxmox operation."""


class SharedPath(Unavailable):
    """A selected path is outside the supported local layout."""


def _identity(kind, vmid):
    if kind == "host":
        return None
    directory = "lxc" if kind == "lxc" else "qemu-server"
    config = Path(f"/etc/pve/{directory}/{vmid}.conf").read_bytes()
    active = config.split(b"\n[", 1)[0].splitlines()
    if any(line.startswith(b"lock:") for line in active):
        raise Locked
    if any(line.startswith(b"template: 1") for line in active):
        raise Unavailable
    if kind == "lxc":
        running, pid = usage.guest_exec.status(vmid)
        if not running or not pid.isdigit():
            raise Unavailable
    else:
        pid = Path(f"/run/qemu-server/{vmid}.pid").read_text().strip()
        if not pid.isdigit():
            raise Unavailable
    return hashlib.sha256(config).digest(), pid


def _reader(kind, vmid, deadline):
    def run(argv, seconds=4, limit=256 * 1024, *, allow_empty=False, discard=False):
        end = min(deadline, time.monotonic() + seconds)
        if end - time.monotonic() < 2:
            raise Unavailable
        # A guest may set its own DOCKER_HOST, BUILDKIT_HOST or APT_CONFIG.
        # /dev/null is not a directory and prevents Docker from loading buildx.
        args = ["env", "-i", "PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C",
                "DOCKER_CONFIG=/nonexistent"]
        if discard and argv == _COMMANDS["builder"]:
            args.extend(["/bin/sh", "-c", _BUILDER, "sh"])
        elif kind == "qemu" and discard:
            # Drop output inside the guest, before the agent captures it.
            # The script is constant. Pass the fixed command as separate argv.
            args.extend(["/bin/sh", "-c", 'exec "$@" >/dev/null 2>&1', "sh"])
        args.extend(["/usr/bin/" + argv[0], *argv[1:]])
        if kind == "qemu":
            return usage._vm_exec(vmid, args, end, limit, allow_empty=allow_empty or discard)
        return usage._run(vmid, ["/usr/bin/env", *args[1:]], end, None if discard else limit)
    return run


def _free(run):
    text = run(["df", "-Pk", "/"])
    usage._df(text)
    for row in reversed(text.splitlines()):
        fields = row.split()
        if len(fields) >= 6 and fields[-1] == "/" and re.fullmatch(r"-?[0-9]{1,16}", fields[-3]):
            return int(fields[-3]) * 1024
    raise Unavailable


def _local_paths(run, mounts, paths):
    for path in paths:
        if any(m != "/run" and (path == m or path.startswith(m + "/") or m.startswith(path + "/"))
               for m in mounts):
            raise SharedPath
    if run(["realpath", "-m", *paths]).splitlines() != list(paths):
        raise SharedPath


def _journal_paths(run, kind, rows, mounts):
    # scripts/global/log2ram_keep_on_disk.sh moves the host journal off
    # the tmpfs and creates exactly this absolute link. No guest exceptions.
    logs = [row for row in rows if row[4] == "/var/log"]
    path = _JOURNAL
    if kind == "host" and len(logs) == 1 and logs[0][3] == "/" and logs[0][-3] == "tmpfs":
        if (run(["readlink", _JOURNAL]).splitlines() != [_ON_DISK]
                or run(["realpath", "-e", _JOURNAL]).splitlines() != [_ON_DISK]
                or any(m == _JOURNAL or m.startswith(_JOURNAL + "/") for m in mounts)):
            raise SharedPath
        path = _ON_DISK
    _local_paths(run, mounts, [path, _VOLATILE])
    roots = run(["sh", "-c", _JOURNAL_ROOTS, "sh", path, _VOLATILE], allow_empty=True).splitlines()
    if not roots:
        raise Unavailable
    if roots not in ([path], [_VOLATILE], [path, _VOLATILE]):
        raise SharedPath
    # Read the target's ID, not the node's. Bind it to the preview so a
    # different persistent journal cannot replace the one just estimated.
    machine = None
    if path in roots:
        machine = run(["cat", "/etc/machine-id"], limit=64).removesuffix("\n")
        if not re.fullmatch(r"[0-9a-fA-F]{32}", machine) or not int(machine, 16):
            raise Unavailable
    return tuple(roots), machine


def _docker_engine(run, mounts):
    # Docker's own nested overlay mounts are expected. The store itself
    # and any ancestor must not be a bind to a different machine.
    stores = ["/var/lib/docker", "/var/lib/containerd", "/nonexistent"]
    if any(usage._external(path, mounts - {"/", "/run"}) for path in (*stores, "/run/docker.sock", "/var/run")):
        raise SharedPath
    if run(["realpath", "-m", *stores]).splitlines() != stores:
        raise SharedPath
    if run(["realpath", "-e", "/var/run/docker.sock"]).splitlines() != ["/run/docker.sock"]:
        raise SharedPath
    # No pre-existing credentials, contexts or user CLI plugins.
    run(["test", "!", "-e", "/nonexistent"], allow_empty=True)
    engine = run(_DOCKER + ["info", "--format", "{{.ID}} {{.DockerRootDir}}"]).strip()
    if not re.fullmatch(r"[a-zA-Z0-9:-]+ /var/lib/docker", engine):
        raise Unavailable
    return engine


def _guard(run, actions, kind):
    """One mount table per check, one probe per tool. Refuse only affected categories."""
    text = run(["cat", "/proc/self/mountinfo"], limit=2 * 1024 * 1024)
    usage._mounts(text)
    rows = [line.split() for line in text.splitlines()]
    if any(row[-4] != "-" for row in rows):
        raise Unavailable
    mounts = {row[4] for row in rows}
    boot = run(["cat", "/proc/sys/kernel/random/boot_id"]).strip()
    if not boot:
        raise Unavailable
    shared_run = False
    for row in rows:
        if row[4] == "/run":
            if row[3] != "/" or row[-3] != "tmpfs":
                shared_run = True
            if kind == "lxc":
                device = os.stat("/run").st_dev
                if row[2] == f"{os.major(device)}:{os.minor(device)}":
                    shared_run = True

    probes = {}
    ready, unavailable = {}, {}
    for action in actions:
        tool = _COMMANDS[action][0]
        if tool not in probes:
            try:
                if shared_run and action != "apt":
                    raise SharedPath
                run(["test", "-x", "/usr/bin/" + tool], allow_empty=True)
                if action == "apt":
                    _local_paths(run, mounts, ["/var/cache/apt", "/var/cache/apt/archives",
                                               "/var/cache/apt/archives/partial", "/var/lib/apt/lists",
                                               "/var/lib/apt/lists/partial"])
                    proof = None
                elif action == "journal":
                    proof = _journal_paths(run, kind, rows, mounts)
                else:
                    proof = _docker_engine(run, mounts)
                probes[tool] = (proof, None)
            except SharedPath:
                probes[tool] = (None, "shared")
            except Unavailable:
                probes[tool] = (None, "unsupported")
        proof, reason = probes[tool]
        if reason:
            unavailable[action] = reason
        else:
            ready[action] = (boot, proof)
    return ready, unavailable


# systemd journal-vacuum.c uses the archive head (microseconds, hex)
# lowered to the earliest available file timestamp, not just its mtime.
_ARCHIVE = re.compile(r"@(?:[0-9a-f]{32}-[0-9a-f]{16}-([0-9a-f]{16})\.journal|"
                      r"([0-9a-f]{16})-[0-9a-f]{16}\.journal~)\Z", re.I)


def _journal_estimate(run, proof):
    roots, machine = proof
    cutoff = int(run(["date", "+%s%6N"])) - 30 * 86400 * 1_000_000
    total = 0
    # Match sd-journal's local, default-namespace search. Both roots are
    # vacuumed directly. Under /run every valid machine ID is local.
    runtime_id = r"([0-9a-f]{32}|[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})"
    allowed = ["-iregex", _VOLATILE + "/" + runtime_id]
    if machine:
        allowed.extend(["-o", "-iname", machine, "-o", "-iname", str(UUID(machine))])
    # Prune unrelated directories before stat, including remote/ and ID.ns.
    files = run(["find", *roots, "-xdev", "-mindepth", "1", "-maxdepth", "2",
                 "-regextype", "posix-extended", "-type", "d", "!", "(", *allowed, ")", "-prune", "-o", "-type", "f",
                 "-name", "*@*.journal*", "-exec", "/usr/bin/stat",
                 r"--printf=%n\0%b %.6Z %.6X %.6Y %.6W\0", "{}", "+"], allow_empty=True)
    fields = files.split("\0")
    if fields.pop() or len(fields) % 2:
        raise Unavailable
    for name, metadata in zip(fields[::2], fields[1::2]):
        match = _ARCHIVE.search(name)
        if not match:
            continue
        blocks, *times = metadata.split()
        if len(times) != 4:
            raise Unavailable
        oldest = int(match[1] or match[2], 16)
        for stamp in times:
            seconds, _, fraction = stamp.partition(".")
            micros = int(seconds) * 1_000_000 + int(fraction.ljust(6, "0")[:6])
            if 0 < micros < oldest:
                oldest = micros
        if oldest < cutoff:
            total += int(blocks) * 512
    return total


def _estimate(run, action, proof):
    # Docker's system df includes tagged images and other cache entries that
    # these conservative commands will keep. Never promise that amount.
    try:
        if action == "apt":
            return int(run(["du", "-skx", "/var/cache/apt/archives"]).split()[0]) * 1024
        if action == "journal":
            return _journal_estimate(run, proof)
    except (Unavailable, ValueError, IndexError):
        return None
    return None


def cleanup(kind, vmid, body, actor, local_type, status):
    if not isinstance(body, dict) or set(body) - {"actions", "confirm"}:
        return {"error": "invalid"}
    actions = body.get("actions")
    if (not isinstance(actions, list) or not 1 <= len(actions) <= len(_COMMANDS)
            or any(not isinstance(a, str) or a not in _COMMANDS for a in actions)
            or len(set(actions)) != len(actions)):
        return {"error": "invalid"}
    confirming = "confirm" in body
    token = body.get("confirm")
    if confirming and (not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token)):
        return {"error": "invalid"}
    if kind == "host" and vmid == 0:
        pass
    elif kind in ("lxc", "qemu") and 100 <= vmid <= 999999999 and local_type(vmid) == kind:
        if status(vmid, kind) != "running":
            return {"error": "stopped"}
    else:
        return {"error": "target"}

    if not usage._scan_lock.acquire(blocking=False):
        return {"error": "busy"}
    try:
        now = time.monotonic()
        for key in list(_pending):
            if _pending[key][0] <= now:
                del _pending[key]
        target = (kind, vmid, actor)
        if confirming:
            entry = _pending.pop(token, None)
            if not entry or entry[1] != target or list(entry[3]) != actions:
                return {"error": "changed"}
        run = _reader(kind, vmid, now + (90 if confirming else 30))
        identity = _identity(kind, vmid)
        if confirming and identity != entry[2]:
            return {"error": "changed"}
        ready, unavailable = _guard(run, actions, kind)
        before = _free(run)
        if not confirming:
            estimates = {a: _estimate(run, a, proof) for a, (_, proof) in ready.items()}
            preview = {"before": before, "estimates": estimates, "unavailable": unavailable}
            if ready:
                token = secrets.token_hex(32)
                if len(_pending) >= 128:
                    del _pending[next(iter(_pending))]
                _pending[token] = (time.monotonic() + 120, target, identity, ready)
                preview["token"] = token
            return preview
        if ready != entry[3]:
            return {"error": "changed"}

        results = dict.fromkeys(actions, "skipped")
        reasons = {}
        for index, action in enumerate(actions):
            try:
                if index:
                    current, refused = _guard(run, [action], kind)
                    if current.get(action) != ready[action]:
                        reasons[action] = refused.get(action, "changed")
                        break
                if _identity(kind, vmid) != identity:
                    reasons[action] = "changed"
                    break
                results[action] = "unknown"
                run(_COMMANDS[action], seconds=18, discard=True)
                results[action] = "ok"
            except Locked:
                if not index:
                    return {"error": "locked"}
                reasons[action] = "locked"
                break
            except (OSError, Unavailable):
                if results[action] == "skipped":
                    reasons[action] = "unavailable"
                break
        for action in actions:
            if results[action] == "skipped":
                reasons.setdefault(action, "previous")
        try:
            after = _free(run) if _identity(kind, vmid) == identity else None
        except (OSError, Unavailable):
            after = None
        return {"before": before, "after": after, "results": results, "reasons": reasons}
    except Locked:
        return {"error": "locked"}
    except (OSError, Unavailable):
        return {"error": "unavailable"}
    finally:
        usage._scan_lock.release()
