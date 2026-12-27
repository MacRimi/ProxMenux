"""An application whose image has no moving tag keeps a release tag and
follows newer ones; the index names the image and template it installs."""

import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "catalog"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "remote"))

from proxmenux_oci.catalog import Catalog
import oci_installation_state as state

ROLLING = {
    "id": "rolling-latest-image",
    "upstream_behavior": "A discovered Compose may pin a release tag or digest.",
    "native_lxc_behavior": "ProxMenux selects the same image repository with the latest tag for catalog installations.",
    "reason": "The automatic catalog intentionally offers rolling latest images; pinned versions belong to the future manual installer.",
    "behavioral_impact": "The installed release can be newer than the discovered Compose revision.",
    "validation": "pending-per-application",
}


def index():
    return json.loads((CATALOG / "index.json").read_text(encoding="utf-8"))["applications"]


def overlay_tracked():
    for path in sorted((CATALOG / "overlays").glob("*.json")):
        overlay = json.loads(path.read_text(encoding="utf-8"))
        if (overlay.get("lifecycle") or {}).get("version_tracking"):
            yield path.stem, overlay


class TrackedImports(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog(ROOT, catalog_dir=CATALOG)

    def test_a_regenerated_import_keeps_the_release_tag_and_its_tracking(self):
        tracked = dict(overlay_tracked())
        self.assertTrue(tracked)
        for app_id, overlay in tracked.items():
            with self.subTest(app=app_id):
                current = json.loads((CATALOG / "apps" / f"{app_id}.json").read_text(encoding="utf-8"))
                # What the CasaOS import writes before the overlay is laid over.
                imported = copy.deepcopy(current)
                repository = imported["container_contract"]["image"]["repository"]
                imported["container_contract"]["image"].update(reference=f"{repository}:latest", tag="latest")
                imported["lifecycle"].pop("version_tracking")
                adaptations = imported["proxmox"]["adaptations"]
                position = next(i for i, item in enumerate(adaptations) if item["id"] == "tracked-release-image")
                adaptations[position] = dict(ROLLING)
                self.catalog._apply_overlay(app_id, imported)
                expected = copy.deepcopy(current)
                self.catalog._apply_overlay(app_id, expected)
                self.assertEqual(imported, expected)
                self.assertEqual(current["container_contract"]["image"]["reference"],
                                 overlay["container_contract"]["image"]["reference"])
                self.assertEqual(current["lifecycle"]["version_tracking"], overlay["lifecycle"]["version_tracking"])

    def test_the_note_names_how_releases_are_followed(self):
        for sequential, impact in (("branch", "one release branch at a time"), (None, "the newest published release")):
            template = {"proxmox": {"adaptations": [dict(ROLLING)]},
                        "lifecycle": {"version_tracking": [{"repository": "example/app", "pattern": "^([0-9]+)$",
                                                            **({"sequential": sequential} if sequential else {})}]}}
            Catalog._describe_tracked_release(template)
            note = template["proxmox"]["adaptations"][0]
            self.assertEqual(note["id"], "tracked-release-image")
            self.assertIn(impact, note["behavioral_impact"])

    def test_an_import_without_a_moving_tag_follows_its_release_tags(self):
        for app_id, _ in overlay_tracked():
            with self.subTest(app=app_id):
                recipe = self.catalog.compose(app_id)
                tracking = state.declared_version_tracking(
                    recipe, state.image_repository(recipe["container_contract"]["image"]["reference"]))
                self.assertIsNotNone(tracking)
                self.assertIsNotNone(state.release(state.image_tag(recipe["container_contract"]["image"]["reference"]),
                                                   tracking))


class IndexEntries(unittest.TestCase):
    def test_every_entry_names_the_template_it_installs(self):
        for item in index():
            path = CATALOG / "apps" / f"{item['id']}.json"
            if path.is_file():
                with self.subTest(app=item["id"]):
                    self.assertEqual(item.get("template_id"),
                                     json.loads(path.read_text(encoding="utf-8"))["id"])

    def test_an_imported_entry_names_the_image_its_overlay_installs(self):
        catalog = Catalog(ROOT, catalog_dir=CATALOG)
        for item in index():
            image = catalog._overlay_image(item["id"])
            if image and item.get("template_family") == "imported-compose":
                with self.subTest(app=item["id"]):
                    self.assertEqual(item["main_image"], image)


if __name__ == "__main__":
    unittest.main()
