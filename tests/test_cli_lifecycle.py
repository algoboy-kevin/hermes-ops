"""End-to-end `hermes ops start|stop` tests: stub providers, tmp stores, fixed clocks.

Every provider in this file is a StubProvider registered for the test; conftest
resets the registry afterwards and bombs spawn.run_command, so these tests can
never start a process or touch the owner's accounts. The clock is always passed
in, and the store always lives under tmp_path.
"""

from __future__ import annotations

import json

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


def _aws(instances=(), regions=("eu-west-1",), denied=(), start_address=None):
    stub = providers.StubProvider(provider="aws", instances=list(instances),
                                  regions=None if regions is None else list(regions),
                                  denied=denied, start_address=start_address)
    providers.register("aws", stub)
    return stub


def _do(instances=(), regions=("sgp1",), denied=(), start_address=None):
    stub = providers.StubProvider(provider="digitalocean", instances=list(instances),
                                  regions=None if regions is None else list(regions),
                                  denied=denied, start_address=start_address)
    providers.register("digitalocean", stub)
    return stub


def _inst(provider_id, name=None, state="running", account="kevin", region="eu-west-1",
          **extra):
    return providers.Instance(
        provider="aws" if account != "do-prod" else "digitalocean", account=account,
        region=region, provider_id=provider_id, name=name, state=state, **extra,
    )


def _plan_id(out):
    """The plan id from the dry run's `apply:` line (the last line)."""
    apply = [line for line in out.splitlines() if line.startswith("apply: ")]
    assert len(apply) == 1, out
    return apply[0].split()[-1]


def _proposals(db):
    con = store.connect(db)
    try:
        rows = con.execute(
            "SELECT id, kind, body, created_at, expires_at, applied_at FROM proposal"
            " ORDER BY rowid"
        ).fetchall()
    finally:
        con.close()
    proposals = []
    for row in rows:
        entry = dict(row)
        entry["body"] = json.loads(entry["body"])
        proposals.append(entry)
    return proposals


def _card_row(db, name="box-one"):
    con = store.connect(db)
    try:
        return dict(store.get_card(con, name))
    finally:
        con.close()


def _calls(stub):
    return [call[0] for call in stub.calls]


# --- A30: the dry run ------------------------------------------------------------

def test_stop_dry_run_prints_the_plan_and_sends_only_describe(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    stub = _aws([_inst("i-1", "box-one", address="1.1.1.1")])

    rc, out, err = _run(db, ["stop", "box-one"])

    assert (rc, err) == (0, "")
    pid = _plan_id(out)
    assert out.splitlines() == [
        "stop box-one: plan %s  (valid until %s)" % (pid, EXPIRY),
        "target  aws kevin/eu-west-1 i-1 box-one",
        "state  running",
        "billing  compute stops; EBS volumes keep billing",
        "apply: hermes ops stop box-one --yes --plan %s" % pid,
    ]
    assert stub.calls == [("describe", "kevin", "eu-west-1", "i-1")]
    card = _card_row(db)
    assert (card["state"], card["address"]) == ("running", "1.1.1.1")


def test_the_dry_run_stores_one_proposal_row_and_nothing_else(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["stop", "box-one"])

    assert (rc, err) == (0, "")
    pid = _plan_id(out)
    rows = _proposals(db)
    assert len(rows) == 1
    assert (rows[0]["id"], rows[0]["kind"], rows[0]["expires_at"], rows[0]["applied_at"]) \
        == (pid, "stop", EXPIRY, None)
    assert rows[0]["body"]["card"] == "box-one" and rows[0]["created_at"] == NOW
    assert rows[0]["body"]["services"] == []


# --- A32: mounts ------------------------------------------------------------------

def test_the_dry_run_lists_each_mount_before_the_apply_line(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    con = store.connect(db)
    store.observe_card(con, "box-one", {}, how="seed", mounts={"gms": "82ddc55"}, now=NOW)
    store.set_card(con, "box-one", {}, mounts={"quant": "v3-1"}, now=NOW)
    con.close()
    _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["stop", "box-one"])

    assert (rc, err) == (0, "")
    lines = out.splitlines()
    mounts = [line for line in lines if line.startswith("mount  ")]
    assert mounts == ["mount  gms  82ddc55  observed", "mount  quant  v3-1  declared"]
    assert lines.index(mounts[0]) < lines.index(mounts[1]) < len(lines) - 1
    assert lines[-1].startswith("apply: hermes ops stop box-one --yes --plan ")
    body = _proposals(db)[0]["body"]
    assert body["mounts"] == [
        {"product": "gms", "build_tag": "82ddc55", "source": "observed"},
        {"product": "quant", "build_tag": "v3-1", "source": "declared"},
    ]


# --- A33: a start that works ------------------------------------------------------

def test_start_yes_prints_and_stores_the_new_address(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, state="stopped", incarnation="i-1", address="9.9.9.9")
    _aws([_inst("i-1", "box-one", state="stopped", address=None)],
         start_address="10.0.0.9")
    pid = _plan_id(_run(db, ["start", "box-one"])[1])

    rc, out, err = _run(db, ["start", "box-one", "--yes", "--plan", pid])

    assert (rc, err) == (0, "")
    assert out.splitlines() == ["start box-one: running", "address  10.0.0.9"]
    card = _card_row(db)
    assert (card["state"], card["address"]) == ("running", "10.0.0.9")
    assert card["last_observed_how"] == "start %s" % pid
    assert _proposals(db)[0]["applied_at"] == NOW


def test_stop_never_writes_an_address(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1", address="9.9.9.9")
    _aws([_inst("i-1", "box-one", address="1.1.1.1")])
    pid = _plan_id(_run(db, ["stop", "box-one"])[1])

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid])

    assert (rc, err) == (0, "")
    assert out.splitlines() == ["stop box-one: stopped"]
    card = _card_row(db)
    assert (card["state"], card["address"]) == ("stopped", "9.9.9.9")
    assert card["last_observed_how"] == "stop %s" % pid


