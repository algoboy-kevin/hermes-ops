"""OPS-26: the diagnosis a failed `run`/`ssh`/`tunnel` adds — stubs only.

The public surface only: `cli.run([...], db=..., now=..., tty=..., env={})`, a
`StubSsh` registered through `sshrun.set_runner`, a `StubProvider` through
`providers.register` and a `StubEgress` through `egress.set_source`. `conftest`
resets all three, so nothing here dials a host, a cloud or checkip.
"""

from __future__ import annotations

import json

import pytest

import cli
import egress
import probe
import providers
import sshrun
import store

NOW = "2026-11-28T10:00:00Z"
FRESH_AT = "2026-11-28T09:58:00Z"      # 120 s before NOW: no refresh provider read
CREATED = "2026-11-27T10:00:00Z"
NAME = "gms-recorder"
KEY = "/keys/gms.pem"
SPEC = "8080:localhost:80"
ACCOUNT = "aws-prod"
REGION = "eu-west-1"
PID = "i-1"

NOT_ALLOWED = [
    "diagnosis  instance i-1 is running",
    "diagnosis  your address is 203.0.113.7",
    "diagnosis  port 22 is open to: 198.51.100.0/28  (group sg-123)",
    "diagnosis  your address is NOT allowed on port 22",
    "diagnosis  fix (printed, not run): aws --profile aws-prod --region eu-west-1"
    " ec2 authorize-security-group-ingress --group-id sg-123 --protocol tcp"
    " --port 22 --cidr 203.0.113.7/32",
]


# --- helpers ---------------------------------------------------------------------

def _run(db, argv, *, tty=False, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=tty, env={})


def _card(db, *, card_type="ec2", account=ACCOUNT, region=REGION, name=NAME,
          state="running", address="10.0.0.4", route=None, allow_run=None,
          observed_at=FRESH_AT, incarnation=PID):
    con = store.connect(db)
    try:
        fields = {
            "type": card_type, "account": account, "region": region,
            "login_user": "ubuntu", "ssh_port": "22", "key_pointer": KEY,
        }
        if route is not None:
            fields["route"] = route
        if allow_run is not None:
            fields["allow_run"] = allow_run
        store.add_card(con, name, fields, now=CREATED)
        if state == "stopped":
            store.observe_card(con, name, {"state": "running", "address": address},
                               how="seed", incarnation=incarnation, now=observed_at)
            store.observe_card(con, name, {"state": "stopped"}, how="seed", now=observed_at)
        elif state != "drafted":
            observed = {"state": state}
            if address is not None:
                observed["address"] = address
            store.observe_card(con, name, observed, how="seed", incarnation=incarnation,
                               now=observed_at)
    finally:
        con.close()


def _inst(provider="aws", account=ACCOUNT, region=REGION, provider_id=PID,
          state="running", address="10.0.0.4"):
    return providers.Instance(provider=provider, account=account, region=region,
                              provider_id=provider_id, name=NAME, state=state,
                              address=address)


def _aws(instances=(), denied=()):
    stub = providers.StubProvider(provider="aws", instances=list(instances),
                                  denied=denied)
    providers.register("aws", stub)
    return stub


def _do(instances=(), denied=()):
    stub = providers.StubProvider(provider="digitalocean", instances=list(instances),
                                  denied=denied)
    providers.register("digitalocean", stub)
    return stub


class _NoIngress(providers.StubProvider):
    """The real AWS provider today: everything but the scripted calls is OPS-24."""

    def ingress_sources(self, account, region, provider_id):
        self.calls.append(("ingress_sources", account, region, provider_id))
        raise NotImplementedError("Provider.ingress_sources")


class _Recorder(egress.EgressSource):
    """A source that counts how often the diagnosis asked for the address."""

    def __init__(self, ip="203.0.113.7"):
        self.ip = ip
        self.asked = 0

    def address(self):
        self.asked += 1
        return self.ip


class _RaisingSsh(sshrun.StubSsh):
    """A hand-over that fails before the terminal is taken: `interactive` raises."""

    def interactive(self, argv):
        self.calls.append(("interactive", list(argv)))
        raise self.error


