"""The Monitor serves an integrated app under /plugins/<id>/: only with the
session of its tab, with the identity the app trusts, and its WebSockets."""
import hashlib
import hmac
import http.client
import http.server
import json
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "AppImage/scripts"))

from flask import Flask  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import plugin_proxy  # noqa: E402

SECRET = "5f" * 32


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class App(http.server.BaseHTTPRequestHandler):
    """An app that reports what it received."""
    def log_message(self, *args):
        pass

    def _answer(self, status=200):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.dumps({"path": self.path, "method": self.command,
                           "body": self.rfile.read(length).decode() if length else "",
                           "headers": {k.lower(): v for k, v in self.headers.items()}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Set-Cookie", "sid=1; Path=/; Domain=example.com; HttpOnly")
        self.send_header("Set-Cookie", "proxmenux_plugin=forged; Path=/")
        self.send_header("Service-Worker-Allowed", "/")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        self._answer()

    def do_GET(self):
        if self.path.endswith("/go"):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/plugins/demo/home")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._answer()

    def do_POST(self):
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            data = b""
            while True:
                size = int(self.rfile.readline().strip(), 16)
                if not size:
                    self.rfile.readline()
                    break
                data += self.rfile.read(size)
                self.rfile.readline()
            body = json.dumps({"method": "POST", "body": data.decode(), "path": self.path, "headers": {}}).encode()
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._answer(201)


class Proxy(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(plugin_proxy, "_key", lambda: b"monitor-key")
        patch.start()
        self.addCleanup(patch.stop)
        self.app_port = free_port()
        app = http.server.ThreadingHTTPServer(("127.0.0.1", self.app_port), App)
        threading.Thread(target=app.serve_forever, daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        monitor = Flask(__name__)
        port = self.app_port

        @monitor.route("/plugins/demo/", defaults={"rest": ""}, methods=["GET", "POST"])
        @monitor.route("/plugins/demo/<path:rest>", methods=["GET", "POST"])
        def request_(rest):
            return plugin_proxy.proxy("demo", port, SECRET)

        @monitor.route("/plugins/demo/<path:rest>", websocket=True)
        def websocket(rest):
            return plugin_proxy.tunnel("demo", port, SECRET)

        self.client = monitor.test_client()
        self.monitor = monitor

    def cookie(self, role="viewer", plugin="demo"):
        return f"{plugin_proxy.COOKIE}={plugin_proxy.issue(plugin, 'Pedro', role)}"

    def signed_in(self, client=None, role="viewer", plugin="demo"):
        client = client or self.client
        client.set_cookie(plugin_proxy.COOKIE, plugin_proxy.issue(plugin, "Pedro", role))
        return client

    def test_without_the_session_of_its_tab_nothing_reaches_the_app(self):
        self.assertEqual(self.client.get("/plugins/demo/").status_code, 401)
        other = self.signed_in(plugin="other").get("/plugins/demo/")
        self.assertEqual(other.status_code, 401)

    def test_the_app_receives_who_opens_it_signed(self):
        client = self.signed_in()
        client.set_cookie("theme", "dark")
        client.set_cookie("PVEAuthCookie", "ticket")
        response = client.get("/plugins/demo/a%2Fb?x=1",
                              headers={"X-ProxMenux-User": "admin", "X-ProxMenux-Role": "admin",
                                       "X-ProxMenux-Lang": "xx", "X-Forwarded-For": "6.6.6.6",
                                       "X-Forwarded-Host": "evil.example"})
        self.assertEqual(response.status_code, 200)
        seen = response.get_json()
        headers = seen["headers"]
        self.assertEqual(seen["path"], "/plugins/demo/a%2Fb?x=1")
        self.assertEqual((headers["x-proxmenux-user"], headers["x-proxmenux-role"]), ("Pedro", "viewer"))
        expected = hmac.new(bytes.fromhex(SECRET), f"Pedro\nviewer\n{headers['x-proxmenux-timestamp']}".encode(),
                            hashlib.sha256).hexdigest()
        self.assertEqual(headers["x-proxmenux-signature"], expected)
        # The session of the tab and Proxmox tickets stay in the Monitor; the
        # app's own cookies pass, and so do no X-ProxMenux-* headers of the browser.
        self.assertEqual(headers["cookie"].strip(), "theme=dark")
        self.assertNotIn("x-proxmenux-lang", headers)
        self.assertEqual((headers["x-forwarded-host"], headers["x-forwarded-for"], headers["x-forwarded-prefix"]),
                         ("localhost", "127.0.0.1", "/plugins/demo"))

    def test_answers_stay_in_the_monitor_and_on_the_path_of_the_app(self):
        response = self.signed_in().get("/plugins/demo/")
        self.assertEqual(response.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(response.headers["Content-Security-Policy"], "frame-ancestors 'self'")
        self.assertEqual(response.headers.getlist("Set-Cookie"), ["sid=1; HttpOnly; Path=/plugins/demo/"])
        self.assertNotIn("Service-Worker-Allowed", response.headers)
        moved = self.client.get("/plugins/demo/go")
        self.assertEqual((moved.status_code, moved.headers["Location"]), (302, "/plugins/demo/home"))

    def test_only_the_monitor_pages_may_change_something(self):
        client = self.signed_in(role="admin")
        for headers in ({"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Origin": "https://pve.example.com:8006"}):
            refused = client.post("/plugins/demo/save", data=b"x", headers=headers)
            self.assertEqual(refused.status_code, 403, headers)
            self.assertEqual(refused.headers["X-Frame-Options"], "SAMEORIGIN")
        allowed = client.post("/plugins/demo/save", data=b"x", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(allowed.status_code, 201)
        # Reading is never refused for its origin: it is how the tab loads the app.
        self.assertEqual(client.get("/plugins/demo/", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 200)

    def test_head_and_chunked_bodies(self):
        client = self.signed_in()
        head = client.head("/plugins/demo/")
        self.assertEqual((head.status_code, head.data), (200, b""))
        self.assertTrue(int(head.headers["Content-Length"]) > 0)
        server = make_server("127.0.0.1", 0, self.monitor, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("POST", "/plugins/demo/upload", body=iter([b"ab", b"cd"]), encode_chunked=True,
                     headers={"Cookie": self.cookie(), "Transfer-Encoding": "chunked"})
        response = conn.getresponse()
        self.assertEqual((response.status, json.loads(response.read())["body"]), (201, "abcd"))

    def test_any_user_name_reaches_the_app(self):
        headers = plugin_proxy.identity(SECRET, "Łukasz@pve", "user", now=1700000000)
        self.assertEqual(headers["X-ProxMenux-User"], "%C5%81ukasz@pve")
        headers["X-ProxMenux-User"].encode("latin-1")
        expected = hmac.new(bytes.fromhex(SECRET), b"%C5%81ukasz@pve\nuser\n1700000000", hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-ProxMenux-Signature"], expected)

    def test_requests_with_a_body(self):
        response = self.signed_in().post("/plugins/demo/save", data=b'{"a": 1}',
                                         headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual((response.get_json()["method"], response.get_json()["body"]), ("POST", '{"a": 1}'))

    def test_a_stopped_app_answers_bad_gateway(self):
        monitor = Flask(__name__)
        closed = free_port()
        monitor.add_url_rule("/plugins/demo/", "x", lambda: plugin_proxy.proxy("demo", closed, SECRET))
        response = self.signed_in(monitor.test_client()).get("/plugins/demo/")
        self.assertEqual(response.status_code, 502)
        # The page can be shown inside the tab.
        self.assertEqual(response.headers["X-Frame-Options"], "SAMEORIGIN")

    def test_websockets_reach_the_app_with_the_identity(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        seen = {}

        def app():
            conn, _ = listener.accept()
            with conn:
                head = b""
                while b"\r\n\r\n" not in head:
                    head += conn.recv(1024)
                seen["head"] = head.decode()
                conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                             b"Set-Cookie: ws=1; Path=/\r\n\r\n")
                conn.sendall(b"echo " + conn.recv(1024))

        threading.Thread(target=app, daemon=True).start()
        ws_port = listener.getsockname()[1]
        monitor = Flask(__name__)
        monitor.add_url_rule("/plugins/demo/<path:rest>", "ws",
                             lambda rest: plugin_proxy.tunnel("demo", ws_port, SECRET), websocket=True)
        server = make_server("127.0.0.1", 0, monitor, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as client:
            client.sendall((f"GET /plugins/demo/socket HTTP/1.1\r\nHost: pve.example.com\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Key: x\r\nSec-WebSocket-Version: 13\r\n"
                            f"Cookie: {self.cookie('admin')}\r\n\r\n").encode())
            answer = b""
            while b"\r\n\r\n" not in answer:
                answer += client.recv(1024)
            self.assertTrue(answer.startswith(b"HTTP/1.1 101"), answer)
            self.assertIn(b"Set-Cookie: ws=1; Path=/plugins/demo/", answer)
            client.sendall(b"frame")
            self.assertEqual(client.recv(1024), b"echo frame")
        self.assertIn("X-ProxMenux-Role: admin", seen["head"])
        self.assertIn("Upgrade: websocket", seen["head"])
        self.assertNotIn(plugin_proxy.COOKIE, seen["head"])
        # Another site cannot open it.
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as other:
            other.sendall((f"GET /plugins/demo/socket HTTP/1.1\r\nHost: pve.example.com\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nOrigin: https://evil.example\r\n"
                           f"Cookie: {self.cookie('admin')}\r\n\r\n").encode())
            self.assertTrue(other.recv(1024).startswith(b"HTTP/1.1 403"))


if __name__ == "__main__":
    unittest.main()
