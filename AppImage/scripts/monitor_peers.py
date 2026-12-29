"""One-way, opt-in inventory grants. Independent of ordinary Monitor links."""

from contextlib import closing, contextmanager, suppress
import hashlib
import secrets
import sqlite3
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

_OWNER = 0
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
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != _OWNER
                    or info.st_mode & 0o077 or info.st_size > 32768):
                return {}
            data = json.loads(os.read(fd, 32769))
            return data if isinstance(data, dict) else {}
        finally:
            os.close(fd)
    except (OSError, ValueError, RecursionError):
        return {}


def configured():
    """Whether root set up this host to share or read data of other hosts."""
    return _valid(_config().get("id"))


def _tls_context(peer):
    context = ssl.create_default_context(cafile=peer.get("ca"))
    # Python 3.13 rejects a CA without keyUsage, as older Proxmox VE releases
    # created it. The chain, the host name and the dates are still verified.
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def _valid(value, pattern=_TOKEN):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _enabled(data):
    return data.get("allowPairing") is True and _valid(data.get("id"))


def _targets(data):
    targets = data.get("targets", {})
    manual = data.get("peers", {})
    if not isinstance(targets, dict) or not isinstance(manual, dict) or len(targets) + len(manual) > 20:
        return {}
    seen = {data["id"]}
    for name, peer in list(manual.items()) + list(targets.items()):
        if (not _valid(name, _NAME) or not isinstance(peer, dict)
                or not _valid(peer.get("id")) or peer["id"] in seen
                or not _valid(peer.get("host"), _NAME)
                or type(peer.get("port")) is not int or not 1 <= peer["port"] <= 65535
                or ("ca" in peer and (not isinstance(peer["ca"], str) or not peer["ca"].startswith("/")))):
            return {}
        seen.add(peer["id"])
    return targets if not manual.keys() & targets.keys() else {}


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _binding(target):
    return _digest(json.dumps(target, sort_keys=True))


@contextmanager
def _store(data, write=False):
    # The static allowlist and manual credentials are never rewritten.
    path = CONFIG.with_name("monitor-pairings.sqlite")
    if not write and not os.path.lexists(path):
        yield None
        return
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != _OWNER or parent.st_mode & 0o022:
        raise ValueError
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_CREAT if write else 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != _OWNER or info.st_mode & 0o077 or info.st_nlink != 1:
            raise ValueError
    finally:
        os.close(fd)
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.row_factory = sqlite3.Row
        if write:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            if _config() != data:
                raise ValueError
            db.execute("""CREATE TABLE IF NOT EXISTS links(
                owner TEXT, direction TEXT, name TEXT, revision TEXT,
                scope TEXT, secret TEXT, expires INTEGER, binding TEXT,
                PRIMARY KEY(owner,direction,name))""")
            db.execute("DELETE FROM links WHERE expires > 0 AND expires <= ?", (int(time.time()),))
        yield db


def _links(data):
    if not _enabled(data):
        return []
    with _store(data) as db:
        # The file exists before its first committed write creates the table.
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='links'").fetchone():
            return []
        return db.execute("SELECT * FROM links WHERE owner=? AND (expires=0 OR expires>?)",
                          (data["id"], int(time.time()))).fetchall()


def pairing():
    data = _config()
    if not _enabled(data):
        return None
    targets = set(_targets(data))
    incoming, outgoing = [], []
    for row in _links(data):
        entry = dict(name=row["name"], revision=row["revision"])
        if row["direction"] == "in":
            incoming.append(dict(entry, scope=row["scope"].removeprefix("readers:"),
                                 readers=row["scope"].startswith("readers:"), pending=bool(row["expires"])))
        else:
            outgoing.append(entry)
            targets.discard(row["name"])
    return dict(incoming=incoming, outgoing=outgoing, targets=sorted(targets))


