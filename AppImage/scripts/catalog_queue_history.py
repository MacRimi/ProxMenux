"""Private, bounded Install later event log. Never read or save PTY output."""
from contextlib import contextmanager
import queue
import secrets
import socket
import sqlite3
import threading
import time

from catalog_collections import CollectionError, _connection, _now, review_completed

# Like terminal tickets, each live session belongs to one Monitor process.
_INSTANCE = secrets.token_hex(16)


@contextmanager
def _history(*, write=False):
    with _connection() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS catalog_queue_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner TEXT NOT NULL, instance TEXT NOT NULL,
                app TEXT NOT NULL, mode TEXT NOT NULL,
                started TEXT NOT NULL, finished TEXT, seconds INTEGER,
                result TEXT NOT NULL, paused INTEGER NOT NULL DEFAULT 0
            )
        """)
        db.execute("""CREATE INDEX IF NOT EXISTS catalog_queue_by_owner
                      ON catalog_queue_history(owner, id)""")
        # Keep older history readable without rebuilding it. Removing an
        # attempt also prunes its optional installer status (foreign_keys=ON).
        db.execute("""CREATE TABLE IF NOT EXISTS catalog_queue_exits (
            attempt INTEGER PRIMARY KEY REFERENCES catalog_queue_history(id) ON DELETE CASCADE,
            installer_exit INTEGER NOT NULL CHECK(installer_exit BETWEEN 0 AND 255))""")
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db


def _rows(db, owner):
    rows = [dict(row) for row in db.execute("""
        SELECT id, app, mode, started, finished, seconds, result, paused, instance, installer_exit
        FROM catalog_queue_history LEFT JOIN catalog_queue_exits ON attempt=id
        WHERE owner = ? ORDER BY id DESC LIMIT 50
    """, (owner,))]
    for row in rows:
        if row.pop("instance") != _INSTANCE and row["result"] == "running":
            row.update(result="interrupted", paused=1)
    return rows


def history(owner, action=None):
    """Pause only the observed running step. Resume only unlocks manual review."""
    with _history(write=action is not None) as db:
        rows = _rows(db, owner)
        if action is None:
            return rows
        if set(action) != {"id", "paused"} or type(action["id"]) is not int or type(action["paused"]) is not bool:
            raise CollectionError("invalid_body")
        if not rows or rows[0]["id"] != action["id"]:
            raise CollectionError("queue_changed", 409)
        row = rows[0]
        if bool(row["paused"]) == action["paused"]:
            return rows
        if (row["result"] == "running") != action["paused"]:
            raise CollectionError("queue_changed", 409)
        db.execute("UPDATE catalog_queue_history SET result=?, paused=? WHERE owner=? AND id=?",
                   (row["result"], action["paused"], owner, row["id"]))
        return _rows(db, owner)


def _selection(db, owner, pairs):
    from catalog_collections import _queue_rows
    selected = {(mode, "oci:" + app) for mode, app in pairs}
    rows = [(row["mode"], row["item_key"][4:], row["id"]) for row in _queue_rows(db, owner)
            if (row["mode"], row["item_key"]) in selected]
    # The installer reviews the custom group first, preserving order within each mode.
    rows.sort(key=lambda row: row[0] != "custom")
    return rows


def queue_snapshot(owner, batch):
    """Bind the selected apps to this account's queue before opening the PTY."""
    pairs = [tuple(pair.split(":")) for pair in batch.split(",")]
    pairs.sort(key=lambda pair: pair[0] != "custom")
    with _connection() as db:
        entries = _selection(db, owner, pairs)
    if [(mode, app) for mode, app, _ in entries] != pairs:
        raise CollectionError("queue_changed", 409)
    return entries


def _begin(owner, remaining):
    mode, app, _ = remaining[0]
    with _history(write=True) as db:
        # Another session may edit the queue during review or an installation.
        # Check only pending selections. Completed rows can already be pruned.
        if _selection(db, owner, [(m, a) for m, a, _ in remaining]) != remaining:
            raise CollectionError("queue_changed", 409)
        rows = _rows(db, owner)
        if rows and (rows[0]["paused"] or rows[0]["result"] == "running"):
            return None
        new = db.execute("""
            INSERT INTO catalog_queue_history(owner, instance, app, mode, started, result)
            VALUES (?, ?, ?, ?, ?, 'running')
        """, (owner, _INSTANCE, app, mode, _now()))
        if len(rows) == 50:
            db.execute("DELETE FROM catalog_queue_history WHERE owner=? AND id<=?", (owner, rows[-1]["id"]))
        return new.lastrowid


