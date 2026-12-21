"""New applications of the catalog: added in the last days to the catalog, or
first received by this host in the last days (#767)."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from proxmenux_oci import catalog_news


def app(app_id, added=None, **extra):
    item = {'id': app_id, 'title': app_id.capitalize(), 'automatic_install_candidate': True, **extra}
    if added:
        item['added'] = added
    return item


class CatalogNewsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / 'oci' / 'engine'
        self.root.mkdir(parents=True)
        patcher = patch.object(catalog_news, 'channel_for', return_value='main')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.directory.cleanup)

    def test_a_new_installation_shows_only_what_the_catalog_added_lately(self):
        apps = [app('old', '2026-09-22'), app('fresh', '2026-12-01'), app('undated')]
        recent = catalog_news.recent(self.root, apps, today='2026-12-06')
        self.assertEqual([(item['id'], day) for item, day in recent], [('fresh', '2026-12-01')])

    def test_an_application_this_host_receives_later_is_new_from_that_day(self):
        catalog_news.dates(self.root, [app('old', '2026-09-22')], today='2026-11-01')
        # A stable release brings an application added to the catalog long ago.
        apps = [app('old', '2026-09-22'), app('late', '2026-10-01')]
        recent = catalog_news.recent(self.root, apps, today='2026-12-06')
        self.assertEqual([(item['id'], day) for item, day in recent], [('late', '2026-12-06')])
        # Its day is kept: on a later visit it is still new from that day.
        self.assertEqual(catalog_news.dates(self.root, apps, today='2026-12-20')['late'], '2026-12-06')

    def test_it_stops_being_new_after_the_window(self):
        apps = [app('fresh', '2026-11-01')]
        self.assertEqual(len(catalog_news.recent(self.root, apps, today='2026-11-30')), 1)
        self.assertEqual(catalog_news.recent(self.root, apps, today='2026-12-01'), [])

    def test_hidden_or_not_installable_applications_are_left_out(self):
        apps = [app('hidden', '2026-12-01', hidden=True),
                {'id': 'manual', 'added': '2026-12-01', 'automatic_install_candidate': False}]
        self.assertEqual(catalog_news.recent(self.root, apps, today='2026-12-06'), [])

    def test_newest_first(self):
        apps = [app('a', '2026-12-01'), app('b', '2026-12-04'), app('c', '2026-12-02')]
        recent = catalog_news.recent(self.root, apps, today='2026-12-06')
        self.assertEqual([item['id'] for item, _ in recent], ['b', 'c', 'a'])

    def test_a_damaged_record_starts_again_without_flooding(self):
        path = catalog_news.first_seen_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('not json')
        self.assertEqual(catalog_news.recent(self.root, [app('old', '2026-09-22')], today='2026-12-06'), [])
        self.assertEqual(json.loads(path.read_text())['applications'], {'old': None})


class StampTests(unittest.TestCase):
    def test_a_regenerated_index_keeps_its_dates_and_dates_the_new_ones(self):
        previous = [{'id': 'old', 'added': '2026-09-22'}]
        fresh = [{'id': 'old'}, {'id': 'new'}]
        self.assertEqual(catalog_news.stamp(fresh, previous, today='2026-12-06'), 1)
        self.assertEqual(fresh, [{'id': 'old', 'added': '2026-09-22'}, {'id': 'new', 'added': '2026-12-06'}])


if __name__ == '__main__':
    unittest.main()
