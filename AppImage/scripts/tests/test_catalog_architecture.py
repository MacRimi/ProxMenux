"""On an ARM host the Catalog tab offers only what declares ARM support; an
amd64 host keeps every item."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import catalog_tab  # noqa: E402

SCRIPTS_CS = {
    "adguard": {"slug": "adguard", "name": "AdGuard", "type": "lxc", "has_arm": True, "execute_in": []},
    "plex": {"slug": "plex", "name": "Plex", "type": "lxc", "has_arm": False, "execute_in": []},
}
OCI = [
    {"id": "jellyfin", "title": "Jellyfin", "architectures": ["amd64", "arm64"], "automatic_install_candidate": True},
    {"id": "frigate", "title": "Frigate", "architectures": ["amd64"], "automatic_install_candidate": True},
]
# The menu's own options, as the menu search lists them: only an option that
# cannot run everywhere declares its architectures.
OPTIONS = [
    {"key": "truenas", "title": "TrueNAS SCALE", "group": "app", "architectures": ["amd64"]},
    {"key": "cloudvm", "title": "Create VM from cloud image", "section": "Create VM", "architectures": []},
    {"key": "nvidia", "title": "Install/Update NVIDIA Drivers", "section": "Hardware", "architectures": ["amd64"]},
    {"key": "disks", "title": "Format / Wipe Physical Disk", "section": "Hardware"},
]
SECTIONS = [{"name": "Create VM"}, {"name": "Hardware"}]


class CatalogArchitectureTests(unittest.TestCase):
    def listed(self, architecture, options=(), sections=()):
        with mock.patch.object(catalog_tab, "_host_architecture", return_value=architecture), \
                mock.patch.object(catalog_tab, "_product", return_value="pve"), \
                mock.patch.object(catalog_tab, "_script_entries", return_value=SCRIPTS_CS), \
                mock.patch.object(catalog_tab, "_oci_index", return_value=OCI), \
                mock.patch.object(catalog_tab, "_translations", return_value={}), \
                mock.patch.object(catalog_tab, "_sections", return_value=list(sections)), \
                mock.patch.object(catalog_tab, "_options", return_value=list(options)), \
                mock.patch.object(catalog_tab, "_catalog_recipes", return_value=({}, {}, {})), \
                mock.patch.object(catalog_tab, "_shot", return_value=""), \
                mock.patch.object(catalog_tab, "_refresh_catalog", return_value=False), \
                mock.patch.object(catalog_tab.lxc_apps, "oci_catalog_dir", return_value="/catalog/main"):
            return sorted(item["key"] for item in catalog_tab.list_items("en")["items"])

    def test_an_arm_host_is_offered_only_what_runs_on_arm(self):
        self.assertEqual(self.listed("arm64"), ["cs:adguard", "oci:jellyfin"])

    def test_an_amd64_host_keeps_every_item(self):
        self.assertEqual(self.listed("amd64"), ["cs:adguard", "cs:plex", "oci:frigate", "oci:jellyfin"])

    def test_an_arm_host_is_offered_only_the_menu_options_that_run_on_arm(self):
        listed = [key for key in self.listed("arm64", OPTIONS, SECTIONS) if key.startswith("pmx:")]
        self.assertEqual(listed, ["pmx:cloudvm", "pmx:disks"])

    def test_an_amd64_host_keeps_every_menu_option_with_where_it_runs(self):
        self.assertEqual([key for key in self.listed("amd64", OPTIONS, SECTIONS) if key.startswith("pmx:")],
                         ["pmx:cloudvm", "pmx:disks", "pmx:nvidia", "pmx:truenas"])
        self.assertEqual(catalog_tab._option_item(OPTIONS[0])["architectures"], ["amd64"])
        self.assertEqual(catalog_tab._option_item(OPTIONS[3])["architectures"], [])


class CatalogRecipeArchitectureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.host = "arm64"
        for patch in (
            mock.patch.object(catalog_tab.lxc_apps, "oci_catalog_dir", side_effect=lambda: str(self.root)),
            mock.patch.multiple(catalog_tab, _product=lambda: "pve", _host_architecture=lambda: self.host,
                                _translations=lambda lang: {}, _script_entries=lambda: {},
                                _options=lambda lang: [], _sections=lambda lang: [], _refresh_catalog=lambda: False,
                                _news=lambda: {"dates": {}, "days": 0}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def catalog(self, entries):
        items = []
        for app_id, indexed, base, override in entries:
            path = f"apps/{app_id}.json"
            items.append({"id": app_id, "automatic_install_candidate": True,
                          "architectures": indexed, "template": path})
            for name, architectures in ((path, base), (f"overlays/{app_id}.json", override)):
                if architectures is not None:
                    target = self.root / name
                    target.parent.mkdir(exist_ok=True, parents=True)
                    target.write_text(json.dumps({"catalog_ui": {"architectures": architectures}}))
        (self.root / "index.json").write_text(json.dumps({"applications": items}))

    def listed(self):
        return {i["id"]: i["architectures"] for i in catalog_tab.list_items()["items"]}

    def test_recipe_adds_or_removes_arm_on_cards_and_sheets(self):
        both = ["amd64", "arm64"]
        self.catalog([("removed", both, both, ["amd64"]),
                      ("added", ["amd64"], ["amd64"], ["arm64", "armhf", "amd64"]),
                      ("base", ["amd64"], both, None),
                      ("empty", both, both, []),
                      ("malformed", both, both, 42),
                      ("index-only", both, None, None)])
        self.assertEqual(self.listed(), {"added": both, "base": both, "index-only": both})
        for app_id, architectures, installable in (("removed", ["amd64"], False), ("added", both, True)):
            detail = catalog_tab.item_detail("oci", app_id)
            self.assertEqual(detail["architectures"], architectures)
            self.assertEqual(detail["installable"], installable)
        self.host = "amd64"
        self.assertEqual(self.listed(), {"removed": ["amd64"], "added": both, "base": both,
                                         "empty": [], "malformed": [], "index-only": both})
        self.assertTrue(catalog_tab.item_detail("oci", "removed")["installable"])

    def test_amd64_lists_arm_only_recipes_but_only_arm_can_install_them(self):
        self.catalog([("arm-only", ["amd64", "arm64"], ["arm64"], None)])
        for host in ("amd64", "arm64"):
            with self.subTest(host=host):
                self.host = host
                self.assertEqual(self.listed(), {"arm-only": ["arm64"]})
                detail = catalog_tab.item_detail("oci", "arm-only")
                self.assertEqual(detail["installable"], host == "arm64")

    def test_install_requires_the_recipe_to_declare_host_support(self):
        both = ["amd64", "arm64"]
        self.catalog([("empty", both, [], None), ("invalid", both, "amd64 arm64", None),
                      ("missing", both, None, None), ("other", both, ["armhf"], None),
                      ("unindexed", None, both, None)])
        for self.host in ("amd64", "arm64"):
            for app_id in ("empty", "invalid", "missing", "other", "unindexed"):
                with self.subTest(host=self.host, app=app_id):
                    detail = catalog_tab.item_detail("oci", app_id)
                    self.assertEqual(detail["installable"], app_id == "unindexed")

    def test_cards_reuse_recipe_reads_until_the_catalog_changes(self):
        self.catalog([("example", ["amd64"], ["amd64"], ["arm64"])])
        with mock.patch.object(catalog_tab, "_oci_template", wraps=catalog_tab._oci_template) as load:
            self.assertEqual(self.listed(), {"example": ["arm64"]})
            self.assertEqual(self.listed(), {"example": ["arm64"]})
            self.assertEqual(load.call_count, 1)
            self.root /= "next"
            self.catalog([("example", ["arm64"], ["arm64"], ["amd64"])])
            self.assertEqual(self.listed(), {})
            self.assertEqual(load.call_count, 2)


class CatalogGpuTests(unittest.TestCase):
    """The sheet says what a recipe needs of a GPU, from the recipe itself."""

    def need(self, app_id):
        recipe = SCRIPTS.parents[1] / "oci" / "catalog" / "apps" / f"{app_id}.json"
        return catalog_tab._gpu_need(json.loads(recipe.read_text(encoding="utf-8")))

    def test_what_each_recipe_needs(self):
        self.assertEqual(self.need("open-webui-cuda"), "nvidia")
        self.assertEqual(self.need("plex-official"), "optional")
        self.assertEqual(self.need("ollama"), "optional")
        self.assertEqual(self.need("open-webui"), "")
        self.assertEqual(self.need("jellyfin"), "optional")
        self.assertEqual(self.need("convertx"), "")


if __name__ == "__main__":
    unittest.main()
