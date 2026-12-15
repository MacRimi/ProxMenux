"""Apps of plugins installed in integrated mode, served by the Monitor.

An integrated app listens only on 127.0.0.1 and works under the base path
/plugins/<id>/ of the Monitor, so its tab opens at the address the browser
already uses for the Monitor, directly or through any reverse proxy.

Opening the tab gives the browser a session cookie valid only for that path.
Every request then reaches the app with the user and what they may do there,
signed with a key that only the Monitor and the plugin share, so the app
does not ask for a sign-in of its own. Requests that change something, and
WebSockets, are accepted only from the Monitor's own pages.
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import select
import socket
import ssl
import time
from urllib.parse import quote, urlsplit

from flask import Response, request

import permissions

COOKIE = "proxmenux_plugin"
# The session of an app is renewed by its tab well before it ends; signing
# out of the Monitor removes it at once.
SESSION_SECONDS = 600
# What the user may do in the app: administer it, use it, or only look.
ROLES = ("admin", "user", "viewer")
_IDENTITY_PREFIX = "x-proxmenux-"
# Cookies of the Monitor and of Proxmox sign-ins that the app never receives.
_PRIVATE_COOKIES = frozenset({COOKIE, "PVEAuthCookie", "PBSAuthCookie", "proxmenux_oidc_flow"})
_HOP = {"connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailer", "upgrade"}
_FORWARDED = {"forwarded", "x-forwarded-for", "x-forwarded-proto", "x-forwarded-host",
              "x-forwarded-port", "x-forwarded-prefix", "x-real-ip"}
# What the app may not set on the Monitor's address: framing, its own size
# (sent again below) and a service worker for more than its path.
_DROP_RESPONSE = _HOP | {"x-frame-options", "content-length", "service-worker-allowed"}
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_IDLE_SECONDS = 3600
# Bodies larger than the Monitor's own limit reach the app; this is its cap.
MAX_BODY = 8 << 30
_TRUST_PROXY = os.environ.get("PROXMENUX_TRUST_PROXY", "0") == "1"


def base_path(plugin_id):
    return f"/plugins/{plugin_id}/"


def role_of(granted, area):
    """The role of a user with the permissions `granted` in an app of
    `area`, or None when they may not see it."""
    if "admin" in granted:
        return "admin"
    if not permissions.allows(granted, "view", areas=(area,)):
        return None
    return "user" if "execute" in granted else "viewer"


def _key():
    import auth_manager
    return hmac.new(auth_manager._get_jwt_secret().encode(), b"proxmenux-plugin-session", hashlib.sha256).digest()


def _sign(raw):
    return hmac.new(_key(), raw.encode(), hashlib.sha256).hexdigest()


def issue(plugin_id, username, role):
    """The value of the session cookie of an app."""
    body = {"p": plugin_id, "u": username or "", "r": role, "e": int(time.time()) + SESSION_SECONDS}
    raw = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode()).decode().rstrip("=")
    return f"{raw}.{_sign(raw)}"


def read(plugin_id, value):
    """The session of a cookie value for `plugin_id`, or None when it is not
    valid, expired or for another app."""
    raw, _, signature = (value or "").partition(".")
    if not raw or not signature or not hmac.compare_digest(signature, _sign(raw)):
        return None
    try:
        body = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except (ValueError, TypeError):
        return None
    if (not isinstance(body, dict) or body.get("p") != plugin_id or body.get("r") not in ROLES
            or not isinstance(body.get("u"), str) or not isinstance(body.get("e"), int) or body["e"] < time.time()):
        return None
    return body


def identity(secret, user, role, now=None):
    """The headers that tell the app who the user is. The user goes
    percent-encoded as UTF-8; the signature is the HMAC-SHA256, with the key
    of the plugin (its 32 bytes, given to the app as 64 hexadecimal
    characters), of user (as sent), role and timestamp joined by line
    breaks."""
    stamp = str(int(now if now is not None else time.time()))
    sent = quote(user, safe="@:._-+~!$&'()*,;=")
    signature = hmac.new(bytes.fromhex(secret), f"{sent}\n{role}\n{stamp}".encode(), hashlib.sha256).hexdigest()
    return {"X-ProxMenux-User": sent, "X-ProxMenux-Role": role,
            "X-ProxMenux-Timestamp": stamp, "X-ProxMenux-Signature": signature}


def _without_private(cookie_header):
    kept = [part.strip() for part in (cookie_header or "").split(";")
            if part.strip() and part.split("=", 1)[0].strip() not in _PRIVATE_COOKIES]
    return "; ".join(kept)


def _first(name):
    return (request.headers.get(name) or "").split(",")[0].strip()


def _forwarded(plugin_id):
    """What the app needs to know about the original request: the
    address and scheme the browser used, and the path it is served under.
    What a proxy in front says about the client and the host is trusted as
    the Monitor trusts it."""
    proto = _first("X-Forwarded-Proto").lower()
    client = (_first("X-Forwarded-For") or _first("X-Real-IP")) if _TRUST_PROXY else ""
    return [("X-Forwarded-Proto", proto if proto in ("http", "https") else request.scheme),
            ("X-Forwarded-Host", (_first("X-Forwarded-Host") if _TRUST_PROXY else "") or request.host),
            ("X-Forwarded-For", client or request.remote_addr or ""),
            ("X-Forwarded-Prefix", base_path(plugin_id).rstrip("/"))]


def _request_headers(plugin_id, session, secret, keep_upgrade=False):
    headers = []
    for key, value in request.headers.items():
        lower = key.lower()
        if lower.startswith(_IDENTITY_PREFIX) or lower in _FORWARDED:
            continue
        if lower in _HOP and not (keep_upgrade and lower in ("connection", "upgrade")):
            continue
        if lower == "cookie":
            value = _without_private(value)
            if not value:
                continue
        headers.append((key, value))
    headers += _forwarded(plugin_id)
    headers += list(identity(secret, session["u"], session["r"]).items())
    return headers


def _foreign():
    """Whether another site started this request. Only the Monitor's own
    pages may change something in the app or open its WebSockets."""
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        return site not in ("same-origin", "none")
    origin = request.headers.get("Origin")
    if not origin:
        return False  # Not a browser, or an old one that sends neither.
    try:
        return urlsplit(origin).netloc.lower() != request.host.lower()
    except ValueError:
        return True


def _target(plugin_id):
    """The path and query the app receives: as the browser sent them."""
    raw = request.environ.get("RAW_URI") or request.environ.get("REQUEST_URI") or ""
    if raw.startswith(base_path(plugin_id)):
        return raw
    target = quote(request.path, safe="/%:@!$&'()*+,;=-._~")
    query = request.query_string.decode("latin-1")
    return target + (f"?{query}" if query else "")


def _cookie_on_path(value, base):
    """A cookie the app sets, kept to its base path and its own host, so it
    never reaches the Monitor or another app."""
    parts = [part.strip() for part in value.split(";")]
    if parts[0].split("=", 1)[0].strip() in _PRIVATE_COOKIES:
        return None
    path = ""
    kept = [parts[0]]
    for part in parts[1:]:
        name = part.split("=", 1)[0].strip().lower()
        if name == "path":
            path = part.split("=", 1)[1].strip() if "=" in part else ""
        elif name != "domain" and part:
            kept.append(part)
    return "; ".join(kept + [f"Path={path if path.startswith(base) else base}"])


def _location(value, port, base):
    """A redirect of the app to its own loopback address, as a path."""
    for prefix in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
        if value.startswith(prefix):
            rest = value[len(prefix):] or "/"
            return rest if rest.startswith(base) else base
    return value


def _frame_headers(response, has_csp):
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    if not has_csp:
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"


def refused(status, text):
    """A short page in place of the app, shown inside its tab."""
    body = (f"<!doctype html><meta charset=utf-8><title>ProxMenux</title>"
            f"<p style=\"font-family:sans-serif\">{text}</p>")
    response = Response(body, status=status, mimetype="text/html")
    response.headers["Cache-Control"] = "no-store"
    _frame_headers(response, False)
    return response


def _session_error(plugin_id):
    """The session of the request, or the refusal when it has none."""
    session = read(plugin_id, request.cookies.get(COOKIE))
    if session is None:
        return None, refused(401, "Open this app from its tab in ProxMenux Monitor.")
    return session, None


def _send_body(connection):
    """Send the body of the request to the app: as it comes when its size
    is known, in chunks when the browser sends it chunked."""
    length = request.headers.get("Content-Length")
    stream = request.stream
    if length:
        remaining = int(length)
        while remaining > 0:
            chunk = stream.read(min(65536, remaining))
            if not chunk:
                break
            connection.send(chunk)
            remaining -= len(chunk)
        return
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        connection.send(b"%x\r\n%s\r\n" % (len(chunk), chunk))
    connection.send(b"0\r\n\r\n")


def proxy(plugin_id, port, secret):
    """Forward the current request to the app on 127.0.0.1:`port`."""
    session, error = _session_error(plugin_id)
    if error:
        return error
    if request.method not in _SAFE_METHODS and _foreign():
        return refused(403, "This request did not come from ProxMenux Monitor.")
    request.max_content_length = MAX_BODY
    base = base_path(plugin_id)
    length = request.headers.get("Content-Length")
    chunked = "chunked" in (request.headers.get("Transfer-Encoding") or "").lower()
    headers = _request_headers(plugin_id, session, secret)
    if chunked and not length:
        headers.append(("Transfer-Encoding", "chunked"))
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=_IDLE_SECONDS)
    try:
        connection.putrequest(request.method, _target(plugin_id), skip_host=True, skip_accept_encoding=True)
        for key, value in headers:
            connection.putheader(key, value)
        connection.endheaders()
    except (OSError, http.client.HTTPException, ValueError):
        connection.close()
        return refused(502, "The app is not responding.")
    try:
        if length or chunked:
            _send_body(connection)
    except (OSError, ValueError):
        pass  # The app may answer before it reads the whole body.
    try:
        upstream = connection.getresponse()
    except (OSError, http.client.HTTPException):
        connection.close()
        return refused(502, "The app is not responding.")

    headers = []
    has_csp = False
    for key, value in upstream.getheaders():
        lower = key.lower()
        if lower in _DROP_RESPONSE:
            continue
        if lower == "set-cookie":
            value = _cookie_on_path(value, base)
            if value is None:
                continue
        elif lower == "location":
            value = _location(value, port, base)
        elif lower == "content-security-policy":
            has_csp = True
            kept = [part.strip() for part in value.split(";")
                    if part.strip() and not part.strip().lower().startswith("frame-ancestors")]
            value = "; ".join(kept + ["frame-ancestors 'self'"])
        headers.append((key, value))
    if upstream.getheader("Content-Length"):
        headers.append(("Content-Length", upstream.getheader("Content-Length")))
    if not any(key.lower() == "content-type" for key, _ in headers):
        headers.append(("Content-Type", "application/octet-stream"))

    if request.method == "HEAD" or upstream.status in (204, 304):
        connection.close()
        response = Response(b"", status=upstream.status, headers=headers)
        if upstream.getheader("Content-Length"):
            response.headers["Content-Length"] = upstream.getheader("Content-Length")
    else:
        def stream():
            try:
                while True:
                    chunk = upstream.read1(65536)
                    if not chunk:
                        break
                    yield chunk
                if upstream.length:
                    # The app stopped before the size it announced: end the
                    # connection so the browser does not take it as complete.
                    raise http.client.IncompleteRead(b"", upstream.length)
            finally:
                connection.close()

        response = Response(stream(), status=upstream.status, headers=headers, direct_passthrough=True)
    _frame_headers(response, has_csp)
    response.headers.setdefault("Cache-Control", "private")
    return response


def _client_socket(environ):
    """The socket of a WebSocket request and the kind of server it came
    from, as simple-websocket finds them."""
    if "werkzeug.socket" in environ:
        return environ["werkzeug.socket"], "werkzeug"
    if environ.get("SERVER_SOFTWARE", "").startswith("gevent"):
        stream = environ["wsgi.input"]
        if not hasattr(stream, "raw") and hasattr(stream, "rfile"):
            stream = stream.rfile
        if hasattr(stream, "raw"):
            return stream.raw._sock, "gevent"
    return None, ""


def _pipe(client, upstream):
    """Copy bytes both ways until either side closes or an hour passes idle."""
    sockets = [client, upstream]
    while True:
        readable, _, _ = select.select(sockets, [], [], _IDLE_SECONDS)
        if not readable:
            return
        for sock in readable:
            other = upstream if sock is client else client
            data = sock.recv(65536)
            if not data:
                return
            other.sendall(data)
            # TLS may hold decrypted bytes that select does not see.
            while isinstance(sock, ssl.SSLSocket) and sock.pending():
                other.sendall(sock.recv(sock.pending()))


def _handshake(upstream, base, port):
    """The answer of the app to a WebSocket handshake, with its cookies and
    redirects kept to its path, and the bytes that came after it."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = upstream.recv(65536)
        if not chunk or len(data) > 65536:
            raise OSError("incomplete handshake")
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    kept = [lines[0]]
    for line in lines[1:]:
        key, _, value = line.partition(":")
        lower, value = key.strip().lower(), value.strip()
        if lower in ("x-frame-options", "service-worker-allowed"):
            continue
        if lower == "set-cookie":
            value = _cookie_on_path(value, base)
            if value is None:
                continue
            line = f"{key}: {value}"
        elif lower == "location":
            line = f"{key}: {_location(value, port, base)}"
        kept.append(line)
    return ("\r\n".join(kept) + "\r\n\r\n").encode("latin-1") + rest


