"""Installation state changes independently of catalog and language caches."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog_tab as tab


class InstalledRecipes(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.helper = root / "remote" / "oci_catalog_installed.py"
        self.helper.parent.mkdir()
        self.enterContext(mock.patch.object(tab.lxc_apps, "_OCI_ENGINE_DIR", str(root)))
        self.catalog = self.enterContext(mock.patch.object(tab.lxc_apps, "oci_catalog_dir"))
        self.snapshot(root)

    def snapshot(self, root, slug="example"):
        root.mkdir(exist_ok=True)
        self.catalog.return_value = str(root)
        index = [{"id": slug, "title": "Same", "template": "one.json"},
                 {"id": "other", "title": "Same", "template": "two.json"},
                 {"id": "hidden", "hidden": True, "template": "one.json"}]
        for item in index:
            item["automatic_install_candidate"] = True
        (root / "index.json").write_text(json.dumps({"applications": index}))
        (root / "one.json").write_text('{"id":"base"}')
        (root / "two.json").write_text('{"id":"different"}')
        (root / "overlays").mkdir()
        (root / "overlays" / f"{slug}.json").write_text('{"id":"exact"}')

    def test_local_changes_and_new_catalog_without_an_index_template_id(self):
        self.helper.write_text('print(\'["exact", "private", "exact"]\')')
        self.assertEqual(tab.installed_oci(), {"installed": ["example"]})
        overlay = self.helper.parent.parent / "overlays" / "example.json"
        overlay.write_text('{"id":"replacement"}')
        self.assertEqual(tab.installed_oci(), {"installed": []})
        overlay.unlink()
        (overlay.parent.parent / "one.json").write_text('{"id":"exact"}')
        self.assertEqual(tab.installed_oci(), {"installed": ["example"]})
        self.snapshot(self.helper.parent / "new", "renamed")
        self.assertEqual(tab.installed_oci(), {"installed": ["renamed"]})
        self.helper.write_text('print("[]")')
        self.assertEqual(tab.installed_oci(), {"installed": []})

    def test_legacy_is_distinct_from_failure(self):
        self.assertFalse(tab.installed_oci()["supported"])
        self.helper.write_text('print("[null]")')
        with self.assertRaises(ValueError):
            tab.installed_oci()
        self.helper.write_text("raise SystemExit(1)")
        with self.assertRaises(subprocess.CalledProcessError):
            tab.installed_oci()


class InstallPlan(unittest.TestCase):
    def setUp(self):
        engine = Path(__file__).resolve().parents[3] / "oci"
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("src", "schemas"):
            (self.root / folder).symlink_to(engine / folder, target_is_directory=True)
        self.reader = self.root / "remote" / "oci_catalog_installed.py"
        self.reader.parent.mkdir()
        self.reader.write_text("def installed(): return {'image-gotify', 'private'}")
        self.enterContext(mock.patch.object(tab.lxc_apps, "_OCI_ENGINE_DIR", str(self.root)))
        self.enterContext(mock.patch.object(tab, "_product", return_value="pve"))
        self.version = self.enterContext(mock.patch.object(tab.subprocess, "check_output", return_value="9.3.1"))
        self.overlay = self.root / "catalog" / "overlays"
        self.overlay.mkdir(parents=True)
        self.source = self.root / "catalog" / "curated" / "gotify.json"
        self.source.parent.mkdir()
        self.source.write_bytes((engine / "catalog" / "curated" / "gotify.json").read_bytes())
        self.index = self.root / "catalog" / "index.json"
        entry = dict(automatic_install_candidate=True, template_family="curated-profile",
                     curated_path="catalog/curated/gotify.json", architectures=["amd64", "arm64"])
        items = [dict(entry, id=slug) for slug in ("one", "alias", "two")]
        items.extend([dict(entry, id="hidden", hidden=True),
                      dict(entry, id="manual", automatic_install_candidate=False),
                      dict(entry, id="gone", curated_path="catalog/curated/missing.json")])
        self.index.write_text(json.dumps({"applications": items}))
        (self.overlay / "two.json").write_text('{"id":"image-two"}')

    def test_queue_modes_only_for_ready_recipes(self):
        keys = ["oci:two", "oci:one", "oci:alias", "oci:missing"]
        items = tab.oci_install_plan(keys)["items"]
        self.assertIn("custom", items[0]["queue_modes"])
        self.assertEqual([row["queue_modes"] for row in items[1:]], [[], [], []])
        for bad in (["bad"], None, "custom"):
            with mock.patch.object(tab.subprocess, "run", return_value=mock.Mock(
                    stdout=json.dumps([{"status": "needs_input", "queue_modes": bad}]))):
                with self.assertRaises(ValueError):
                    tab.oci_install_plan(keys[:1])

    def test_one_live_read_and_selection_order_by_effective_recipe(self):
        keys = ["oci:two", "oci:one", "oci:two", "oci:alias", "oci:hidden",
                "oci:manual", "oci:gone", "oci:unknown"]
        with mock.patch.object(tab.subprocess, "run", wraps=subprocess.run) as read:
            plan = tab.oci_install_plan(keys)
            read.assert_called_once()
        self.version.assert_called_once()
        self.assertEqual([{k: row[k] for k in ("key", "status")} for row in plan["items"]], [
            {"key": key, "status": state} for key, state in zip(keys, [
                "needs_input", "installed", "duplicate", "duplicate",
                "unavailable", "unavailable", "unavailable", "unavailable"])])
        self.assertEqual(plan["interactive"], ["oci:two"])
        self.reader.write_text("def installed(): return set()")
        self.assertEqual(tab.oci_install_plan(keys)["interactive"], ["oci:two", "oci:one"])
        (self.overlay / "two.json").unlink()
        self.assertEqual(tab.oci_install_plan(keys)["interactive"], ["oci:two"])

    def test_pending_install_is_not_an_interactive_target_or_proof_of_success(self):
        keys = ["oci:one", "oci:alias", "oci:two"]
        self.reader.write_text("def installed(): return set()\n"
                               "def installation_inventory(): return set(), {'image-gotify'}")
        plan = tab.oci_install_plan(keys)
        self.assertEqual([item["status"] for item in plan["items"]],
                         ["unavailable", "duplicate", "needs_input"])
        self.assertEqual(plan["interactive"], ["oci:two"])
        self.reader.write_text("def installation_inventory(): return {'image-gotify'}, {'image-gotify'}")
        self.assertEqual(tab.oci_install_plan(keys)["items"][0]["status"], "installed")
        self.reader.write_text("def installation_inventory(): return set(), set()")
        self.assertEqual(tab.oci_install_plan(keys)["interactive"], ["oci:one", "oci:two"])

    def test_selection_uses_effective_architectures_without_enabling_blocked_entries(self):
        # The menu reads an enriched index. The preview pins the raw index,
        # where a recipe may still advertise the previous image's platforms.
        index = json.loads(self.index.read_text())
        index["applications"][0]["architectures"] = ["amd64"]
        self.index.write_text(json.dumps(index))
        for slug in ("one", "hidden", "manual"):
            (self.overlay / f"{slug}.json").write_text('{"catalog_ui":{"architectures":["arm64"]}}')
        (self.overlay / "two.json").write_text('{"id":"image-two","catalog_ui":{"architectures":["amd64"]}}')
        keys = ["oci:one", "oci:two", "oci:hidden", "oci:manual"]
        for arch, expected in (("arm64", ["needs_input", "unavailable"]),
                               ("amd64", ["unavailable", "needs_input"])):
            with self.subTest(architecture=arch):
                self.reader.write_text("from proxmenux_oci import cli\n"
                                       f"cli._host_architecture = lambda: {arch!r}\n"
                                       "def installed(): return set()\n")
                plan = tab.oci_install_plan(keys)
                self.assertEqual([item["status"] for item in plan["items"]],
                                 expected + ["unavailable", "unavailable"])

    def test_invalid_architecture_without_optional_schema_validator(self):
        self.reader.write_text("import sys\nsys.modules['jsonschema'] = None\ndef installed(): return set()\n")
        (self.overlay / "two.json").write_text('{"id":"image-two","catalog_ui":{"architectures":"amd64,arm64"}}')
        self.assertEqual(tab.oci_install_plan(["oci:two", "oci:one"])["interactive"], ["oci:one"])

    def test_unrelated_malformed_index_entries_do_not_block_the_selection(self):
        index = json.loads(self.index.read_text())
        index["applications"][:0] = [None, {}, {"id": [], "automatic_install_candidate": True}]
        self.index.write_text(json.dumps(index))
        self.assertEqual(tab.oci_install_plan(["oci:two"])["interactive"], ["oci:two"])

    def test_overlay_cannot_disguise_a_missing_or_blocked_recipe(self):
        keys = ["oci:two"]
        self.assertEqual(tab.oci_install_plan(keys)["interactive"], keys)
        for changes in ({"compatibility": {"automatic_install_candidate": False}},
                        {"catalog_ui": {"hidden": True}}, {"catalog_ui": {"architectures": ["unsupported"]}}):
            (self.overlay / "two.json").write_text(json.dumps({"id": "image-two", **changes}))
            self.assertEqual(tab.oci_install_plan(keys)["items"][0]["status"], "unavailable")
        (self.overlay / "two.json").write_text('{"id":"image-two"}')
        self.source.write_text('{"truncated":')
        self.assertEqual(tab.oci_install_plan(keys)["items"][0]["status"], "unavailable")
        self.source.unlink()
        self.assertEqual(tab.oci_install_plan(keys)["interactive"], [])

    def test_same_version_gate_as_the_oci_menu(self):
        for version, supported in (("9.0.2", False), ("9.1-1", True), ("10.0", True), ("unknown", False)):
            self.version.return_value = version
            self.assertEqual(tab._pve_supports_oci(), supported)

    def test_old_engine_broken_inventory_or_missing_index_is_not_an_empty_installation(self):
        with mock.patch.object(tab, "_product", return_value="pbs"):
            with self.assertRaises(RuntimeError):
                tab.oci_install_plan(["oci:one"])
        self.version.return_value = "8.4.0"
        with self.assertRaises(RuntimeError):
            tab.oci_install_plan(["oci:one"])
        self.version.return_value = "9.1.0"
        self.reader.write_text("def installed(): return [None]")
        with self.assertRaises(subprocess.CalledProcessError):
            tab.oci_install_plan(["oci:one"])
        self.reader.unlink()
        with self.assertRaises(subprocess.CalledProcessError):
            tab.oci_install_plan(["oci:one"])
        self.reader.write_text("def installed(): return set()")
        self.index.unlink()
        with self.assertRaises(subprocess.CalledProcessError):
            tab.oci_install_plan(["oci:one"])
        self.assertFalse(self.index.exists())
