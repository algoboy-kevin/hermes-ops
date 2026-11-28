"""End-to-end `hermes ops sync` tests: stub clouds, tmp_path stores, fixed clocks.

Every cloud in this file is a StubProvider registered for the test; conftest
resets the registry afterwards and bombs spawn.run_command, so these tests can
never start a process or touch the owner's accounts.
"""

from __future__ import annotations

import json

import pytest

import cli
import providers
import store

NOW = "2026-11-27T12:00:00Z"
EXPIRY = "2026-11-27T12:15:00Z"


def _run(db, argv, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=False, env={})


def _card(db, name="box-one", *, kind="ec2", account="kevin", region="eu-west-1",
          state="running", incarnation=None, purpose="do not touch", **observed):
    con = store.connect(db)
    store.add_card(con, name, {"type": kind, "account": account, "region": region,
                               "purpose": purpose}, now="2026-11-26T12:00:00Z")
    if state != "drafted":
        fields = {"state": "running"}
        fields.update(observed)
        store.observe_card(con, name, fields, how="seed", incarnation=incarnation,
                           now="2026-11-26T12:00:00Z")
        if state == "stopped":
            store.observe_card(con, name, {"state": "stopped"}, how="seed", now=NOW)
    con.close()


def _aws(instances=(), regions=("eu-west-1",), denied=()):
    stub = providers.StubProvider(provider="aws", instances=list(instances),
                                  regions=None if regions is None else list(regions),
                                  denied=denied)
    providers.register("aws", stub)
    return stub


def _do(instances=(), regions=("sgp1",), denied=()):
    stub = providers.StubProvider(provider="digitalocean", instances=list(instances),
                                  regions=None if regions is None else list(regions),
                                  denied=denied)
    providers.register("digitalocean", stub)
    return stub


def _inst(provider_id, name=None, state="running", account="kevin", region="eu-west-1",
          **extra):
    return providers.Instance(
        provider="aws" if account != "do-prod" else "digitalocean", account=account,
        region=region, provider_id=provider_id, name=name, state=state, **extra,
    )


def _pid(out):
    return out.splitlines()[0].split()[2]


def _snapshot(db):
    con = store.connect(db)
    try:
        return {
            "cards": store.list_cards(con, include_destroyed=True),
            "mounts": [store.get_mounts(con, c["name"]) for c in store.list_cards(
                con, include_destroyed=True)],
            "incarnations": [store.get_incarnations(con, c["name"]) for c in store.list_cards(
                con, include_destroyed=True)],
            "log": store.get_log(con, limit=10000),
            "untracked": store.list_untracked(con),
            "drift": store.list_drift(con),
            "sync_runs": store.get_sync_runs(con),
            "proposals": len(store.get_log(con, limit=10000)) and con.execute(
                "SELECT count(*) FROM proposal").fetchone()[0],
        }
    finally:
        con.close()


