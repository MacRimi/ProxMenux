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
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import auth_manager  # noqa: E402
import catalog_collections as collections  # noqa: E402
import permissions  # noqa: E402

PASSWORD = "Fixture-Passw0rd!"
OTHER = "Another-Passw0rd!"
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
        return collections.owner_for({"username": username})

    def insert_stored_collections(self, entries):
        """Store collections directly, as rows already present in the db."""
        conn = sqlite3.connect(self.db)
        try:
            collections.create_tables(conn)
            for owner, name, default, items in entries:
                name_key = (collections._plain_name_key(collections.DEFAULT_NAME)
                            if default else collections._plain_name_key(name))
                cursor = conn.execute(
                    "INSERT INTO catalog_collections "
                    "(owner, name, name_key, created_at, updated_at, is_default) "
                    "VALUES (?, ?, ?, '2026-01-01T00:00:00+00:00', "
                    "'2026-01-01T00:00:00+00:00', ?)",
                    (owner, name, name_key, 1 if default else 0))
                collection_id = cursor.lastrowid
                for key in items:
                    conn.execute(
                        "INSERT INTO catalog_collection_items (collection_id, item_key, added_at) "
                        "VALUES (?, ?, '2026-01-01T00:00:00+00:00')", (collection_id, key))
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
                other = collections.create_collection(owner, "Other")
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.rename_collection(owner, other["id"], equivalent)
                self.assertEqual(raised.exception.code, "duplicate_name")
                stored = next(c for c in collections.list_collections(owner)
                              if c["id"] == other["id"])
                self.assertEqual(stored["name"], "Other")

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
        other = collections.create_collection(ALICE, "Other")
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
    def test_schema_runs_once_per_database_path(self):
        self.assertEqual([c["name"] for c in collections.list_collections(ALICE)],
                         ["Saved"])
        with mock.patch.object(collections, "create_tables") as create_tables:
            saved = self.saved()
            collections.set_item(ALICE, saved["id"], "oci:jellyfin", True)
            self.assertEqual(self.saved(BOB)["name"], "Saved")
        create_tables.assert_not_called()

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
        entries = [(ALICE, "Saved", True, [])]
        entries += [(ALICE, f"Legacy {index}", False, []) for index in range(
            collections.MAX_COLLECTIONS_PER_OWNER + 1)]
        self.insert_stored_collections(entries)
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
        self.assertEqual(collections.owner_for(None), "local")
        self.assertEqual(collections.owner_for(""), "local")
        self.assertEqual(collections.owner_for({"username": None, "profile": "admin"}), "local")

    def test_local_oidc_and_proxmox_accounts_use_stable_isolated_keys(self):
        alice = self.local_account("alice")
        local_key = "local:" + alice["uid"]
        self.assertEqual(collections.owner_for("alice"), local_key)
        self.assertEqual(collections.owner_for({"username": "alice"}), local_key)
        self.assertEqual(auth_manager.account_owner_key("alice"), local_key)
        self.assertNotIn("alice", local_key)
        self.assertEqual(collections.owner_for("oidc:subject-1"), "oidc:subject-1")
        self.assertEqual(collections.owner_for({"username": "oidc:subject-1"}), "oidc:subject-1")
        self.assertEqual(collections.owner_for("root@pam"), "proxmox:root@pam")
        self.assertEqual(collections.owner_for({"username": "root@pam"}), "proxmox:root@pam")
        self.assertEqual(auth_manager.account_owner_key("root@pam"), "proxmox:root@pam")
        self.assertNotEqual(local_key, "oidc:subject-1")
        self.assertNotEqual(local_key, "proxmox:root@pam")
        self.assertNotEqual("oidc:subject-1", "proxmox:root@pam")

    def test_unknown_and_plugin_identities_are_isolated_by_hash(self):
        expectations = {"ghost": "account:" + hashlib.sha256(b"ghost").hexdigest(),
                        "plugin:proxdnx": "account:" + hashlib.sha256(b"plugin:proxdnx").hexdigest()}
        for username, expected in expectations.items():
            with self.subTest(username=username):
                self.assertEqual(collections.owner_for(username), expected)
                self.assertEqual(collections.owner_for({"username": username}), expected)
        self.assertNotEqual(expectations["ghost"], expectations["plugin:proxdnx"])
        self.assertNotEqual(collections.owner_for("ghost"), "local")
        self.assertEqual([c["name"] for c in collections.list_collections(
            expectations["plugin:proxdnx"])], ["Saved"])

    def test_local_uid_owner_survives_a_password_reset(self):
        self.assertTrue(auth_manager.setup_auth("admin", PASSWORD)[0])
        original = auth_manager.find_user("admin")
        owner = collections.owner_for("admin")
        self.assertEqual(owner, "local:" + original["uid"])
        collections.create_collection(owner, "Work")

        self.assertTrue(auth_manager.choose_access_mode("read_only")[0])
        previous = auth_manager.load_auth_config()[auth_manager.PREVIOUS_ADMIN]
        self.assertEqual(previous["uid"], original["uid"])
        self.assertTrue(auth_manager.setup_auth("admin", OTHER)[0])
        recreated = auth_manager.find_user("admin")
        self.assertEqual(recreated["uid"], original["uid"])
        self.assertEqual(collections.owner_for("admin"), owner)
        listed = collections.list_collections(owner)
        self.assertEqual([c["name"] for c in listed], ["Saved", "Work"])

    def test_different_oidc_subjects_are_isolated(self):
        first = collections.owner_for("oidc:alice")
        second = collections.owner_for("oidc:bob")
        self.assertEqual((first, second), ("oidc:alice", "oidc:bob"))
        self.assertNotEqual(first, second)
        collections.set_item(first, self.saved(first)["id"], "oci:first", True)
        second_saved = self.saved(second)
        self.assertEqual(second_saved["item_keys"], [])
        collections.set_item(second, second_saved["id"], "cs:second", True)
        self.assertEqual(self.saved(first)["item_keys"], ["oci:first"])
        self.assertEqual(self.saved(second)["item_keys"], ["cs:second"])
        with self.assertRaises(collections.CollectionError) as raised:
            collections.set_item(second, self.saved(first)["id"], "oci:stolen", True)
        self.assertEqual(raised.exception.code, "not_found")

    def test_a_recreated_local_account_cannot_see_or_change_the_previous_data(self):
        old = self.local_account("alice")
        old_owner = self.owner_of("alice")
        self.assertEqual(old_owner, "local:" + old["uid"])
        collections.set_item(old_owner, self.saved(old_owner)["id"], "oci:jellyfin", True)
        old_collection = collections.create_collection(old_owner, "Work")
        collections.set_item(old_owner, old_collection["id"], "cs:plex", True)

        self.assertTrue(auth_manager.delete_user("alice")[0])
        # Without the account, the name does not resolve to the old uid owner.
        self.assertEqual(collections.owner_for("alice"),
                         "account:" + hashlib.sha256(b"alice").hexdigest())
        new = self.local_account("alice")
        self.assertNotEqual(old["uid"], new["uid"])
        new_owner = self.owner_of("alice")
        self.assertEqual(new_owner, "local:" + new["uid"])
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
        # The old rows are still stored under their owner key.
        self.assertIn(old_owner, self.owners_in_db())
        self.assertEqual(
            collections.list_collections(old_owner)[1]["item_keys"], ["cs:plex"])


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


