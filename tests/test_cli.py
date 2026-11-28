"""CLI tests for the `ops` plugin.

Every test drives the public surface of `cli.py` only: `cli.run([...], db=...,
now=<fixed stamp>, tty=False, env={})` parses argv, dispatches and returns
(exit code, stdout text, stderr text). The clock, the environment and the store file
are always passed in, and the store always lives under tmp_path, so no test can read
or write the real ~/.hermes store.
"""

from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import subprocess

import cli
import store

NOW = "2026-11-27T12:00:00Z"
ADDED = "2026-11-27T10:00:00Z"

RECORD = "doctl compute droplet list"
DESCRIBE = "aws ec2 describe-instances"


def _run(argv, db, now=ADDED, tty=False, env=None):
    return cli.run(list(argv), db=db, now=now, tty=tty, env={} if env is None else env)


def _add(path, name="gms-recorder", now=ADDED):
    return _run(
        ["add", name, "--type", "droplet", "--account", "do-prod", "--region", "sgp1",
         "--purpose", "record calls"],
        path, now=now,
    )


def _seed(path):
    """gms-recorder (running, priced, mismatch), old-ec2 (stopped 48 h ago),
    draft-box (drafted, never observed), gone-box (destroyed): the fixture of
    test_views, reused here so the CLI lines are pinned on known numbers."""
    con = store.connect(path)

    store.add_card(
        con, "gms-recorder",
        {"type": "droplet", "account": "do-prod", "region": "sgp1", "purpose": "record calls"},
        now="2026-11-26T08:00:00Z",
    )
    store.set_card(
        con, "gms-recorder",
        {"running_rate": "1.20", "stopped_rate": "1.20", "rate_source": "manual"},
        mounts={"gms": "9f3a1c2"}, now="2026-11-26T09:00:00Z",
    )
    store.observe_card(
        con, "gms-recorder", {"state": "running", "address": "10.0.0.4"},
        how=RECORD, mounts={"gms": "82ddc55"}, incarnation="d-1", now="2026-11-27T09:00:00Z",
    )

    store.add_card(
        con, "old-ec2",
        {"type": "ec2", "account": "prod", "region": "ap-southeast-1", "purpose": "old box"},
        now="2026-11-24T08:00:00Z",
    )
    store.set_card(
        con, "old-ec2",
        {"running_rate": "0.50", "stopped_rate": "0.08", "rate_source": "catalog"},
        now="2026-11-24T09:00:00Z",
    )
    store.observe_card(
        con, "old-ec2", {"state": "running"}, how=DESCRIBE,
        incarnation="i-1", now="2026-11-25T09:00:00Z",
    )
    store.observe_card(
        con, "old-ec2", {"state": "stopped"}, how=DESCRIBE, now="2026-11-25T12:00:00Z",
    )

    store.add_card(
        con, "draft-box",
        {"type": "ec2", "account": "prod", "region": "ap-southeast-1", "purpose": "not yet"},
        now="2026-11-26T10:00:00Z",
    )
    store.add_card(
        con, "gone-box",
        {"type": "droplet", "account": "do-prod", "region": "sgp1"},
        now="2026-11-24T10:00:00Z",
    )
    store.observe_card(
        con, "gone-box", {"state": "destroyed"}, how=RECORD, now="2026-11-24T11:00:00Z",
    )
    con.close()


def _counts(path):
    con = store.connect(path)
    try:
        return len(store.list_cards(con, include_destroyed=True)), store.count_log(con)
    finally:
        con.close()


def _lines(out):
    return [line for line in out.splitlines() if line]


def _line_for(out, name):
    matches = [line for line in _lines(out) if line.startswith(name + "  ")]
    assert len(matches) == 1, out
    return matches[0]


# --- the verb tree ---------------------------------------------------------------

def test_bare_and_help_list_every_verb(capsys):
    rc, out, err = _run([], "/nonexistent/none/ops.db")
    assert rc == 0 and err == ""
    assert "sync" in cli.VERB_NAMES and "sync" not in cli.STUB_VERBS  # OPS-5: real verb
    for verb in cli.VERB_NAMES + cli.STUB_VERBS:
        assert verb in out, verb

    rc, out, err = cli.run(["--help"], db="/nonexistent/none/ops.db", now=ADDED,
                           tty=False, env={})
    assert rc == 0
    printed = capsys.readouterr().out
    assert "usage: hermes ops" in printed
    for verb in cli.VERB_NAMES + cli.STUB_VERBS:
        assert verb in printed, verb


