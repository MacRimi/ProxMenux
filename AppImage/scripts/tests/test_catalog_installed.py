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
