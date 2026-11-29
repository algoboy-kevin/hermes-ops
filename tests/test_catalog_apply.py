"""OPS-32: `hermes ops catalog apply NAME` fills an existing card from the catalog.

All cases drive the public cli.run surface on a throwaway HERMES_HOME/db with a
user catalog file; conftest.py bombs any real process. Helpers are copied from
tests/test_catalog.py (no cross-test imports).
"""

from __future__ import annotations

import json

import pytest

import cli
import store

NOW = "2026-11-29T12:00:00Z"
TODAY = "2026-11-29"
REGION = "ap-northeast-1"
OTHER_REGION = "eu-west-1"
SPEC = "t4g.large"
PID = "i-0abc123"
PRICE = {"hour": 0.0864, "day": 2.0736, "stopped_day": None,
         "source": "AWS price list", "date": "2026-11-24"}
HOW = "catalog:t4g.large@2026-11-29"
NOTE = "rates from catalog t4g.large %s 2026-11-29" % REGION


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _spec(region=REGION, price=PRICE):
    return {"provider": "aws", "arch": "arm64", "vcpu": 2, "ram_mb": 8192,
            "disk_gb": None, "date": TODAY,
            "prices": {} if price is None else {region: price}}


def _catalog_file(home, specs=None, *, raw=None):
    path = home / "ops" / "catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    else:
        path.write_text(json.dumps({"version": 1,
                                    "specs": {} if specs is None else specs}),
                        encoding="utf-8")
    return path


def _run(argv, home, *, db=None):
    target = db if db is not None else home / "ops.db"
    return cli.run(list(argv), db=target, now=NOW, tty=False, env={})


def _card(db, name="box-one", *, size=SPEC, **observed):
    con = store.connect(db)
    try:
        store.add_card(con, name, {"type": "ec2", "account": "kevin",
                                   "region": REGION}, now=NOW)
        fields = {"state": "running", "size_slug": size}
        fields.update(observed)
        store.observe_card(con, name, fields, how="seed", incarnation=PID, now=NOW)
    finally:
        con.close()


def _row(db, name="box-one"):
    con = store.connect(db)
    try:
        return store.get_card(con, name)
    finally:
        con.close()


def _log(db, name="box-one"):
    con = store.connect(db)
    try:
        return store.get_log(con, name, limit=1000)
    finally:
        con.close()


# --- the live shape ---------------------------------------------------------------

def test_apply_fills_a_live_card_from_the_catalog(home):
    _catalog_file(home, {SPEC: _spec()})
    db = home / "ops.db"
    _card(db, cpu_count=2)
    rc, out, err = _run(["catalog", "apply", "box-one", "--actor", "kevin"],
                        home, db=db)
    assert (rc, err) == (0, ""), err
    card = _row(db)
    assert card["cpu_count"] == 2                 # already there, untouched
    assert card["ram_mb"] == 8192
    assert card["running_rate"] == 2.0736
    assert card["rate_source"] == "catalog"
    assert card["stopped_rate"] is None
    assert card["last_observed_how"] == HOW
    rows = _log(db)
    assert any(r["kind"] == "observe" and r["note"] == HOW for r in rows)
    assert any(r["kind"] == "set" and r["note"] == NOTE for r in rows)
    rc, out, err = _run(["list"], home, db=db)
    assert (rc, err) == (0, "")
    assert "0 unpriced" in out


def test_apply_with_no_price_for_the_cards_region_fills_facts_only(home):
    _catalog_file(home, {SPEC: _spec(region=OTHER_REGION, price=PRICE)})
    db = home / "ops.db"
    _card(db, cpu_count=2)
    rc, out, err = _run(["catalog", "apply", "box-one"], home, db=db)
    assert (rc, err) == (0, "")
    card = _row(db)
    assert card["ram_mb"] == 8192
    assert (card["running_rate"], card["stopped_rate"], card["rate_source"]) == (
        None, None, None)


# --- never overwrite, and the empty second apply ----------------------------------

