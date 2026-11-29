"""SQLite store for the `ops` plugin: one file, one user, one schema version.

Every raw string is validated by `model` BEFORE a write starts, and each write runs
in one transaction, so a refusal (or any exception) leaves the card, its mounts, its
incarnations and the change log exactly as they were. The schema carries no CHECK
constraints on enumerations: the model owns those values.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple

try:
    from . import model, plan
except ImportError:
    import model  # type: ignore[no-redef]
    import plan  # type: ignore[no-redef]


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


#: The only kinds a stored proposal may have (S3 sections 3 and 6).
PROPOSAL_KINDS = ("sync", "start", "stop")


def _migration_2(con: sqlite3.Connection) -> None:
    """v0.2.0: the watch/allow_run card fields and the four sync tables.

    `ALTER TABLE` with a NOT NULL column needs a default for the rows a v1 file
    already holds; executescript would COMMIT, so every statement runs on its own.
    """
    con.execute("ALTER TABLE card ADD COLUMN watch_process TEXT")
    con.execute("ALTER TABLE card ADD COLUMN watch_path TEXT")
    con.execute("ALTER TABLE card ADD COLUMN allow_run TEXT NOT NULL DEFAULT 'yes'")
    con.execute(
        "CREATE TABLE proposal (id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL,"
        " created_at TEXT NOT NULL, expires_at TEXT NOT NULL, applied_at TEXT)"
    )
    con.execute(
        "CREATE TABLE sync_run (account TEXT NOT NULL, region TEXT NOT NULL, at TEXT NOT NULL,"
        " proposal_id TEXT, calls INTEGER NOT NULL DEFAULT 0,"
        " denied INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (account, region))"
    )
    con.execute(
        "CREATE TABLE untracked (provider_id TEXT NOT NULL, provider TEXT NOT NULL,"
        " account TEXT NOT NULL, region TEXT NOT NULL, size TEXT, state TEXT NOT NULL,"
        " dollars_per_day REAL, seen_at TEXT NOT NULL, PRIMARY KEY (provider, provider_id))"
    )
    con.execute(
        "CREATE TABLE drift (card TEXT NOT NULL REFERENCES card(name), field TEXT NOT NULL,"
        " cloud_value TEXT, card_value TEXT, seen_at TEXT NOT NULL,"
        " PRIMARY KEY (card, field))"
    )


def _migration_3(con: sqlite3.Connection) -> None:
    """v0.2.0: the six observed fields `check` writes (OPS-8, ruling 1).

    Every column is nullable: a v2 row has never been probed, and "not known" is
    the honest value. One `execute` per statement, as migration 2 does.
    """
    con.execute("ALTER TABLE card ADD COLUMN uptime_s INTEGER")
    con.execute("ALTER TABLE card ADD COLUMN process_alive TEXT")
    con.execute("ALTER TABLE card ADD COLUMN newest_file_age_s INTEGER")
    con.execute("ALTER TABLE card ADD COLUMN watch_free_gb INTEGER")
    con.execute("ALTER TABLE card ADD COLUMN liveness TEXT")
    con.execute("ALTER TABLE card ADD COLUMN services TEXT")


MIGRATIONS: List[Tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "baseline: card, incarnation, mount, change_log, index", _migration_1),
    (2, "v0.2.0: watch fields, allow_run, proposal, sync_run, untracked, drift",
     _migration_2),
    (3, "v0.2.0: liveness, uptime and services", _migration_3),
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
                 incarnation=None, started_at=None, actor="agent", now=None) -> list:
    """Write observed fields, mounts and incarnations; always stamp the observation.

    `started_at` opens a new incarnation at the instance's own launch time (OPS-29);
    None keeps today's behaviour, the observation stamp.
    """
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
    begins_at = stamp
    if started_at is not None and str(started_at).strip():
        begins_at = str(started_at).strip()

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
                    (name, highest + 1, provider_id, begins_at),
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
                    (name, open_row["n"] + 1, provider_id, begins_at),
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


# --- v0.2.0: proposals, sync runs, untracked, drift, the run log (OPS-20) ------
#
# Every write here follows the same order as the v0.1.0 verbs: validate what needs
# no db first, then BEGIN IMMEDIATE as the first statement, all reads and writes
# inside the try, COMMIT last, and a rollback on any exception.

PROPOSAL_COLUMNS = "id, kind, body, created_at, expires_at, applied_at"
UNTRACKED_REQUIRED = ("provider_id", "provider", "state")


def put_proposal(con: sqlite3.Connection, kind, body, *, proposal_id, now=None) -> dict:
    """Store one proposal; a second put of the same id refreshes it, never `applied_at`."""
    stamp = now or now_utc()
    if kind not in PROPOSAL_KINDS:
        raise model.Refused(
            "enum",
            "proposal kind must be one of: %s" % ", ".join(PROPOSAL_KINDS),
            field="kind",
        )
    text = plan.canonical_json(body)
    expires = plan.expires_at(stamp)
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute(
            "INSERT INTO proposal (id, kind, body, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET kind = excluded.kind, body = excluded.body,"
            " created_at = excluded.created_at, expires_at = excluded.expires_at",
            (proposal_id, kind, text, stamp, expires),
        )
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return get_proposal(con, proposal_id)


def get_proposal(con: sqlite3.Connection, proposal_id) -> Optional[dict]:
    """One proposal as a dict with `body` decoded, or None when the id is unknown."""
    row = con.execute(
        "SELECT %s FROM proposal WHERE id = ?" % PROPOSAL_COLUMNS, (proposal_id,)
    ).fetchone()
    if row is None:
        return None
    proposal = dict(row)
    proposal["body"] = json.loads(proposal["body"])
    return proposal


def _proposal_to_apply(con, proposal_id, stamp):
    """The shared unknown / applied / expired rules; never writes anything."""
    proposal = get_proposal(con, proposal_id)
    if proposal is None:
        raise model.Refused(
            "unknown_proposal",
            "no proposal %r; run the dry run again" % (proposal_id,),
            field="proposal",
        )
    if proposal["applied_at"] is not None:
        raise model.Refused(
            "applied",
            "proposal %s was already applied at %s" % (proposal_id, proposal["applied_at"]),
            field="proposal",
        )
    if plan.is_expired(proposal["expires_at"], stamp):
        raise model.Refused(
            "expired",
            "proposal %s expired at %s; read a fresh one"
            % (proposal_id, proposal["expires_at"]),
            field="proposal",
        )
    return proposal


def _mark_applied_core(con, proposal_id, *, stamp) -> None:
    _proposal_to_apply(con, proposal_id, stamp)
    con.execute("UPDATE proposal SET applied_at = ? WHERE id = ?", (stamp, proposal_id))


def mark_proposal_applied(con: sqlite3.Connection, proposal_id, *, now=None) -> dict:
    """Stamp `applied_at` once: unknown, already applied and expired ids are refused."""
    stamp = now or now_utc()
    con.execute("BEGIN IMMEDIATE")
    try:
        _mark_applied_core(con, proposal_id, stamp=stamp)
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return get_proposal(con, proposal_id)


def _put_sync_run_core(con, account, region, *, proposal_id, calls, denied, stamp) -> None:
    con.execute(
        "INSERT INTO sync_run (account, region, at, proposal_id, calls, denied)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(account, region) DO UPDATE SET at = excluded.at,"
        " proposal_id = excluded.proposal_id, calls = excluded.calls,"
        " denied = excluded.denied",
        (account, region, stamp, proposal_id, calls, denied),
    )


def put_sync_run(con: sqlite3.Connection, account, region, *, proposal_id, calls, denied,
                 now=None) -> None:
    """Record the latest sync of one account/region scope (one row per scope)."""
    stamp = now or now_utc()
    con.execute("BEGIN IMMEDIATE")
    try:
        _put_sync_run_core(con, account, region, proposal_id=proposal_id, calls=calls,
                           denied=denied, stamp=stamp)
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise


def get_sync_runs(con: sqlite3.Connection) -> list:
    return [
        dict(row) for row in con.execute(
            "SELECT account, region, at, proposal_id, calls, denied FROM sync_run"
            " ORDER BY account, region"
        )
    ]


def _replace_untracked_core(con, account, region, rows, *, stamp) -> int:
    values = []
    for row in rows:
        for key in UNTRACKED_REQUIRED:
            if not row.get(key):
                raise model.Refused("missing", "%s is required" % key, field=key)
        values.append((
            row["provider_id"], row["provider"], account, region, row.get("size"),
            row["state"], row.get("dollars_per_day"), stamp,
        ))
    con.execute(
        "DELETE FROM untracked WHERE account = ? AND region = ?", (account, region)
    )
    for value in values:
        con.execute(
            "INSERT INTO untracked (provider_id, provider, account, region, size, state,"
            " dollars_per_day, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            value,
        )
    return len(values)


def replace_untracked(con: sqlite3.Connection, account, region, rows, *, now=None) -> int:
    """Replace the untracked list of one scope; returns how many rows were written."""
    stamp = now or now_utc()
    con.execute("BEGIN IMMEDIATE")
    try:
        written = _replace_untracked_core(con, account, region, rows, stamp=stamp)
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return written


def list_untracked(con: sqlite3.Connection, hide_known: bool = False) -> list:
    if hide_known:
        return [
            dict(row) for row in con.execute(
                "SELECT provider_id, provider, account, region, size, state, dollars_per_day,"
                " seen_at FROM untracked WHERE provider_id NOT IN"
                " (SELECT provider_id FROM incarnation)"
                " ORDER BY provider, account, region, provider_id"
            )
        ]
    return [
        dict(row) for row in con.execute(
            "SELECT provider_id, provider, account, region, size, state, dollars_per_day,"
            " seen_at FROM untracked ORDER BY provider, account, region, provider_id"
        )
    ]


def _replace_drift_core(con, account, region, rows, *, stamp) -> int:
    written = 0
    con.execute(
        "DELETE FROM drift WHERE card IN"
        " (SELECT name FROM card WHERE account = ? AND region = ?)",
        (account, region),
    )
    for row in rows:
        card = row.get("card")
        known = con.execute(
            "SELECT 1 FROM card WHERE name = ? AND account = ? AND region = ?",
            (card, account, region),
        ).fetchone()
        if known is None:
            raise model.Refused(
                "unknown_card",
                "no card named %r in %s/%s" % (card, account, region),
                field="card",
            )
        con.execute(
            "INSERT INTO drift (card, field, cloud_value, card_value, seen_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (card, row.get("field"), _text(row.get("cloud_value")),
             _text(row.get("card_value")), stamp),
        )
        written += 1
    return written


def replace_drift(con: sqlite3.Connection, account, region, rows, *, now=None) -> int:
    """Replace the open drift of one scope; a card outside the scope is refused."""
    stamp = now or now_utc()
    con.execute("BEGIN IMMEDIATE")
    try:
        written = _replace_drift_core(con, account, region, rows, stamp=stamp)
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return written


def list_drift(con: sqlite3.Connection) -> list:
    return [
        dict(row) for row in con.execute(
            "SELECT card, field, cloud_value, card_value, seen_at FROM drift"
            " ORDER BY card, field"
        )
    ]


def log_run(con: sqlite3.Connection, name, command, *, actor="agent", now=None) -> int:
    """Append one kind="run" row with the command exactly as given; returns its id."""
    stamp = now or now_utc()
    if command is None or not str(command).strip():
        raise model.Refused("missing", "run needs the command text", field="command")
    text = command if isinstance(command, str) else str(command)
    con.execute("BEGIN IMMEDIATE")
    try:
        _require_card(con, name)
        _append_log(con, stamp, name, "run", None, text, "run", actor, None)
        row_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return row_id


def apply_sync(con: sqlite3.Connection, proposal_id, changes, matched, scopes, *, now=None) -> dict:
    """Write one sync proposal in a single transaction.

    Only observed fields and incarnations are written to cards; state and size
    drift is stored, never applied. Scopes whose list call failed are skipped
    entirely, so a failed scan never looks fresh or erases earlier findings.
    """
    stamp = now or now_utc()
    counts = {"observe": 0, "new_incarnation": 0, "untracked": 0, "drift": 0}
    touched = set()
    con.execute("BEGIN IMMEDIATE")
    try:
        _proposal_to_apply(con, proposal_id, stamp)

        # New incarnations first: their `last_address` is the card's current
        # address, exactly as observe_card closes an incarnation.
        for change in changes:
            if change["kind"] != "new-incarnation":
                continue
            name = change["card"]
            row = _require_card(con, name)
            note = "sync %s/%s %s" % (
                change.get("account"), change.get("region"), proposal_id,
            )
            open_row = _open_incarnation(con, name)
            if open_row is None:
                highest = con.execute(
                    "SELECT COALESCE(MAX(n), 0) FROM incarnation WHERE card = ?", (name,)
                ).fetchone()[0]
                con.execute(
                    "INSERT INTO incarnation (card, n, provider_id, started_at)"
                    " VALUES (?, ?, ?, ?)",
                    (name, highest + 1, change["new"], stamp),
                )
                _append_log(con, stamp, name, "incarnation", None, change["new"],
                            "observe", "sync", note)
            else:
                if open_row["provider_id"] != change["old"]:
                    raise model.Refused(
                        "stale",
                        "card %r incarnation is %r, not %r"
                        % (name, open_row["provider_id"], change["old"]),
                        field="incarnation",
                    )
                con.execute(
                    "UPDATE incarnation SET ended_at = ?, last_address = ?"
                    " WHERE card = ? AND n = ?",
                    (stamp, row["address"], name, open_row["n"]),
                )
                _append_log(con, stamp, name, "incarnation", change["old"], None,
                            "observe", "sync", note)
                con.execute(
                    "INSERT INTO incarnation (card, n, provider_id, started_at)"
                    " VALUES (?, ?, ?, ?)",
                    (name, open_row["n"] + 1, change["new"], stamp),
                )
                _append_log(con, stamp, name, "incarnation", None, change["new"],
                            "observe", "sync", note)
            touched.add(name)
            counts["new_incarnation"] += 1

        for change in changes:
            if change["kind"] != "observe":
                continue
            name = change["card"]
            field = change["field"]
            model.check_owner(field, "observe")   # declared fields never get here
            value = model.coerce(field, change["new"])
            row = _require_card(con, name)
            if row[field] != change["old"]:
                raise model.Refused(
                    "stale",
                    "card %r %s changed: expected %r, found %r"
                    % (name, field, change["old"], row[field]),
                    field=field,
                )
            note = "sync %s/%s %s" % (
                change.get("account"), change.get("region"), proposal_id,
            )
            _apply_columns(con, name, {field: value})
            _append_log(con, stamp, name, field, row[field], value, "observe", "sync", note)
            touched.add(name)
            counts["observe"] += 1

        for entry in matched or []:
            how = "sync %s/%s %s" % (entry["account"], entry["region"], proposal_id)
            con.execute(
                "UPDATE card SET last_observed_at = ?, last_observed_how = ? WHERE name = ?",
                (stamp, how, entry["card"]),
            )
        for name in touched:
            _apply_columns(con, name, {"updated_at": stamp})

        for scope in scopes or []:
            if not scope.get("ok"):
                continue
            account, region = scope["account"], scope["region"]
            untracked_rows = [
                {
                    "provider_id": change["provider_id"], "provider": change["provider"],
                    "size": change.get("size"), "state": change["new"],
                    "dollars_per_day": None,
                }
                for change in changes
                if change["kind"] == "untracked" and change["account"] == account
                and change["region"] == region
            ]
            drift_rows = [
                {
                    "card": change["card"], "field": change["field"],
                    "cloud_value": change["new"], "card_value": change["old"],
                }
                for change in changes
                if change["kind"] == "drift" and change["account"] == account
                and change["region"] == region
            ]
            counts["untracked"] += _replace_untracked_core(
                con, account, region, untracked_rows, stamp=stamp
            )
            counts["drift"] += _replace_drift_core(con, account, region, drift_rows, stamp=stamp)
            _put_sync_run_core(
                con, account, region, proposal_id=proposal_id,
                calls=scope.get("calls", 0), denied=scope.get("denied", 0), stamp=stamp,
            )

        _mark_applied_core(con, proposal_id, stamp=stamp)
        con.execute("COMMIT")
    except BaseException:
        _rollback(con)
        raise
    return counts