class InstallQueueTests(CollectionTestCase):
    def test_concurrent_add_cannot_change_another_request_mode(self):
        both_read = threading.Barrier(2, timeout=5)

        def plan(keys):
            both_read.wait()
            return {"items": [{"key": key, "status": "needs_input",
                               "queue_modes": ["custom", "unattended"]} for key in keys]}

        def add(mode):
            try:
                row, = collections.update_install_queue(ALICE, {"add": "oci:test", "mode": mode})
                self.assertEqual(row["mode"], mode)
                return mode
            except collections.CollectionError as error:
                self.assertEqual(error.code, "queue_changed")
                return None

        with mock.patch("catalog_tab.oci_install_plan", side_effect=plan), ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(add, ("custom", "unattended")))
        row, = collections.install_queue(ALICE)
        self.assertCountEqual(outcomes, [row["mode"], None])

    def test_out_of_order_inventory_does_not_remove_the_wrong_entry(self):
        with mock.patch("catalog_tab.oci_install_plan") as plan:
            for keys in (["oci:first"], ["oci:first", "oci:second"]):
                plan.return_value = {"items": [{"key": k, "status": "needs_input", "queue_modes": ["custom"]}
                                               for k in keys]}
                collections.update_install_queue(ALICE, {"add": keys[-1]})
            before = collections.install_queue(ALICE)
            plan.return_value = {"items": [{"key": "oci:second", "status": "installed"},
                                           {"key": "oci:first", "status": "unavailable"}]}
            with self.assertRaises(collections.CollectionError) as fault:
                collections.update_install_queue(ALICE, {"check": True})
            self.assertEqual(fault.exception.code, "inventory_unavailable")
            self.assertEqual(collections.install_queue(ALICE), before)