# --- add / show ------------------------------------------------------------------

def test_add_then_show_roundtrip(tmp_path):
    path = tmp_path / "ops.db"
    argv = [
        "add", "gms-recorder", "--type", "droplet", "--account", "do-prod",
        "--region", "sgp1", "--purpose", "record calls",
        "--notes", "runbook: restart the recorder", "--keep", "keep",
        "--key", "/keys/gms.pem", "--user", "ubuntu", "--port", "2222",
        "--route", "tunnel", "--running-rate", "1.20", "--stopped-rate", "1.20",
        "--rate-source", "manual",
    ]
    rc, out, err = _run(argv, path)
    assert (rc, err) == (0, "")
    assert "add gms-recorder type: - -> droplet" in out
    assert "add gms-recorder purpose: - -> record calls" in out
    assert "add gms-recorder ssh_port: - -> 2222" in out

    rc, out, err = _run(["show", "gms-recorder"], path)
    assert (rc, err) == (0, "")
    assert "purpose (declared): record calls" in out
    assert "notes (declared): runbook: restart the recorder" in out
    assert "state (observed): drafted" in out
    assert "edit: hermes ops set gms-recorder" in out


def test_add_refusals(tmp_path):
    path = tmp_path / "ops.db"
    base = ["add", "gms-recorder", "--type", "droplet", "--account", "do-prod",
            "--region", "sgp1"]
    assert _run(base, path)[0] == 0
    cards, _log = _counts(path)
    assert cards == 1

    refusals = [
        base,  # duplicate name
        ["add", "no-region-box", "--type", "droplet", "--account", "do-prod"],  # missing
        ["add", "Bad_Name", "--type", "ec2", "--account", "prod", "--region", "x"],  # name
    ]
    for argv in refusals:
        rc, out, err = _run(argv, path)
        assert rc == 1, argv
        assert out == "", argv
        assert err.startswith("refused: "), err
        assert len(err.splitlines()) == 1, err

    assert _counts(path)[0] == 1


def test_set_wrong_verb_names_observe_and_exact_command(tmp_path):
    path = tmp_path / "ops.db"
    _add(path)
    before_cards, before_log = _counts(path)

    rc, out, err = _run(["set", "gms-recorder", "state=running"], path, now=NOW)
    assert rc == 1 and out == ""
    assert len(err.splitlines()) == 1
    assert "use observe" in err
    assert "try: hermes ops observe gms-recorder state=running --how" in err

    rc, out, err = _run(["observe", "gms-recorder", "purpose=x", "--how", "manual edit"],
                        path, now=NOW)
    assert rc == 1 and out == ""
    assert "try: hermes ops set gms-recorder purpose=x" in err
    assert "--how" not in err

    assert _counts(path) == (before_cards, before_log)
    con = store.connect(path)
    try:
        card = store.get_card(con, "gms-recorder")
    finally:
        con.close()
    assert card["state"] == "drafted" and card["purpose"] == "record calls"


def test_observe_requires_how_and_stamps(tmp_path):
    path = tmp_path / "ops.db"
    _add(path)

    rc, out, err = _run(["observe", "gms-recorder", "state=running"], path, now=NOW)
    assert rc == 1 and out == ""
    assert "--how" in err and err.startswith("refused: ")

    rc, out, err = _run(
        ["observe", "gms-recorder", "state=running", "address=1.2.3.4",
         "--how", RECORD, "--mount", "gms=82ddc55", "--incarnation", "i-1"],
        path, now=NOW,
    )
    assert (rc, err) == (0, "")
    for needle in (
        "observe gms-recorder state: drafted -> running",
        "observe gms-recorder address: - -> 1.2.3.4",
        "observe gms-recorder mount:gms:observed: - -> 82ddc55",
        "observe gms-recorder incarnation: - -> i-1",
    ):
        assert needle in out, needle

    rc, out, err = _run(
        ["observe", "gms-recorder", "state=running", "address=1.2.3.4",
         "--how", RECORD, "--mount", "gms=82ddc55", "--incarnation", "i-1"],
        path, now="2026-11-27T10:05:00Z",
    )
    assert (rc, err) == (0, "")
    assert out.strip() == "observe gms-recorder: unchanged (observed 2026-11-27T10:05:00Z)"


