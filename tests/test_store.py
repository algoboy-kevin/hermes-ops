"""Store tests for the `ops` plugin: migrations, writes, log, reads, atomicity.

Every test gets its own tmp_path db and passes explicit `now=` strings, so nothing
depends on the wall clock. conftest.py already points HERMES_HOME at a temp dir.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

import model
import store

NOW = "2026-11-27T10:00:00Z"
T1 = "2026-11-27T11:00:00Z"
T2 = "2026-11-27T12:00:00Z"
T3 = "2026-11-27T13:00:00Z"
T4 = "2026-11-27T14:00:00Z"
T5 = "2026-11-27T15:00:00Z"

BASE = {"type": "ec2", "account": "prod", "region": "ap-southeast-1", "purpose": "record"}


def _db(tmp_path, name="ops.db"):
    return tmp_path / name


def _store(tmp_path, name="ops.db"):
    return store.connect(_db(tmp_path, name))


def _add(con, name="gms-recorder", **extra):
    fields = dict(BASE)
    fields.update(extra)
    return store.add_card(con, name, fields, now=NOW)


def _count(con, table):
    return con.execute("SELECT count(*) FROM %s" % table).fetchone()[0]


def _table_names(con):
    return {
        row[0]
        for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


# --- migrations --------------------------------------------------------------

def test_fresh_store_is_latest_version_with_all_tables(tmp_path):
    con = _store(tmp_path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == store.LATEST_VERSION == 3
    assert {
        "card", "incarnation", "mount", "change_log",
        "proposal", "sync_run", "untracked", "drift",
    } <= _table_names(con)
    assert list(tmp_path.glob("*.bak*")) == []


def test_db_path_under_hermes_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert store.db_path() == home / "ops" / "ops.db"
    con = store.connect()
    try:
        assert (home / "ops" / "ops.db").exists()
    finally:
        con.close()

    monkeypatch.delenv("HERMES_HOME", raising=False)
    assert str(store.db_path()) == str(Path.home() / ".hermes" / "ops" / "ops.db")
    assert str(store.db_path()).endswith(".hermes/ops/ops.db")

    monkeypatch.setenv("HERMES_HOME", "")
    assert str(store.db_path()).endswith(".hermes/ops/ops.db")


def test_older_db_is_migrated_with_backup(tmp_path):
    path = _db(tmp_path)
    con = store.connect(path, migrations=store.MIGRATIONS[:1])
    _add(con)
    con.close()

    con = store.connect(path)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 3
        assert _count(con, "card") == 1
    finally:
        con.close()

    backup = path.with_name("ops.db.bak-v1")
    assert backup.exists()
    check = sqlite3.connect(str(backup))
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 1
        assert check.execute("SELECT count(*) FROM card").fetchone()[0] == 1
    finally:
        check.close()


def test_failed_migration_rolls_back(tmp_path):
    path = _db(tmp_path)
    con = store.connect(path, migrations=store.MIGRATIONS[:1])
    _add(con)
    con.close()

    def boom(c):
        c.execute("ALTER TABLE card ADD COLUMN x TEXT")
        raise RuntimeError("migration exploded")

    with pytest.raises(RuntimeError):
        store.connect(path, migrations=store.MIGRATIONS[:1] + [(2, "test: boom", boom)])

    check = sqlite3.connect(str(path))
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 1
        columns = {row[1] for row in check.execute("PRAGMA table_info(card)")}
        assert "x" not in columns
    finally:
        check.close()
    assert path.with_name("ops.db.bak-v1").exists()


def test_newer_db_is_refused_and_untouched(tmp_path):
    path = _db(tmp_path)
    raw = sqlite3.connect(str(path))
    raw.execute("CREATE TABLE card (name TEXT)")
    raw.execute("PRAGMA user_version = %d" % (store.LATEST_VERSION + 1))
    raw.commit()
    raw.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(store.StoreTooNew) as excinfo:
        store.connect(path)
    message = str(excinfo.value)
    assert str(store.LATEST_VERSION + 1) in message and str(store.LATEST_VERSION) in message
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert not path.with_name("ops.db-wal").exists()
    assert not path.with_name("ops.db-shm").exists()


def test_empty_file_is_fresh_and_unversioned_tables_refused(tmp_path):
    empty = _db(tmp_path, "empty.db")
    empty.write_bytes(b"")
    con = store.connect(empty)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == store.LATEST_VERSION
        assert {"card", "incarnation", "mount", "change_log"} <= _table_names(con)
    finally:
        con.close()

    stray = _db(tmp_path, "stray.db")
    raw = sqlite3.connect(str(stray))
    raw.execute("CREATE TABLE leftovers (x TEXT)")
    raw.commit()
    raw.close()
    before = hashlib.sha256(stray.read_bytes()).hexdigest()
    with pytest.raises(store.StoreError):
        store.connect(stray)
    assert hashlib.sha256(stray.read_bytes()).hexdigest() == before


def test_foreign_keys_enforced(tmp_path):
    con = _store(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "INSERT INTO mount (card, product, build_tag, source, seen_at)"
            " VALUES ('no-such-card', 'gms', 'abc', 'observed', ?)",
            (NOW,),
        )


# --- add ---------------------------------------------------------------------

def test_add_card_creates_drafted_and_logs(tmp_path):
    con = _store(tmp_path)
    card = _add(con)
    assert card["name"] == "gms-recorder"
    assert card["state"] == "drafted"
    assert card["created_at"] == card["updated_at"] == NOW
    assert card["keep"] == "keep"
    assert card["ssh_port"] == 22
    assert card["last_observed_at"] is None

    log = store.get_log(con, "gms-recorder")
    assert len(log) == len(BASE) == 4
    assert {row["field"] for row in log} == set(BASE)
    assert all(row["kind"] == "add" for row in log)
    assert all(row["actor"] == "agent" for row in log)
    assert all(row["old"] is None for row in log)


def test_add_refusals_change_nothing(tmp_path):
    con = _store(tmp_path)
    _add(con)
    cards, log_rows = _count(con, "card"), _count(con, "change_log")

    with pytest.raises(model.Refused) as excinfo:
        _add(con)
    assert excinfo.value.rule == "duplicate"

    bad = dict(BASE)
    del bad["region"]
    with pytest.raises(model.Refused) as excinfo:
        store.add_card(con, "other-card", bad, now=NOW)
    assert excinfo.value.rule == "missing"

    observed = dict(BASE, state="running")
    with pytest.raises(model.Refused) as excinfo:
        store.add_card(con, "other-card", observed, now=NOW)
    assert excinfo.value.rule == "wrong_verb"

    with pytest.raises(model.Refused) as excinfo:
        store.add_card(con, "Bad_Name", dict(BASE), now=NOW)
    assert excinfo.value.rule == "name"

    assert _count(con, "card") == cards
    assert _count(con, "change_log") == log_rows


# --- set ---------------------------------------------------------------------

def test_set_card_changes_and_logs(tmp_path):
    con = _store(tmp_path)
    _add(con)
    before_log = _count(con, "change_log")

    changes = store.set_card(
        con, "gms-recorder", {"ssh_port": "2222", "running_rate": "1.20", "purpose": "record"},
        note="tidy", now=T1,
    )
    assert {change["field"] for change in changes} == {"ssh_port", "running_rate"}
    card = store.get_card(con, "gms-recorder")
    assert card["ssh_port"] == 2222
    assert card["running_rate"] == 1.2
    assert card["updated_at"] == T1

    port_rows = [row for row in store.get_log(con, "gms-recorder") if row["field"] == "ssh_port"]
    assert len(port_rows) == 1
    assert port_rows[0]["old"] == "22"
    assert port_rows[0]["new"] == "2222"
    assert port_rows[0]["kind"] == "set"
    assert port_rows[0]["note"] == "tidy"
    assert _count(con, "change_log") == before_log + 2

    assert store.set_card(con, "gms-recorder", {"ssh_port": "2222"}, now=T2) == []
    assert _count(con, "change_log") == before_log + 2
    assert store.get_card(con, "gms-recorder")["updated_at"] == T1

    with pytest.raises(model.Refused) as excinfo:
        store.set_card(con, "gms-recorder", {"state": "running"}, now=T3)
    assert excinfo.value.rule == "wrong_verb"
    assert excinfo.value.verb == "observe"
    assert store.get_card(con, "gms-recorder")["state"] == "drafted"
    assert _count(con, "change_log") == before_log + 2


# --- observe -----------------------------------------------------------------

def test_observe_requires_how_and_owner(tmp_path):
    con = _store(tmp_path)
    _add(con)
    before_log = _count(con, "change_log")

    for blank in ("", "   ", None):
        with pytest.raises(model.Refused) as excinfo:
            store.observe_card(con, "gms-recorder", {"state": "running"}, how=blank)
        assert excinfo.value.rule == "how_required"

    with pytest.raises(model.Refused) as excinfo:
        store.observe_card(con, "gms-recorder", {"purpose": "other"}, how="aws describe")
    assert excinfo.value.rule == "wrong_verb"
    assert excinfo.value.verb == "set"

    card = store.get_card(con, "gms-recorder")
    assert card["state"] == "drafted"
    assert card["purpose"] == "record"
    assert card["last_observed_at"] is None
    assert _count(con, "change_log") == before_log


def test_observe_stamps_even_when_unchanged(tmp_path):
    con = _store(tmp_path)
    _add(con)
    store.observe_card(con, "gms-recorder", {"state": "running"}, how="aws describe", now=T1)
    after_first = _count(con, "change_log")
    updated = store.get_card(con, "gms-recorder")["updated_at"]
    assert updated == T1

    assert store.observe_card(
        con, "gms-recorder", {"state": "running"}, how="aws describe again", now=T2
    ) == []

    card = store.get_card(con, "gms-recorder")
    assert card["last_observed_at"] == T2
    assert card["last_observed_how"] == "aws describe again"
    assert card["updated_at"] == updated
    assert _count(con, "change_log") == after_first


def test_state_moves(tmp_path):
    con = _store(tmp_path)
    _add(con)

    store.observe_card(con, "gms-recorder", {"state": "running"}, how="aws", now=T1)
    with pytest.raises(model.Refused) as excinfo:
        store.observe_card(con, "gms-recorder", {"state": "drafted"}, how="aws", now=T2)
    assert excinfo.value.rule == "transition"

    store.observe_card(con, "gms-recorder", {"state": "stopped"}, how="aws", now=T2)
    store.observe_card(con, "gms-recorder", {"state": "running"}, how="aws", now=T3)
    with pytest.raises(model.Refused) as excinfo:
        store.observe_card(con, "gms-recorder", {"state": "terminated"}, how="aws", now=T4)
    assert excinfo.value.rule == "enum"

    store.observe_card(con, "gms-recorder", {"state": "destroyed"}, how="aws", now=T4)
    assert store.get_card(con, "gms-recorder")["state"] == "destroyed"
    with pytest.raises(model.Refused) as excinfo:
        store.observe_card(con, "gms-recorder", {"state": "running"}, how="aws", now=T5)
    assert excinfo.value.rule == "transition"


# --- incarnations ------------------------------------------------------------

def test_incarnation_history(tmp_path):
    con = _store(tmp_path)
    _add(con)

    store.observe_card(
        con, "gms-recorder", {"state": "running", "address": "1.2.3.4"},
        how="aws describe", incarnation="i-1", now=T1,
    )
    rows = store.get_incarnations(con, "gms-recorder")
    assert len(rows) == 1
    assert rows[0]["n"] == 1 and rows[0]["provider_id"] == "i-1"
    assert rows[0]["started_at"] == T1 and rows[0]["ended_at"] is None

    store.observe_card(con, "gms-recorder", {}, how="aws describe", incarnation="i-1", now=T2)
    assert len(store.get_incarnations(con, "gms-recorder")) == 1

    store.observe_card(con, "gms-recorder", {}, how="aws describe", incarnation="i-2", now=T3)
    rows = store.get_incarnations(con, "gms-recorder")
    assert [row["n"] for row in rows] == [1, 2]
    assert rows[0]["ended_at"] == T3
    assert rows[0]["last_address"] == "1.2.3.4"
    assert rows[1]["provider_id"] == "i-2" and rows[1]["ended_at"] is None
    assert store.get_card(con, "gms-recorder")["purpose"] == "record"

    log = [row for row in store.get_log(con, "gms-recorder") if row["field"] == "incarnation"]
    assert len(log) == 3
    assert {(row["old"], row["new"]) for row in log} == {
        (None, "i-1"), ("i-1", None), (None, "i-2")
    }


def test_destroy_closes_open_incarnation_and_recreate_needs_state(tmp_path):
    con = _store(tmp_path)
    _add(con)
    store.observe_card(
        con, "gms-recorder", {"state": "running", "address": "1.2.3.4"},
        how="aws describe", incarnation="i-1", now=T1,
    )

    store.observe_card(con, "gms-recorder", {"state": "destroyed"}, how="aws describe", now=T2)
    rows = store.get_incarnations(con, "gms-recorder")
    assert len(rows) == 1
    assert rows[0]["ended_at"] == T2
    assert rows[0]["last_address"] == "1.2.3.4"

    with pytest.raises(model.Refused) as excinfo:
        store.observe_card(con, "gms-recorder", {}, how="aws describe", incarnation="i-3", now=T3)
    assert excinfo.value.rule == "transition"
    assert store.get_card(con, "gms-recorder")["state"] == "destroyed"
    assert len(store.get_incarnations(con, "gms-recorder")) == 1

    store.observe_card(
        con, "gms-recorder", {"state": "running", "address": "5.6.7.8"},
        how="aws describe", incarnation="i-3", now=T4,
    )
    card = store.get_card(con, "gms-recorder")
    assert card["state"] == "running"
    assert card["address"] == "5.6.7.8"
    rows = store.get_incarnations(con, "gms-recorder")
    assert [row["n"] for row in rows] == [1, 2]
    assert rows[1]["provider_id"] == "i-3" and rows[1]["ended_at"] is None


# --- mounts ------------------------------------------------------------------

def test_mounts_and_mismatch(tmp_path):
    con = _store(tmp_path)
    _add(con)

    store.set_card(con, "gms-recorder", {}, mounts={"gms": "82ddc55"}, now=T1)
    store.observe_card(
        con, "gms-recorder", {"state": "running"}, how="aws describe",
        mounts={"gms": "9f3a1c2"}, now=T2,
    )

    mounts = store.get_mounts(con, "gms-recorder")
    assert [(row["source"], row["build_tag"]) for row in mounts] == [
        ("declared", "82ddc55"), ("observed", "9f3a1c2"),
    ]
    assert all(row["seen_at"] in (T1, T2) for row in mounts)

    flags = model.mount_flags(mounts)
    assert len(flags) == 1
    assert flags[0]["product"] == "gms"
    assert flags[0]["status"] == "mismatch"
    assert flags[0]["observed"] == "9f3a1c2" and flags[0]["declared"] == "82ddc55"

    store.set_card(con, "gms-recorder", {}, mounts={"go-mm-driver": "abc1234"}, now=T3)
    assert [row["product"] for row in store.get_mounts(con, "gms-recorder")] == [
        "gms", "gms", "go-mm-driver",
    ]

    fields = {row["field"] for row in store.get_log(con, "gms-recorder")}
    assert {"mount:gms:declared", "mount:gms:observed", "mount:go-mm-driver:declared"} <= fields


# --- atomicity ---------------------------------------------------------------

def test_writes_are_atomic(tmp_path, monkeypatch):
    con = _store(tmp_path)
    _add(con)
    before_card = store.get_card(con, "gms-recorder")
    before_log = store.get_log(con, "gms-recorder")

    with pytest.raises(model.Refused):
        store.observe_card(
            con, "gms-recorder", {"address": "9.9.9.9", "cpu_count": "x"},
            how="aws describe", now=T1,
        )
    assert store.get_card(con, "gms-recorder") == before_card
    assert store.get_log(con, "gms-recorder") == before_log

    real_append = store._append_log
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("log exploded")
        return real_append(*args, **kwargs)

    monkeypatch.setattr(store, "_append_log", flaky)
    with pytest.raises(RuntimeError):
        store.set_card(con, "gms-recorder", {"purpose": "one", "notes": "two"}, now=T2)
    assert calls["n"] == 2
    assert store.get_card(con, "gms-recorder") == before_card
    assert store.get_log(con, "gms-recorder") == before_log


# --- reads -------------------------------------------------------------------

def test_get_log_newest_first_and_limit(tmp_path):
    con = _store(tmp_path)
    _add(con, "gms-recorder")
    _add(con, "other-card")
    store.set_card(con, "gms-recorder", {"purpose": "changed"}, now=T1)
    store.set_card(con, "other-card", {"purpose": "changed too"}, now=T2)

    everything = store.get_log(con)
    assert [row["id"] for row in everything] == sorted(
        [row["id"] for row in everything], reverse=True
    )
    assert len(everything) == 8 + 2

    limited = store.get_log(con, limit=3)
    assert len(limited) == 3
    assert [row["id"] for row in limited] == [row["id"] for row in everything[:3]]

    mine = store.get_log(con, "gms-recorder")
    assert mine and all(row["card"] == "gms-recorder" for row in mine)
    assert set(mine[0]) == {"id", "at", "card", "field", "old", "new", "kind", "actor", "note"}


def test_reads_return_plain_dicts(tmp_path):
    con = _store(tmp_path)
    _add(con, "gms-recorder")
    _add(con, "other-card")
    store.observe_card(
        con, "gms-recorder", {"state": "running"}, how="aws describe",
        mounts={"gms": "82ddc55"}, incarnation="i-1", now=T1,
    )
    store.observe_card(con, "other-card", {"state": "destroyed"}, how="aws describe", now=T2)

    card = store.get_card(con, "gms-recorder")
    assert type(card) is dict
    assert store.get_card(con, "absent-card") is None

    listed = store.list_cards(con)
    assert [row["name"] for row in listed] == ["gms-recorder"]
    assert all(type(row) is dict for row in listed)

    kept = store.list_cards(con, include_destroyed=True)
    assert [row["name"] for row in kept] == ["gms-recorder", "other-card"]
    assert [row["name"] for row in store.list_cards(con, state="destroyed")] == ["other-card"]
    assert [row["name"] for row in store.list_cards(con, state="running")] == ["gms-recorder"]

    mounts = store.get_mounts(con, "gms-recorder")
    assert all(type(row) is dict for row in mounts) and len(mounts) == 1
    assert set(mounts[0]) == {"product", "build_tag", "source", "seen_at"}

    incarnations = store.get_incarnations(con, "gms-recorder")
    assert all(type(row) is dict for row in incarnations) and len(incarnations) == 1

    log = store.get_log(con)
    assert all(type(row) is dict for row in log)


def test_no_key_material_in_the_database(tmp_path):
    key_file = tmp_path / "probe-key.pem"
    key_file.write_text("KEYFIXTURE-0123456789\n")

    con = store.connect(_db(tmp_path))
    _add(con, key_pointer=str(key_file))
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    blob = _db(tmp_path).read_bytes()
    wal = _db(tmp_path).with_name("ops.db-wal")
    if wal.exists():
        blob += wal.read_bytes()
    assert b"KEYFIXTURE-0123456789" not in blob
    assert str(key_file).encode() in blob


# --- write lock (OPS-11) -----------------------------------------------------

def _first_begin_immediate(statements):
    for index, statement in enumerate(statements):
        text = " ".join(str(statement).split()).upper()
        if text.startswith("BEGIN IMMEDIATE"):
            return index
    return None


def test_writes_take_the_write_lock_first(tmp_path):
    con = _store(tmp_path)
    _add(con, "seed-card")
    calls = [
        ("add_card", lambda c: store.add_card(c, "lock-card", dict(BASE), now=NOW)),
        ("set_card", lambda c: store.set_card(c, "seed-card", {"purpose": "changed"}, now=T1)),
        ("observe_card", lambda c: store.observe_card(
            c, "seed-card", {"state": "running"}, how="aws describe", now=T2)),
    ]
    for label, call in calls:
        statements = []
        con.set_trace_callback(statements.append)
        try:
            call(con)
        finally:
            con.set_trace_callback(None)
        assert statements, label
        index = _first_begin_immediate(statements)
        assert index == 0, "%s: first statement is not BEGIN IMMEDIATE: %r" % (
            label, statements[:5]
        )
        reads_before = [
            statement for statement in statements[:index]
            if " ".join(str(statement).split()).upper().startswith("SELECT")
        ]
        assert reads_before == [], (label, reads_before)


def test_locked_db_refuses_a_second_writer(tmp_path):
    path = _db(tmp_path)
    writer = store.connect(path)
    _add(writer)
    other = store.connect(path)
    try:
        other.execute("PRAGMA busy_timeout = 100")
        before = _count(other, "change_log")
        writer.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(sqlite3.OperationalError):
                store.observe_card(
                    other, "gms-recorder", {"state": "running"},
                    how="aws describe", now=T1,
                )
            assert _count(other, "change_log") == before
        finally:
            writer.execute("ROLLBACK")
        store.observe_card(
            other, "gms-recorder", {"state": "running"}, how="aws describe", now=T1
        )
        assert _count(other, "change_log") == before + 1
        assert store.get_card(other, "gms-recorder")["state"] == "running"
    finally:
        other.close()
        writer.close()


def test_refusal_inside_the_lock_leaves_nothing(tmp_path):
    con = _store(tmp_path)
    _add(con)
    before_card = store.get_card(con, "gms-recorder")
    before_log = _count(con, "change_log")

    with pytest.raises(model.Refused) as excinfo:
        store.set_card(
            con, "gms-recorder", {"purpose": "changed", "running_rate": "-1"}, now=T1
        )
    assert excinfo.value.rule == "range"
    assert store.get_card(con, "gms-recorder") == before_card
    assert _count(con, "change_log") == before_log
    assert before_card["updated_at"] == NOW

    # a refusal raised INSIDE the lock (unknown card) rolls back and releases it
    with pytest.raises(model.Refused) as excinfo:
        store.set_card(con, "absent-card", {"purpose": "anything"}, now=T2)
    assert excinfo.value.rule == "unknown_card"
    assert con.in_transaction is False
    assert store.get_card(con, "gms-recorder") == before_card
    assert _count(con, "change_log") == before_log

    store.set_card(con, "gms-recorder", {"purpose": "changed"}, now=T3)
    assert store.get_card(con, "gms-recorder")["purpose"] == "changed"


def test_count_log(tmp_path):
    con = _store(tmp_path)
    _add(con, "gms-recorder")
    _add(con, "other-card")

    assert store.count_log(con) == len(store.get_log(con, limit=10 ** 6)) == 8
    assert store.count_log(con, "gms-recorder") == len(
        store.get_log(con, "gms-recorder", limit=10 ** 6)
    ) == 4
    assert store.count_log(con, "absent-card") == 0

    store.set_card(con, "gms-recorder", {"purpose": "changed"}, now=T1)
    assert store.count_log(con, "gms-recorder") == 5
    assert store.count_log(con) == 9


# --- schema v2: migration 2 (OPS-20) -----------------------------------------

EARLY = "2026-11-27T10:10:00Z"
EXPIRY = "2026-11-27T10:15:00Z"


def _v1_store(tmp_path, name="ops.db"):
    """A schema-v1 file: migration 1 only, none of migration 2."""
    return store.connect(_db(tmp_path, name), migrations=store.MIGRATIONS[:1])


def test_v1_file_migrates_to_v2_keeping_every_row(tmp_path):
    path = _db(tmp_path)
    v1 = _v1_store(tmp_path)
    _add(v1)                                                    # gms-recorder
    store.set_card(v1, "gms-recorder", {}, mounts={"gms": "82ddc55"}, now=T1)
    _add(v1, "other-card")
    store.observe_card(v1, "other-card", {"state": "running"}, how="aws describe",
                       incarnation="i-1", now=T2)
    tables = ("card", "mount", "incarnation", "change_log")
    before = {table: _count(v1, table) for table in tables}
    v1.close()

    con = store.connect(path)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 3
        assert {table: _count(con, table) for table in tables} == before
        for name in ("gms-recorder", "other-card"):
            card = store.get_card(con, name)
            assert card["allow_run"] == "yes"
            assert card["watch_process"] is None
            assert card["watch_path"] is None
    finally:
        con.close()

    check = sqlite3.connect(str(path.with_name("ops.db.bak-v1")))
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        check.close()


def test_migration_2_tables_have_the_documented_columns(tmp_path):
    con = _store(tmp_path)
    expected = {
        "proposal": ["id", "kind", "body", "created_at", "expires_at", "applied_at"],
        "sync_run": ["account", "region", "at", "proposal_id", "calls", "denied"],
        "untracked": ["provider_id", "provider", "account", "region", "size", "state",
                      "dollars_per_day", "seen_at"],
        "drift": ["card", "field", "cloud_value", "card_value", "seen_at"],
    }
    for table, columns in expected.items():
        actual = [row[1] for row in con.execute("PRAGMA table_info(%s)" % table)]
        assert actual == columns, (table, actual)


def test_v2_file_migrates_to_v3_with_a_bak_v2(tmp_path):
    """OPS-8: a v2 file gains the six probe columns, keeps every row, backs up as v2."""
    path = _db(tmp_path)
    v2 = store.connect(path, migrations=store.MIGRATIONS[:2])
    _add(v2)                                                    # gms-recorder
    store.set_card(v2, "gms-recorder", {}, mounts={"gms": "82ddc55"}, now=T1)
    store.observe_card(v2, "gms-recorder", {"state": "running", "address": "10.0.0.4"},
                       how="aws describe", incarnation="i-1", now=T2)
    tables = ("card", "mount", "incarnation", "change_log")
    before = {table: _count(v2, table) for table in tables}
    assert v2.execute("PRAGMA user_version").fetchone()[0] == 2
    v2.close()

    con = store.connect(path)
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 3
        assert {table: _count(con, table) for table in tables} == before
        card = store.get_card(con, "gms-recorder")
        assert card["address"] == "10.0.0.4"
        for field in ("uptime_s", "process_alive", "newest_file_age_s",
                      "watch_free_gb", "liveness", "services"):
            assert card[field] is None, field
    finally:
        con.close()

    backup = path.with_name("ops.db.bak-v2")
    assert backup.exists()
    check = sqlite3.connect(str(backup))
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 2
        assert check.execute("SELECT count(*) FROM card").fetchone()[0] == 1
        columns = {row[1] for row in check.execute("PRAGMA table_info(card)")}
        assert "liveness" not in columns
    finally:
        check.close()


def test_migration_3_adds_the_six_probe_columns(tmp_path):
    con = _store(tmp_path)
    columns = [row[1] for row in con.execute("PRAGMA table_info(card)")]
    assert columns[-6:] == [
        "uptime_s", "process_alive", "newest_file_age_s", "watch_free_gb",
        "liveness", "services",
    ]
    assert store.MIGRATIONS[2][0] == 3
    assert store.MIGRATIONS[2][1] == "v0.2.0: liveness, uptime and services"
    assert store.LATEST_VERSION == 3


# --- the new declared fields flow through the v0.1.0 write verbs -------------

def test_new_declared_fields_flow_through_add_set_log(tmp_path):
    con = _store(tmp_path)
    store.add_card(con, "watch-card", dict(
        BASE, watch_process="python3 -m collector", watch_path="/data/out", allow_run="no",
    ), now=NOW)

    card = store.get_card(con, "watch-card")
    assert card["watch_process"] == "python3 -m collector"
    assert card["watch_path"] == "/data/out"
    assert card["allow_run"] == "no"

    add_rows = [row for row in store.get_log(con, "watch-card") if row["kind"] == "add"]
    assert len(add_rows) == len(BASE) + 3
    new_rows = [
        row for row in add_rows
        if row["field"] in ("watch_process", "watch_path", "allow_run")
    ]
    assert len(new_rows) == 3
    assert all(row["old"] is None for row in new_rows)

    changes = store.set_card(con, "watch-card", {"allow_run": "yes"}, now=T1)
    assert changes == [{"field": "allow_run", "old": "no", "new": "yes"}]
    set_rows = [row for row in store.get_log(con, "watch-card") if row["kind"] == "set"]
    assert len(set_rows) == 1
    assert (set_rows[0]["field"], set_rows[0]["old"], set_rows[0]["new"]) == (
        "allow_run", "no", "yes",
    )

    before = _count(con, "change_log")
    assert store.set_card(con, "watch-card", {"allow_run": "yes"}, now=T2) == []
    assert _count(con, "change_log") == before


def test_new_declared_fields_are_refused_when_wrong(tmp_path):
    con = _store(tmp_path)
    _add(con)
    before_card = store.get_card(con, "gms-recorder")
    before_log = _count(con, "change_log")

    cases = (
        ({"watch_path": "relative/dir"}, "format"),
        ({"watch_process": "a\nb"}, "format"),
        ({"allow_run": "maybe"}, "enum"),
        ({"allow_run": ""}, "missing"),
    )
    for fields, rule in cases:
        with pytest.raises(model.Refused) as excinfo:
            store.set_card(con, "gms-recorder", fields, now=T1)
        assert excinfo.value.rule == rule, (fields, excinfo.value.message)
        assert store.get_card(con, "gms-recorder") == before_card
        assert _count(con, "change_log") == before_log


def test_observe_cannot_write_the_new_declared_fields(tmp_path):
    con = _store(tmp_path)
    _add(con)
    before_log = _count(con, "change_log")

    with pytest.raises(model.Refused) as excinfo:
        store.observe_card(con, "gms-recorder", {"allow_run": "no"}, how="x")
    assert excinfo.value.rule == "wrong_verb"
    assert excinfo.value.verb == "set"
    assert store.get_card(con, "gms-recorder")["allow_run"] == "yes"
    assert _count(con, "change_log") == before_log


# --- proposals ----------------------------------------------------------------

def test_put_proposal_stores_canonical_body_and_expiry(tmp_path):
    con = _store(tmp_path)
    row = store.put_proposal(con, "sync", {"b": 1, "a": [2]}, proposal_id="abc123def4", now=NOW)
    assert (row["id"], row["kind"]) == ("abc123def4", "sync")
    assert row["body"] == {"b": 1, "a": [2]}
    assert row["created_at"] == NOW
    assert row["expires_at"] == EXPIRY
    assert row["applied_at"] is None

    stored = con.execute(
        "SELECT body FROM proposal WHERE id = ?", ("abc123def4",)
    ).fetchone()[0]
    assert stored == '{"a":[2],"b":1}'


def test_put_proposal_same_id_refreshes_but_keeps_applied_at(tmp_path):
    con = _store(tmp_path)
    store.put_proposal(con, "start", {"x": 1}, proposal_id="p1", now=NOW)
    applied = store.mark_proposal_applied(con, "p1", now=NOW)
    assert applied["applied_at"] == NOW

    row = store.put_proposal(con, "start", {"x": 2}, proposal_id="p1", now=EARLY)
    assert row["created_at"] == EARLY
    assert row["expires_at"] == "2026-11-27T10:25:00Z"
    assert row["body"] == {"x": 2}
    assert row["applied_at"] == NOW
    assert _count(con, "proposal") == 1


def test_put_proposal_rejects_unknown_kind(tmp_path):
    con = _store(tmp_path)
    with pytest.raises(model.Refused) as excinfo:
        store.put_proposal(con, "deploy", {"x": 1}, proposal_id="p1", now=NOW)
    assert excinfo.value.rule == "enum"
    assert "sync, start, stop" in str(excinfo.value)
    assert _count(con, "proposal") == 0


def test_mark_proposal_applied_rules(tmp_path):
    con = _store(tmp_path)
    with pytest.raises(model.Refused) as excinfo:
        store.mark_proposal_applied(con, "nope", now=NOW)
    assert excinfo.value.rule == "unknown_proposal"

    store.put_proposal(con, "stop", {"z": 0}, proposal_id="p1", now=NOW)
    with pytest.raises(model.Refused) as excinfo:
        store.mark_proposal_applied(con, "p1", now=EXPIRY)
    assert excinfo.value.rule == "expired"
    assert store.get_proposal(con, "p1")["applied_at"] is None

    row = store.mark_proposal_applied(con, "p1", now=EARLY)
    assert row["applied_at"] == EARLY

    with pytest.raises(model.Refused) as excinfo:
        store.mark_proposal_applied(con, "p1", now="2026-11-27T10:11:00Z")
    assert excinfo.value.rule == "applied"
    assert store.get_proposal(con, "p1")["applied_at"] == EARLY
    assert store.get_proposal(con, "absent") is None


# --- sync_run, untracked, drift ----------------------------------------------

def test_sync_run_upserts_per_scope(tmp_path):
    con = _store(tmp_path)
    store.put_sync_run(con, "prod", "eu-west-1", proposal_id="p1", calls=7, denied=1, now=NOW)
    store.put_sync_run(con, "prod", "us-east-1", proposal_id="p2", calls=3, denied=0, now=NOW)
    store.put_sync_run(con, "prod", "eu-west-1", proposal_id="p3", calls=9, denied=2, now=T1)

    rows = store.get_sync_runs(con)
    assert [(row["account"], row["region"]) for row in rows] == [
        ("prod", "eu-west-1"), ("prod", "us-east-1"),
    ]
    assert len(rows) == 2
    first = rows[0]
    assert (first["at"], first["proposal_id"], first["calls"], first["denied"]) == (
        T1, "p3", 9, 2,
    )
    assert (rows[1]["at"], rows[1]["calls"], rows[1]["denied"]) == (NOW, 3, 0)


def test_replace_untracked_replaces_only_its_scope(tmp_path):
    con = _store(tmp_path)
    rows_a = [
        {"provider_id": "i-1", "provider": "aws", "size": "t3.micro", "state": "running",
         "dollars_per_day": 0.5},
        {"provider_id": "i-2", "provider": "aws", "size": None, "state": "stopped",
         "dollars_per_day": None},
    ]
    rows_b = [{"provider_id": "d-1", "provider": "digitalocean", "size": "s-1vcpu-1gb",
               "state": "running", "dollars_per_day": 0.25}]
    assert store.replace_untracked(con, "prod", "eu-west-1", rows_a, now=NOW) == 2
    assert store.replace_untracked(con, "do", "sgp1", rows_b, now=NOW) == 1

    assert store.replace_untracked(con, "prod", "eu-west-1", [rows_a[0]], now=T1) == 1
    listed = store.list_untracked(con)
    assert len(listed) == 2
    assert [(row["provider"], row["provider_id"]) for row in listed] == [
        ("aws", "i-1"), ("digitalocean", "d-1"),
    ]
    assert listed[0]["seen_at"] == T1 and listed[0]["dollars_per_day"] == 0.5
    assert (listed[1]["account"], listed[1]["region"]) == ("do", "sgp1")

    before = store.list_untracked(con)
    with pytest.raises(model.Refused) as excinfo:
        store.replace_untracked(
            con, "prod", "eu-west-1",
            [{"provider_id": "i-9", "provider": "aws", "dollars_per_day": 1.0}],
            now=T2,
        )
    assert excinfo.value.rule == "missing"
    assert excinfo.value.field == "state"
    assert store.list_untracked(con) == before


def test_replace_drift_scopes_by_card_account_and_region(tmp_path):
    con = _store(tmp_path)
    store.add_card(con, "c1-card", {"type": "ec2", "account": "x", "region": "eu"}, now=NOW)
    store.add_card(con, "c2-card", {"type": "ec2", "account": "x", "region": "us"}, now=NOW)

    assert store.replace_drift(con, "x", "eu", [
        {"card": "c1-card", "field": "state", "cloud_value": "stopped", "card_value": "running"},
    ], now=NOW) == 1
    assert store.replace_drift(con, "x", "us", [
        {"card": "c2-card", "field": "size_slug", "cloud_value": "t3.small",
         "card_value": "t3.micro"},
    ], now=NOW) == 1
    assert [row["card"] for row in store.list_drift(con)] == ["c1-card", "c2-card"]

    assert store.replace_drift(con, "x", "eu", [], now=T1) == 0
    assert [row["card"] for row in store.list_drift(con)] == ["c2-card"]

    before = store.list_drift(con)
    with pytest.raises(model.Refused) as excinfo:
        store.replace_drift(con, "x", "eu", [
            {"card": "c2-card", "field": "state", "cloud_value": "a", "card_value": "b"},
        ], now=T2)
    assert excinfo.value.rule == "unknown_card"
    assert store.list_drift(con) == before


# --- run log ------------------------------------------------------------------

def test_log_run_appends_one_run_row(tmp_path):
    con = _store(tmp_path)
    _add(con)
    before_card = store.get_card(con, "gms-recorder")
    before_log = _count(con, "change_log")

    row_id = store.log_run(con, "gms-recorder", "df -h  ", actor="agent", now=T1)
    assert _count(con, "change_log") == before_log + 1
    row = store.get_log(con, "gms-recorder", limit=1)[0]
    assert row["id"] == row_id
    assert (row["kind"], row["field"], row["actor"], row["at"]) == ("run", "run", "agent", T1)
    assert row["new"] == "df -h  "
    assert row["old"] is None and row["note"] is None
    assert store.get_card(con, "gms-recorder") == before_card

    for blank in (None, "", "   "):
        with pytest.raises(model.Refused) as excinfo:
            store.log_run(con, "gms-recorder", blank, now=T2)
        assert excinfo.value.rule == "missing"
        assert excinfo.value.field == "command"
    with pytest.raises(model.Refused) as excinfo:
        store.log_run(con, "absent-card", "ls", now=T2)
    assert excinfo.value.rule == "unknown_card"
    assert _count(con, "change_log") == before_log + 1


def test_new_writes_take_the_write_lock_first(tmp_path):
    con = _store(tmp_path)
    _add(con, "lock-one")
    _add(con, "lock-two")
    calls = [
        ("put_proposal", lambda c: store.put_proposal(
            c, "sync", {"a": 1}, proposal_id="p1", now=NOW)),
        ("put_sync_run", lambda c: store.put_sync_run(
            c, "prod", "eu-west-1", proposal_id="p1", calls=1, denied=0, now=NOW)),
        ("replace_untracked", lambda c: store.replace_untracked(
            c, "prod", "eu-central-1",
            [{"provider_id": "i-1", "provider": "aws", "state": "running"}], now=NOW)),
        ("replace_drift", lambda c: store.replace_drift(
            c, "prod", "ap-southeast-1",
            [{"card": "lock-one", "field": "state", "cloud_value": "a", "card_value": "b"}],
            now=NOW)),
        ("log_run", lambda c: store.log_run(c, "lock-one", "ls", now=NOW)),
    ]
    for label, call in calls:
        statements = []
        con.set_trace_callback(statements.append)
        try:
            call(con)
        finally:
            con.set_trace_callback(None)
        assert statements, label
        index = _first_begin_immediate(statements)
        assert index == 0, "%s: first statement is not BEGIN IMMEDIATE: %r" % (
            label, statements[:5]
        )
        reads_before = [
            statement for statement in statements[:index]
            if " ".join(str(statement).split()).upper().startswith("SELECT")
        ]
        assert reads_before == [], (label, reads_before)


def test_new_tables_survive_a_refusal_atomically(tmp_path):
    con = _store(tmp_path)
    _add(con)
    with pytest.raises(model.Refused) as excinfo:
        store.replace_drift(con, "prod", "ap-southeast-1", [
            {"card": "absent-card", "field": "state", "cloud_value": "a", "card_value": "b"},
        ], now=NOW)
    assert excinfo.value.rule == "unknown_card"
    assert con.in_transaction is False
    assert store.list_drift(con) == []

    store.put_sync_run(con, "prod", "ap-southeast-1", proposal_id="p1", calls=1, denied=0,
                       now=NOW)
    assert len(store.get_sync_runs(con)) == 1


# --- OPS-5: apply_sync ---------------------------------------------------------

SCOPE = {"provider": "aws", "account": "prod", "region": "ap-southeast-1",
         "ok": True, "calls": 2, "denied": 0}
HOW = "sync prod/ap-southeast-1 sync1"
APPLY_AT = "2026-11-27T11:05:00Z"
SYNC_EXPIRY = "2026-11-27T11:15:00Z"


def _sync_change(kind, field, old, new, card=None, provider_id=None, **extra):
    row = {
        "kind": kind, "card": card, "provider": "aws", "account": "prod",
        "region": "ap-southeast-1", "provider_id": provider_id, "field": field,
        "old": old, "new": new, "detail": None,
    }
    row.update(extra)
    return row


def _sync_card(con):
    _add(con, "sync-card", region="ap-southeast-1")
    store.observe_card(
        con, "sync-card", {"state": "running", "address": "1.1.1.1", "size_slug": "t3.micro"},
        how="seed", incarnation="i-1", now=NOW,
    )


def _sync_proposal(con, scopes=(SCOPE,)):
    return store.put_proposal(con, "sync", {
        "targets": [{"provider": "aws", "account": "prod"}], "region": None,
        "scopes": list(scopes), "calls": 2, "denied": 0, "changes": [],
    }, proposal_id="sync1", now=T1)


def test_apply_sync_writes_exactly_the_proposal(tmp_path):
    con = _store(tmp_path)
    _sync_card(con)
    _sync_proposal(con)
    changes = [
        _sync_change("observe", "address", "1.1.1.1", "2.2.2.2", card="sync-card",
                     provider_id="i-1"),
        _sync_change("new-incarnation", "incarnation", "i-1", "i-2", card="sync-card",
                     provider_id="i-2"),
        _sync_change("untracked", "untracked", None, "running", provider_id="i-9",
                     size="t3.nano"),
        _sync_change("drift", "state", "running", "stopped", card="sync-card",
                     provider_id="i-1"),
    ]
    matched = [{"card": "sync-card", "account": "prod", "region": "ap-southeast-1"}]
    counts = store.apply_sync(con, "sync1", changes, matched, [SCOPE], now=APPLY_AT)
    assert counts == {"observe": 1, "new_incarnation": 1, "untracked": 1, "drift": 1}

    card = store.get_card(con, "sync-card")
    assert (card["address"], card["state"], card["purpose"]) == (
        "2.2.2.2", "running", "record",
    )                                            # drift and declared fields are untouched
    assert (card["last_observed_at"], card["last_observed_how"]) == (APPLY_AT, HOW)
    assert [(row["n"], row["provider_id"], row["ended_at"], row["last_address"])
            for row in store.get_incarnations(con, "sync-card")] == [
        (1, "i-1", APPLY_AT, "1.1.1.1"), (2, "i-2", None, None),
    ]
    rows = list(reversed([row for row in store.get_log(con, "sync-card", limit=1000)
                          if row["actor"] == "sync"]))
    assert [(row["field"], row["kind"], row["note"]) for row in rows] == [
        ("incarnation", "observe", HOW), ("incarnation", "observe", HOW),
        ("address", "observe", HOW),
    ]
    assert [row["new"] for row in rows] == [None, "i-2", "2.2.2.2"]
    assert all(row["kind"] == "observe" for row in rows)
    untracked = store.list_untracked(con)
    assert [(row["provider_id"], row["size"], row["state"], row["dollars_per_day"],
             row["seen_at"]) for row in untracked] == [("i-9", "t3.nano", "running", None, APPLY_AT)]
    assert [(row["card"], row["field"], row["cloud_value"], row["card_value"])
            for row in store.list_drift(con)] == [("sync-card", "state", "stopped", "running")]
    assert [(row["at"], row["proposal_id"], row["calls"], row["denied"])
            for row in store.get_sync_runs(con)] == [(APPLY_AT, "sync1", 2, 0)]
    assert store.get_proposal(con, "sync1")["applied_at"] == APPLY_AT
    con.close()


def test_apply_sync_stale_old_rolls_everything_back(tmp_path):
    con = _store(tmp_path)
    _sync_card(con)
    _sync_proposal(con)
    before_card = store.get_card(con, "sync-card")
    before_log = _count(con, "change_log")
    changes = [
        _sync_change("observe", "address", "1.1.1.1", "2.2.2.2", card="sync-card",
                     provider_id="i-1"),
        _sync_change("observe", "cpu_count", 99, 4, card="sync-card", provider_id="i-1"),
        _sync_change("untracked", "untracked", None, "running", provider_id="i-9"),
    ]
    with pytest.raises(model.Refused) as excinfo:
        store.apply_sync(con, "sync1", changes, [], [SCOPE], now=APPLY_AT)
    assert excinfo.value.rule == "stale"
    assert con.in_transaction is False
    assert store.get_card(con, "sync-card") == before_card
    assert _count(con, "change_log") == before_log
    assert store.list_untracked(con) == [] and store.list_drift(con) == []
    assert store.get_sync_runs(con) == []
    assert store.get_proposal(con, "sync1")["applied_at"] is None


def test_apply_sync_proposal_rules_and_lock(tmp_path):
    con = _store(tmp_path)
    _sync_card(con)
    with pytest.raises(model.Refused) as excinfo:
        store.apply_sync(con, "nope", [], [], [], now=APPLY_AT)
    assert excinfo.value.rule == "unknown_proposal"

    _sync_proposal(con)
    statements = []
    con.set_trace_callback(statements.append)
    try:
        with pytest.raises(model.Refused) as excinfo:
            store.apply_sync(con, "sync1", [], [], [], now=SYNC_EXPIRY)
    finally:
        con.set_trace_callback(None)
    assert excinfo.value.rule == "expired"
    assert _first_begin_immediate(statements) == 0
    assert store.get_proposal(con, "sync1")["applied_at"] is None

    assert store.apply_sync(con, "sync1", [], [], [], now=T1) == {
        "observe": 0, "new_incarnation": 0, "untracked": 0, "drift": 0,
    }
    with pytest.raises(model.Refused) as excinfo:
        store.apply_sync(con, "sync1", [], [], [], now=APPLY_AT)
    assert excinfo.value.rule == "applied"
    con.close()


def test_apply_sync_refuses_declared_fields_and_failed_scopes(tmp_path):
    con = _store(tmp_path)
    _sync_card(con)
    _sync_proposal(con)
    before_log = _count(con, "change_log")
    with pytest.raises(model.Refused) as excinfo:
        store.apply_sync(con, "sync1", [
            _sync_change("observe", "purpose", "record", "stolen", card="sync-card"),
        ], [], [SCOPE], now=APPLY_AT)
    assert excinfo.value.rule == "wrong_verb"
    assert _count(con, "change_log") == before_log

    # A scope that failed its list call writes nothing and keeps the old findings.
    store.replace_untracked(con, "prod", "ap-southeast-1", [
        {"provider_id": "i-8", "provider": "aws", "state": "running"},
    ], now=NOW)
    store.replace_drift(con, "prod", "ap-southeast-1", [
        {"card": "sync-card", "field": "size_slug", "cloud_value": "x", "card_value": "y"},
    ], now=NOW)
    failed = dict(SCOPE, ok=False)
    counts = store.apply_sync(con, "sync1", [
        _sync_change("untracked", "untracked", None, "running", provider_id="i-9"),
        _sync_change("drift", "state", "running", "stopped", card="sync-card"),
    ], [], [failed], now=APPLY_AT)
    assert counts == {"observe": 0, "new_incarnation": 0, "untracked": 0, "drift": 0}
    assert [row["provider_id"] for row in store.list_untracked(con)] == ["i-8"]
    assert [row["field"] for row in store.list_drift(con)] == ["size_slug"]
    assert store.get_sync_runs(con) == []
    con.close()