class QueueHistoryTests(CollectionTestCase):
    def setUp(self):
        super().setUp()
        import catalog_queue_history as log

        # A closed socket precedes the final inventory read. Join the
        # background workers before restoring the planner and database.
        planner = mock.patch("catalog_tab.oci_install_plan", side_effect=RuntimeError("offline"))
        self.plan = planner.start()
        self.addCleanup(planner.stop)
        workers = []

        def thread(**kwargs):
            worker = threading.Thread(**kwargs)
            workers.append(worker)
            return worker

        def join():
            for worker in workers:
                worker.join(3)
                self.assertFalse(worker.is_alive())

        threads = mock.patch.object(log, "threading", Thread=thread)
        threads.start()
        self.addCleanup(threads.stop)
        self.addCleanup(join)

    def queue(self, batch, owner=ALICE):
        import catalog_queue_history as log
        with collections._connection() as db:
            db.executemany("INSERT INTO catalog_install_later(owner, mode, item_key) VALUES (?, ?, ?)",
                           [(owner, mode, "oci:" + app) for mode, app in
                            (pair.split(":") for pair in batch.split(","))])
        return log.queue_snapshot(owner, batch)

    def finish_batch(self, entries, *outcomes, disconnect=False):
        import catalog_queue_history as log
        import socket

        detached = threading.Event()
        monitor, worker = socket.socketpair()
        with worker, mock.patch.object(log, "_notify"):
            worker.settimeout(3)
            watch = threading.Thread(target=log._watch_batch, args=(monitor, ALICE, entries, detached, None))
            watch.start()
            for frame in outcomes:
                worker.sendall(b"B")
                self.assertEqual(worker.recv(1), b"Y")
                if disconnect:
                    detached.set()
                worker.sendall(frame)
            worker.shutdown(socket.SHUT_WR)
            watch.join(3)
            self.assertFalse(watch.is_alive())

    def test_completed_step_leaves_the_queue_even_after_disconnect(self):
        import catalog_queue_history as log
        entries = self.queue("custom:first,unattended:other")
        self.queue("custom:first", BOB)
        self.plan.side_effect = None
        self.plan.return_value = {"items": [{"key": "oci:first", "status": "installed"}]}
        self.finish_batch(entries, b"s\x00", disconnect=True)
        self.assertEqual([r["result"] for r in log.history(ALICE)], ["completed"])
        self.assertEqual([r["item_key"] for r in collections.install_queue(ALICE)], ["oci:other"])
        self.plan.assert_called_once_with(["oci:first"])
        self.assertEqual([r["item_key"] for r in collections.install_queue(BOB)], ["oci:first"])
        self.plan.reset_mock()
        self.finish_batch(entries[1:], b"f\x00")
        self.plan.assert_not_called()
        self.assertEqual([r["item_key"] for r in collections.install_queue(ALICE)], ["oci:other"])

    def test_one_review_after_a_batch_preserves_requeued_and_unverified_items(self):
        entries = self.queue("custom:first,custom:second,unattended:third,unattended:last")

        def recheck(keys):
            # A second tab replaces the same app while inventory is being read.
            collections.update_install_queue(ALICE, {"remove": entries[1][2]})
            self.queue("custom:second")
            return {"items": [{"key": key, "status": "duplicate" if key == "oci:third" else "installed"}
                              for key in keys]}

        self.plan.side_effect = recheck
        self.finish_batch(entries, b"S", b"s\x00", b"S", b"C")
        self.plan.assert_called_once_with(["oci:first", "oci:second", "oci:third"])
        after = collections.install_queue(ALICE)
        self.assertEqual([r["item_key"] for r in after], ["oci:third", "oci:last", "oci:second"])
        self.assertNotEqual(after[-1]["id"], entries[1][2])

    def test_inventory_failure_cannot_change_history_or_prune_an_unrelated_item(self):
        import catalog_queue_history as log
        entries = self.queue("custom:first")
        self.queue("custom:other")
        before = collections.install_queue(ALICE)
        for reply in [RuntimeError(), {"items": [{"key": "oci:other", "status": "installed"}]},
                      {"items": [{"key": "oci:first", "status": "unavailable"}]}]:
            self.plan.side_effect = [reply]
            self.finish_batch(entries, b"S")
            self.assertEqual(log.history(ALICE)[0]["result"], "completed")
            self.assertEqual(collections.install_queue(ALICE), before)

    def test_manual_check_accepts_only_the_same_concurrent_removal(self):
        first, second = self.queue("custom:first,custom:second")

        def recheck(keys):
            collections.update_install_queue(ALICE, {"remove": first[2]})
            return {"items": [{"key": "oci:first", "status": "installed"},
                              {"key": "oci:second", "status": "needs_input", "queue_modes": ["custom"]}]}

        self.plan.side_effect = recheck
        rows = collections.update_install_queue(ALICE, {"check": True})
        self.assertEqual([(r["item_key"], r["status"]) for r in rows], [("oci:second", "needs_input")])

        def removed_pending(keys):
            collections.update_install_queue(ALICE, {"remove": second[2]})
            return {"items": [{"key": "oci:second", "status": "needs_input", "queue_modes": ["custom"]}]}

        self.plan.side_effect = removed_pending
        with self.assertRaisesRegex(collections.CollectionError, "queue_changed"):
            collections.update_install_queue(ALICE, {"check": True})

    def test_prompts_stay_on_their_own_socket_and_out_of_history(self):
        import catalog_queue_history as log
        import queue
        import socket

        entries = self.queue("unattended:third,custom:first,custom:second")
        for cancelled in (True, False):
            prompts = queue.SimpleQueue()
            env = {}
            done = threading.Event()
            with mock.patch.object(log, "_notify", side_effect=lambda event, app: event == "failed" and done.set()), \
                    log.checkpoints(ALICE, entries, env, prompts=prompts) as fds:
                self.assertEqual(env["PROXMENUX_QUEUE_PROMPTS"], "1")
                with socket.socket(fileno=os.dup(fds[0])) as worker:
                    worker.settimeout(3)
                    for position in (1, 2, 3):
                        worker.sendall(b"W")
                        self.assertEqual(prompts.get(timeout=3), position)
                        self.assertEqual(log.history(ALICE), [])
                        self.assertEqual(log.history(BOB), [])
                        if cancelled and position == 2:
                            break
                        worker.sendall(b"D")
                        self.assertEqual(prompts.get(timeout=3), 0)
                    else:
                        worker.sendall(b"B")
                        self.assertEqual(worker.recv(1), b"Y")
                        worker.sendall(b"F")
                        self.assertTrue(done.wait(3))
            if cancelled:
                self.assertEqual(prompts.get(timeout=3), 0)
                self.assertEqual(log.history(ALICE), [])
                self.assertEqual(log.queue_snapshot(ALICE, "unattended:third,custom:first,custom:second"), entries)
        self.assertEqual([(r["app"], r["result"]) for r in log.history(ALICE)], [("first", "failed")])

    def test_unfinished_prompt_cannot_start_an_install(self):
        import catalog_queue_history as log
        import queue
        import socket

        steps = self.queue("unattended:first")
        for frames, approval, events in ((b"WB", b"", [1, 0]), (b"WDW", b"", [1, 0]),
                                         (b"WD", b"", [1, 0]), (b"B", b"Y", [])):
            with self.subTest(frames=frames):
                prompts = queue.SimpleQueue()
                server, worker = socket.socketpair()
                watch = threading.Thread(target=log._watch, args=(server, ALICE, steps, None, mock.Mock(), prompts))
                watch.start()
                with worker:
                    worker.settimeout(3)
                    worker.sendall(frames)
                    worker.shutdown(socket.SHUT_WR)
                    self.assertEqual(worker.recv(1), approval)
                watch.join(3)
                self.assertFalse(watch.is_alive())
                self.assertEqual([prompts.get_nowait() for _ in events], events)
                self.assertTrue(prompts.empty())
                self.assertEqual(len(log.history(ALICE)), int(bool(approval)))

    def test_replaced_entry_during_review_cannot_start(self):
        import catalog_queue_history as log
        import socket

        batch = "custom:first"
        original = self.queue(batch)
        with mock.patch.object(log, "_notify"), log.checkpoints(ALICE, original, {}) as fds:
            with socket.socket(fileno=os.dup(fds[0])) as worker:
                worker.settimeout(3)
                with collections._connection() as db:
                    db.execute("DELETE FROM catalog_install_later WHERE owner=?", (ALICE,))
                replacement = self.queue(batch)
                self.assertNotEqual(original, replacement)
                worker.sendall(b"B")
                self.assertEqual(worker.recv(1), b"R")
        self.assertEqual(log.history(ALICE), [])
        with self.assertRaisesRegex(collections.CollectionError, "queue_changed"):
            log.queue_snapshot(ALICE, "unattended:first")
        with self.assertRaisesRegex(collections.CollectionError, "queue_changed"):
            log.queue_snapshot(BOB, batch)

    def test_pending_order_checked_again_between_installations(self):
        import catalog_queue_history as log
        import socket

        batch = "custom:first,custom:second,custom:third"
        entries = self.queue(batch)
        read = collections._queue_rows
        with mock.patch.object(log, "_notify"), log.checkpoints(ALICE, entries, {}) as fds:
            with socket.socket(fileno=os.dup(fds[0])) as worker:
                worker.settimeout(3)
                worker.sendall(b"B")
                self.assertEqual(worker.recv(1), b"Y")
                # A second client reordered the remaining apps, preserving their IDs.
                with mock.patch.object(collections, "_queue_rows", lambda db, owner: read(db, owner)[::-1]):
                    worker.sendall(b"SB")
                    self.assertEqual(worker.recv(1), b"R")
                    with self.assertRaisesRegex(collections.CollectionError, "queue_changed"):
                        log.queue_snapshot(ALICE, batch)
        self.assertEqual([(r["app"], r["result"]) for r in log.history(ALICE)], [("first", "completed")])

        # An explicit retry is a subset. Pruning completed entries, unrelated
        # additions and a different account should not block it.
        retry = log.queue_snapshot(ALICE, "custom:second")
        with collections._connection() as db:
            db.execute("DELETE FROM catalog_install_later WHERE item_key='oci:first'")
        self.queue("custom:extra")
        self.queue(batch, BOB)
        step = log._begin(ALICE, retry)
        self.assertIsNotNone(step)
        self.assertIsNone(log._begin(ALICE, retry))

    def test_worker_outcomes_and_pause_between_applications(self):
        import catalog_queue_history as log
        import socket
        import types
        entries = self.queue("custom:example,unattended:next")
        manager = mock.Mock()
        manager.emit_event.side_effect = RuntimeError("private delivery details")
        with mock.patch.dict(sys.modules, {"notification_manager": types.SimpleNamespace(notification_manager=manager)}):
            for outcome, result in [(b"F", "failed"), (b"C", "cancelled"), (b"S", "completed"),
                                    (b"", "interrupted")]:
                server, client = socket.socketpair()
                worker = threading.Thread(target=log._watch, args=(server, ALICE, entries))
                with client:
                    client.settimeout(3)
                    worker.start()
                    client.sendall(b"B")
                    self.assertEqual(client.recv(1), b"Y")
                    active = log.history(ALICE)[0]
                    self.assertEqual(active["result"], "running")
                    self.assertIsNone(log._begin(ALICE, entries))
                    if outcome == b"S":
                        log.history(ALICE, {"id": active["id"], "paused": True})
                    client.sendall(outcome)
                    client.shutdown(socket.SHUT_WR)
                    worker.join(timeout=3)
                    self.assertFalse(worker.is_alive())
                row = log.history(ALICE)[0]
                self.assertEqual(row["result"], result)
                self.assertIsNotNone(row["seconds"])
                self.assertEqual(bool(row["paused"]), outcome in (b"", b"S"))
                if row["paused"]:
                    self.assertIsNone(log._begin(ALICE, entries[1:]))
                    log.history(ALICE, {"id": row["id"], "paused": False})
            self.assertEqual(log.history(BOB), [])
            self.assertNotIn("private", json.dumps(log.history(ALICE)))
            self.assertEqual([call.kwargs["event_type"] for call in manager.emit_event.call_args_list],
                             ["oci_queue_started", "oci_queue_failed", "oci_queue_started",
                              "oci_queue_started", "oci_queue_completed", "oci_queue_started"])

    def test_installer_exit_is_not_the_application_outcome(self):
        import catalog_queue_history as log
        import socket
        import types
        manager = types.SimpleNamespace(notification_manager=mock.Mock())
        with mock.patch.dict(sys.modules, {"notification_manager": manager}):
            env = {}
            with log.checkpoints(ALICE, self.queue("unattended:third,custom:first,custom:second"), env) as fds:
                self.assertEqual(env["PROXMENUX_QUEUE_EXIT_CODES"], "1")
                with socket.socket(fileno=os.dup(fds[0])) as worker:
                    worker.settimeout(3)
                    worker.sendall(b"B")
                    self.assertEqual(worker.recv(1), b"Y")
                    # An installer can exit successfully without confirming
                    # the application is ready. Preserve the engine's failure.
                    worker.sendall(b"s\x00B")
                    self.assertEqual(worker.recv(1), b"Y")
                    worker.sendall(b"f\x00")
                    self.assertEqual(worker.recv(1), b"")
            self.assertEqual([(r["app"], r["result"], r["installer_exit"]) for r in log.history(ALICE)],
                             [("second", "failed", 0), ("first", "completed", 0)])
            self.assertEqual(log.history(BOB), [])

    def test_old_engine_and_truncated_exit_do_not_invent_a_code(self):
        import catalog_queue_history as log
        import socket
        entries = self.queue("custom:demo")
        for frame, outcome, expected in ((b"S", "completed", None), (b"f\xff", "failed", 255),
                                         (b"s", "interrupted", None)):
            server, client = socket.socketpair()
            watcher = threading.Thread(target=log._watch, args=(server, ALICE, entries, None, mock.Mock()))
            with client:
                client.settimeout(3)
                watcher.start()
                client.sendall(b"B")
                self.assertEqual(client.recv(1), b"Y")
                client.sendall(frame)
                client.shutdown(socket.SHUT_WR)
                watcher.join(timeout=3)
                self.assertFalse(watcher.is_alive())
            row = log.history(ALICE)[0]
            self.assertEqual((row["result"], row["installer_exit"]), (outcome, expected))
            self.assertEqual(bool(row["paused"]), outcome == "interrupted")

    def test_optional_exit_storage_failure_keeps_the_engine_outcome(self):
        import catalog_queue_history as log
        import time

        step = log._begin(ALICE, self.queue("unattended:app"))
        with log._history(write=True) as db:
            db.execute("""CREATE TRIGGER reject_code BEFORE INSERT ON catalog_queue_exits
                          BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        log._finish(ALICE, step, "completed", time.monotonic(), 0)
        row = log.history(ALICE)[0]
        self.assertEqual((row["result"], row["installer_exit"]), ("completed", None))

    def test_slow_notification_does_not_block_the_next_checkpoint(self):
        import catalog_queue_history as log
        import socket
        entered, release, done = threading.Event(), threading.Event(), threading.Event()

        def slow(event, app):
            entered.set()
            release.wait(timeout=5)
            if app == "second" and event == "completed":
                done.set()

        with mock.patch.object(log, "_notify", side_effect=slow):
            env = {}
            with log.checkpoints(ALICE, self.queue("unattended:second,custom:first"), env) as fds:
                with socket.socket(fileno=os.dup(fds[0])) as worker:
                    worker.settimeout(2)
                    try:
                        worker.sendall(b"B")
                        self.assertEqual(worker.recv(1), b"Y")
                        self.assertTrue(entered.wait(timeout=2))
                        self.assertEqual(log.history(ALICE)[0]["app"], "first")
                        worker.sendall(b"SB")
                        self.assertEqual(worker.recv(1), b"Y")
                        worker.sendall(b"S")
                    finally:
                        release.set()
                    self.assertTrue(done.wait(timeout=2))

    def test_disconnected_terminal_cannot_approve_another_app(self):
        import catalog_queue_history as log
        import socket
        detached = threading.Event()
        server, client = socket.socketpair()
        with client:
            client.settimeout(2)
            steps = self.queue("custom:first,custom:second")
            watcher = threading.Thread(target=log._watch, args=(server, ALICE, steps, detached, mock.Mock()))
            watcher.start()
            client.sendall(b"B")
            self.assertEqual(client.recv(1), b"Y")
            detached.set()
            client.sendall(b"SB")
            self.assertEqual(client.recv(1), b"N")
            watcher.join(timeout=2)
            self.assertFalse(watcher.is_alive())
            self.assertEqual([row["app"] for row in log.history(ALICE)], ["first"])

    def test_log_is_bounded_per_account(self):
        import catalog_queue_history as log
        import time
        log._begin(BOB, self.queue("custom:other", BOB))
        for i in range(51):
            step = log._begin(ALICE, self.queue(f"custom:{i}"))
            log._finish(ALICE, step, "completed", time.monotonic(), 0)
        self.assertEqual([r["app"] for r in log.history(ALICE)], [str(i) for i in range(50, 0, -1)])
        self.assertEqual(len(log.history(BOB)), 1)
        with log._history() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_queue_exits").fetchone()[0], 50)


class CollectionSchemaTests(unittest.TestCase):
    """The tables are part of the user state the health persistence starts,
    and catalog_collections creates them too, so either can be used first.
    The two initializers must produce the same columns, types, keys and
    indexes, not merely mention the same table names."""

    TABLES = ("catalog_collections", "catalog_collection_items", "catalog_install_later", "catalog_install_order")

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
    def tables_of(db_path):
        conn = sqlite3.connect(str(db_path))
        try:
            return {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            conn.close()

    @staticmethod
    def index_signature(table_schema, name):
        for index_name, unique, _origin, _partial, key_info in table_schema["indexes"]:
            if index_name == name:
                return unique, [row[2] for row in key_info if row[5]]
        return None

    @staticmethod
    def health_persistence_db(root):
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
        return module.health_persistence.db_path

    def test_queue_name_is_reserved_in_every_language(self):
        for name in collections.QUEUE_NAME_KEYS:
            with self.assertRaises(collections.CollectionError) as refusal:
                collections._clean_name(" " + name.upper() + " ")
            self.assertEqual(refusal.exception.code, "duplicate_name")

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
            persistence_db = self.health_persistence_db(root)
            persistence_schema = self.schema_of(persistence_db)
            model_tables = self.tables_of(model_db)
            persistence_tables = self.tables_of(persistence_db)

        self.assertEqual(model_schema, persistence_schema)
        for tables in (model_tables, persistence_tables):
            self.assertTrue(set(self.TABLES) <= tables)
            self.assertNotIn("catalog_collection_migrations", tables)

        collections_table = model_schema["catalog_collections"]
        items_table = model_schema["catalog_collection_items"]
        self.assertEqual([row[1] for row in collections_table["columns"]],
                         ["id", "owner", "name", "name_key", "created_at",
                          "updated_at", "is_default"])
        self.assertEqual([row[2] for row in collections_table["columns"]],
                         ["INTEGER", "TEXT", "TEXT", "TEXT", "TEXT", "TEXT", "INTEGER"])
        self.assertEqual([row[5] for row in collections_table["columns"]],
                         [1, 0, 0, 0, 0, 0, 0])
        self.assertEqual([row[1] for row in items_table["columns"]],
                         ["collection_id", "item_key", "added_at"])
        self.assertEqual([row[2] for row in items_table["columns"]],
                         ["INTEGER", "TEXT", "TEXT"])
        self.assertEqual([row[5] for row in items_table["columns"]], [1, 2, 0])
        self.assertEqual(self.index_signature(collections_table, "idx_catalog_collections_name"),
                         (1, ["owner", "name_key"]))
        self.assertEqual(self.index_signature(items_table, "idx_catalog_collection_items_key"),
                         (0, ["item_key"]))


if __name__ == "__main__":
    unittest.main()
