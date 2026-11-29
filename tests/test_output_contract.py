"""OPS-27 (R37/A93): the output contract of every v0.2.0 verb, in one table.

Every case drives the public surface only -- ``cli.run(argv, db=..., now=...,
tty=..., env={})`` -- on a throwaway seeded store, with `StubProvider` clouds and
a `StubSsh` session, so no case starts a process or dials a host (tests/conftest.py
bombs both). `SUCCESS` pins the exact key set each verb emits today (frozenset
literals: the payloads are NOT extended to fit, they are read off the code);
`REFUSALS` pins the text and `--json` shape of one scenario per distinct `rule`
(R8/R9). `test_the_table_covers_every_refusal_site` keeps both tables honest: a
new rule literal in the verb code -- or one with no `cli.TRY_BY_RULE` entry --
goes red.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import io
import json
import re
import shlex
import sqlite3
from pathlib import Path

import pytest

import cli
import lifecycle
import probe
import providers
import sshrun
import store

NOW = "2026-11-27T12:00:00Z"
EXPIRY = "2026-11-27T12:15:00Z"
CREATED = "2026-11-26T12:00:00Z"
FRESH_AT = "2026-11-27T11:58:00Z"      # 120 s before NOW: inside access.stale's 300 s

NAME = "box-one"
OTHER = "box-two"
KEY = "/keys/gms.pem"
SPEC = "8080:localhost:80"

#: The v0.2.0 verb set of S4 (the four loud stubs are tested separately).
VERBS = frozenset({
    "add", "adopt", "check", "lint", "list", "log", "observe", "run", "set",
    "show", "ssh", "start", "stop", "sync", "tunnel", "catalog",
})

#: The ssh family: their `| try: ssh ...` clause is the try clause (ruling 9).
SSH_FAMILY_RULES = frozenset({"ssh", "host_key"})

#: Rules the verb code carries that no CLI path can reach (ruling 11: reported,
#: not scenario-d). `stale` guards a row that changed between `build_changes` and
#: `store.apply_sync`; `cli._apply_proposal` recomputes both from one read and
#: compares the proposal id first, so a CLI run can never reach the guard.
DEAD_RULES = frozenset({"stale"})

#: The two funnel-only rules: no `Refused(...)` literal, but a rule value
#: `cli._failure`/`cli._refusal` hands out ("busy", sqlite3.OperationalError;
#: "store", the StoreError default).
FUNNEL_RULES = frozenset({"busy", "store"})

#: Every module whose refusals the verb paths can raise (the write roots of OPS-27).
VERB_CODE = (
    "cli.py", "views.py", "store.py", "model.py", "access.py", "lifecycle.py",
    "sshrun.py", "sshreal.py", "syncer.py", "probe.py",
)

#: One plausible Ubuntu host: 4 cpus, 7937 MB, a wrapped df name, "up 3 days, 4:05".
CAPTURED = """@@nproc
4
@@rc=0
@@free
              total        used        free      shared  buff/cache   available
Mem:           7937        1234        2345         123        4357        6300
Swap:             0             0           0
@@rc=0
@@df_root
Filesystem     1G-blocks  Used Available Use% Mounted on
/dev/mapper/ubuntu--vg-ubuntu--lv
                      98G   21G       73G  23% /
@@rc=0
@@uptime
 14:22:01 up 3 days,  4:05,  2 users,  load average: 0.08, 0.03, 0.01
@@rc=0
@@date
1764330000
@@rc=0
@@docker
gms-recorder|ghcr.io/kevin/gms:1.2.3|
@@rc=0
@@systemd
  ssh.service loaded active running OpenBSD Secure Shell server
  gms.service loaded active running GMS recorder
