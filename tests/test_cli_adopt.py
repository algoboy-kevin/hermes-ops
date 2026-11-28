"""OPS-6: `adopt` turns a row of the last untracked list into one card.

The public surface only: `cli.run([...], db=..., now=<fixed stamp>, tty=False,
env={})` parses argv, dispatches and returns (exit code, stdout, stderr). The
store is always a tmp_path db; conftest.py's autouse fixtures keep every test
away from a process, a socket and the real ~/.hermes store.
"""

from __future__ import annotations

import json
from typing import Optional

import cli
import store

NOW = "2026-11-28T09:00:00Z"
SEEN = "2026-11-28T08:30:00Z"
AWS_ID = "i-0abc123"
DO_ID = "987654321"
ACCOUNT = "kevin"
REGION = "ap-southeast-1"
NAME = "vm-peer"

MISSING = ["purpose", "key_pointer", "running_rate", "stopped_rate"]


def _run(argv, db, *, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=False, env={})


def _seed_untracked(db, *, provider="aws", provider_id=AWS_ID,
                    size: Optional[str] = "s-2vcpu-2gb",
                    state="running", account=ACCOUNT, region=REGION, rate=None):
    con = store.connect(db)
    try:
        store.replace_untracked(con, account, region, [{
            "provider_id": provider_id, "provider": provider, "size": size,
            "state": state, "dollars_per_day": rate,
        }], now=SEEN)
    finally:
        con.close()


def _read(db):
    con = store.connect(db)
    try:
        return {
            "cards": store.list_cards(con, include_destroyed=True),
            "untracked": store.list_untracked(con),
            "log": store.get_log(con),
        }
    finally:
        con.close()


def _success_lines(name=NAME, provider_id=AWS_ID, size: Optional[str] = "s-2vcpu-2gb",
                   state="running", dry_run=False, missing=MISSING):
    prefix = "(dry run) " if dry_run else ""
    lines = [
        prefix + "adopt %s: created (drafted)" % name,
        prefix + "observed  state=%s  size=%s  incarnation=%s"
        % (state, size if size is not None else "-", provider_id),
    ]
    lines += [prefix + "missing  " + field for field in (missing or ["none"])]
    lines.append(prefix + "next: hermes ops set %s FIELD=VALUE ..." % name)
    return lines


# --- happy path ------------------------------------------------------------------

def test_adopt_text_creates_one_card_from_the_untracked_row(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    before = _read(path)

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--actor", "kevin",
                         "--note", "seen by sync"], path)
    assert (rc, err) == (0, "")
    assert out.splitlines() == _success_lines()

    after = _read(path)
    assert len(after["cards"]) == 1
    card = after["cards"][0]
    assert card["name"] == NAME
    assert (card["type"], card["account"], card["region"]) == ("ec2", ACCOUNT, REGION)
    assert card["state"] == "running"          # observed from the untracked row
    assert (card["size_slug"], card["address"], card["cpu_count"]) == (
        "s-2vcpu-2gb", None, None,
    )
    assert (card["running_rate"], card["stopped_rate"], card["rate_source"]) == (
        None, None, None,
    )
    assert card["last_observed_how"] == "adopt " + AWS_ID

    con = store.connect(path)
    try:
        incs = store.get_incarnations(con, NAME)
    finally:
        con.close()
    assert len(incs) == 1
    assert (incs[0]["provider_id"], incs[0]["ended_at"]) == (AWS_ID, None)
    assert incs[0]["started_at"] == NOW

    assert after["untracked"] == before["untracked"]
    assert {row["field"] for row in after["log"]} == {
        "type", "account", "region", "incarnation", "state", "size_slug",
    }
    assert any(row["field"] == "state" and (row["old"], row["new"]) == ("drafted", "running")
               for row in after["log"])
    assert all(row["actor"] == "kevin" for row in after["log"])
    add_rows = [row for row in after["log"] if row["kind"] == "add"]
    assert len(add_rows) == 3
    assert all(row["note"] == "seen by sync" for row in add_rows)
    assert all(row["note"] == "adopt " + AWS_ID for row in after["log"]
               if row["kind"] == "observe")