def test_set_unchanged_and_mount(tmp_path):
    path = tmp_path / "ops.db"
    _add(path)

    rc, out, err = _run(["set", "gms-recorder", "purpose=record calls"], path, now=NOW)
    assert (rc, err) == (0, "")
    assert out.strip() == "set gms-recorder: unchanged"

    rc, out, err = _run(["set", "gms-recorder", "--mount", "gms=9f3a1c2"], path, now=NOW)
    assert (rc, err) == (0, "")
    assert "set gms-recorder mount:gms:declared: - -> 9f3a1c2" in out


# --- dry run ---------------------------------------------------------------------

def test_dry_run_changes_nothing(tmp_path):
    path = tmp_path / "ops.db"
    _add(path)
    before = _counts(path)

    rc, out, err = _run(["set", "gms-recorder", "purpose=changed", "--dry-run"], path,
                        now=NOW)
    assert (rc, err) == (0, "")
    assert _lines(out) and all(line.startswith("(dry run) ") for line in _lines(out))
    assert "(dry run) set gms-recorder purpose: record calls -> changed" in out

    rc, out, err = _run(
        ["observe", "gms-recorder", "state=running", "--how", RECORD, "--dry-run"],
        path, now=NOW,
    )
    assert (rc, err) == (0, "")
    assert "(dry run) observe gms-recorder state: drafted -> running" in out

    assert _counts(path) == before
    con = store.connect(path)
    try:
        card = store.get_card(con, "gms-recorder")
    finally:
        con.close()
    assert card["purpose"] == "record calls" and card["state"] == "drafted"

    missing = tmp_path / "absent" / "ops.db"
    rc, out, err = _run(
        ["add", "new-box", "--type", "ec2", "--account", "prod", "--region", "eu", "--dry-run"],
        missing, now=NOW,
    )
    assert (rc, err) == (0, "")
    assert _lines(out) and all(line.startswith("(dry run) ") for line in _lines(out))
    assert not missing.exists()


# --- json ------------------------------------------------------------------------

def test_json_modes(tmp_path):
    path = tmp_path / "ops.db"

    rc, out, err = _run(
        ["add", "gms-recorder", "--type", "droplet", "--account", "do-prod",
         "--region", "sgp1", "--json"],
        path,
    )
    assert (rc, err) == (0, "")
    data = json.loads(out)
    assert data["ok"] is True and data["exit"] == 0 and data["dry_run"] is False
    assert data["card"] == "gms-recorder"
    assert {"field": "type", "old": None, "new": "droplet"} in data["changes"]

    rc, out, err = _run(["set", "gms-recorder", "purpose=record calls", "--json"], path,
                        now=NOW)
    assert (rc, err) == (0, "")
    data = json.loads(out)
    assert data["changes"] == [{"field": "purpose", "old": None, "new": "record calls"}]

    rc, out, err = _run(
        ["observe", "gms-recorder", "state=running", "--how", RECORD, "--json"], path,
        now=NOW,
    )
    assert (rc, err) == (0, "")
    data = json.loads(out)
    assert data["dry_run"] is False
    assert {"field": "state", "old": "drafted", "new": "running"} in data["changes"]

    rc, out, err = _run(["set", "gms-recorder", "state=stopped", "--json"], path, now=NOW)
    assert rc == 1 and err == ""
    refused = json.loads(out)
    assert refused["ok"] is False and refused["exit"] == 1
    assert refused["rule"] == "wrong_verb" and refused["error"]

    for argv in (["list", "--json"], ["show", "gms-recorder", "--json"], ["log", "--json"],
                 ["lint", "--json"]):
        rc, out, err = _run(argv, path, now=NOW)
        assert (rc, err) == (0, ""), argv
        assert isinstance(json.loads(out), dict), argv


# --- list ------------------------------------------------------------------------