def _exchange(target, code):
    conn = http.client.HTTPSConnection(target["host"], target["port"], timeout=3, context=_tls_context(target))
    with closing(conn):
        conn.connect()
        timer = threading.Timer(4, _stop, (conn.sock,))
        timer.start()
        try:
            conn.request("POST", "/api/monitor-links/redeem",
                         json.dumps(dict(code=code, destination=target["id"])).encode(),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError
            raw = response.read(1025)
            if len(raw) > 1024:
                raise ValueError
            body = json.loads(raw)
            if not isinstance(body, dict) or body.get("id") != target["id"] or not _valid(body.get("token")):
                raise ValueError
            return body["token"]
        finally:
            timer.cancel()


def change(payload):
    data = _config()
    if not _enabled(data) or not isinstance(payload, dict) or not _valid(payload.get("name"), _NAME):
        raise ValueError
    action, name = payload.get("action"), payload["name"]
    scope = payload.get("scope")
    result = {}
    if (action == "issue" and set(payload) - {"readers"} == {"action", "name", "scope"}
            and type(payload.get("readers", False)) is bool and scope in ("metrics", "inventory", "both")):
        # Older installations reject unknown scopes rather than broadening a grant.
        if payload.get("readers"):
            scope = "readers:" + scope
        result["code"] = secrets.token_hex(32)
        values = ("in", scope, _digest(result["code"]), int(time.time()) + 300, "")
    elif action == "pair" and set(payload) == {"action", "name", "code"} and _valid(payload["code"]):
        target = _targets(data).get(name)
        if not target:
            raise ValueError
        # Reserve capacity and the unique name before spending the remote code.
        values = ("out", "", "", int(time.time()) + 120, _binding(target))
    elif action in ("revoke", "unlink") and set(payload) == {"action", "name", "revision"} and _valid(payload["revision"]):
        with _store(data, True) as db:
            if db.execute("DELETE FROM links WHERE owner=? AND direction=? AND name=? AND revision=?",
                          (data["id"], "in" if action == "revoke" else "out", name, payload["revision"])).rowcount != 1:
                raise ValueError
        return {}
    else:
        raise ValueError
    revision = secrets.token_hex(32)
    with _store(data, True) as db:
        if db.execute("SELECT count(*) FROM links WHERE owner=? AND direction=?",
                      (data["id"], values[0])).fetchone()[0] >= 20:
            raise ValueError
        db.execute("INSERT INTO links VALUES(?,?,?,?,?,?,?,?)",
                   (data["id"], values[0], name, revision, *values[1:]))
    if action == "pair":
        # No transaction stays open during the exchange. On the other host an
        # interrupted one expires unless the first read arrives.
        try:
            token = _exchange(target, payload["code"])
            with _store(data, True) as db:
                if db.execute("UPDATE links SET secret=?, expires=0 WHERE owner=? AND revision=?",
                              (token, data["id"], revision)).rowcount != 1:
                    raise ValueError
        except BaseException:
            # Allow a retry at once. If this fails too, the reservation expires.
            with suppress(OSError, sqlite3.Error, ValueError), _store(data, True) as db:
                db.execute("DELETE FROM links WHERE owner=? AND revision=?", (data["id"], revision))
            raise
    return result


def redeem(payload):
    data = _config()
    if (not _enabled(data) or not isinstance(payload, dict) or set(payload) != {"code", "destination"}
            or not _valid(payload["code"]) or payload["destination"] != data["id"]):
        raise ValueError
    if not any(row["direction"] == "in" and not row["binding"] and row["expires"]
               and hmac.compare_digest(row["secret"], _digest(payload["code"])) for row in _links(data)):
        raise ValueError
    token = secrets.token_hex(32)
    with _store(data, True) as db:
        if db.execute("""UPDATE links SET secret=?, revision=?, expires=?, binding='awaiting-read'
                         WHERE owner=? AND direction='in' AND expires>? AND binding='' AND secret=?""",
                      (_digest(token), secrets.token_hex(32), int(time.time()) + 300, data["id"], int(time.time()),
                       _digest(payload["code"]))).rowcount != 1:
            raise ValueError
    return dict(id=data["id"], token=token)


def grant(header, *, activate=False, reader=False):
    token = header.removeprefix("Bearer ")
    if token == header or not _valid(token):
        return None
    data = _config()
    grants = data.get("grants", {})
    if not _valid(data.get("id")) or not isinstance(grants, dict):
        return None
    matches = [(item.get("scope"), item.get("readers") is True) for item in grants.values()
               if isinstance(item, dict) and _valid(item.get("token"))
               and hmac.compare_digest(token, item["token"])]
    try:
        for row in _links(data):
            if row["direction"] != "in" or not hmac.compare_digest(_digest(token), row["secret"]):
                continue
            if row["expires"]:
                if row["binding"] != "awaiting-read":
                    return None
                if activate:
                    with _store(data, True) as db:
                        if db.execute("""UPDATE links SET expires=0 WHERE owner=? AND direction='in'
                                         AND revision=? AND secret=? AND (expires=0 OR expires>?)""",
                                      (data["id"], row["revision"], row["secret"], int(time.time()))).rowcount != 1:
                            return None
            matches.append((row["scope"].removeprefix("readers:"), row["scope"].startswith("readers:")))
    except (OSError, sqlite3.Error, ValueError):
        return None
    if len(matches) == 1:
        scope, shared = matches[0]
        if scope in ("metrics", "inventory", "both") and (not reader or shared):
            return data["id"], scope
    return None


def peers():
    data = _config()
    sources = data.get("peers", {})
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
    if _enabled(data):
        targets = _targets(data)
        try:
            for row in _links(data):
                target = targets.get(row["name"])
                if row["direction"] == "out" and target and _binding(target) == row["binding"] and _valid(row["secret"]):
                    result[row["name"]] = dict(target, token=row["secret"])
        except (OSError, sqlite3.Error, ValueError):
            return {}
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


def reader_scopes(permissions):
    """The host chooses sources by installation ID, never by a reusable alias."""
    scopes = _config().get("readerScopes")
    if not isinstance(scopes, dict):
        return {}
    allowed = {}
    for key, scope in scopes.items():
        if key != "local" and not _valid(key):
            continue
        metrics = "area.node" in permissions and scope in ("metrics", "both")
        inventory = "area.guests" in permissions and scope in ("inventory", "both")
        if metrics or inventory:
            allowed[key] = "both" if metrics and inventory else "metrics" if metrics else "inventory"
    return allowed


def read(name, *, reader_id=None):
    peer = peers().get(name)
    if reader_id is not None and (not peer or peer["id"] != reader_id):
        return None
    if not peer or not _SLOTS.acquire(timeout=2):
        return None
    try:
        # Direct, verified TLS only. No proxy, redirects, cookies or user session.
        conn = http.client.HTTPSConnection(peer["host"], peer["port"], timeout=3, context=_tls_context(peer))
        timer = None
        try:
            conn.connect()
            # Bound a response even if the peer trickles bytes below the socket timeout.
            timer = threading.Timer(4, _stop, (conn.sock,))
            timer.start()
            route = _ROUTE + ("?audience=readers" if reader_id else "")
            conn.request("GET", route, headers={"Authorization": "Bearer " + peer["token"]})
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
        body = json.loads(raw)
        result = _project(body, peer["id"])
        if result is None or (reader_id and body.get("audience") != "readers"):
            return None
        # The destination comes exclusively from local root configuration.
        result["monitorUrl"] = f"https://{peer['host']}:{peer['port']}/"
        return result
    except (OSError, ValueError, TypeError, RecursionError, OverflowError, http.client.HTTPException):
        return None
    finally:
        _SLOTS.release()