def test_adopt_json_contract(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--json"], path)
    assert (rc, err) == (0, "")
    payload = json.loads(out)
    assert payload == {
        "ok": True,
        "exit": 0,
        "dry_run": False,
        "card": NAME,
        "created": True,
        "observed": {
            "state": "running", "size_slug": "s-2vcpu-2gb", "incarnation": AWS_ID,
        },
        "missing": MISSING,
    }


# --- dry run ---------------------------------------------------------------------

def test_adopt_dry_run_writes_nothing(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    before = _read(path)

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--dry-run"], path)
    assert (rc, err) == (0, "")
    assert out.splitlines() == _success_lines(dry_run=True)
    assert _read(path) == before

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--dry-run", "--json"], path)
    assert (rc, err) == (0, "")
    payload = json.loads(out)
    assert payload["dry_run"] is True and payload["created"] is True
    assert payload["missing"] == MISSING
    assert _read(path) == before


# --- refusals --------------------------------------------------------------------

def test_adopt_refuses_an_id_outside_the_last_untracked_list(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    before = _read(path)

    rc, out, err = _run(["adopt", "i-unknown", NAME], path)
    assert (rc, out) == (1, "")
    assert err.startswith("refused: ")
    assert "i-unknown" in err and "hermes ops sync" in err

    rc, out, err = _run(["adopt", "i-unknown", NAME, "--json"], path)
    assert rc == 1 and err == ""
    payload = json.loads(out)
    assert payload == {
        "ok": False, "exit": 1, "rule": "not_untracked", "error": payload["error"],
    }
    assert "i-unknown" in payload["error"] and "hermes ops sync" in payload["error"]
    assert _read(path) == before


def test_adopt_refuses_a_taken_name(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    con = store.connect(path)
    try:
        store.add_card(con, NAME, {
            "type": "ec2", "account": ACCOUNT, "region": REGION,
        }, now=SEEN)
    finally:
        con.close()
    before = _read(path)

    rc, out, err = _run(["adopt", AWS_ID, NAME], path)
    assert (rc, out) == (1, "")
    assert NAME in err and "hermes ops show %s" % NAME in err

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--json"], path)
    assert rc == 1 and err == ""
    payload = json.loads(out)
    assert payload["rule"] == "duplicate" and payload["ok"] is False
    assert "hermes ops show %s" % NAME in payload["error"]
    assert _read(path) == before


def test_adopt_refuses_a_bad_name(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    before = _read(path)

    rc, out, err = _run(["adopt", AWS_ID, "Bad_Name"], path)
    assert (rc, out) == (1, "")
    assert "card name must be" in err

    rc, out, err = _run(["adopt", AWS_ID, "Bad_Name", "--json"], path)
    assert rc == 1 and err == ""
    assert json.loads(out)["rule"] == "name"
    assert _read(path) == before


def test_second_adopt_of_the_same_id_refuses_duplicate_and_keeps_the_row(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    assert _run(["adopt", AWS_ID, NAME], path)[0] == 0

    rc, out, err = _run(["adopt", AWS_ID, NAME], path)
    assert (rc, out) == (1, "")
    rc, out, err = _run(["adopt", AWS_ID, NAME, "--json"], path)
    assert rc == 1 and err == ""
    assert json.loads(out)["rule"] == "duplicate"

    after = _read(path)
    assert len(after["cards"]) == 1
    assert [row["provider_id"] for row in after["untracked"]] == [AWS_ID]


# --- field rules -----------------------------------------------------------------

def test_adopt_missing_fields_are_exactly_the_four_declared_gaps(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)

    rc, out, err = _run(["adopt", AWS_ID, NAME], path)
    assert (rc, err) == (0, "")
    lines = out.splitlines()
    start = lines.index("missing  purpose")
    assert lines[start:start + 4] == ["missing  " + field for field in MISSING]
    assert lines[start + 4] == "next: hermes ops set %s FIELD=VALUE ..." % NAME

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--json"], path)
    assert rc == 1  # the name is taken by the first adopt; use a fresh db for JSON
    other = tmp_path / "other.db"
    _seed_untracked(other)
    rc, out, err = _run(["adopt", AWS_ID, NAME, "--json"], other)
    assert (rc, err) == (0, "")
    assert json.loads(out)["missing"] == MISSING


def test_adopt_digitalocean_row_maps_to_droplet(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path, provider="digitalocean", provider_id=DO_ID,
                    size="s-2vcpu-2gb")

    rc, out, err = _run(["adopt", DO_ID, NAME], path)
    assert (rc, err) == (0, "")
    assert out.splitlines() == _success_lines(provider_id=DO_ID)
    con = store.connect(path)
    try:
        card = store.get_card(con, NAME)
    finally:
        con.close()
    assert card is not None
    assert card["type"] == "droplet"


def test_adopt_stopped_row_is_refused_before_any_write(tmp_path):
    """S3 lists stopped instances as untracked, but drafted -> stopped is illegal.

    Guard the clean refusal (no half-written card) so the PM can decide whether a
    later card should widen the state machine.
    """
    path = tmp_path / "ops.db"
    _seed_untracked(path, state="stopped")
    before = _read(path)

    rc, out, err = _run(["adopt", AWS_ID, NAME], path)
    assert (rc, out) == (1, "")
    assert "cannot move from 'drafted' to 'stopped'" in err
    assert _read(path) == before


def test_adopt_null_size_prints_a_dash(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path, size=None)

    rc, out, err = _run(["adopt", AWS_ID, NAME], path)
    assert (rc, err) == (0, "")
    assert out.splitlines() == _success_lines(size=None)

    other = tmp_path / "other.db"
    _seed_untracked(other, size=None)
    rc, out, err = _run(["adopt", AWS_ID, NAME, "--json"], other)
    assert (rc, err) == (0, "")
    assert json.loads(out)["observed"]["size_slug"] is None


# --- one instance, one card -------------------------------------------------------
#
# The untracked row survives until the next sync of its scope, so a second adopt of
# the same provider id under a DIFFERENT name must be refused here: otherwise two
# cards own one instance and the fleet is billed twice (BRIEF v2 defect).

def _adopt_then_second(path, second_argv):
    """Adopt AWS_ID as NAME, then run the second adopt; return (second, snapshot)."""
    assert _run(["adopt", AWS_ID, NAME], path)[0] == 0
    before = _read(path)
    return _run(second_argv, path), before


def test_adopt_refuses_an_id_already_held_by_another_card_under_a_new_name(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    (rc, out, err), before = _adopt_then_second(
        path, ["adopt", AWS_ID, "vm-twin"])

    assert (rc, out) == (1, "")
    assert err.startswith("refused: ")
    assert "already card %r" % NAME in err
    assert "provider id %r" % AWS_ID in err
    assert "hermes ops show %s" % NAME in err

    after = _read(path)
    assert [card["name"] for card in after["cards"]] == [NAME]
    assert after["untracked"] == before["untracked"]
    assert after["log"] == before["log"]


def test_adopt_json_refusal_of_an_id_already_held_is_already_adopted(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    (rc, out, err), before = _adopt_then_second(
        path, ["adopt", AWS_ID, "vm-twin", "--json"])

    assert rc == 1 and err == ""
    payload = json.loads(out)
    assert payload == {
        "ok": False, "exit": 1, "rule": "already_adopted", "error": payload["error"],
    }
    assert "already card %r" % NAME in payload["error"]
    assert "hermes ops show %s" % NAME in payload["error"]

    after = _read(path)
    assert [card["name"] for card in after["cards"]] == [NAME]
    assert after["untracked"] == before["untracked"]


def test_adopt_dry_run_refuses_an_id_already_held_and_keeps_the_store_bytes(tmp_path):
    path = tmp_path / "ops.db"
    _seed_untracked(path)
    assert _run(["adopt", AWS_ID, NAME], path)[0] == 0
    before = _read(path)
    # Taken after the snapshot closed its connection (WAL checkpointed), so a run
    # that writes nothing must leave the file byte-identical.
    before_bytes = path.read_bytes()

    rc, out, err = _run(["adopt", AWS_ID, "vm-twin", "--dry-run"], path)
    assert (rc, out) == (1, "")
    assert "already card %r" % NAME in err
    assert path.read_bytes() == before_bytes

    rc, out, err = _run(["adopt", AWS_ID, "vm-twin", "--dry-run", "--json"], path)
    assert rc == 1 and err == ""
    assert json.loads(out)["rule"] == "already_adopted"
    assert path.read_bytes() == before_bytes
    assert _read(path) == before
