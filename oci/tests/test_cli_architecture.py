"""On an ARM host the OCI menu offers only the applications whose image has
ARM; an amd64 host keeps the whole catalog."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

from proxmenux_oci import cli, catalog_refresh

APPS = [
    {"id": "jellyfin", "architectures": ["amd64", "arm64"], "automatic_install_candidate": True},
    {"id": "frigate", "architectures": ["amd64"], "automatic_install_candidate": True},
    {"id": "hidden", "architectures": ["arm64"], "automatic_install_candidate": True, "hidden": True},
    {"id": "pending", "architectures": ["arm64"], "automatic_install_candidate": False},
]


class CliArchitectureTests(unittest.TestCase):
    def installable(self, machine):
        with mock.patch.object(cli.os, "uname", return_value=mock.Mock(machine=machine)):
            return [item["id"] for item in cli._installable(APPS)]

    def test_an_arm_host_is_offered_only_arm_images(self):
        self.assertEqual(self.installable("aarch64"), ["jellyfin"])

    def test_an_amd64_host_keeps_the_whole_catalog(self):
        self.assertEqual(self.installable("x86_64"), ["jellyfin", "frigate"])


class CatalogNewsArchitectureTests(unittest.TestCase):
    def menu(self, machine, apps, refreshed=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        catalog = cli.Catalog(root)
        catalog.index_path.parent.mkdir(parents=True, exist_ok=True)
        catalog.index_path.touch()
        seen = catalog_refresh.cache_root(root) / 'main-seen.json'
        catalog_refresh.write_json(seen, {'recipes': {}})

        def snapshot(items):
            return {'applications': items}, {item['id']: 'hash' for item in items}

        snapshots = [snapshot(apps)]
        if refreshed is not None:
            snapshots.append(snapshot(refreshed))
        ui = mock.Mock()
        ui.choose.side_effect = ['refresh', None, None]
        with mock.patch.object(cli, 'PROJECT_ROOT', root), \
                mock.patch('proxmenux_oci.i18n.language', return_value='en'), \
                mock.patch.object(cli, 'interactive_ui', return_value=ui), \
                mock.patch.object(cli, '_installed_count', return_value=0), \
                mock.patch.object(cli.os, 'uname', return_value=mock.Mock(machine=machine)), \
                mock.patch.object(catalog_refresh, 'menu_catalog', side_effect=snapshots), \
                mock.patch.object(catalog_refresh.CatalogRefresh, 'start'), \
                mock.patch.object(catalog_refresh.CatalogRefresh, 'consume',
                                  side_effect=[refreshed is not None, False]), \
                mock.patch('proxmenux_oci.catalog_news.recent', return_value=[]), \
                mock.patch('proxmenux_oci.updates.UpdateCheck') as updates:
            checker = updates.return_value.__enter__.return_value
            checker.active = False
            checker.notice.return_value = ''
            checker.label.return_value = 'Check for updates'
            self.assertEqual(cli.interactive(catalog), 0)
        first, news, second = ui.choose.call_args_list
        return (dict(first.args[1])['refresh'], news.kwargs['title'],
                dict(second.args[1])['refresh'], set(catalog_refresh.read_json(seen)['recipes']))

    def test_incompatible_addition_does_not_leave_an_empty_badge(self):
        self.assertEqual(self.menu('aarch64', APPS[1:2]), ('New applications',) * 3 + (set(),))

    def test_refresh_counts_and_acknowledges_only_visible_apps(self):
        label, title, after, seen = self.menu('aarch64', [], APPS[:2])
        self.assertIn('(1)', label.replace(' ', ''))
        self.assertEqual((title, after, seen), ('New applications (1)', 'New applications', {'jellyfin'}))

    def test_amd64_still_sees_both_additions(self):
        label, title, after, seen = self.menu('x86_64', APPS[:2])
        self.assertIn('(2)', label.replace(' ', ''))
        self.assertEqual((title, after, seen),
                         ('New applications (2)', 'New applications', {'jellyfin', 'frigate'}))


if __name__ == "__main__":
    unittest.main()