def _finish(owner, step, result, started, installer_exit=None):
    with _history(write=True) as db:
        paused = db.execute("SELECT paused FROM catalog_queue_history WHERE owner=? AND id=?",
                            (owner, step)).fetchone()[0]
        changed = db.execute("""
            UPDATE catalog_queue_history SET result=?, finished=?, seconds=?,
                paused=CASE WHEN ? THEN 1 ELSE paused END
            WHERE owner=? AND id=? AND instance=? AND result='running'
        """, (result, _now(), int(time.monotonic() - started), result == "interrupted", owner, step, _INSTANCE))
        if changed.rowcount and installer_exit is not None:
            try:
                db.execute("INSERT INTO catalog_queue_exits VALUES (?, ?)", (step, installer_exit))
            except sqlite3.Error:
                # A rejected optional value must not roll back an outcome.
                # If SQLite lost the transaction itself, stop the batch.
                if not db.in_transaction:
                    raise
        return paused


def _notify(event, app):
    try:
        from notification_manager import notification_manager
        notification_manager.emit_event(
            event_type="oci_queue_" + event, severity="WARNING" if event == "failed" else "INFO",
            data={"app_name": app}, source="menux", entity="oci", entity_id=app)
    except Exception:
        # A delivery failure must never change an installation result.
        pass


def _watch_batch(channel, owner, entries, detached, prompts):
    # Delivery may wait on an external service. Keep the order of at most
    # 51 events without delaying the engine's next checkpoint.
    events = queue.SimpleQueue()

    def deliver():
        while (event := events.get()) is not None:
            _notify(*event)

    threading.Thread(target=deliver, daemon=True).start()
    completed = []
    try:
        _watch(channel, owner, entries, detached, lambda event, app: events.put((event, app)), prompts, completed)
    finally:
        events.put(None)
        # The checkpoint socket is closed. Never wait for inventory between
        # applications, or rely on the browser receiving the terminal exit.
        if completed:
            review_completed(owner, completed)


def _confirmed(channel, entries, prompts):
    # One wait/done pair per custom app, then one for the joint review.
    # An older engine starts directly with B. Neither waiting nor an
    # interrupted wizard counts as an attempt or grants permission to run.
    first = channel.recv(1)
    if first != b"W" or prompts is None:
        return first == b"B"
    count = sum(mode == "custom" for mode, _, _ in entries) + 1
    for position in range(1, count + 1):
        if position > 1 and channel.recv(1) != b"W":
            return False
        prompts.put(position)
        try:
            if channel.recv(1) != b"D":
                return False
        finally:
            prompts.put(0)
    return channel.recv(1) == b"B"


def _watch(channel, owner, entries, detached=None, notify=_notify, prompts=None, completed=None):
    # The batch is already known. Accept only fixed markers and optional exit bytes,
    # never terminal escape sequences, filenames, arguments or exception text.
    with channel:
        if not _confirmed(channel, entries, prompts):
            return
        for index, (_, app, _) in enumerate(entries):
            if index and channel.recv(1) != b"B":
                return
            if detached and detached.is_set():
                channel.sendall(b"N")
                return
            try:
                step = _begin(owner, entries[index:])
            except CollectionError:
                channel.sendall(b"R")
                return
            if step is None:
                channel.sendall(b"N")
                return
            started = time.monotonic()
            result = "interrupted"
            installer_exit = None
            try:
                if detached and detached.is_set():
                    channel.sendall(b"N")
                    return
                channel.sendall(b"Y")
                if index == 0:
                    notify("started", app)
                outcome = channel.recv(1)
                # Lowercase carries one more byte. An incomplete frame must
                # never approve another app or turn into an exit code of zero.
                if outcome in (b"s", b"f", b"c"):
                    code = channel.recv(1)
                    if not code:
                        return
                    installer_exit = code[0]
                    outcome = outcome.upper()
                result = {b"S": "completed", b"F": "failed", b"C": "cancelled"}.get(outcome, "interrupted")
            finally:
                paused = _finish(owner, step, result, started, installer_exit)
            if completed is not None and result == "completed":
                completed.append(entries[index])
            if result in ("completed", "failed"):
                notify(result, app)
            if paused or result != "completed":
                return


@contextmanager
def checkpoints(owner, entries, env, detached=None, prompts=None):
    """Run only around Popen. The engine keeps its FD until the batch ends."""
    if owner is None:
        yield ()
        return
    monitor, worker = socket.socketpair()
    with worker:
        env["PROXMENUX_QUEUE_FD"] = str(worker.fileno())
        env["PROXMENUX_QUEUE_EXIT_CODES"] = "1"
        if prompts is not None:
            env["PROXMENUX_QUEUE_PROMPTS"] = "1"
        threading.Thread(target=_watch_batch, args=(monitor, owner, entries, detached, prompts), daemon=True).start()
        yield (worker.fileno(),)


