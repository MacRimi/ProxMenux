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
        self.assertEqual(plugins.frame_sources("https", "192.168.0.50:8008"), ["https://192.168.0.50:8100"])
        self.assertEqual(plugins.frame_sources("http", "[fd00::5]:8008"), ["http://[fd00::5]:8100"])
        self.assertEqual(plugins.frame_sources("http", "pve.lan"), ["http://pve.lan:8100"])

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

    def test_without_a_monitor_rule_nothing_is_added(self):
        self.host_fw.write_text("[OPTIONS]\nenable: 1\n")
        self.assertFalse(plugin_firewall.open_port(8100, "easyzfs"))
        self.assertEqual(self.host_fw.read_text(), "[OPTIONS]\nenable: 1\n")


if __name__ == "__main__":
    unittest.main()
