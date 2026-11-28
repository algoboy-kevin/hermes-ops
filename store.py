"""SQLite store for the `ops` plugin: one file, one user, one schema version.

Every raw string is validated by `model` BEFORE a write starts, and each write runs
in one transaction, so a refusal (or any exception) leaves the card, its mounts, its
incarnations and the change log exactly as they were. The schema carries no CHECK
constraints on enumerations: the model owns those values.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

try:
    from . import model
except ImportError:
    import model  # type: ignore[no-redef]


def hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".hermes"


def db_path() -> Path:
    return hermes_home() / "ops" / "ops.db"


class StoreError(Exception):
    """A db this build refuses to touch, or a store-level failure."""


class StoreTooNew(StoreError):
    """The db was written by a newer build: nothing is touched."""


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


CARD_SCHEMA = (
    "CREATE TABLE card (name TEXT PRIMARY KEY, type TEXT NOT NULL, account TEXT NOT NULL,"
    " region TEXT NOT NULL, purpose TEXT, notes TEXT, keep TEXT NOT NULL DEFAULT 'keep',"
    " key_pointer TEXT, login_user TEXT, ssh_port INTEGER NOT NULL DEFAULT 22, route TEXT,"
    " running_rate REAL, stopped_rate REAL, rate_source TEXT, state TEXT NOT NULL"
    " DEFAULT 'drafted', address TEXT, size_slug TEXT, cpu_count INTEGER, ram_mb INTEGER,"
    " storage_gb INTEGER, disk_used_gb INTEGER, launched_at TEXT, last_observed_at TEXT,"
    " last_observed_how TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE incarnation (card TEXT NOT NULL REFERENCES card(name), n INTEGER NOT NULL,"
    " provider_id TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT, last_address TEXT,"
    " PRIMARY KEY (card, n))",
    "CREATE TABLE mount (card TEXT NOT NULL REFERENCES card(name), product TEXT NOT NULL,"
    " build_tag TEXT NOT NULL, source TEXT NOT NULL, seen_at TEXT NOT NULL,"
    " PRIMARY KEY (card, product, source))",
    "CREATE TABLE change_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,"
    " card TEXT NOT NULL, field TEXT NOT NULL, old TEXT, new TEXT, kind TEXT NOT NULL,"
    " actor TEXT NOT NULL, note TEXT)",
    "CREATE INDEX change_log_card ON change_log (card, id)",
)


def _migration_1(con: sqlite3.Connection) -> None:
    for statement in CARD_SCHEMA:
        con.execute(statement)


MIGRATIONS: List[Tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "baseline: card, incarnation, mount, change_log, index", _migration_1),
]

LATEST_VERSION = max(version for version, _description, _apply in MIGRATIONS)


def connect(path=None, *, migrations=None) -> sqlite3.Connection:
    """Open (and if needed migrate) the store; never touch a db from a newer build."""
    migration_list = list(MIGRATIONS if migrations is None else migrations)
    latest = max(version for version, _description, _apply in migration_list)
    target = Path(path) if path is not None else db_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    # Version BEFORE any pragma that rewrites the header: journal_mode = WAL would.
    raw = sqlite3.connect(str(target))
    try:
        version = raw.execute("PRAGMA user_version").fetchone()[0]
        tables = [] if version else [
            row[0] for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%'"
            )
        ]
    finally:
        raw.close()

    if version > latest:
        raise StoreTooNew(
            "ops db is schema v%d, this build understands up to v%d;"
            " upgrade the plugin (db untouched)" % (version, latest)
        )
    if version == 0 and tables:
        raise StoreError(
            "ops db has tables but no schema version; refusing to touch it"
            " (db untouched): %s" % ", ".join(sorted(tables))
        )

    con = sqlite3.connect(str(target), isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        if version == 0:
            _apply_migrations(con, target, version, migration_list, backup=False)
        elif version < latest:
            _apply_migrations(con, target, version, migration_list, backup=True)
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA foreign_keys = ON")
    except BaseException:
        con.close()
        raise
    return con


def _backup_db(db_file: Path, version: int) -> Path:
    """Copy the db next to itself as ``<name>.bak-v<version>`` (never overwriting)."""
    dest = db_file.with_name("%s.bak-v%d" % (db_file.name, version))
    suffix = 2
    while dest.exists():
        dest = db_file.with_name("%s.bak-v%d-%d" % (db_file.name, version, suffix))
        suffix += 1
    shutil.copy2(db_file, dest)
    return dest


def _apply_migrations(con: sqlite3.Connection, db_file: Path, from_version: int,
                      migration_list, *, backup: bool) -> None:
    """Apply each missing migration in its own transaction, with the version bump inside."""
    pending = sorted(
        (entry for entry in migration_list if entry[0] > from_version), key=lambda entry: entry[0]
    )
    if not pending:
        return
    if backup:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        _backup_db(db_file, from_version)
    for target_version, _description, apply_migration in pending:
        con.execute("BEGIN")
        try:
            apply_migration(con)
            con.execute("PRAGMA user_version = %d" % int(target_version))
            con.execute("COMMIT")
        except BaseException:
            _rollback(con)
            raise


def _rollback(con: sqlite3.Connection) -> None:
    try:
        con.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def _text(value):
    """Log payloads are text: None stays NULL, numbers go through str()."""
    if value is None or isinstance(value, str):
        return value
    return str(value)


def _append_log(con: sqlite3.Connection, at, card, field, old, new, kind, actor, note) -> None:
    con.execute(
        'INSERT INTO change_log (at, card, field, "old", "new", kind, actor, note)'
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (at, card, field, _text(old), _text(new), kind, actor, note),
    )


def _card_row(con: sqlite3.Connection, name):
    return con.execute("SELECT * FROM card WHERE name = ?", (name,)).fetchone()


def _require_card(con: sqlite3.Connection, name):
    row = _card_row(con, name)
    if row is None:
        raise model.Refused("unknown_card", "no card named %r" % (name,), field="name")
    return row


def _open_incarnation(con: sqlite3.Connection, name):
    return con.execute(
        "SELECT * FROM incarnation WHERE card = ? AND ended_at IS NULL ORDER BY n DESC",
        (name,),
    ).fetchone()


def _apply_columns(con: sqlite3.Connection, name, values) -> None:
    if not values:
        return
    assignments = ", ".join("%s = ?" % field for field in values)
    con.execute(
        "UPDATE card SET %s WHERE name = ?" % assignments, tuple(values.values()) + (name,)
    )


def _mount_upsert(con: sqlite3.Connection, name, product, build_tag, source, seen_at) -> Optional[str]:
    """Upsert one mount and return the tag it replaced (None when it is new)."""
    row = con.execute(
        "SELECT build_tag FROM mount WHERE card = ? AND product = ? AND source = ?",
        (name, product, source),
    ).fetchone()
    previous = row["build_tag"] if row is not None else None
    con.execute(
        "INSERT OR REPLACE INTO mount (card, product, build_tag, source, seen_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, product, build_tag, source, seen_at),
    )
    return previous


def _mount_tag(product, tag) -> str:
    value = tag.strip() if isinstance(tag, str) else tag
    if not value:
        raise model.Refused(
            "missing", "mount %s needs a build tag" % (product,), field="mount:%s" % product
        )
    return str(value)


def add_card(con: sqlite3.Connection, name, fields, *, actor="agent", note=None, now=None) -> dict:
    """Create one card in state `drafted`; every provided declared field is logged."""
    stamp = now or now_utc()
    name = model.validate_name(name)
    values = {}
    for field, raw in dict(fields or {}).items():
        model.check_owner(field, "add")
        values[field] = model.coerce(field, raw)
    for required in ("type", "account", "region"):
        if values.get(required) is None:
            raise model.Refused("missing", "%s is required" % required, field=required)

    columns = {"name": name, "state": "drafted", "created_at": stamp, "updated_at": stamp}
    columns.update(values)
    # The write lock is taken BEFORE the first read: a duplicate check outside it could
    # pass on a row another process is about to insert.
    con.execute("BEGIN IMMEDIATE")
    try:
        if _card_row(con, name) is not None:
            raise model.Refused("duplicate", "card %r already exists" % (name,), field="name")
        con.execute(
            "INSERT INTO card (%s) VALUES (%s)"
            % (", ".join(columns), ", ".join("?" * len(columns))),
            tuple(columns.values()),
        )
        for field, value in values.items():
            if value is not None:
                _append_log(con, stamp, name, field, None, value, "add", actor, note)
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return get_card(con, name)


def set_card(con: sqlite3.Connection, name, fields, *, mounts=None, actor="agent",
             note=None, now=None) -> list:
    """Write declared fields (and declared mounts); log only what really changed."""
    stamp = now or now_utc()
    values = {}
    for field, raw in dict(fields or {}).items():
        model.check_owner(field, "set")
        values[field] = model.coerce(field, raw)
    mount_values = {}
    for product, tag in dict(mounts or {}).items():
        mount_values[product] = _mount_tag(product, tag)

    changes = []
    con.execute("BEGIN IMMEDIATE")
    try:
        row = _require_card(con, name)
        for field, value in values.items():
            old = row[field]
            if old == value:
                continue
            _apply_columns(con, name, {field: value})
            _append_log(con, stamp, name, field, old, value, "set", actor, note)
            changes.append({"field": field, "old": old, "new": value})
        for product, tag in mount_values.items():
            previous = _mount_upsert(con, name, product, tag, "declared", stamp)
            if previous == tag:
                continue
            field = "mount:%s:declared" % product
            _append_log(con, stamp, name, field, previous, tag, "set", actor, note)
            changes.append({"field": field, "old": previous, "new": tag})
        if changes:
            _apply_columns(con, name, {"updated_at": stamp})
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return changes


def observe_card(con: sqlite3.Connection, name, fields, *, how, mounts=None,
                 incarnation=None, actor="agent", now=None) -> list:
    """Write observed fields, mounts and incarnations; always stamp the observation."""
    stamp = now or now_utc()
    if how is None or not str(how).strip():
        raise model.Refused("how_required", "observe needs --how: say how the facts were seen",
                            field="how")
    how_text = str(how)
    values = {}
    for field, raw in dict(fields or {}).items():
        model.check_owner(field, "observe")
        values[field] = model.coerce(field, raw)
    mount_values = {}
    for product, tag in dict(mounts or {}).items():
        mount_values[product] = _mount_tag(product, tag)

    provider_id = None
    if incarnation is not None and str(incarnation).strip():
        provider_id = str(incarnation).strip()

    new_state = values.get("state")
    changes = []
    con.execute("BEGIN IMMEDIATE")
    try:
        row = _require_card(con, name)
        old_state = row["state"]
        if provider_id is not None and old_state == "destroyed":
            if new_state not in ("running", "stopped"):
                raise model.Refused(
                    "transition",
                    "card %r is destroyed: a new incarnation needs state running or stopped"
                    % (name,),
                    field="state", verb="observe",
                )
        elif new_state is not None:
            model.check_transition(old_state, new_state)

        effective_address = values.get("address", row["address"])
        if provider_id is not None:
            open_row = _open_incarnation(con, name)
            if open_row is None:
                highest = con.execute(
                    "SELECT COALESCE(MAX(n), 0) FROM incarnation WHERE card = ?", (name,)
                ).fetchone()[0]
                con.execute(
                    "INSERT INTO incarnation (card, n, provider_id, started_at)"
                    " VALUES (?, ?, ?, ?)",
                    (name, highest + 1, provider_id, stamp),
                )
                _append_log(con, stamp, name, "incarnation", None, provider_id, "observe",
                            actor, how_text)
            elif open_row["provider_id"] != provider_id:
                con.execute(
                    "UPDATE incarnation SET ended_at = ?, last_address = ?"
                    " WHERE card = ? AND n = ?",
                    (stamp, row["address"], name, open_row["n"]),
                )
                _append_log(con, stamp, name, "incarnation", open_row["provider_id"], None,
                            "observe", actor, how_text)
                con.execute(
                    "INSERT INTO incarnation (card, n, provider_id, started_at)"
                    " VALUES (?, ?, ?, ?)",
                    (name, open_row["n"] + 1, provider_id, stamp),
                )
                _append_log(con, stamp, name, "incarnation", None, provider_id, "observe",
                            actor, how_text)

        for field, value in values.items():
            old = row[field]
            if old == value:
                continue
            _apply_columns(con, name, {field: value})
            _append_log(con, stamp, name, field, old, value, "observe", actor, how_text)
            changes.append({"field": field, "old": old, "new": value})

        if new_state == "destroyed":
            open_row = _open_incarnation(con, name)
            if open_row is not None:
                con.execute(
                    "UPDATE incarnation SET ended_at = ?, last_address = ?"
                    " WHERE card = ? AND n = ?",
                    (stamp, effective_address, name, open_row["n"]),
                )
                _append_log(con, stamp, name, "incarnation", open_row["provider_id"], None,
                            "observe", actor, how_text)

        for product, tag in mount_values.items():
            previous = _mount_upsert(con, name, product, tag, "observed", stamp)
            if previous == tag:
                continue
            field = "mount:%s:observed" % product
            _append_log(con, stamp, name, field, previous, tag, "observe", actor, how_text)
            changes.append({"field": field, "old": previous, "new": tag})

        con.execute(
            "UPDATE card SET last_observed_at = ?, last_observed_how = ? WHERE name = ?",
            (stamp, how_text, name),
        )
        if changes:
            _apply_columns(con, name, {"updated_at": stamp})
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return changes


def get_card(con: sqlite3.Connection, name) -> Optional[dict]:
    row = _card_row(con, name)
    return dict(row) if row is not None else None


def list_cards(con: sqlite3.Connection, *, state=None, include_destroyed=False) -> list:
    sql = "SELECT * FROM card"
    params = ()
    if state is not None:
        sql += " WHERE state = ?"
        params = (state,)
    elif not include_destroyed:
        sql += " WHERE state != 'destroyed'"
    sql += " ORDER BY name"
    return [dict(row) for row in con.execute(sql, params)]


def get_mounts(con: sqlite3.Connection, name) -> list:
    return [
        dict(row) for row in con.execute(
            "SELECT product, build_tag, source, seen_at FROM mount WHERE card = ?"
            " ORDER BY product, source",
            (name,),
        )
    ]


def get_incarnations(con: sqlite3.Connection, name) -> list:
    return [
        dict(row) for row in con.execute(
            "SELECT card, n, provider_id, started_at, ended_at, last_address"
            " FROM incarnation WHERE card = ? ORDER BY n",
            (name,),
        )
    ]


def get_log(con: sqlite3.Connection, name=None, limit=50) -> list:
    columns = 'id, at, card, field, "old", "new", kind, actor, note'
    if name is None:
        sql = "SELECT %s FROM change_log ORDER BY id DESC LIMIT ?" % columns
        params = (limit,)
    else:
        sql = (
            "SELECT %s FROM change_log WHERE card = ? ORDER BY id DESC LIMIT ?" % columns
        )
        params = (name, limit)
    return [dict(row) for row in con.execute(sql, params)]


def count_log(con: sqlite3.Connection, name=None) -> int:
    """How many change_log rows exist: for one card, or for the whole store."""
    if name is None:
        return con.execute("SELECT count(*) FROM change_log").fetchone()[0]
    return con.execute(
        "SELECT count(*) FROM change_log WHERE card = ?", (name,)
    ).fetchone()[0]