# --- A31: drift -------------------------------------------------------------------

def test_yes_refuses_drift_when_the_live_state_disagrees(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one", state="running")])
    pid = _plan_id(_run(db, ["stop", "box-one"])[1])
    stub.set_instances([_inst("i-1", "box-one", state="stopped")])

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: box-one is recorded running but the provider reports stopped;"
        " try: hermes ops sync"
    )
    assert "stop" not in _calls(stub)
    assert _proposals(db)[0]["applied_at"] is None


# --- A86: --yes needs --plan, a plan needs this card ------------------------------

def test_yes_without_a_plan_is_refused_and_sends_nothing(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["stop", "box-one", "--yes"])

    assert rc == 1 and out == ""
    assert err.strip() == "refused: --yes needs --plan ID; try: hermes ops stop box-one"
    assert stub.calls == [] and _proposals(db) == []


def test_a_plan_of_another_card_is_refused_and_sends_nothing(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, "box-one", incarnation="i-1")
    _card(db, "box-two", incarnation="i-2")
    stub = _aws([_inst("i-1", "box-one"), _inst("i-2", "box-two")])
    other = _plan_id(_run(db, ["stop", "box-two"])[1])
    stub.calls.clear()

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", other])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: plan %s is for stop box-two; try: hermes ops stop box-one" % other
    )
    assert stub.calls == []                    # no further provider call at all
    assert [row["applied_at"] for row in _proposals(db)] == [None]


def test_plan_without_yes_is_refused_and_sends_nothing(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one")])
    pid = _plan_id(_run(db, ["stop", "box-one"])[1])
    stub.calls.clear()

    rc, out, err = _run(db, ["stop", "box-one", "--plan", pid])

    assert rc == 1 and out == ""
    assert err.strip() == ("refused: --plan needs --yes; drop --plan to get a plan;"
                           " try: hermes ops stop --help")
    assert stub.calls == []


# --- A87: expiry at exactly fifteen minutes --------------------------------------

def test_a_plan_used_at_exactly_fifteen_minutes_is_expired(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one")])
    rc, out, err = _run(db, ["stop", "box-one"])
    assert (rc, err) == (0, "")
    pid = _plan_id(out)
    assert "(valid until %s)" % EXPIRY in out

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid], now=EXPIRY)

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: plan %s expired at %s; try: hermes ops stop box-one" % (pid, EXPIRY)
    )
    assert "stop" not in _calls(stub)
    assert _proposals(db)[0]["applied_at"] is None


