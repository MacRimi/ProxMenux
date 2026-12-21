"""Translations committed to lang/ after the catalog changed still reach
installed hosts: the refresh follows the latest commit of each path."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_catalog_refresh as base  # noqa: E402
from proxmenux_oci import catalog_refresh as refresh  # noqa: E402


class LaterTranslations(unittest.TestCase):
    setUp = base.CatalogRefreshTests.setUp
    fetch = base.CatalogRefreshTests.fetch
    tagline = base.CatalogRefreshTests.tagline
    spanish = base.CatalogRefreshTests.spanish
    sync = base.CatalogRefreshTests.sync

    def table(self):
        return refresh.catalog_translations(refresh.current_catalog(self.root, "main"), "es")

    def test_translations_committed_after_the_catalog_reach_the_snapshot(self):
        self.sync()
        self.assertEqual(self.table(), {})
        self.spanish(); self.lang_revision = "e" * 40; self.requests.clear()
        self.assertTrue(self.sync())
        self.assertEqual(self.table(), {self.tagline(): "Frase traducida"})
        urls = [url for url, _ in self.requests]
        self.assertTrue(any(f"/git/trees/{'e' * 40}" in url for url in urls))
        self.assertTrue(any(f"/{'e' * 40}/lang/es.json" in url for url in urls))
        # The catalog files still come from the commit of the catalog.
        self.assertFalse(any(f"/{'e' * 40}/oci/catalog/" in url for url in urls))
        self.assertEqual(refresh.current_catalog(self.root, "main").name[:40], self.revision)
        pointer = json.loads((refresh.cache_root(self.root) / "main-current.json").read_text())
        self.assertEqual((pointer["revision"], pointer["lang_revision"]), (self.revision, "e" * 40))
        self.requests.clear()
        self.assertFalse(self.sync())
        self.assertEqual([etag for _, etag in self.requests], ['"catalog-etag"', '"lang-etag"'])

    def test_a_translation_commit_outside_the_catalog_texts_keeps_the_snapshot(self):
        self.spanish(); self.sync()
        before = refresh.current_catalog(self.root, "main")
        self.spanish(**{"Unrelated menu text": "Texto del menú"}); self.lang_revision = "f" * 40
        self.assertFalse(self.sync())
        self.assertEqual(refresh.current_catalog(self.root, "main"), before)
        self.assertEqual(self.table(), {self.tagline(): "Frase traducida"})

    def test_an_invalid_translation_revision_keeps_the_previous_catalog(self):
        self.sync()
        before = refresh.current_catalog(self.root, "main")
        self.lang_revision = "not-a-sha"
        with self.assertRaisesRegex(ValueError, "translation revision"):
            self.sync()
        self.assertEqual(refresh.current_catalog(self.root, "main"), before)


if __name__ == "__main__":
    unittest.main()