def startup(owner, change=None):
    """Two explicit account preferences, independent of wizard and history."""
    from catalog_collections import LOCAL_OWNER
    if not owner or owner == LOCAL_OWNER:
        raise CollectionError("identity_required", 403)
    fields = ("onboot", "watchdog")
    if change is not None:
        if set(change) != {"previous", "startup"} or any(
                not isinstance(pair, dict) or set(pair) != set(fields)
                or any(flag is not None and type(flag) is not bool for flag in pair.values())
                for pair in change.values()):
            raise CollectionError("invalid_body")
    with _connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS catalog_queue_startup (
            owner TEXT PRIMARY KEY, onboot INTEGER CHECK(onboot IN (0, 1)),
            watchdog INTEGER CHECK(watchdog IN (0, 1)))""")
        if change is not None:
            db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT onboot, watchdog FROM catalog_queue_startup WHERE owner=?", (owner,)).fetchone()
        current = {key: bool(row[key]) if row and row[key] is not None else None for key in fields}
        if change is None or change["startup"] == current:
            return current
        if change["previous"] != current:
            raise CollectionError("queue_changed", 409)
        saved = change["startup"]
        if all(value is None for value in saved.values()):
            db.execute("DELETE FROM catalog_queue_startup WHERE owner=?", (owner,))
        else:
            db.execute("INSERT OR REPLACE INTO catalog_queue_startup (owner, onboot, watchdog) VALUES (?, ?, ?)",
                       (owner, saved["onboot"], saved["watchdog"]))
        return saved


def _profiles(db):
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_queue_profiles (
        owner TEXT NOT NULL, item_key TEXT NOT NULL,
        onboot INTEGER CHECK(onboot IN (0, 1)), watchdog INTEGER CHECK(watchdog IN (0, 1)),
        cores INTEGER CHECK(cores BETWEEN 1 AND 8192),
        memory_mb INTEGER CHECK(memory_mb BETWEEN 256 AND 1048576),
        PRIMARY KEY(owner, item_key))""")


def app_profile(owner, entry, change=None):
    """Persist only explicit resource and startup choices, never wizard answers."""
    from catalog_collections import LOCAL_OWNER
    if not owner or owner == LOCAL_OWNER:
        raise CollectionError("identity_required", 403)
    if not entry.isascii() or not entry.isdecimal() or len(entry) > 19 or not 1 <= int(entry) < 2**63:
        raise CollectionError("invalid_item")
    fields = ("onboot", "watchdog", "cores", "memory_mb")
    if change is not None:
        if set(change) != {"previous", "startup"}:
            raise CollectionError("invalid_body")
        for options in change.values():
            if not isinstance(options, dict) or set(options) != set(fields):
                raise CollectionError("invalid_body")
            for key, value in options.items():
                if value is None:
                    continue
                if key in ("onboot", "watchdog"):
                    if type(value) is not bool:
                        raise CollectionError("invalid_body")
                else:
                    low, high = (1, 8192) if key == "cores" else (256, 1048576)
                    if type(value) is not int or not low <= value <= high:
                        raise CollectionError("invalid_body")
    with _connection() as db:
        _profiles(db)
        db.execute("BEGIN IMMEDIATE" if change is not None else "BEGIN")
        queued = db.execute("SELECT item_key FROM catalog_install_later "
                            "WHERE owner=? AND id=? AND mode='unattended'", (owner, int(entry))).fetchone()
        if not queued:
            raise CollectionError("queue_changed", 409)
        # Queue IDs never repeat. Re-adding the same app gets its saved profile
        # but cannot revive an old editor for a previous entry.
        scope = owner, queued["item_key"]
        row = db.execute("SELECT * FROM catalog_queue_profiles WHERE owner=? AND item_key=?", scope).fetchone()
        current = {key: row[key] if row else None for key in fields}
        for key in ("onboot", "watchdog"):
            if current[key] is not None:
                current[key] = bool(current[key])
        if change is None or change["startup"] == current:
            return current
        if change["previous"] != current:
            raise CollectionError("queue_changed", 409)
        saved = change["startup"]
        if all(value is None for value in saved.values()):
            db.execute("DELETE FROM catalog_queue_profiles WHERE owner=? AND item_key=?", scope)
        else:
            db.execute("INSERT OR REPLACE INTO catalog_queue_profiles "
                       "(owner, item_key, onboot, watchdog, cores, memory_mb) VALUES (?, ?, ?, ?, ?, ?)",
                       (*scope, *(saved[key] for key in fields)))
        return saved


def startup_batch(owner, batch):
    """Only Monitor adds the prefix, after validating the browser's plain batch."""
    from catalog_collections import LOCAL_OWNER
    if owner == LOCAL_OWNER or not any(pair.startswith("unattended:") for pair in batch.split(",")):
        return batch
    saved = startup(owner)
    flags = "".join({None: "-", False: "0", True: "1"}[saved[key]] for key in ("onboot", "watchdog"))
    pairs = batch.split(",")
    with _connection() as db:
        _profiles(db)
        for i, pair in enumerate(pairs):
            mode, slug = pair.split(":")
            if mode != "unattended":
                continue
            row = db.execute("SELECT * FROM catalog_queue_profiles WHERE owner=? AND item_key=?",
                             (owner, "oci:" + slug)).fetchone()
            if row:
                # A suffix belongs to its slug even after the custom section
                # is sorted first. Older engines reject it before installation.
                suffix = ":".join(str(row[k]) if row[k] is not None else "-"
                                  for k in ("onboot", "watchdog", "cores", "memory_mb"))
                pairs[i] += ":" + suffix
    batch = ",".join(pairs)
    return batch if flags == "--" else f"startup:{flags},{batch}"