def test_list_text_columns_and_fleet_line(tmp_path):
    path = tmp_path / "ops.db"
    _seed(path)

    rc, out, err = _run(["list"], path, now=NOW)
    assert (rc, err) == (0, "")
    gms = _line_for(out, "gms-recorder")
    assert gms == (
        "gms-recorder  droplet  running  $1.20/day (manual)  gms@82ddc55"
        "  observed 3h ago MISMATCH gms:82ddc55!=9f3a1c2"
    )
    old = _line_for(out, "old-ec2")
    assert "$0.08/day (catalog)" in old and "observed 2d ago STALE" in old
    draft = _line_for(out, "draft-box")
    assert "$0.00/day" in draft and "never STALE" in draft
    assert not [line for line in _lines(out) if line.startswith("gone-box")]
    assert _lines(out)[-1] == "fleet: $1.28/day (estimate), 3 cards, 0 unpriced"

    rc, out, err = _run(["list", "--all"], path, now=NOW)
    assert (rc, err) == (0, "")
    assert _line_for(out, "gone-box")
    assert _lines(out)[-1] == "fleet: $1.28/day (estimate), 4 cards, 0 unpriced"

    rc, out, err = _run(["list", "--state", "stopped"], path, now=NOW)
    assert (rc, err) == (0, "")
    card_lines = [line for line in _lines(out) if not line.startswith(("fleet:", "no cards"))]
    assert [line.split("  ")[0] for line in card_lines] == ["old-ec2"]

    rc, out, err = _run(["list", "--stale-hours", "72"], path, now=NOW)
    assert (rc, err) == (0, "")
    assert "STALE" not in _line_for(out, "old-ec2")

    rc, out, err = _run(["list", "--state", "terminated"], path, now=NOW)
    assert rc == 1 and out == "" and "state must be one of" in err


def test_list_empty_and_missing_db(tmp_path):
    path = tmp_path / "ops.db"

    rc, out, err = _run(["list"], path, now=NOW)
    assert (rc, err) == (0, "")
    assert _lines(out)[0].startswith("no cards yet: hermes ops add")
    assert _lines(out)[-1] == "fleet: $0.00/day (estimate), 0 cards, 0 unpriced"
    assert not path.exists()

    rc, out, err = _run(["show", "nope"], path, now=NOW)
    assert rc == 1 and out == ""
    assert err.startswith("refused: ") and "no card named" in err
    assert not path.exists()

    rc, out, err = _run(["log"], path, now=NOW)
    assert (rc, out, err) == (0, "", "")
    assert not path.exists()

    rc, out, err = _run(["lint"], path, now=NOW)
    assert (rc, err) == (0, "")
    assert out.strip() == "lint: 0 findings"
    assert not path.exists()


def test_list_json_keys(tmp_path):
    path = tmp_path / "ops.db"
    _seed(path)

    rc, out, err = _run(["list", "--json"], path, now=NOW)
    assert (rc, err) == (0, "")
    data = json.loads(out)
    assert "cards" in data and "summary" in data
    assert data["fleet_dollars_per_day"] == 1.28
    assert data["unpriced"] == 0
    assert data["cards_total"] == 3
    assert [card["name"] for card in data["cards"]] == [
        "draft-box", "gms-recorder", "old-ec2"
    ]


# --- show / log / lint -----------------------------------------------------------

def test_show_blocks(tmp_path):
    path = tmp_path / "ops.db"
    _seed(path)

    rc, out, err = _run(["show", "gms-recorder"], path, now=NOW)
    assert (rc, err) == (0, "")
    for block in ("fields:", "mounts:", "incarnations:", "log (latest 10 of"):
        assert block in out, block
    mount_rows = [line for line in _lines(out) if "gms" in line and "observed=" in line]
    assert mount_rows and "mismatch" in mount_rows[0]
    assert "observed=82ddc55" in mount_rows[0] and "declared=9f3a1c2" in mount_rows[0]
    assert "#1 d-1 started 2026-11-27T09:00:00Z ended (open)" in out
    assert _lines(out)[-1].startswith("edit: hermes ops set gms-recorder")

    rc, out, err = _run(["show", "gms-recorder", "--json"], path, now=NOW)
    assert (rc, err) == (0, "")
    data = json.loads(out)
    assert set(data) == {"card", "classes", "incarnations", "log", "log_total", "command"}
    assert data["classes"]["state"] == "observed"


