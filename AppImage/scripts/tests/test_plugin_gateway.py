import http.client
import http.server
from pathlib import Path
import socket
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "AppImage/scripts"))

import plugin_gateway  # noqa: E402


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class App(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b"hello " + self.headers.get("Cookie", "").encode()
        self.send_response(200)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(201)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.app_port = free_port()
        app = http.server.ThreadingHTTPServer(("127.0.0.1", self.app_port), App)
        threading.Thread(target=app.serve_forever, daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        plugin_gateway.configure(monitor_port=8008)
        self.gateway_port = free_port()
        gateway = plugin_gateway._start({"id": "app", "gateway_port": self.gateway_port, "app_port": self.app_port})
        self.addCleanup(gateway.server_close)
        self.addCleanup(gateway.shutdown)

    def request(self, method="GET", body=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.gateway_port, timeout=5)
        headers = {"Host": host or f"192.168.0.50:{self.gateway_port}", "Cookie": "session=1"}
        conn.request(method, "/", body=body, headers=headers)
        response = conn.getresponse()
        return response, response.read()

    def test_only_the_monitor_may_embed_the_app(self):
        response, body = self.request()
        self.assertEqual(response.status, 200)
        self.assertEqual(body, b"hello session=1")
        self.assertIsNone(response.getheader("X-Frame-Options"))
        self.assertEqual(response.getheader("Content-Security-Policy"),
                         "default-src 'self'; frame-ancestors http://192.168.0.50:8008")

    def test_requests_with_a_body_reach_the_app(self):
        response, body = self.request("POST", body=b'{"a": 1}')
        self.assertEqual(response.status, 201)
        self.assertEqual(body, b'{"a": 1}')

    def test_a_stopped_app_answers_bad_gateway(self):
        plugin_gateway.configure(monitor_port=8008)
        port = free_port()
        gateway = plugin_gateway._start({"id": "down", "gateway_port": port, "app_port": free_port()})
        self.addCleanup(gateway.server_close)
        self.addCleanup(gateway.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/")
        self.assertEqual(conn.getresponse().status, 502)


if __name__ == "__main__":
    unittest.main()
