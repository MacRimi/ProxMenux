import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "AppImage/scripts"))

import plugin_proxy  # noqa: E402
import plugins  # noqa: E402


def manifest(**changes):
    data = {
        "schema": 1, "id": "easyzfs", "name": "EasyZFS", "version": "2.9.31",
        "monitor_api": ">=1 <2", "products": ["pve"], "architectures": ["amd64", "arm64"],
        "page": "storage", "area": "node",
        "app": {"runtime": "host", "port": 8880, "modes": ["standalone"], "health": "/api/health"},
    }
    data.update(changes)
    return data


class PluginTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for patch in (mock.patch.object(plugins, "PLUGINS_DIR", str(self.root)),
                      mock.patch.object(plugins, "STATE_FILE", str(self.root / "state.json")),
                      mock.patch.object(plugins, "_port_free", lambda port: port != 8101)):
            patch.start()
            self.addCleanup(patch.stop)

    def install(self, data, folder=None, icon=None):
        path = self.root / (folder or data["id"])
        path.mkdir()
        (path / "plugin.json").write_text(json.dumps(data))
        if icon is not None:
            (path / "icon.svg").write_bytes(icon)

    def test_contract_versions(self):
        self.assertTrue(plugins.api_supported(">=1 <2"))
        self.assertTrue(plugins.api_supported("1"))
        self.assertFalse(plugins.api_supported(">=2"))
        self.assertFalse(plugins.api_supported("<1"))
        self.assertFalse(plugins.api_supported("~1"))
        self.assertFalse(plugins.api_supported(""))

    def test_a_valid_manifest_has_no_problems(self):
        self.assertEqual(plugins.validate(manifest(), "easyzfs"), [])

    def test_a_service_without_web_interface_and_its_hardware(self):
        service = manifest(page="apps", packages=["python3-venv", "caddy"],
                           requires={"label": "AOOSTAR WTR MAX", "dmi_product": ["WTR MAX"], "usb": ["0416:90a1"]})
        service["app"] = {"runtime": "host", "modes": ["standalone"], "install": ["app/install.sh"]}
        self.assertEqual(plugins.validate(service, "easyzfs"), [])
        cases = {
            "invalid packages": {"packages": ["Caddy; rm"]},
            "invalid requires": {"requires": {"dmi_product": ["WTR MAX"]}},
            "invalid requires.usb": {"requires": {"label": "x", "usb": ["0416-90a1"]}},
        }
        for problem, change in cases.items():
            self.assertIn(problem, plugins.validate(dict(service, **change), "easyzfs"), problem)
        self.assertIn("invalid requires", plugins.validate(dict(service, requires={"label": "x", "pci": ["1"]}), "easyzfs"))

    def test_screenshots_are_https_addresses(self):
        shot = "https://raw.githubusercontent.com/gnacho/easyzfs/main/assets/hero-en-dark.png"
        self.assertEqual(plugins.validate(manifest(screenshots=[shot]), "easyzfs"), [])
        for screenshots in (["http://example.com/a.png"], [shot] * 11, [shot, 3], shot, ['https://a/"onerror=x']):
            self.assertIn("invalid screenshots", plugins.validate(manifest(screenshots=screenshots), "easyzfs"))

    def test_manifest_problems(self):
        cases = {
            "id does not match its folder": (manifest(), "other"),
            "unknown page": (manifest(page="terminal"), "easyzfs"),
            "unknown area": (manifest(area="root"), "easyzfs"),
            "app.port is reserved": (manifest(app={"runtime": "host", "port": 8008, "modes": ["standalone"]}), "easyzfs"),
            "invalid app.modes": (manifest(app={"runtime": "host", "port": 8880, "modes": ["root"]}), "easyzfs"),
            "monitor_api does not include this Monitor": (manifest(monitor_api=">=2"), "easyzfs"),
        }
        for problem, (data, folder) in cases.items():
            self.assertIn(problem, plugins.validate(data, folder))
        self.assertIn("invalid id", plugins.validate(manifest(id="../x"), "x"))

    def test_an_invalid_plugin_cannot_be_enabled(self):
        self.install(manifest(page="terminal"))
        with self.assertRaises(plugins.PluginError):
            plugins.set_enabled("easyzfs", True)

    def set_state(self, plugin_id, **values):
        path = self.root / "state.json"
        state = json.loads(path.read_text()) if path.exists() else {}
        state[plugin_id] = dict(state.get(plugin_id) or {}, **values)
        path.write_text(json.dumps(state))

    def test_integrated_apps_show_in_their_page_by_area(self):
        self.install(manifest(), icon=b"<svg/>")
        self.set_state("easyzfs", mode="integrated", status="installed", enabled=False, app_secret="k" * 64)
        self.assertEqual(plugins.page_tabs("storage", lambda area: True), [])
        plugins.set_enabled("easyzfs", True)
        tabs = plugins.page_tabs("storage", lambda area: True)
        self.assertEqual([(t["id"], t["path"]) for t in tabs], [("easyzfs", "/plugins/easyzfs/")])
        self.assertTrue(tabs[0]["icon"].startswith("data:image/svg+xml;base64,"))
        self.assertNotIn("k" * 64, json.dumps(tabs))
        self.assertEqual(plugins.page_tabs("storage", lambda area: area != "node"), [])
        self.assertEqual(plugins.page_tabs("network", lambda area: True), [])
        self.assertEqual(plugins.app_target("easyzfs")["port"], 8880)
        # Standalone, busy or without its key, it is not served by the Monitor.
        for change in ({"mode": "standalone"}, {"status": "updating"}, {"app_secret": ""}):
            self.set_state("easyzfs", **change)
            self.assertIsNone(plugins.app_target("easyzfs"), change)
            self.assertEqual(plugins.page_tabs("storage", lambda area: True), [])
            self.set_state("easyzfs", mode="integrated", status="installed", app_secret="k" * 64)
        self.assertNotIn("app_secret", json.dumps(plugins.summary(plugins._find("easyzfs"))))

    def test_integrated_mode_needs_a_web_interface(self):
        self.assertIn("integrated mode needs app.port",
                      plugins.validate(manifest(app={"runtime": "host", "modes": ["integrated"]}), "easyzfs"))
        self.assertEqual(plugins.validate(manifest(app={"runtime": "host", "port": 8880,
                                                        "modes": ["integrated", "standalone"]}), "easyzfs"), [])

    def test_a_large_icon_is_left_out(self):
        self.install(manifest(), icon=b"x" * (plugins.ICON_MAX_BYTES + 1))
        self.assertEqual(plugins.icon("easyzfs"), "")

    def test_the_manifest_follows_the_readme(self):
        self.assertIn("invalid permissions", plugins.validate(manifest(permissions=["exec:/bin/sh"]), "easyzfs"))
        self.assertIn("invalid permissions", plugins.validate(manifest(permissions=["network:10.0.0.0/8"]), "easyzfs"))
        self.assertEqual(plugins.validate(manifest(permissions=["host:service", "root", "network:any",
                                                                "monitor:api:read"]), "easyzfs"), [])
        self.assertIn("unknown area", plugins.validate(manifest(area="menux"), "easyzfs"))
        for runtime in ("oci", "lxc", "vm"):
            self.assertEqual(plugins.validate(manifest(app={"runtime": runtime, "modes": ["standalone"]}), "easyzfs"), [])

    def test_a_failed_uninstall_can_be_removed_without_the_uninstaller(self):
        data = manifest()
        data["app"]["uninstall"] = ["app/install.sh", "--uninstall"]
        self.install(data)
        with self.assertRaises(plugins.PluginError):
            plugins.uninstall("easyzfs", force=True)
        self.assertEqual(plugins.uninstall("easyzfs"), "uninstall")
        plugins.finish_run("easyzfs", "uninstall", 1)
        self.assertEqual(plugins.status(plugins._find("easyzfs")), "uninstall_failed")
        with mock.patch("plugin_collector.forget"):
            self.assertIsNone(plugins.uninstall("easyzfs", force=True))
        self.assertFalse((self.root / "easyzfs").exists())
        self.assertNotIn("easyzfs", json.loads((self.root / "state.json").read_text()))