@@rc=0
@@pgrep
412300 python3 -m collector --serve
@@rc=0
@@find
1764329880.5000000
@@rc=0
@@df_watch
Filesystem     1G-blocks  Used Available Use% Mounted on
/dev/nvme0n1p1        39G   12G       26G  32% /data/out
@@rc=0
@@version:gms
gms version 1.2.3 (commit 9f3a1c2)
@@rc=0
"""

BANNER = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
)

#: `store.connect` as imported, so the busy seed can undo its own patch.
_REAL_CONNECT = store.connect


# --- the public surface ----------------------------------------------------------

def _run(db, argv, *, tty=False, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=tty, env={})


def _argv(case_argv, json_mode):
    """CASE_ARGV with its `{json}` marker swapped in (run needs it before `--`)."""
    argv = [token for token in case_argv if token != "{json}"]
    if json_mode:
        argv = list(case_argv)
        argv[argv.index("{json}")] = "--json"
    return argv


# --- seeding ---------------------------------------------------------------------

def _card(db, name=NAME, *, kind="ec2", account="kevin", region="eu-west-1",
          state="running", incarnation=None, observed_at=CREATED, **observed):
    """An ec2/droplet card in STATE with INCARNATION (copied from the cli tests)."""
    con = store.connect(db)
    try:
        store.add_card(con, name, {"type": kind, "account": account, "region": region,
                                   "purpose": "seeded for OPS-27"}, now=CREATED)
        if state != "drafted":
            fields = {"state": "running"}
            fields.update(observed)
            store.observe_card(con, name, fields, how="seed", incarnation=incarnation,
                               now=observed_at)
            if state == "stopped":
                store.observe_card(con, name, {"state": "stopped"}, how="seed", now=observed_at)
    finally:
        con.close()


def _access_card(db, name=NAME, *, state="running", address="10.0.0.4",
                 observed_at=FRESH_AT, allow_run=None, route=None, incarnation="d-1"):
    """A running droplet card with ssh fields: the fixture of the access verbs."""
    con = store.connect(db)
    try:
        fields = {"type": "droplet", "account": "do-prod", "region": "sgp1",
                  "login_user": "ubuntu", "ssh_port": "2222", "key_pointer": KEY}
        if route is not None:
            fields["route"] = route
        if allow_run is not None:
            fields["allow_run"] = allow_run
        store.add_card(con, name, fields, now=CREATED)
        if state == "stopped":
            store.observe_card(con, name, {"state": "running", "address": address},
                               how="seed", incarnation=incarnation, now=observed_at)
            store.observe_card(con, name, {"state": "stopped"}, how="seed", now=observed_at)
        else:
            observed = {"state": state}
            if address is not None:
                observed["address"] = address
            store.observe_card(con, name, observed, how="seed", incarnation=incarnation,
                               now=observed_at)
    finally:
        con.close()


def _check_card(db, name="gms-recorder", *, address="10.0.0.4"):
    """The `check` fixture: watch fields, one declared mount and a fresh observation."""
    con = store.connect(db)
    try:
        store.add_card(con, name, {
            "type": "droplet", "account": "do-prod", "region": "sgp1",
            "purpose": "record calls", "login_user": "ubuntu", "ssh_port": "2222",
            "key_pointer": KEY, "watch_process": "python3 -m collector",
            "watch_path": "/data/out",
        }, now=CREATED)
        store.set_card(con, name, {}, mounts={"gms": "9f3a1c2"}, now=CREATED)
        store.observe_card(con, name, {"state": "running", "address": address},
                           how="seed", incarnation="d-1", now=FRESH_AT)
    finally:
        con.close()


def _aws(instances=(), regions=("eu-west-1",), denied=(), **kwargs):
    stub = providers.StubProvider(provider="aws", instances=list(instances),
                                  regions=list(regions), denied=denied, **kwargs)
    providers.register("aws", stub)
    return stub


def _do(instances=(), regions=("sgp1",), denied=(), **kwargs):
    stub = providers.StubProvider(provider="digitalocean", instances=list(instances),
                                  regions=list(regions), denied=denied, **kwargs)
    providers.register("digitalocean", stub)
    return stub


def _inst(provider_id="i-1", name=NAME, *, state="running", account="kevin",
          region="eu-west-1", **extra):
    return providers.Instance(
        provider="digitalocean" if account == "do-prod" else "aws", account=account,
        region=region, provider_id=provider_id, name=name, state=state, **extra,
    )


def _plan_id(out, verb):
    lines = [line for line in out.splitlines()
             if line.startswith("apply: hermes ops %s " % verb)]
    assert len(lines) == 1, out
    return lines[0].split()[-1]


def _proposal_id(out):
    return out.splitlines()[0].split()[2]


def _check_ssh(db, name="gms-recorder", result=None):
    """Register a StubSsh answering the exact script `probe.build_script` builds."""
    con = store.connect(db)
    try:
        card = store.get_card(con, name)
        products = sorted({mount["product"] for mount in store.get_mounts(con, name)})
    finally:
        con.close()
    script = probe.build_script(card, products)
    stub = sshrun.StubSsh(script={script: result or sshrun.SshResult(0, CAPTURED, "")})
    sshrun.set_runner(stub)
    return stub


class _NoDescribe(providers.Provider):
    """The real providers today (OPS-24): every call raises NotImplementedError."""

    def __init__(self):
        self.calls = []

    def describe(self, account, region, provider_id):
        self.calls.append(("describe", account, region, provider_id))
        raise NotImplementedError("Provider.describe")


class _Stuck(providers.StubProvider):
    """A provider whose stop() answers but never moves the instance (unconfirmed)."""

    def stop(self, account, region, provider_id):
        self.calls.append(("stop", account, region, provider_id))


# --- SUCCESS: one scenario per verb, --json, rc 0, exactly these keys ------------

def _seed_sync(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    _aws([_inst("i-1", NAME, address="1.1.1.1", size_slug="t3.micro")])
    return ["sync", "--account", "kevin", "{json}"]


def _seed_sync_apply(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    _aws([_inst("i-1", NAME, state="stopped", address="2.2.2.2", size_slug="t3.micro")])
    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    return ["sync", "--apply", _proposal_id(out), "{json}"]


def _seed_adopt(db, monkey):
    _seed_untracked_only(db, monkey)
    return ["adopt", "i-9", "new-box", "{json}"]


def _seed_check(db, monkey):
    _check_card(db)
    _do([_inst("d-1", "gms-recorder", account="do-prod", region="sgp1",
               address="10.0.0.4")])
    _check_ssh(db)
    return ["check", "gms-recorder", "{json}"]


def _seed_start(db, monkey):
    _card(db, state="stopped", incarnation="i-1", address="1.1.1.1")
    _aws([_inst("i-1", NAME, state="stopped", address="1.1.1.1")])
    return ["start", NAME, "{json}"]


def _seed_stop(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    _aws([_inst("i-1", NAME, address="1.1.1.1", size_slug="t3.micro")])
    return ["stop", NAME, "{json}"]


def _seed_stop_apply(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    _aws([_inst("i-1", NAME, address="1.1.1.1", size_slug="t3.micro")])
    monkey.setattr(lifecycle, "sleep", lambda seconds: None)
    rc, out, err = _run(db, ["stop", NAME])
    assert (rc, err) == (0, "")
    return ["stop", NAME, "--yes", "--plan", _plan_id(out, "stop"), "{json}"]


def _seed_run(db, monkey):
    _access_card(db)
    sshrun.set_runner(sshrun.StubSsh(
        script={"echo hi": sshrun.SshResult(0, "hi\n", "")}))
    return ["run", NAME, "{json}", "--", "echo", "hi"]


def _seed_ssh_print(db, monkey):
    _access_card(db)
    return ["ssh", NAME, "{json}", "--print"]


def _seed_tunnel_print(db, monkey):
    _access_card(db)
    return ["tunnel", NAME, "-L", SPEC, "{json}", "--print"]


def _seed_show(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    return ["show", NAME, "{json}"]


def _seed_list(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    return ["list", "{json}"]


def _seed_lint(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    return ["lint", "{json}"]


def _seed_log(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    return ["log", "{json}"]


def _seed_catalog(db, monkey):
    return ["catalog", "list", "{json}"]


def _seed_catalog_apply(db, monkey):
    path = store.hermes_home() / "ops" / "catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "specs": {"t4g.large": {
        "provider": "aws", "arch": "arm64", "vcpu": 2, "ram_mb": 8192,
        "disk_gb": None, "date": "2026-11-29", "prices": {"eu-west-1": {
            "hour": 0.0864, "day": 2.0736, "source": "AWS price list",
            "date": "2026-11-24"}}}}}), encoding="utf-8")
    _card(db, size_slug="t4g.large", cpu_count=2)
    return ["catalog", "apply", NAME, "{json}"]


#: name -> (seed, argv with a `{json}` marker, the key set the payload emits today).
SUCCESS = {
    "sync": (_seed_sync, frozenset({"ok", "exit", "fresh", "proposal"})),
    "sync_apply": (_seed_sync_apply, frozenset({"ok", "exit", "applied", "written"})),
    "adopt": (_seed_adopt, frozenset({
        "ok", "exit", "dry_run", "card", "created", "observed", "missing"})),
    "check": (_seed_check, frozenset({"ok", "exit", "dry_run", "card", "changes", "probe"})),
    "start": (_seed_start, frozenset({"ok", "exit", "dry_run", "plan"})),
    "stop": (_seed_stop, frozenset({"ok", "exit", "dry_run", "plan"})),
    "stop_apply": (_seed_stop_apply, frozenset({
        "ok", "exit", "dry_run", "card", "verb", "state", "address", "plan"})),
    "run": (_seed_run, frozenset({
        "ok", "exit", "card", "command", "rc", "stdout", "stderr"})),
    "ssh_print": (_seed_ssh_print, frozenset({"ok", "exit", "card", "verb", "argv"})),
    "tunnel_print": (_seed_tunnel_print, frozenset({"ok", "exit", "card", "verb", "argv"})),
    "show": (_seed_show, frozenset({
        "card", "classes", "incarnations", "log", "log_total", "command"})),
    "list": (_seed_list, frozenset({
        "cards", "summary", "fleet_dollars_per_day", "unpriced", "cards_total"})),
    "lint": (_seed_lint, frozenset({"findings"})),
    "log": (_seed_log, frozenset({"log", "log_total"})),
    "catalog": (_seed_catalog, frozenset({"ok", "exit", "specs"})),
    "catalog_apply": (_seed_catalog_apply, frozenset({
        "ok", "exit", "dry_run", "card", "changes"})),
}


@pytest.mark.parametrize("case", sorted(SUCCESS))
def test_a_success_payload_is_one_json_object_with_the_pinned_keys(case, tmp_path,
                                                                   monkeypatch):
    seed, keys = SUCCESS[case]
    db = tmp_path / "ops.db"
    argv = _argv(seed(db, monkeypatch), json_mode=True)

    rc, out, err = _run(db, argv)

    assert rc == cli.EXIT_OK, err
    assert err == ""
    payload = json.loads(out)                      # exactly one object, nothing else
    assert isinstance(payload, dict)
    assert out.count("\n") == 1 and out.endswith("\n")
    assert frozenset(payload) == keys, (case, sorted(payload))
    if "ok" in keys:                               # ruling 7: only where emitted
        assert payload["ok"] is True
    if "exit" in keys:
        assert payload["exit"] == cli.EXIT_OK


# --- REFUSALS: one scenario per distinct `rule` (ruling 11) -----------------------

def _seed_card(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    _aws([_inst("i-1", NAME, address="1.1.1.1", size_slug="t3.micro")])
    return None


def _seed_access(db, monkey):
    _access_card(db)
    _do([_inst("d-1", NAME, account="do-prod", region="sgp1", address="10.0.0.4")])
    return None


def _seed_stopped_access(db, monkey):
    _access_card(db, state="stopped")
    _do([_inst("d-1", NAME, state="stopped", account="do-prod", region="sgp1",
               address="10.0.0.4")])
    return None


def _seed_drafted(db, monkey):
    _card(db, state="drafted")
    return None


def _seed_no_address(db, monkey):
    _access_card(db, address=None)
    _do([_inst("d-1", NAME, account="do-prod", region="sgp1", address=None)])
    return None


def _seed_allow_run_no(db, monkey):
    _access_card(db, allow_run="no")
    return None


def _seed_untracked_only(db, monkey, *, provider="aws", provider_id="i-9"):
    con = store.connect(db)
    try:
        store.replace_untracked(con, "kevin", "eu-west-1", [{
            "provider_id": provider_id, "provider": provider, "size": "t3.nano",
            "state": "running", "dollars_per_day": None,
        }], now=NOW)
    finally:
        con.close()
    return None


def _seed_already_adopted(db, monkey):
    _seed_untracked_only(db, monkey)
    _card(db, name="old-box", incarnation="i-9")
    return None


def _seed_unknown_provider(db, monkey):
    _seed_untracked_only(db, monkey, provider="gcp", provider_id="g-1")
    return None


def _seed_no_instance(db, monkey):
    _card(db, incarnation=None, address="1.1.1.1")
    _aws([_inst("i-1", NAME, address="1.1.1.1")])
    return None


def _seed_drift(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    _aws([_inst("i-1", NAME, state="stopped", address="1.1.1.1")])
    return None


def _seed_not_found(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    _aws([])
    return None


def _seed_not_implemented_provider(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    providers.register("aws", _NoDescribe())
    return None


def _seed_two_cards(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    _card(db, name=OTHER, incarnation="i-2", address="1.1.1.2")
    _aws([_inst("i-1", NAME, address="1.1.1.1"),
          _inst("i-2", OTHER, address="1.1.1.2")])
    rc, out, err = _run(db, ["stop", NAME])
    assert (rc, err) == (0, "")
    return _plan_id(out, "stop")


def _seed_applied(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    _aws([_inst("i-1", NAME, address="1.1.1.1")])
    rc, out, err = _run(db, ["stop", NAME])
    assert (rc, err) == (0, "")
    plan_id = _plan_id(out, "stop")
    con = store.connect(db)
    try:
        store.mark_proposal_applied(con, plan_id, now=NOW)
    finally:
        con.close()
    return plan_id


def _seed_changed(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    _aws([_inst("i-1", NAME, address="1.1.1.1")])
    rc, out, err = _run(db, ["stop", NAME])
    assert (rc, err) == (0, "")
    plan_id = _plan_id(out, "stop")
    con = store.connect(db)
    try:
        store.observe_card(con, NAME, {}, how="seed", incarnation="i-2", now=NOW)
    finally:
        con.close()
    _aws([_inst("i-2", NAME, address="1.1.1.1")])
    return plan_id


def _seed_unconfirmed(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    stuck = _Stuck(provider="aws", instances=[_inst("i-1", NAME, address="1.1.1.1")])
    providers.register("aws", stuck)
    monkey.setattr(lifecycle, "sleep", lambda seconds: None)
    rc, out, err = _run(db, ["stop", NAME])
    assert (rc, err) == (0, "")
    return _plan_id(out, "stop")


def _seed_expired(db, monkey):
    _card(db, incarnation="i-1", address="1.1.1.1")
    _aws([_inst("i-1", NAME, address="1.1.1.1")])
    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    return _proposal_id(out)


def _seed_broken_store(db, monkey):
    path = Path(db)
    con = sqlite3.connect(str(path))
    try:
        con.execute("CREATE TABLE not_ours (x INTEGER)")
        con.commit()
    finally:
        con.close()
    return None


def _busy_connect(path):
    raise sqlite3.OperationalError("database is locked")


def _seed_busy(db, monkey):
    store.connect = _REAL_CONNECT                  # undo a previous run's patch
    _card(db)
    monkey.setattr(store, "connect", _busy_connect)
    return None


def _seed_bad_catalog(db, monkey):
    path = store.hermes_home() / "ops" / "catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    return None


def _seed_ssh_error(db, monkey):
    _access_card(db)
    sshrun.set_runner(sshrun.StubSsh(error=sshrun.SshError("timeout", "no route to host")))
    return None


def _seed_host_key(db, monkey):
    _access_card(db)
    sshrun.set_runner(sshrun.StubSsh(
        script={"echo hi": sshrun.SshResult(255, "", BANNER)}))
    return None


def _seed_probe_error(db, monkey):
    _check_card(db)
    _do([_inst("d-1", "gms-recorder", account="do-prod", region="sgp1",
               address="10.0.0.4")])
    _check_ssh(db, result=sshrun.SshResult(1, "", "find: /data/out: no such file\n"))
    return None


#: name -> (rule, seed, argv with a `{json}` marker, tty for the run).
REFUSALS = {
    "unknown_card": ("unknown_card", _seed_card, ["show", "nope", "{json}"], False),
    "state": ("state", _seed_stopped_access, ["ssh", NAME, "{json}", "--print"], False),
    "unknown_field": ("unknown_field", _seed_card, ["set", NAME, "bogus=1", "{json}"], False),
    "missing": ("missing", _seed_card, ["add", "box-two", "{json}"], False),
    "name": ("name", _seed_card, ["add", "Bad_Name", "--type", "ec2", "--account",
                                  "kevin", "--region", "eu-west-1", "{json}"], False),
    "enum": ("enum", _seed_card, ["set", NAME, "type=toaster", "{json}"], False),
    "range": ("range", _seed_card, ["set", NAME, "ssh_port=99999", "{json}"], False),
    "format": ("format", _seed_card, ["set", NAME, "running_rate=abc", "{json}"], False),
    "timeout": ("timeout", _seed_access, ["run", NAME, "--timeout", "0", "{json}",
                                          "--", "echo", "hi"], False),
    "spec": ("spec", _seed_access, ["tunnel", NAME, "-L", "bogus", "{json}"], False),
    "usage": ("usage", _seed_card, ["sync", "--apply", "abc", "--max-age", "5m",
                                    "{json}"], False),
    "max_age": ("max_age", _seed_card, ["sync", "--max-age", "bogus", "{json}"], False),
    "duplicate": ("duplicate", _seed_card, ["add", NAME, "--type", "ec2", "--account",
                                            "kevin", "--region", "eu-west-1",
                                            "{json}"], False),
    "wrong_verb": ("wrong_verb", _seed_card, ["set", NAME, "state=running", "{json}"], False),
    "how_required": ("how_required", _seed_card, ["observe", NAME, "state=running",
                                                  "{json}"], False),
    "transition": ("transition", _seed_drafted, ["observe", NAME, "state=stopped",
                                                 "--how", "seed", "{json}"], False),
    "allow_run": ("allow_run", _seed_allow_run_no, ["run", NAME, "{json}", "--",
                                                    "echo", "hi"], False),
    "no_address": ("no_address", _seed_no_address, ["ssh", NAME, "{json}", "--print"], False),
    "no_tty": ("no_tty", _seed_access, ["ssh", NAME, "{json}"], False),
    "not_untracked": ("not_untracked", _seed_card, ["adopt", "i-404", "new-box",
                                                    "{json}"], False),
    "already_adopted": ("already_adopted", _seed_already_adopted,
                        ["adopt", "i-9", "new-box", "{json}"], False),
    "unknown_provider": ("unknown_provider", _seed_unknown_provider,
                         ["adopt", "g-1", "new-box", "{json}"], False),
    "unknown_proposal_stop": ("unknown_proposal", _seed_card,
                              ["stop", NAME, "--yes", "--plan", "nope", "{json}"], False),
    "plan_required": ("plan_required", _seed_card, ["stop", NAME, "--yes", "{json}"], False),
    "plan_mismatch": ("plan_mismatch", _seed_two_cards,
                      ["stop", OTHER, "--yes", "--plan", "{plan}", "{json}"], False),
    "applied": ("applied", _seed_applied,
                ["stop", NAME, "--yes", "--plan", "{plan}", "{json}"], False),
    "expired": ("expired", _seed_expired, ["sync", "--apply", "{plan}", "{json}"], False),
    "changed": ("changed", _seed_changed,
                ["stop", NAME, "--yes", "--plan", "{plan}", "{json}"], False),
    "drift": ("drift", _seed_drift, ["stop", NAME, "{json}"], False),
    "not_found": ("not_found", _seed_not_found, ["stop", NAME, "{json}"], False),
    "no_instance": ("no_instance", _seed_no_instance, ["stop", NAME, "{json}"], False),
    "provider": ("provider", _seed_not_implemented_provider, ["stop", NAME, "{json}"], False),
    "unconfirmed": ("unconfirmed", _seed_unconfirmed,
                    ["stop", NAME, "--yes", "--plan", "{plan}", "{json}"], False),
    "ssh": ("ssh", _seed_ssh_error, ["run", NAME, "{json}", "--", "echo", "hi"], False),
    "host_key": ("host_key", _seed_host_key, ["run", NAME, "{json}", "--", "echo", "hi"],
                 False),
    "probe": ("probe", _seed_probe_error, ["check", "gms-recorder", "{json}"], False),
    "busy": ("busy", _seed_busy, ["list", "{json}"], False),
    "store": ("store", _seed_broken_store, ["show", NAME, "{json}"], False),
    "unknown_spec": ("unknown_spec", _seed_card, ["catalog", "show", "nope", "{json}"], False),
    "catalog_file": ("catalog_file", _seed_bad_catalog, ["catalog", "list", "{json}"], False),
}


#: The one refusal whose clock must be past its proposal's expiry (`sync --apply`).
CLOCK = {"expired": "2026-11-27T13:00:00Z"}


def _seeded_argv(tmp_path, tag, seed, case_argv, monkey):
    """A fresh store (one per run), seeded, with `{plan}` filled from the seed."""
    db = tmp_path / ("ops-%s.db" % tag)
    plan_id = seed(db, monkey)
    argv = []
    for token in case_argv:
        if token == "{plan}":
            assert plan_id is not None, "this case needs a plan id from its seed"
            token = plan_id
        argv.append(token)
    return db, argv


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_a_refusal_keeps_the_text_and_json_contract(case, tmp_path, monkeypatch):
    rule, seed, case_argv, tty = REFUSALS[case]
    now = CLOCK.get(case, NOW)

    db, argv = _seeded_argv(tmp_path, "text", seed, _argv(case_argv, json_mode=False),
                            monkeypatch)
    rc, out, err = _run(db, argv, tty=tty, now=now)

    # C3 (ruling 8): rc 1, one line on stderr, stdout empty.
    assert rc == cli.EXIT_REFUSED, (case, err)
    assert out == "", (case, out)
    lines = err.splitlines()
    assert lines, case
    assert lines[0].startswith(("refused: ", "ssh ")), (case, lines[0])
    assert "try:" in err, (case, err)
    if rule == "ssh":                              # ruling 9: the printed ssh command
        assert "try: ssh " in lines[0], (case, lines[0])
    if rule == "host_key":
        assert "try: ssh-keygen -R " in lines[0], (case, lines[0])
    if rule not in SSH_FAMILY_RULES:
        assert len(lines) == 1, (case, lines)
        assert lines[0].startswith("refused: "), (case, lines[0])

    # C4: one JSON object on stdout, stderr empty, the same try clause inside `error`.
    db, argv = _seeded_argv(tmp_path, "json", seed, _argv(case_argv, json_mode=True),
                            monkeypatch)
    rc, out, err = _run(db, argv, tty=tty, now=now)

    assert rc == cli.EXIT_REFUSED, (case, out, err)
    assert err == "", (case, err)
    payload = json.loads(out)
    assert isinstance(payload, dict) and out.count("\n") == 1
    assert payload["ok"] is False and payload["exit"] == cli.EXIT_REFUSED, case
    assert payload["rule"] == rule, (case, payload["rule"])
    assert "try:" in payload["error"], (case, payload["error"])
    assert frozenset({"ok", "exit", "error", "rule"}) <= frozenset(payload), case

    # Ruling 2: the try clause names a real verb of the v0.2.0 tree ...
    if rule in SSH_FAMILY_RULES:
        assert "try: ssh" in payload["error"], (case, payload["error"])
        return                                      # their try is the ssh command
    match = re.search(r"try: hermes ops (\w[\w-]*)", payload["error"])
    assert match is not None, (case, payload["error"])
    assert match.group(1) in VERBS, (case, match.group(1))

    # ... and the command it names parses: the REAL parser only, never executed.
    _assert_parses(_suggestion(payload["error"]), case)


# --- the one named case: `sync --apply` of a proposal whose cloud moved on --------

def test_sync_apply_of_a_stale_proposal_keeps_the_json_contract(tmp_path):
    """Ruling 8's exception: text mode prints the fresh proposal on stdout."""
    db = tmp_path / "ops.db"
    _card(db, incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    stub = _aws([_inst("i-1", NAME, address="1.1.1.1", size_slug="t3.micro")])
    rc, out, err = _run(db, ["sync", "--account", "kevin"])
    assert (rc, err) == (0, "")
    proposal_id = _proposal_id(out)
    stub.set_instances([_inst("i-1", NAME, address="1.1.1.1", size_slug="t3.micro",
                              state="stopped")])

    rc, out, err = _run(db, ["sync", "--apply", proposal_id, "--json"])
    assert rc == cli.EXIT_REFUSED and err == ""
    payload = json.loads(out)
    assert out.count("\n") == 1 and isinstance(payload, dict)
    assert (payload["ok"], payload["exit"], payload["rule"]) == (
        False, cli.EXIT_REFUSED, "changed")
    assert frozenset({"ok", "exit", "error", "rule"}) <= frozenset(payload)
    assert "try:" in payload["error"]
    match = re.search(r"try: hermes ops (\w[\w-]*)", payload["error"])
    assert match is not None and match.group(1) in VERBS
    _assert_parses(_suggestion(payload["error"]), "sync_apply_stale")

    # Text mode keeps the fresh proposal on stdout; nothing but the refusal on stderr.
    rc, out, err = _run(db, ["sync", "--apply", proposal_id])
    assert rc == cli.EXIT_REFUSED
    assert out.startswith("sync proposal ")
    lines = err.splitlines()
    assert len(lines) == 1 and lines[0].startswith("refused: ") and "try:" in lines[0]


# --- the guard: every rule the verb code can raise has a scenario and a try ------

def _parser():
    parser = argparse.ArgumentParser(prog="hermes ops")
    cli.register_cli(parser)
    return parser


def _suggestion(error):
    """The command after `try: `, first command only, placeholders to `x`."""
    tail = error.split("try: ", 1)[1]
    for separator in (" | ", "; ", " or "):
        tail = tail.split(separator, 1)[0]
    tail = re.sub(r"<[^>]*>", "x", tail)
    for token in ("NAME", "ID", "CMD"):
        tail = re.sub(r"\b%s\b" % token, "x", tail)
    return tail.strip()


def _assert_parses(suggestion, case):
    parts = shlex.split(suggestion)
    assert parts[:2] == ["hermes", "ops"], (case, suggestion)
    with contextlib.redirect_stdout(io.StringIO()), \
            contextlib.redirect_stderr(io.StringIO()):
        try:
            _parser().parse_args(parts[2:])
        except SystemExit as exc:                  # --help exits 0; usage exits 2
            assert exc.code != cli.EXIT_USAGE, (case, suggestion)


def _rule_literals(module_name):
    """Every `Refused("rule", ...)` / `_failure(msg, "rule", ...)` literal in a module."""
    source = Path(cli.__file__).resolve().parent.joinpath(module_name).read_text()
    found = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name not in ("Refused", "_failure") or not node.args:
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            found.add(first.value)
    return found


def test_the_table_covers_every_refusal_site():
    parser = _parser()
    choices = next(action for action in parser._actions
                   if isinstance(action, argparse._SubParsersAction)).choices
    assert set(VERBS) | set(cli.STUB_VERBS) == set(choices)

    seen = {rule for rule, _seed, _argv_, _tty in REFUSALS.values()}
    assert FUNNEL_RULES <= seen
    assert len(seen) == len(REFUSALS)              # one scenario per distinct rule

    every_rule = set()
    for module_name in VERB_CODE:
        every_rule |= _rule_literals(module_name)
    assert every_rule - DEAD_RULES <= seen, sorted(every_rule - DEAD_RULES - seen)
    assert DEAD_RULES <= every_rule, "a dead rule must still exist in the code"
    assert every_rule <= set(cli.TRY_BY_RULE), sorted(every_rule - set(cli.TRY_BY_RULE))
    assert FUNNEL_RULES <= set(cli.TRY_BY_RULE)

    cli_rules = _rule_literals("cli.py")
    assert len(REFUSALS) >= len(cli_rules), (len(REFUSALS), len(cli_rules))


# --- STUBS: the four loud stubs exit 2 and say so --------------------------------

@pytest.mark.parametrize("verb", ["create", "destroy", "deploy", "fetch"])
def test_a_stub_verb_is_exit_2_and_says_not_implemented(verb, tmp_path):
    db = tmp_path / "ops.db"

    rc, out, err = _run(db, [verb])
    assert (rc, out) == (cli.EXIT_USAGE, "")
    lines = err.splitlines()
    assert len(lines) == 1 and "NOT IMPLEMENTED" in lines[0], err

    rc, out, err = _run(db, [verb, "--json"])
    assert rc == cli.EXIT_USAGE, out
    assert err == ""
    payload = json.loads(out)
    assert out.count("\n") == 1 and isinstance(payload, dict)
    assert payload["ok"] is False and payload["exit"] == cli.EXIT_USAGE
    assert "NOT IMPLEMENTED" in payload["error"]


def test_a_word_that_merely_ends_in_try_does_not_count_as_a_try_clause():
    """Parent review: `"try:" in message` also matched `retry:`/`entry:`."""
    import cli

    out = cli._with_try("bad entry: x", rule="usage", name="box", verb="stop")
    assert out == "bad entry: x; try: hermes ops stop --help"
    kept = "plain | try: hermes ops list"
    assert cli._with_try(kept, rule="usage", name="box", verb="stop") == kept
