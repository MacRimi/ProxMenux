"""The catalog entry of the OCI menu: it names the new applications and leads
to them; a refresh the user asks for says when it could not be done."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from proxmenux_oci import cli
import host_isolation


APPS = [{'id': 'alpha', 'title': 'Alpha', 'architectures': ['amd64']},
        {'id': 'beta', 'title': 'Beta', 'architectures': ['amd64']}]


class NewApplicationsListTests(unittest.TestCase):
    def refresh(self, unseen):
        refresh = Mock()
        refresh.new_ids.return_value = unseen
        return refresh

    def test_opening_the_list_acknowledges_the_new_apps_and_offers_them(self):
        refresh = self.refresh(['alpha', 'beta'])
        ui = Mock()
        ui.choose.side_effect = ['1', None]
        with patch.object(cli, '_app_detail') as detail, \
                patch('proxmenux_oci.catalog_news.recent', return_value=[]):
            self.assertFalse(cli._new_applications(Mock(), ui, APPS, refresh))
        refresh.mark_seen.assert_called_once_with()
        detail.assert_called_once()
        options = ui.choose.call_args_list[0].args[1]
        self.assertEqual((options[0][0], options[0][1].rstrip()), ('refresh', 'Refresh catalog'))
        self.assertEqual((options[1][0], options[1][1].rstrip()), ('recent', 'Added in the last 30 days (0)'))
        self.assertIn('New applications (2)', ui.choose.call_args_list[0].kwargs['title'])

    def test_the_refresh_line_shows_the_last_update_in_short_local_time(self):
        refresh = self.refresh([])
        refresh.updated_at.return_value = '2027-01-01T14:23:00Z'
        ui = Mock()
        ui.choose.side_effect = [None]
        with patch('proxmenux_oci.catalog_news.recent', return_value=[]):
            cli._new_applications(Mock(), ui, APPS, refresh)
        label = ui.choose.call_args_list[0].args[1][0][1].rstrip()
        expected = cli._short_update_time('2027-01-01T14:23:00Z')
        self.assertEqual(label, f'Refresh catalog (updated {expected})')
        self.assertRegex(label, r'\(updated \S+ \d{2}:\d{2}\)$')

    def test_its_refresh_line_asks_for_a_refresh(self):
        ui = Mock()
        ui.choose.return_value = 'refresh'
        with patch('proxmenux_oci.catalog_news.recent', return_value=[]):
            self.assertTrue(cli._new_applications(Mock(), ui, APPS, self.refresh([])))

    def test_without_new_ones_it_still_offers_the_last_days_and_the_refresh(self):
        refresh = self.refresh([])
        ui = Mock()
        ui.choose.side_effect = ['recent', None]
        with patch('proxmenux_oci.catalog_news.recent', return_value=[]):
            self.assertFalse(cli._new_applications(Mock(), ui, APPS, refresh))
        refresh.mark_seen.assert_not_called()
        self.assertEqual([option[0] for option in ui.choose.call_args_list[0].args[1]], ['refresh', 'recent'])
        ui.message.assert_called_once_with('No applications were added in the last 30 days.')

    def test_the_last_days_are_listed_newest_first(self):
        ui = Mock()
        ui.choose.side_effect = ['recent', None, None]
        pairs = [(APPS[1], '2026-12-05'), (APPS[0], '2026-12-01')]
        with patch('proxmenux_oci.catalog_news.recent', return_value=pairs):
            cli._new_applications(Mock(), ui, APPS, self.refresh([]))
        listed = ui.choose.call_args_list[1].args[1]
        self.assertEqual([tag for tag, _ in listed], ['1', '2'])
        self.assertIn('Beta', listed[0][1])
        self.assertIn('Alpha', listed[1][1])
        self.assertIn('(2)', ui.choose.call_args_list[1].kwargs['title'])


class ManualRefreshTests(unittest.TestCase):
    def setUp(self):
        host_isolation.isolate(self)

    def run_menu(self, failed):
        status = Mock(failed=failed)
        status.consume.return_value = False
        status.new_ids.return_value = []
        status.label.return_value = 'Refresh catalog'
        context = Mock()
        context.__enter__ = Mock(return_value=status)
        context.__exit__ = Mock(return_value=False)
        checker = Mock(active=False)
        checker.status.return_value = {'available': []}
        checker.notice.return_value = ''
        checker.label.return_value = 'Check for updates'
        checker_context = Mock()
        checker_context.__enter__ = Mock(return_value=checker)
        checker_context.__exit__ = Mock(return_value=False)
        ui = Mock(live_refresh=True)
        # The entry opens its list; its refresh line starts the refresh.
        ui.choose.side_effect = ['refresh', 'refresh', None]
        catalog = Mock()
        catalog.index_path.exists.return_value = True
        catalog.load_index.return_value = {'applications': []}
        with patch('proxmenux_oci.catalog_refresh.menu_catalog', return_value=({'applications': []}, {})), \
                patch('proxmenux_oci.catalog_refresh.CatalogRefresh', return_value=context), \
                patch('proxmenux_oci.updates.UpdateCheck', return_value=checker_context), \
                patch.object(cli, 'interactive_ui', return_value=ui), \
                patch('proxmenux_oci.catalog_news.recent', return_value=[]):
            self.assertEqual(cli.interactive(catalog), 0)
        status.start.assert_called_once_with(force=True)
        status.wait.assert_called_once_with()
        return [call.args[0] for call in ui.message.call_args_list]

    def test_a_failed_refresh_asked_for_is_reported(self):
        self.assertEqual(self.run_menu(True), ['Catalog refresh unavailable; using the local catalog.'])

    def test_a_successful_one_says_nothing(self):
        self.assertEqual(self.run_menu(False), [])


class AlignedCountsTests(unittest.TestCase):
    def test_counts_line_up_two_spaces_past_the_longest_counted_entry(self):
        entries = cli._aligned([('all', 'All applications (554)'),
                                ('manage', 'Gestionar aplicaciones OCI instaladas (32)'),
                                ('updates', 'Checking for updates (3/28)'), ('1', 'DNS (2)')])
        self.assertEqual(entries[0][1], f"{'All applications':<39}(554)")
        self.assertEqual(entries[1][1], 'Gestionar aplicaciones OCI instaladas  ( 32)')
        self.assertEqual(entries[2][1], 'Checking for updates (3/28)')  # progress keeps its form
        self.assertEqual(entries[3][1], f"{'DNS':<39}(  2)")

    def test_the_installed_count_is_left_out_while_the_registry_is_busy(self):
        with patch('proxmenux_oci.management.saved_inventory', side_effect=BlockingIOError):
            self.assertIsNone(cli._installed_count())
        with patch('proxmenux_oci.management.saved_inventory', return_value=[{}, {}]):
            self.assertEqual(cli._installed_count(), 2)


if __name__ == '__main__':
    unittest.main()
