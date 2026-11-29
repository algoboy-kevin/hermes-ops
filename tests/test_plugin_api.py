"""OPS-13: the read-only backend API for the Ops desktop page (``dashboard/plugin_api.py``).

Two GET routes only: ``/cards`` (the list payload) and ``/cards/{name}`` (the detail
payload), both built from ``views``/``store`` -- there is no second implementation of
$/day, staleness or mismatch. Skipped when FastAPI is absent; every test seeds a
throwaway HERMES_HOME through the real store functions, so the real ``~/.hermes`` store
is never touched.

``now`` is the real clock for the OPS-13 tests, so their age assertions only use stamps
that are days old (or absent): their staleness cannot flip back. Nothing asserts an
exact age there. The OPS-22 tests pin ``api.store.now_utc`` instead, because the sync
age, the drift count and ``checked_at`` are asserted to the second.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import cli  # noqa: E402
import store  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "dashboard" / "plugin_api.py"
MANIFEST_FILE = ROOT / "dashboard" / "manifest.json"
PLUGIN_FILE = ROOT / "plugin.yaml"
PREFIX = "/api/plugins/ops"

RECORD = "doctl compute droplet list"
DESCRIBE = "aws ec2 describe-instances"

CARD_KEYS = {
    "name", "type", "account", "region", "state", "purpose", "keep",
    "dollars_per_day", "rate_text", "rate_source", "mounts", "mismatch",
    "last_observed_at", "observed_age_s", "observed_text", "stale",
    # OPS-22 ruling 1: every tile also carries its drift, mapped liveness, check stamp.
    "drift", "liveness", "checked_at",
}
SUMMARY_KEYS = {
    "cards_total", "by_state", "fleet_dollars_per_day", "unpriced", "stale", "stale_hours",
    # OPS-22 ruling 1: the sync age block and the two counts.
    "sync", "untracked", "drifted",
}
DETAIL_KEYS = {
    "card", "classes", "mounts", "incarnations", "log", "log_total", "command",
    # OPS-22 ruling 2: the liveness block, the full drift list, the copy commands.
    "liveness", "drift", "commands", "unavailable",
}

EMPTY_SUMMARY = {
    "cards_total": 0,
    "by_state": {"drafted": 0, "running": 0, "stopped": 0, "destroyed": 0},
    "fleet_dollars_per_day": 0.0,
    "unpriced": 0,
    "stale": 0,
    "stale_hours": 24,
    "sync": None,
    "untracked": 0,
    "drifted": 0,
}


# ----------------------------------------------------------------------- plumbing

def _load_api():
    """Load dashboard/plugin_api.py under a unique name, as the host would."""
    name = "ops_plugin_api_under_test"
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _client(module) -> TestClient:
    app = FastAPI()
    app.include_router(module.router, prefix=PREFIX)
    return TestClient(app)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway HERMES_HOME; the real store is never touched."""
    hermes_home = tmp_path / "hermes-home"
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    return hermes_home


def _seed() -> Path:
    """gms-recorder (running, priced, mismatch), old-ec2 (stopped 48 h ago),
    draft-box (drafted, never observed), gone-box (destroyed).

    The cards are the ones tests/test_views.py seeds, through the store functions;
    HERMES_HOME already points at the throwaway home, so this is the store the API reads.
    """
    con = store.connect()
    try:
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
    finally:
        con.close()
    return store.db_path()


def _plugin_version() -> str:
    for line in PLUGIN_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip()
    raise AssertionError("plugin.yaml carries no version line")


def _cards(client: TestClient) -> dict:
    response = client.get(PREFIX + "/cards")
    assert response.status_code == 200, response.text
    return response.json()


def _by_name(payload: dict) -> dict:
    return {card["name"]: card for card in payload["cards"]}


# ----------------------------------------------------------------------- manifest

def test_manifest_is_valid_and_matches_the_plugin_version():
    manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
    assert manifest["name"] == "ops"
    assert manifest["api"] == "plugin_api.py"
    assert manifest["tab"]["hidden"] is True
    assert manifest["version"] == _plugin_version()


