"""Acceptance-criteria gap tests (parent, after the OPS-4..OPS-13 reviews).

Each test below closes a clause of an A# criterion that no earlier test pinned literally
(A3, A6, A7, A25, A26, A38, A40, A45). They drive the real CLI against a throwaway database:
the real ~/.hermes is never touched.
"""

from __future__ import annotations

import json

import cli
import store

NOW = "2026-11-27T12:00:00Z"
ADD = ["add", "gap-box", "--type", "ec2", "--account", "prod", "--region", "ap-southeast-1",
       "--purpose", "a"]


def _run(db, argv, now=NOW):
    return cli.run(argv, db=str(db), now=now, tty=False, env={})


def _fresh(tmp_path):
    db = tmp_path / "ops.db"
    assert _run(db, ADD)[0] == 0
    return db


def _snapshot(db):
    con = store.connect(db)
    try:
        return store.get_card(con, "gap-box"), store.count_log(con)
    finally:
        con.close()


def test_set_refuses_every_observed_field_and_names_observe(tmp_path):
    """A3: set on any observed field exits 1 naming observe; value unchanged; no log row."""
    db = _fresh(tmp_path)
    card_before, log_before = _snapshot(db)
    for pair in ("state=running", "address=1.2.3.4", "size_slug=t3.small", "cpu_count=2",
                 "ram_mb=2048", "storage_gb=20", "disk_used_gb=5"):
        rc, out, err = _run(db, ["set", "gap-box", pair])
        assert rc == 1 and out == "", pair
        assert "observe" in err and err.startswith("refused: "), (pair, err)
    assert _snapshot(db) == (card_before, log_before)


def test_set_mount_only_ever_writes_the_declared_side(tmp_path):
    """A3: an observed mount cannot be written through set."""
    db = _fresh(tmp_path)
    assert _run(db, ["set", "gap-box", "--mount", "gms=82ddc55"])[0] == 0
    con = store.connect(db)
    try:
        assert [row["source"] for row in store.get_mounts(con, "gap-box")] == ["declared"]
    finally:
        con.close()


def test_provider_words_are_refused_naming_the_four_legal_states(tmp_path):
    """A6: terminated / active / off are refused; the message names the four states."""
    db = _fresh(tmp_path)
    card_before, log_before = _snapshot(db)
    for word in ("terminated", "active", "off"):
        rc, out, err = _run(db, ["observe", "gap-box", "state=" + word, "--how", "aws describe"])
        assert rc == 1 and out == "", word
        for legal in ("drafted", "running", "stopped", "destroyed"):
            assert legal in err, (word, err)
    assert _snapshot(db) == (card_before, log_before)


def test_show_lists_both_incarnations_with_exactly_one_open(tmp_path):
    """A7: a second provider id closes the first incarnation; show lists both."""
    db = _fresh(tmp_path)
    assert _run(db, ["observe", "gap-box", "state=running", "--how", "aws describe",
                     "--incarnation", "i-1"], now="2026-11-27T10:00:00Z")[0] == 0
    assert _run(db, ["observe", "gap-box", "--how", "aws describe", "--incarnation", "i-2"],
                now="2026-11-27T11:00:00Z")[0] == 0
    rc, out, err = _run(db, ["show", "gap-box"])
    assert (rc, err) == (0, "")
    block = out.split("incarnations:")[1].split("log (latest")[0]
    rows = [line for line in block.splitlines() if line.strip().startswith("#")]
    assert len(rows) == 2 and "i-1" in rows[0] and "i-2" in rows[1]
    assert sum("(open)" in row for row in rows) == 1 and "(open)" in rows[1]


def test_show_lists_both_mounts_of_two_products(tmp_path):
    """A25: two products on one card are both listed by show."""
    db = _fresh(tmp_path)
    assert _run(db, ["observe", "gap-box", "state=running", "--how", "ssh host cat BUILD",
                     "--incarnation", "i-1", "--mount", "gms=82ddc55",
                     "--mount", "go-mm-driver=abc1234"])[0] == 0
    rc, out, err = _run(db, ["show", "gap-box"])
    assert (rc, err) == (0, "")
    block = out.split("mounts:")[1].split("incarnations:")[0]
    assert "gms" in block and "go-mm-driver" in block
    assert len([line for line in block.splitlines() if line.strip()]) == 2


def test_a_card_observed_thirty_hours_ago_is_stale_by_default(tmp_path):
    """A26: 30 h without an observation is STALE under the default 24 h threshold."""
    db = _fresh(tmp_path)
    assert _run(db, ["observe", "gap-box", "state=running", "--how", "aws describe",
                     "--incarnation", "i-1"], now="2026-11-26T06:00:00Z")[0] == 0
    rc, out, err = _run(db, ["list"])
    assert (rc, err) == (0, "")
    line = [row for row in out.splitlines() if row.startswith("gap-box")][0]
    assert "STALE" in line