def _egress(ip="203.0.113.7"):
    source = _Recorder(ip)
    egress.set_source(source)
    return source


def _target(host="10.0.0.4"):
    return probe.target_for({"address": host, "ssh_port": 22, "login_user": "ubuntu",
                             "key_pointer": KEY})


def _stub_ssh(script=None):
    stub = sshrun.StubSsh(script=script)
    sshrun.set_runner(stub)
    return stub


def _log(db, name=NAME):
    con = store.connect(db)
    try:
        return store.get_log(con, name, limit=10 ** 6)
    finally:
        con.close()


def _run_rows(db, name=NAME):
    return [row for row in _log(db, name) if row["kind"] == "run"]


def _card_row(db, name=NAME):
    con = store.connect(db)
    try:
        return dict(store.get_card(con, name))
    finally:
        con.close()


def _refused_255(stderr="ssh: connect to host 10.0.0.4 port 22: Connection refused"):
    return {"nproc": sshrun.SshResult(255, "", stderr)}


# --- A85: `run` on an AWS card ----------------------------------------------------

def test_run_failure_diagnoses_the_card_and_prints_the_fix(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    _stub_ssh(_refused_255())

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out) == (1, "")
    lines = err.splitlines()
    assert lines[0] == (
        "refused: ssh exited rc 255: ssh: connect to host 10.0.0.4 port 22:"
        " Connection refused | try: " + sshrun.ssh_print(_target(), accept_new=True)
    )
    assert lines[1:] == NOT_ALLOWED
    # never a cloud write: describe and ingress_sources, nothing else
    assert prov.calls == [("describe", ACCOUNT, REGION, PID),
                          ("ingress_sources", ACCOUNT, REGION, PID)]
    assert [row["new"] for row in _run_rows(db)] == ["nproc"]   # OPS-9's own row


def test_run_failure_with_an_ssh_error_diagnoses_too(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    stub = sshrun.StubSsh(error=sshrun.SshError("timeout", "no route to host"))
    sshrun.set_runner(stub)

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out) == (1, "")
    lines = err.splitlines()
    assert lines[0].startswith("refused: ssh timeout: no route to host | try: ssh ")
    assert lines[1:] == NOT_ALLOWED
    assert prov.calls == [("describe", ACCOUNT, REGION, PID),
                          ("ingress_sources", ACCOUNT, REGION, PID)]


def test_run_failure_on_an_allowed_address_prints_no_fix(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("203.0.113.0/24",))
    _egress()
    _stub_ssh(_refused_255())

    rc, _out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    assert "diagnosis  your address is allowed on port 22; the cause is elsewhere" in err
    assert "authorize" not in err
    assert prov.calls == [("describe", ACCOUNT, REGION, PID),
                          ("ingress_sources", ACCOUNT, REGION, PID)]


def test_run_failure_when_the_provider_says_stopped_adds_the_not_running_verdict(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)                                    # the card still says running (fresh)
    _aws([_inst(state="stopped")])
    _egress()
    _stub_ssh(_refused_255())

    rc, _out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    lines = err.splitlines()
    assert lines[1] == "diagnosis  instance i-1 is stopped"
    assert lines[4] == ("diagnosis  the provider reports the instance stopped, not"
                        " running; try: hermes ops sync")


