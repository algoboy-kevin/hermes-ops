"""OPS-8: `check` runs one stub-driven probe and writes what it observed.

The public surface only: `cli.run([...], db=..., now=<fixed stamp>, tty=False,
env={})`. The ssh session is a `StubSsh` registered through `sshrun.set_runner`,
answering the exact script `probe.build_script` builds for the same card — so the
CLI path (parser, product list, timeout, parsing, writes, output) is what runs,
and nothing ever dials a host.
"""

from __future__ import annotations

import json

import cli
import model
import probe
import sshrun
import store

NOW = "2026-11-28T10:00:00Z"
CREATED = "2026-11-27T10:00:00Z"
NAME = "gms-recorder"
QUIET = "quiet-box"
DEAD = "dead-box"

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
rec-hub|registry.example.com:5000/team/rec:9.9.9|82ddc55a1b2c3d4e5f60718293a4b5c6d7e8f901
@@rc=0
@@systemd
  ssh.service loaded active running OpenBSD Secure Shell server
  gms.service loaded active running GMS recorder
  cron.service loaded active running Regular background job scheduler
  apache2.service loaded failed failed The Apache HTTP Server
@@rc=0
@@pgrep
412300 python3 -m collector --serve
412311 /bin/sh -c : hops-check-probe; echo '@@nproc'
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
@@version:hub
hub 0.4.0
@@rc=0
"""

SSH_TRY = "ssh -o ConnectTimeout=10 -o BatchMode=yes -p 2222 -i /keys/gms.pem ubuntu@10.0.0.4"


# --- helpers ---------------------------------------------------------------------

def _run(argv, db, *, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=False, env={})


def _card(db, name=NAME, *, watch=True, state="running", address="10.0.0.4",
          mounts=None):
    con = store.connect(db)
    try:
        store.add_card(con, name, {
            "type": "droplet", "account": "do-prod", "region": "sgp1",
            "purpose": "record calls", "login_user": "ubuntu", "ssh_port": "2222",
            "key_pointer": "/keys/gms.pem",
        }, now=CREATED)
        if watch:
            store.set_card(con, name, {
                "watch_process": "python3 -m collector", "watch_path": "/data/out",
            }, now=CREATED)
        declared = {"gms": "9f3a1c2", "hub": "0.4.0"} if mounts is None else mounts
        if declared:
            store.set_card(con, name, {}, mounts=declared, now=CREATED)
        if state == "stopped":
            # drafted -> running -> stopped is the only legal path (OPS-10's grid).
            store.observe_card(con, name, {"state": "running", "address": address},
                               how="doctl compute droplet list", incarnation="d-1",
                               now=CREATED)
            store.observe_card(con, name, {"state": "stopped"},
                               how="doctl compute droplet list", now=CREATED)
        else:
            store.observe_card(con, name, {"state": state, "address": address},
                               how="doctl compute droplet list", incarnation="d-1",
                               now=CREATED)
    finally:
        con.close()


def _state(db, name=NAME):
    """Everything a write could touch: the card dict, mounts and the whole log."""
    con = store.connect(db)
    try:
        return {
            "card": store.get_card(con, name),
            "mounts": store.get_mounts(con, name),
            "log": store.get_log(con, name, limit=10 ** 6),
        }
    finally:
        con.close()


def _dump(db):
    """Every table as text: what A22 proves the raw output never reaches."""
    con = store.connect(db)
    try:
        tables = [row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )]
        return "\n".join(
            "%s|%s" % (table, tuple(row))
            for table in tables for row in con.execute("SELECT * FROM %s" % table)
        )
    finally:
        con.close()


def _stub(db, output=CAPTURED, name=NAME, products=("gms", "hub")):
    """Register a stub answering the exact script the CLI will build for NAME."""
    con = store.connect(db)
    try:
        card = store.get_card(con, name)
        mounts = store.get_mounts(con, name)
    finally:
        con.close()
    found = sorted({mount["product"] for mount in mounts}) or sorted(products)
    script = probe.build_script(card, found)
    stub = sshrun.StubSsh(script={script: sshrun.SshResult(0, output, "")})
    sshrun.set_runner(stub)
    return stub


# --- the happy path: a card with watch fields (A81) -------------------------------

def test_check_writes_the_probed_fields_mounts_and_verdict(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    stub = _stub(path)

    rc, out, err = _run(["check", NAME], path)
    assert (rc, err) == (0, "")
    assert len(stub.calls) == 1
    target, script = stub.calls[0]
    assert (target.host, target.port, target.user, target.key_pointer) == (
        "10.0.0.4", 2222, "ubuntu", "/keys/gms.pem",
    )
    assert script.splitlines()[0] == ": hops-check-probe"

    lines = out.splitlines()
    assert lines[0] == "check gms-recorder cpu_count: - -> 4"
    assert "check gms-recorder ram_mb: - -> 7937" in lines
    assert "check gms-recorder storage_gb: - -> 98" in lines
    assert "check gms-recorder disk_used_gb: - -> 21" in lines
    assert "check gms-recorder uptime_s: - -> 273900" in lines
    assert "check gms-recorder process_alive: - -> true" in lines
    assert "check gms-recorder newest_file_age_s: - -> 120" in lines
    assert "check gms-recorder watch_free_gb: - -> 26" in lines
    assert "check gms-recorder liveness: - -> ok" in lines
    assert "check gms-recorder mount:gms:observed: - -> 1.2.3" in lines
    assert "check gms-recorder mount:hub:observed: - -> 0.4.0" in lines
    assert lines[-1] == "liveness: ok (process true, newest file 120s ago, free 26GB)"
    assert "UNKNOWN" not in out

    state = _state(path)
    card = state["card"]
    assert card["cpu_count"] == 4 and card["ram_mb"] == 7937
    assert (card["storage_gb"], card["disk_used_gb"]) == (98, 21)
    assert card["uptime_s"] == 273900
    assert card["process_alive"] == "true"
    assert card["newest_file_age_s"] == 120
    assert card["watch_free_gb"] == 26
    assert card["liveness"] == "ok"
    assert card["services"] == (
        "container:gms-recorder,container:rec-hub,unit:gms.service"
    )
    assert card["last_observed_how"] == "check gms-recorder over ssh"

    observed = {row["product"]: row["build_tag"]
                for row in state["mounts"] if row["source"] == "observed"}
    assert observed == {"gms": "1.2.3", "hub": "0.4.0"}
    probed = [row for row in state["log"] if row["note"] == "check gms-recorder over ssh"]
    assert probed and {row["kind"] for row in probed} == {"observe"}
    assert {row["actor"] for row in probed} == {"check"}
    assert {row["field"] for row in probed} >= {
        "cpu_count", "ram_mb", "storage_gb", "disk_used_gb", "uptime_s", "process_alive",
        "newest_file_age_s", "watch_free_gb", "liveness", "services",
        "mount:gms:observed", "mount:hub:observed",
    }


def test_check_ignores_the_actor_flag(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    _stub(path)
    rc, _out, err = _run(["check", NAME, "--actor", "kevin"], path)
    assert (rc, err) == (0, "")
    actors = {row["actor"] for row in _state(path)["log"] if row["field"] == "cpu_count"}
    assert actors == {"check"}


def test_check_twice_is_unchanged_the_second_time(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    _stub(path)
    assert _run(["check", NAME], path)[0] == 0

    rc, out, err = _run(["check", NAME], path, now="2026-11-28T10:01:00Z")
    assert (rc, err) == (0, "")
    assert out.splitlines() == [
        "check gms-recorder: unchanged",
        "liveness: ok (process true, newest file 120s ago, free 26GB)",
    ]


# --- a card without watch fields (A81) --------------------------------------------

def test_card_without_watch_fields_reports_unknown_and_clears_the_verdict(tmp_path):
    path = tmp_path / "ops.db"
    _card(path, QUIET, watch=False, mounts={"hub": "0.4.0"})
    stub = _stub(path, name=QUIET)

    rc, out, err = _run(["check", QUIET], path)
    assert (rc, err) == (0, "")
    assert "pgrep" not in stub.calls[0][1]
    assert "find" not in stub.calls[0][1]
    assert "check quiet-box process_alive: - -> unknown" in out
    assert "check quiet-box liveness: - -> unknown" in out
    assert out.splitlines()[-1] == (
        "liveness: unknown (process unknown, newest file -, free -)"
    )

    card = _state(path, QUIET)["card"]
    assert card["process_alive"] == "unknown"
    assert card["liveness"] == "unknown"
    assert card["newest_file_age_s"] is None
    assert card["watch_free_gb"] is None
    assert card["cpu_count"] == 4                      # the rest of the probe still lands
    assert card["services"] == "container:gms-recorder,container:rec-hub"


def test_a_second_check_without_watch_fields_resets_old_file_figures(tmp_path):
    path = tmp_path / "ops.db"
    _card(path, QUIET, watch=False, mounts={"hub": "0.4.0"})
    con = store.connect(path)
    try:
        store.observe_card(con, QUIET, {"newest_file_age_s": 5, "watch_free_gb": 9,
                                        "process_alive": "true", "liveness": "ok"},
                           how="an earlier probe", now=CREATED)
    finally:
        con.close()
    _stub(path, name=QUIET)

    assert _run(["check", QUIET], path)[0] == 0
    card = _state(path, QUIET)["card"]
    assert card["newest_file_age_s"] is None
    assert card["watch_free_gb"] is None
    assert card["process_alive"] == "unknown"
    assert card["liveness"] == "unknown"


# --- liveness from the process table only (A82) -----------------------------------

def test_old_log_but_the_process_is_gone_is_down(tmp_path):
    path = tmp_path / "ops.db"
    _card(path, DEAD)
    old = CAPTURED.replace("1764329880.5000000", "1764000000.0000000")
    old = old.replace("412300 python3 -m collector --serve\n", "")
    _stub(path, output=old, name=DEAD)

    rc, out, err = _run(["check", DEAD], path)
    assert (rc, err) == (0, "")
    assert "liveness: down (process false, newest file 330000s ago, free 26GB)" in out
    card = _state(path, DEAD)["card"]
    assert card["process_alive"] == "false"
    assert card["liveness"] == "down"
    assert card["newest_file_age_s"] == 330000      # the age is stored, never judged


def test_pgrep_rc_1_is_down_and_still_exits_zero(tmp_path):
    path = tmp_path / "ops.db"
    _card(path, DEAD)
    gone = CAPTURED.replace(
        "412300 python3 -m collector --serve\n"
        "412311 /bin/sh -c : hops-check-probe; echo '@@nproc'\n@@rc=0",
        "@@rc=1",
    )
    _stub(path, output=gone, name=DEAD)

    rc, out, err = _run(["check", DEAD], path)
    assert (rc, err) == (0, "")
    assert "check dead-box process_alive: - -> false" in out
    assert _state(path, DEAD)["card"]["liveness"] == "down"


# --- one failed section is UNKNOWN, the rest still lands --------------------------

def test_one_unknown_section_keeps_the_other_facts(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    broken = CAPTURED.replace(
        "              total        used        free      shared  buff/cache   available\n"
        "Mem:           7937        1234        2345         123        4357        6300\n"
        "Swap:             0             0           0\n@@rc=0",
        "\nsh: 1: free: not found\n@@rc=127",
    )
    _stub(path, output=broken)

    rc, out, err = _run(["check", NAME], path)
    assert (rc, err) == (0, "")
    assert "check gms-recorder cpu_count: - -> 4" in out
    assert "ram_mb" not in out
    assert out.splitlines()[-1] == "UNKNOWN  free: exited rc 127"
    assert _state(path)["card"]["ram_mb"] is None


# --- refusals: nothing is written and nothing is dialled --------------------------

def _assert_refused(path, argv, *, needle):
    stub = sshrun.StubSsh(script={})
    sshrun.set_runner(stub)
    before = _state(path)
    rc, out, err = _run(argv, path)
    assert rc == 1 and out == ""
    assert err.startswith("refused: ") and len(err.splitlines()) == 1, err
    assert needle in err, err
    assert stub.calls == []
    assert _state(path) == before
    return err


def test_check_refuses_a_stopped_card(tmp_path):
    path = tmp_path / "ops.db"
    _card(path, state="stopped")
    _assert_refused(path, ["check", NAME], needle="try: hermes ops show gms-recorder")


def test_check_refuses_a_card_without_an_address(tmp_path):
    path = tmp_path / "ops.db"
    _card(path, address=None)
    err = _assert_refused(path, ["check", NAME],
                          needle="hermes ops observe gms-recorder address=<ip>")
    assert "--how" in err


def test_check_refuses_an_unknown_card(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    _assert_refused(path, ["check", "ghost-box"], needle="try: hermes ops show ghost-box")


def test_ssh_error_writes_nothing_and_prints_ssh_print(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    stub = sshrun.StubSsh(error=sshrun.SshError("timeout", "no route to host"))
    sshrun.set_runner(stub)
    before = _state(path)

    rc, out, err = _run(["check", NAME], path)
    assert rc == 1 and out == ""
    assert err.startswith("refused: ssh timeout: no route to host | try: ")
    assert SSH_TRY in err
    assert stderr_single_line(err)
    assert len(stub.calls) == 1                 # the call was attempted
    assert _state(path) == before


def test_ssh_rc_255_writes_nothing_and_prints_ssh_print(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    con = store.connect(path)
    try:
        script = probe.build_script(store.get_card(con, NAME),
                                    sorted({m["product"]
                                            for m in store.get_mounts(con, NAME)}))
    finally:
        con.close()
    sshrun.set_runner(sshrun.StubSsh(script={
        script: sshrun.SshResult(255, "", "Permission denied (publickey)."),
    }))
    before = _state(path)

    rc, out, err = _run(["check", NAME], path)
    assert rc == 1 and out == ""
    assert "rc 255" in err and "Permission denied" in err
    assert SSH_TRY in err
    assert stderr_single_line(err)
    assert _state(path) == before


def test_a_probe_exit_code_is_refused_and_writes_nothing(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    con = store.connect(path)
    try:
        script = probe.build_script(store.get_card(con, NAME),
                                    sorted({m["product"]
                                            for m in store.get_mounts(con, NAME)}))
    finally:
        con.close()
    sshrun.set_runner(sshrun.StubSsh(script={script: sshrun.SshResult(3, "junk", "")}))
    before = _state(path)

    rc, out, err = _run(["check", NAME], path)
    assert rc == 1 and out == ""
    assert "probe exited rc 3" in err
    assert _state(path) == before


def stderr_single_line(err):
    return len(err.splitlines()) == 1


# --- --dry-run and --json ---------------------------------------------------------

def test_dry_run_probes_but_writes_nothing(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    stub = _stub(path)
    before = _state(path)

    rc, out, err = _run(["check", NAME, "--dry-run"], path)
    assert (rc, err) == (0, "")
    assert len(stub.calls) == 1                 # the probe still ran: it is read-only
    assert out.splitlines()[0] == "(dry run) check gms-recorder cpu_count: - -> 4"
    assert out.splitlines()[-1].startswith("(dry run) liveness: ok ")
    assert _state(path) == before


def test_json_payload_carries_the_changes_and_the_probe_block(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    _stub(path)

    rc, out, err = _run(["check", NAME, "--json"], path)
    assert (rc, err) == (0, "")
    payload = json.loads(out)
    assert (payload["ok"], payload["exit"], payload["card"], payload["dry_run"]) == (
        True, 0, NAME, False,
    )
    changes = {row["field"]: row for row in payload["changes"]}
    assert changes["cpu_count"]["new"] == "4" and changes["cpu_count"]["old"] is None
    assert changes["liveness"]["new"] == "ok"
    assert payload["probe"]["liveness"] == "ok"
    assert payload["probe"]["mounts"] == {"gms": "1.2.3", "hub": "0.4.0"}
    assert payload["probe"]["fields"]["cpu_count"] == 4
    assert payload["probe"]["unknown"] == []


def test_json_dry_run_is_marked_and_nothing_is_written(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    _stub(path)
    before = _state(path)
    rc, out, err = _run(["check", NAME, "--dry-run", "--json"], path)
    assert (rc, err) == (0, "")
    assert json.loads(out)["dry_run"] is True
    assert _state(path) == before


def test_json_refusal_is_one_object(tmp_path):
    path = tmp_path / "ops.db"
    _card(path, state="stopped")
    rc, out, err = _run(["check", NAME, "--json"], path)
    assert rc == 1 and err == ""
    payload = json.loads(out)
    assert payload["ok"] is False and payload["exit"] == 1
    assert payload["rule"] == "state"


# --- what the store may and may not hold (A22) ------------------------------------

def test_raw_output_never_reaches_the_store(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    _stub(path)
    assert _run(["check", NAME], path)[0] == 0

    dump = _dump(path)
    for needle in ("OpenBSD Secure Shell server", "--serve", "ghcr.io/kevin/gms",
                   "registry.example.com:5000", "load average", "Swap:",
                   "Filesystem", "@@", "hops-check-probe"):
        assert needle not in dump, needle
    # the parsed facts are there
    assert "1.2.3" in dump and "gms.service" in dump


# --- the verb tree ----------------------------------------------------------------

def test_check_is_a_write_verb_with_the_write_options():
    assert "check" in cli.WRITE_VERBS
    assert "check" not in cli.STUB_VERBS
    assert "check" not in cli.CLOUD_VERBS and "check" not in cli.LIFECYCLE_VERBS
    assert "  check NAME [--dry-run] [--actor A] [--json]" in cli.USAGE_LINES

    rc, out, _err = _run([], "/nonexistent/none/ops.db")
    assert rc == 0 and "check NAME [--dry-run] [--actor A] [--json]" in out


def test_show_lists_the_six_probed_fields_as_observed(tmp_path):
    path = tmp_path / "ops.db"
    _card(path)
    _stub(path)
    assert _run(["check", NAME], path)[0] == 0

    rc, out, err = _run(["show", NAME], path)
    assert (rc, err) == (0, "")
    for field in ("uptime_s", "process_alive", "newest_file_age_s", "watch_free_gb",
                  "liveness", "services"):
        assert "  %s (observed): " % field in out, field
        assert model.owner_of(field) == "observed", field
    assert "  liveness (observed): ok" in out
