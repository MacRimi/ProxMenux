"""Saved applications and custom collections of the Catalog tab, per account.

Every user has a default collection, Saved, created the first time the
Catalog asks for the collections; the rest are their own. An application
keeps the key the catalog already gives it, ``kind:id`` (``oci:<id>``,
``cs:<slug>`` or ``pmx:<key>``), so an entry survives catalog refreshes and
a rename in the catalog only changes what the card shows.

The rows live beside the rest of the Monitor's user state, in
``health_monitor.db`` (see ``health_persistence``): the tables are created
there at startup and here on the first connection to each database path, so
either module can be used first. The WAL journal mode, schema and completed
owner migrations are initialized once per path; the connection-level pragmas
are still applied to every connection.

El propietario es un identificador estable derivado en el servidor de la
cuenta verificada (véase ``auth_manager.account_owner_key``): una cuenta local
usa ``collection_owner`` (con ``uid`` solo como fallback de registros antiguos),
OIDC usa la pareja ``(emisor, sujeto)`` y Proxmox su user id con el realm. La
petición nunca suministra el propietario. El uid local puede reutilizarse para
conservar tokens API tras un reset, pero no determina por sí solo las colecciones:
el alta posterior recibe un ``collection_owner`` nuevo salvo que un
``previous_admin`` completo acredite continuidad con el mismo username. Las
claves OIDC antiguas, que solo conocían el sujeto, se conservan en cuarentena
porque no identifican al emisor. Un Monitor abierto o de solo lectura comparte
un propietario local. Las rutas de escritura exigen ``self``
(véase ``permissions.py``): una cuenta autenticada, incluido un Observer, cambia
sus propias colecciones; un token ``read_only`` solo las lee.
An entry whose application leaves the catalog is kept, not deleted: the
collection still holds it, and the view shows the applications the catalog
still offers. Those old entries count towards the collection limit and can be
removed, but they are never dropped to make room for new ones.

The number of collections of an owner and the number of entries of a
collection are limited so an authenticated account cannot grow the database
and the API responses without bound. The limits are enforced here, not only
in the interface, and do not truncate collections that already hold more
entries from older versions.

Las versiones antiguas identificaban las colecciones por nombre de usuario.
``migrate_owners`` las traslada a claves estables solo cuando una configuración
válida aporta continuidad y ningún intento anterior quedó bloqueado. Si falta
esa evidencia, las filas se conservan bajo una clave huérfana o en cuarentena,
sin hacerlas accesibles a una cuenta posterior con el mismo nombre. La antigua
clave ``local`` es ambigua: podría ser el propietario compartido de un Monitor
sin cuentas o una cuenta local llamada ``local``; también se pone en cuarentena.

Los nombres visibles se comparan con NFKC, ``casefold`` y una normalización
NFKC final. ``migrate_collection_names`` se ejecuta antes que ``migrate_owners``:
así las claves ya existen al mover filas y el índice único no las rechaza. La
migración de nombres conserva cada colección y sus entradas; solo añade un
sufijo determinista a los duplicados. La fusión histórica al trasladar un owner
legado se mantiene, pero usa esta misma comparación. No cambia ningún destino,
cuarentena ni marcador de la migración de owners.
"""

import hashlib
import json
import os
import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone


def _plain_name_key(name):
    """Clave Unicode canónica: compatibilidad, case folding y normalización final."""
    return unicodedata.normalize(
        "NFKC", unicodedata.normalize("NFKC", name).casefold())


DB_PATH = "/usr/local/share/proxmenux/health_monitor.db"

