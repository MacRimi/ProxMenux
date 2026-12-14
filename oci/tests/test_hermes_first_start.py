"""After an image change Hermes migrates its configuration and rebuilds the
dependencies of its plugins before any service starts: its first start has
time for that, in every catalog file that carries the check."""

import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402

CATALOG = ROOT / "catalog"


def walk(value, found, name):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "startup_healthcheck" and isinstance(item, dict):
                found[name] = item
            else:
                walk(item, found, name)
    elif isinstance(value, list):
        for item in value:
            walk(item, found, name)


def checks():
    """The first start check of Hermes in each catalog file that carries it."""
    found = {}
    for path in sorted(CATALOG.glob("*/hermes.json")):
        walk(json.loads(path.read_text(encoding="utf-8")), found, str(path.relative_to(CATALOG)))
    index = json.loads((CATALOG / "index.json").read_text(encoding="utf-8"))
    for entry in index.get("applications", []):
        if isinstance(entry, dict) and entry.get("id") == "hermes":
            walk(entry, found, "index.json")
    return found


class HermesFirstStartTests(unittest.TestCase):
    def test_every_copy_of_the_recipe_waits_ten_minutes(self):
        found = checks()
        self.assertIn("overlays/hermes.json", found)
        self.assertIn("apps/hermes.json", found)
        for path, check in found.items():
            with self.subTest(path=path):
                self.assertEqual(check["timeout_seconds"], 600)
                self.assertLess(check["stability_seconds"], check["timeout_seconds"])
                transaction.http_check(check)

    def test_the_copies_agree(self):
        self.assertEqual(len({json.dumps(check, sort_keys=True) for check in checks().values()}), 1)


def saved_record(check):
    """An installation whose record holds the recipe with this check."""
    template = json.loads((CATALOG / "apps/hermes.json").read_text(encoding="utf-8"))
    template["proxmox"]["installer_profile"]["startup_healthcheck"] = copy.deepcopy(check)
    deployment = {"vmid": 120, "network": {"bridge": "vmbr0", "ipv4": "dhcp"}, "environment": []}
    return {"status": "installed", "vmid": 120, "installation_id": "hermes-120", "template": template,
            "deployment": deployment, "observed": {"config": "", "config_sha256": "0"}}


def update_check(record):
    with patch.object(transaction.usb_passthrough, "migrated", side_effect=lambda devices: devices):
        candidate = transaction.candidate_contract(record, "update")
    return transaction.planned_healthcheck(candidate["template"], candidate["deployment"])


class SavedRecipeTests(unittest.TestCase):
    def test_an_installation_with_the_first_check_waits_ten_minutes_on_update(self):
        record = saved_record(transaction.HERMES_PREVIOUS_HEALTHCHECK)
        self.assertEqual(update_check(record)["timeout_seconds"], 600)
        self.assertEqual(record["template"]["proxmox"]["installer_profile"]["startup_healthcheck"]["timeout_seconds"],
                         180)

    def test_a_check_the_user_changed_is_kept(self):
        for change in ({"timeout_seconds": 240}, {"port": 9120}, {"path": "/health"}):
            with self.subTest(change=change):
                check = dict(transaction.HERMES_PREVIOUS_HEALTHCHECK, **change)
                self.assertEqual(update_check(saved_record(check))["timeout_seconds"], check["timeout_seconds"])

    def test_other_applications_keep_the_same_check(self):
        template = {"id": "image-other", "proxmox": {"installer_profile": {
            "startup_healthcheck": dict(transaction.HERMES_PREVIOUS_HEALTHCHECK)}}}
        before = copy.deepcopy(template)
        transaction.current_recipe(template)
        self.assertEqual(template, before)


if __name__ == "__main__":
    unittest.main()