# ----------------------------------------------------------------------- /cards

def test_cards_payload_shape(home):
    _seed()
    client = _client(_load_api())

    payload = _cards(client)
    assert set(payload) == {"cards", "summary", "untracked"}

    cards = payload["cards"]
    assert len(cards) == 4
    assert sorted(card["name"] for card in cards) == [
        "draft-box", "gms-recorder", "gone-box", "old-ec2"
    ]
    for card in cards:
        assert set(card) == CARD_KEYS, card["name"]
        assert isinstance(card["mounts"], list), card["name"]
        for mount in card["mounts"]:
            assert set(mount) == {"product", "build_tag", "source"}, card["name"]
        assert isinstance(card["mismatch"], list), card["name"]

    summary = payload["summary"]
    assert set(summary) == SUMMARY_KEYS
    assert summary["cards_total"] == 4
    assert summary["by_state"] == {
        "drafted": 1, "running": 1, "stopped": 1, "destroyed": 1,
    }
    assert summary["fleet_dollars_per_day"] == 1.28
    assert summary["unpriced"] == 0
    assert summary["stale_hours"] == 24


def test_cards_age_and_stale_come_from_the_shared_helpers(home):
    """Only stamps that are days old (or absent) are asserted: a past stamp never
    becomes fresh, so these cannot flip with the wall clock."""
    _seed()
    cards = _by_name(_cards(_client(_load_api())))

    assert cards["old-ec2"]["stale"] is True
    assert cards["old-ec2"]["observed_text"].endswith("STALE")
    assert cards["draft-box"]["stale"] is True
    assert cards["draft-box"]["observed_text"] == "never STALE"
    assert cards["draft-box"]["last_observed_at"] is None
    assert cards["draft-box"]["observed_age_s"] is None

    # gms-recorder was observed recently (a fixed 2026-11-27T09:00:00Z stamp), so its
    # age is whatever the clock says: assert the field is a real age, never a value.
    assert isinstance(cards["gms-recorder"]["observed_age_s"], int)
    assert cards["gms-recorder"]["observed_age_s"] >= 0
    assert cards["gms-recorder"]["last_observed_at"] == "2026-11-27T09:00:00Z"


def test_cards_numbers_match_the_cli(home):
    db = _seed()
    client = _client(_load_api())
    api = _cards(client)

    # Views' now is fixed; the two calls use different `now` values, so stale/age are
    # excluded from the comparison (they must differ only by the clock).
    code, out, err = cli.run(["list", "--all", "--json"], db=str(db), now="2026-11-27T12:00:00Z",
                             tty=False, env={})
    assert code == 0, err
    printed = json.loads(out)

    mine = _by_name(api)
    theirs = {card["name"]: card for card in printed["cards"]}
    assert set(mine) == set(theirs) == {"gms-recorder", "old-ec2", "draft-box", "gone-box"}

    for name, card in theirs.items():
        assert mine[name]["dollars_per_day"] == card["dollars_per_day"], name
        assert mine[name]["rate_text"] == card["rate_text"], name
        assert mine[name]["mismatch"] == card["mismatch"], name
        assert [
            (mount["product"], mount["build_tag"], mount["source"])
            for mount in mine[name]["mounts"]
        ] == [
            (mount["product"], mount["build_tag"], mount["source"])
            for mount in card["mounts"]
        ], name

    assert api["summary"]["fleet_dollars_per_day"] == printed["fleet_dollars_per_day"]
    assert api["summary"]["unpriced"] == printed["unpriced"]
    assert api["summary"]["by_state"] == printed["summary"]["by_state"]
    assert api["summary"]["cards_total"] == printed["cards_total"]