def test_a_changed_host_key_gets_no_diagnosis(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    source = _egress()
    banner = (
        "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
        "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
        "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    )
    _stub_ssh({"nproc": sshrun.SshResult(255, "", banner)})

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out) == (1, "")
    assert err == (
        "refused: the host key of 10.0.0.4 changed; if the instance was replaced,"
        " run: ssh-keygen -R 10.0.0.4 | try: ssh-keygen -R 10.0.0.4\n"
    )
    assert "diagnosis" not in err
    assert prov.calls == [] and source.asked == 0


def test_a_successful_run_prints_no_diagnosis(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    source = _egress()
    _stub_ssh({"nproc": sshrun.SshResult(0, "4\n", "")})

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out, err) == (0, "4\n", "")
    assert "diagnosis" not in out and "diagnosis" not in err
    assert prov.calls == [] and source.asked == 0


def test_run_json_refusal_keeps_the_diagnosis_inside_the_error_string(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    _stub_ssh(_refused_255())

    rc, out, err = _run(db, ["run", NAME, "--json", "--", "nproc"])

    assert (rc, err) == (1, "")
    payload = json.loads(out)
    assert set(payload) == {"ok", "exit", "error", "rule"}
    assert (payload["ok"], payload["exit"], payload["rule"]) == (False, 1, "ssh")
    assert payload["error"].splitlines()[0].startswith("ssh exited rc 255:")
    assert payload["error"].splitlines()[1:] == NOT_ALLOWED
    assert prov.calls == [("describe", ACCOUNT, REGION, PID),
                          ("ingress_sources", ACCOUNT, REGION, PID)]


# --- the hand-over: `ssh` and `tunnel` --------------------------------------------

def test_ssh_hand_over_rc_255_prints_the_diagnosis_on_stderr(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    stub = _stub_ssh()
    stub.interactive_rc = 255

    rc, out, err = _run(db, ["ssh", NAME], tty=True)

    assert (rc, out) == (255, "")
    assert err.splitlines() == NOT_ALLOWED
    assert err.endswith("\n")
    assert prov.calls == [("describe", ACCOUNT, REGION, PID),
                          ("ingress_sources", ACCOUNT, REGION, PID)]


def test_ssh_hand_over_an_ssh_error_diagnoses_like_run(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _aws([_inst()]).set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    sshrun.set_runner(_RaisingSsh(
        error=sshrun.SshError("timeout", "no route to host")))

    rc, out, err = _run(db, ["ssh", NAME], tty=True)

    assert (rc, out) == (1, "")
    lines = err.splitlines()
    assert lines[0].startswith("refused: ssh timeout: no route to host | try: ssh ")
    assert lines[1:] == NOT_ALLOWED


def test_tunnel_hand_over_rc_255_prints_the_diagnosis(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _aws([_inst()]).set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    stub = _stub_ssh()
    stub.interactive_rc = 255

    rc, out, err = _run(db, ["tunnel", NAME, "-L", SPEC], tty=False)

    assert (rc, out) == (255, "")
    assert err.splitlines() == NOT_ALLOWED


def test_ssh_json_rc_255_gains_the_diagnosis_key(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _aws([_inst()]).set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    stub = _stub_ssh()
    stub.interactive_rc = 255

    rc, out, err = _run(db, ["ssh", NAME, "--json"], tty=True)

    assert (rc, err) == (255, "")
    payload = json.loads(out)
    assert payload["diagnosis"] == NOT_ALLOWED
    assert (payload["ok"], payload["exit"], payload["verb"]) == (False, 255, "ssh")
    assert payload["argv"] == sshrun.ssh_argv(_target(), None, tty=True, accept_new=True)


# --- what the diagnosis must survive ----------------------------------------------

def test_a_digitalocean_card_names_the_firewall_and_never_aws(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, card_type="droplet", account="do-prod", region="sgp1")
    prov = _do([_inst(provider="digitalocean", account="do-prod", region="sgp1")])
    _egress()
    _stub_ssh(_refused_255())

    rc, _out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    assert ("diagnosis  DigitalOcean cloud firewalls are not read in v0.2.0; check the"
            " firewall of droplet i-1 for 203.0.113.7/32") in err
    assert "aws" not in err
    assert prov.calls == [("describe", "do-prod", "sgp1", PID)]   # no ingress read


def test_a_denied_describe_is_reported_and_the_rest_is_still_printed(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()], denied=("describe",))
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    _stub_ssh(_refused_255())

    rc, _out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    lines = err.splitlines()
    assert lines[1].startswith("diagnosis  UNKNOWN describe:")
    assert "denied by the stub" in lines[1]
    assert lines[2] == "diagnosis  your address is 203.0.113.7"
    assert lines[3].startswith("diagnosis  port 22 is open to: 198.51.100.0/28")
    assert "authorize-security-group-ingress" in err


def test_an_ingress_the_provider_cannot_read_yet_says_ops24(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    providers.register("aws", _NoIngress(provider="aws", instances=[_inst()]))
    _egress()
    _stub_ssh(_refused_255())

    rc, _out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    assert ("diagnosis  UNKNOWN ingress_sources: not available yet (OPS-24)") in err
    assert "authorize" not in err
    assert "diagnosis  your address is 203.0.113.7" in err


def test_an_egress_error_is_reported_and_no_verdict_is_guessed(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _aws([_inst()]).set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    egress.set_source(egress.StubEgress(error=egress.EgressError("curl exited rc 6")))
    _stub_ssh(_refused_255())

    rc, _out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    lines = err.splitlines()
    assert lines[2] == "diagnosis  UNKNOWN egress: curl exited rc 6"
    assert "port 22 is open to: 198.51.100.0/28" in err
    assert not any("allowed on port 22" in line for line in lines)
    assert not any("authorize" in line for line in lines)


def test_a_card_with_no_instance_id_says_which_fact_is_missing(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation=None)
    prov = _aws([_inst()])
    _egress()
    _stub_ssh(_refused_255())

    rc, _out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    assert err.splitlines()[1:] == ["diagnosis  UNKNOWN describe: %s has no instance id"
                                    % NAME]
    assert prov.calls == []


def test_a_spec_refusal_before_a_connection_gets_no_diagnosis(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    source = _egress()
    _stub_ssh()

    rc, _out, err = _run(db, ["tunnel", NAME, "-L", "8080:x", "--print"])

    assert rc == 1
    assert "needs -L" in err and "diagnosis" not in err
    assert prov.calls == [] and source.asked == 0


@pytest.mark.parametrize("label,argv,setup,expected", [
    ("state", ["run", NAME, "--", "nproc"],
     lambda db: _card(db, state="stopped"), "needs running"),
    ("allow_run", ["run", NAME, "--", "nproc"],
     lambda db: _card(db, allow_run="no"), "allow_run=no"),
    ("no_address", ["ssh", NAME],
     lambda db: _card(db, address=None), "has no address"),
    ("no_tty", ["ssh", NAME],
     lambda db: _card(db), "needs a terminal"),
])
def test_refusals_before_a_connection_have_no_diagnosis(tmp_path, label, argv, setup,
                                                       expected):
    db = tmp_path / ("%s.db" % label)
    setup(db)
    prov = _aws([_inst()])
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    source = _egress()
    stub = _stub_ssh()

    rc, out, err = _run(db, argv, tty=False)

    assert (rc, out) == (1, "")
    assert expected in err and "diagnosis" not in err
    assert prov.calls == [] and source.asked == 0 and stub.calls == []


def test_the_diagnosis_writes_nothing_but_the_run_row(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _aws([_inst()]).set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    _stub_ssh(_refused_255())
    before_rows = _log(db)
    before_card = _card_row(db)

    rc, _out, _err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    after_rows = _log(db)
    assert after_rows[1:] == before_rows
    assert (after_rows[0]["kind"], after_rows[0]["new"]) == ("run", "nproc")
    assert _card_row(db) == before_card


# --- parent gap test (OPS-26 review): the UNKNOWN prefix is printed once ---------------

def test_a_denied_describe_has_one_unknown_prefix_only(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    prov = _aws([_inst()], denied=("describe", "ingress_sources"))
    prov.set_ingress(PID, "sg-123", ("198.51.100.0/28",))
    _egress()
    _stub_ssh(_refused_255())

    rc, _out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert rc == 1
    assert "diagnosis  UNKNOWN describe: denied by the stub (denied)" in err.splitlines()
    assert "diagnosis  UNKNOWN ingress_sources: denied by the stub (denied)" in err.splitlines()
    assert "UNKNOWN describe: UNKNOWN" not in err