class SessionTests(unittest.TestCase):
    """The cookie of an integrated app and the identity the app receives."""

    def setUp(self):
        patch = mock.patch.object(plugin_proxy, "_key", lambda: b"monitor-key")
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_session_is_for_its_app_and_expires(self):
        value = plugin_proxy.issue("easyzfs", "Pedro", "admin")
        self.assertEqual(plugin_proxy.read("easyzfs", value)["u"], "Pedro")
        self.assertIsNone(plugin_proxy.read("proxdnx", value))
        raw, _, signature = value.partition(".")
        self.assertIsNone(plugin_proxy.read("easyzfs", raw + "." + "0" * len(signature)))
        self.assertIsNone(plugin_proxy.read("easyzfs", "nonsense"))
        forged = __import__("base64").urlsafe_b64encode(json.dumps(
            {"p": "easyzfs", "u": "x", "r": "admin", "e": 9999999999}).encode()).decode().rstrip("=")
        self.assertIsNone(plugin_proxy.read("easyzfs", forged + "." + signature))
        with mock.patch.object(plugin_proxy.time, "time", lambda: 4102444800):
            self.assertIsNone(plugin_proxy.read("easyzfs", value))

    def test_a_session_is_never_a_monitor_token(self):
        import jwt
        value = plugin_proxy.issue("easyzfs", "Pedro", "admin")
        with self.assertRaises(jwt.InvalidTokenError):
            jwt.decode(value, "monitor-key", algorithms=["HS256"])

    def test_the_role_follows_the_profile(self):
        import permissions
        self.assertEqual(plugin_proxy.role_of(permissions.permissions_of("admin"), "node"), "admin")
        self.assertEqual(plugin_proxy.role_of(permissions.permissions_of("operator"), "node"), "user")
        self.assertEqual(plugin_proxy.role_of(permissions.permissions_of("observer"), "node"), "viewer")
        self.assertIsNone(plugin_proxy.role_of(permissions.permissions_of("custom:apps:"), "node"))

    def test_the_identity_is_signed_with_the_key_of_the_plugin(self):
        import hashlib
        import hmac
        # The key is given as 64 hexadecimal characters and signs as its 32 bytes.
        key = "a1" * 32
        headers = plugin_proxy.identity(key, "Pedro", "viewer", now=1700000000)
        expected = hmac.new(bytes.fromhex(key), b"Pedro\nviewer\n1700000000", hashlib.sha256).hexdigest()
        self.assertEqual(headers, {"X-ProxMenux-User": "Pedro", "X-ProxMenux-Role": "viewer",
                                   "X-ProxMenux-Timestamp": "1700000000", "X-ProxMenux-Signature": expected})

    def test_cookies_of_the_app_stay_on_its_path(self):
        base = "/plugins/easyzfs/"
        self.assertEqual(plugin_proxy._cookie_on_path("sid=1; Path=/; Domain=example.com; HttpOnly", base),
                         "sid=1; HttpOnly; Path=/plugins/easyzfs/")
        self.assertEqual(plugin_proxy._cookie_on_path("sid=1; Path=/plugins/easyzfs/api", base),
                         "sid=1; Path=/plugins/easyzfs/api")
        self.assertIsNone(plugin_proxy._cookie_on_path("proxmenux_plugin=x; Path=/", base))
        self.assertEqual(plugin_proxy._without_private("a=1; proxmenux_plugin=x; PVEAuthCookie=t; b=2"), "a=1; b=2")
        self.assertIsNone(plugin_proxy._cookie_on_path("PVEAuthCookie=x; Path=/", base))
        self.assertEqual(plugin_proxy._location("http://127.0.0.1:8880/plugins/easyzfs/login", 8880, base),
                         "/plugins/easyzfs/login")
        self.assertEqual(plugin_proxy._location("http://127.0.0.1:8880/other", 8880, base), base)
        self.assertEqual(plugin_proxy._location("https://example.com/x", 8880, base), "https://example.com/x")