def test_apply_never_overwrites_owner_rate_or_ram(home):
    _catalog_file(home, {SPEC: _spec()})
    db = home / "ops.db"
    _card(db, cpu_count=2, ram_mb=4096)
    con = store.connect(db)
    try:
        store.set_card(con, "box-one", {"running_rate": 99.0,
                                        "rate_source": "manual"}, now=NOW)
    finally:
        con.close()
    rc, out, err = _run(["catalog", "apply", "box-one"], home, db=db)
    assert (rc, err) == (0, "")
    card = _row(db)
    assert card["ram_mb"] == 4096
    assert (card["running_rate"], card["rate_source"]) == (99.0, "manual")


def test_second_apply_is_nothing_to_fill_and_writes_no_row(home):
    _catalog_file(home, {SPEC: _spec()})
    db = home / "ops.db"
    _card(db, cpu_count=2)
    assert _run(["catalog", "apply", "box-one"], home, db=db)[0] == 0
    before = (_row(db), _log(db))
    rc, out, err = _run(["catalog", "apply", "box-one"], home, db=db)
    assert (rc, err) == (0, "")
    assert out.strip() == "nothing to fill"
    assert (_row(db), _log(db)) == before


def test_apply_dry_run_persists_nothing(home):
    _catalog_file(home, {SPEC: _spec()})
    db = home / "ops.db"
    _card(db, cpu_count=2)
    before = (_row(db), _log(db))
    rc, out, err = _run(["catalog", "apply", "box-one", "--dry-run"], home, db=db)
    assert (rc, err) == (0, "")
    assert out.startswith("(dry run) ")
    assert (_row(db), _log(db)) == before


# --- refusals ---------------------------------------------------------------------

@pytest.mark.parametrize("case", ["unknown_card", "no_size", "unknown_spec",
                                  "catalog_file", "destroyed"])
def test_apply_refusals_write_nothing(home, case):
    db = home / "ops.db"
    _catalog_file(home, {SPEC: _spec()})
    if case == "unknown_card":
        argv = ["catalog", "apply", "nope"]
    elif case == "no_size":
        _card(db, size=None)
        argv = ["catalog", "apply", "box-one"]
    elif case == "unknown_spec":
        _card(db, size="s-2vcpu-2gb")
        argv = ["catalog", "apply", "box-one"]
    elif case == "catalog_file":
        _catalog_file(home, raw="{broken")
        _card(db, cpu_count=2)
        argv = ["catalog", "apply", "box-one"]
    else:
        _card(db, cpu_count=2)
        con = store.connect(db)
        try:
            store.observe_card(con, "box-one", {"state": "destroyed"},
                               how="seed", now=NOW)
        finally:
            con.close()
        argv = ["catalog", "apply", "box-one"]
    before = _log(db)
    rc, out, err = _run(argv + ["--json"], home, db=db)
    assert rc == 1 and err == ""
    expected = {"unknown_card": "unknown_card", "no_size": "unknown_spec",
                "unknown_spec": "unknown_spec", "catalog_file": "catalog_file",
                "destroyed": "state"}[case]
    payload = json.loads(out)
    assert payload["rule"] == expected
    if expected == "unknown_spec":
        assert "try: hermes ops catalog list" in payload["error"]
    assert _log(db) == before


# --- output contract --------------------------------------------------------------

def test_apply_json_shape_on_fill_and_nothing_to_fill(home):
    _catalog_file(home, {SPEC: _spec()})
    db = home / "ops.db"
    _card(db, cpu_count=2)
    rc, out, err = _run(["catalog", "apply", "box-one", "--json"], home, db=db)
    assert (rc, err) == (0, "")
    payload = json.loads(out)
    assert frozenset(payload) == {"ok", "exit", "dry_run", "card", "changes"}
    assert payload["card"] == "box-one" and payload["dry_run"] is False
    assert payload["changes"]
    rc, out, err = _run(["catalog", "apply", "box-one", "--json"], home, db=db)
    payload = json.loads(out)
    assert frozenset(payload) == {"ok", "exit", "dry_run", "card", "changes", "filled"}
    assert payload["filled"] == [] and payload["changes"] == []
