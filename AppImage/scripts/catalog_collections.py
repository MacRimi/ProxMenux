"""Saved applications and custom collections of the Catalog tab, per user.

Every user has a default collection, Saved, created the first time the
Catalog asks for the collections; the rest are their own. An application
keeps the key the catalog already gives it, ``kind:id`` (``oci:<id>``,
``cs:<slug>`` or ``pmx:<key>``), so an entry survives catalog refreshes and
a rename in the catalog only changes what the card shows.

The rows live beside the rest of the Monitor's user state, in
``health_monitor.db`` (see ``health_persistence``): the tables are created
there at startup and here whenever a connection opens, so either module can
be used first.

The owner is the account a request was signed in with. A Monitor in open
mode has no account, so every request shares one local owner; read-only mode
can read the collections but not change them (see ``permissions.py``, which
asks for ``self`` on the routes that write). An entry whose application
leaves the catalog is kept, not deleted: the collection still holds it, and
the view shows the applications the catalog still offers.
"""

import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

DB_PATH = "/usr/local/share/proxmenux/health_monitor.db"

# The default collection and the owner shared when the Monitor has no
# account (open mode): the collections still persist, for whoever opens it.
DEFAULT_NAME = "Saved"
LOCAL_OWNER = "local"

MAX_NAME = 64
MAX_ITEM_KEY = 200

# An application of the catalog, by the key the catalog gives it.
_ITEM_KEY = re.compile(r"^(?:oci|cs|pmx):[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_lock = threading.RLock()


class CollectionError(Exception):
    """A refusal of the collection routes, with the code the interface
    translates and the HTTP status that goes with it."""

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def create_tables(cursor):
    """The tables of the collections, on an open cursor. Both this module and
    health_persistence start them, so keep the two statements in sync."""
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS catalog_collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0
        )
    ''')
    cursor.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS idx_catalog_collections_name
        ON catalog_collections(owner, name COLLATE NOCASE)
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS catalog_collection_items (
            collection_id INTEGER NOT NULL,
            item_key TEXT NOT NULL,
            added_at TEXT NOT NULL,
            PRIMARY KEY (collection_id, item_key)
        )
    ''')
    cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_catalog_collection_items_key
        ON catalog_collection_items(item_key)
    ''')


@contextmanager
def _connection():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA busy_timeout=5000')
        conn.execute('PRAGMA foreign_keys=ON')
        create_tables(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def owner_for(username):
    """Whose collections these are: the signed-in account, or the one local
    owner of a Monitor without accounts."""
    return username or LOCAL_OWNER


def _clean_name(name):
    if not isinstance(name, str):
        raise CollectionError("invalid_name")
    name = name.strip()
    if not name:
        raise CollectionError("empty_name")
    if len(name) > MAX_NAME:
        raise CollectionError("name_too_long")
    return name


def _check_item_key(item_key):
    if not isinstance(item_key, str) or len(item_key) > MAX_ITEM_KEY or not _ITEM_KEY.match(item_key):
        raise CollectionError("invalid_item")
    return item_key


def _saved_id(conn, owner):
    """The id of the owner's Saved collection, created when it is missing."""
    row = conn.execute(
        "SELECT id FROM catalog_collections WHERE owner = ? AND is_default = 1", (owner,)).fetchone()
    if row:
        return row[0]
    now = _now()
    try:
        cursor = conn.execute(
            "INSERT INTO catalog_collections (owner, name, created_at, updated_at, is_default) "
            "VALUES (?, ?, ?, ?, 1)", (owner, DEFAULT_NAME, now, now))
    except sqlite3.IntegrityError:
        # Another request created it first, or the owner already had their own
        # collection named Saved: either way, that one is the default.
        conn.execute(
            "UPDATE catalog_collections SET is_default = 1 "
            "WHERE owner = ? AND name = ? COLLATE NOCASE", (owner, DEFAULT_NAME))
        row = conn.execute(
            "SELECT id FROM catalog_collections WHERE owner = ? AND is_default = 1", (owner,)).fetchone()
        return row[0]
    return cursor.lastrowid


def _collection(conn, owner, collection_id):
    row = conn.execute(
        "SELECT id, name, created_at, updated_at, is_default FROM catalog_collections "
        "WHERE id = ? AND owner = ?", (collection_id, owner)).fetchone()
    if not row:
        raise CollectionError("not_found", 404)
    return dict(row)


def _items(conn, collection_id):
    rows = conn.execute(
        "SELECT item_key FROM catalog_collection_items WHERE collection_id = ? "
        "ORDER BY added_at, rowid", (collection_id,)).fetchall()
    return [row[0] for row in rows]


def _payload(conn, row):
    return {"id": row["id"], "name": row["name"], "is_default": bool(row["is_default"]),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "item_keys": _items(conn, row["id"])}


def list_collections(owner):
    """Every collection of the owner, Saved first and then by name."""
    with _lock, _connection() as conn:
        _saved_id(conn, owner)
        rows = conn.execute(
            "SELECT id, name, created_at, updated_at, is_default FROM catalog_collections "
            "WHERE owner = ? ORDER BY is_default DESC, name COLLATE NOCASE", (owner,)).fetchall()
        return [_payload(conn, row) for row in rows]


def create_collection(owner, name):
    name = _clean_name(name)
    with _lock, _connection() as conn:
        _saved_id(conn, owner)
        now = _now()
        try:
            cursor = conn.execute(
                "INSERT INTO catalog_collections (owner, name, created_at, updated_at, is_default) "
                "VALUES (?, ?, ?, ?, 0)", (owner, name, now, now))
        except sqlite3.IntegrityError:
            raise CollectionError("duplicate_name", 409) from None
        return _payload(conn, _collection(conn, owner, cursor.lastrowid))


def rename_collection(owner, collection_id, name):
    name = _clean_name(name)
    with _lock, _connection() as conn:
        row = _collection(conn, owner, collection_id)
        if row["is_default"]:
            raise CollectionError("default_collection", 400)
        try:
            conn.execute(
                "UPDATE catalog_collections SET name = ?, updated_at = ? WHERE id = ?",
                (name, _now(), collection_id))
        except sqlite3.IntegrityError:
            raise CollectionError("duplicate_name", 409) from None
        return _payload(conn, _collection(conn, owner, collection_id))


def delete_collection(owner, collection_id):
    with _lock, _connection() as conn:
        row = _collection(conn, owner, collection_id)
        if row["is_default"]:
            raise CollectionError("default_collection", 400)
        conn.execute("DELETE FROM catalog_collection_items WHERE collection_id = ?", (collection_id,))
        conn.execute("DELETE FROM catalog_collections WHERE id = ?", (collection_id,))
        return collection_id


def set_item(owner, collection_id, item_key, present):
    """Adds or removes an application of the owner's collection. Adding twice
    keeps the first day it was added; removing one that is not there is not
    an error, so a picker can repeat its answer."""
    item_key = _check_item_key(item_key)
    if not isinstance(present, bool):
        raise CollectionError("invalid_item")
    with _lock, _connection() as conn:
        _collection(conn, owner, collection_id)
        if present:
            conn.execute(
                "INSERT OR IGNORE INTO catalog_collection_items (collection_id, item_key, added_at) "
                "VALUES (?, ?, ?)", (collection_id, item_key, _now()))
        else:
            conn.execute(
                "DELETE FROM catalog_collection_items WHERE collection_id = ? AND item_key = ?",
                (collection_id, item_key))
        conn.execute("UPDATE catalog_collections SET updated_at = ? WHERE id = ?",
                     (_now(), collection_id))
        return _payload(conn, _collection(conn, owner, collection_id))
