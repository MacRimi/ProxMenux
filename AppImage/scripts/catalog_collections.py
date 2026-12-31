"""Saved applications and custom collections of the Catalog tab, per account.

Every user has a default collection, Saved, created the first time the
Catalog asks for the collections; the rest are their own. An application
keeps the key the catalog already gives it, ``kind:id`` (``oci:<id>``,
``cs:<slug>`` or ``pmx:<key>``), so an entry survives catalog refreshes and
a rename in the catalog only changes what the card shows.

The rows live beside the rest of the Monitor's user state, in
``health_monitor.db`` (see ``health_persistence``): the tables are created
there at startup and here on the first connection to each database path, so
either module can be used first. The WAL journal mode and schema are
initialized once per path; the connection-level pragmas are still applied to
every connection.

The owner is a stable identifier derived on the server from the verified
account (see ``auth_manager.account_owner_key``): a local account uses its
``uid``, an OIDC session uses its subject, and a Proxmox VE account uses its
user id with the realm. The request never supplies the owner. An open or
read-only Monitor without accounts shares one local owner. Write routes need
``self`` (see ``permissions.py``): a signed-in account, including an Observer,
changes its own collections; a ``read_only`` token only reads them.

An entry whose application leaves the catalog is kept, not deleted: the
collection still holds it, and the view shows the applications the catalog
still offers. Those old entries count towards the collection limit and can be
removed, but they are never dropped to make room for new entries.

The number of collections of an owner and the number of entries of a
collection are limited so an authenticated account cannot grow the database
and the API responses without bound. The limits are enforced here, not only
in the interface, and do not truncate collections that already hold more
entries.

Visible names are compared with NFKC, ``casefold`` and a final NFKC
normalization.
"""

import os
import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone


def _plain_name_key(name):
    """Canonical Unicode key: compatibility, case folding and final normalization."""
    return unicodedata.normalize(
        "NFKC", unicodedata.normalize("NFKC", name).casefold())


DB_PATH = "/usr/local/share/proxmenux/health_monitor.db"

# The default collection and the owner shared when the Monitor has no
# account (open mode): the collections still persist, for whoever opens it.
DEFAULT_NAME = "Saved"
# The interface translates the default; these aliases cannot belong to another
# collection, even when the active language is different.
DEFAULT_NAME_ALIASES = frozenset({
    "Saved", "Gespeichert", "Guardadas", "Enregistrées", "Salvate",
    "Сохранённые", "Uložené", "Sparade",
})
DEFAULT_NAME_KEY = _plain_name_key(DEFAULT_NAME)
DEFAULT_ALIAS_KEYS = frozenset(_plain_name_key(name) for name in DEFAULT_NAME_ALIASES)

# The system queue has its own IDs, independent of user-editable collections.
QUEUE_NAME_KEYS = frozenset(_plain_name_key(name) for name in (
    "Install later", "Später installieren", "Instalar más tarde", "Installer plus tard",
    "Installa più tardi", "Instalar mais tarde", "Установить позже", "Nainštalovať neskôr",
    "Installera senare",
))

LOCAL_OWNER = "local"
# Stable owner namespaces (kept in sync with auth_manager).
LOCAL_ACCOUNT_PREFIX = "local:"
OIDC_ACCOUNT_PREFIX = "oidc:"
PROXMOX_ACCOUNT_PREFIX = "proxmox:"
EXTERNAL_ACCOUNT_PREFIX = "account:"

MAX_NAME = 64
MAX_ITEM_KEY = 200
# The limits of the stored data: Saved counts as one of an owner's collections,
# and every stored key counts as an entry even when the catalog no longer
# offers it.
MAX_COLLECTIONS_PER_OWNER = 50
MAX_ITEMS_PER_COLLECTION = 200
# Short aliases kept for callers that refer to the limits by their kind.
MAX_COLLECTIONS = MAX_COLLECTIONS_PER_OWNER
MAX_ITEMS = MAX_ITEMS_PER_COLLECTION