# The default collection and the owner shared when the Monitor has no
# account (open mode): the collections still persist, for whoever opens it.
DEFAULT_NAME = "Saved"
# La interfaz traduce la predeterminada; estos alias no pueden pertenecer a
# otra colección, aunque el idioma activo ahora sea distinto.
DEFAULT_NAME_ALIASES = frozenset({
    "Saved", "Gespeichert", "Guardadas", "Enregistrées", "Salvate",
    "Сохранённые", "Uložené", "Sparade",
})
DEFAULT_NAME_KEY = _plain_name_key(DEFAULT_NAME)
DEFAULT_ALIAS_KEYS = frozenset(_plain_name_key(name) for name in DEFAULT_NAME_ALIASES)
NAME_MIGRATION_NAME = "unicode-collection-names-v1"
LOCAL_OWNER = "local"
# Stable owner namespaces (kept in sync with auth_manager) and the bucket for
# legacy rows whose account no longer exists.
LOCAL_ACCOUNT_PREFIX = "local:"
OIDC_ACCOUNT_PREFIX = "oidc:"
PROXMOX_ACCOUNT_PREFIX = "proxmox:"
EXTERNAL_ACCOUNT_PREFIX = "account:"
ORPHAN_OWNER_PREFIX = "orphan:"
# The old ``local`` key could be shared or belong to an account.
# Its rows are kept without making them accessible or assigning them to an
# identity.
AMBIGUOUS_LOCAL_OWNER = ORPHAN_OWNER_PREFIX + "legacy-local"
# Las claves OIDC v1 solo contenían sub. Cada una se conserva bajo un destino
# propio; nunca se asigna al emisor actual por una coincidencia de sujeto.
AMBIGUOUS_OIDC_OWNER_PREFIX = ORPHAN_OWNER_PREFIX + "legacy-oidc-"
OWNER_MIGRATION_NAME = "stable-owner-keys-v1"
OIDC_OWNER_MIGRATION_NAME = "oidc-owner-keys-v2"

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
_PROXMOX_LEGACY_OWNER = re.compile(r"^[^\s:@/]{1,64}@[A-Za-z][A-Za-z0-9._-]{0,31}$")
# Debe coincidir con auth_manager.oidc_owner_key. Una coincidencia parcial no
# convierte una clave antigua en v2: el formato completo es obligatorio.
_VERSIONED_OIDC_OWNER = re.compile(r"^oidc:v2:[0-9a-f]{64}:[0-9a-f]{64}$")
_STABLE_PREFIXES = (LOCAL_ACCOUNT_PREFIX, OIDC_ACCOUNT_PREFIX, PROXMOX_ACCOUNT_PREFIX,
                    EXTERNAL_ACCOUNT_PREFIX, ORPHAN_OWNER_PREFIX)

_lock = threading.RLock()
# Databases whose WAL mode, schema and completed owner migration are already
# initialized in this process, keyed by the resolved path. A database whose
# migration is blocked is left out so later connections retry it.
_initialized_paths = set()


