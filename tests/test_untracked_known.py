"""OPS-33: a read-side filter hides untracked rows already given an incarnation.

`adopt` never writes the untracked table, so its row survives until the next sync.
Every reader that SHOWS or COUNTS untracked instances must hide rows whose id is
already an incarnation (open OR ended), the same definition the syncer uses.
`adopt` itself keeps the unfiltered read so a second adopt is still refused
`already_adopted` instead of `not_untracked`.

Every test uses a throwaway HERMES_HOME and a tmp_path db: no process, no socket,
no real ~/.hermes store.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

import cli
import store

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "dashboard" / "plugin_api.py"
INIT_FILE = ROOT / "__init__.py"

NOW = "2026-11-29T05:00:00Z"
SEEN = "2026-11-29T04:47:00Z"
ACCOUNT = "kevin"
REGION = "ap-southeast-1"
PID = "i-080a123"
OTHER = "i-other"
SIZE = "t3.nano"


def _home(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


def _run(argv, db, *, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=False, env={})


def _row(provider_id, *, state="running"):
    return {
        "provider_id": provider_id, "provider": "aws", "size": SIZE,
        "state": state, "dollars_per_day": None,
    }


def _seed(db, ids=(PID,), *, account=ACCOUNT, region=REGION):
    """One sync run (so `list` prints sync info) plus the untracked rows."""
    con = store.connect(db)
    try:
        store.put_sync_run(con, account, region, proposal_id="p-1", calls=2, denied=0,
                           now=SEEN)
        store.replace_untracked(con, account, region, [_row(pid) for pid in ids], now=SEEN)
    finally:
        con.close()


def _ids(db, *, hide_known=None):
    con = store.connect(db)
    try:
        if hide_known is None:
            rows = store.list_untracked(con)
        else:
            rows = store.list_untracked(con, hide_known=hide_known)
    finally:
        con.close()
    return [row["provider_id"] for row in rows]


def _load_api():
    name = "ops_plugin_api_untracked_known_under_test"
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_plugin():
    name = "ops_plugin_guidance_untracked_known_under_test"
    spec = importlib.util.spec_from_file_location(
        name, INIT_FILE, submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _adopted(db, name="adopted-one"):
    rc, out, err = _run(["adopt", PID, name, "--actor", "kevin"], db)
    assert (rc, err) == (0, ""), err
    return out


# --- the three readers after adopt, with no new sync -----------------------------

def test_list_sync_count_hides_adopted_instance(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    db = store.db_path()
    _seed(db)
    assert _ids(db) == [PID]
    _adopted(db)

    rc, out, err = _run(["list", "--json"], db)
    assert (rc, err) == (0, "")
    payload = json.loads(out)
    assert payload["sync"]["untracked"] == 0


def test_page_api_rows_and_count_hide_adopted_instance(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    _home(tmp_path, monkeypatch)
    db = store.db_path()
    _seed(db)
    _adopted(db)

    api = _load_api()
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/ops")
    body = TestClient(app).get("/api/plugins/ops/cards").json()
    assert body["untracked"] == []
    assert body["summary"]["untracked"] == 0


def test_hint_count_hides_adopted_instance(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    db = store.db_path()
    _seed(db)
    _adopted(db)

    text = _load_plugin()._prompt_section()
    assert "(1 live)" in text          # the hint really rendered
    assert "untracked" not in text


def test_stored_table_still_holds_the_adopted_row(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    db = store.db_path()
    _seed(db)
    _adopted(db)
    assert _ids(db) == [PID]           # unfiltered: adopt never deletes the row


# --- syncer parity: every incarnation, open or ended -----------------------------

def test_ended_incarnation_hides_the_row(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    db = store.db_path()
    con = store.connect(db)
    try:
        store.add_card(con, "retired-one", {
            "type": "ec2", "account": ACCOUNT, "region": REGION,
        }, now=SEEN)
        store.observe_card(con, "retired-one", {"state": "running"},
                           how="seed", incarnation=PID, now=SEEN)
        store.observe_card(con, "retired-one", {"state": "destroyed"},
                           how="seed", now=NOW)
        incs = store.get_incarnations(con, "retired-one")
        assert len(incs) == 1 and incs[0]["ended_at"] is not None
        store.put_sync_run(con, ACCOUNT, REGION, proposal_id="p-1", calls=2, denied=0,
                           now=SEEN)
        store.replace_untracked(con, ACCOUNT, REGION, [_row(PID)], now=SEEN)
    finally:
        con.close()

    assert _ids(db) == [PID]                       # unfiltered still shows it
    assert _ids(db, hide_known=True) == []         # syncer parity hides ended ids
    text = _load_plugin()._prompt_section()         # a destroyed card gives no hint
    assert text == "" or "untracked" not in text


def test_unknown_id_still_shown_counted_and_adoptable(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    db = store.db_path()
    _seed(db, ids=(OTHER,))
    assert _ids(db, hide_known=True) == [OTHER]

    rc, out, err = _run(["list", "--json"], db)
    assert (rc, err) == (0, "")
    assert json.loads(out)["sync"]["untracked"] == 1

    rc, out, err = _run(["adopt", OTHER, "fresh-one"], db)
    assert (rc, err) == (0, ""), err


# --- adopt stays unfiltered, and the default never changes ----------------------

def test_second_adopt_refused_already_adopted(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    db = store.db_path()
    _seed(db)
    _adopted(db, "first-name")

    rc, out, err = _run(["adopt", PID, "second-name", "--json"], db)
    assert rc == 1 and err == ""
    assert json.loads(out)["rule"] == "already_adopted"
    assert _ids(db) == [PID]


def test_default_hide_known_false_returns_todays_rows(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    db = store.db_path()
    _seed(db)
    _adopted(db)
    con = store.connect(db)
    try:
        store.replace_untracked(con, ACCOUNT, REGION,
                                [_row(PID), _row(OTHER)], now=SEEN)
    finally:
        con.close()

    expected = [PID, OTHER]
    assert _ids(db) == expected
    assert _ids(db, hide_known=False) == expected
    assert _ids(db, hide_known=True) == [OTHER]
