"""The ops desktop page's fixtures are what the REAL API answers (OPS-14 part A).

A hand-shaped fixture once let a page crash pass its smoke test (the reference lesson:
the API sent counters the fixture never had), so the page's node tests read
``tests/ui/fixtures/*.json`` generated HERE: a throwaway HERMES_HOME seeded through the
real store functions, the real ``dashboard/plugin_api.py`` routes over it, and the store
clock pinned to one stamp, so every age, stale flag and rate is deterministic.

Regenerate after an intended API change::

    OPS_UI_REGEN=1 pytest tests/test_ui_fixtures.py

Skipped when FastAPI is absent (the 3.9 gate); the fixtures it wrote stay committed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import store  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "dashboard" / "plugin_api.py"
FIXTURES = ROOT / "tests" / "ui" / "fixtures"
PREFIX = "/api/plugins/ops"

#: The store clock every payload is computed against (ages in the fixtures depend on it).
FROZEN = "2026-11-27T12:00:00Z"

RECORD = "doctl compute droplet list"
DESCRIBE = "aws ec2 describe-instances"

CARD_NAMES = {
    "gms-recorder", "old-ec2", "draft-box", "gone-box", "naked-run", "many-mounts",
    "quiet-box",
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


def _get(client: TestClient, path: str) -> dict:
    response = client.get(path)
    assert response.status_code == 200, (path, response.text)
    return response.json()


def _seed() -> None:
    """The seven cards the page must render, every write stamped with a fixed `now`.

    covered: running/stopped/drafted/destroyed, priced and unpriced, a mismatch, two
    sources, throwaway and keep, observed just now and days ago, never observed, a card
    with no notes, one product on a card and three.

    OPS-22 adds what the page's new keys read, all through the store functions: two sync
    runs (one an hour before the frozen clock, one three days), two untracked rows, two
    drift rows on one card, a stored liveness per card (`ok`, `down`, `unknown`) and the
    one `check` log row (old-ec2's dead verdict, which is also its `checked_at`). The
    liveness observations are stamped BEFORE each card's pinned last observation, so the
    ages the older assertions pin do not move.
    """
    con = store.connect()
    try:
        store.add_card(
            con, "gms-recorder",
            {"type": "droplet", "account": "do-prod", "region": "sgp1",
             "purpose": "record calls",
             "notes": "Records calls.\n\n- keep an eye on disk"},
            now="2026-11-26T08:00:00Z",
        )
        store.set_card(
            con, "gms-recorder",
            {"running_rate": "1.20", "stopped_rate": "1.20", "rate_source": "manual"},
            mounts={"gms": "9f3a1c2"}, now="2026-11-26T09:00:00Z",
        )
        store.observe_card(
            con, "gms-recorder", {"liveness": "ok"}, how="manual probe",
            now="2026-11-27T08:59:00Z",
        )
        store.observe_card(
            con, "gms-recorder", {"state": "running", "address": "10.0.0.4"},
            how=RECORD, mounts={"gms": "82ddc55"}, incarnation="d-1",
            now="2026-11-27T09:00:00Z",
        )

        store.add_card(
            con, "old-ec2",
            {"type": "ec2", "account": "prod", "region": "ap-southeast-1",
             "purpose": "old box", "keep": "throwaway"},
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
            con, "old-ec2", {"liveness": "down"}, how="check old-ec2 over ssh",
            actor="check", now="2026-11-25T11:30:00Z",
        )
        store.observe_card(
            con, "old-ec2", {"state": "stopped"}, how=DESCRIBE, now="2026-11-25T12:00:00Z",
        )

        store.add_card(
            con, "draft-box",
            {"type": "ec2", "account": "prod", "region": "ap-southeast-1"},
            now="2026-11-26T10:00:00Z",
        )

        store.add_card(
            con, "gone-box",
            {"type": "droplet", "account": "do-prod", "region": "sgp1", "purpose": "retired"},
            now="2026-11-24T10:00:00Z",
        )
        store.observe_card(
            con, "gone-box", {"state": "destroyed"}, how=RECORD, incarnation="d-0",
            now="2026-11-24T11:00:00Z",
        )

        store.add_card(
            con, "naked-run",
            {"type": "ec2", "account": "prod", "region": "ap-southeast-1",
             "purpose": "no rate on file"},
            now="2026-11-27T08:00:00Z",
        )
        store.observe_card(
            con, "naked-run", {"state": "running"}, how=DESCRIBE, incarnation="i-2",
            now="2026-11-27T11:30:00Z",
        )

        store.add_card(
            con, "many-mounts",
            {"type": "droplet", "account": "do-prod", "region": "sgp1",
             "purpose": "three products"},
            now="2026-11-27T08:10:00Z",
        )
        store.set_card(
            con, "many-mounts",
            {"running_rate": "2.00", "stopped_rate": "2.00", "rate_source": "manual"},
            now="2026-11-27T08:20:00Z",
        )
        store.observe_card(
            con, "many-mounts", {"state": "running"},
            how=RECORD, mounts={"gms": "1", "rec": "2", "hub": "3"}, incarnation="d-2",
            now="2026-11-27T11:59:30Z",
        )

        store.add_card(
            con, "quiet-box",
            {"type": "ec2", "account": "prod", "region": "ap-southeast-1",
             "purpose": "keeps running", "keep": "keep"},
            now="2026-11-26T11:00:00Z",
        )
        store.set_card(
            con, "quiet-box",
            {"running_rate": "0.10", "stopped_rate": "0.10", "rate_source": "manual"},
            now="2026-11-26T11:10:00Z",
        )
        store.observe_card(
            con, "quiet-box", {"state": "running"}, how=DESCRIBE, incarnation="i-3",
            now="2026-11-27T11:00:00Z",
        )
        store.observe_card(
            con, "quiet-box", {"liveness": "unknown"}, how="manual probe",
            now="2026-11-27T11:05:00Z",
        )

        # OPS-22: the tables the page's new summary keys and tiles read.
        store.put_sync_run(con, "do-prod", "sgp1", proposal_id="p-old", calls=3, denied=0,
                           now="2026-11-24T12:00:00Z")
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
    finally:
        con.close()


def _payloads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict:
    """filename -> payload, every one produced by the real API under a frozen clock."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    _seed()

    api = _load_api()
    monkeypatch.setattr(api.store, "now_utc", lambda: FROZEN)
    client = _client(api)

    listing = _get(client, PREFIX + "/cards")
    out = {"cards.json": listing}
    for card in listing["cards"]:
        name = card["name"]
        out["detail-%s.json" % name] = _get(client, PREFIX + "/cards/" + quote(name))

    # the empty store: a second home with no db at all (a GET must not create one)
    missing_home = tmp_path / "empty-home"
    monkeypatch.setenv("HERMES_HOME", str(missing_home))
    out["empty.json"] = _get(client, PREFIX + "/cards")
    assert not missing_home.exists(), "a GET created the store's directory"
    return out


def _text(payload) -> str:
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


# ------------------------------------------------------------------------- tests
def test_ui_fixtures_match_what_the_api_returns(monkeypatch, tmp_path: Path) -> None:
    generated = {name: _text(payload) for name, payload in _payloads(monkeypatch, tmp_path).items()}

    if os.environ.get("OPS_UI_REGEN") == "1":
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for name, text in generated.items():
            (FIXTURES / name).write_text(text, encoding="utf-8")

    committed = (
        {path.name: path.read_text(encoding="utf-8") for path in FIXTURES.glob("*.json")}
        if FIXTURES.is_dir() else {}
    )
    missing = sorted(set(generated) - set(committed))
    extra = sorted(set(committed) - set(generated))
    assert (missing, extra) == ([], []), (
        "tests/ui/fixtures/ and the API disagree on the file set:"
        f" missing={missing} extra={extra}; regenerate with OPS_UI_REGEN=1"
    )
    drifted = [name for name in sorted(generated) if committed[name] != generated[name]]
    assert drifted == [], (
        f"these fixtures are out of date with the API: {drifted}; regenerate with OPS_UI_REGEN=1"
    )


def test_the_fixture_covers_every_case_the_page_renders(monkeypatch, tmp_path: Path) -> None:
    payloads = _payloads(monkeypatch, tmp_path)
    listing = payloads["cards.json"]

    cards = {card["name"]: card for card in listing["cards"]}
    assert set(cards) == CARD_NAMES
    assert listing["summary"]["cards_total"] == 7
    assert listing["summary"]["by_state"] == {
        "drafted": 1, "running": 4, "stopped": 1, "destroyed": 1,
    }
    assert listing["summary"]["unpriced"] == 1          # naked-run has no rate
    assert cards["gms-recorder"]["dollars_per_day"] == 1.2
    assert cards["gms-recorder"]["rate_source"] == "manual"
    # the API sends the full mount flag row (S5 section 6 names three of its keys)
    assert [(flag["product"], flag["observed"], flag["declared"], flag["status"])
            for flag in cards["gms-recorder"]["mismatch"]] == [
        ("gms", "82ddc55", "9f3a1c2", "mismatch")
    ]
    assert cards["gms-recorder"]["observed_age_s"] == 10800      # 12:00 - 09:00
    assert cards["old-ec2"]["stale"] is True
    assert cards["draft-box"]["last_observed_at"] is None
    assert cards["draft-box"]["observed_age_s"] is None
    assert cards["naked-run"]["dollars_per_day"] is None
    assert cards["many-mounts"]["observed_age_s"] == 30
    assert len(cards["many-mounts"]["mounts"]) == 3
    assert cards["gone-box"]["state"] == "destroyed"

    # OPS-22: the new summary keys and the per-tile drift / liveness / check stamp.
    assert listing["summary"]["sync"] == {
        "last_sync_at": "2026-11-27T11:00:00Z",
        "age_s": 3600,
        "stale": False,
        "accounts": [
            {"account": "do-prod", "region": "sgp1", "at": "2026-11-24T12:00:00Z"},
            {"account": "kevin", "region": "ap-southeast-1", "at": "2026-11-27T11:00:00Z"},
        ],
    }
    assert listing["summary"]["untracked"] == 2
    assert listing["summary"]["drifted"] == 1
    assert [(row["provider"], row["provider_id"]) for row in listing["untracked"]] == [
        ("droplet", "d-900"), ("ec2", "i-900"),
    ]
    assert "seen_at" not in listing["untracked"][0]
    assert set(listing["untracked"][0]) == {
        "provider_id", "provider", "account", "region", "size", "state", "dollars_per_day",
    }
    assert cards["gms-recorder"]["drift"] == {
        "field": "size_slug", "cloud_value": "s-2vcpu-4gb",
        "card_value": "s-1vcpu-1gb", "count": 2,
    }
    assert cards["gms-recorder"]["liveness"] == "alive"
    assert cards["gms-recorder"]["checked_at"] is None      # no `check` row for it
    assert cards["old-ec2"]["drift"] is None
    assert cards["old-ec2"]["liveness"] == "dead"
    assert cards["old-ec2"]["checked_at"] == "2026-11-25T11:30:00Z"
    assert cards["quiet-box"]["liveness"] == "unknown"
    assert cards["draft-box"]["liveness"] == "unknown"
    assert cards["draft-box"]["checked_at"] is None

    detail = payloads["detail-gms-recorder.json"]
    assert set(detail) == {"card", "classes", "mounts", "incarnations", "log", "log_total",
                          "command", "liveness", "drift", "commands", "unavailable"}
    assert detail["card"]["notes"] == "Records calls.\n\n- keep an eye on disk"
    assert detail["classes"]["state"] == "observed"
    assert [incarnation["provider_id"] for incarnation in detail["incarnations"]] == ["d-1"]
    ids = [row["id"] for row in detail["log"]]
    assert ids == sorted(ids, reverse=True)
    assert "hermes ops set gms-recorder" in detail["command"]

    assert detail["liveness"] == {
        "state": "alive",
        "process_alive": None,
        "newest_file_age_s": None,
        "watch_free_gb": None,
        "uptime_s": None,
        "checked_at": None,
    }
    assert detail["drift"] == [
        {"field": "size_slug", "cloud_value": "s-2vcpu-4gb",
         "card_value": "s-1vcpu-1gb", "seen_at": "2026-11-27T11:00:00Z"},
        {"field": "state", "cloud_value": "stopped",
         "card_value": "running", "seen_at": "2026-11-27T11:00:00Z"},
    ]
    assert detail["commands"]["tunnel"] == (
        "hermes ops tunnel gms-recorder -L 8080:localhost:80 --print"
    )
    assert detail["commands"]["start_plan"] is None
    assert detail["unavailable"] == {"start_plan": "gms-recorder is running; start needs stopped"}

    empty = payloads["empty.json"]
    assert empty["cards"] == []
    assert empty["summary"]["cards_total"] == 0
    assert empty["summary"]["by_state"] == {
        "drafted": 0, "running": 0, "stopped": 0, "destroyed": 0,
    }
    assert empty["summary"]["sync"] is None
    assert empty["summary"]["untracked"] == 0
    assert empty["summary"]["drifted"] == 0
    assert empty["untracked"] == []