# An application of the catalog, by the key the catalog gives it.
_ITEM_KEY = re.compile(r"(?:oci|cs|pmx):[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

_lock = threading.RLock()
# Databases whose WAL mode and schema are already initialized in this
# process, keyed by the resolved path.
_initialized_paths = set()


class CollectionError(Exception):
    """A refusal of the collection routes, with the code the interface
    translates and the HTTP status that goes with it."""

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def create_tables(cursor):
    """Create the collection tables on an open cursor. Both this module and
    health_persistence create them, so keep the two statements in sync."""
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS catalog_collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            name TEXT NOT NULL,
            name_key TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS catalog_install_later (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            item_key TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'custom' CHECK (mode IN ('custom', 'unattended')),
            UNIQUE (owner, item_key)
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS catalog_install_order (
            entry_id INTEGER PRIMARY KEY REFERENCES catalog_install_later(id) ON DELETE CASCADE,
            position INTEGER NOT NULL
        )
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
    cursor.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS idx_catalog_collections_name
        ON catalog_collections(owner, name_key)
    ''')


def _database_path_key():
    """Resolved path of the configured database, used as the initialization
    cache key even when a test patches DB_PATH to a temporary file."""
    return os.path.realpath(os.path.abspath(os.fspath(DB_PATH)))


@contextmanager
def _connection():
    path_key = _database_path_key()
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        # These apply to this connection only, so they are set every time.
        conn.execute('PRAGMA busy_timeout=5000')
        conn.execute('PRAGMA foreign_keys=ON')
        with _lock:
            if path_key not in _initialized_paths:
                # WAL is persistent in the database file; schema creation only
                # needs to run once per path.
                conn.execute('PRAGMA journal_mode=WAL')
                create_tables(conn)
                # Commit the initialization separately so a failed operation
                # cannot roll back the schema.
                conn.commit()
                _initialized_paths.add(path_key)
        yield conn
        conn.commit()
    except BaseException:
        # A failure halfway through an operation must not leave part of it
        # stored: the connection closes without committing, and rollback makes
        # that explicit for callers that reuse the connection.
        conn.rollback()
        raise
    finally:
        conn.close()


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def owner_for(identity):
    """Resolve the owner of ``g.identity`` or of a server string.

    An OIDC identity without a subject is refused: using the shared local owner
    would be a leak between accounts, not a safe alternative.
    """
    if isinstance(identity, dict):
        username = identity.get("username")
    elif isinstance(identity, str):
        username = identity
    else:
        return LOCAL_OWNER
    if not username:
        return LOCAL_OWNER
    import auth_manager
    owner = auth_manager.account_owner_key(username)
    if owner is not None:
        return owner
    if isinstance(username, str) and username.startswith(auth_manager.OIDC_PREFIX):
        raise ValueError("OIDC identity requires a non-empty subject")
    return LOCAL_OWNER


def _clean_name(name):
    if not isinstance(name, str):
        raise CollectionError("invalid_name")
    name = name.strip()
    if not name:
        raise CollectionError("empty_name")
    if len(name) > MAX_NAME:
        raise CollectionError("name_too_long")
    if _plain_name_key(name) in QUEUE_NAME_KEYS:
        raise CollectionError("duplicate_name", 409)
    return name


def _collection_name_key(name, is_default=False):
    """Unique visible key; the default and its translations are one alias."""
    key = _plain_name_key(name)
    if is_default or key in DEFAULT_ALIAS_KEYS:
        return DEFAULT_NAME_KEY
    return key


def _check_item_key(item_key):
    if not isinstance(item_key, str) or len(item_key) > MAX_ITEM_KEY or not _ITEM_KEY.fullmatch(item_key):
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
            "INSERT INTO catalog_collections "
            "(owner, name, name_key, created_at, updated_at, is_default) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (owner, DEFAULT_NAME, DEFAULT_NAME_KEY, now, now))
    except sqlite3.IntegrityError:
        # Another request created it first, or the owner already had their own
        # collection named Saved: either way, that one is the default.
        conn.execute(
            "UPDATE catalog_collections SET is_default = 1 "
            "WHERE owner = ? AND name_key = ?", (owner, DEFAULT_NAME_KEY))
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


def _payload(row, item_keys):
    return {"id": row["id"], "name": row["name"], "is_default": bool(row["is_default"]),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "item_keys": item_keys}


def list_collections(owner):
    """Every collection of the owner, Saved first and then by name.

    The collections and all their entries are read in two bulk queries, not
    one additional query per collection, and both keep their stored order.
    The per-owner and per-collection limits bound the size of the result."""
    with _lock, _connection() as conn:
        _saved_id(conn, owner)
        rows = conn.execute(
            "SELECT id, name, created_at, updated_at, is_default FROM catalog_collections "
            "WHERE owner = ? ORDER BY is_default DESC, name COLLATE NOCASE", (owner,)).fetchall()
        item_keys = {row["id"]: [] for row in rows}
        if item_keys:
            item_rows = conn.execute(
                "SELECT i.collection_id, i.item_key "
                "FROM catalog_collection_items i "
                "JOIN catalog_collections c ON c.id = i.collection_id "
                "WHERE c.owner = ? "
                "ORDER BY i.collection_id, i.added_at, i.rowid", (owner,)).fetchall()
            for collection_id, item_key in item_rows:
                keys = item_keys.get(collection_id)
                if keys is not None:
                    keys.append(item_key)
        return [_payload(row, item_keys[row["id"]]) for row in rows]


def create_collection(owner, name, item_key=None):
    """Creates a collection for the owner. When ``item_key`` is given, the
    application is added in the same transaction, so the picker never leaves
    an empty collection behind if adding the application fails."""
    name = _clean_name(name)
    if item_key is not None:
        item_key = _check_item_key(item_key)
    with _lock, _connection() as conn:
        _saved_id(conn, owner)
        count = conn.execute(
            "SELECT COUNT(*) FROM catalog_collections WHERE owner = ?", (owner,)).fetchone()[0]
        if count >= min(MAX_COLLECTIONS_PER_OWNER, MAX_COLLECTIONS):
            raise CollectionError("too_many_collections", 400)
        now = _now()
        try:
            cursor = conn.execute(
                "INSERT INTO catalog_collections "
                "(owner, name, name_key, created_at, updated_at, is_default) "
                "VALUES (?, ?, ?, ?, ?, 0)",
                (owner, name, _collection_name_key(name), now, now))
        except sqlite3.IntegrityError:
            raise CollectionError("duplicate_name", 409) from None
        if item_key is not None:
            _insert_item(conn, cursor.lastrowid, item_key)
        collection_id = cursor.lastrowid
        return _payload(_collection(conn, owner, collection_id),
                        _items(conn, collection_id))


def create_collection_with_item(owner, name, item_key):
    """Creates a collection and saves an application in it as one atomic
    operation: either both are stored or neither is."""
    return create_collection(owner, name, item_key)


def rename_collection(owner, collection_id, name):
    name = _clean_name(name)
    with _lock, _connection() as conn:
        row = _collection(conn, owner, collection_id)
        if row["is_default"]:
            raise CollectionError("default_collection", 400)
        try:
            conn.execute(
                "UPDATE catalog_collections SET name = ?, name_key = ?, updated_at = ? WHERE id = ?",
                (name, _collection_name_key(name), _now(), collection_id))
        except sqlite3.IntegrityError:
            raise CollectionError("duplicate_name", 409) from None
        return _payload(_collection(conn, owner, collection_id),
                        _items(conn, collection_id))


def delete_collection(owner, collection_id):
    with _lock, _connection() as conn:
        row = _collection(conn, owner, collection_id)
        if row["is_default"]:
            raise CollectionError("default_collection", 400)
        conn.execute("DELETE FROM catalog_collection_items WHERE collection_id = ?", (collection_id,))
        conn.execute("DELETE FROM catalog_collections WHERE id = ?", (collection_id,))
        return collection_id


def _insert_item(conn, collection_id, item_key):
    """Adds one application to a collection inside an open transaction,
    respecting the per-collection limit."""
    exists = conn.execute(
        "SELECT 1 FROM catalog_collection_items WHERE collection_id = ? AND item_key = ?",
        (collection_id, item_key)).fetchone()
    if exists:
        return
    count = conn.execute(
        "SELECT COUNT(*) FROM catalog_collection_items WHERE collection_id = ?",
        (collection_id,)).fetchone()[0]
    if count >= min(MAX_ITEMS_PER_COLLECTION, MAX_ITEMS):
        raise CollectionError("too_many_items", 400)
    conn.execute(
        "INSERT INTO catalog_collection_items (collection_id, item_key, added_at) "
        "VALUES (?, ?, ?)", (collection_id, item_key, _now()))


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
            _insert_item(conn, collection_id, item_key)
        else:
            conn.execute(
                "DELETE FROM catalog_collection_items WHERE collection_id = ? AND item_key = ?",
                (collection_id, item_key))
        conn.execute("UPDATE catalog_collections SET updated_at = ? WHERE id = ?",
                     (_now(), collection_id))
        return _payload(_collection(conn, owner, collection_id),
                        _items(conn, collection_id))


def _queue_rows(conn, owner):
    # New entries follow all existing positions. Moving a row never changes
    # its identity or the order of the other installation mode.
    return [dict(row) for row in conn.execute("""
        SELECT id, item_key, mode FROM catalog_install_later
        LEFT JOIN catalog_install_order ON entry_id = id
        WHERE owner = ? ORDER BY COALESCE(position, id)
    """, (owner,))]


def _swap_neighbors(owner, pair):
    if (not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]
            or any(type(i) is not int or not 1 <= i < 2**63 for i in pair)):
        raise CollectionError("invalid_item")
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("""
            SELECT id, mode, COALESCE(position, id) AS slot FROM catalog_install_later
            LEFT JOIN catalog_install_order ON entry_id = id
            WHERE owner = ? ORDER BY mode, slot
        """, (owner,)).fetchall()
        for first, second in zip(rows, rows[1:]):
            if first["mode"] == second["mode"] and [first["id"], second["id"]] == pair:
                conn.executemany("INSERT OR REPLACE INTO catalog_install_order VALUES (?, ?)",
                                 [(pair[0], second["slot"]), (pair[1], first["slot"])])
                return _queue_rows(conn, owner)
        raise CollectionError("queue_changed", 409)


def install_queue(owner):
    with _connection() as conn:
        return _queue_rows(conn, owner)


def _queue_plan(keys):
    import catalog_tab

    plan = catalog_tab.oci_install_plan(keys)["items"]
    if [item["key"] for item in plan] != keys:
        raise ValueError("Unexpected OCI installation plan")
    return plan


def _remove_installed(conn, owner, rows, plan):
    # A removal and re-add during the lookup has a new ID, even in the same mode.
    conn.executemany("""
        DELETE FROM catalog_install_later
        WHERE owner = ? AND id = ? AND item_key = ? AND mode = ?
    """, [(owner, row["id"], row["item_key"], row["mode"])
          for row, item in zip(rows, plan) if item["status"] == "installed"])


def review_completed(owner, entries):
    """Recheck only completed selections, even if the browser has gone away."""
    rows = [{"mode": mode, "item_key": "oci:" + app, "id": entry} for mode, app, entry in entries]
    try:
        plan = _queue_plan([row["item_key"] for row in rows])
    except Exception:
        return  # Keep the rows for the normal manual review.
    try:
        with _connection() as conn:
            _remove_installed(conn, owner, rows, plan)
    except sqlite3.Error:
        # History is already committed. A later check can retry the removal.
        pass


def update_install_queue(owner, payload):
    """Review only this account's OCI selections on the local node. Never run
    a command or store wizard answers here. The terminal starts separately."""
    import catalog_tab

    if set(payload) == {"swap"}:
        return _swap_neighbors(owner, payload["swap"])

    if set(payload) == {"remove"}:
        entry_id = payload["remove"]
        if type(entry_id) is not int or not 1 <= entry_id < 2**63:
            raise CollectionError("invalid_item")
        with _connection() as conn:
            conn.execute("DELETE FROM catalog_install_later WHERE owner = ? AND id = ?", (owner, entry_id))
            return _queue_rows(conn, owner)

    before = install_queue(owner)
    keys = [row["item_key"] for row in before]
    additions = []
    mode = payload.get("mode", "custom")
    if mode not in ("custom", "unattended"):
        raise CollectionError("invalid_item")
    if set(payload) in ({"add_many"}, {"add_many", "mode"}):
        selection = payload["add_many"]
        if not isinstance(selection, list) or not 1 <= len(selection) <= 50:
            raise CollectionError("invalid_item")
        selection = [_check_item_key(key) for key in selection]
        if len(set(selection)) != len(selection) or not catalog_tab.valid_oci_selection(selection):
            raise CollectionError("invalid_item")
        # A concurrent addition in a different mode is not the selected plan.
        if any(row["item_key"] in selection and row["mode"] != mode for row in before):
            raise CollectionError("queue_changed", 409)
        additions = [key for key in selection if key not in keys]
        keys.extend(additions)
    elif set(payload) in ({"add"}, {"add", "mode"}):
        key = _check_item_key(payload["add"])
        if not catalog_tab.valid_oci_selection([key]):
            raise CollectionError("invalid_item")
        # A retry without a mode accepts the existing choice. An explicit
        # choice from a stale sheet must agree with it, just as for add_many.
        if "mode" in payload and any(row["item_key"] == key and row["mode"] != mode for row in before):
            raise CollectionError("queue_changed", 409)
        if key not in keys:
            additions.append(key)
            keys.append(key)
    elif set(payload) != {"check"} or payload["check"] is not True:
        raise CollectionError("invalid_body")

    if not keys:
        return []
    if not catalog_tab.valid_oci_selection(keys):
        raise CollectionError("too_many_items")
    # Keep the database writable throughout the potentially slow host lookup.
    try:
        plan = _queue_plan(keys)
        states = {}
        for index, item in enumerate(plan):
            # An older engine can still report installed apps, but cannot
            # promise the queued wizard mode will work.
            state = item["status"]
            modes = item.get("queue_modes")
            requested = before[index]["mode"] if index < len(before) else mode
            if state == "needs_input" and (not isinstance(modes, list) or requested not in modes):
                state = "unavailable"
            states[item["key"]] = state
    except Exception:
        raise CollectionError("inventory_unavailable", 503) from None
    # Another tab may already have queued a selected app in the same mode.
    # Its recipe must still support the batch before we add any other app.
    required = selection if "add_many" in payload else additions
    if any(states[key] != "needs_input" for key in required):
        raise CollectionError("not_installable", 409)

    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = _queue_rows(conn, owner)
        if current != before:
            # The batch may have just removed entries that this same check
            # confirms installed. Reject any other concurrent change.
            if "check" not in payload or current != [
                row for row in before if row in current or states[row["item_key"]] != "installed"
            ]:
                raise CollectionError("queue_changed", 409)
        # A terminal closing never proves success. Keep incomplete, missing,
        # failed or ambiguous items until the engine confirms installation.
        _remove_installed(conn, owner, before, plan)
        for key in additions:
            conn.execute("INSERT INTO catalog_install_later(owner, item_key, mode) VALUES (?, ?, ?)",
                         (owner, key, mode))
        return [dict(row, status=states[row["item_key"]]) for row in _queue_rows(conn, owner)]
