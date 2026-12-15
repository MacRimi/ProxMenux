import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "AppImage/scripts"))

import plugin_firewall  # noqa: E402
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
        plugins._tabs_cache["entries"] = None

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

    def test_a_tab_gets_the_first_free_gateway_port(self):
        self.install(manifest())
        self.install(manifest(id="other", name="Other"))
        plugins.set_tab("easyzfs", True)
        plugins.set_enabled("easyzfs", True)
        plugins.set_tab("other", True)
        state = json.loads((self.root / "state.json").read_text())
        self.assertEqual(state["easyzfs"]["gateway_port"], 8100)
        self.assertEqual(state["other"]["gateway_port"], 8102)

    def test_only_enabled_plugins_with_a_tab_show_and_by_area(self):
        self.install(manifest(), icon=b"<svg/>")
        self.assertEqual(plugins.page_tabs("storage", lambda area: True), [])
        plugins.set_tab("easyzfs", True)
        self.assertEqual(plugins.page_tabs("storage", lambda area: True), [])
        plugins.set_enabled("easyzfs", True)
        tabs = plugins.page_tabs("storage", lambda area: True)
        self.assertEqual([(t["id"], t["port"]) for t in tabs], [("easyzfs", 8100)])
        self.assertTrue(tabs[0]["icon"].startswith("data:image/svg+xml;base64,"))
        self.assertEqual(plugins.page_tabs("storage", lambda area: area != "node"), [])
        self.assertEqual(plugins.page_tabs("network", lambda area: True), [])

    def test_a_large_icon_is_left_out(self):
        self.install(manifest(), icon=b"x" * (plugins.ICON_MAX_BYTES + 1))
        self.assertEqual(plugins.icon("easyzfs"), "")

    def test_frame_sources_use_the_host_of_the_browser(self):
        self.install(manifest())
        plugins.set_tab("easyzfs", True)
        plugins.set_enabled("easyzfs", True)
        with mock.patch.object(plugins, "_gateway_scheme", lambda: "https"):
            self.assertEqual(plugins.frame_sources("192.168.0.50:8008"), ["https://192.168.0.50:8100"])
            # Behind a reverse proxy: the name the browser used, the scheme of the gateway.
            self.assertEqual(plugins.frame_sources("pve.example.com"), ["https://pve.example.com:8100"])
            self.assertEqual(plugins.page_tabs("storage", lambda area: True)[0]["scheme"], "https")
        with mock.patch.object(plugins, "_gateway_scheme", lambda: "http"):
            self.assertEqual(plugins.frame_sources("[fd00::5]:8008"), ["http://[fd00::5]:8100"])
            self.assertEqual(plugins.frame_sources("pve.lan"), ["http://pve.lan:8100"])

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

    def test_a_container_app_has_no_tab_yet(self):
        self.install(manifest(app={"runtime": "lxc", "port": 8880, "modes": ["standalone"]}))
        with self.assertRaises(plugins.PluginError):
            plugins.set_tab("easyzfs", True)


class FirewallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.host_fw = self.root / "host.fw"
        for patch in (mock.patch.object(plugin_firewall.security_manager, "HOST_FW_DIR", str(self.root)),
                      mock.patch.object(plugin_firewall.security_manager, "CLUSTER_FW", str(self.root / "cluster.fw")),
                      mock.patch.object(plugin_firewall.security_manager, "_pve_firewall_apply", lambda: (0, "", ""))):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_gateway_port_copies_the_monitor_rule(self):
        self.host_fw.write_text("[OPTIONS]\nenable: 1\n\n[RULES]\n\n"
                                "IN ACCEPT -source 192.168.0.0/24 -p tcp -dport 8008 -log nolog # ProxMenux Monitor\n")
        self.assertTrue(plugin_firewall.open_port(8100, "easyzfs"))
        self.assertTrue(plugin_firewall.open_port(8100, "easyzfs"))
        lines = self.host_fw.read_text().splitlines()
        rule = "IN ACCEPT -source 192.168.0.0/24 -p tcp -dport 8100 -log nolog # ProxMenux plugin easyzfs"
        self.assertEqual(lines.count(rule), 1)
        self.assertEqual(lines[lines.index("[RULES]") + 1], rule)
        self.assertTrue(plugin_firewall.close_port(8100))
        self.assertNotIn(rule, self.host_fw.read_text())
        self.assertIn("-dport 8008", self.host_fw.read_text())

    def test_a_monitor_rule_with_several_ports(self):
        for ports in ("8006,8008", "8000:8010", "22,8006:8008"):
            self.host_fw.write_text(f"[RULES]\nIN ACCEPT -source 10.0.0.0/8 -p tcp -dport {ports} -log nolog\n")
            self.assertTrue(plugin_firewall.open_port(8100, "easyzfs"), ports)
            self.assertIn("IN ACCEPT -source 10.0.0.0/8 -p tcp -dport 8100 -log nolog # ProxMenux plugin easyzfs",
                          self.host_fw.read_text().splitlines())
        self.host_fw.write_text("[RULES]\nIN ACCEPT -p tcp -dport 8006,18008 -log nolog\n")
        self.assertFalse(plugin_firewall.open_port(8100, "easyzfs"))

    def test_without_a_monitor_rule_nothing_is_added(self):
        self.host_fw.write_text("[OPTIONS]\nenable: 1\n")
        self.assertFalse(plugin_firewall.open_port(8100, "easyzfs"))
        self.assertEqual(self.host_fw.read_text(), "[OPTIONS]\nenable: 1\n")

class AppVersionTests(unittest.TestCase):
    """The version shown is the one the app reports, not the package's."""

    def serve(self, status, body):
        import http.server
        import threading

        class App(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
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

    def plugin(self, port, state="installed"):
        data = manifest()
        data["app"] = dict(data["app"], port=port, version="/api/version")
        return {"id": "easyzfs", "manifest": data, "problems": [], "state": {"status": state}}

    def test_the_app_reports_its_version(self):
        port = self.serve(200, b'{"version": "2.9.33", "go": "1.24"}')
        self.assertEqual(plugins.app_version(self.plugin(port)), "2.9.33")

    def test_no_version_when_the_app_asks_for_a_sign_in_or_answers_nonsense(self):
        for status, body in ((401, b'{"error": "unauthorized"}'), (200, b"<html>"), (200, b'{"version": "<b>x</b>"}')):
            port = self.serve(status, body)
            self.assertEqual(plugins.app_version(self.plugin(port)), "", body)
        port = self.serve(200, b'{"version": "1.0"}')
        self.assertEqual(plugins.app_version(self.plugin(port, state="installing")), "")


if __name__ == "__main__":
    unittest.main()
