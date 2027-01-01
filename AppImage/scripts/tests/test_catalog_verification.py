"""The Catalog card shows the real tests recorded in verification.json, with
the same rules the CLI uses to mark an OCI application as Verified."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import catalog_tab  # noqa: E402

INDEX = [
    {"id": "lab-app", "title": "Lab App", "automatic_install_candidate": True,
     "template_status": "generated-unvalidated", "architectures": ["amd64"]},
    {"id": "community-app", "title": "Community App", "automatic_install_candidate": True,
     "template_status": "generated-unvalidated", "architectures": ["amd64"]},
    {"id": "unvalidated", "title": "Unvalidated", "automatic_install_candidate": True,
     "template_status": "generated-unvalidated", "architectures": ["amd64"]},
    {"id": "not-installable", "title": "Not installable", "automatic_install_candidate": False,
     "template_status": "generated-unvalidated", "architectures": ["amd64"]},
    {"id": "stale-community", "title": "Stale community", "automatic_install_candidate": True,
     "community_tested": {"by": "OldTester"}, "architectures": ["amd64"]},
    {"id": "invalid-report", "title": "Invalid report", "automatic_install_candidate": True,
     "template_status": "generated-unvalidated", "architectures": ["amd64"]},
]
COMMUNITY = {
    "by": "WRCAs",
    "date": "2026-12-06",
    "report": "https://github.com/MacRimi/ProxMenux/issues/777",
    "digest": "df18b2cd",
    "scenario": "Advanced configuration · Volume on Proxmox storage · Static address",
}
VERIFICATION = {
    "applications": {
        "lab-app": {"status": "laboratory-validated"},
        "community-app": {"community_tested": COMMUNITY},
        "not-installable": {"status": "laboratory-validated"},
        # Rewriting a cached catalog can leave its modification time unchanged.
        "invalid-report": {"community_tested": {**COMMUNITY, "report": "javascript:alert(1)"}},
    }
}


class CatalogVerificationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "verification.json").write_text(json.dumps(VERIFICATION), encoding="utf-8")
        for patch in (
                mock.patch.object(catalog_tab.lxc_apps, "oci_catalog_dir", return_value=str(self.root)),
                mock.patch.object(catalog_tab, "_oci_index", return_value=INDEX),
                mock.patch.object(catalog_tab, "_catalog_recipes", return_value=({}, {}, {})),
                mock.patch.object(catalog_tab, "_shot", return_value=""),
                mock.patch.object(catalog_tab, "_translations", return_value={})):
            patch.start()
            self.addCleanup(patch.stop)
        self.items = {item["id"]: catalog_tab._oci_item(item)
                      for item in INDEX}

    def test_a_lab_test_overrides_an_unvalidated_index(self):
        item = self.items["lab-app"]
        self.assertTrue(item["tested"])
        self.assertEqual(item["verification"], {"laboratory": True})

    def test_a_community_test_brings_its_details(self):
        item = self.items["community-app"]
        self.assertTrue(item["tested"])
        self.assertFalse(item["verification"]["laboratory"])
        self.assertEqual(item["verification"]["community"], COMMUNITY)

    def test_an_app_without_a_real_test_is_not_verified(self):
        for app_id in ("unvalidated", "stale-community"):
            with self.subTest(app_id=app_id):
                self.assertFalse(self.items[app_id]["tested"])
                self.assertIsNone(self.items[app_id]["verification"])

    def test_a_lab_test_of_a_non_installable_app_is_not_verified(self):
        self.assertFalse(self.items["not-installable"]["tested"])

    def test_an_invalid_report_link_is_not_exposed(self):
        item = self.items["invalid-report"]
        self.assertTrue(item["tested"])
        community = item["verification"]["community"]
        self.assertNotIn("report", community)
        self.assertEqual(community, {k: v for k, v in COMMUNITY.items() if k != "report"})

    def test_without_verification_json_the_index_fields_are_used(self):
        (self.root / "verification.json").unlink()
        raw = dict(INDEX[4], community_tested={"by": "WRCAs"})
        item = catalog_tab._oci_item(raw)
        self.assertTrue(item["tested"])
        self.assertEqual(item["verification"], {"laboratory": False,
                                                "community": {"by": "WRCAs"}})


class InstalledOciVerificationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        index = {"applications": [
            {"id": "acestream-http-proxy", "template_id": "image-acestream-http-proxy",
             "automatic_install_candidate": True, "template_status": "generated-unvalidated"},
            {"id": "adguard-home", "template_id": "image-adguard-home",
             "automatic_install_candidate": True, "template_status": "generated-unvalidated"},
        ]}
        verification = {"applications": {
            "acestream-http-proxy": {"community_tested": COMMUNITY},
            "adguard-home": {"status": "laboratory-validated"},
        }}
        (self.root / "index.json").write_text(json.dumps(index), encoding="utf-8")
        (self.root / "verification.json").write_text(json.dumps(verification), encoding="utf-8")
        patch = mock.patch.object(catalog_tab.lxc_apps, "oci_catalog_dir", return_value=str(self.root))
        patch.start()
        self.addCleanup(patch.stop)

    def test_an_installed_oci_app_carries_the_catalog_verification(self):
        summary = catalog_tab.lxc_apps._summarise_app({
            "id": "f3ed29acec50", "name": "AceStream HTTP Proxy", "installed_via": "oci_image",
            "helper_slug": "image-acestream-http-proxy", "state": {},
        }, {"vmid": 100, "template": {"id": "image-acestream-http-proxy"}})
        self.assertEqual(summary["verification"], {"laboratory": False, "community": COMMUNITY})

    def test_a_lab_app_is_verified_in_the_installed_summary(self):
        summary = catalog_tab.lxc_apps._summarise_app({
            "id": "x", "name": "AdGuard Home", "installed_via": "oci_image",
            "helper_slug": "image-adguard-home", "state": {},
        }, {"vmid": 100, "template": {"id": "image-adguard-home"}})
        self.assertEqual(summary["verification"], {"laboratory": True})

    def test_the_installation_record_says_which_recipe_was_installed(self):
        app = {"id": "x", "name": "App", "installed_via": "oci_image",
               "helper_slug": "image-adguard-home", "state": {}}
        stack = {"vmid": 100, "template": {"id": "image-server"},
                 "stack": {"template": {"id": "image-adguard-home"}},
                 "stack_member": {"primary_vmid": 100, "name": "server"}}
        member = {"vmid": 101, "template": {"id": "image-adguard-home"},
                  "stack_member": {"primary_vmid": 100, "name": "adguard-home"}}
        custom = {"vmid": 100, "template": {"id": "image-adguard-home",
                                            "proxmox": {"custom_definition": True}}}
        summarise = catalog_tab.lxc_apps._summarise_app
        self.assertEqual(summarise(app, stack)["verification"], {"laboratory": True})
        self.assertNotIn("verification", summarise(app, member))
        self.assertNotIn("verification", summarise(app, custom))

    def test_a_non_oci_or_unknown_app_has_no_verification(self):
        plain = catalog_tab.lxc_apps._summarise_app({"id": "x", "name": "Plain", "installed_via": "manual", "state": {}})
        unknown = catalog_tab.lxc_apps._summarise_app({
            "id": "x", "name": "Other", "installed_via": "oci_image", "helper_slug": "image-other", "state": {}},
            {"vmid": 100, "template": {"id": "image-other"}})
        self.assertNotIn("verification", plain)
        self.assertNotIn("verification", unknown)


if __name__ == "__main__":
    unittest.main()
