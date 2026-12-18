"""Saved applications and the collections of the Catalog, per account.

The data model lives in catalog_collections; the routes use the stable
server-derived owner key of the session identity (permissions.py). Every
test works on its own temporary database, and the ones about accounts also
on a temporary auth.json.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import auth_manager  # noqa: E402
import catalog_collections as collections  # noqa: E402
import permissions  # noqa: E402

PASSWORD = "Fixture-Passw0rd!"
ALICE = "local:alice-0001"
BOB = "local:bob-0002"


class CollectionTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = os.path.join(folder.name, "health_monitor.db")
        patcher = mock.patch.object(collections, "DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        auth_patch = mock.patch.multiple(
            auth_manager, CONFIG_DIR=self.root,
            AUTH_CONFIG_FILE=self.root / "auth.json",
            SETUP_CODE_FILE=self.root / "monitor-setup-code")
        auth_patch.start()
        self.addCleanup(auth_patch.stop)
        auth_manager._invalidate_revoked_cache()

    def saved(self, owner=ALICE):
        return next(c for c in collections.list_collections(owner) if c["is_default"])

    def local_account(self, username):
        if not auth_manager.load_auth_config().get("enabled"):
            self.assertTrue(auth_manager.setup_auth("admin", PASSWORD)[0])
        self.assertTrue(auth_manager.create_user(username, PASSWORD, "operator")[0])
        return auth_manager.find_user(username)

    def owner_of(self, username):
        return collections.owner_for({"username": username,
                                      "owner": auth_manager.account_owner_key(username)})

    def legacy_rows(self, entries):
        """Insert collections as the previous version stored them: owner is
        the username (or OIDC subject/user@realm) as a plain string."""
        conn = sqlite3.connect(self.db)
        try:
            collections.create_tables(conn)
            for owner, name, default, items in entries:
                cursor = conn.execute(
                    "INSERT INTO catalog_collections "
                    "(owner, name, created_at, updated_at, is_default) "
                    "VALUES (?, ?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', ?)",
                    (owner, name, 1 if default else 0))
                collection_id = cursor.lastrowid
                for key in items:
                    conn.execute(
                        "INSERT INTO catalog_collection_items (collection_id, item_key, added_at) "
                        "VALUES (?, ?, '2026-01-01T00:00:00+00:00')", (collection_id, key))
            conn.commit()
        finally:
            conn.close()

    def pre_unicode_rows(self, entries):
        """Crea el esquema anterior, sin clave canónica, con sus filas y entradas."""
        conn = sqlite3.connect(self.db)
        try:
            conn.executescript('''
                CREATE TABLE catalog_collections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner TEXT NOT NULL,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_default INTEGER NOT NULL DEFAULT 0
                );
                CREATE UNIQUE INDEX idx_catalog_collections_name
                ON catalog_collections(owner, name COLLATE NOCASE);
                CREATE TABLE catalog_collection_items (
                    collection_id INTEGER NOT NULL,
                    item_key TEXT NOT NULL,
                    added_at TEXT NOT NULL,
                    PRIMARY KEY (collection_id, item_key)
                );
                CREATE TABLE catalog_collection_migrations (
                    name TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
            ''')
            for owner, name, default, items in entries:
                cursor = conn.execute(
                    "INSERT INTO catalog_collections "
                    "(owner, name, created_at, updated_at, is_default) "
                    "VALUES (?, ?, '2026-01-01T00:00:00+00:00', "
                    "'2026-01-01T00:00:00+00:00', ?)",
                    (owner, name, 1 if default else 0))
                for key in items:
                    conn.execute(
                        "INSERT INTO catalog_collection_items "
                        "(collection_id, item_key, added_at) VALUES (?, ?, ?)",
                        (cursor.lastrowid, key, "2026-01-01T00:00:00+00:00"))
            conn.commit()
        finally:
            conn.close()

    def owners_in_db(self):
        conn = sqlite3.connect(self.db)
        try:
            return [row[0] for row in conn.execute(
                "SELECT DISTINCT owner FROM catalog_collections ORDER BY owner")]
        finally:
            conn.close()

    def migration_marker(self, name=None):
        conn = sqlite3.connect(self.db)
        try:
            row = conn.execute(
                "SELECT value FROM catalog_collection_migrations WHERE name = ?",
                (name or collections.OWNER_MIGRATION_NAME,)).fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def collection_ids(self, owner):
        """Devuelve los IDs de las colecciones almacenadas para un owner."""
        conn = sqlite3.connect(self.db)
        try:
            return [row[0] for row in conn.execute(
                "SELECT id FROM catalog_collections WHERE owner = ? ORDER BY id", (owner,))]
        finally:
            conn.close()

    def stored_items(self, owner):
        """Devuelve las entradas conservadas, sin exponerlas mediante una cuenta."""
        conn = sqlite3.connect(self.db)
        try:
            return [row[0] for row in conn.execute(
                "SELECT i.item_key FROM catalog_collection_items i "
                "JOIN catalog_collections c ON c.id = i.collection_id "
                "WHERE c.owner = ? ORDER BY c.id, i.added_at, i.rowid", (owner,))]
        finally:
            conn.close()


class DefaultCollectionTests(CollectionTestCase):
    def test_the_first_read_creates_saved(self):
        created = collections.list_collections(ALICE)
        self.assertEqual([c["name"] for c in created], ["Saved"])
        self.assertTrue(created[0]["is_default"])
        self.assertEqual(created[0]["item_keys"], [])

    def test_saved_is_created_once(self):
        first = self.saved()
        self.assertEqual(self.saved()["id"], first["id"])
        self.assertEqual(len(collections.list_collections(ALICE)), 1)

    def test_saved_cannot_be_renamed_or_deleted(self):
        saved = self.saved()
        with self.assertRaises(collections.CollectionError) as raised:
            collections.rename_collection(ALICE, saved["id"], "Favourites")
        self.assertEqual(raised.exception.code, "default_collection")
        with self.assertRaises(collections.CollectionError) as raised:
            collections.delete_collection(ALICE, saved["id"])
        self.assertEqual(raised.exception.code, "default_collection")

    def test_saved_is_listed_before_the_own_collections(self):
        collections.create_collection(ALICE, "Zeta")
        collections.create_collection(ALICE, "alpha")
        names = [c["name"] for c in collections.list_collections(ALICE)]
        self.assertEqual(names, ["Saved", "alpha", "Zeta"])


class CollectionCrudTests(CollectionTestCase):
    def test_a_collection_is_created_with_a_trimmed_name(self):
        created = collections.create_collection(ALICE, "  Work  ")
        self.assertEqual(created["name"], "Work")
        self.assertFalse(created["is_default"])
        self.assertEqual(created["item_keys"], [])

    def test_an_empty_name_is_refused(self):
        for name in ("", "   ", None, 42):
            with self.subTest(name=name):
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.create_collection(ALICE, name)
                self.assertEqual(raised.exception.code, "invalid_name" if name in (None, 42) else "empty_name")

    def test_a_long_name_is_refused(self):
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection(ALICE, "x" * (collections.MAX_NAME + 1))
        self.assertEqual(raised.exception.code, "name_too_long")

    def test_a_duplicate_name_is_refused_without_case(self):
        collections.create_collection(ALICE, "Work")
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection(ALICE, "work")
        self.assertEqual(raised.exception.code, "duplicate_name")
        self.assertEqual(raised.exception.status, 409)

    def test_the_default_name_cannot_be_used_by_another_collection(self):
        self.saved()
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection(ALICE, "saved")
        self.assertEqual(raised.exception.code, "duplicate_name")

    def test_unicode_equivalent_names_are_refused_on_create_and_rename(self):
        pairs = (("Ä", "ä"), ("Café", "Cafe\u0301"),
                 ("Ｗｏｒｋ", "Work"), ("Straße", "STRASSE"))
        for index, (first, equivalent) in enumerate(pairs):
            with self.subTest(first=first, equivalent=equivalent):
                owner = f"local:unicode-{index}"
                collections.create_collection(owner, first)
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.create_collection(owner, equivalent)
                self.assertEqual(raised.exception.code, "duplicate_name")
                other = collections.create_collection(owner, "Otra")
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.rename_collection(owner, other["id"], equivalent)
                self.assertEqual(raised.exception.code, "duplicate_name")
                stored = next(c for c in collections.list_collections(owner)
                              if c["id"] == other["id"])
                self.assertEqual(stored["name"], "Otra")

    def test_every_localized_default_alias_is_reserved_on_create_and_rename(self):
        messages = SCRIPTS.parent / "messages"
        localized = {}
        for path in sorted(messages.glob("*/common.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            localized[path.parent.name] = data["catalog"]["collections"]["saved"]
        self.assertGreaterEqual(len(localized), 9)
        self.assertEqual(
            set(map(collections._plain_name_key, localized.values())),
            set(collections.DEFAULT_ALIAS_KEYS))

        self.saved()
        other = collections.create_collection(ALICE, "Otra")
        aliases = dict(localized)
        aliases.update({"es-case": "guardadas", "de-case": "GESPEICHERT",
                        "fr-nfd": "Enregistre\u0301es", "en-nfkc": "ｓａｖｅｄ"})
        for language, alias in aliases.items():
            with self.subTest(language=language, alias=alias):
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.create_collection(ALICE, alias)
                self.assertEqual(raised.exception.code, "duplicate_name")
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.rename_collection(ALICE, other["id"], alias)
                self.assertEqual(raised.exception.code, "duplicate_name")

    def test_a_collection_is_renamed(self):
        created = collections.create_collection(ALICE, "Work")
        renamed = collections.rename_collection(ALICE, created["id"], "Office")
        self.assertEqual(renamed["name"], "Office")
        self.assertEqual(collections.list_collections(ALICE)[1]["name"], "Office")

    def test_a_collection_is_renamed_only_once(self):
        collections.create_collection(ALICE, "Work")
        other = collections.create_collection(ALICE, "Home")
        with self.assertRaises(collections.CollectionError) as raised:
            collections.rename_collection(ALICE, other["id"], "Work")
        self.assertEqual(raised.exception.code, "duplicate_name")

    def test_a_collection_is_deleted_with_its_entries(self):
        created = collections.create_collection(ALICE, "Work")
        collections.set_item(ALICE, created["id"], "oci:jellyfin", True)
        self.assertEqual(collections.delete_collection(ALICE, created["id"]), created["id"])
        self.assertEqual([c["name"] for c in collections.list_collections(ALICE)], ["Saved"])
        # The entries left with it: a new collection starts empty.
        again = collections.create_collection(ALICE, "Work")
        self.assertEqual(again["item_keys"], [])

    def test_a_missing_collection_is_not_found(self):
        with self.assertRaises(collections.CollectionError) as raised:
            collections.delete_collection(ALICE, 999)
        self.assertEqual((raised.exception.code, raised.exception.status), ("not_found", 404))


class CollectionItemTests(CollectionTestCase):
    def test_an_application_is_added_once_and_removed(self):
        saved = self.saved()
        added = collections.set_item(ALICE, saved["id"], "oci:jellyfin", True)
        self.assertEqual(added["item_keys"], ["oci:jellyfin"])
        again = collections.set_item(ALICE, saved["id"], "oci:jellyfin", True)
        self.assertEqual(again["item_keys"], ["oci:jellyfin"])
        removed = collections.set_item(ALICE, saved["id"], "oci:jellyfin", False)
        self.assertEqual(removed["item_keys"], [])

    def test_removing_what_is_not_there_is_not_an_error(self):
        saved = self.saved()
        removed = collections.set_item(ALICE, saved["id"], "cs:plex", False)
        self.assertEqual(removed["item_keys"], [])

    def test_every_kind_of_key_is_kept_in_the_order_it_was_added(self):
        saved = self.saved()
        for key in ("cs:plex", "oci:jellyfin", "pmx:0123456789abcdef"):
            collections.set_item(ALICE, saved["id"], key, True)
        self.assertEqual(self.saved()["item_keys"],
                         ["cs:plex", "oci:jellyfin", "pmx:0123456789abcdef"])

    def test_an_invalid_key_is_refused(self):
        saved = self.saved()
        for key in ("", "jellyfin", "docker:jellyfin", "oci:", "oci:../etc/passwd",
                    "cs:plex' OR 1=1", None, ["oci:jellyfin"], "oci:" + "x" * 200,
                    "oci:jellyfin\n", "cs:plex\r\n", "pmx:0123456789abcdef ",
                    "oci:jellyfin\t", "oci:jellyfin\x00", "oci:jellyfin\x1f",
                    "oci:jellyfin\x7f"):
            with self.subTest(key=key):
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.set_item(ALICE, saved["id"], key, True)
                self.assertEqual(raised.exception.code, "invalid_item")
        self.assertEqual(self.saved()["item_keys"], [])

    def test_present_has_to_be_a_boolean(self):
        saved = self.saved()
        with self.assertRaises(collections.CollectionError):
            collections.set_item(ALICE, saved["id"], "oci:jellyfin", "yes")

    def test_the_same_application_lives_in_several_collections(self):
        saved = self.saved()
        work = collections.create_collection(ALICE, "Work")
        collections.set_item(ALICE, saved["id"], "oci:jellyfin", True)
        collections.set_item(ALICE, work["id"], "oci:jellyfin", True)
        listed = collections.list_collections(ALICE)
        self.assertEqual([c["item_keys"] for c in listed], [["oci:jellyfin"], ["oci:jellyfin"]])


class CollectionListingTests(CollectionTestCase):
    def traced_list(self, owner):
        statements = []
        original = collections._connection

        @contextmanager
        def traced_connection():
            with original() as conn:
                conn.set_trace_callback(statements.append)
                yield conn

        with mock.patch.object(collections, "_connection", traced_connection):
            listed = collections.list_collections(owner)
        return listed, statements

    def test_reading_collections_does_not_add_a_query_per_collection(self):
        collections.create_collection(ALICE, "Work", "oci:item-0")
        _, few = self.traced_list(ALICE)
        for index in range(1, 21):
            collections.create_collection(ALICE, f"Collection {index}", f"oci:item-{index}")
        listed, many = self.traced_list(ALICE)
        self.assertEqual(len(listed), 22)
        self.assertEqual(len(many), len(few))
        selects = [statement for statement in many
                   if statement.lstrip().upper().startswith("SELECT")]
        self.assertLessEqual(len(selects), 3)

    def test_listing_keeps_collection_and_item_order_in_bulk(self):
        saved = self.saved()
        work = collections.create_collection(ALICE, "Work")
        collections.create_collection(ALICE, "alpha")
        conn = sqlite3.connect(self.db)
        try:
            for collection_id, key, added_at in (
                    (saved["id"], "oci:second", "2026-01-02T00:00:00+00:00"),
                    (work["id"], "cs:beta", "2026-01-03T00:00:00+00:00"),
                    (saved["id"], "cs:first", "2026-01-01T00:00:00+00:00"),
                    (work["id"], "oci:alpha", "2026-01-01T00:00:00+00:00"),
                    (work["id"], "pmx:tie-a", "2026-01-04T00:00:00+00:00"),
                    (work["id"], "pmx:tie-b", "2026-01-04T00:00:00+00:00")):
                conn.execute(
                    "INSERT INTO catalog_collection_items (collection_id, item_key, added_at) "
                    "VALUES (?, ?, ?)", (collection_id, key, added_at))
            conn.commit()
        finally:
            conn.close()
        listed = collections.list_collections(ALICE)
        self.assertEqual([c["name"] for c in listed], ["Saved", "alpha", "Work"])
        self.assertEqual([c["item_keys"] for c in listed], [
            ["cs:first", "oci:second"],
            [],
            ["oci:alpha", "cs:beta", "pmx:tie-a", "pmx:tie-b"],
        ])


class CollectionInitializationTests(CollectionTestCase):
    def test_schema_and_migration_run_once_per_database_path(self):
        self.assertEqual([c["name"] for c in collections.list_collections(ALICE)],
                         ["Saved"])
        with mock.patch.object(collections, "create_tables") as create_tables, \
                mock.patch.object(collections, "migrate_owners") as migrate_owners:
            saved = self.saved()
            collections.set_item(ALICE, saved["id"], "oci:jellyfin", True)
            self.assertEqual(self.saved(BOB)["name"], "Saved")
        create_tables.assert_not_called()
        migrate_owners.assert_not_called()

    def test_later_connections_set_only_connection_pragmas(self):
        collections.list_collections(ALICE)
        statements = []
        original_connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            conn = original_connect(*args, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn

        with mock.patch.object(collections.sqlite3, "connect", side_effect=traced_connect):
            collections.list_collections(ALICE)
        self.assertIn("PRAGMA busy_timeout=5000", statements)
        self.assertIn("PRAGMA foreign_keys=ON", statements)
        self.assertFalse(any("journal_mode" in statement for statement in statements))
        self.assertFalse(any(statement.lstrip().upper().startswith(("CREATE ", "INSERT "))
                             for statement in statements))
        self.assertFalse(any("catalog_collection_migrations" in statement
                             for statement in statements))

    def test_wal_allows_concurrent_reads_and_writes(self):
        saved = self.saved()
        reader = sqlite3.connect(self.db)
        try:
            self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            reader.execute("BEGIN")
            reader.execute("SELECT COUNT(*) FROM catalog_collections").fetchone()
            # The open read transaction keeps its snapshot while another
            # connection writes and commits without waiting for it.
            updated = collections.set_item(ALICE, saved["id"], "oci:jellyfin", True)
            self.assertEqual(updated["item_keys"], ["oci:jellyfin"])
            self.assertEqual(reader.execute(
                "SELECT COUNT(*) FROM catalog_collection_items").fetchone()[0], 0)
        finally:
            reader.close()
        self.assertEqual(self.saved()["item_keys"], ["oci:jellyfin"])

    def test_concurrent_writes_are_all_kept(self):
        saved = self.saved()
        keys = [f"oci:app-{index}" for index in range(12)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(
                lambda key: collections.set_item(ALICE, saved["id"], key, True), keys))
        self.assertEqual(sorted(self.saved()["item_keys"]), sorted(keys))

    def test_a_blocked_migration_quarantines_and_retries_the_marker(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        auth_path = auth_manager.AUTH_CONFIG_FILE
        valid_config = auth_path.read_text(encoding="utf-8")
        self.legacy_rows([("alice", "Saved", True, ["oci:jellyfin"])])
        auth_path.unlink()
        orphan = collections.ORPHAN_OWNER_PREFIX + hashlib.sha256(b"alice").hexdigest()

        self.assertEqual(collections.list_collections(target)[0]["item_keys"], [])
        self.assertEqual(self.migration_marker(), "blocked")
        self.assertEqual(self.stored_items(orphan), ["oci:jellyfin"])

        # Cambiar el archivo no reactiva la migración: el reintento ni siquiera
        # lo lee, solo finaliza el marcador y conserva la cuarentena.
        auth_path.write_text(valid_config, encoding="utf-8")
        with mock.patch.object(collections, "_read_migration_config",
                               side_effect=AssertionError("relectura tras la cuarentena")) as read_config, \
                mock.patch.object(collections, "migrate_owners",
                                  wraps=collections.migrate_owners) as retry:
            self.assertEqual(collections.list_collections(target)[0]["item_keys"], [])
        retry.assert_called_once()
        read_config.assert_not_called()
        self.assertEqual(self.migration_marker(), "complete")
        self.assertEqual(self.stored_items(orphan), ["oci:jellyfin"])


class CollectionAtomicCreateTests(CollectionTestCase):
    def test_a_collection_and_its_application_are_created_together(self):
        created = collections.create_collection(ALICE, "Work", "oci:jellyfin")
        self.assertEqual(created["item_keys"], ["oci:jellyfin"])
        listed = collections.list_collections(ALICE)
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed],
                         [("Saved", []), ("Work", ["oci:jellyfin"])])
        other = collections.create_collection_with_item(ALICE, "Home", "cs:plex")
        self.assertEqual(other["item_keys"], ["cs:plex"])

    def test_an_invalid_application_does_not_create_the_collection(self):
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection(ALICE, "Work", "not-a-key")
        self.assertEqual(raised.exception.code, "invalid_item")
        self.assertEqual([c["name"] for c in collections.list_collections(ALICE)],
                         ["Saved"])

    def test_a_failure_adding_the_application_rolls_back_the_collection(self):
        # The collection row is inserted first; simulate the following step
        # (adding the application) failing, as a database error would.
        with mock.patch.object(collections, "_insert_item",
                               side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaises(sqlite3.OperationalError):
                collections.create_collection(ALICE, "Work", "oci:jellyfin")
        # Nothing of the half-finished operation remains, so retrying the same
        # name works and stores the application without duplicating anything.
        self.assertEqual([c["name"] for c in collections.list_collections(ALICE)],
                         ["Saved"])
        created = collections.create_collection(ALICE, "Work", "oci:jellyfin")
        self.assertEqual(created["item_keys"], ["oci:jellyfin"])
        self.assertEqual([c["name"] for c in collections.list_collections(ALICE)],
                         ["Saved", "Work"])


class CollectionLimitTests(CollectionTestCase):
    def test_an_owner_cannot_create_more_than_the_collection_limit(self):
        for index in range(collections.MAX_COLLECTIONS_PER_OWNER - 1):
            collections.create_collection(ALICE, f"Work {index}")
        # Saved plus the own collections already fill the owner's allowance.
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection(ALICE, "One more")
        self.assertEqual((raised.exception.code, raised.exception.status),
                         ("too_many_collections", 400))
        self.assertEqual(len(collections.list_collections(ALICE)),
                         collections.MAX_COLLECTIONS_PER_OWNER)
        # Another owner has their own independent allowance.
        self.assertEqual(collections.create_collection(BOB, "Work")["name"], "Work")
        # Deleting one frees a slot for a new one.
        removable = next(c for c in collections.list_collections(ALICE)
                         if not c["is_default"])
        collections.delete_collection(ALICE, removable["id"])
        self.assertEqual(collections.create_collection(ALICE, "One more")["name"], "One more")

    def test_the_collection_limit_keeps_older_collections_over_it(self):
        entries = [(ALICE, f"Legacy {index}", index == 0, []) for index in range(
            collections.MAX_COLLECTIONS_PER_OWNER + 2)]
        self.legacy_rows(entries)
        listed = collections.list_collections(ALICE)
        self.assertEqual(len(listed), collections.MAX_COLLECTIONS_PER_OWNER + 2)
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection(ALICE, "New")
        self.assertEqual((raised.exception.code, raised.exception.status),
                         ("too_many_collections", 400))
        # Existing collections remain usable and can be removed.
        removable = next(c for c in listed if not c["is_default"])
        renamed = collections.rename_collection(ALICE, removable["id"], "Renamed")
        self.assertEqual(renamed["name"], "Renamed")
        collections.delete_collection(ALICE, removable["id"])
        self.assertEqual(len(collections.list_collections(ALICE)),
                         collections.MAX_COLLECTIONS_PER_OWNER + 1)

    def test_a_collection_cannot_hold_more_than_the_item_limit(self):
        saved = self.saved()
        keys = [f"oci:app-{index}" for index in range(collections.MAX_ITEMS_PER_COLLECTION)]
        for key in keys:
            collections.set_item(ALICE, saved["id"], key, True)
        with self.assertRaises(collections.CollectionError) as raised:
            collections.set_item(ALICE, saved["id"], "oci:one-more", True)
        self.assertEqual((raised.exception.code, raised.exception.status),
                         ("too_many_items", 400))
        self.assertEqual(self.saved()["item_keys"], keys)
        # Adding what is already there stays idempotent at the limit.
        self.assertEqual(collections.set_item(ALICE, saved["id"], keys[-1], True)["item_keys"], keys)
        # Removing one frees a slot for another application.
        collections.set_item(ALICE, saved["id"], keys[0], False)
        updated = collections.set_item(ALICE, saved["id"], "oci:one-more", True)
        self.assertEqual(len(updated["item_keys"]), collections.MAX_ITEMS_PER_COLLECTION)
        self.assertEqual(updated["item_keys"][-1], "oci:one-more")
        # A different collection has its own item limit.
        work = collections.create_collection(ALICE, "Work")
        self.assertEqual(collections.set_item(ALICE, work["id"], "cs:plex", True)["item_keys"],
                         ["cs:plex"])

    def test_older_entries_missing_from_the_catalog_count_and_are_kept(self):
        saved = self.saved()
        keys = [f"cs:retired-{index}" for index in range(collections.MAX_ITEMS_PER_COLLECTION)]
        for key in keys:
            collections.set_item(ALICE, saved["id"], key, True)
        # A key whose application left the catalog is still stored and blocks
        # new entries until a slot is freed; adding it again or removing it
        # keeps working.
        with self.assertRaises(collections.CollectionError) as raised:
            collections.set_item(ALICE, saved["id"], "oci:new-app", True)
        self.assertEqual(raised.exception.code, "too_many_items")
        self.assertEqual(self.saved()["item_keys"], keys)
        self.assertEqual(collections.set_item(ALICE, saved["id"], keys[0], True)["item_keys"], keys)
        collections.set_item(ALICE, saved["id"], keys[0], False)
        updated = collections.set_item(ALICE, saved["id"], "oci:new-app", True)
        self.assertNotIn(keys[0], updated["item_keys"])
        self.assertEqual(updated["item_keys"][-1], "oci:new-app")

    def test_existing_entries_over_the_limit_are_not_truncated(self):
        saved = self.saved()
        extra = 3
        conn = sqlite3.connect(self.db)
        try:
            for index in range(collections.MAX_ITEMS_PER_COLLECTION + extra):
                conn.execute(
                    "INSERT INTO catalog_collection_items (collection_id, item_key, added_at) "
                    "VALUES (?, ?, '2026-01-01T00:00:00+00:00')",
                    (saved["id"], f"pmx:legacy-{index}"))
            conn.commit()
        finally:
            conn.close()
        listed = self.saved()
        self.assertEqual(len(listed["item_keys"]),
                         collections.MAX_ITEMS_PER_COLLECTION + extra)
        with self.assertRaises(collections.CollectionError) as raised:
            collections.set_item(ALICE, saved["id"], "oci:new-app", True)
        self.assertEqual(raised.exception.code, "too_many_items")
        self.assertEqual(len(self.saved()["item_keys"]),
                         collections.MAX_ITEMS_PER_COLLECTION + extra)
        # Removing an old entry never removes any other, even above the limit.
        removed = collections.set_item(ALICE, saved["id"], listed["item_keys"][0], False)
        self.assertEqual(len(removed["item_keys"]),
                         collections.MAX_ITEMS_PER_COLLECTION + extra - 1)
        self.assertNotIn(listed["item_keys"][0], removed["item_keys"])

    def test_migration_keeps_every_entry_when_the_merge_exceeds_the_limit(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        with mock.patch.object(collections, "MAX_ITEMS_PER_COLLECTION", 4):
            self.legacy_rows([("alice", "Saved", True,
                               [f"oci:old-{i}" for i in range(3)])])
            conn = sqlite3.connect(self.db)
            try:
                cursor = conn.execute(
                    "INSERT INTO catalog_collections "
                    "(owner, name, created_at, updated_at, is_default) "
                    "VALUES (?, 'Saved', '2026-01-02T00:00:00+00:00', "
                    "'2026-01-02T00:00:00+00:00', 1)", (target,))
                for index in range(3):
                    conn.execute(
                        "INSERT INTO catalog_collection_items (collection_id, item_key, added_at) "
                        "VALUES (?, ?, '2026-01-02T00:00:00+00:00')",
                        (cursor.lastrowid, f"cs:new-{index}"))
                conn.commit()
                collections.migrate_owners(conn)
                conn.commit()
            finally:
                conn.close()
            saved = self.saved(target)
            self.assertEqual(len(saved["item_keys"]), 6)
            self.assertTrue(saved["is_default"])
            with self.assertRaises(collections.CollectionError) as raised:
                collections.set_item(target, saved["id"], "pmx:one-more", True)
            self.assertEqual(raised.exception.code, "too_many_items")


class OwnerIsolationTests(CollectionTestCase):
    def test_each_owner_has_their_own_saved(self):
        alice = self.saved(ALICE)
        bob = self.saved(BOB)
        self.assertNotEqual(alice["id"], bob["id"])
        collections.set_item(ALICE, alice["id"], "oci:jellyfin", True)
        self.assertEqual(self.saved(BOB)["item_keys"], [])

    def test_another_owners_collection_cannot_be_changed(self):
        alice = collections.create_collection(ALICE, "Work")
        for change in (lambda: collections.rename_collection(BOB, alice["id"], "Mine"),
                       lambda: collections.delete_collection(BOB, alice["id"]),
                       lambda: collections.set_item(BOB, alice["id"], "oci:jellyfin", True)):
            with self.subTest(change=change):
                with self.assertRaises(collections.CollectionError) as raised:
                    change()
                self.assertEqual((raised.exception.code, raised.exception.status), ("not_found", 404))

    def test_a_monitor_without_accounts_keeps_one_local_owner(self):
        self.assertEqual(collections.owner_for(None), collections.LOCAL_OWNER)
        self.assertEqual(collections.owner_for({"username": None, "owner": None,
                                                "profile": "admin"}), collections.LOCAL_OWNER)

    def test_local_oidc_and_proxmox_accounts_use_different_stable_keys(self):
        alice = self.local_account("alice")
        local_key = auth_manager.account_owner_key("alice")
        self.assertEqual(local_key, collections.LOCAL_ACCOUNT_PREFIX + alice["collection_owner"])
        self.assertNotEqual(alice["collection_owner"], alice["uid"])
        issuer = "https://identity.test/issuer"
        oidc_key = auth_manager.oidc_owner_key(issuer, "subject-1")
        self.assertEqual(local_key, collections.LOCAL_ACCOUNT_PREFIX
                         + auth_manager._collection_owner_id(alice))
        self.assertNotIn("alice", local_key)
        self.assertTrue(oidc_key.startswith("oidc:v2:"))
        # El sujeto sin emisor no identifica un owner y no debe caer en el espacio local.
        self.assertIsNone(auth_manager.account_owner_key("oidc:subject-1"))
        with self.assertRaises(ValueError):
            collections.owner_for("oidc:subject-1")
        self.assertEqual(auth_manager.account_owner_key("root@pam"), "proxmox:root@pam")
        self.assertIsNone(auth_manager.account_owner_key(None))
        self.assertEqual(self.owner_of("alice"), local_key)
        self.assertEqual(collections.owner_for({"username": "oidc:subject-1",
                                                "owner": oidc_key}), oidc_key)
        self.assertEqual(collections.owner_for({"username": "root@pam",
                                                "owner": "proxmox:root@pam"}), "proxmox:root@pam")
        self.assertNotEqual(local_key, oidc_key)
        self.assertNotEqual(local_key, auth_manager.account_owner_key("alice@pve"))

    def test_existing_account_without_collection_owner_keeps_its_legacy_owner(self):
        alice = self.local_account("alice")
        legacy_owner = collections.LOCAL_ACCOUNT_PREFIX + alice["uid"]
        saved = self.saved(legacy_owner)
        collections.set_item(legacy_owner, saved["id"], "oci:jellyfin", True)
        auth_path = auth_manager.AUTH_CONFIG_FILE
        stored = json.loads(auth_path.read_text(encoding="utf-8"))
        stored_user = next(user for user in stored["users"] if user["username"] == "alice")
        del stored_user["collection_owner"]
        auth_path.write_text(json.dumps(stored), encoding="utf-8")

        # El fallback conserva el owner sin reescribir auth.json ni sus filas.
        before = auth_path.read_bytes()
        loaded = auth_manager.load_auth_config()
        existing = next(user for user in loaded["users"] if user["username"] == "alice")
        self.assertNotIn("collection_owner", existing)
        self.assertEqual(auth_manager.account_owner_key("alice"), legacy_owner)
        self.assertEqual(collections.list_collections(legacy_owner)[0]["item_keys"],
                         ["oci:jellyfin"])
        self.assertEqual(auth_path.read_bytes(), before)

    def test_the_same_subject_at_two_issuers_has_isolated_reads_and_writes(self):
        first = auth_manager.oidc_owner_key("https://one.test/issuer", "alice")
        second = auth_manager.oidc_owner_key("https://two.test/issuer", "alice")
        self.assertNotEqual(first, second)
        self.legacy_rows([(first, "Saved", True, ["oci:first"]),
                          (second, "Saved", True, ["oci:second"])])

        # Las claves v2 superan la migración sin fusionarse por tener el mismo sub.
        self.assertEqual(collections.list_collections(first)[0]["item_keys"], ["oci:first"])
        self.assertEqual(collections.list_collections(second)[0]["item_keys"], ["oci:second"])
        second_saved = collections.list_collections(second)[0]
        collections.set_item(second, second_saved["id"], "cs:second-new", True)
        self.assertEqual(collections.list_collections(first)[0]["item_keys"], ["oci:first"])
        self.assertEqual(collections.list_collections(second)[0]["item_keys"],
                         ["oci:second", "cs:second-new"])
        with self.assertRaises(collections.CollectionError) as raised:
            collections.set_item(second, collections.list_collections(first)[0]["id"],
                                 "oci:stolen", True)
        self.assertEqual(raised.exception.code, "not_found")

    def test_a_recreated_local_account_cannot_see_or_change_the_previous_data(self):
        old = self.local_account("alice")
        old_owner = auth_manager.account_owner_key("alice")
        collections.set_item(old_owner, self.saved(old_owner)["id"], "oci:jellyfin", True)
        old_collection = collections.create_collection(old_owner, "Work")
        collections.set_item(old_owner, old_collection["id"], "cs:plex", True)

        self.assertTrue(auth_manager.delete_user("alice")[0])
        new = self.local_account("alice")
        self.assertNotEqual(old["uid"], new["uid"])
        self.assertNotEqual(old["collection_owner"], new["collection_owner"])
        new_owner = auth_manager.account_owner_key("alice")
        self.assertNotEqual(old_owner, new_owner)

        # The new account gets a fresh Saved, never the old one.
        created = collections.list_collections(new_owner)
        self.assertEqual([c["name"] for c in created], ["Saved"])
        self.assertEqual(created[0]["item_keys"], [])
        self.assertNotEqual(created[0]["id"], self.saved(old_owner)["id"])
        # Nor can it read, rename, delete or change any collection of the old
        # account by id.
        for change in (lambda: collections.rename_collection(new_owner, old_collection["id"], "Mine"),
                       lambda: collections.delete_collection(new_owner, old_collection["id"]),
                       lambda: collections.set_item(new_owner, old_collection["id"], "oci:jellyfin", True)):
            with self.subTest(change=change):
                with self.assertRaises(collections.CollectionError) as raised:
                    change()
                self.assertEqual((raised.exception.code, raised.exception.status), ("not_found", 404))
        # Las filas antiguas siguen conservadas bajo su owner de colecciones.
        self.assertIn(old_owner, self.owners_in_db())
        self.assertEqual(
            collections.list_collections(old_owner)[1]["item_keys"], ["cs:plex"])


class CollectionNameMigrationTests(CollectionTestCase):
    def stored_rows(self, owner=ALICE):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute(
                "SELECT id, name, name_key, is_default FROM catalog_collections "
                "WHERE owner = ? ORDER BY id", (owner,)).fetchall()
        finally:
            conn.close()

    def stored_items_by_id(self, owner=ALICE):
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute(
                "SELECT c.id, i.item_key FROM catalog_collections c "
                "JOIN catalog_collection_items i ON i.collection_id = c.id "
                "WHERE c.owner = ? ORDER BY c.id, i.added_at, i.rowid", (owner,)).fetchall()
            result = {}
            for collection_id, key in rows:
                result.setdefault(collection_id, []).append(key)
            return result
        finally:
            conn.close()

    def test_existing_duplicates_are_renamed_deterministically_without_data_loss(self):
        entries = [
            (ALICE, "Saved", True, ["oci:default"]),
            (ALICE, "Ä", False, ["oci:upper"]),
            (ALICE, "ä", False, ["oci:lower"]),
            (ALICE, "A\u0308", False, ["oci:decomposed"]),
            (ALICE, "ä (2)", False, ["oci:existing-suffix"]),
            (ALICE, "Guardadas", False, ["oci:spanish"]),
            (ALICE, "Gespeichert", False, ["oci:german"]),
            (ALICE, "Principal", True, ["oci:second-default"]),
        ]
        self.pre_unicode_rows(entries)
        before_items = self.stored_items_by_id()

        first = collections.list_collections(ALICE)
        rows = self.stored_rows()
        self.assertEqual([row[1] for row in rows], [
            "Saved", "Ä", "ä (3)", "A\u0308 (4)", "ä (2)",
            "Guardadas (2)", "Gespeichert (2)", "Principal (2)",
        ])
        self.assertEqual([row[0] for row in rows], list(range(1, 9)))
        self.assertEqual([row[0] for row in rows if row[3]], [1])
        self.assertTrue(all(row[2] for row in rows))
        self.assertEqual(len({row[2] for row in rows}), len(rows))
        self.assertEqual(self.stored_items_by_id(), before_items)
        self.assertEqual(len(first), len(entries))

        # La marca versionada hace idempotente el rearranque y no cambia nombres.
        self.assertEqual(collections.list_collections(ALICE), first)
        self.assertEqual(self.stored_rows(), rows)
        conn = sqlite3.connect(self.db)
        try:
            marker = conn.execute(
                "SELECT value FROM catalog_collection_migrations WHERE name = ?",
                (collections.NAME_MIGRATION_NAME,)).fetchone()
        finally:
            conn.close()
        self.assertEqual(marker, ("complete",))

    def test_a_failed_name_migration_restores_rows_and_the_old_index(self):
        self.pre_unicode_rows([
            (ALICE, "Ä", False, ["oci:upper"]),
            (ALICE, "ä", False, ["oci:lower"]),
        ])
        before_items = self.stored_items_by_id()
        conn = sqlite3.connect(self.db)
        try:
            before = conn.execute(
                "SELECT id, owner, name, is_default FROM catalog_collections ORDER BY id").fetchall()
            conn.execute('''
                CREATE TRIGGER fixture_reject_name_migration
                BEFORE UPDATE OF name ON catalog_collections WHEN OLD.id = 2
                BEGIN SELECT RAISE(ABORT, 'fixture rejects name migration'); END
            ''')
            with self.assertRaises(sqlite3.IntegrityError):
                collections.migrate_collection_names(conn)
            after = conn.execute(
                "SELECT id, owner, name, is_default FROM catalog_collections ORDER BY id").fetchall()
            index_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'idx_catalog_collections_name'").fetchone()[0]
            marker = conn.execute(
                "SELECT value FROM catalog_collection_migrations WHERE name = ?",
                (collections.NAME_MIGRATION_NAME,)).fetchone()
            self.assertEqual(after, before)
            self.assertIn("NOCASE", index_sql)
            self.assertIsNone(marker)
            conn.execute("DROP TRIGGER fixture_reject_name_migration")
            conn.commit()
        finally:
            conn.close()

        # Sin el disparador, el siguiente arranque reintenta y conserva ambas filas.
        self.assertEqual(len(collections.list_collections(ALICE)), 3)
        self.assertEqual(self.stored_items_by_id(), before_items)

    def test_name_migration_respects_the_limit_and_preserves_an_alias_without_default(self):
        long_upper = "Ä" + "x" * (collections.MAX_NAME - 1)
        long_lower = "ä" + "x" * (collections.MAX_NAME - 1)
        self.pre_unicode_rows([
            (ALICE, long_upper, False, ["oci:long-upper"]),
            (ALICE, long_lower, False, ["oci:long-lower"]),
            (BOB, "Guardadas", False, ["oci:alias"]),
        ])
        before_alice = self.stored_items_by_id(ALICE)
        before_bob = self.stored_items_by_id(BOB)

        alice = collections.list_collections(ALICE)
        alice_rows = self.stored_rows(ALICE)
        original = [row for row in alice_rows if row[0] <= 2]
        self.assertEqual(len(alice), 3)  # Las dos heredadas y la predeterminada nueva.
        self.assertEqual(len(original), 2)
        self.assertTrue(all(len(row[1]) <= collections.MAX_NAME for row in original))
        self.assertTrue(original[1][1].endswith(" (2)"))
        self.assertEqual(self.stored_items_by_id(ALICE), before_alice)

        bob = collections.list_collections(BOB)
        bob_rows = self.stored_rows(BOB)
        self.assertEqual(len(bob), 2)
        self.assertEqual([row[1] for row in bob_rows], ["Guardadas (2)", "Saved"])
        self.assertEqual([row[3] for row in bob_rows], [0, 1])
        self.assertEqual(self.stored_items_by_id(BOB), before_bob)


class OwnerMigrationTests(CollectionTestCase):
    def test_legitimate_legacy_migration_preserves_reads_and_writes(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        self.legacy_rows([("alice", "Saved", True, ["oci:jellyfin", "cs:plex"]),
                          ("alice", "Work", False, ["pmx:abc123"])])
        listed = collections.list_collections(target)
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed],
                         [("Saved", ["oci:jellyfin", "cs:plex"]),
                          ("Work", ["pmx:abc123"])])
        self.assertNotIn("alice", self.owners_in_db())

        # Una migración con continuidad válida conserva tanto la lectura como
        # las escrituras posteriores, sin perder ninguna entrada anterior.
        updated = collections.set_item(target, listed[0]["id"], "oci:new", True)
        self.assertEqual(updated["item_keys"], ["oci:jellyfin", "cs:plex", "oci:new"])
        renamed = collections.rename_collection(target, listed[1]["id"], "Office")
        self.assertEqual(renamed["item_keys"], ["pmx:abc123"])
        self.assertEqual([(c["name"], c["item_keys"]) for c in collections.list_collections(target)],
                         [("Saved", ["oci:jellyfin", "cs:plex", "oci:new"]),
                          ("Office", ["pmx:abc123"])])

    def test_missing_config_then_same_name_signup_stays_quarantined(self):
        self.legacy_rows([("alice", "Saved", True, ["oci:private"]),
                          ("alice", "Work", False, ["cs:plex"])])
        legacy_ids = self.collection_ids("alice")
        conn = sqlite3.connect(self.db)
        try:
            collections.migrate_owners(conn)
            conn.commit()
        finally:
            conn.close()

        # El alta posterior recibe un uid nuevo, pero el nombre por sí solo no
        # prueba que sea la cuenta dueña de las filas legadas.
        alice = self.local_account("alice")
        new_owner = auth_manager.account_owner_key("alice", user=alice)
        listed = collections.list_collections(new_owner)
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed], [("Saved", [])])
        for change in (lambda: collections.rename_collection(new_owner, legacy_ids[1], "Mine"),
                       lambda: collections.delete_collection(new_owner, legacy_ids[1]),
                       lambda: collections.set_item(new_owner, legacy_ids[1], "oci:stolen", True)):
            with self.subTest(change=change):
                with self.assertRaises(collections.CollectionError) as raised:
                    change()
                self.assertEqual((raised.exception.code, raised.exception.status),
                                 ("not_found", 404))

        # La cuenta nueva sí puede escribir en sus datos, sin alterar la
        # cuarentena, que conserva íntegras las entradas antiguas.
        updated = collections.set_item(new_owner, listed[0]["id"], "oci:new", True)
        self.assertEqual(updated["item_keys"], ["oci:new"])
        orphan = collections.ORPHAN_OWNER_PREFIX + hashlib.sha256(b"alice").hexdigest()
        self.assertEqual(self.collection_ids(orphan), legacy_ids)
        self.assertEqual(self.stored_items(orphan), ["oci:private", "cs:plex"])

    def test_oidc_quarantine_preserves_the_blocked_local_migration(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        legacy_oidc = "oidc:alice"
        oidc_quarantine = (collections.AMBIGUOUS_OIDC_OWNER_PREFIX
                           + hashlib.sha256(legacy_oidc.encode("utf-8")).hexdigest())
        local_orphan = collections.ORPHAN_OWNER_PREFIX + hashlib.sha256(b"alice").hexdigest()
        self.legacy_rows([("alice", "Saved", True, ["oci:local-old"]),
                          (legacy_oidc, "Saved", True, ["oci:oidc-old"])])
        auth_path = auth_manager.AUTH_CONFIG_FILE
        valid_config = auth_path.read_text(encoding="utf-8")
        auth_path.unlink()

        conn = sqlite3.connect(self.db)
        try:
            self.assertFalse(collections.migrate_owners(conn))
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(self.stored_items(local_orphan), ["oci:local-old"])

        # El reintento finaliza la fase local sin recuperar por nombre y solo
        # después aplica la cuarentena OIDC, sin mezclar ambas procedencias.
        auth_path.write_text(valid_config, encoding="utf-8")
        conn = sqlite3.connect(self.db)
        try:
            self.assertTrue(collections.migrate_owners(conn))
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(collections.list_collections(target)[0]["item_keys"], [])
        self.assertEqual(self.stored_items(local_orphan), ["oci:local-old"])
        self.assertEqual(self.stored_items(oidc_quarantine), ["oci:oidc-old"])

    def test_delete_and_recreate_before_retry_cannot_claim_legacy_rows(self):
        old = self.local_account("alice")
        old_owner = auth_manager.account_owner_key("alice", user=old)
        self.legacy_rows([("alice", "Saved", True, ["oci:private"]),
                          ("alice", "Work", False, ["cs:plex"])])
        legacy_ids = self.collection_ids("alice")
        auth_path = auth_manager.AUTH_CONFIG_FILE
        valid_config = auth_path.read_text(encoding="utf-8")
        auth_path.unlink()
        conn = sqlite3.connect(self.db)
        try:
            # Reproduce el estado que dejaba la versión vulnerable tras no
            # encontrar auth.json: marcador bloqueado y owner todavía por nombre.
            conn.execute(
                "INSERT INTO catalog_collection_migrations (name, value) VALUES (?, ?)",
                (collections.OWNER_MIGRATION_NAME, "blocked:missing"))
            conn.commit()
        finally:
            conn.close()

        # Se restaura la configuración para poder borrar la cuenta original y
        # recrearla antes de que la migración bloqueada se reintente.
        auth_path.write_text(valid_config, encoding="utf-8")
        self.assertTrue(auth_manager.delete_user("alice")[0])
        new = self.local_account("alice")
        self.assertNotEqual(old["uid"], new["uid"])
        new_owner = auth_manager.account_owner_key("alice", user=new)
        self.assertNotEqual(old_owner, new_owner)
        listed = collections.list_collections(new_owner)
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed], [("Saved", [])])
        with self.assertRaises(collections.CollectionError) as raised:
            collections.set_item(new_owner, legacy_ids[1], "oci:stolen", True)
        self.assertEqual((raised.exception.code, raised.exception.status), ("not_found", 404))
        updated = collections.set_item(new_owner, listed[0]["id"], "oci:new", True)
        self.assertEqual(updated["item_keys"], ["oci:new"])

        orphan = collections.ORPHAN_OWNER_PREFIX + hashlib.sha256(b"alice").hexdigest()
        self.assertEqual(self.collection_ids(orphan), legacy_ids)
        self.assertEqual(self.stored_items(orphan), ["oci:private", "cs:plex"])

    def test_legacy_oidc_subject_is_quarantined_and_proxmox_keeps_data(self):
        legacy = "oidc:subject-1"
        quarantine = (collections.AMBIGUOUS_OIDC_OWNER_PREFIX
                      + hashlib.sha256(legacy.encode("utf-8")).hexdigest())
        current = auth_manager.oidc_owner_key("https://identity.test/current", "subject-1")
        self.legacy_rows([(legacy, "Saved", True, ["oci:jellyfin"]),
                          ("root@pam", "Saved", True, ["cs:plex"])])

        # Ni siquiera el emisor actual hereda las filas: no hay prueba de continuidad.
        self.assertEqual(collections.list_collections(current)[0]["item_keys"], [])
        proxmox = collections.list_collections("proxmox:root@pam")
        self.assertEqual(proxmox[0]["item_keys"], ["cs:plex"])
        self.assertEqual(self.stored_items(quarantine), ["oci:jellyfin"])
        self.assertEqual(set(self.owners_in_db()), {quarantine, current, "proxmox:root@pam"})
        self.assertEqual(self.migration_marker(collections.OIDC_OWNER_MIGRATION_NAME), "complete")

    def test_a_deleted_accounts_rows_are_orphaned_and_never_claimed_later(self):
        # A valid auth.json without accounts confirms that the account no
        # longer exists; a missing file does not and leaves the rows untouched.
        auth_manager.AUTH_CONFIG_FILE.write_text(
            json.dumps({"enabled": False, "users": []}), encoding="utf-8")
        self.legacy_rows([("ghost", "Saved", True, ["oci:jellyfin"]),
                          ("ghost", "Work", False, ["cs:plex"])])
        # The account does not exist at migration time: keep the rows, but not
        # under a name a new account called ghost could use.
        conn = sqlite3.connect(self.db)
        try:
            collections.migrate_owners(conn)
            conn.commit()
        finally:
            conn.close()
        owners = self.owners_in_db()
        self.assertEqual(len(owners), 1)
        self.assertTrue(owners[0].startswith(collections.ORPHAN_OWNER_PREFIX))
        orphan = owners[0]

        # Creating a new account with the same name gets only its own Saved.
        ghost = self.local_account("ghost")
        new_owner = collections.owner_for({
            "username": "ghost", "owner": auth_manager.account_owner_key("ghost", user=ghost)})
        listed = collections.list_collections(new_owner)
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed], [("Saved", [])])
        # The old rows are still preserved under the orphan key.
        conn = sqlite3.connect(self.db)
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM catalog_collections WHERE owner = ?", (orphan,)).fetchone()
            self.assertEqual(row[0], 2)
        finally:
            conn.close()

    def test_the_shared_local_owner_is_not_assigned_to_a_local_account(self):
        alice = self.local_account("local")
        self.legacy_rows([("local", "Saved", True, ["oci:jellyfin"])])
        local = collections.list_collections(collections.LOCAL_OWNER)
        self.assertEqual(local[0]["item_keys"], [])
        account = collections.list_collections(
            auth_manager.account_owner_key("local"))
        self.assertEqual([(c["name"], c["item_keys"]) for c in account], [("Saved", [])])
        quarantine = collections.AMBIGUOUS_LOCAL_OWNER
        self.assertIn(quarantine, self.owners_in_db())
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute(
                "SELECT i.item_key FROM catalog_collection_items i "
                "JOIN catalog_collections c ON c.id = i.collection_id WHERE c.owner = ?",
                (quarantine,)).fetchall()
            self.assertEqual([row[0] for row in rows], ["oci:jellyfin"])
        finally:
            conn.close()

    def test_a_structurally_invalid_auth_config_quarantines_legacy_rows(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        self.legacy_rows([("alice", "Saved", True, ["oci:jellyfin"])])
        auth_path = auth_manager.AUTH_CONFIG_FILE
        valid_config = auth_path.read_text(encoding="utf-8")
        malformed_config = json.dumps({"enabled": False, "users": [{"bad": "record"}]})
        auth_path.write_text(malformed_config, encoding="utf-8")
        auth_manager.load_auth_config()
        self.assertEqual(auth_path.read_text(encoding="utf-8"), malformed_config)
        orphan = collections.ORPHAN_OWNER_PREFIX + hashlib.sha256(b"alice").hexdigest()

        with mock.patch.object(auth_manager, "load_auth_config",
                               wraps=auth_manager.load_auth_config) as load_config:
            conn = sqlite3.connect(self.db)
            try:
                collections.migrate_owners(conn)
                conn.commit()
            finally:
                conn.close()
            load_config.assert_not_called()
        self.assertNotIn("alice", self.owners_in_db())
        self.assertEqual(self.stored_items(orphan), ["oci:jellyfin"])

        # Reparar el archivo no aporta continuidad con el intento anterior:
        # la cuenta puede escribir en sus datos nuevos, no recuperar los antiguos.
        auth_path.write_text(valid_config + "\n", encoding="utf-8")
        listed = collections.list_collections(target)
        self.assertEqual(listed[0]["item_keys"], [])
        updated = collections.set_item(target, listed[0]["id"], "oci:new", True)
        self.assertEqual(updated["item_keys"], ["oci:new"])
        self.assertEqual(self.stored_items(orphan), ["oci:jellyfin"])
        self.assertNotIn("alice", self.owners_in_db())

    def test_a_missing_auth_config_quarantines_named_and_local_rows(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        auth_path = auth_manager.AUTH_CONFIG_FILE
        valid_config = auth_path.read_text(encoding="utf-8")
        self.legacy_rows([("alice", "Saved", True, ["oci:jellyfin"]),
                          ("local", "Saved", True, ["cs:plex"])])
        auth_path.unlink()
        orphan = collections.ORPHAN_OWNER_PREFIX + hashlib.sha256(b"alice").hexdigest()

        conn = sqlite3.connect(self.db)
        try:
            collections.migrate_owners(conn)
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(set(self.owners_in_db()),
                         {orphan, collections.AMBIGUOUS_LOCAL_OWNER})
        self.assertEqual(self.stored_items(orphan), ["oci:jellyfin"])
        self.assertEqual(self.stored_items(collections.AMBIGUOUS_LOCAL_OWNER), ["cs:plex"])
        self.assertNotEqual(self.migration_marker(), "complete")

        # El archivo reaparece, pero no demuestra que el uid actual continuara
        # al propietario legado; ambas cuarentenas conservan sus entradas.
        auth_path.write_text(valid_config, encoding="utf-8")
        listed = collections.list_collections(target)
        self.assertEqual(listed[0]["item_keys"], [])
        local = collections.list_collections(collections.LOCAL_OWNER)
        self.assertEqual(local[0]["item_keys"], [])
        self.assertEqual(self.stored_items(orphan), ["oci:jellyfin"])
        self.assertEqual(self.stored_items(collections.AMBIGUOUS_LOCAL_OWNER), ["cs:plex"])
        self.assertEqual(self.migration_marker(), "complete")

    def test_an_auth_config_read_error_quarantines_legacy_rows(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        self.legacy_rows([("alice", "Saved", True, ["oci:jellyfin"]),
                          ("local", "Saved", True, ["cs:plex"])])
        orphan = collections.ORPHAN_OWNER_PREFIX + hashlib.sha256(b"alice").hexdigest()
        with mock.patch.object(Path, "read_text", side_effect=OSError("disk error")):
            conn = sqlite3.connect(self.db)
            try:
                collections.migrate_owners(conn)
                conn.commit()
            finally:
                conn.close()
        self.assertEqual(set(self.owners_in_db()),
                         {orphan, collections.AMBIGUOUS_LOCAL_OWNER})
        self.assertEqual(self.stored_items(orphan), ["oci:jellyfin"])
        self.assertEqual(self.stored_items(collections.AMBIGUOUS_LOCAL_OWNER), ["cs:plex"])
        self.assertNotEqual(self.migration_marker(), "complete")

        # Aunque el error sea transitorio, el siguiente intento no asigna los
        # nombres a un uid: finaliza el marcador y mantiene los datos aislados.
        listed = collections.list_collections(target)
        self.assertEqual(listed[0]["item_keys"], [])
        local = collections.list_collections(collections.LOCAL_OWNER)
        self.assertEqual(local[0]["item_keys"], [])
        self.assertEqual(self.stored_items(orphan), ["oci:jellyfin"])
        self.assertEqual(self.stored_items(collections.AMBIGUOUS_LOCAL_OWNER), ["cs:plex"])
        self.assertEqual(self.migration_marker(), "complete")

    def test_a_change_between_reads_uses_the_single_validated_snapshot(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        self.legacy_rows([("alice", "Saved", True, ["oci:jellyfin"])])
        valid_config = auth_manager.AUTH_CONFIG_FILE.read_text(encoding="utf-8")
        empty_config = json.dumps(auth_manager._empty_auth_config())
        with mock.patch.object(Path, "read_text",
                               side_effect=[valid_config, empty_config]) as read:
            listed = collections.list_collections(target)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(listed[0]["item_keys"], ["oci:jellyfin"])
        self.assertNotIn("alice", self.owners_in_db())
        self.assertEqual(self.migration_marker(), "complete")

    def test_completed_owner_migration_does_not_rescan_legacy_owners(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        self.legacy_rows([("alice", "Saved", True, ["oci:jellyfin"])])
        self.assertEqual(collections.list_collections(target)[0]["item_keys"], ["oci:jellyfin"])

        conn = sqlite3.connect(self.db)
        queries = []
        try:
            conn.set_trace_callback(queries.append)
            collections.migrate_owners(conn)
        finally:
            conn.close()
        self.assertFalse(any("SELECT DISTINCT owner FROM catalog_collections" in query
                             for query in queries))

    def test_migrating_into_an_existing_collection_merges_its_entries(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        self.legacy_rows([("alice", "Saved", True, ["oci:old"]),
                          ("alice", "Work", False, ["cs:old"])])
        conn = sqlite3.connect(self.db)
        try:
            # The new key already had collections with the same names.
            for name, default, key in (("Saved", 1, "oci:new"), ("Work", 0, "cs:new")):
                cursor = conn.execute(
                    "INSERT INTO catalog_collections "
                    "(owner, name, created_at, updated_at, is_default) "
                    "VALUES (?, ?, '2026-01-02T00:00:00+00:00', '2026-01-02T00:00:00+00:00', ?)",
                    (target, name, default))
                conn.execute(
                    "INSERT INTO catalog_collection_items (collection_id, item_key, added_at) "
                    "VALUES (?, ?, '2026-01-02T00:00:00+00:00')", (cursor.lastrowid, key))
            conn.commit()
            collections.migrate_owners(conn)
            conn.commit()
        finally:
            conn.close()
        listed = {c["name"]: c for c in collections.list_collections(target)}
        self.assertEqual(set(listed), {"Saved", "Work"})
        self.assertEqual(set(listed["Saved"]["item_keys"]), {"oci:old", "oci:new"})
        self.assertEqual(set(listed["Work"]["item_keys"]), {"cs:old", "cs:new"})
        self.assertTrue(listed["Saved"]["is_default"])
        self.assertNotIn("alice", self.owners_in_db())

    def test_migration_is_idempotent(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        self.legacy_rows([("alice", "Saved", True, ["oci:jellyfin"])])
        first = collections.list_collections(target)
        second = collections.list_collections(target)
        self.assertEqual(first, second)


class CollectionPermissionTests(unittest.TestCase):
    """The collections of a session are its own state: anyone signed in, and
    the one local owner of a Monitor without accounts, changes them; a
    read-only Monitor only reads them."""

    rules = ("/api/catalog/collections", "/api/catalog/collections/3",
             "/api/catalog/collections/3/items")

    def test_writing_a_collection_needs_the_own_state_of_the_session(self):
        for rule in self.rules:
            for method in ("POST", "PATCH", "DELETE", "PUT"):
                with self.subTest(rule=rule, method=method):
                    self.assertEqual(permissions.required(rule, method), permissions.SELF)

    def test_reading_the_collections_is_a_menux_reading(self):
        self.assertEqual(permissions.required("/api/catalog/collections", "GET"), "view")
        self.assertEqual(set(permissions.read_areas("/api/catalog/collections")), {"menux"})

    def test_a_signed_in_observer_keeps_their_own_collections(self):
        observer = permissions.permissions_of("observer")
        self.assertTrue(permissions.allows(observer, permissions.SELF, signed_in=True))
        self.assertTrue(permissions.allows(observer, permissions.SELF, signed_in=True,
                                           scope="full_admin"))

    def test_a_read_only_api_token_cannot_change_them(self):
        observer = permissions.permissions_of("observer")
        self.assertFalse(permissions.allows(observer, permissions.SELF, signed_in=True,
                                            scope="read_only"))

    def test_a_read_only_monitor_cannot_change_them(self):
        observer = permissions.permissions_of("observer")
        self.assertFalse(permissions.allows(observer, permissions.SELF, signed_in=False))

    def test_an_open_monitor_can(self):
        self.assertTrue(permissions.allows(permissions.permissions_of("admin"), permissions.SELF))


class HealthPersistenceMigrationRollbackTests(CollectionTestCase):
    def load_persistence(self):
        actual_path = type(Path())

        def redirected_path(*args, **kwargs):
            if args == ("/usr/local/share/proxmenux",):
                return actual_path(self.root)
            return actual_path(*args, **kwargs)

        spec = importlib.util.spec_from_file_location(
            "_rollback_health_persistence", SCRIPTS / "health_persistence.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        with mock.patch("pathlib.Path", redirected_path), \
                contextlib.redirect_stdout(io.StringIO()):
            spec.loader.exec_module(module)
        return module.health_persistence

    def test_a_mid_migration_failure_rolls_back_and_retries_on_next_start(self):
        alice = self.local_account("alice")
        target = auth_manager.account_owner_key("alice", user=alice)
        self.legacy_rows([("alice", "Saved", True, ["oci:old"])])
        conn = sqlite3.connect(self.db)
        try:
            cursor = conn.execute(
                "INSERT INTO catalog_collections "
                "(owner, name, created_at, updated_at, is_default) "
                "VALUES (?, 'Saved', '2026-01-02T00:00:00+00:00', "
                "'2026-01-02T00:00:00+00:00', 1)", (target,))
            conn.execute(
                "INSERT INTO catalog_collection_items (collection_id, item_key, added_at) "
                "VALUES (?, 'cs:new', '2026-01-02T00:00:00+00:00')", (cursor.lastrowid,))
            # Fails after the merge has inserted the legacy item into the
            # existing target collection and deleted the legacy item rows.
            conn.execute('''
                CREATE TRIGGER fixture_reject_legacy_delete
                BEFORE DELETE ON catalog_collections
                WHEN OLD.owner = 'alice'
                BEGIN
                    SELECT RAISE(ABORT, 'fixture rejects migration');
                END
            ''')
            conn.commit()
        finally:
            conn.close()

        self.load_persistence()

        conn = sqlite3.connect(self.db)
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            old_rows = conn.execute(
                "SELECT owner, name FROM catalog_collections WHERE owner = 'alice'").fetchall()
            old_items = conn.execute(
                "SELECT i.item_key FROM catalog_collection_items i "
                "JOIN catalog_collections c ON c.id = i.collection_id "
                "WHERE c.owner = 'alice'").fetchall()
            new_items = conn.execute(
                "SELECT i.item_key FROM catalog_collection_items i "
                "JOIN catalog_collections c ON c.id = i.collection_id "
                "WHERE c.owner = ?", (target,)).fetchall()
            marker = conn.execute(
                "SELECT value FROM catalog_collection_migrations WHERE name = ?",
                (collections.OWNER_MIGRATION_NAME,)).fetchone()
        finally:
            conn.close()

        self.assertIn("errors", tables)
        self.assertIn("catalog_collection_migrations", tables)
        self.assertEqual(old_rows, [("alice", "Saved")])
        self.assertEqual(old_items, [("oci:old",)])
        self.assertEqual(new_items, [("cs:new",)])
        self.assertIsNone(marker)

        # Once the failure is gone, the next initialization retries and
        # migrates the pending rows completely.
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("DROP TRIGGER fixture_reject_legacy_delete")
            conn.commit()
        finally:
            conn.close()
        self.load_persistence()
        conn = sqlite3.connect(self.db)
        try:
            owners = [row[0] for row in conn.execute(
                "SELECT DISTINCT owner FROM catalog_collections")]
            new_items = sorted(row[0] for row in conn.execute(
                "SELECT i.item_key FROM catalog_collection_items i "
                "JOIN catalog_collections c ON c.id = i.collection_id "
                "WHERE c.owner = ?", (target,)))
            marker = conn.execute(
                "SELECT value FROM catalog_collection_migrations WHERE name = ?",
                (collections.OWNER_MIGRATION_NAME,)).fetchone()
        finally:
            conn.close()
        self.assertEqual(owners, [target])
        self.assertEqual(new_items, ["cs:new", "oci:old"])
        self.assertEqual(marker, ("complete",))


class CollectionSchemaTests(unittest.TestCase):
    """The tables are part of the user state the health persistence starts,
    and catalog_collections creates them too, so either can be used first.
    The two initializers must produce the same columns, types, keys and
    indexes, not merely mention the same table names."""

    TABLES = ("catalog_collections", "catalog_collection_items", "catalog_collection_migrations")

    @staticmethod
    def schema_of(db_path):
        """The effective SQLite schema of the collection tables: columns
        (name, type, nullability, default, primary key), foreign keys and
        indexes (uniqueness, origin, key columns, order and collation)."""
        conn = sqlite3.connect(str(db_path))
        try:
            schema = {}
            for table in CollectionSchemaTests.TABLES:
                columns = [tuple(row) for row in conn.execute(
                    f"PRAGMA table_info({table})").fetchall()]
                foreign_keys = [tuple(row) for row in conn.execute(
                    f"PRAGMA foreign_key_list({table})").fetchall()]
                indexes = []
                for index in sorted(conn.execute(
                        f"PRAGMA index_list({table})").fetchall(),
                        key=lambda row: row[1]):
                    name = index[1]
                    key_info = [tuple(row) for row in conn.execute(
                        f"PRAGMA index_xinfo({name})").fetchall()]
                    indexes.append((name, index[2], index[3], index[4], key_info))
                schema[table] = {
                    "columns": columns,
                    "foreign_keys": foreign_keys,
                    "indexes": indexes,
                }
            return schema
        finally:
            conn.close()

    @staticmethod
    def health_persistence_schema(root):
        """Initialize a database through the real HealthPersistence startup,
        with its data directory redirected to root."""
        actual_path = type(Path())

        def redirected_path(*args, **kwargs):
            if args == ("/usr/local/share/proxmenux",):
                return actual_path(root)
            return actual_path(*args, **kwargs)

        spec = importlib.util.spec_from_file_location(
            "_schema_health_persistence", SCRIPTS / "health_persistence.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        with mock.patch("pathlib.Path", redirected_path), \
                contextlib.redirect_stdout(io.StringIO()):
            spec.loader.exec_module(module)
        return CollectionSchemaTests.schema_of(module.health_persistence.db_path)

    def test_both_initializers_build_the_same_collection_schema(self):
        with tempfile.TemporaryDirectory() as root:
            model_db = os.path.join(root, "model.db")
            conn = sqlite3.connect(model_db)
            try:
                collections.create_tables(conn)
                conn.commit()
            finally:
                conn.close()
            model_schema = self.schema_of(model_db)
            persistence_schema = self.health_persistence_schema(root)

        self.assertEqual(model_schema, persistence_schema)
        self.assertEqual(model_schema["catalog_collections"]["columns"], [
            (0, "id", "INTEGER", 0, None, 1),
            (1, "owner", "TEXT", 1, None, 0),
            (2, "name", "TEXT", 1, None, 0),
            (3, "name_key", "TEXT", 0, None, 0),
            (4, "created_at", "TEXT", 1, None, 0),
            (5, "updated_at", "TEXT", 1, None, 0),
            (6, "is_default", "INTEGER", 1, "0", 0),
        ])
        self.assertEqual(model_schema["catalog_collection_items"]["columns"], [
            (0, "collection_id", "INTEGER", 1, None, 1),
            (1, "item_key", "TEXT", 1, None, 2),
            (2, "added_at", "TEXT", 1, None, 0),
        ])

    def test_health_persistence_migrates_names_before_owners(self):
        persistence = (SCRIPTS / "health_persistence.py").read_text(encoding="utf-8")
        names = "catalog_collections.migrate_collection_names(conn)"
        owners = "catalog_collections.migrate_owners(conn)"
        self.assertIn(names, persistence)
        self.assertIn(owners, persistence)
        self.assertLess(persistence.index(names), persistence.index(owners))


if __name__ == "__main__":
    unittest.main()
