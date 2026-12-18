"""The sheet of a Community Scripts script is built from the published cache:
the Monitor never queries the Community Scripts API."""
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog_tab  # noqa: E402

ENTRY = {
    "slug": "app", "name": "App", "desc": "An app", "type": "lxc", "category_names": ["Media"],
    "script": "ct/app.sh", "port": 8080, "website": "https://app.example", "documentation": "https://docs.app.example",
    "config_path": "", "method_config_path": "/opt/app/.env",
    "resources": {"cpu": 2, "ram": 2048, "hdd": 8, "os": "debian", "version": "12"},
    "repository": "https://github.com/example/app", "version": "1.2.3",
    "last_update_commit": "2026-12-01", "script_updated": "2026-12-02",
}


class ScriptDetailTests(unittest.TestCase):
    def test_the_details_come_from_the_cache_without_network(self):
        with mock.patch.object(catalog_tab, "_scripts_raw", return_value=[ENTRY]), \
                mock.patch.object(catalog_tab, "_shot", return_value=""), \
                mock.patch.object(catalog_tab, "_cs_screens", return_value=[]), \
                mock.patch.object(catalog_tab, "_screens", return_value=([], [])), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("no network")):
            detail = catalog_tab._script_detail("app")
        self.assertEqual(detail["resources"], {"cores": 2, "memory_mb": 2048, "disk_gb": 8, "os": "debian 12"})
        self.assertEqual(detail["config_path"], "/opt/app/.env")
        self.assertEqual((detail["version"], detail["last_change"], detail["updated"]), ("1.2.3", "2026-12-01", "2026-12-02"))
        self.assertEqual(detail["links"]["repository"], "https://github.com/example/app")
        self.assertEqual(detail["links"]["website"], "https://app.example")

    def test_an_old_cache_without_the_new_fields_still_gives_a_sheet(self):
        old = {k: v for k, v in ENTRY.items() if k not in ("resources", "method_config_path", "repository", "version",
                                                          "last_update_commit", "script_updated")}
        with mock.patch.object(catalog_tab, "_scripts_raw", return_value=[old]), \
                mock.patch.object(catalog_tab, "_shot", return_value=""), \
                mock.patch.object(catalog_tab, "_cs_screens", return_value=[]), \
                mock.patch.object(catalog_tab, "_screens", return_value=([], [])), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("no network")):
            detail = catalog_tab._script_detail("app")
        self.assertEqual(detail["version"], "")
        self.assertEqual(detail["resources"], {"cores": None, "memory_mb": None, "disk_gb": None, "os": ""})


if __name__ == "__main__":
    unittest.main()