def tunnel(plugin_id, port, secret):
    """A WebSocket of the app: the handshake goes to the app with the
    identity of the user, then the connection carries the frames both ways."""
    session, error = _session_error(plugin_id)
    if error:
        return error
    if _foreign():
        return refused(403, "This request did not come from ProxMenux Monitor.")
    client, mode = _client_socket(request.environ)
    if client is None:
        return refused(500, "WebSocket connections are not available.")
    try:
        upstream = socket.create_connection(("127.0.0.1", port), timeout=10)
    except OSError:
        return refused(502, "The app is not responding.")
    try:
        head = [f"GET {_target(plugin_id)} HTTP/1.1"]
        head += [f"{key}: {value}" for key, value in
                 _request_headers(plugin_id, session, secret, keep_upgrade=True)]
        upstream.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
        client.sendall(_handshake(upstream, base_path(plugin_id), port))
        upstream.settimeout(None)
        _pipe(client, upstream)
    except (OSError, UnicodeError):
        pass
    finally:
        upstream.close()

    class Done(Response):
        """The connection was answered by the app: nothing more is written
        on it."""
        def __call__(self, *args, **kwargs):
            if mode == "werkzeug":
                try:
                    client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                # Werkzeug drops a connection that ends this way, without
                # writing a response after the WebSocket.
                raise ConnectionError("WebSocket closed")
            return []

    return Done()
