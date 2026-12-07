"""Gateways of the plugin app tabs.

Each app shown in a tab gets its own port, a different origin from the
Monitor, so the app never shares the Monitor session. The gateway forwards
every request to the app and decides who may embed it: only the Monitor.
"""
import http.client
import http.server
import socket
import socketserver
import ssl
import threading

import plugins
import plugin_firewall

_HOP = {"connection", "keep-alive", "proxy-connection", "transfer-encoding",
        "te", "trailer", "upgrade"}
_DROP_RESPONSE = _HOP | {"x-frame-options", "strict-transport-security"}

_lock = threading.Lock()
_servers = {}
_tls = {"cert": None, "key": None}
_monitor_port = 8008


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except OSError:
            pass
        super().server_bind()


def _frame_ancestors(host_header, scheme):
    host = host_header or ""
    if host.startswith("["):
        hostname = host[:host.index("]") + 1]
    else:
        hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if not hostname:
        return "'none'"
    return f"{scheme}://{hostname}:{_monitor_port}"


def _handler(upstream_port, scheme):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):
            pass

        def _proxy(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP}
            conn = http.client.HTTPConnection("127.0.0.1", upstream_port, timeout=3600)
            try:
                conn.request(self.command, self.path, body=body, headers=headers)
                response = conn.getresponse()
            except OSError:
                self.send_error(502, "The app is not responding")
                return
            ancestors = _frame_ancestors(self.headers.get("Host"), scheme)
            self.send_response(response.status, response.reason)
            has_csp = False
            for key, value in response.getheaders():
                lower = key.lower()
                if lower in _DROP_RESPONSE:
                    continue
                if lower == "content-security-policy":
                    has_csp = True
                    kept = [part for part in value.split(";")
                            if part.strip() and not part.strip().lower().startswith("frame-ancestors")]
                    value = "; ".join(p.strip() for p in kept + [f"frame-ancestors {ancestors}"])
                self.send_header(key, value)
            if not has_csp:
                self.send_header("Content-Security-Policy", f"frame-ancestors {ancestors}")
            self.end_headers()
            try:
                while True:
                    chunk = response.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                conn.close()

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _proxy

    return Handler


def _start(entry):
    scheme = "https" if _tls["cert"] else "http"
    server = _Server(("::", entry["gateway_port"]), _handler(entry["app_port"], scheme))
    if _tls["cert"]:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(_tls["cert"], _tls["key"])
        # The handshake runs in each request thread, so a slow client never
        # holds the accept loop.
        server.socket = context.wrap_socket(server.socket, server_side=True,
                                            do_handshake_on_connect=False)
    thread = threading.Thread(target=server.serve_forever, name=f"plugin-gateway-{entry['id']}", daemon=True)
    thread.start()
    return server


def configure(cert=None, key=None, monitor_port=8008):
    """TLS of the gateways, the same certificate as the Monitor."""
    global _monitor_port
    _tls.update(cert=cert, key=key)
    _monitor_port = monitor_port


def reconcile():
    """Start the gateways that should run and stop the others."""
    with _lock:
        wanted = {e["id"]: e for e in plugins.tab_entries()}
        for plugin_id in list(_servers):
            server, entry = _servers[plugin_id]
            if plugin_id not in wanted or wanted[plugin_id] != entry:
                server.shutdown()
                server.server_close()
                del _servers[plugin_id]
                if plugin_id not in wanted or wanted[plugin_id]["gateway_port"] != entry["gateway_port"]:
                    plugin_firewall.close_port(entry["gateway_port"])
        for plugin_id, entry in wanted.items():
            if plugin_id in _servers:
                continue
            try:
                _servers[plugin_id] = (_start(entry), entry)
            except OSError as exc:
                print(f"[ProxMenux] Plugin gateway for {plugin_id} not started: {exc}")
                continue
            plugin_firewall.open_port(entry["gateway_port"], plugin_id)