def test_a_new_dry_run_after_the_expiry_gives_a_new_plan_id(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    _aws([_inst("i-1", "box-one")])
    first = _plan_id(_run(db, ["stop", "box-one"])[1])

    rc, out, err = _run(db, ["stop", "box-one"], now=EXPIRY)

    assert (rc, err) == (0, "")
    second = _plan_id(out)
    assert second != first
    assert len(_proposals(db)) == 2


# --- the plan checks: kind, replay, unchanged -------------------------------------

def test_a_start_plan_is_refused_for_stop(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, state="stopped", incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one", state="stopped")])
    start_plan = _plan_id(_run(db, ["start", "box-one"])[1])
    con = store.connect(db)
    store.observe_card(con, "box-one", {"state": "running"}, how="seed", now=NOW)
    con.close()
    stub.set_instances([_inst("i-1", "box-one", state="running")])
    stub.calls.clear()

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", start_plan])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: plan %s is for start box-one; try: hermes ops stop box-one" % start_plan
    )
    assert stub.calls == []


def test_a_used_plan_is_refused_as_applied(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one", state="running")])
    pid = _plan_id(_run(db, ["stop", "box-one"])[1])
    assert _run(db, ["stop", "box-one", "--yes", "--plan", pid])[0] == 0
    # Put the card back where the plan was taken, so only `applied` can refuse it.
    con = store.connect(db)
    store.observe_card(con, "box-one", {"state": "running"}, how="seed", now=NOW)
    con.close()
    stub.set_instances([_inst("i-1", "box-one", state="running")])
    stub.calls.clear()

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: plan %s was already used; try: hermes ops stop box-one" % pid
    )
    assert stub.calls == []


def test_a_replaced_instance_is_refused_as_changed(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one")])
    pid = _plan_id(_run(db, ["stop", "box-one"])[1])
    con = store.connect(db)
    store.observe_card(con, "box-one", {"state": "running"}, how="seed",
                       incarnation="i-9", now=NOW)
    con.close()
    stub.set_instances([_inst("i-9", "box-one")])
    stub.calls.clear()

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: the instance changed since plan %s; try: hermes ops stop box-one" % pid
    )
    assert "stop" not in _calls(stub)
    assert _proposals(db)[0]["applied_at"] is None


def test_a_state_that_flipped_and_came_back_is_not_a_change(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one", state="running")])
    pid = _plan_id(_run(db, ["stop", "box-one"])[1])
    stub.set_instances([_inst("i-1", "box-one", state="stopped")])
    stub.set_instances([_inst("i-1", "box-one", state="running")])

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid])

    assert (rc, err) == (0, "")
    assert out.strip() == "stop box-one: stopped"


# --- preconditions ----------------------------------------------------------------

def test_an_unknown_card_is_refused(tmp_path):
    db = tmp_path / "ops.db"

    rc, out, err = _run(db, ["stop", "ghost-box"])

    assert rc == 1 and out == ""
    assert err.strip() == "refused: no card named 'ghost-box'; try: hermes ops list"
    assert _proposals(db) == []


def test_the_wrong_state_for_the_verb_is_refused(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1", state="running")
    stub = _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["start", "box-one"])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: box-one is running; start needs stopped; try: hermes ops show box-one"
    )
    assert stub.calls == []


def test_a_card_without_an_open_incarnation_is_refused(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, state="running")
    stub = _aws([])

    rc, out, err = _run(db, ["stop", "box-one"])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: box-one has no instance id; try: hermes ops adopt ID box-one"
        " or hermes ops observe box-one ... --incarnation ID"
    )
    assert stub.calls == [] and _proposals(db) == []


