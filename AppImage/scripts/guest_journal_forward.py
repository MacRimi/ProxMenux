"""One explicitly selected local guest, one destination, foreground only."""
import argparse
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


def syslog(guest, rows):
    # The host's existing syslog configuration decides on further forwarding.
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.connect("/dev/log")
        for priority, line in rows:
            level = int(priority) if priority else 6
            sock.send(f"<{16 * 8 + level}>proxmenux-guest: {guest} {line}".encode())


def sample(source, vmid, instance):
    data = source.preview(vmid, "journal", instance)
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


def forward(args):
    guest = f"{args.kind}-{args.vmid}"
    source = lxc_files if args.kind == "lxc" else vm_journal
    if args.ca and not args.loki:
        raise ValueError
    connection = endpoint(args.loki, args.ca) if args.loki is not None else None
    listing = source.preview(args.vmid)
    if not any(row["key"] == "journal" for row in listing["files"]):
        raise ValueError
    before = []
    while True:
        after = sample(source, args.vmid, listing["instance"])
        rows = [(priority, line) for service, priority, line in delta(before, after)
                if not args.service or args.service == service]
        if not args.send:
            print(f"{guest}: {len(rows)} matching lines. Nothing sent. Review the journal before using --send.")
            return
        if rows:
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
    target.add_argument("--syslog", action="store_true", help="send to the host's local syslog socket")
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
    if args.service == "" or (args.follow and not args.send):
        parser.error("Use a nonempty service name and include --send to follow.")
    try:
        forward(args)
    except KeyboardInterrupt:
        return 130
    except lxc_files.Unavailable:
        sys.exit("Journal unavailable or guest changed. Verify its identity before retrying.")
    except (OSError, http.client.HTTPException):
        sys.exit("Delivery not confirmed. Check the receiver, connection and TLS settings before retrying.")
    except ValueError:
        sys.exit("Invalid destination or lost journal window. Check the settings and review recent entries.")


if __name__ == "__main__":
    sys.exit(main())
