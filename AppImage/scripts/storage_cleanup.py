"""Explicit, single-target maintenance after a short-lived, read-only preview."""
import hashlib
import os
from pathlib import Path
import re
import secrets
import time

import storage_usage as usage
from storage_usage import Unavailable

# No user-supplied paths, retention flags, Docker contexts or shell commands.
_DOCKER = ["docker", "--host=unix:///var/run/docker.sock"]
_COMMANDS = {
    "apt": ["apt-get", "-o", "Dir::Cache=/var/cache/apt", "-o", "Dir::Cache::archives=archives/", "clean"],
    "journal": ["journalctl", "--vacuum-time=30d"],
    "images": [*_DOCKER, "image", "prune", "--force"],
    "builder": [*_DOCKER, "builder", "prune", "--force"],
}
_PATHS = {"apt": "/var/cache/apt", "journal": "/var/log/journal"}
_pending = {}


def _identity(kind, vmid):
    if kind == "host":
        return None
    directory = "lxc" if kind == "lxc" else "qemu-server"
    config = Path(f"/etc/pve/{directory}/{vmid}.conf").read_bytes()
    if any(line.startswith((b"lock:", b"template: 1")) for line in config.splitlines()):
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
    def run(argv, seconds=4, limit=256 * 1024, *, allow_empty=False):
        end = min(deadline, time.monotonic() + seconds)
        if end - time.monotonic() < 2:
            raise Unavailable
        # A guest may set its own DOCKER_HOST, BUILDKIT_HOST or APT_CONFIG.
        args = ["env", "-i", "PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL=C",
                "DOCKER_CONFIG=/dev/null", "/usr/bin/" + argv[0], *argv[1:]]
        if kind == "qemu":
            return usage._vm_exec(vmid, args, end, limit, allow_empty=allow_empty)
        return usage._run(vmid, ["/usr/bin/" + args[0], *args[1:]], end, limit)
    return run


def _free(run):
    text = run(["df", "-Pk", "/"])
    usage._df(text)
    for row in reversed(text.splitlines()):
        fields = row.split()
        if len(fields) >= 6 and fields[-1] == "/" and re.fullmatch(r"-?[0-9]{1,16}", fields[-3]):
            return int(fields[-3]) * 1024
    raise Unavailable


def _guard(run, actions, kind):
    """Fail closed on shared paths. Keep individual mounts, even below /run."""
    text = run(["cat", "/proc/self/mountinfo"], limit=2 * 1024 * 1024)
    usage._mounts(text)
    mounts = {row.split()[4] for row in text.splitlines()}
    if any(a != "apt" for a in actions):
        # A bind of the entire host /run still looks like a tmpfs inside LXC.
        for line in text.splitlines():
            fields = line.split()
            if fields[4] != "/run":
                continue
            if fields[3] != "/" or " - tmpfs " not in line:
                raise Unavailable
            if kind == "lxc":
                device = os.stat("/run").st_dev
                if fields[2] == f"{os.major(device)}:{os.minor(device)}":
                    raise Unavailable
    for tool in sorted({_COMMANDS[a][0] for a in actions}):
        run(["test", "-x", "/usr/bin/" + tool], allow_empty=True)
    paths = {_PATHS[a] for a in actions if a in _PATHS}
    if "apt" in actions:
        paths.update(("/var/cache/apt/archives", "/var/cache/apt/archives/partial"))
    if "journal" in actions:
        paths.add("/run/log/journal")
    if "images" in actions or "builder" in actions:
        for directory in ("/var/lib/docker", "/var/lib/containerd", "/run/docker.sock"):
            if any(m not in ("/", "/run") and (m == directory or directory.startswith(m + "/")) for m in mounts):
                raise Unavailable
            if directory != "/run/docker.sock" and run(["realpath", "-m", directory]).strip() != directory:
                raise Unavailable
    for path in sorted(paths):
        if any(m != "/run" and (path == m or path.startswith(m + "/") or m.startswith(path + "/"))
               for m in mounts):
            raise Unavailable
        if run(["realpath", "-m", path]).strip() != path:
            raise Unavailable
    engine = None
    if "images" in actions or "builder" in actions:
        sock = run(["realpath", "-e", "/var/run/docker.sock"]).strip()
        if sock != "/run/docker.sock" or sock in mounts or "/var/run" in mounts:
            raise Unavailable
        engine = run(_DOCKER + ["info", "--format", "{{.ID}} {{.DockerRootDir}}"]).strip()
        if not re.fullmatch(r"[a-zA-Z0-9:-]+ /var/lib/docker", engine):
            raise Unavailable
    boot = run(["cat", "/proc/sys/kernel/random/boot_id"]).strip()
    if not boot:
        raise Unavailable
    return boot, engine


def _estimate(run, action):
    # Docker's system df includes tagged images and other cache entries that
    # these conservative commands will keep. Never promise that amount.
    if action in ("images", "builder"):
        return None
    try:
        if action == "apt":
            return int(run(["du", "-skx", "/var/cache/apt/archives"]).split()[0]) * 1024
        blocks = run(["find", "/var/log/journal", "-xdev", "-type", "f", "-name",
                      "*@*.journal", "-mtime", "+30", "-printf", "%b\\n"])
        return sum(int(line) * 512 for line in blocks.splitlines())
    except (Unavailable, ValueError, IndexError):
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
        binding = (kind, vmid, actor, tuple(actions))
        if confirming:
            entry = _pending.pop(token, None)
            if not entry or entry[1] != binding:
                return {"error": "changed"}
        run = _reader(kind, vmid, now + (90 if confirming else 25))
        identity = _identity(kind, vmid)
        if confirming and identity != entry[2]:
            return {"error": "changed"}
        try:
            guard = _guard(run, actions, kind)
        except Unavailable:
            return {"error": "changed" if confirming else "unsupported"}
        before = _free(run)
        if not confirming:
            estimates = {a: _estimate(run, a) for a in actions}
            token = secrets.token_hex(32)
            if len(_pending) >= 128:
                del _pending[next(iter(_pending))]
            _pending[token] = (time.monotonic() + 120, binding, identity, guard)
            return {"token": token, "before": before, "estimates": estimates}
        if guard != entry[3]:
            return {"error": "changed"}
        results = dict.fromkeys(actions, "skipped")
        for index, action in enumerate(actions):
            try:
                if index:
                    boot, engine = _guard(run, [action], kind)
                    if boot != guard[0] or (engine and engine != guard[1]):
                        break
                if _identity(kind, vmid) != identity:
                    break
                results[action] = "unknown"
                run(_COMMANDS[action], seconds=18, allow_empty=True)
                results[action] = "ok"
            except (OSError, Unavailable):
                break
        try:
            after = _free(run) if _identity(kind, vmid) == identity else None
        except (OSError, Unavailable):
            after = None
        return {"before": before, "after": after, "results": results}
    except (OSError, Unavailable):
        return {"error": "unavailable"}
    finally:
        usage._scan_lock.release()