def test_mismatch_and_mounts_are_reported(home):
    _seed()
    card = _by_name(_cards(_client(_load_api())))["gms-recorder"]

    assert len(card["mismatch"]) == 1
    flag = card["mismatch"][0]
    assert (flag["product"], flag["observed"], flag["declared"]) == (
        "gms", "82ddc55", "9f3a1c2",
    )
    assert {(mount["product"], mount["source"]) for mount in card["mounts"]} == {
        ("gms", "observed"), ("gms", "declared"),
    }
    assert {mount["build_tag"] for mount in card["mounts"]} == {"82ddc55", "9f3a1c2"}
    assert set(card["mounts"][0]) == {"product", "build_tag", "source"}


# ----------------------------------------------------------------------- /cards/{name}

def test_card_detail_payload(home):
    db = _seed()
    client = _client(_load_api())

    response = client.get(PREFIX + "/cards/gms-recorder")
    assert response.status_code == 200, response.text
    payload = response.json()

    assert set(payload) == DETAIL_KEYS
    assert payload["classes"]["state"] == "observed"
    assert payload["classes"]["purpose"] == "declared"

    card = payload["card"]
    for key in ("notes", "running_rate", "last_observed_how"):
        assert key in card, key
    assert card["running_rate"] == 1.2
    assert card["last_observed_how"] == RECORD

    log = payload["log"]
    assert 0 < len(log) <= 50
    ids = [row["id"] for row in log]
    assert ids == sorted(ids, reverse=True)

    code, out, err = cli.run(["log", "gms-recorder", "--json"], db=str(db), tty=False, env={})
    assert code == 0, err
    assert payload["log_total"] == json.loads(out)["log_total"]
    assert payload["log_total"] >= len(log)

    assert len(payload["incarnations"]) == 1
    assert payload["incarnations"][0]["provider_id"] == "d-1"
    assert payload["incarnations"][0]["ended_at"] is None
    assert payload["mounts"] == card["mounts"]
    assert "gms-recorder" in payload["command"]


def test_unknown_card_is_404(home):
    _seed()
    client = _client(_load_api())

    response = client.get(PREFIX + "/cards/nope")
    assert response.status_code == 404
    assert response.json() == {"error": "no card named 'nope'"}


# ----------------------------------------------------------------------- read-only

def test_missing_store_answers_empty_and_creates_nothing(home):
    client = _client(_load_api())

    response = client.get(PREFIX + "/cards")
    assert response.status_code == 200, response.text
    assert response.json() == {"cards": [], "summary": EMPTY_SUMMARY, "untracked": []}

    missing = client.get(PREFIX + "/cards/anything")
    assert missing.status_code == 404
    assert missing.json() == {"error": "no card named 'anything'"}

    assert not home.exists()  # a GET never creates the file or its directory


def test_get_never_writes(home):
    db = _seed()
    client = _client(_load_api())

    directory = db.parent
    before_names = sorted(path.name for path in directory.iterdir())
    before_hash = hashlib.sha256(db.read_bytes()).hexdigest()

    assert client.get(PREFIX + "/cards").status_code == 200
    assert client.get(PREFIX + "/cards/gms-recorder").status_code == 200

    assert hashlib.sha256(db.read_bytes()).hexdigest() == before_hash
    assert sorted(path.name for path in directory.iterdir()) == before_names


def test_get_never_needs_write_access(home):
    """A GET serves a store whose directory is read-only: reading never needs write
    access, so no `-wal`/`-shm` sidecar and no `mode=rwc` connection can appear."""
    db = _seed()
    directory = db.parent
    before_names = sorted(path.name for path in directory.iterdir())
    db.chmod(0o444)
    directory.chmod(0o555)
    try:
        client = _client(_load_api())
        response = client.get(PREFIX + "/cards")
        assert response.status_code == 200, response.text
        assert response.json()["summary"]["cards_total"] == 4
        assert client.get(PREFIX + "/cards/gms-recorder").status_code == 200
        assert sorted(path.name for path in directory.iterdir()) == before_names
    finally:
        directory.chmod(0o755)
        db.chmod(0o644)


def test_no_write_routes(home):
    _seed()
    client = _client(_load_api())

    for method in ("post", "put", "patch", "delete"):
        for path in ("/cards", "/cards/gms-recorder"):
            response = getattr(client, method)(PREFIX + path)
            assert response.status_code == 405, (method, path, response.status_code)