class AppVersionTests(unittest.TestCase):
    """The version shown is the one the app reports, not the package's."""

    def serve(self, status, body, only=None):
        import http.server
        import threading

        class App(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if only and self.path != only:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), App)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        plugins._app_versions.clear()
        return server.server_address[1]

    def plugin(self, port, state="installed", mode=None):
        data = manifest()
        data["app"] = dict(data["app"], port=port, version="/api/version")
        return {"id": "easyzfs", "manifest": data, "problems": [],
                "state": {"status": state, **({"mode": mode} if mode else {})}}

    def test_the_app_reports_its_version(self):
        port = self.serve(200, b'{"version": "2.9.33", "go": "1.24"}')
        self.assertEqual(plugins.app_version(self.plugin(port)), "2.9.33")

    def test_an_integrated_app_reports_it_under_its_base_path(self):
        port = self.serve(200, b'{"version": "2.9.34"}', only="/plugins/easyzfs/api/version")
        self.assertEqual(plugins.app_version(self.plugin(port, mode="integrated")), "2.9.34")
        plugins._app_versions.clear()
        self.assertEqual(plugins.app_version(self.plugin(port)), "")

    def test_no_version_when_the_app_asks_for_a_sign_in_or_answers_nonsense(self):
        for status, body in ((401, b'{"error": "unauthorized"}'), (200, b"<html>"), (200, b'{"version": "<b>x</b>"}')):
            port = self.serve(status, body)
            self.assertEqual(plugins.app_version(self.plugin(port)), "", body)
        port = self.serve(200, b'{"version": "1.0"}')
        self.assertEqual(plugins.app_version(self.plugin(port, state="installing")), "")


if __name__ == "__main__":
    unittest.main()