def test_bare_sync_lists_every_kind_and_writes_only_proposals(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, "box-one", incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    _card(db, "box-two", incarnation="i-2")
    stub = _aws([
        _inst("i-1", "box-one", state="stopped", address="2.2.2.2", cpu_count=4,
              size_slug="t3.small"),
        _inst("i-9", "box-two"),
        _inst("i-10", "stray-box", size_slug="t3.nano"),
        _inst("i-11", "dead-box", state="destroyed"),
    ], regions=("eu-west-1", "us-east-1"), denied=("list_instances:us-east-1",))
    before = _snapshot(db)

    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    lines = out.splitlines()
    assert lines[0].startswith("sync proposal ")
    assert lines[0].endswith("(2 scans, 4 calls, 1 denied)")
    kinds = [line.split()[0] for line in lines[1:-1]]
    assert kinds == ["observe", "new-incarnation", "drift", "drift", "UNKNOWN", "untracked"] \
        or set(kinds) == {"observe", "new-incarnation", "drift", "UNKNOWN", "untracked"}
    assert "observe  box-one  address: 1.1.1.1 -> 2.2.2.2" in out
    assert "new-incarnation  box-two  i-2 -> i-9" in out
    assert "drift  box-one  state: card running, cloud stopped" in out
    assert "drift  box-one  size_slug: card t3.micro, cloud t3.small" in out
    assert "untracked  aws kevin/eu-west-1 i-10  t3.nano running" in out
    assert "UNKNOWN  aws kevin/us-east-1 list_instances: denied by the stub" in out
    assert lines[-1].startswith("apply: hermes ops sync --apply ")
    assert lines[-1].endswith("(valid until %s)" % EXPIRY)
    assert len(stub.calls) == 3       # one regions call, one list call per region

    after = _snapshot(db)
    assert after["cards"] == before["cards"]
    assert after["incarnations"] == before["incarnations"]
    assert after["log"] == before["log"]
    assert after["untracked"] == [] and after["drift"] == []
    assert len(after["sync_runs"]) == 1       # the denied scope gets no row
    assert after["sync_runs"][0]["proposal_id"] == _pid(out)
    con = store.connect(db)
    assert con.execute("SELECT count(*) FROM proposal").fetchone()[0] == 1
    con.close()


def test_apply_writes_observations_and_stores_drift_and_untracked(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    stub = _aws([
        _inst("i-1", "box-one", state="stopped", address="2.2.2.2", size_slug="t3.micro"),
        _inst("i-8", "stray-box", size_slug="t3.nano"),
    ])
    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    pid = _pid(out)
    calls_before = []

    rc, out, err = _run(db, ["sync", "--apply", pid])
    assert (rc, err) == (0, "")
    assert out.strip() == "sync applied %s: 1 observe, 0 new-incarnation written; 1 untracked, 1 drift stored" % pid
    calls_before = list(stub.calls)
    con = store.connect(db)
    card = store.get_card(con, "box-one")
    assert (card["state"], card["purpose"], card["address"]) == (
        "running", "do not touch", "2.2.2.2",
    )
    assert card["last_observed_how"] == "sync kevin/eu-west-1 %s" % pid
    assert [(row["card"], row["field"], row["cloud_value"], row["card_value"])
            for row in store.list_drift(con)] == [("box-one", "state", "stopped", "running")]
    untracked = store.list_untracked(con)
    assert [(row["provider_id"], row["dollars_per_day"]) for row in untracked] == [("i-8", None)]
    sync_rows = store.get_sync_runs(con)
    assert [(row["at"], row["proposal_id"], row["calls"], row["denied"]) for row in sync_rows] \
        == [(NOW, pid, 2, 0)]
    logs = [row for row in store.get_log(con, "box-one", limit=1000) if row["actor"] == "sync"]
    assert (len(logs), logs[0]["kind"], logs[0]["field"]) == (1, "observe", "address")
    con.close()

    rc, listed, err = _run(db, ["list"])
    assert (rc, err) == (0, "")
    assert "sync: oldest 0s ago, drift 1, untracked 1" in listed
    assert stub.calls == calls_before               # list never calls a cloud


def test_changed_cloud_apply_writes_only_a_new_proposal(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1", address="1.1.1.1")
    stub = _aws([_inst("i-1", "box-one", address="2.2.2.2")])
    pid = _pid(_run(db, ["sync"])[1])
    before = _snapshot(db)
    stub.set_instances([_inst("i-1", "box-one", address="9.9.9.9")])

    rc, out, err = _run(db, ["sync", "--apply", pid])
    assert rc == 1 and out.startswith("sync proposal ")
    new_id = _pid(out)
    assert new_id != pid
    assert err.strip() == (
        "refused: the cloud changed since proposal %s | try: hermes ops sync --apply %s"
        % (pid, new_id)
    )
    after = _snapshot(db)
    assert after["cards"] == before["cards"]
    assert after["log"] == before["log"]
    assert after["incarnations"] == before["incarnations"]
    assert after["untracked"] == after["drift"] == []
    assert after["sync_runs"] == before["sync_runs"]
    con = store.connect(db)
    assert con.execute("SELECT count(*) FROM proposal").fetchone()[0] == 2
    con.close()


def test_fresh_run_makes_no_provider_call(tmp_path):
    db = tmp_path / "ops.db"
    stub = _aws([])
    con = store.connect(db)
    store.put_sync_run(con, "kevin", "eu-west-1", proposal_id="p0", calls=2, denied=0,
                       now="2026-11-27T11:57:00Z")
    store.put_sync_run(con, "default", "eu-west-1", proposal_id="p0", calls=2, denied=0,
                       now="2026-11-27T11:58:00Z")
    con.close()

    rc, out, err = _run(db, ["sync", "--max-age", "5m"])
    assert (rc, err) == (0, "")
    assert out.strip() == "fresh (3m ago), nothing to do"
    assert stub.calls == []
    rc, out, err = _run(db, ["sync", "--max-age", "5m", "--json"])
    assert (rc, err) == (0, "")
    assert json.loads(out) == {"ok": True, "exit": 0, "fresh": True, "age_s": 180}

    con = store.connect(db)
    store.put_sync_run(con, "kevin", "eu-west-1", proposal_id="p0", calls=2, denied=0,
                       now="2026-11-27T11:55:00Z")
    con.close()
    rc, out, err = _run(db, ["sync", "--max-age", "5m"])
    assert rc == 0 and "sync proposal " in out     # exactly 300 s old is not younger


def test_denied_scope_keeps_old_findings_and_gets_no_sync_run(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    _card(db, "us-card", region="us-east-1", incarnation="i-7")
    con = store.connect(db)
    store.replace_untracked(con, "kevin", "us-east-1", [
        {"provider_id": "i-old", "provider": "aws", "state": "stopped"},
    ], now=NOW)
    store.replace_drift(con, "kevin", "us-east-1", [
        {"card": "us-card", "field": "size_slug", "cloud_value": "big",
         "card_value": "small"},
    ], now=NOW)
    con.close()
    _aws([_inst("i-1", "box-one")], regions=("eu-west-1", "us-east-1"),
         denied=("list_instances:us-east-1",))

    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    assert "UNKNOWN" in out
    pid = _pid(out)
    rc, out, err = _run(db, ["sync", "--apply", pid])
    assert (rc, err) == (0, "")
    con = store.connect(db)
    assert [row["provider_id"] for row in store.list_untracked(con)] == ["i-old"]
    assert [row["field"] for row in store.list_drift(con)] == ["size_slug"]
    assert [(row["account"], row["region"]) for row in store.get_sync_runs(con)] == [
        ("kevin", "eu-west-1"),
    ]
    assert store.get_card(con, "box-one")["state"] == "running"
    con.close()


def test_two_accounts_and_regions_get_one_sync_run_each(tmp_path):
    db = tmp_path / "ops.db"
    stub = _aws([
        _inst("i-1", "one", account="kevin", region="eu-west-1"),
        _inst("i-2", "two", account="kevin", region="us-east-1"),
        _inst("i-3", "three", account="default", region="eu-west-1"),
        _inst("i-4", "four", account="default", region="us-east-1"),
    ], regions=("eu-west-1", "us-east-1"))
    rc, out, err = _run(db, ["sync"])
    assert (rc, err) == (0, "")
    pid = _pid(out)
    con = store.connect(db)
    rows = store.get_sync_runs(con)
    assert [(row["account"], row["region"], row["at"], row["proposal_id"],
             row["calls"], row["denied"]) for row in rows] == [
        ("default", "eu-west-1", NOW, pid, 2, 0),
        ("default", "us-east-1", NOW, pid, 2, 0),
        ("kevin", "eu-west-1", NOW, pid, 2, 0),
        ("kevin", "us-east-1", NOW, pid, 2, 0),
    ]
    con.close()
    assert len(stub.calls) == 6      # two regions calls, four list calls


def test_later_sync_clears_findings_for_that_scope_only(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1", size_slug="t3.micro")
    _card(db, "us-card", region="us-east-1", incarnation="i-7")
    _aws([_inst("i-9", "stray-box", size_slug="t3.nano")], regions=("eu-west-1", "us-east-1"))
    first = _pid(_run(db, ["sync", "--account", "kevin"])[1])
    assert _run(db, ["sync", "--apply", first])[0] == 0
    con = store.connect(db)
    assert [row["provider_id"] for row in store.list_untracked(con)] == ["i-9"]
    con.close()

    # Findings in the OTHER scope are seeded after the first apply, so the second
    # successful sync can only clear the eu-west-1 scope.
    con = store.connect(db)
    store.replace_untracked(con, "kevin", "us-east-1", [
        {"provider_id": "i-other", "provider": "aws", "state": "running"},
    ], now=NOW)
    store.replace_drift(con, "kevin", "us-east-1", [
        {"card": "us-card", "field": "state", "cloud_value": "x", "card_value": "y"},
    ], now=NOW)
    con.close()

    _aws([], regions=("eu-west-1", "us-east-1"))
    second = _pid(_run(db, ["sync", "--account", "kevin", "--region", "eu-west-1"])[1])
    assert _run(db, ["sync", "--apply", second])[0] == 0
    con = store.connect(db)
    assert [row["provider_id"] for row in store.list_untracked(con)] == ["i-other"]
    # The untouched scope's drift survives; the rescanned scope may store its own.
    assert "us-card" in {row["card"] for row in store.list_drift(con)}
    con.close()


def test_selection_flags_refusals_and_region_skip(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, kind="droplet", account="do-prod", region="sgp1")
    aws = _aws([])
    _do([])
    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    con = store.connect(db)
    assert [(row["account"], row["region"]) for row in store.get_sync_runs(con)] == [
        ("kevin", "eu-west-1"),
    ]
    con.close()

    rc, out, err = _run(db, ["sync", "--provider", "digitalocean"])
    assert (rc, err) == (0, "")
    con = store.connect(db)
    assert all(row["account"] == "do-prod" for row in store.get_sync_runs(con) if
               row["account"] != "kevin")
    con.close()

    aws.calls.clear()
    rc, out, err = _run(db, ["sync", "--region", "eu-west-1", "--account", "kevin"])
    assert (rc, err) == (0, "")
    assert all(call[0] == "list_instances" for call in aws.calls)
    assert len(aws.calls) == 1

    aws.calls.clear()
    rc, out, err = _run(db, ["sync", "--account", "nobody"])
    assert rc == 1 and out == "" and "--provider" in err
    assert aws.calls == []
    rc, out, err = _run(db, ["sync", "--apply", "xyz", "--max-age", "5m"])
    assert rc == 1 and out == "" and "usage" in err or rc == 1 and "--max-age" in err
    assert aws.calls == []


def test_unknown_expired_and_already_applied(tmp_path):
    db = tmp_path / "ops.db"
    stub = _aws([
        _inst("i-1", "box-one", state="stopped"),
        _inst("i-8", "stray-box"),
    ])
    rc, out, err = _run(db, ["sync", "--apply", "not-a-proposal"])
    assert rc == 1 and out == "" and "no proposal" in err
    assert stub.calls == []

    _card(db, incarnation="i-1")
    pid = _pid(_run(db, ["sync"])[1])
    stub.calls.clear()
    rc, out, err = _run(db, ["sync", "--apply", pid], now=EXPIRY)
    assert rc == 1 and out == "" and "expired" in err
    assert stub.calls == []                      # expiry is refused before any cloud call

    assert _run(db, ["sync", "--apply", pid])[0] == 0
    before = _snapshot(db)
    stub.calls.clear()
    rc, out, err = _run(db, ["sync", "--apply", pid])
    assert (rc, err) == (0, "")
    assert out.strip() == "already applied"
    assert _snapshot(db) == before


def test_json_shapes_and_list_key(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1", address="1.1.1.1")
    stub = _aws([_inst("i-1", "box-one", state="stopped", address="2.2.2.2"),
                 _inst("i-8", "stray-box")])
    bare_before = _snapshot(db)
    rc, out, err = _run(db, ["sync", "--json", "--account", "kevin"])
    assert (rc, err) == (0, "")
    data = json.loads(out)
    assert data["ok"] is True and data["exit"] == 0 and data["fresh"] is False
    assert data["proposal"]["id"] == _pid(_run(db, ["sync", "--account", "kevin"])[1])
    assert data["proposal"]["expires_at"] == EXPIRY
    assert (data["proposal"]["calls"], data["proposal"]["denied"]) == (2, 0)
    assert len(data["proposal"]["scopes"]) == 1
    assert all("detail" in change for change in data["proposal"]["changes"])
    assert _snapshot(db)["cards"] == bare_before["cards"]

    pid = data["proposal"]["id"]
    rc, out, err = _run(db, ["sync", "--apply", pid, "--json"])
    assert (rc, err) == (0, "")
    applied = json.loads(out)
    assert applied == {
        "ok": True, "exit": 0, "applied": pid,
        "written": {"observe": 1, "new_incarnation": 0, "untracked": 1, "drift": 1},
    }

    rc, out, err = _run(db, ["list", "--json"])
    assert (rc, err) == (0, "")
    listed = json.loads(out)
    assert listed["sync"] == {"oldest_age_s": 0, "scopes": 1, "drift": 1, "untracked": 1}
    assert listed["summary"]["cards_total"] == 1
    assert listed["summary"]["unpriced"] == 1
    assert listed["summary"]["dollars_per_day"] == 0.0

    stub.set_instances([_inst("i-1", "box-one", state="stopped", address="3.3.3.3")])
    rc, out, err = _run(db, ["sync", "--apply", pid, "--json"])
    assert rc == 1 and err == ""
    changed = json.loads(out)
    assert (changed["ok"], changed["exit"], changed["rule"]) == (False, 1, "changed")
    assert changed["error"] and changed["proposal"]["id"] != pid


def test_list_output_is_byte_identical_without_sync_runs(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    before_text = _run(db, ["list"])[1]
    before_json = json.loads(_run(db, ["list", "--json"])[1])
    con = store.connect(db)
    store.put_proposal(con, "sync", {"changes": []}, proposal_id="p0", now=NOW)
    con.close()
    assert _run(db, ["list"])[1] == before_text
    assert json.loads(_run(db, ["list", "--json"])[1]) == before_json


# --- criteria gap tests (parent, OPS-5/OPS-6 close): A15, A16, A17, A80 -----------------

def test_denied_call_is_unknown_and_moves_no_card_to_destroyed(tmp_path):
    """A15: a denied list call is named UNKNOWN and its card is never moved to destroyed."""
    db = tmp_path / "ops.db"
    _card(db, "us-card", region="us-east-1", incarnation="i-7")
    _aws([], regions=("us-east-1",), denied=("list_instances:us-east-1",))

    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    assert "UNKNOWN  aws kevin/us-east-1 list_instances: denied by the stub" in out
    assert _run(db, ["sync", "--apply", _pid(out)])[0] == 0
    con = store.connect(db)
    try:
        assert store.get_card(con, "us-card")["state"] == "running"
        assert store.list_drift(con) == []
    finally:
        con.close()


def test_three_instances_two_known_list_exactly_one_untracked(tmp_path):
    """A16: three cloud instances, two known to the registry: one untracked, registry unchanged."""
    db = tmp_path / "ops.db"
    _card(db, "box-one", incarnation="i-1")
    _card(db, "box-two", incarnation="i-2")
    _aws([_inst("i-1", "box-one"), _inst("i-2", "box-two"), _inst("i-3", "stray-box")])
    before = _snapshot(db)

    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    untracked = [line for line in out.splitlines() if line.startswith("untracked")]
    assert len(untracked) == 1 and " i-3 " in untracked[0]
    after = _snapshot(db)
    for table in ("cards", "mounts", "incarnations", "log"):
        assert after[table] == before[table]


def test_destroyed_instance_with_no_record_is_not_listed_untracked(tmp_path):
    """A17: a destroyed or terminated cloud instance with no record is not an untracked card."""
    db = tmp_path / "ops.db"
    _aws([_inst("i-5", "gone-box", state="destroyed")])

    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    assert "i-5" not in out and "untracked" not in out
    assert _run(db, ["sync", "--apply", _pid(out)])[0] == 0
    con = store.connect(db)
    try:
        assert store.list_untracked(con) == []
    finally:
        con.close()


def test_applied_clean_rescan_clears_untracked_and_drift_of_its_scope(tmp_path):
    """A80: a later applied sync of the same scope that finds nothing leaves no rows for it."""
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    _aws([_inst("i-1", "box-one", state="stopped"), _inst("i-8", "stray-box")])
    first = _pid(_run(db, ["sync", "--account", "kevin"])[1])
    assert _run(db, ["sync", "--apply", first])[0] == 0
    con = store.connect(db)
    try:
        assert len(store.list_untracked(con)) == 1 and len(store.list_drift(con)) == 1
    finally:
        con.close()

    _aws([_inst("i-1", "box-one", state="running")])
    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    assert _run(db, ["sync", "--apply", _pid(out)])[0] == 0
    con = store.connect(db)
    try:
        assert store.list_untracked(con) == [] and store.list_drift(con) == []
    finally:
        con.close()