def test_newer_store_answers_503_and_is_untouched(home):
    path = _seed()
    raw = sqlite3.connect(str(path))
    try:
        raw.execute("PRAGMA user_version = 999")
        raw.commit()
    finally:
        raw.close()

    client = _client(_load_api())
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    response = client.get(PREFIX + "/cards")
    assert response.status_code == 503, response.text
    assert "upgrade the plugin" in response.json()["error"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_corrupt_store_answers_500_json_not_a_traceback(home):
    db = store.db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_bytes(b"not a database")

    client = _client(_load_api())
    response = client.get(PREFIX + "/cards")

    assert response.status_code == 500
    body = response.json()
    assert "error" in body


def test_never_calls_the_write_paths(home, monkeypatch):
    _seed()
    module = _load_api()
    client = _client(module)

    def boom(*args, **kwargs):
        raise AssertionError("the read-only API called a write path: %r %r" % (args, kwargs))

    for name in ("connect", "add_card", "set_card", "observe_card"):
        monkeypatch.setattr(module.store, name, boom)

    assert client.get(PREFIX + "/cards").status_code == 200
    assert client.get(PREFIX + "/cards/gms-recorder").status_code == 200


# --- parent additions (review of OPS-13) ---

def test_detail_log_is_capped_at_fifty_rows_while_log_total_counts_all(home):
    _seed()
    con = store.connect()
    try:
        for i in range(60):
            store.set_card(con, "gms-recorder", {"purpose": "p%d" % i},
                           now="2026-11-27T10:%02d:%02dZ" % (i // 60, i % 60))
    finally:
        con.close()
    payload = _client(_load_api()).get(PREFIX + "/cards/gms-recorder").json()
    assert len(payload["log"]) == 50
    assert payload["log_total"] >= 60 + 1
    assert payload["log"][0]["id"] > payload["log"][-1]["id"]


def test_the_connection_the_api_reads_through_refuses_writes(home):
    _seed()
    api = _load_api()
    con = api._open_ro()
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("CREATE TABLE intruder (a INTEGER)")
        with pytest.raises(sqlite3.OperationalError):
            con.execute("UPDATE card SET purpose = 'x'")
    finally:
        con.close()


def test_the_store_is_opened_read_only_not_merely_query_only(home):
    """OPS-22 M11: `mode=ro`, not a writable open guarded by a pragma.

    With ``query_only`` switched off the handle still cannot write, because the file
    itself was opened read-only. A ``mode=rw`` open (the mutant) writes here.
    """
    _seed()
    api = _load_api()
    con = api._open_ro()
    try:
        con.execute("PRAGMA query_only = 0")
        with pytest.raises(sqlite3.OperationalError):
            con.execute("UPDATE card SET purpose = 'x'")
        with pytest.raises(sqlite3.OperationalError):
            con.execute("CREATE TABLE intruder (a INTEGER)")
    finally:
        con.close()


def test_stale_threshold_is_one_day_in_the_summary(home):
    _seed()
    summary = _cards(_client(_load_api()))["summary"]
    assert summary["stale_hours"] == 24
    assert summary["stale"] >= 2          # old-ec2 (days old) and draft-box (never observed)


def test_the_wal_path_connection_refuses_writes_too(home):
    """While another connection holds the WAL open, the API takes the plain ro URI."""
    _seed()
    holder = store.connect()                       # keeps the -wal/-shm files alive
    try:
        assert Path("%s-wal" % store.db_path()).exists()
        con = _load_api()._open_ro()
        try:
            con.execute("PRAGMA query_only = 0")
            with pytest.raises(sqlite3.OperationalError):
                con.execute("UPDATE card SET purpose = 'x'")
        finally:
            con.close()
    finally:
        holder.close()


# --- OPS-22: sync age, drift, untracked, liveness and the copy commands ----------
#
# These tests pin the clock (``api.store.now_utc``) because the new keys carry whole
# ages; nothing here depends on the wall clock.

OPS22_NOW = "2026-11-27T12:00:00Z"
CHECK_HOW = "check %s over ssh"


def _freeze(monkeypatch: pytest.MonkeyPatch, api, stamp: str = OPS22_NOW) -> None:
    """Pin the API's clock; the store writes below pass their own ``now=``."""
    monkeypatch.setattr(api.store, "now_utc", lambda: stamp)


def _ops22_seed() -> Path:
    """``_seed()`` plus what the new keys report, every row written by a store function.

    Two sync runs (one an hour old, one two days old), two untracked rows, two drift
    rows on one card, a stored liveness per card and `check` log rows on two cards.
    """
    db = _seed()
    con = store.connect()
    try:
        store.put_sync_run(con, "do-prod", "sgp1", proposal_id="p-old", calls=3, denied=0,
                           now="2026-11-25T12:00:00Z")
        store.put_sync_run(con, "kevin", "ap-southeast-1", proposal_id="p-new", calls=5,
                           denied=1, now="2026-11-27T11:00:00Z")
        store.replace_untracked(con, "prod", "ap-southeast-1", [
            {"provider_id": "i-900", "provider": "ec2", "size": "t3.micro",
             "state": "running", "dollars_per_day": 0.0104},
            {"provider_id": "d-900", "provider": "droplet", "size": "s-1vcpu-1gb",
             "state": "stopped", "dollars_per_day": None},
        ], now="2026-11-27T11:00:00Z")
        store.replace_drift(con, "do-prod", "sgp1", [
            {"card": "gms-recorder", "field": "size_slug",
             "cloud_value": "s-2vcpu-4gb", "card_value": "s-1vcpu-1gb"},
            {"card": "gms-recorder", "field": "state",
             "cloud_value": "stopped", "card_value": "running"},
        ], now="2026-11-27T11:00:00Z")
        store.observe_card(con, "gms-recorder", {"liveness": "ok"},
                           how=CHECK_HOW % "gms-recorder", actor="check",
                           now="2026-11-27T10:30:00Z")
        store.observe_card(con, "old-ec2", {"liveness": "down"},
                           how=CHECK_HOW % "old-ec2", actor="check",
                           now="2026-11-27T10:00:00Z")
        # an `agent` row, never a `check` one: gone-box's checked_at must stay null
        store.observe_card(con, "gone-box", {"liveness": "unknown"}, how="manual look",
                           now="2026-11-24T12:00:00Z")
    finally:
        con.close()
    return db


def test_cards_report_sync_untracked_drift_and_liveness(home, monkeypatch):
    """A94 (list): every new key of ruling 1, with its exact value, off stored tables."""
    _ops22_seed()
    api = _load_api()
    _freeze(monkeypatch, api)
    payload = _cards(_client(api))

    summary = payload["summary"]
    assert summary["sync"] == {
        "last_sync_at": "2026-11-27T11:00:00Z",
        "age_s": 3600,
        "stale": False,
        "accounts": [                     # the get_sync_runs order: account, region
            {"account": "do-prod", "region": "sgp1", "at": "2026-11-25T12:00:00Z"},
            {"account": "kevin", "region": "ap-southeast-1", "at": "2026-11-27T11:00:00Z"},
        ],
    }
    assert summary["untracked"] == 2
    assert summary["drifted"] == 1        # one card holds both drift rows
    assert summary["cards_total"] == 4    # the pre-existing keys are unchanged

    untracked = payload["untracked"]
    assert [row["provider_id"] for row in untracked] == ["d-900", "i-900"]
    for row in untracked:
        assert set(row) == {
            "provider_id", "provider", "account", "region", "size", "state",
            "dollars_per_day",
        }
    assert untracked[0] == {
        "provider_id": "d-900", "provider": "droplet", "account": "prod",
        "region": "ap-southeast-1", "size": "s-1vcpu-1gb", "state": "stopped",
        "dollars_per_day": None,
    }
    assert untracked[1]["dollars_per_day"] == 0.0104

    cards = _by_name(payload)
    assert set(cards) == {"draft-box", "gms-recorder", "gone-box", "old-ec2"}
    for card in cards.values():
        assert set(card) == CARD_KEYS, card["name"]

    assert cards["gms-recorder"]["drift"] == {
        "field": "size_slug", "cloud_value": "s-2vcpu-4gb",
        "card_value": "s-1vcpu-1gb", "count": 2,
    }
    assert cards["gms-recorder"]["liveness"] == "alive"          # stored "ok"
    assert cards["gms-recorder"]["checked_at"] == "2026-11-27T10:30:00Z"
    assert cards["old-ec2"]["drift"] is None
    assert cards["old-ec2"]["liveness"] == "dead"                # stored "down"
    assert cards["old-ec2"]["checked_at"] == "2026-11-27T10:00:00Z"
    assert cards["draft-box"]["liveness"] == "unknown"           # never probed
    assert cards["draft-box"]["checked_at"] is None
    assert cards["gone-box"]["liveness"] == "unknown"            # stored "unknown"
    assert cards["gone-box"]["checked_at"] is None               # only agent rows


def test_sync_stale_flag_uses_the_one_day_threshold(home, monkeypatch):
    """25 h old is stale, 23 h is fresh: one rule, the page's 24 h (never `>=`)."""
    con = store.connect()
    try:
        store.put_sync_run(con, "kevin", "ap-southeast-1", proposal_id="p", calls=1, denied=0,
                           now="2026-11-26T11:00:00Z")
    finally:
        con.close()
    api = _load_api()
    _freeze(monkeypatch, api)
    client = _client(api)

    stale = _cards(client)["summary"]["sync"]
    assert stale["age_s"] == 25 * 3600
    assert stale["stale"] is True

    con = store.connect()
    try:
        store.put_sync_run(con, "kevin", "ap-southeast-1", proposal_id="p2", calls=1, denied=0,
                           now="2026-11-26T13:00:00Z")
    finally:
        con.close()

    fresh = _cards(client)["summary"]["sync"]
    assert fresh["age_s"] == 23 * 3600
    assert fresh["stale"] is False


def test_sync_is_null_before_the_first_sync(home, monkeypatch):
    """never-synced: no sync_run row answers null, not an empty block."""
    _seed()
    api = _load_api()
    _freeze(monkeypatch, api)
    payload = _cards(_client(api))

    assert payload["summary"]["sync"] is None
    assert payload["summary"]["untracked"] == 0
    assert payload["summary"]["drifted"] == 0
    assert payload["untracked"] == []


def test_card_detail_reports_liveness_drift_and_commands(home, monkeypatch):
    """A94 (detail): the liveness block, the full drift list and the copy commands."""
    _ops22_seed()
    api = _load_api()
    _freeze(monkeypatch, api)
    client = _client(api)

    payload = client.get(PREFIX + "/cards/gms-recorder").json()
    assert set(payload) == DETAIL_KEYS
    assert payload["liveness"] == {
        "state": "alive",
        "process_alive": None,
        "newest_file_age_s": None,
        "watch_free_gb": None,
        "uptime_s": None,
        "checked_at": "2026-11-27T10:30:00Z",
    }
    assert payload["drift"] == [
        {"field": "size_slug", "cloud_value": "s-2vcpu-4gb",
         "card_value": "s-1vcpu-1gb", "seen_at": "2026-11-27T11:00:00Z"},
        {"field": "state", "cloud_value": "stopped",
         "card_value": "running", "seen_at": "2026-11-27T11:00:00Z"},
    ]
    assert payload["commands"] == {
        "sync": "hermes ops sync --account do-prod --region sgp1",
        "check": "hermes ops check gms-recorder",
        "ssh": "hermes ops ssh gms-recorder",
        "tunnel": "hermes ops tunnel gms-recorder -L 8080:localhost:80 --print",
        "start_plan": None,
        "stop_plan": "hermes ops stop gms-recorder",
    }
    assert payload["unavailable"] == {"start_plan": "gms-recorder is running; start needs stopped"}

    stopped = client.get(PREFIX + "/cards/old-ec2").json()
    assert stopped["liveness"]["state"] == "dead"
    assert stopped["drift"] == []
    assert stopped["commands"]["check"] is None
    assert stopped["commands"]["ssh"] is None
    assert stopped["commands"]["tunnel"] is None
    assert stopped["commands"]["start_plan"] == "hermes ops start old-ec2"
    assert stopped["commands"]["stop_plan"] is None
    assert list(stopped["unavailable"].values()) == [
        "old-ec2 is stopped; check needs running",
        "old-ec2 is stopped; ssh needs running",
        "old-ec2 is stopped; tunnel needs running",
        "old-ec2 is stopped; stop needs running",
    ]

    drafted = client.get(PREFIX + "/cards/draft-box").json()
    assert drafted["liveness"]["state"] == "unknown"
    assert drafted["liveness"]["checked_at"] is None
    assert drafted["commands"]["start_plan"] is None
    assert list(drafted["unavailable"].values()) == [
        "draft-box is drafted; check needs running",
        "draft-box is drafted; ssh needs running",
        "draft-box is drafted; tunnel needs running",
        "draft-box is drafted; start needs stopped",
        "draft-box is drafted; stop needs running",
    ]

    destroyed = client.get(PREFIX + "/cards/gone-box").json()
    assert destroyed["commands"]["sync"] == "hermes ops sync --account do-prod --region sgp1"
    assert destroyed["commands"]["start_plan"] is None
    assert destroyed["commands"]["stop_plan"] is None
    assert list(destroyed["unavailable"].values()) == [
        "gone-box is destroyed; check needs running",
        "gone-box is destroyed; ssh needs running",
        "gone-box is destroyed; tunnel needs running",
        "gone-box is destroyed; start needs stopped",
        "gone-box is destroyed; stop needs running",
    ]


def test_the_new_reads_write_nothing_and_call_no_write_path(home, monkeypatch):
    """Ruling 3: the same read-only connection, no write verb, bytes identical."""
    db = _ops22_seed()
    api = _load_api()
    _freeze(monkeypatch, api)
    client = _client(api)

    before_hash = hashlib.sha256(db.read_bytes()).hexdigest()
    before_names = sorted(path.name for path in db.parent.iterdir())

    def boom(*args, **kwargs):
        raise AssertionError("a read of the new tables called a write path: %r" % (args,))

    for name in ("connect", "add_card", "set_card", "observe_card", "put_sync_run",
                 "replace_untracked", "replace_drift", "log_run", "apply_sync",
                 "mark_proposal_applied"):
        monkeypatch.setattr(api.store, name, boom)

    assert client.get(PREFIX + "/cards").status_code == 200
    for name in ("gms-recorder", "old-ec2", "draft-box", "gone-box"):
        assert client.get(PREFIX + "/cards/" + name).status_code == 200

    assert hashlib.sha256(db.read_bytes()).hexdigest() == before_hash
    assert sorted(path.name for path in db.parent.iterdir()) == before_names


def _extra_statements(api, monkeypatch, client):
    """The list read's statements that touch the four new tables."""
    seen = []
    original = api._open_ro

    def traced():
        con = original()
        con.set_trace_callback(seen.append)
        return con

    monkeypatch.setattr(api, "_open_ro", traced)
    response = client.get(PREFIX + "/cards")
    assert response.status_code == 200, response.text
    monkeypatch.setattr(api, "_open_ro", original)
    names = ("sync_run", "untracked", "drift", "change_log")
    return [statement for statement in seen if any(name in statement for name in names)]


def test_the_list_read_runs_one_query_per_new_table_not_one_per_card(home, monkeypatch):
    """Ruling 4: the extra reads are one statement per table, whatever the card count."""
    con = store.connect()
    try:
        store.add_card(con, "only-box", {"type": "ec2", "account": "prod",
                                        "region": "ap-southeast-1"},
                       now="2026-11-26T08:00:00Z")
    finally:
        con.close()

    api = _load_api()
    _freeze(monkeypatch, api)
    client = _client(api)

    one_card = _extra_statements(api, monkeypatch, client)
    assert len(one_card) == 4, one_card

    con = store.connect()
    try:
        for index in range(7):
            store.add_card(con, "extra-box-%d" % index,
                           {"type": "ec2", "account": "prod", "region": "ap-southeast-1"},
                           now="2026-11-26T09:00:00Z")
    finally:
        con.close()

    eight_cards = _extra_statements(api, monkeypatch, client)
    assert len(eight_cards) == 4, eight_cards
    assert len(_cards(client)["cards"]) == 8
    for table in ("sync_run", "untracked", "drift", "change_log"):
        assert sum(1 for statement in eight_cards if table in statement) == 1, table


def test_a_v1_store_still_answers_with_the_new_keys_empty(home, monkeypatch):
    """Ruling 3: a store older than the new tables answers, never a 500."""
    db = store.db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    con = store.connect(db, migrations=store.MIGRATIONS[:1])
    try:
        store.add_card(con, "old-box", {"type": "ec2", "account": "prod",
                                        "region": "ap-southeast-1"},
                       now="2026-11-24T08:00:00Z")
        store.observe_card(con, "old-box", {"state": "running"}, how=DESCRIBE,
                           incarnation="i-1", now="2026-11-24T09:00:00Z")
    finally:
        con.close()

    api = _load_api()
    _freeze(monkeypatch, api)
    client = _client(api)

    payload = client.get(PREFIX + "/cards")
    assert payload.status_code == 200, payload.text
    body = payload.json()
    assert body["summary"]["sync"] is None
    assert body["summary"]["untracked"] == 0
    assert body["summary"]["drifted"] == 0
    assert body["untracked"] == []
    card = _by_name(body)["old-box"]
    assert card["liveness"] == "unknown"
    assert card["drift"] is None
    assert card["checked_at"] is None

    detail = client.get(PREFIX + "/cards/old-box")
    assert detail.status_code == 200, detail.text
    assert detail.json()["liveness"] == {
        "state": "unknown", "process_alive": None, "newest_file_age_s": None,
        "watch_free_gb": None, "uptime_s": None, "checked_at": None,
    }
    assert detail.json()["drift"] == []
    assert detail.json()["commands"]["check"] == "hermes ops check old-box"


def test_a_v2_store_answers_and_reads_its_drift(home, monkeypatch):
    """Ruling 3: v2 has the drift table but no `liveness` column: still no 500."""
    db = store.db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    con = store.connect(db, migrations=store.MIGRATIONS[:2])
    try:
        store.add_card(con, "gap-box", {"type": "ec2", "account": "prod",
                                        "region": "ap-southeast-1"},
                       now="2026-11-26T08:00:00Z")
        store.observe_card(con, "gap-box", {"state": "running"}, how=DESCRIBE,
                           incarnation="i-5", now="2026-11-26T09:00:00Z")
        store.replace_drift(con, "prod", "ap-southeast-1", [
            {"card": "gap-box", "field": "state", "cloud_value": "stopped",
             "card_value": "running"},
        ], now="2026-11-27T11:00:00Z")
    finally:
        con.close()

    api = _load_api()
    _freeze(monkeypatch, api)
    client = _client(api)

    payload = client.get(PREFIX + "/cards").json()
    card = _by_name(payload)["gap-box"]
    assert card["drift"] == {
        "field": "state", "cloud_value": "stopped", "card_value": "running", "count": 1,
    }
    assert card["liveness"] == "unknown"          # no liveness column at v2
    assert payload["summary"]["drifted"] == 1
    assert client.get(PREFIX + "/cards/gap-box").json()["drift"] == [
        {"field": "state", "cloud_value": "stopped", "card_value": "running",
         "seen_at": "2026-11-27T11:00:00Z"},
    ]