def test_a_denied_describe_is_unknown_and_writes_nothing(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    _aws([_inst("i-1", "box-one")], denied=("describe",))

    rc, out, err = _run(db, ["stop", "box-one"])

    assert rc == 1 and out == ""
    assert err.strip() == ("refused: UNKNOWN describe: denied by the stub (denied);"
                           " try: hermes ops sync")
    assert _proposals(db) == []


def test_an_instance_missing_from_its_region_is_not_found(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([])

    rc, out, err = _run(db, ["stop", "box-one"])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: provider id i-1 is not in kevin/eu-west-1; try: hermes ops sync"
    )
    assert stub.calls == [("describe", "kevin", "eu-west-1", "i-1")]
    assert _proposals(db) == []


def test_the_real_provider_refuses_a_malformed_id_before_any_process(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    # No stub registered: cloud.ensure_registered registers the real aws provider (OPS-24
    # implemented describe). `i-1` is not a real EC2 id, so it is refused before any argv
    # is built; the conftest bomb proves no process was started.
    rc, out, err = _run(db, ["stop", "box-one"])

    assert rc == 1 and out == ""
    assert err.strip() == ("refused: UNKNOWN describe: invalid instance id 'i-1';"
                           " try: hermes ops sync")
    assert _proposals(db) == []


# --- the wait ---------------------------------------------------------------------

class _StuckStart(providers.StubProvider):
    """A provider whose start returns but never reaches `running`."""

    def start(self, account, region, provider_id):
        self._record("start", account, region, provider_id)


def test_unconfirmed_when_start_never_reaches_running(tmp_path, monkeypatch):
    import lifecycle

    db = tmp_path / "ops.db"
    _card(db, state="stopped", incarnation="i-1")
    stub = _StuckStart(provider="aws",
                       instances=[_inst("i-1", "box-one", state="stopped")])
    providers.register("aws", stub)
    sleeps = []
    monkeypatch.setattr(lifecycle, "sleep", lambda seconds: sleeps.append(seconds))
    pid = _plan_id(_run(db, ["start", "box-one"])[1])

    rc, out, err = _run(db, ["start", "box-one", "--yes", "--plan", pid])

    assert rc == 1 and out == ""
    assert err.strip() == (
        "refused: box-one is still stopped after 6 reads; plan %s was used;"
        " try: hermes ops sync" % pid
    )
    assert sleeps == [5, 5, 5, 5, 5]
    # dry-run read, the act path's fresh read, the start, then six reads back
    assert _calls(stub) == ["describe", "describe", "start"] + ["describe"] * 6
    assert _card_row(db)["state"] == "stopped"
    assert _proposals(db)[0]["applied_at"] == NOW     # the call did return


# --- --json -----------------------------------------------------------------------

def test_json_shapes_of_the_dry_run_and_the_success(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["stop", "box-one", "--json"])
    assert (rc, err) == (0, "")
    payload = json.loads(out)
    pid = payload["plan"]["id"]
    assert payload == {
        "ok": True, "exit": 0, "dry_run": True,
        "plan": {
            "id": pid, "verb": "stop", "expires_at": EXPIRY, "card": "box-one",
            "provider": "aws", "account": "kevin", "region": "eu-west-1",
            "provider_id": "i-1", "name": "box-one", "live_state": "running",
            "registry_state": "running",
            "billing": "compute stops; EBS volumes keep billing",
            "mounts": [], "services": [],
        },
    }

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid, "--json"])
    assert (rc, err) == (0, "")
    assert json.loads(out) == {
        "ok": True, "exit": 0, "dry_run": False, "card": "box-one", "verb": "stop",
        "state": "stopped", "address": None, "plan": pid,
    }


