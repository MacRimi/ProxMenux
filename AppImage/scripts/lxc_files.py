"""Guest file previews and explicit, bounded configuration edits in local LXCs."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time

import guest_exec
import pve_task_context
from oci_instance_info import OciStateError, check_plain_lxc
from native_app_discovery import OUTPUT_BYTES, ProbeError, bounded_run

_OCI_ROOT = Path("/usr/local/share/proxmenux/oci/instances")
_CONFIG = Path("/etc/pve/local/lxc")
_FILES = {
    "os": "/usr/lib/os-release",
    "hostname": "/etc/hostname",
    "hosts": "/etc/hosts",
    "resolvers": "/etc/resolv.conf",
    "timezone": "/etc/timezone",
    "debian": "/etc/debian_version",
    "alpine": "/etc/alpine-release",
    "locale": "/etc/locale.conf",
    "shells": "/etc/shells",
    "syslog": "/var/log/syslog",
    "messages": "/var/log/messages",
    "daemon": "/var/log/daemon.log",
    "kernel": "/var/log/kern.log",
    "apk": "/var/log/apk.log",
    "pacman": "/var/log/pacman.log",
    "aptterm": "/var/log/apt/term.log",
    "dpkg": "/var/log/dpkg.log",
    "apt": "/var/log/apt/history.log",
}

# The host never opens a guest path. Both operations use the same fixed
# checks inside the guest, including on each read after listing.
_CHECK = r"""
PATH=/usr/bin:/bin
export PATH
readable() {
    part=$1
    while [ -n "$part" ]; do
        [ ! -L "$part" ] || return 1
        part=${part%/*}
    done
    [ -f "$1" ] && [ -r "$1" ]
}
"""
_LIST = _CHECK + """
for file do
    if readable "$file"; then printf '%s\\n' "$file"; fi
done
"""
# Discover journal support without reading any messages until the admin selects it.
_SOURCES = _LIST + """
if [ -x /usr/bin/journalctl ] && { [ -d /run/log/journal ] || [ -d /var/log/journal ]; }; then
    echo journalctl
fi
if [ -x /usr/bin/python3 ]; then echo config-editor; fi
"""
JOURNAL = ["/usr/bin/journalctl", "--no-pager", "--quiet", "--output=json", "--lines=200",
            "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,UNIT,SYSLOG_IDENTIFIER,_TRANSPORT,_COMM"]
_SSH_LOGIN = re.compile(
    r"Accepted (?:password|publickey|keyboard-interactive(?:/pam)?|gssapi-with-mic|hostbased) "
    r"for \S+ from [0-9A-Fa-f:.]+(?:%[\w.-]+)? port [0-9]+ ssh2(?:: .+)?"
)
_SUDO_COMMAND = re.compile(
    r" *[^\s:;]+ +: (?:TTY=[^;\n]+ ; )?(?:CHROOT=[^;\n]+ ; )?PWD=[^;\n]+ ; USER=[^;\n]+ ; "
    r"(?:GROUP=[^;\n]+ ; )?(?:TSID=[^;\n]+ ; )?(?:ENV=.+ )?COMMAND=\S.*"
)
# Linux block request and buffer errors, as kernels since 4.9 write them. Match the complete MESSAGE, never a
# service label or a title such as "Disk I/O and errors".
_BLOCK_IO_ERROR = re.compile(
    r"(?:(?:blk_update_request|print_req_error): )?(?:I/O|critical medium) error, dev [A-Za-z0-9_.-]+, sector [0-9]+"
    r"(?: flags [0-9a-f]+| op 0x[0-9a-f]+:\([A-Z_]+\) flags 0x[0-9a-f]+ phys_seg [0-9]+ prio class [0-9]+)?"
    r"|Buffer I/O error on dev(?:ice)? [A-Za-z0-9_.-]+, logical block [0-9]+"
    r"(?:, (?:async page read|lost (?:sync|async) page write))?"
)
_READ = _CHECK + """
readable "$1" || exit 1
case "$1" in
    /var/log/*) exec tail -n 200 "$1" ;;
    *) exec head -n 200 "$1" ;;
esac
"""


class Unavailable(Exception):
    """No guest output or host paths in the error response."""


class BackupLocked(Unavailable):
    """Only the forwarding CLI retries an explicit backup lock."""


class JournalTooLarge(Unavailable):
    """The journal did not fit the bounded preview."""


def _plain(text):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "�", text)


def _journal_activity(entry, unit, message):
    # Guest-provided hints only. A syslog tag or copied message alone does
    # not identify the process. Do not extract users or command arguments.
    if entry.get("_TRANSPORT") != "syslog" or not isinstance(message, str):
        return None
    identifier = entry.get("SYSLOG_IDENTIFIER")
    process = entry.get("_COMM")
    # A socket with Accept=yes runs each connection in its own unit, sshd@....service.
    if (isinstance(unit, str) and re.fullmatch(r"sshd?(?:@.+)?\.service", unit) and process in ("sshd", "sshd-session", "sshd-auth")
            and identifier in ("sshd", process) and _SSH_LOGIN.fullmatch(message)):
        return "ssh"
    # sudo runs in any unit: a session, a desktop terminal, a console or a service.
    if process == identifier == "sudo" and _SUDO_COMMAND.fullmatch(message):
        return "sudo"
    return None


def journal_preview(output, vmid, *, vm=False):
    """Keep one visible line per record. Never expose raw journal metadata."""
    lines, journal, timestamps = [], [], []
    try:
        for record in output.removesuffix("\n").split("\n") if output else ():
            if len(lines) >= 200:
                raise Unavailable
            entry = json.loads(record)
            if not isinstance(entry, dict) or not entry:
                raise Unavailable
            # systemd itself logs changes to other units from init.scope.
            unit = entry.get("_SYSTEMD_UNIT")
            service = next((name for name in (unit, entry.get("UNIT"), entry.get("SYSLOG_IDENTIFIER"))
                            if isinstance(name, str) and name != "init.scope"
                            and re.fullmatch(r"[a-zA-Z0-9_.:@+\\-]{1,255}", name)), "")
            priority = entry.get("PRIORITY")
            if not isinstance(priority, str) or not re.fullmatch("[0-7]", priority):
                priority = ""
            stamp = entry.get("__REALTIME_TIMESTAMP")
            prefix = ""
            seconds = None
            if isinstance(stamp, str) and re.fullmatch("[0-9]{1,18}", stamp):
                seconds = int(stamp) // 1000000
                prefix = datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ ")
            # journalctl may return arrays or null for binary or oversized fields.
            message = entry.get("MESSAGE")
            body = _plain(message).replace("\n", r"\n") if isinstance(message, str) and message else "…"
            lines.append(prefix + (service + ": " if service else "") + body)
            journal.append({"service": service, "priority": priority})
            activity = _journal_activity(entry, unit, message)
            if activity:
                journal[-1]["activity"] = activity
            # A userspace logger can set its identifier to "kernel". Only mark
            # errors reported by the guest journal through the kernel transport.
            if (entry.get("_TRANSPORT") == "kernel" and priority in ("0", "1", "2", "3")
                    and isinstance(message, str) and _BLOCK_IO_ERROR.fullmatch(message)):
                journal[-1]["ioError"] = True
            timestamps.append(seconds)
        text = "\n".join(lines)
        if len(text.encode("utf-8")) > OUTPUT_BYTES:
            raise JournalTooLarge
    except (ValueError, OSError, OverflowError, RecursionError):
        raise Unavailable from None
    result = {"text": text, "journal": journal}
    tasks = pve_task_context.nearby(vmid, vm, timestamps)
    if tasks:
        result["pveTasks"] = tasks
    # Access events can be compared across guests even without a local task.
    for entry, seconds in zip(journal, timestamps):
        if seconds is not None and (tasks or "activity" in entry):
            entry["timestamp"] = seconds
    return result


def _instance(vmid):
    # A CT can be restarted or its ID reused between opening the tab and
    # selecting a file. Bind each read to the same live init and config.
    config = (_CONFIG / f"{vmid}.conf").read_bytes()
    # vzdump also takes and removes its own snapshot of the container.
    if re.search(rb"^lock:[ \t]*(?:backup|snapshot|snapshot-delete)[ \t]*$", config.split(b"\n[", 1)[0], re.M):
        raise BackupLocked
    if re.search(rb"^lock:", config, re.M):
        raise Unavailable
    running, pid = guest_exec.status(vmid, timeout=1)
    if not running or not pid.isdecimal() or int(pid) <= 1:
        raise Unavailable
    stat = Path(f"/proc/{pid}/stat").read_bytes()
    started = stat.rsplit(b") ", 1)[-1].split()[19]
    return hashlib.sha256(f"{vmid}:{pid}:".encode() + started + b":" + config).hexdigest()


# dpkg logs local wall time, so convert the server-validated archive timestamp
# inside the same guest. Never send a caller-supplied path, command or date.
# Status and configure lines would push older actions out of a plain tail.
_DPKG = _CHECK + """
date -d "@$2" '+%F %T' || exit 1
date '+%F %T' || exit 1
readable "$1" || exit 1
{ grep -a -E '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8} (install|upgrade|remove|purge) ' "$1" ||
    [ $? -eq 1 ] || echo '!'; } | tail -n 200
"""
_ACTION = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (install|upgrade|remove|purge) "
                     r"([a-z0-9][a-z0-9+.-]{0,254}(?::[a-z0-9-]{1,32})?) ", re.ASCII)


def dpkg_command(timestamp, *, vm=False):
    # Proxmox identifies a Linux VM, not its distribution. Never source guest files.
    check = """
release=$(PATH=/usr/bin:/bin grep '^ID=' /etc/os-release) || exit 1
case "$release" in
    ID=debian|ID=ubuntu|'ID="debian"'|'ID="ubuntu"') ;;
    *) exit 1 ;;
esac
""" if vm else ""
    return ["/bin/sh", "-c", check + _DPKG, "read", _FILES["dpkg"], str(timestamp)]


def dpkg_actions(output):
    """Return bounded action records, never raw log text or versions."""
    if "\x00" in output or len(output.encode()) > OUTPUT_BYTES:
        raise Unavailable
    start, end, *lines = output.splitlines()
    if (len(lines) > 200 or "!" in lines
            or not all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8}", s) for s in (start, end)) or
            datetime.fromisoformat(start) > datetime.fromisoformat(end)):
        raise Unavailable
    events = []
    for line in lines:
        match = _ACTION.match(line)
        if match and start < match[1] <= end:
            datetime.fromisoformat(match[1])
            events.append({"time": match[1], "action": match[2], "package": match[3]})
    return events


def dpkg_since(vmid, config, timestamp):
    try:
        instance = _instance(vmid)
        if (_CONFIG / f"{vmid}.conf").read_text(encoding="utf-8") != config:
            raise Unavailable
        output = bounded_run([guest_exec.LXC_ATTACH, "-n", str(vmid), "--clear-env", "--",
                              *dpkg_command(timestamp)],
                             time.monotonic() + 3, output_bytes=OUTPUT_BYTES)
        if _instance(vmid) != instance:
            raise Unavailable
        return dpkg_actions(output)
    except (OSError, ProbeError, IndexError, ValueError):
        raise Unavailable from None


def preview(vmid, key=None, instance=None):
    """List allowed sources or read one by key. No caller-supplied path or command."""
    if not 100 <= vmid <= 999999999 or (key not in (None, "journal") and key not in _FILES):
        raise ValueError
    if (key is None) != (instance is None):
        raise ValueError
    try:
        current = _instance(vmid)
        if key is not None and instance != current:
            raise Unavailable
        if key is None:
            command = ["/bin/sh", "-c", _SOURCES, "list", *_FILES.values()]
        elif key == "journal":
            command = JOURNAL
        else:
            command = ["/bin/sh", "-c", _READ, "read", _FILES[key]]
        output = bounded_run([guest_exec.LXC_ATTACH, "-n", str(vmid), "--clear-env",
                              "--", *command], time.monotonic() + 3,
                             # JSON includes mandatory cursor, boot and sequence fields
                             # even with --output-fields. Keep the preview at 64 KiB.
                             output_bytes=192 * 1024 if key == "journal" else OUTPUT_BYTES)
        if _instance(vmid) != current or "\x00" in output:
            raise Unavailable
    except ProbeError as error:
        if key == "journal" and error.args == ("output_limit",):
            raise JournalTooLarge from None
        raise Unavailable from None
    except (OSError, IndexError):
        raise Unavailable from None

    if key is None:
        present = set(output.splitlines())
        sources = [
            {"key": name, "path": path} for name, path in _FILES.items() if path in present
        ]
        if "journalctl" in present:
            sources.append({"key": "journal", "path": "journalctl"})
        listing = {"instance": current, "files": sources}
        if "config-editor" in present and _editable(vmid):
            listing["configEditor"] = True
            # Hide snapshots predating this VMID's current owner. This is
            # only a display filter. Every read checks archived PVE metadata.
            import guest_backup_archives as archives
            try:
                meta, _ = archives._settings((_CONFIG / f"{vmid}.conf").read_text())
                listing["created"] = int(meta["ctime"])
            except (OSError, KeyError, ValueError, archives.BackupArchiveError):
                pass
        return listing
    if key == "journal":
        return journal_preview(output, vmid)
    # dpkg output in apt/term.log ends lines with CRLF.
    return {"text": _plain(output.replace("\r\n", "\n")).rstrip("\n")}


# Both fixed helpers run inside the guest. Only the editor contains write
# operations. Paths and contents are sent on stdin, never in the command.
_FILE_BROWSER = r"""
import fcntl, hashlib, json, os, re, secrets, stat, sys

def check(ok):
    if not ok:
        raise ValueError()

def mount(fd):
    with open('/proc/self/fdinfo/%d' % fd) as info:
        return next(line for line in info if line.startswith('mnt_id:'))

def directory(parent, name):
    fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    s = os.fstat(fd)
    try:
        check(mount(fd) == root_mount)
        if editing:
            check(s.st_uid == 0 and not s.st_mode & 0o022)
    except (OSError, ValueError):
        os.close(fd)
        raise
    return fd

def locate(parent):
    folder = os.dup(root)
    for part in parent.split('/')[1:]:
        try:
            child = directory(folder, part)
        finally:
            os.close(folder)
        folder = child
    return folder

def search(folder):
    # The same allowlist and readers as the editor and log viewer. No grep,
    # regular expressions from the request, or file contents in the response.
    import time
    until = time.monotonic() + 2
    query = data['query'].casefold()
    names = data['mode'] == 'name'
    matches = []
    remaining, budget, partial = 4096, 8 * 1024 * 1024, False

    def visit(parent, prefix, depth):
        nonlocal remaining, budget, partial
        with os.scandir(parent) as entries:
            for entry in entries:
                if remaining <= 0 or time.monotonic() >= until or len(matches) >= 100:
                    return False
                remaining -= 1
                name = entry.name
                if not re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}', name):
                    continue
                full = prefix + '/' + name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if depth >= 11:
                            partial = True
                            continue
                        child = directory(parent, name)
                        try:
                            if not visit(child, full, depth + 1):
                                return False
                        finally:
                            os.close(child)
                        continue
                    if not name.endswith(suffixes) or (names and query not in name.casefold()):
                        continue
                    ref = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
                    try:
                        regular(ref)
                        if names:
                            matches.append(dict(path=full))
                            continue
                        budget -= min(os.fstat(ref).st_size, 65537)
                        if budget < 0:
                            return False
                        fd = os.open('/proc/self/fd/%d' % ref, os.O_RDONLY | os.O_NONBLOCK)
                        try:
                            text = (load(fd) if editing else log_window(prefix, name, fd))['text']
                        finally:
                            os.close(fd)
                    finally:
                        os.close(ref)
                    for number, line in enumerate(text.split('\n'), 1):
                        if query in line.casefold():
                            matches.append(dict(path=full, line=number))
                            break
                except (OSError, ValueError):
                    partial = True
        return True

    complete = visit(folder, path, path.count('/') - (1 if editing else 2))
    return dict(matches=matches, truncated=not complete or partial)

def handle():
    folder = locate(path if action in ('list', 'search') else os.path.dirname(path))
    if action == 'search':
        return search(folder)
    if action == 'list':
        rows = []
        with os.scandir(folder) as entries:
            for index, entry in enumerate(entries):
                check(index < 2048)
                name = entry.name
                if not re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}', name):
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                if not is_dir and not name.endswith(suffixes):
                    continue
                try:
                    if is_dir:
                        os.close(directory(folder, name))
                    else:
                        fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=folder)
                        try:
                            regular(fd)
                        finally:
                            os.close(fd)
                    rows.append(dict(name=name, directory=is_dir))
                except (OSError, ValueError):
                    continue
        return dict(entries=rows)
    name = os.path.basename(path)
    entry = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=folder)
    regular(entry)
    fd = os.open("/proc/self/fd/%d" % entry, os.O_RDONLY | os.O_NONBLOCK)
    return read_file(folder, name, fd)

flags = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY
data = json.load(sys.stdin)
check(os.stat('/proc/self/ns/pid').st_ino == data['namespace'])
path, action = data['path'], data['action']
root = os.open('/', os.O_DIRECTORY)
root_mount = mount(root)
"""

_LOG_READER = _FILE_BROWSER + r"""
editing = False
suffixes = ('.log',)
check(action in ('list', 'read', 'search'))

def regular(fd):
    s = os.fstat(fd)
    check(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and mount(fd) == root_mount)

def read_file(folder, name, fd):
    return log_window(os.path.dirname(path), name, fd)

def log_window(prefix, name, fd):
    # A busy service may append while we read. Take a single bounded window
    # ending at the observed size, discarding a partial first line.
    s = os.fstat(fd)
    offset = max(0, s.st_size - 65537)
    body = os.pread(fd, s.st_size - offset, offset)
    check(len(body) == s.st_size - offset)
    if len(body) > 65536:
        _, separator, body = body.partition(b'\n')
        check(separator and body)
    # Rotation may replace the whole directory or truncate the same inode.
    parent = locate(prefix)
    try:
        fresh = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
        try:
            regular(fresh)
            current = os.fstat(fresh)
        finally:
            os.close(fresh)
    finally:
        os.close(parent)
    check(os.path.samestat(s, current) and current.st_size >= s.st_size)
    body = body.replace(b'\r\n', b'\n')
    check(b'\0' not in body)
    lines = (body[:-1] if body.endswith(b'\n') else body).split(b'\n')
    return dict(text=b'\n'.join(lines[-200:]).decode('utf-8'))

print(json.dumps(handle(), ensure_ascii=True))
"""

_CONFIG_EDITOR = _FILE_BROWSER + r"""
editing = True
suffixes = ('.conf', '.cfg', '.ini', '.toml')

def regular(fd):
    s = os.fstat(fd)
    check(stat.S_ISREG(s.st_mode) and not s.st_mode & 0o7133 and s.st_uid == 0
          and s.st_nlink == 1 and s.st_size <= 65536 and mount(fd) == root_mount)

def load(fd):
    regular(fd)
    check(not os.listxattr(fd))
    s = os.fstat(fd)
    body = os.pread(fd, 65537, 0)
    check(len(body) == s.st_size and not re.search(b'[\x00-\x08\x0b-\x1f\x7f]', body))
    text = body.decode('utf-8')
    check(not re.search('[\x80-\x9f\u202a-\u202e\u2066-\u2069]', text))
    identity = (path, s.st_dev, s.st_ino, s.st_mtime_ns, s.st_ctime_ns, s.st_mode, s.st_gid)
    return dict(text=text, revision=hashlib.sha256(repr(identity).encode() + body).hexdigest())

def create(folder, name, body, original=None):
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=folder)
    with os.fdopen(fd, 'wb') as stream:
        check(not os.listxattr(fd))
        stream.write(body.encode('utf-8'))
        stream.flush()
        if original is not None:
            os.fchown(fd, 0, original.st_gid)
            os.fchmod(fd, stat.S_IMODE(original.st_mode))
        os.fsync(fd)

def prefix():
    # Earlier random names cannot be mapped back to a path safely.
    return 'pmx-' + hashlib.sha256(path.encode()).hexdigest()[:32] + '-'

def versions():
    home = directory(root, 'root')
    start = prefix()
    rows = []
    with os.scandir(home) as entries:
        for index, entry in enumerate(entries):
            check(index < 4096)
            if not re.fullmatch(start + '[a-f0-9]{24}-[a-f0-9]{64}[.]bak', entry.name):
                continue
            s = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(s.st_mode) and s.st_uid == 0 and stat.S_IMODE(s.st_mode) == 0o600 and s.st_nlink == 1:
                rows.append((s.st_mtime_ns, entry.name[len(start):-4]))
    return dict(versions=[dict(id=key, time=stamp // 1000000)
                          for stamp, key in sorted(rows, reverse=True)[:10]])

def digest(salt, text):
    return hashlib.sha256((prefix() + salt + text).encode()).hexdigest()

def previous():
    home = directory(root, 'root')
    key = data['version']
    entry = os.open(prefix() + key + '.bak', os.O_PATH | os.O_NOFOLLOW, dir_fd=home)
    regular(entry)
    check(stat.S_IMODE(os.fstat(entry).st_mode) == 0o600)
    result = load(os.open("/proc/self/fd/%d" % entry, os.O_RDONLY | os.O_NONBLOCK))
    check(digest(key[:24], result['text']) == key[25:])
    return result

def save(folder, name, fd, before):
    check(before['revision'] == data['revision'])
    if before['text'] == data['text']:
        return before
    home = directory(root, 'root')
    salt = secrets.token_hex(12)
    backup = prefix() + salt + '-' + digest(salt, before['text']) + '.bak'
    create(home, backup, before['text'])
    os.fsync(home)
    tmp = '.pmx-' + secrets.token_hex(12)
    try:
        create(folder, tmp, data['text'], os.fstat(fd))
        # Verify the original and the path again immediately before atomic replacement.
        check(load(fd) == before and os.path.samestat(os.fstat(fd), os.stat(path, follow_symlinks=False)))
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
    finally:
        try:
            os.unlink(tmp, dir_fd=folder)
        except FileNotFoundError:
            pass
    return dict(load(os.open(name, flags, dir_fd=folder)), backup='/root/' + backup)

def read_file(folder, name, fd):
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    before = load(fd)
    if action == 'history':
        return versions()
    if action == 'previous':
        return previous()
    return before if action == 'read' else save(folder, name, fd, before)

print(json.dumps(handle(), ensure_ascii=True))
"""


# Reuse PVE's native PBS namespace, fingerprint and encryption handling.
# Only stream a regular file. Do not mount the archive or unpack it on the host.
_PBS_CLIENT = r"""
use strict;
use warnings;
use PVE::Storage;
use PVE::PBSClient;
use JSON::PP qw(decode_json);
use MIME::Base64 qw(decode_base64);
my ($store, $volume, $file) = @{decode_json(<STDIN>)};
my $cfg = PVE::Storage::config();
my $scfg = PVE::Storage::storage_config($cfg, $store);
die unless $scfg->{type} eq 'pbs';
my (undef, $snap) = PVE::Storage::parse_volname($cfg, $volume);
my $client = PVE::PBSClient->new($scfg, $store);
my $path = "/root.pxar.didx$file";
"""

_PBS_LIST = _PBS_CLIENT + r"""
my $rows = $client->file_restore_list($snap, $path, 0, {timeout => 10});
print JSON::PP::encode_json($rows);
"""

_PBS_FILE = _PBS_CLIENT + r"""
(my $dir = $path) =~ s!/[^/]+$!!;
my $rows = $client->file_restore_list($snap, $dir, 0, {timeout => 10});
# Split archives are requested as root.pxar.didx and listed as root.mpxar.didx.
my @matches = grep { decode_base64($_->{filepath}) =~ m!\Aroot\.m?pxar\.didx\Q$file\E\z! } @$rows;
die unless @matches == 1 && $matches[0]->{type} eq 'f';
my $size = $matches[0]->{size};
die unless defined($size) && $size =~ /\A[0-9]+\z/ && $size <= 65536;
# The client writes diagnostics on stdout and opens its output path separately.
# Give it a duplicate of the bounded pipe and route diagnostics to stderr.
print "$size\n";
open my $out, '>&', \*STDOUT or die;
open STDOUT, '>&', \*STDERR or die;
$client->file_restore_extract('/proc/self/fd/' . fileno($out), $snap, $path, 0, 0);
"""


def _pbs_store(vmid, volume):
    import guest_backup_archives as archives

    store = volume.partition(":")[0]
    if (not archives.STORAGE_RE.fullmatch(store) or not re.fullmatch(
            rf"backup/ct/{vmid}/[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}Z",
            volume.partition(":")[2])):
        raise ValueError
    return store


def _pbs_read(store, volume, path, *, directory=False):
    import os

    script = _PBS_LIST if directory else _PBS_FILE
    with os.fdopen(os.memfd_create("pbs-config"), "w+b") as source:
        source.write(json.dumps([store, volume, path]).encode())
        source.seek(0)
        output = bounded_run(["/usr/bin/perl", "-e", script], time.monotonic() + 25,
                             max_seconds=25, output_bytes=OUTPUT_BYTES + 1024, stdin=source)
    if directory:
        return json.loads(output)
    size, sep, text = output.partition("\n")
    length = len(text.encode())
    if not sep or size != str(length) or length > OUTPUT_BYTES or _plain(text) != text:
        raise Unavailable
    return text


def _pbs_preview(vmid, data):
    import guest_backup_archives as archives

    if set(data) != {"action", "instance", "path", "volid"} or not isinstance(data["volid"], str):
        raise ValueError
    volume = data["volid"]
    store = _pbs_store(vmid, volume)
    # The editor validates /etc paths, the live instance and file safety.
    request = dict(action="read", instance=data["instance"], path=data["path"])
    before = config_file(vmid, request)
    try:
        archives._checked_settings(vmid, "lxc", store, volume, for_restore=True)
        text = _pbs_read(store, volume, data["path"])
    except (OSError, ValueError, ProbeError, archives.BackupArchiveError):
        raise Unavailable from None
    if config_file(vmid, request) != before:
        raise Unavailable
    return {"text": text}


def _editable(vmid):
    """Offer the editor only on regular unprivileged containers. Recheck on every request."""
    try:
        config = (_CONFIG / f"{vmid}.conf").read_text().split("\n[", 1)[0]
        check_plain_lxc(config, _OCI_ROOT / str(vmid), time.monotonic() + 1)
        if (not re.search(r"^unprivileged: 1$", config, re.M)
                or re.search(r"^(?:ostype: unmanaged|lxc\.init\.cmd:|lxc\.idmap:)", config, re.M)):
            return False
        return True
    except (OSError, OciStateError, ValueError):
        return False


def _search(vmid, data, *, logs):
    root = "/var/log" if logs else "/etc"
    if (not 100 <= vmid <= 999999999 or set(data) != {"instance", "action", "path", "mode", "query"}
            or not all(isinstance(v, str) for v in data.values())
            or not re.fullmatch(root + r"(?:/[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}){0,11}", data["path"])
            or data["mode"] not in ("name", "content") or not data["query"].strip()
            or len(data["query"]) > 128 or not data["query"].isprintable()):
        raise ValueError
    return _guest_file(vmid, data, logs=logs)


def _search_result(data, result, *, logs):
    rows = result.get("matches")
    if not isinstance(rows, list) or len(rows) > 100 or type(result.get("truncated")) is not bool:
        raise Unavailable
    prefix = data["path"] + "/"
    content = data["mode"] == "content"
    seen = set()
    for row in rows:
        path = row.get("path") if isinstance(row, dict) else None
        if (not isinstance(path, str) or not path.startswith(prefix) or path in seen
                or path.count("/") > (14 if logs else 13)
                or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}(?:/[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127})*",
                                    path[len(prefix):])
                or not path.endswith((".log",) if logs else (".conf", ".cfg", ".ini", ".toml"))
                or set(row) != ({"path", "line"} if content else {"path"})
                or content and (type(row["line"]) is not int or not 1 <= row["line"] <= (200 if logs else 65536))):
            raise Unavailable
        seen.add(path)
    return {"matches": rows, "truncated": result["truncated"]}


def config_file(vmid, data):
    """Signed-in admins can edit plain UTF-8 configuration on an unprivileged CT."""
    if not isinstance(data, dict) or not 100 <= vmid <= 999999999:
        raise ValueError
    if data.get("action") == "search":
        return _search(vmid, data, logs=False)
    if data.get("action") == "pbs":
        return _pbs_preview(vmid, data)
    action, path = data.get("action"), data.get("path")
    fields = {"instance", "action", "path"}
    if action == "save":
        fields.update(("revision", "text"))
    if action == "previous":
        fields.add("version")
        if not isinstance(data.get("version"), str) or not re.fullmatch("[a-f0-9]{24}-[a-f0-9]{64}", data["version"]):
            raise ValueError
    if (action not in ("list", "read", "save", "history", "previous") or set(data) != fields
            or not all(isinstance(v, str) for v in data.values())
            or not re.fullmatch(r"/etc(?:/[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}){0,12}", path)
            or action != "list" and not path.endswith((".conf", ".cfg", ".ini", ".toml"))):
        raise ValueError
    if action == "save" and (not re.fullmatch("[a-f0-9]{64}", data["revision"])
                             or _plain(data["text"]) != data["text"]
                             or len(data["text"].encode()) > OUTPUT_BYTES):
        raise ValueError
    return _guest_file(vmid, data, logs=False)


def log_file(vmid, data):
    """Browse service logs on demand. No drafts, backups or writes."""
    if isinstance(data, dict) and data.get("action") == "search":
        return _search(vmid, data, logs=True)
    if (not isinstance(data, dict) or not 100 <= vmid <= 999999999
            or set(data) != {"instance", "action", "path"}
            or not all(isinstance(v, str) for v in data.values())
            or data["action"] not in ("list", "read")
            or not re.fullmatch(r"/var/log(?:/[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}){0,12}", data["path"])
            or data["action"] == "list" and data["path"].count("/") >= 14
            or data["action"] == "read" and not data["path"].endswith(".log")):
        raise ValueError
    return _guest_file(vmid, data, logs=True)


def _guest_file(vmid, data, *, logs):
    import os
    action = data["action"]
    helper = _LOG_READER if logs else _CONFIG_EDITOR
    try:
        instance = data["instance"]
        if _instance(vmid) != instance:
            raise Unavailable
        if not _editable(vmid):
            raise Unavailable
        running, pid = guest_exec.status(vmid, timeout=1)
        if not running or not pid.isdecimal():
            raise Unavailable
        namespace = Path(f"/proc/{pid}/ns/pid").stat().st_ino
        if _instance(vmid) != instance:
            raise Unavailable
        # A read-only anonymous input file avoids both argv exposure and pipe stalls.
        with os.fdopen(os.memfd_create("guest-file"), "wb") as stream:
            stream.write(json.dumps(dict(data, namespace=namespace)).encode())
            stream.flush()
            with open(f"/proc/self/fd/{stream.fileno()}", "rb") as source:
                output = bounded_run([guest_exec.LXC_ATTACH, "-n", str(vmid), "--clear-env", "--",
                                      "/usr/bin/python3", "-ISB", "-c", helper],
                                     time.monotonic() + 5, max_seconds=5,
                                     output_bytes=450000, stdin=source)
        if _instance(vmid) != instance:
            raise Unavailable
        result = json.loads(output)
        if not isinstance(result, dict):
            raise Unavailable
        if action == "search":
            return _search_result(data, result, logs=logs)
        if action == "list":
            entries = result.get("entries")
            if not isinstance(entries, list) or len(entries) > 2048:
                raise Unavailable
            if not all(isinstance(e, dict) and isinstance(e.get("directory"), bool)
                       and isinstance(e.get("name"), str)
                       and (not logs or e["directory"] or e["name"].endswith(".log"))
                       and re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}", e["name"]) for e in entries):
                raise Unavailable
            if logs and data["path"].count("/") == 13:
                entries = [e for e in entries if not e["directory"]]
            return {"entries": [{"name": e["name"], "directory": e["directory"]} for e in entries]}
        if logs:
            text = result.get("text")
            if (not isinstance(text, str) or "\x00" in text or text.count("\n") >= 200
                    or len(text.encode()) > OUTPUT_BYTES):
                raise Unavailable
            # A replaced control character takes more bytes: only the text read is limited.
            return {"text": _plain(text)}
        if action == "history":
            versions = result.get("versions")
            if not isinstance(versions, list) or len(versions) > 10 or not all(
                isinstance(row, dict) and isinstance(row.get("id"), str)
                and re.fullmatch("[a-f0-9]{24}-[a-f0-9]{64}", row["id"])
                and type(row.get("time")) is int and 0 <= row["time"] <= 8640000000000000
                for row in versions
            ):
                raise Unavailable
            return {"versions": [{"id": row["id"], "time": row["time"]} for row in versions]}
        text, rev = result.get("text"), result.get("revision")
        if (not isinstance(text, str) or not isinstance(rev, str) or _plain(text) != text
                or len(text.encode()) > OUTPUT_BYTES or not re.fullmatch("[a-f0-9]{64}", rev)):
            raise Unavailable
        response = {"text": text, "revision": rev}
        if action == "save":
            if text != data["text"]:
                raise Unavailable
            backup = result.get("backup")
            if rev != data["revision"]:
                if not isinstance(backup, str) or not re.fullmatch(r"/root/pmx-[0-9a-f]{32}-[0-9a-f]{24}-[0-9a-f]{64}\.bak", backup):
                    raise Unavailable
                response["backup"] = backup
        return response
    except (OSError, ProbeError, ValueError, IndexError, RecursionError):
        raise Unavailable from None