def test_set_with_a_note_logs_one_row_with_old_new_kind_and_note(tmp_path):
    """A38: purpose a -> b with a note is one `set` row carrying the note."""
    db = _fresh(tmp_path)
    assert _run(db, ["set", "gap-box", "purpose=b", "--note", "tidy"],
                now="2026-11-27T12:05:00Z")[0] == 0
    rc, out, err = _run(db, ["log", "gap-box", "--json"])
    assert (rc, err) == (0, "")
    rows = [r for r in json.loads(out)["log"] if r["field"] == "purpose" and r["kind"] == "set"]
    assert len(rows) == 1
    assert (rows[0]["old"], rows[0]["new"], rows[0]["note"]) == ("a", "b", "tidy")


def test_one_observe_writes_two_rows_sharing_time_and_how_text(tmp_path):
    """A40: state and address changed by ONE observe share the stamp and the how-text."""
    db = _fresh(tmp_path)
    assert _run(db, ["observe", "gap-box", "state=running", "address=1.2.3.4", "--how",
                     "aws ec2 describe-instances", "--incarnation", "i-1"],
                now="2026-11-27T12:10:00Z")[0] == 0
    rc, out, err = _run(db, ["log", "gap-box", "--json"])
    assert (rc, err) == (0, "")
    rows = {r["field"]: r for r in json.loads(out)["log"] if r["kind"] == "observe"}
    assert rows["state"]["at"] == rows["address"]["at"] == "2026-11-27T12:10:00Z"
    assert rows["state"]["note"] == rows["address"]["note"] == "aws ec2 describe-instances"


def test_json_refusal_error_names_the_owning_verb(tmp_path):
    """A45: a refused set in --json mode names the verb to use instead."""
    db = _fresh(tmp_path)
    rc, out, err = _run(db, ["set", "gap-box", "state=running", "--json"])
    assert rc == 1 and err == ""
    refused = json.loads(out)
    assert refused["ok"] is False and refused["exit"] == 1
    assert "observe" in refused["error"]


def test_observe_refuses_purpose_key_pointer_and_rates_naming_set(tmp_path):
    """A4: observe on a declared field exits 1 naming set; nothing changes."""
    db = _fresh(tmp_path)
    card_before, log_before = _snapshot(db)
    for pair in ("purpose=x", "key_pointer=/tmp/k.pem", "running_rate=1.2", "stopped_rate=0.1"):
        rc, out, err = _run(db, ["observe", "gap-box", pair, "--how", "aws describe"])
        assert rc == 1 and out == "", pair
        assert err.startswith("refused: ") and "hermes ops set gap-box" in err, (pair, err)
    assert _snapshot(db) == (card_before, log_before)


def test_destroyed_card_needs_a_new_incarnation_to_run_again(tmp_path):
    """A5: state=running on a destroyed card is refused; a new provider id reopens it."""
    db = _fresh(tmp_path)
    how = ["--how", "aws describe"]
    assert _run(db, ["observe", "gap-box", "state=running", "--incarnation", "i-1"] + how)[0] == 0
    assert _run(db, ["observe", "gap-box", "state=destroyed"] + how)[0] == 0
    card_before, log_before = _snapshot(db)
    rc, out, err = _run(db, ["observe", "gap-box", "state=running"] + how)
    assert rc == 1 and out == "" and err.startswith("refused: "), err
    assert _snapshot(db) == (card_before, log_before)

    rc, out, err = _run(db, ["observe", "gap-box", "state=running", "--incarnation", "i-2"] + how)
    assert (rc, err) == (0, ""), err
    rc, out, err = _run(db, ["show", "gap-box", "--json"])
    rows = json.loads(out)["incarnations"]
    assert [row["provider_id"] for row in rows] == ["i-1", "i-2"]
    assert rows[0]["ended_at"] is not None and rows[1]["ended_at"] is None


def test_list_shows_a_question_mark_for_a_card_without_a_rate(tmp_path):
    """A20: no rate -> `?`, left out of the fleet dollars, counted as unpriced."""
    db = _fresh(tmp_path)
    how = ["--how", "aws describe"]
    assert _run(db, ["observe", "gap-box", "state=running", "--incarnation", "i-1"] + how)[0] == 0
    rc, out, err = _run(db, ["list"])
    assert (rc, err) == (0, "")
    line = [row for row in out.splitlines() if row.startswith("gap-box")][0]
    assert "$?" not in line and "  ?  " in line, line
    assert out.splitlines()[-1] == "fleet: $0.00/day (estimate), 1 cards, 1 unpriced"
    rc, out, err = _run(db, ["list", "--json"])
    data = json.loads(out)
    assert data["unpriced"] == 1 and data["fleet_dollars_per_day"] == 0.0
