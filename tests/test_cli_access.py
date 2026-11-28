"""OPS-9: `ssh`, `run` and `tunnel` — stubs only, no ssh, no cloud, no process.

The public surface only: `cli.run([...], db=..., now=<fixed stamp>, tty=..., env={})`.
The ssh session is a `StubSsh` registered through `sshrun.set_runner`; the provider
is a `StubProvider` registered through `providers.register`, and conftest bombs
`spawn.run_command`/`spawn.run_interactive`, so a test that forgets a stub fails
loudly instead of dialling a host.
"""

from __future__ import annotations

import json

import pytest

import cli
import probe
import providers
import sshrun
import store

NOW = "2026-11-28T10:00:00Z"
FRESH_AT = "2026-11-28T09:58:00Z"      # 120 s before NOW: no provider read
STALE_AT = "2026-11-28T09:00:00Z"      # 3600 s before NOW: a refresh runs
CREATED = "2026-11-27T10:00:00Z"

NAME = "gms-recorder"
SPEC = "8080:localhost:80"
KEY = "/keys/gms.pem"


# --- helpers ---------------------------------------------------------------------

def _run(db, argv, *, tty=False, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=tty, env={})


def _card(db, name=NAME, *, state="running", address="10.0.0.4", route=None,
          allow_run=None, observed_at=FRESH_AT, incarnation="d-1"):
    con = store.connect(db)
    try:
        fields = {
            "type": "droplet", "account": "do-prod", "region": "sgp1",
            "login_user": "ubuntu", "ssh_port": "2222", "key_pointer": KEY,
        }
        if route is not None:
            fields["route"] = route
        if allow_run is not None:
            fields["allow_run"] = allow_run
        store.add_card(con, name, fields, now=CREATED)
        if state == "stopped":
            # drafted -> running -> stopped is the only legal path (OPS-10's grid).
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


def _do(instances=(), denied=()):
    stub = providers.StubProvider(provider="digitalocean", instances=list(instances),
                                  denied=denied)
    providers.register("digitalocean", stub)
    return stub


def _inst(provider_id="d-1", *, state="running", address="10.0.0.4"):
    return providers.Instance(provider="digitalocean", account="do-prod", region="sgp1",
                              provider_id=provider_id, name=NAME, state=state,
                              address=address)


class _NoDescribe(providers.Provider):
    """The real providers today (OPS-24): every call raises NotImplementedError."""

    def __init__(self):
        self.calls = []

    def describe(self, account, region, provider_id):
        self.calls.append(("describe", account, region, provider_id))
        raise NotImplementedError("Provider.describe")


def _target(host="10.0.0.4"):
    return probe.target_for({"address": host, "ssh_port": 2222, "login_user": "ubuntu",
                             "key_pointer": KEY})


def _card_row(db, name=NAME):
    con = store.connect(db)
    try:
        return dict(store.get_card(con, name))
    finally:
        con.close()


def _log(db, name=NAME):
    con = store.connect(db)
    try:
        return store.get_log(con, name, limit=10 ** 6)
    finally:
        con.close()


def _run_rows(db, name=NAME):
    return [row for row in _log(db, name) if row["kind"] == "run"]


def _stub_ssh(script=None):
    stub = sshrun.StubSsh(script=script)
    sshrun.set_runner(stub)
    return stub


# --- A27: a card that is not running never connects -------------------------------

def test_ssh_on_a_stopped_card_refuses_and_names_the_state(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, state="stopped")
    stub_ssh = _stub_ssh()
    prov = _do([_inst()])

    rc, out, err = _run(db, ["ssh", NAME], tty=True)

    assert (rc, out) == (1, "")
    assert err == "refused: %s is stopped; ssh needs running; try: hermes ops show %s\n" % (
        NAME, NAME)
    assert stub_ssh.calls == [] and prov.calls == []
    assert _run_rows(db) == [] and _card_row(db)["state"] == "stopped"


@pytest.mark.parametrize("verb,argv", [
    ("ssh", ["ssh", NAME, "--print"]),
    ("run", ["run", NAME, "--", "nproc"]),
    ("tunnel", ["tunnel", NAME, "-L", SPEC, "--print"]),
])
def test_a_drafted_card_refuses_every_access_verb(tmp_path, verb, argv):
    db = tmp_path / "ops.db"
    _card(db, state="drafted", observed_at=None)
    stub_ssh = _stub_ssh()
    before = _log(db)

    rc, out, err = _run(db, argv)

    assert (rc, out) == (1, "")
    assert "%s is drafted; %s needs running" % (NAME, verb) in err, err
    assert stub_ssh.calls == [] and _log(db) == before


