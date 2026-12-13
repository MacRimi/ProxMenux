"""Saved applications and the collections of the Catalog, per user.

The data model lives in catalog_collections; the routes use the identity of
the session as the owner (permissions.py). Every test works on its own
temporary database.
"""

import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import catalog_collections as collections  # noqa: E402
import permissions  # noqa: E402


class CollectionTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = os.path.join(folder.name, "health_monitor.db")
        patcher = mock.patch.object(collections, "DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)

    def saved(self, owner="alice"):
        return next(c for c in collections.list_collections(owner) if c["is_default"])


class DefaultCollectionTests(CollectionTestCase):
    def test_the_first_read_creates_saved(self):
        created = collections.list_collections("alice")
        self.assertEqual([c["name"] for c in created], ["Saved"])
        self.assertTrue(created[0]["is_default"])
        self.assertEqual(created[0]["item_keys"], [])

    def test_saved_is_created_once(self):
        first = self.saved()
        self.assertEqual(self.saved()["id"], first["id"])
        self.assertEqual(len(collections.list_collections("alice")), 1)

    def test_saved_cannot_be_renamed_or_deleted(self):
        saved = self.saved()
        with self.assertRaises(collections.CollectionError) as raised:
            collections.rename_collection("alice", saved["id"], "Favourites")
        self.assertEqual(raised.exception.code, "default_collection")
        with self.assertRaises(collections.CollectionError) as raised:
            collections.delete_collection("alice", saved["id"])
        self.assertEqual(raised.exception.code, "default_collection")

    def test_saved_is_listed_before_the_own_collections(self):
        collections.create_collection("alice", "Zeta")
        collections.create_collection("alice", "alpha")
        names = [c["name"] for c in collections.list_collections("alice")]
        self.assertEqual(names, ["Saved", "alpha", "Zeta"])


class CollectionCrudTests(CollectionTestCase):
    def test_a_collection_is_created_with_a_trimmed_name(self):
        created = collections.create_collection("alice", "  Work  ")
        self.assertEqual(created["name"], "Work")
        self.assertFalse(created["is_default"])
        self.assertEqual(created["item_keys"], [])

    def test_an_empty_name_is_refused(self):
        for name in ("", "   ", None, 42):
            with self.subTest(name=name):
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.create_collection("alice", name)
                self.assertEqual(raised.exception.code, "invalid_name" if name in (None, 42) else "empty_name")

    def test_a_long_name_is_refused(self):
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection("alice", "x" * (collections.MAX_NAME + 1))
        self.assertEqual(raised.exception.code, "name_too_long")

    def test_a_duplicate_name_is_refused_without_case(self):
        collections.create_collection("alice", "Work")
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection("alice", "work")
        self.assertEqual(raised.exception.code, "duplicate_name")
        self.assertEqual(raised.exception.status, 409)

    def test_the_default_name_cannot_be_used_by_another_collection(self):
        self.saved()
        with self.assertRaises(collections.CollectionError) as raised:
            collections.create_collection("alice", "saved")
        self.assertEqual(raised.exception.code, "duplicate_name")

    def test_a_collection_is_renamed(self):
        created = collections.create_collection("alice", "Work")
        renamed = collections.rename_collection("alice", created["id"], "Office")
        self.assertEqual(renamed["name"], "Office")
        self.assertEqual(collections.list_collections("alice")[1]["name"], "Office")

    def test_a_collection_is_renamed_only_once(self):
        collections.create_collection("alice", "Work")
        other = collections.create_collection("alice", "Home")
        with self.assertRaises(collections.CollectionError) as raised:
            collections.rename_collection("alice", other["id"], "Work")
        self.assertEqual(raised.exception.code, "duplicate_name")

    def test_a_collection_is_deleted_with_its_entries(self):
        created = collections.create_collection("alice", "Work")
        collections.set_item("alice", created["id"], "oci:jellyfin", True)
        self.assertEqual(collections.delete_collection("alice", created["id"]), created["id"])
        self.assertEqual([c["name"] for c in collections.list_collections("alice")], ["Saved"])
        # The entries left with it: a new collection starts empty.
        again = collections.create_collection("alice", "Work")
        self.assertEqual(again["item_keys"], [])

    def test_a_missing_collection_is_not_found(self):
        with self.assertRaises(collections.CollectionError) as raised:
            collections.delete_collection("alice", 999)
        self.assertEqual((raised.exception.code, raised.exception.status), ("not_found", 404))


class CollectionItemTests(CollectionTestCase):
    def test_an_application_is_added_once_and_removed(self):
        saved = self.saved()
        added = collections.set_item("alice", saved["id"], "oci:jellyfin", True)
        self.assertEqual(added["item_keys"], ["oci:jellyfin"])
        again = collections.set_item("alice", saved["id"], "oci:jellyfin", True)
        self.assertEqual(again["item_keys"], ["oci:jellyfin"])
        removed = collections.set_item("alice", saved["id"], "oci:jellyfin", False)
        self.assertEqual(removed["item_keys"], [])

    def test_removing_what_is_not_there_is_not_an_error(self):
        saved = self.saved()
        removed = collections.set_item("alice", saved["id"], "cs:plex", False)
        self.assertEqual(removed["item_keys"], [])

    def test_every_kind_of_key_is_kept_in_the_order_it_was_added(self):
        saved = self.saved()
        for key in ("cs:plex", "oci:jellyfin", "pmx:0123456789abcdef"):
            collections.set_item("alice", saved["id"], key, True)
        self.assertEqual(self.saved()["item_keys"],
                         ["cs:plex", "oci:jellyfin", "pmx:0123456789abcdef"])

    def test_an_invalid_key_is_refused(self):
        saved = self.saved()
        for key in ("", "jellyfin", "docker:jellyfin", "oci:", "oci:../etc/passwd",
                    "cs:plex' OR 1=1", None, ["oci:jellyfin"], "oci:" + "x" * 200):
            with self.subTest(key=key):
                with self.assertRaises(collections.CollectionError) as raised:
                    collections.set_item("alice", saved["id"], key, True)
                self.assertEqual(raised.exception.code, "invalid_item")

    def test_present_has_to_be_a_boolean(self):
        saved = self.saved()
        with self.assertRaises(collections.CollectionError):
            collections.set_item("alice", saved["id"], "oci:jellyfin", "yes")

    def test_the_same_application_lives_in_several_collections(self):
        saved = self.saved()
        work = collections.create_collection("alice", "Work")
        collections.set_item("alice", saved["id"], "oci:jellyfin", True)
        collections.set_item("alice", work["id"], "oci:jellyfin", True)
        listed = collections.list_collections("alice")
        self.assertEqual([c["item_keys"] for c in listed], [["oci:jellyfin"], ["oci:jellyfin"]])


class OwnerIsolationTests(CollectionTestCase):
    def test_each_owner_has_their_own_saved(self):
        alice = self.saved("alice")
        bob = self.saved("bob")
        self.assertNotEqual(alice["id"], bob["id"])
        collections.set_item("alice", alice["id"], "oci:jellyfin", True)
        self.assertEqual(self.saved("bob")["item_keys"], [])

    def test_another_owners_collection_cannot_be_changed(self):
        alice = collections.create_collection("alice", "Work")
        for change in (lambda: collections.rename_collection("bob", alice["id"], "Mine"),
                       lambda: collections.delete_collection("bob", alice["id"]),
                       lambda: collections.set_item("bob", alice["id"], "oci:jellyfin", True)):
            with self.subTest(change=change):
                with self.assertRaises(collections.CollectionError) as raised:
                    change()
                self.assertEqual((raised.exception.code, raised.exception.status), ("not_found", 404))

    def test_a_monitor_without_accounts_keeps_one_local_owner(self):
        self.assertEqual(collections.owner_for(None), collections.LOCAL_OWNER)
        self.assertEqual(collections.owner_for("alice"), "alice")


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

    def test_a_read_only_monitor_cannot_change_them(self):
        observer = permissions.permissions_of("observer")
        self.assertFalse(permissions.allows(observer, permissions.SELF, signed_in=False))

    def test_an_open_monitor_can(self):
        self.assertTrue(permissions.allows(permissions.permissions_of("admin"), permissions.SELF))


class CollectionSchemaTests(unittest.TestCase):
    """The tables are part of the user state the health persistence starts,
    and catalog_collections creates them too, so either can be used first."""

    def test_both_modules_declare_the_same_tables(self):
        persistence = (SCRIPTS / "health_persistence.py").read_text(encoding="utf-8")
        model = Path(collections.__file__).read_text(encoding="utf-8")
        for table in ("catalog_collections", "catalog_collection_items"):
            with self.subTest(table=table):
                self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", persistence)
                self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", model)
        for column in ("owner", "name", "created_at", "updated_at", "is_default"):
            self.assertRegex(persistence, rf"catalog_collections \((?:.|\n)*?\b{column}\b")


if __name__ == "__main__":
    unittest.main()
