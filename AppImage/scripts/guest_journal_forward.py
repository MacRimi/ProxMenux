"""One explicitly selected local guest, one destination, foreground only."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import stat
import http.client
import json
import os
import socket
import ssl
import sys
import time
from urllib.parse import urlsplit

import lxc_files
import vm_journal


def endpoint(origin, ca):
    url = urlsplit(origin)
    if (not url.hostname or url.username is not None or url.password is not None
            or url.path not in ("", "/") or url.query or url.fragment or url.port == 0
            or any(ord(char) <= 32 or ord(char) == 127 for char in origin)):
        raise ValueError
    if url.scheme == "https":
        return http.client.HTTPSConnection(url.hostname, url.port, timeout=8,
                                           context=ssl.create_default_context(cafile=ca))
    if url.scheme == "http" and url.hostname in ("127.0.0.1", "::1") and not ca:
        return http.client.HTTPConnection(url.hostname, url.port, timeout=8)
    raise ValueError


def push(connection, guest, rows):
    # Use ingestion time. The original guest timestamp remains in the line.
    now = time.time_ns()
    body = {"streams": [{"stream": {"job": "proxmenux", "guest": guest, "node": socket.gethostname()},
                         "values": [[str(now + i), line] for i, (_, line) in enumerate(rows)]}]}
    try:
        connection.request("POST", "/loki/api/v1/push", json.dumps(body).encode(),
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 204:
            raise OSError("Loki rejected batch")
    finally:
        connection.close()


# Keep guest events out of /dev/log. Monitor and other host tools would
# otherwise process a guest login or service failure as a local event.
SYSLOG_SOCKET = Path("/run/proxmenux-guest.sock")


def syslog(guest, rows):
    info = SYSLOG_SOCKET.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
        raise OSError("Expected a dedicated syslog socket owned by root")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.connect(str(SYSLOG_SOCKET))
        for priority, line in rows:
            level = int(priority) if priority else 6
            sock.send(f"<{16 * 8 + level}>proxmenux-guest: {guest} {line}".encode())


def sample(source, args, instance):
    # Retry the same selection, never relist or reset the window on resume.
    deadline = None
    while True:
        try:
            data = source.preview(args.vmid, "journal", instance)
            break
        except lxc_files.BackupLocked:
            if not args.follow:
                raise
            if deadline is None:
                deadline = time.monotonic() + 300
                print("Backup in progress. Waiting up to five minutes.", file=sys.stderr, flush=True)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(10, remaining))
    lines = data["text"].split("\n") if data["text"] else []
    return [(entry["service"], entry["priority"], line)
            for entry, line in zip(data["journal"], lines, strict=True)]


def delta(before, after):
    # Both snapshots have at most 200 lines. Do not silently replay a
    # completely disjoint window after rotation or an excessive log rate.
    if not before:
        return after
    for overlap in range(min(len(before), len(after)), 0, -1):
        if before[-overlap:] == after[:overlap]:
            return after[overlap:]
    raise ValueError("Journal window lost")


ARCHIVE = Path("/var/lib/proxmenux-guest-journals")
MAX_BYTES = 16 * 1024 * 1024


def retain(guest, instance=None, rows=(), days=0):
    """Prune on every poll, even when no new lines match the filter."""
    db = ARCHIVE / (guest + ".sqlite")
    if not rows and not os.path.lexists(db):
        return
    ARCHIVE.mkdir(mode=0o700, exist_ok=True)
    info = ARCHIVE.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise OSError
    fd = os.open(db, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise OSError
    finally:
        os.close(fd)
    now = int(time.time())
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS batches (
            id INTEGER PRIMARY KEY, instance TEXT NOT NULL, collected INTEGER NOT NULL,
            expires INTEGER NOT NULL, payload BLOB NOT NULL)""")
        conn.execute("CREATE INDEX IF NOT EXISTS batches_expiry ON batches(expires)")
        conn.execute("DELETE FROM batches WHERE expires <= ?", (now,))
        if rows:
            payload = json.dumps(rows, ensure_ascii=False).encode()
            if len(payload) > MAX_BYTES:
                raise ValueError
            conn.execute("INSERT INTO batches(instance,collected,expires,payload) VALUES(?,?,?,?)",
                         (instance, now, now + days * 86400, payload))
            excess = conn.execute("SELECT SUM(length(payload)) FROM batches").fetchone()[0] - MAX_BYTES
            if excess > 0:
                for batch_id, size in conn.execute("SELECT id, length(payload) FROM batches ORDER BY id"):
                    excess -= size
                    if excess <= 0:
                        conn.execute("DELETE FROM batches WHERE id <= ?", (batch_id,))
                        break


