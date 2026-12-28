"""An item of the Monitor's Catalog tab ends where its own flow does, and the
commands it runs get no variable that bash reads on its own: `pct` and `qm`
run in Perl's taint mode, which refuses to run any command with BASH_ENV set."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
UTILS = ROOT / "scripts" / "utils.sh"


class CatalogItemTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        menus = Path(temp.name) / "scripts" / "menus"
        menus.mkdir(parents=True)
        self.target, self.other = menus / "target.sh", menus / "other.sh"
        for script in (self.target, self.other):
            script.write_text(f'source "{UTILS}"\necho drawn\n')

    def run_menu(self, script, catalog=True):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PROXMENUX_CATALOG")}
        if catalog:
            env.update(PROXMENUX_CATALOG="1", PROXMENUX_CATALOG_TARGET=str(self.target))
        return subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=30)

    def test_the_menu_the_item_opened_is_drawn(self):
        self.assertIn("drawn", self.run_menu(self.target).stdout)

    def test_any_other_menu_ends_instead_of_being_drawn(self):
        result = self.run_menu(self.other)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("drawn", result.stdout)

    def test_outside_the_catalog_every_menu_is_drawn(self):
        self.assertIn("drawn", self.run_menu(self.other, catalog=False).stdout)

    def test_queue_reaches_the_normal_oci_launcher_as_one_argument(self):
        base = self.target.parents[2]
        path = base / "scripts/oci/oci_manager_apps.sh"
        path.parent.mkdir()
        path.write_text('printf "%s\\n" "$PROXMENUX_CATALOG" "$#" "$@"\nexit 130\n')
        (base / "utils.sh").write_text("load_language() { :; }\ninitialize_cache() { :; }\n")
        source = (ROOT / "scripts/catalog/run_item.sh").read_text()
        raw = "custom:it-tools,unattended:cyberchef"
        result = subprocess.run(["bash", "-c", source.replace("/usr/local/share/proxmenux", str(base))],
                                env={"PATH": os.environ["PATH"], "KIND": "oci-queue", "ITEM": raw},
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 130)
        self.assertEqual(result.stdout.splitlines(), ["1", "2", "--install-queue", raw])

    def test_the_item_passes_down_no_bash_env(self):
        launcher = (ROOT / "scripts" / "catalog" / "run_item.sh").read_text(encoding="utf-8")
        self.assertNotIn("export BASH_ENV", launcher)
        self.assertFalse((ROOT / "scripts" / "catalog" / "catalog_env.sh").exists())


class PluginCommandTests(unittest.TestCase):
    """The command of a plugin gets the mode and, integrated, where the
    Monitor serves its app, where it listens and the key that signs who
    opens it."""

    def setUp(self):
        launcher = (ROOT / "scripts" / "catalog" / "run_item.sh").read_text(encoding="utf-8")
        self.launcher = launcher
        self.snippet = launcher.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.plugins = Path(temp.name) / "plugins"
        for plugin_id, port in (("demo", 8123), ("solo", 8124)):
            folder = self.plugins / plugin_id / "app"
            folder.mkdir(parents=True)
            (folder / "install.sh").write_text("#!/bin/bash\n")
            (folder.parent / "plugin.json").write_text(
                '{"app": {"port": %d, "install": ["app/install.sh", "--yes"]}}' % port)
        (self.plugins / "state.json").write_text(
            '{"demo": {"mode": "integrated", "app_secret": "k1"}, "solo": {"mode": "standalone", "app_secret": "k2"}}')

    def command(self, plugin_id):
        result = subprocess.run(["python3", "-I", "-", str(self.plugins / plugin_id), "install"], input=self.snippet,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split("\0")

    def test_an_integrated_app_gets_its_path_address_and_key(self):
        fields = self.command("demo")
        self.assertEqual(fields[:6], ["integrated", "", "", "/plugins/demo/", "127.0.0.1:8123", "k1"])
        self.assertTrue(fields[7].endswith("app/install.sh"))
        self.assertEqual(fields[8], "--yes")

    def test_a_standalone_app_gets_none_of_them(self):
        self.assertEqual(self.command("solo")[:6], ["standalone", "", "", "", "", ""])

    def test_the_command_receives_them_in_its_environment(self):
        for name, index in (("PROXMENUX_BASE_PATH", 3), ("PROXMENUX_LISTEN", 4), ("PROXMENUX_PLUGIN_SECRET", 5)):
            self.assertIn(f'{name}="${{command[{index}]}}"', self.launcher)
        self.assertIn('"${command[@]:6}"', self.launcher)


if __name__ == "__main__":
    unittest.main()
