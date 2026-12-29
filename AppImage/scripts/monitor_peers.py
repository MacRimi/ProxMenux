"""One-way, opt-in inventory grants. Independent of ordinary Monitor links."""

import hmac
import http.client
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import threading
import time

import console_snapshot

CONFIG = Path("/etc/proxmenux/infrastructure.json")
_ROUTE = "/api/monitor-links/export"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
_TOKEN = re.compile(r"[0-9a-f]{64}")
_LIMIT = 1024 * 1024
_SLOTS = threading.BoundedSemaphore(6)


def _config():
    """Only root provisions links. Reread on every request for revocation."""
    try:
        fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                    or info.st_mode & 0o077 or info.st_size > 32768):
                return {}
            data = json.loads(os.read(fd, 32769))
            return data if isinstance(data, dict) else {}
        finally:
            os.close(fd)
    except (OSError, ValueError, RecursionError):
        return {}


def _valid(value, pattern=_TOKEN):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def grant(header):
    token = header.removeprefix("Bearer ")
    if token == header or not _valid(token):
        return None
    data = _config()
    grants = data.get("grants")
    if not _valid(data.get("id")) or not isinstance(grants, dict):
        return None
    matches = [item.get("scope") for item in grants.values()
               if isinstance(item, dict) and _valid(item.get("token"))
               and hmac.compare_digest(token, item["token"])]
    if len(matches) == 1 and matches[0] in ("metrics", "inventory", "both"):
        return data["id"], matches[0]
    return None


def peers():
    data = _config()
    sources = data.get("peers")
    if not isinstance(sources, dict) or len(sources) > 20 or not _valid(data.get("id")):
        return {}
    result = {}
    seen = {data["id"]}
    for name, peer in sources.items():
        if (not _valid(name, _NAME) or not isinstance(peer, dict)
                or not _valid(peer.get("id")) or peer["id"] in seen
                or not _valid(peer.get("token")) or not _valid(peer.get("host"), _NAME)
                or type(peer.get("port")) is not int or not 1 <= peer["port"] <= 65535):
            return {}
        result[name] = peer
        seen.add(peer["id"])
    return result


def _project(data, expected):
    """Treat the remote response as untrusted. Never relay arbitrary fields."""
    if (not isinstance(data, dict) or data.get("version") != 1 or data.get("id") != expected
            or type(data.get("sampledAt")) is not int or abs(time.time() - data["sampledAt"]) > 120):
        return None
    scope = data.get("scope")
    nodes, guests = data.get("nodes"), data.get("guests")
    if (scope not in ("metrics", "inventory", "both") or (scope == "metrics" and guests is not None)
            or (scope == "inventory" and nodes is not None)):
        return None
    result = {"scope": scope, "sampledAt": data["sampledAt"], "nodes": None, "guests": None,
              "truncated": data.get("truncated") is True, "version": 1}
    if nodes is not None:
        if not isinstance(nodes, list) or len(nodes) != 1:
            return None
        node = nodes[0]
        if not isinstance(node, dict) or not _valid(node.get("name"), _NAME):
            return None
        status = node.get("status")
        result["nodes"] = [{
            "name": node["name"], "status": status if status in ("online", "offline") else "unknown",
            "cpu": console_snapshot._fraction(node.get("cpu")) if status == "online" else None,
            "mem": console_snapshot._number(node.get("mem")) if status == "online" else None,
            "maxmem": console_snapshot._number(node.get("maxmem")) or None,
        }]
    if guests is not None:
        if not isinstance(guests, list) or len(guests) > 2000:
            return None
        owner = nodes[0]["name"] if nodes else None
        seen = set()
        result["guests"] = []
        for row in guests:
            if (not isinstance(row, dict) or type(row.get("vmid")) is not int
                    or not 100 <= row["vmid"] <= 999999999 or row["vmid"] in seen
                    or not _valid(row.get("node"), _NAME) or row.get("type") not in ("lxc", "qemu")
                    or (owner and row["node"] != owner)):
                return None
            owner = row["node"]
            seen.add(row["vmid"])
            result["guests"].append({
                "vmid": row["vmid"], "type": row["type"], "node": row["node"],
                "name": console_snapshot._text(row.get("name"), 128) or "",
                "status": row.get("status") if row.get("status") in ("running", "stopped") else "unknown",
                "oci": row["type"] == "lxc" and row.get("oci") is True,
            })
    return result if nodes or guests is not None else None


def _stop(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def read(name):
    peer = peers().get(name)
    if not peer or not _SLOTS.acquire(blocking=False):
        return None
    try:
        # Direct, verified TLS only. No proxy, redirects, cookies or user session.
        context = ssl.create_default_context(cafile=peer.get("ca"))
        conn = http.client.HTTPSConnection(peer["host"], peer["port"], timeout=3, context=context)
        timer = None
        try:
            conn.connect()
            # Bound a response even if the peer trickles bytes below the socket timeout.
            timer = threading.Timer(4, _stop, (conn.sock,))
            timer.start()
            conn.request("GET", _ROUTE, headers={"Authorization": "Bearer " + peer["token"]})
            response = conn.getresponse()
            if response.status != 200:
                return None
            raw = response.read(_LIMIT + 1)
        finally:
            if timer:
                timer.cancel()
            conn.close()
        if len(raw) > _LIMIT or peers().get(name) != peer:
            return None
        return _project(json.loads(raw), peer["id"])
    except (OSError, ValueError, TypeError, RecursionError, OverflowError, http.client.HTTPException):
        return None
    finally:
        _SLOTS.release()
