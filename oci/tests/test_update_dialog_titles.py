"""The confirmation dialog of an update names the application it asks about."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

from proxmenux_oci import i18n, management as menu  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_instance_reconcile as reconcile  # noqa: E402


class UpdateDialogTitleTests(unittest.TestCase):
    def setUp(self):
        self.record = {"vmid": 110, "status": "installed", "installation_id": "fixture-main",
                       "deployment": {}, "template": {}, "observed": {}}
        self.row = {"vmid": 110, "reason": "matched", "stack": False, "pending": False,
                    "status": "installed", "title": "qbittorrent", "hostname": "qbittorrent",
                    "image": "qbittorrent:latest"}
        self.ui = Mock()
        self.ui.unattended = False
        self.ui.review.return_value = False
        self.patches = [
            patch.object(i18n, "_language", "en"), patch.object(i18n, "_cache", {}),
            patch.object(menu, "carry_records",
                         side_effect=lambda *_, vmids=None, **__: dict.fromkeys(vmids or (), "current")),
            patch.object(menu, "check_selected", side_effect=lambda project, row: row),
            patch.object(menu, "_selected_configuration", return_value=b"fixture configuration"),
            patch.object(menu, "_apply_recommended", return_value=True),
            patch.object(instances, "read", return_value=self.record),
            patch.object(reconcile, "propose", return_value=None),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def update(self):
        menu.manage_instance(ROOT / "oci", self.ui, self.row, action="update")
        return self.ui.review.call_args.args[1]

    def test_single_update_confirmation_names_the_application(self):
        self.assertEqual(self.update(), "Update OCI - qbittorrent")

    def test_missing_title_uses_the_container_hostname(self):
        self.row["title"] = ""
        self.assertEqual(self.update(), "Update OCI - qbittorrent")

    def test_without_a_name_the_generic_title_is_kept(self):
        self.row["title"] = ""
        self.row["hostname"] = ""
        self.assertEqual(self.update(), "Update OCI")

    def stack(self, title):
        # The template of the container names its Compose service; the
        # stack names the application.
        self.row.update(stack=True, title="web", hostname="karakeep")
        self.record.update(installation_id="fixture-main",
                           template={"catalog_ui": {"title": {"en_US": "web"}}},
                           deployment={"hostname": "karakeep"},
                           stack={"id": "fixture-main",
                                  "template": {"catalog_ui": {"title": {"en_US": title}}} if title else {},
                                  "members": [{"vmid": 110, "installation_id": "fixture-main",
                                               "status": "installed"}]})

    def test_stack_update_confirmation_names_the_application(self):
        self.stack("Karakeep")
        self.assertEqual(self.update(), "Update OCI stack - Karakeep")

    def test_stack_without_a_title_uses_the_hostname_of_its_main_container(self):
        self.stack(None)
        self.assertEqual(self.update(), "Update OCI stack - karakeep")

    def test_lifecycle_keeps_the_same_application_name(self):
        self.ui.review.return_value = True
        with patch.object(menu, "_replaces_container", return_value=False), \
                patch.object(menu, "_work_backup_ready", return_value=True), \
                patch.object(menu, "_run_lifecycle", return_value=True) as lifecycle:
            menu.manage_instance(ROOT / "oci", self.ui, self.row, action="update")
        self.assertEqual(lifecycle.call_args.args[1], "Update OCI - qbittorrent")


if __name__ == "__main__":
    unittest.main()