# --- A84: allow_run ---------------------------------------------------------------

def test_run_refuses_a_card_whose_allow_run_is_no(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, allow_run="no")
    stub_ssh = _stub_ssh()

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out) == (1, "")
    assert err == "refused: %s has allow_run=no; try: hermes ops set %s allow_run=yes\n" % (
        NAME, NAME)
    assert stub_ssh.calls == [] and _run_rows(db) == []


def test_ssh_and_tunnel_ignore_allow_run(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, allow_run="no")
    _stub_ssh()

    assert _run(db, ["ssh", NAME, "--print"])[0] == 0
    assert _run(db, ["tunnel", NAME, "-L", SPEC, "--print"])[0] == 0


# --- A83: run logs once and returns the remote rc ---------------------------------

@pytest.mark.parametrize("remote_rc,stdout,stderr,expected", [
    (0, "4\n", "", (0, "4\n", "")),
    (3, "partial", "boom\n", (3, "partial", "boom\n")),
])
def test_run_logs_one_row_and_returns_the_remote_rc(tmp_path, remote_rc, stdout, stderr,
                                                    expected):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh({"nproc": sshrun.SshResult(remote_rc, stdout, stderr)})

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out, err) == expected
    assert stub.calls == [(_target(), "nproc")]
    rows = _run_rows(db)
    assert len(rows) == 1
    assert (rows[0]["new"], rows[0]["field"], rows[0]["actor"]) == ("nproc", "run", "agent")