def forward(args):
    guest = f"{args.kind}-{args.vmid}"
    if args.prune:
        retain(guest)
        return
    source = lxc_files if args.kind == "lxc" else vm_journal
    if args.ca and not args.loki:
        raise ValueError
    connection = endpoint(args.loki, args.ca) if args.loki is not None else None
    listing = source.preview(args.vmid)
    if not any(row["key"] == "journal" for row in listing["files"]):
        raise ValueError
    before = []
    while True:
        after = sample(source, args, listing["instance"])
        rows = [(priority, line) for service, priority, line in delta(before, after)
                if not args.service or args.service == service]
        if not args.send:
            print(f"{guest}: {len(rows)} matching lines. Nothing sent. Review the journal before using --send.")
            return
        if args.retain_days:
            retain(guest, listing["instance"], rows, args.retain_days)
            if rows:
                print(f"{guest}: {len(rows)} lines stored", flush=True)
        elif rows:
            if connection is not None:
                push(connection, guest, rows)
            else:
                syslog(guest, rows)
            print(f"{guest}: {len(rows)} lines sent", flush=True)
        if not args.follow:
            return
        before = after
        time.sleep(10)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("kind", choices=("lxc", "qemu"))
    parser.add_argument("vmid", type=int)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--retain-days", type=int, choices=range(1, 31), metavar="1..30",
                        help="store locally for up to this many days")
    target.add_argument("--prune", action="store_true", help="delete expired local batches only")
    target.add_argument("--syslog", action="store_true", help=f"send to a dedicated local receiver at {SYSLOG_SOCKET}")
    target.add_argument("--loki", metavar="ORIGIN", help="HTTPS origin, without credentials or path")
    parser.add_argument("--ca", help="trusted CA file for Loki HTTPS")
    parser.add_argument("--service", help="exact service name")
    parser.add_argument("--send", action="store_true", help="send actual lines, which can include secrets")
    parser.add_argument("--follow", action="store_true", help="poll every 10 seconds after the initial batch")
    args = parser.parse_args()
    if not 100 <= args.vmid <= 999999999:
        parser.error("Expected a VMID from 100 to 999999999.")
    if os.geteuid() != 0:
        parser.error("Run as root on the Proxmox node.")
    if args.prune and (args.follow or args.service or args.send or args.ca):
        parser.error("Use --prune alone with the guest type and VMID.")
    if args.service == "" or (args.follow and not args.send):
        parser.error("Use a nonempty service name and include --send to follow.")
    try:
        forward(args)
    except KeyboardInterrupt:
        return 130
    except lxc_files.BackupLocked:
        sys.exit("Backup lock still active. Verify the guest after the backup and retry.")
    except lxc_files.JournalTooLarge:
        sys.exit("Journal size limit. The last 200 entries must fit both the raw read limits and the 64 KiB preview "
                 "before --service filtering. Nothing from this batch was sent or stored.")
    except lxc_files.Unavailable:
        sys.exit("Journal unavailable or guest changed. Verify its identity before retrying.")
    except (OSError, sqlite3.Error, http.client.HTTPException):
        if args.prune or args.retain_days:
            sys.exit("Local archive unavailable. Check ownership, permissions and free space.")
        if args.syslog:
            sys.exit(f"Delivery not confirmed. Check the dedicated root-owned syslog socket at {SYSLOG_SOCKET}.")
        sys.exit("Delivery not confirmed. Check the receiver, connection and TLS settings before retrying.")
    except ValueError:
        sys.exit("Invalid destination or lost journal window. Check the settings and review recent entries.")


if __name__ == "__main__":
    sys.exit(main())