def test_log_text_and_limit(tmp_path):
    path = tmp_path / "ops.db"
    _seed(path)

    rc, out, err = _run(["log"], path, now=NOW)
    assert (rc, err) == (0, "")
    rows = _lines(out)
    con = store.connect(path)
    try:
        all_rows = store.get_log(con, limit=10 ** 6)
    finally:
        con.close()
    assert len(rows) == len(all_rows)
    # newest first = last row appended first (the gone-box observation is the last write)
    assert rows[0] == (
        "2026-11-24T11:00:00Z observe agent gone-box state: drafted -> destroyed"
        " | " + RECORD
    )
    assert "observe" in out and "set" in out and "add" in out
    assert " | " + RECORD in out

    rc, out, err = _run(["log", "--limit", "2"], path, now=NOW)
    assert (rc, err) == (0, "")
    assert len(_lines(out)) == 2

    rc, out, err = _run(["log", "gms-recorder"], path, now=NOW)
    assert (rc, err) == (0, "")
    assert _lines(out) and all("gms-recorder" in line for line in _lines(out))

    rc, out, err = _run(["log", "gms-recorder", "--json"], path, now=NOW)
    assert (rc, err) == (0, "")
    data = json.loads(out)
    assert len(data["log"]) == data["log_total"]
    ids = [row["id"] for row in data["log"]]
    assert ids == sorted(ids, reverse=True)


def test_lint_text(tmp_path):
    path = tmp_path / "ops.db"
    _seed(path)
    missing = str(tmp_path / "no-such-key.pem")
    con = store.connect(path)
    try:
        store.set_card(con, "gms-recorder", {"key_pointer": missing}, now=NOW)
    finally:
        con.close()

    rc, out, err = _run(["lint"], path, now=NOW)
    assert (rc, err) == (0, "")
    rows = _lines(out)
    assert rows[0] == "gms-recorder: key_pointer: key file missing: %s" % missing
    assert "gms-recorder: mismatch: " in out
    assert rows[-1] == "lint: 2 findings"
    assert len(rows) - 1 == 2


# --- stubs, tree shape, actor, failures ------------------------------------------

def test_stub_verbs_are_loud_and_inert(tmp_path, monkeypatch):
    path = tmp_path / "ops.db"

    def bomb(*args, **kwargs):
        raise AssertionError("a stub verb must not open the store, a process or a socket")

    monkeypatch.setattr(store, "connect", bomb)
    monkeypatch.setattr(subprocess, "run", bomb)
    monkeypatch.setattr(subprocess, "Popen", bomb)
    monkeypatch.setattr(socket, "socket", bomb)

    assert "sync" not in cli.STUB_VERBS               # OPS-5: no longer a stub
    for verb in cli.STUB_VERBS:
        rc, out, err = _run([verb, "extra-argument"], path)
        assert rc == 2, verb
        assert out == "", verb
        assert "NOT IMPLEMENTED in v0.2.0" in err, verb
        assert err.startswith("hermes ops %s: " % verb), err


def test_no_verb_takes_a_project_board_or_id_argument():
    forbidden = {"project", "board", "id", "card_id", "board_id"}

    def actions(parser):
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for sub in action.choices.values():
                    yield from actions(sub)
            else:
                yield action

    parser = argparse.ArgumentParser(prog="hermes ops")
    cli.register_cli(parser)
    dests = set()
    for action in actions(parser):
        if action.dest:
            dests.add(action.dest)
        for option in action.option_strings:
            assert "board" not in option and "project" not in option, option
    assert not dests & forbidden, dests & forbidden


def test_actor_resolution(tmp_path):
    path = tmp_path / "ops.db"
    base = ["--type", "droplet", "--account", "do-prod", "--region", "sgp1"]

    assert _run(["add", "explicit-box"] + base + ["--actor", "x"], path, now=NOW)[0] == 0
    assert _run(["add", "env-box"] + base, path, now=NOW,
                env={"HERMES_OPS_ACTOR": "envname"})[0] == 0
    assert _run(["add", "tty-box"] + base, path, now=NOW, tty=True)[0] == 0
    assert _run(["add", "quiet-box"] + base, path, now=NOW, tty=False)[0] == 0
    # the env var wins over the tty: the two defaults are ordered, not interchangeable
    assert _run(["add", "both-box"] + base, path, now=NOW, tty=True,
                env={"HERMES_OPS_ACTOR": "envname"})[0] == 0

    con = store.connect(path)
    try:
        actors = {
            name: {row["actor"] for row in store.get_log(con, name, limit=10 ** 6)}
            for name in ("explicit-box", "env-box", "tty-box", "quiet-box", "both-box")
        }
    finally:
        con.close()
    assert actors["explicit-box"] == {"x"}
    assert actors["env-box"] == {"envname"}
    assert actors["tty-box"] == {"owner"}
    assert actors["quiet-box"] == {"agent"}
    assert actors["both-box"] == {"envname"}