def test_json_refusals_carry_the_rule(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--json"])

    assert rc == 1 and err == ""
    assert json.loads(out) == {
        "ok": False, "exit": 1, "rule": "plan_required",
        "error": "--yes needs --plan ID; try: hermes ops stop box-one",
    }


# --- droplet billing --------------------------------------------------------------

def test_droplet_billing_lines_and_the_digitalocean_read(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, kind="droplet", account="do-prod", region="sgp1", incarnation="d-1")
    stub = _do([_inst("d-1", "gms-box", account="do-prod", region="sgp1",
                      address="10.0.0.4")], start_address="10.0.0.4")

    rc, out, err = _run(db, ["stop", "box-one"])
    assert (rc, err) == (0, "")
    assert "billing  a powered-off droplet still bills in full" in out
    assert "target  digitalocean do-prod/sgp1 d-1 gms-box" in out
    assert stub.calls == [("describe", "do-prod", "sgp1", "d-1")]

    pid = _plan_id(out)
    assert _run(db, ["stop", "box-one", "--yes", "--plan", pid])[0] == 0

    rc, out, err = _run(db, ["start", "box-one"])
    assert (rc, err) == (0, "")
    assert "billing  compute billing resumes" in out
    assert "state  stopped" in out


# --- the verb tree ----------------------------------------------------------------

def test_start_and_stop_are_no_longer_stub_verbs(tmp_path):
    assert cli.LIFECYCLE_VERBS == ("start", "stop")
    assert "start" not in cli.STUB_VERBS and "stop" not in cli.STUB_VERBS
    assert "start" in cli.VERB_NAMES and "stop" in cli.VERB_NAMES

    rc, out, err = _run(tmp_path / "ops.db", ["destroy", "box-one"])
    assert rc == 2 and out == ""
    assert err.startswith("hermes ops destroy: NOT IMPLEMENTED in v0.2.0")


# --- parent gap test (OPS-10 review): a failed write call leaves the plan unused ---------

def test_a_denied_write_call_refuses_and_leaves_the_plan_and_card_unused(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    stub = _aws([_inst("i-1", "box-one")], denied=("stop",))
    pid = _plan_id(_run(db, ["stop", "box-one"])[1])

    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid])
    assert rc == 1 and out == ""
    assert "UNKNOWN stop:" in err and "(denied)" in err
    assert [row["applied_at"] for row in _proposals(db)] == [None]
    assert _card_row(db)["state"] == "running"
    assert [call[0] for call in stub.calls].count("stop") == 1

    stub.denied = ()                                   # the cloud now allows it
    rc, out, err = _run(db, ["stop", "box-one", "--yes", "--plan", pid])
    assert (rc, err) == (0, "")
    assert out.strip() == "stop box-one: stopped"
    assert _card_row(db)["state"] == "stopped"
    assert [row["applied_at"] for row in _proposals(db)] == [NOW]


# --- OPS-25: the services the last check saw ---------------------------------------

SERVICES = "container:gms-recorder,container:rec-hub,unit:gms.service"


def _with_services(db, name="box-one", services=SERVICES):
    con = store.connect(db)
    try:
        store.observe_card(con, name, {"services": services}, how="seed", now=NOW)
    finally:
        con.close()


def test_the_stop_dry_run_lists_the_services_the_last_check_saw(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    con = store.connect(db)
    store.observe_card(con, "box-one", {}, how="seed", mounts={"gms": "82ddc55"}, now=NOW)
    store.set_card(con, "box-one", {}, mounts={"quant": "v3-1"}, now=NOW)
    con.close()
    _with_services(db)
    stub = _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["stop", "box-one"])

    assert (rc, err) == (0, "")
    pid = _plan_id(out)
    assert out.splitlines() == [
        "stop box-one: plan %s  (valid until %s)" % (pid, EXPIRY),
        "target  aws kevin/eu-west-1 i-1 box-one",
        "state  running",
        "billing  compute stops; EBS volumes keep billing",
        "mount  gms  82ddc55  observed",
        "mount  quant  v3-1  declared",
        "service  container:gms-recorder",
        "service  container:rec-hub",
        "service  unit:gms.service",
        "apply: hermes ops stop box-one --yes --plan %s" % pid,
    ]
    assert _proposals(db)[0]["body"]["services"] == [
        "container:gms-recorder", "container:rec-hub", "unit:gms.service"]
    assert stub.calls == [("describe", "kevin", "eu-west-1", "i-1")]


def test_the_start_dry_run_prints_no_services(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, state="stopped", incarnation="i-1")
    _with_services(db)
    _aws([_inst("i-1", "box-one", state="stopped")])

    rc, out, err = _run(db, ["start", "box-one"])

    assert (rc, err) == (0, "")
    assert not [line for line in out.splitlines() if line.startswith("service  ")]
    assert _proposals(db)[0]["body"]["services"] == []


def test_a_card_never_checked_prints_no_service_lines(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")                        # services stays NULL
    _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["stop", "box-one"])

    assert (rc, err) == (0, "")
    assert not [line for line in out.splitlines() if line.startswith("service  ")]
    assert _proposals(db)[0]["body"]["services"] == []


def test_the_stop_json_plan_carries_the_services(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1")
    _with_services(db)
    _aws([_inst("i-1", "box-one")])

    rc, out, err = _run(db, ["stop", "box-one", "--json"])

    assert (rc, err) == (0, "")
    assert json.loads(out)["plan"]["services"] == [
        "container:gms-recorder", "container:rec-hub", "unit:gms.service"]