def test_run_records_the_actor_it_was_given(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _stub_ssh({"nproc": sshrun.SshResult(0, "", "")})

    rc, _out, _err = _run(db, ["run", NAME, "--actor", "kevin", "--", "nproc"])

    assert rc == 0
    assert [row["actor"] for row in _run_rows(db)] == ["kevin"]


@pytest.mark.parametrize("parts,sent", [
    (["nproc"], "nproc"),
    (["echo hi | wc -l"], "echo hi | wc -l"),
    (["echo", "a b", "c"], "echo 'a b' c"),
    (["ls", "-la", "/data/out"], "ls -la /data/out"),
])
def test_run_sends_one_element_as_is_and_shlex_joins_several(tmp_path, parts, sent):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh({sent: sshrun.SshResult(0, "ok\n", "")})

    rc, _out, _err = _run(db, ["run", NAME, "--"] + parts)

    assert rc == 0
    assert stub.calls == [(_target(), sent)]
    assert [row["new"] for row in _run_rows(db)] == [sent]


def test_run_keeps_the_row_when_the_connection_fails(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    stub = sshrun.StubSsh(error=sshrun.SshError("timeout", "no route to host"))
    sshrun.set_runner(stub)

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out) == (1, "")
    assert err.startswith("refused: ssh timeout: no route to host | try: ssh "), err
    assert len(stub.calls) == 1
    assert [row["new"] for row in _run_rows(db)] == ["nproc"]


def test_run_refuses_when_ssh_exits_255(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _stub_ssh({"nproc": sshrun.SshResult(255, "", "ssh: connect to host x port 22: refused")})

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out) == (1, "")
    assert err.startswith("refused: ssh exited rc 255: "), err
    assert "| try: ssh " in err and "StrictHostKeyChecking=accept-new" in err, err
    assert "ssh-keygen" not in err


def test_run_refuses_a_changed_host_key_without_running_anything_else(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    banner = (
        "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
        "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
        "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    )
    stub = _stub_ssh({"nproc": sshrun.SshResult(255, "", banner)})

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out) == (1, "")
    assert err == (
        "refused: the host key of 10.0.0.4 changed; if the instance was replaced,"
        " run: ssh-keygen -R 10.0.0.4 | try: ssh-keygen -R 10.0.0.4\n"
    )
    assert len(stub.calls) == 1                       # the one command, nothing else
    assert len(_run_rows(db)) == 1


def test_run_reports_the_json_shape(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _stub_ssh({"nproc": sshrun.SshResult(3, "partial", "boom\n")})

    rc, out, err = _run(db, ["run", NAME, "--json", "--", "nproc"])

    assert (rc, err) == (3, "")
    assert json.loads(out) == {
        "ok": True, "exit": 3, "card": NAME, "command": "nproc", "rc": 3,
        "stdout": "partial", "stderr": "boom\n",
    }


@pytest.mark.parametrize("argv", [
    ["run", NAME],
    ["run", NAME, "--"],
])
def test_run_refuses_an_empty_command(tmp_path, argv):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh()

    rc, out, err = _run(db, argv)

    assert (rc, out) == (1, "")
    assert err == ("refused: run needs a command; try: hermes ops run %s -- CMD\n" % NAME)
    assert stub.calls == [] and _run_rows(db) == []


@pytest.mark.parametrize("value", ["0", "601", "-1"])
def test_run_refuses_a_timeout_outside_one_to_six_hundred(tmp_path, value):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh()

    rc, out, err = _run(db, ["run", NAME, "--timeout", value, "--", "nproc"])

    assert (rc, out) == (1, "")
    assert "refused: --timeout must be" in err, err
    assert stub.calls == [] and _run_rows(db) == []


def test_run_passes_the_timeout_to_the_runner(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh({"nproc": sshrun.SshResult(0, "", "")})

    assert _run(db, ["run", NAME, "--timeout", "600", "--", "nproc"])[0] == 0
    assert stub.calls == [(_target(), "nproc")]


# --- ssh --------------------------------------------------------------------------

def test_ssh_without_a_tty_refuses_and_names_print(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh()

    rc, out, err = _run(db, ["ssh", NAME], tty=False)

    assert (rc, out) == (1, "")
    assert err == "refused: ssh needs a terminal; try: hermes ops ssh %s --print\n" % NAME
    assert stub.calls == [] and _run_rows(db) == []


def test_ssh_hands_the_terminal_over_with_a_tty(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh()
    stub.interactive_rc = 7

    rc, out, err = _run(db, ["ssh", NAME], tty=True)

    assert (rc, out, err) == (7, "", "")
    assert stub.calls == [("interactive", sshrun.ssh_argv(_target(), None, tty=True,
                                                          accept_new=True))]
    assert _run_rows(db) == []                        # a shell is not a command


def test_ssh_print_prints_one_line_and_calls_nothing(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh()

    rc, out, err = _run(db, ["ssh", NAME, "--print"])

    assert (rc, err) == (0, "")
    assert out == sshrun.ssh_print(_target(), None, tty=True, accept_new=True) + "\n"
    assert out.count("\n") == 1
    assert stub.calls == [] and _run_rows(db) == []


def test_ssh_refuses_a_dry_run_option(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _stub_ssh()

    rc, out, err = _run(db, ["ssh", NAME, "--print", "--dry-run"])

    assert rc == 2 and out == ""


# --- tunnel -----------------------------------------------------------------------

def test_tunnel_print_uses_the_refreshed_address(tmp_path):
    """A28: a stale address is replaced by the provider's before the command is built."""
    db = tmp_path / "ops.db"
    _card(db, address="10.0.0.4", observed_at=STALE_AT)
    prov = _do([_inst(address="10.0.0.9")])

    rc, out, err = _run(db, ["tunnel", NAME, "-L", SPEC, "--print"])

    assert (rc, err) == (0, "")
    assert out == sshrun.ssh_print(_target("10.0.0.9"), None, tty=False,
                                   forwards=(SPEC,), accept_new=True) + "\n"
    assert "10.0.0.9" in out and "10.0.0.4" not in out
    assert prov.calls == [("describe", "do-prod", "sgp1", "d-1")]
    assert _card_row(db)["address"] == "10.0.0.9"
    # the seed's own address row is at STALE_AT: only the refresh is at NOW
    refreshes = [row for row in _log(db) if row["field"] == "address" and row["at"] == NOW]
    assert [(row["old"], row["new"], row["note"]) for row in refreshes] == [
        ("10.0.0.4", "10.0.0.9", "tunnel refresh"),
    ]


def test_tunnel_argv_is_forward_only_and_not_a_login_shell(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _stub_ssh()

    rc, out, _err = _run(db, ["tunnel", NAME, "-L", SPEC, "--print"])

    argv = out.split()
    assert rc == 0
    assert "-N" in argv and "-t" not in argv
    assert argv[argv.index("-L") + 1] == SPEC
    assert argv == sshrun.ssh_argv(_target(), None, tty=False, forwards=(SPEC,),
                                   accept_new=True)


def test_tunnel_hands_the_forward_over_and_returns_its_rc(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh()
    stub.interactive_rc = 5

    rc, out, err = _run(db, ["tunnel", NAME, "-L", SPEC])

    assert (rc, out, err) == (5, "", "")
    assert stub.calls == [("interactive", sshrun.ssh_argv(
        _target(), None, tty=False, forwards=(SPEC,), accept_new=True))]


@pytest.mark.parametrize("spec", ["70000:x:80", "0:x:80", "8080:x", "8080:x;rm:80",
                                  "8080:x:99999", ""])
def test_tunnel_refuses_an_invalid_spec_before_anything_else(tmp_path, spec):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh()

    rc, out, err = _run(db, ["tunnel", NAME, "-L", spec, "--print"])

    assert (rc, out) == (1, "")
    assert err == (
        "refused: tunnel needs -L [BIND:]PORT:HOST:PORT;"
        " try: hermes ops tunnel %s -L %s\n" % (NAME, SPEC)
    )
    assert stub.calls == []


def test_tunnel_requires_the_flag(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    _stub_ssh()

    rc, out, _err = _run(db, ["tunnel", NAME])

    assert rc == 2 and out == ""


# --- the refresh (ruling 4) -------------------------------------------------------

def test_target_prefers_a_route_over_the_address(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, address="10.0.0.4", route="gms-recorder.tailnet")
    prov = _do([_inst()])
    _stub_ssh()

    rc, out, _err = _run(db, ["ssh", NAME, "--print"])

    assert rc == 0
    assert "ubuntu@gms-recorder.tailnet" in out and "10.0.0.4" not in out
    assert prov.calls == []


def test_a_fresh_card_makes_no_provider_call(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, observed_at=FRESH_AT)
    prov = _do([_inst(address="10.0.0.9")])
    _stub_ssh()

    rc, out, err = _run(db, ["ssh", NAME, "--print"])

    assert (rc, err) == (0, "")
    assert "ubuntu@10.0.0.4" in out
    assert prov.calls == []
    assert _card_row(db)["last_observed_at"] == FRESH_AT


def test_a_stale_card_with_the_same_address_is_only_stamped(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, address="10.0.0.4", observed_at=STALE_AT)
    prov = _do([_inst(address="10.0.0.4")])
    _stub_ssh()

    rc, out, _err = _run(db, ["ssh", NAME, "--print"])

    assert rc == 0 and "ubuntu@10.0.0.4" in out
    assert prov.calls == [("describe", "do-prod", "sgp1", "d-1")]
    card = _card_row(db)
    assert (card["address"], card["last_observed_at"]) == ("10.0.0.4", NOW)
    assert [row for row in _log(db) if row["field"] == "address" and row["at"] == NOW] == []


def test_a_refresh_that_disagrees_with_the_state_refuses_as_drift(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, observed_at=STALE_AT)
    _do([_inst(state="stopped")])
    stub = _stub_ssh()

    rc, out, err = _run(db, ["ssh", NAME, "--print"])

    assert (rc, out) == (1, "")
    assert err == ("refused: %s is recorded running but the provider reports stopped;"
                   " try: hermes ops sync\n" % NAME)
    assert stub.calls == []


def _unavailable():
    """The three ways a best-effort refresh cannot answer, plus the missing id."""
    return [
        pytest.param(lambda: providers.register("digitalocean", _NoDescribe()),
                     "cannot describe", id="not-implemented"),
        pytest.param(lambda: _do(denied=("describe",)), "denied", id="provider-error"),
        pytest.param(lambda: _do([]), "not in do-prod/sgp1", id="not-found"),
    ]


@pytest.mark.parametrize("register,reason", _unavailable())
def test_an_unavailable_refresh_notes_once_and_keeps_the_stored_address(tmp_path,
                                                                       register, reason):
    db = tmp_path / "ops.db"
    _card(db, address="10.0.0.4", observed_at=STALE_AT)
    register()
    stub = _stub_ssh()

    rc, out, err = _run(db, ["ssh", NAME, "--print"])

    assert rc == 0 and "ubuntu@10.0.0.4" in out
    assert err.startswith("note: address not refreshed (") and err.endswith(")\n"), err
    assert err.count("\n") == 1, err
    assert reason in err, err
    assert stub.calls == []
    assert _card_row(db)["address"] == "10.0.0.4"


def test_a_card_with_no_open_incarnation_keeps_its_address(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, observed_at=STALE_AT, incarnation=None)
    prov = _do([_inst()])
    _stub_ssh()

    rc, out, err = _run(db, ["ssh", NAME, "--print"])

    assert rc == 0 and "ubuntu@10.0.0.4" in out
    assert "note: address not refreshed (" in err and "no instance id" in err
    assert prov.calls == []


def test_run_keeps_its_note_and_the_remote_stderr_apart(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, observed_at=STALE_AT)
    _stub_ssh({"nproc": sshrun.SshResult(0, "ok\n", "warning: slow\n")})

    rc, out, err = _run(db, ["run", NAME, "--", "nproc"])

    assert (rc, out) == (0, "ok\n")
    assert err.splitlines()[0].startswith("note: address not refreshed (")
    assert err.splitlines()[1:] == ["warning: slow"]


# --- the shared refusals ----------------------------------------------------------

def test_an_unknown_card_is_refused_with_the_lifecycle_wording(tmp_path):
    db = tmp_path / "ops.db"
    stub = _stub_ssh()

    rc, out, err = _run(db, ["ssh", "nope", "--print"])

    assert (rc, out) == (1, "")
    assert err == "refused: no card named 'nope'; try: hermes ops list\n"
    assert stub.calls == []


@pytest.mark.parametrize("argv", [
    ["ssh", NAME, "--print"],
    ["tunnel", NAME, "-L", SPEC, "--print"],
    ["run", NAME, "--", "nproc"],
])
def test_a_card_with_no_route_and_no_address_is_refused(tmp_path, argv):
    db = tmp_path / "ops.db"
    _card(db, address=None)
    stub = _stub_ssh()
    before = _log(db)

    rc, out, err = _run(db, argv)

    assert (rc, out) == (1, "")
    assert err == ('refused: %s has no address; try: hermes ops observe %s address=<ip>'
                   ' --how "<how you know>"\n' % (NAME, NAME))
    assert stub.calls == [] and _log(db) == before
    assert _card_row(db)["address"] is None


# --- the verb tree ----------------------------------------------------------------

def test_the_access_verbs_are_real_and_destroy_is_still_a_stub(tmp_path):
    for verb in ("ssh", "run", "tunnel"):
        assert verb in cli.ACCESS_VERBS and verb in cli.VERB_NAMES, verb
        assert verb not in cli.STUB_VERBS, verb
    db = tmp_path / "ops.db"
    rc, out, err = _run(db, ["destroy", NAME])
    assert (rc, out) == (2, "")
    assert err.startswith("hermes ops destroy: NOT IMPLEMENTED in v0.2.0")


# --- parent gap test (OPS-9 review): run's own options stop where the command starts ---

@pytest.mark.parametrize("argv, sent", [
    (["run", NAME, "ls", "--json"], "ls --json"),
    (["run", NAME, "--", "ls", "--json"], "ls --json"),
    (["run", NAME, "--timeout", "30", "ls", "--timeout", "5"], "ls --timeout 5"),
    (["run", NAME, "--", "grep", "--actor", "x"], "grep --actor x"),
])
def test_run_flags_after_the_command_start_belong_to_the_command(tmp_path, argv, sent):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh({sent: sshrun.SshResult(0, "ok\n", "")})

    rc, out, err = _run(db, argv)

    assert (rc, out) == (0, "ok\n")
    assert stub.calls == [(_target(), sent)]
    assert [row["new"] for row in _run_rows(db)] == [sent]


def test_run_options_before_the_command_are_still_the_verbs_own(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    stub = _stub_ssh({"nproc": sshrun.SshResult(0, "4\n", "")})

    rc, out, err = _run(db, ["run", NAME, "--json", "--actor", "kevin", "--", "nproc"])

    assert rc == 0 and json.loads(out)["rc"] == 0
    assert stub.calls == [(_target(), "nproc")]
    assert [row["actor"] for row in _run_rows(db)] == ["kevin"]