class CollectionError(Exception):
    """A refusal of the collection routes, with the code the interface
    translates and the HTTP status that goes with it."""

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def create_tables(cursor):
    """The tables of the collections, on an open cursor. Both this module and
    health_persistence start them, so keep the two statements in sync.

    La clave canónica se migra aquí, antes de la migración de owners.
    """
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS catalog_collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            name TEXT NOT NULL,
            name_key TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0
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
        CREATE TABLE IF NOT EXISTS catalog_collection_migrations (
            name TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    ''')
    migrate_collection_names(cursor)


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
                # WAL is persistent in the database file; schema creation and
                # the migration marker check only need to run once per path.
                conn.execute('PRAGMA journal_mode=WAL')
                create_tables(conn)
                migration_complete = migrate_owners(conn)
                # Commit the initialization separately so a failed operation
                # cannot roll back the schema or a completed migration.
                conn.commit()
                if migration_complete:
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
    """Resuelve el owner de ``g.identity`` o de una cadena del servidor.

    Una identidad OIDC sin emisor verificado se rechaza: usar el propietario
    compartido local sería una fuga entre cuentas, no una alternativa segura.
    """
    if isinstance(identity, dict):
        username = identity.get("username")
        if not username:
            return LOCAL_OWNER
        owner = identity.get("owner")
        if isinstance(owner, str) and owner:
            return owner
    elif not identity:
        return LOCAL_OWNER
    elif isinstance(identity, str):
        username = identity
    else:
        return LOCAL_OWNER
    import auth_manager
    owner = auth_manager.account_owner_key(username)
    if owner is not None:
        return owner
    if isinstance(username, str) and username.startswith(auth_manager.OIDC_PREFIX):
        raise ValueError("La clave OIDC requiere un emisor verificado")
    return LOCAL_OWNER


def _is_legacy_owner(owner):
    return owner == LOCAL_OWNER or not owner.startswith(_STABLE_PREFIXES)


def _valid_migration_config(config):
    """Validate the configuration read directly from auth.json.

    The empty fallback dictionary from ``load_auth_config`` is never passed
    here: the migration reads, parses and validates a single snapshot of the
    file. A valid JSON document with the wrong structure must not make existing
    rows look like they belong to deleted accounts.
    """
    if not isinstance(config, dict) or config.get("_invalid_auth_config") is True:
        return False
    if "enabled" in config and not isinstance(config["enabled"], bool):
        return False
    for key in ("username", "password_hash"):
        value = config.get(key)
        if value is not None and (not isinstance(value, str) or not value):
            return False
    users = config.get("users", [])
    if not isinstance(users, list):
        return False
    usernames, uids, collection_owners = set(), set(), set()
    for user in users:
        if (not isinstance(user, dict)
                or not isinstance(user.get("username"), str)
                or not user["username"]
                or not isinstance(user.get("uid"), str)
                or not user["uid"]):
            return False
        username = user["username"].lower()
        uid = user["uid"]
        # La ausencia del campo es la forma legada y conserva local:<uid>.
        collection_owner = user.get("collection_owner", uid)
        if not isinstance(collection_owner, str) or not collection_owner:
            return False
        if (username in usernames or uid in uids
                or collection_owner in collection_owners):
            return False
        usernames.add(username)
        uids.add(uid)
        collection_owners.add(collection_owner)
    return True


def _migration_config_needs_normalization(config):
    """Detect configurations whose account list is only conclusive after the
    normalisation auth_manager performs when loading and saving them.

    For example, an old auth.json with the account only in the top-level fields
    does not have a stable uid yet, and one with the password disabled keeps
    users that auth_manager would remove. Until the file is normalised, the
    accounts are not certain and the migration must not run blindly.
    """
    users = config.get("users") or []
    if not config.get("enabled"):
        return bool(users)
    top_username, top_hash = config.get("username"), config.get("password_hash")
    if top_username and top_hash:
        return not any(user.get("username") == top_username for user in users)
    return False


_MIGRATION_CONFIG_MISSING = "missing"
_MIGRATION_CONFIG_INVALID = "invalid"
_MIGRATION_CONFIG_VALID = "valid"


def _read_migration_config(auth_manager):
    """Read auth.json once and distinguish a missing file, an unreadable file or
    invalid JSON, and a valid configuration.

    Returns ``(status, config)``; only the valid status carries a dictionary.
    It does not call ``load_auth_config`` to avoid a second read and to avoid
    accepting its empty fallback configuration as if there were no accounts.
    """
    path = auth_manager.AUTH_CONFIG_FILE
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _MIGRATION_CONFIG_MISSING, None
    except (OSError, UnicodeError):
        return _MIGRATION_CONFIG_INVALID, None
    try:
        config = json.loads(raw)
    except (ValueError, TypeError):
        return _MIGRATION_CONFIG_INVALID, None
    if not _valid_migration_config(config) or _migration_config_needs_normalization(config):
        return _MIGRATION_CONFIG_INVALID, None
    return _MIGRATION_CONFIG_VALID, config


def _load_migration_config(auth_manager):
    """Carga una configuración válida; ``None`` exige cuarentena, no una recarga."""
    status, config = _read_migration_config(auth_manager)
    return config if status == _MIGRATION_CONFIG_VALID else None


def _legacy_owner_target(owner, config, auth_manager):
    """Devuelve la clave estable de un owner legado, o ``None`` si ya lo es.

    Los nombres locales solo se asignan al owner de colecciones actual con una
    configuración válida. Sin ella no se recurre a ``find_user`` ni se infiere
    continuidad por el nombre: la fila queda huérfana. Los IDs de Proxmox tienen
    un destino determinista y la clave ambigua ``local`` siempre queda en cuarentena.
    """
    if owner == LOCAL_OWNER:
        return AMBIGUOUS_LOCAL_OWNER
    if not _is_legacy_owner(owner):
        return None
    if _PROXMOX_LEGACY_OWNER.match(owner):
        return PROXMOX_ACCOUNT_PREFIX + owner
    if config is not None:
        user = auth_manager.find_user(owner, config)
        if user is not None:
            # La migración y las peticiones deben resolver exactamente el mismo
            # owner; usar uid aquí separaría las filas de collection_owner.
            target = auth_manager.account_owner_key(owner, config, user=user)
            if target is not None:
                return target
    return ORPHAN_OWNER_PREFIX + hashlib.sha256(owner.encode("utf-8")).hexdigest()


def _merge_owner_rows(conn, old_owner, new_owner):
    """Traslada las colecciones y fusiona las que tienen la misma clave canónica.

    Solo cambia la equivalencia de nombres: la asignación y cuarentena de
    owners sigue decidiéndola ``_legacy_owner_target``.
    """
    rows = conn.execute(
        "SELECT id, name, is_default FROM catalog_collections "
        "WHERE owner = ? ORDER BY id", (old_owner,)).fetchall()
    for old_id, name, is_default in rows:
        old_key = _collection_name_key(name, is_default)
        targets = conn.execute(
            "SELECT id, name, is_default FROM catalog_collections "
            "WHERE owner = ? ORDER BY is_default DESC, id", (new_owner,)).fetchall()
        existing = next((row for row in targets
                         if _collection_name_key(row[1], row[2]) == old_key), None)
        if existing:
            new_id = existing[0]
            conn.execute(
                "INSERT OR IGNORE INTO catalog_collection_items (collection_id, item_key, added_at) "
                "SELECT ?, item_key, added_at FROM catalog_collection_items WHERE collection_id = ?",
                (new_id, old_id))
            conn.execute(
                "UPDATE catalog_collections SET name_key = ?, is_default = ? WHERE id = ?",
                (old_key, 1 if is_default or existing[2] else 0, new_id))
            conn.execute(
                "DELETE FROM catalog_collection_items WHERE collection_id = ?", (old_id,))
            conn.execute("DELETE FROM catalog_collections WHERE id = ?", (old_id,))
        else:
            conn.execute(
                "UPDATE catalog_collections SET owner = ?, name_key = ? WHERE id = ?",
                (new_owner, old_key, old_id))


def _migrate_legacy_owners(conn):
    """Traslada owners legados sin convertir una coincidencia de nombre en prueba.

    Es idempotente y deja intactas las claves estables y las huérfanas. Un
    primer intento sin configuración válida pone en cuarentena los nombres
    pendientes y devuelve ``False``; el reintento solo finaliza el marcador.
    El estado bloqueado no guarda huellas del archivo ni permite reanudar
    asignaciones: cambiar auth.json no restaura la continuidad de las filas.
    Si el marcador procede de una versión anterior y aún quedan filas legadas,
    también se cuarentenan antes de dar la migración por completada.
    """
    with _lock:
        marker = conn.execute(
            "SELECT value FROM catalog_collection_migrations WHERE name = ?",
            (OWNER_MIGRATION_NAME,)).fetchone()
        if marker and marker[0] == "complete":
            return True
        # Se aceptan las huellas de versiones anteriores solo como estado
        # bloqueado; no se comparan ni provocan una nueva lectura del archivo.
        blocked_retry = bool(marker and (marker[0] == "blocked"
                                        or marker[0].startswith("blocked:")))
        import auth_manager
        owners = [row[0] for row in conn.execute(
            "SELECT DISTINCT owner FROM catalog_collections").fetchall()]
        legacy = [owner for owner in owners if _is_legacy_owner(owner)]
        # Proxmox no necesita auth.json. Una configuración posterior a un
        # bloqueo tampoco prueba continuidad: no se debe usar para asignar owners.
        needs_config = any(not _PROXMOX_LEGACY_OWNER.match(owner) for owner in legacy)
        config = (_load_migration_config(auth_manager)
                  if needs_config and not blocked_retry else None)
        if needs_config and config is None:
            for old_owner in legacy:
                target = _legacy_owner_target(old_owner, None, auth_manager)
                if target is not None:
                    _merge_owner_rows(conn, old_owner, target)
            value = "complete" if blocked_retry else "blocked"
            conn.execute(
                "INSERT INTO catalog_collection_migrations (name, value) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (OWNER_MIGRATION_NAME, value))
            return blocked_retry
        for old_owner in legacy:
            target = _legacy_owner_target(old_owner, config, auth_manager)
            if target is not None:
                _merge_owner_rows(conn, old_owner, target)
        conn.execute(
            "INSERT INTO catalog_collection_migrations (name, value) VALUES (?, 'complete') "
            "ON CONFLICT(name) DO UPDATE SET value = 'complete'",
            (OWNER_MIGRATION_NAME,))
        return True


def migrate_owners(conn):
    """Aplica la migración local existente y después aísla los owners OIDC v1.

    La segunda fase no lee auth.json ni oidc.json: la configuración actual no
    demuestra a qué emisor pertenecían las filas antiguas. Las claves v2 y las
    cuarentenas de ``3782f2d`` quedan intactas y cada fase tiene su marcador.
    """
    with _lock:
        if not _migrate_legacy_owners(conn):
            return False
        marker = conn.execute(
            "SELECT value FROM catalog_collection_migrations WHERE name = ?",
            (OIDC_OWNER_MIGRATION_NAME,)).fetchone()
        if marker and marker[0] == "complete":
            return True
        owners = [row[0] for row in conn.execute(
            "SELECT DISTINCT owner FROM catalog_collections").fetchall()]
        for old_owner in owners:
            if (old_owner.startswith(OIDC_ACCOUNT_PREFIX)
                    and not _VERSIONED_OIDC_OWNER.fullmatch(old_owner)):
                target = (AMBIGUOUS_OIDC_OWNER_PREFIX
                          + hashlib.sha256(old_owner.encode("utf-8")).hexdigest())
                _merge_owner_rows(conn, old_owner, target)
        conn.execute(
            "INSERT INTO catalog_collection_migrations (name, value) VALUES (?, 'complete') "
            "ON CONFLICT(name) DO UPDATE SET value = 'complete'",
            (OIDC_OWNER_MIGRATION_NAME,))
        return True


def _clean_name(name):
    if not isinstance(name, str):
        raise CollectionError("invalid_name")
    name = name.strip()
    if not name:
        raise CollectionError("empty_name")
    if len(name) > MAX_NAME:
        raise CollectionError("name_too_long")
    return name


def _collection_name_key(name, is_default=False):
    """Clave visible única; la predeterminada y sus traducciones son un alias."""
    key = _plain_name_key(name)
    if is_default or key in DEFAULT_ALIAS_KEYS:
        return DEFAULT_NAME_KEY
    return key


def _name_with_suffix(name, number):
    """Nombre de como máximo 64 caracteres, sin cortar el sufijo discriminador."""
    suffix = f" ({number})"
    base_length = MAX_NAME - len(suffix)
    if base_length < 1:
        raise RuntimeError("demasiados duplicados de colecciones para migrar")
    base = name[:base_length].rstrip() or "Colección"[:base_length].rstrip()
    return base + suffix


def migrate_collection_names(conn):
    """Versiona las claves Unicode y desambigua duplicados sin borrar filas.

    Sobrevive la fila de menor id; si el grupo contiene la predeterminada,
    sobrevive esta. Si solo hay alias personalizados de la predeterminada, todos
    se renombran para dejar libre ese nombre visible. Los demás duplicados reciben
    « (2)», « (3)», etc., omitiendo todas las claves ya reservadas. Un
    predeterminado duplicado pasa a ser una colección normal para mantener como
    máximo uno por owner. Los IDs, fechas y entradas no cambian. Todo el
    tratamiento es transaccional y reintentable.
    """
    with _lock:
        columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(catalog_collections)").fetchall()}
        if "name_key" not in columns:
            conn.execute("ALTER TABLE catalog_collections ADD COLUMN name_key TEXT")
        marker = conn.execute(
            "SELECT value FROM catalog_collection_migrations WHERE name = ?",
            (NAME_MIGRATION_NAME,)).fetchone()
        if marker and marker[0] == "complete":
            return

        conn.execute("SAVEPOINT collection_name_migration")
        try:
            # El índice ASCII anterior no puede coexistir con la nueva clave:
            # se restaura intacto si cualquier actualización de la migración falla.
            conn.execute("DROP INDEX IF EXISTS idx_catalog_collections_name")
            rows = [{"id": row[0], "owner": row[1], "name": row[2],
                     "is_default": row[3]}
                    for row in conn.execute(
                        "SELECT id, owner, name, is_default FROM catalog_collections "
                        "ORDER BY owner, id").fetchall()]
            groups = {}
            for row in rows:
                row["key"] = _collection_name_key(row["name"], row["is_default"])
                groups.setdefault((row["owner"], row["key"]), []).append(row)

            survivors = set()
            used = {}
            for (owner, key), group in groups.items():
                defaults = [row for row in group if row["is_default"]]
                survivor = None
                if key == DEFAULT_NAME_KEY:
                    if defaults:
                        survivor = defaults[0]
                else:
                    survivor = group[0]
                if survivor is not None:
                    survivors.add(survivor["id"])
                    used.setdefault(owner, set()).add(key)

            for row in rows:
                owner_used = used.setdefault(row["owner"], set())
                if row["id"] in survivors:
                    conn.execute(
                        "UPDATE catalog_collections SET name_key = ? WHERE id = ?",
                        (row["key"], row["id"]))
                    continue
                number = 2
                while True:
                    name = _name_with_suffix(row["name"], number)
                    key = _collection_name_key(name)
                    if key not in owner_used:
                        break
                    number += 1
                # Si había varios predeterminados, solo el superviviente conserva
                # ese comportamiento; los demás siguen existiendo como colecciones.
                conn.execute(
                    "UPDATE catalog_collections SET name = ?, name_key = ?, is_default = 0 "
                    "WHERE id = ?", (name, key, row["id"]))
                owner_used.add(key)

            conn.execute('''
                CREATE UNIQUE INDEX idx_catalog_collections_name
                ON catalog_collections(owner, name_key)
            ''')
            conn.execute(
                "INSERT INTO catalog_collection_migrations (name, value) VALUES (?, 'complete')",
                (NAME_MIGRATION_NAME,))
            conn.execute("RELEASE SAVEPOINT collection_name_migration")
        except BaseException:
            conn.execute("ROLLBACK TO SAVEPOINT collection_name_migration")
            conn.execute("RELEASE SAVEPOINT collection_name_migration")
            raise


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
