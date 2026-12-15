import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "AppImage/scripts"))

import plugin_collector  # noqa: E402
import plugins  # noqa: E402


def manifest(**changes):
    data = {
        "schema": 1, "id": "sample", "name": "Sample", "version": "1.0.0", "monitor_api": ">=1 <2",
        "products": ["pve"], "architectures": ["amd64"], "page": "hardware", "area": "node",
        "collector": {"command": ["collector/run.py"], "interval": 60, "timeout": 20},
        "contributes": [{"type": "block", "id": "power", "title": "power.title", "layout": [
            {"piece": "stat", "label": "power.package", "value": "package_w", "unit": "W"},
            {"piece": "table", "rows": "modules", "columns": [{"key": "size", "label": "Size", "format": "bytes"}]},
        ]}],
    }
    data.update(changes)
    return data


class CollectorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for patch in (mock.patch.object(plugins, "PLUGINS_DIR", str(self.root)),
                      mock.patch.object(plugins, "STATE_FILE", str(self.root / "state.json"))):
            patch.start()
            self.addCleanup(patch.stop)
        plugin_collector._results.clear()
        plugin_collector._last_run.clear()
        self.install(manifest())

    def install(self, data, enabled=True):
        folder = self.root / data["id"]
        (folder / "collector").mkdir(parents=True)
        (folder / "collector" / "run.py").write_text("print('{}')\n")
        (folder / "lang").mkdir()
        (folder / "lang" / "en.json").write_text(json.dumps({"power.title": "Power", "power.package": "Package"}))
        (folder / "lang" / "es.json").write_text(json.dumps({"power.title": "Consumo"}))
        (folder / "plugin.json").write_text(json.dumps(data))
        state = json.loads((self.root / "state.json").read_text()) if (self.root / "state.json").exists() else {}
        state[data["id"]] = {"enabled": enabled, "status": "installed"}
        (self.root / "state.json").write_text(json.dumps(state))

    def test_blocks_are_validated(self):
        self.assertEqual(plugins.validate(manifest(), "sample"), [])
        bad_piece = manifest(contributes=[{"type": "block", "id": "x", "title": "X", "layout": [{"piece": "html", "value": "a"}]}])
        self.assertIn("invalid contributes", plugins.validate(bad_piece, "sample"))
        self.assertIn("invalid contributes", plugins.validate(
            manifest(contributes=[{"type": "block", "id": "x", "title": "X",
                                   "layout": [{"piece": "stat", "label": "a", "value": "b", "format": "html"}]}]), "sample"))
        self.assertIn("invalid collector", plugins.validate(manifest(collector={"command": ["/bin/sh"], "interval": 60}), "sample"))
        self.assertIn("invalid collector", plugins.validate(
            manifest(collector={"command": ["collector/run.py"], "interval": 5}), "sample"))
        self.assertIn("blocks need a collector", plugins.validate(manifest(collector=None), "sample"))

    def test_results_are_parsed_strictly(self):
        result = plugin_collector.parse(json.dumps({
            "schema": 1, "status": "ok", "values": {"package_w": 10.2, "bad key!": 1, "nested": {"x": 1}},
            "rows": {"modules": [{"size": 1, "html": "<b>x</b>"}, "not a row"]}}))
        self.assertEqual(result["values"], {"package_w": 10.2, "nested": None})
        self.assertEqual(result["rows"], {"modules": [{"size": 1, "html": "<b>x</b>"}]})
        for output in ("nope", json.dumps({"schema": 2}), json.dumps({"schema": 1, "status": "fine"})):
            with self.assertRaises(ValueError):
                plugin_collector.parse(output)

    def test_the_collector_runs_isolated(self):
        plugin = plugins.installed()[0]
        props = plugin_collector._properties("sample", plugin["manifest"], "/x", 20)
        self.assertIn("DynamicUser=yes", props)
        self.assertIn("PrivateNetwork=yes", props)
        self.assertIn("ProtectSystem=strict", props)
        root = plugin_collector._properties("sample", manifest(permissions=["root", "network:any"]), "/x", 20)
        self.assertNotIn("DynamicUser=yes", root)
        self.assertNotIn("PrivateNetwork=yes", root)
        self.assertIn("ProtectSystem=strict", root)

    def test_a_failure_keeps_the_last_values(self):
        plugin = plugins.installed()[0]
        good = (0, json.dumps({"schema": 1, "values": {"package_w": 9.5}}).encode(), b"")
        with mock.patch.object(plugin_collector, "_run_command", return_value=good) as run:
            self.assertEqual(plugin_collector.collect(plugin)["values"], {"package_w": 9.5})
            argv = run.call_args[0][1]
            self.assertTrue(argv[-1].endswith("collector/run.py"))
        with mock.patch.object(plugin_collector, "_run_command", return_value=(1, b"", b"boom\nsensors not found")):
            result = plugin_collector.collect(plugin)
        self.assertEqual((result["status"], result["values"]), ("error", {"package_w": 9.5}))
        self.assertIn("sensors not found", result["message"])
        # Kept on disk for the next start of the Monitor.
        plugin_collector._results.clear()
        self.assertEqual(plugin_collector.result("sample")["values"], {"package_w": 9.5})

    def test_the_last_reading_survives_repeated_failures_and_a_restart(self):
        plugin = plugins.installed()[0]
        good = (0, json.dumps({"schema": 1, "values": {"package_w": 9.5}}).encode(), b"")
        with mock.patch.object(plugin_collector, "_run_command", return_value=good):
            read_at = plugin_collector.collect(plugin)["at"]
        failed = (1, b"", b"sensors not found")
        with mock.patch.object(plugin_collector, "_run_command", return_value=failed):
            plugin_collector.collect(plugin)
            second = plugin_collector.collect(plugin)
            self.assertEqual((second["status"], second["values"], second["at"]), ("error", {"package_w": 9.5}, read_at))
            # A restart of the Monitor: only what is on disk is left.
            plugin_collector._results.clear()
            third = plugin_collector.collect(plugin)
        self.assertEqual((third["status"], third["values"]), ("error", {"package_w": 9.5}))
        self.assertIn("sensors not found", third["message"])

    def test_a_first_failure_has_no_values(self):
        with mock.patch.object(plugin_collector, "_run_command", return_value=(1, b"", b"boom")):
            result = plugin_collector.collect(plugins.installed()[0])
        self.assertEqual((result["status"], result["values"]), ("error", {}))

    def test_page_blocks_in_the_language_of_the_user(self):
        with mock.patch.object(plugin_collector, "_run_command",
                               return_value=(0, json.dumps({"schema": 1, "values": {"package_w": 9.5}}).encode(), b"")):
            plugin_collector.collect(plugins.installed()[0])
        [block] = plugin_collector.page_blocks("hardware", lambda area: True, "es")
        self.assertEqual(block["title"], "Consumo")
        self.assertEqual(block["layout"][0]["label"], "Package")
        self.assertEqual(block["result"]["values"], {"package_w": 9.5})
        self.assertEqual(plugin_collector.page_blocks("hardware", lambda area: area != "node", "es"), [])
        self.assertEqual(plugin_collector.page_blocks("storage", lambda area: True), [])

    def test_only_enabled_plugins_are_collected_on_their_interval(self):
        self.install(manifest(id="other"), enabled=False)
        self.assertEqual([p["id"] for p in plugin_collector._due()], ["sample"])
        self.assertEqual(plugin_collector._due(), [])


if __name__ == "__main__":
    unittest.main()