def test_busy_database_is_a_refusal(tmp_path, monkeypatch):
    path = tmp_path / "ops.db"
    _add(path)

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "set_card", locked)
    rc, out, err = _run(["set", "gms-recorder", "purpose=x"], path, now=NOW)
    assert rc == 1 and out == ""
    assert len(err.splitlines()) == 1
    assert err.startswith("refused: database is busy")


def test_ops_command_prints_and_returns(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(store, "db_path", lambda: tmp_path / "ops.db")
    parser = argparse.ArgumentParser(prog="hermes ops")
    cli.register_cli(parser)

    rc = cli.ops_command(parser.parse_args(["list"]))
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.strip().splitlines()[-1] == (
        "fleet: $0.00/day (estimate), 0 cards, 0 unpriced"
    )


# --- parent addition (review of OPS-11b): same-second writes must not replay each other ---

def test_same_second_writes_report_only_their_own_changes(tmp_path):
    db = tmp_path / "ops.db"
    kw = dict(db=db, now="2026-11-27T10:00:00Z", tty=False, env={})
    assert cli.run(["add", "box-one", "--type", "ec2", "--account", "p", "--region", "r",
                    "--purpose", "a"], **kw)[0] == 0
    rc, out, _ = cli.run(["set", "box-one", "purpose=b"], **kw)
    assert out.strip().splitlines() == ["set box-one purpose: a -> b"]
    rc, out, _ = cli.run(["set", "box-one", "notes=n"], **kw)
    assert out.strip().splitlines() == ["set box-one notes: - -> n"]
    rc, out, _ = cli.run(["set", "box-one", "notes=n"], **kw)
    assert out.strip() == "set box-one: unchanged"
    rc, out, _ = cli.run(["observe", "box-one", "state=running", "--how", "probe"], **kw)
    rc2, out2, _ = cli.run(["observe", "box-one", "state=running", "--how", "probe"], **kw)
    assert "state: drafted -> running" in out
    assert out2.strip() == "observe box-one: unchanged (observed 2026-11-27T10:00:00Z)"
    rc, out, _ = cli.run(["set", "box-one", "purpose=c", "--json"], **kw)
    assert json.loads(out)["changes"] == [{"field": "purpose", "old": "b", "new": "c"}]


# --- parent additions: four mutations that survived the child's tests ---

def test_add_flag_to_field_mapping_is_exact(tmp_path):
    db = tmp_path / "ops.db"
    kw = dict(db=db, now="2026-11-27T10:00:00Z", tty=False, env={})
    rc, out, err = cli.run(["add", "map-box", "--type", "ec2", "--account", "p", "--region", "r",
                            "--key", "/k/id.pem", "--user", "ubuntu", "--port", "2222",
                            "--route", "tailnet-host", "--keep", "throwaway", "--json"], **kw)
    assert rc == 0, err
    con = store.connect(db)
    card = store.get_card(con, "map-box")
    assert (card["key_pointer"], card["login_user"], card["ssh_port"], card["route"], card["keep"]) == \
        ("/k/id.pem", "ubuntu", 2222, "tailnet-host", "throwaway")


def test_values_may_contain_equals_signs(tmp_path):
    db = tmp_path / "ops.db"
    kw = dict(db=db, now="2026-11-27T10:00:00Z", tty=False, env={})
    cli.run(["add", "eq-box", "--type", "ec2", "--account", "p", "--region", "r"], **kw)
    rc, out, err = cli.run(["set", "eq-box", "notes=a=b=c"], **kw)
    assert rc == 0, err
    assert store.get_card(store.connect(db), "eq-box")["notes"] == "a=b=c"
    rc, out, err = cli.run(["set", "eq-box", "--mount", "gms=tag=1"], **kw)
    assert rc == 0, err
    mount = store.get_mounts(store.connect(db), "eq-box")[0]
    assert (mount["product"], mount["source"], mount["build_tag"]) == ("gms", "declared", "tag=1")


def test_dry_run_is_reported_in_json(tmp_path):
    kw = dict(db=tmp_path / "ops.db", now="2026-11-27T10:00:00Z", tty=False, env={})
    rc, out, _ = cli.run(["add", "dry-box", "--type", "ec2", "--account", "p", "--region", "r",
                          "--dry-run", "--json"], **kw)
    assert rc == 0 and json.loads(out)["dry_run"] is True
    assert not (tmp_path / "ops.db").exists()


def test_show_prints_only_the_latest_ten_log_rows(tmp_path):
    db = tmp_path / "ops.db"
    cli.run(["add", "log-box", "--type", "ec2", "--account", "p", "--region", "r"],
            db=db, now="2026-11-27T10:00:00Z", tty=False, env={})
    for i in range(14):
        cli.run(["set", "log-box", "purpose=p%d" % i], db=db, now="2026-11-27T10:%02d:00Z" % (i + 1),
                tty=False, env={})
    rc, out, _ = cli.run(["show", "log-box"], db=db, now="2026-11-27T11:00:00Z", tty=False, env={})
    block = out.split("log (latest 10 of ")[1].split("edit:")[0]
    # the header carries the real total, the body only the latest ten
    total = int(block.splitlines()[0].split(")")[0])
    assert total == len(store.get_log(store.connect(db), "log-box", limit=1000)) and total > 10
    assert len([l for l in block.splitlines()[1:] if l.strip()]) == 10


# --- v0.2.0 stubs and the new declared fields (OPS-20) ---------------------------

def test_new_stub_verbs_are_registered(tmp_path, monkeypatch):
    path = tmp_path / "ops.db"
    for verb in ("deploy", "fetch"):
        assert verb in cli.STUB_VERBS, verb
    assert cli.STUB_VERBS[-3:] == ("create", "deploy", "fetch")
    assert cli.CLOUD_VERBS == ("sync",) and "sync" not in cli.STUB_VERBS  # OPS-5

    def bomb(*args, **kwargs):
        raise AssertionError("a stub verb must not open the store, a process or a socket")

    monkeypatch.setattr(store, "connect", bomb)
    monkeypatch.setattr(subprocess, "run", bomb)
    monkeypatch.setattr(subprocess, "Popen", bomb)
    monkeypatch.setattr(socket, "socket", bomb)

    for verb in ("deploy", "fetch"):
        rc, out, err = _run([verb, "extra-argument"], path)
        assert rc == 2, verb
        assert out == "", verb
        assert err.startswith("hermes ops %s: " % verb), err
        assert "NOT IMPLEMENTED in v0.2.0" in err, verb


def test_add_accepts_the_watch_flags(tmp_path):
    path = tmp_path / "ops.db"
    rc, out, err = _run([
        "add", "watch-box", "--type", "ec2", "--account", "a", "--region", "r",
        "--watch-process", "python3 -m x", "--watch-path", "/data", "--allow-run", "no",
        "--json",
    ], path)
    assert rc == 0, err

    rc, out, err = _run(["show", "watch-box", "--json"], path)
    assert (rc, err) == (0, "")
    card = json.loads(out)["card"]
    assert (card["watch_process"], card["watch_path"], card["allow_run"]) == (
        "python3 -m x", "/data", "no",
    )

    rc, out, err = _run(["log", "watch-box", "--json"], path)
    assert (rc, err) == (0, "")
    rows = json.loads(out)["log"]
    assert len(rows) == 6
    assert {row["field"] for row in rows} == {
        "type", "account", "region", "watch_process", "watch_path", "allow_run",
    }
    watch_rows = [
        row for row in rows if row["field"] in ("watch_process", "watch_path", "allow_run")
    ]
    assert len(watch_rows) == 3
    assert all(row["kind"] == "add" for row in watch_rows)


def test_show_lists_the_new_fields(tmp_path):
    path = tmp_path / "ops.db"
    assert _add(path)[0] == 0
    rc, out, err = _run(["show", "gms-recorder"], path)
    assert (rc, err) == (0, "")

    expected = {"watch_process": "-", "watch_path": "-", "allow_run": "yes"}
    for field, value in expected.items():
        lines = [line.strip() for line in out.splitlines()
                 if line.strip().startswith(field + " (")]
        assert lines == ["%s (declared): %s" % (field, value)], (field, lines)
