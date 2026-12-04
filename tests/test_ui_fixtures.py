"""The page's fixtures are exactly what the seven routes answer (OPS-40).

A hand-shaped fixture once let a page crash pass its smoke test, so the page's
node tests read ``tests/ui/fixtures/api-*.json`` generated HERE: a fake ``james``
on PATH answers the same envelopes the real binary emits (v1.2.0 shapes, golden
``go-james/testdata/json``), the real ``dashboard/plugin_api.py`` routes serve
them, and each fixture is the response body byte for byte.

Regenerate after an intended API change::

    OPS_UI_REGEN=1 pytest tests/test_ui_fixtures.py

Skipped when FastAPI is absent; the fixtures it wrote stay committed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from test_dashboard_james import (  # noqa: E402
    EMPTY_LIST, allow_real_subprocess, install_fake_james, sample_replies,
)

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "dashboard" / "plugin_api.py"
FIXTURES = ROOT / "tests" / "ui" / "fixtures"
PREFIX = "/api/plugins/ops"

#: fixture stem -> route, in the order the fixtures are produced
ROUTES = (
    ("api-info", "/info"),
    ("api-cards", "/cards"),
    ("api-status", "/status"),
    ("api-check", "/check"),
    ("api-doctor", "/doctor"),
    ("api-sync", "/sync?adapter=aws&region=us-east-1"),
    ("api-card-gms-recorder", "/card/gms-recorder"),
    ("api-card-gms-storage1-fit", "/card/gms-storage1-fit"),
)


@pytest.fixture(autouse=True)
def _real_subprocess_for_this_module(monkeypatch):
    allow_real_subprocess(monkeypatch)
    yield


def _load_api():
    """Load dashboard/plugin_api.py by file path, as the Hermes host does."""
    name = "ops_plugin_api_fixture_gen"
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
    response = client.get(PREFIX + path)
    assert response.status_code == 200, (path, response.text)
    return response.json()


def _build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, dict]:
    """stem -> payload, every one produced by the real API over fake james."""
    fake = install_fake_james(tmp_path, monkeypatch)
    client = _client(_load_api())

    out: dict[str, dict] = {stem: _get(client, path) for stem, path in ROUTES}

    # the empty store: james answers a list with no cards, so the page shows its
    # EmptyState rather than a placeholder row
    fake.reply({"list": {"json": EMPTY_LIST}})
    out["api-empty-cards"] = _get(client, "/cards")

    # the failure the page must render without rows: exit 2, no envelope at all
    fake.reply({"status": {"exit": 2, "raw": ""}})
    failed = client.get(PREFIX + "/status")
    assert failed.status_code == 503, failed.text
    out["api-error-store"] = {"status": failed.status_code, "body": failed.json()}
    return out


def _text(payload) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# ------------------------------------------------------------------------- tests
def test_ui_fixtures_match_what_the_api_returns(monkeypatch, tmp_path: Path) -> None:
    generated = {stem: _text(payload) for stem, payload in _build(monkeypatch, tmp_path).items()}

    if os.environ.get("OPS_UI_REGEN") == "1":
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for stem, text in generated.items():
            (FIXTURES / (stem + ".json")).write_text(text, encoding="utf-8")

    committed = (
        {path.stem: path.read_text(encoding="utf-8")
         for path in FIXTURES.glob("api-*.json")}
        if FIXTURES.is_dir() else {}
    )
    missing = sorted(set(generated) - set(committed))
    extra = sorted(set(committed) - set(generated))
    assert (missing, extra) == ([], []), (
        "tests/ui/fixtures/ and the API disagree on the file set:"
        f" missing={missing} extra={extra}; regenerate with OPS_UI_REGEN=1"
    )
    drifted = [stem for stem in sorted(generated) if committed[stem] != generated[stem]]
    assert drifted == [], (
        f"these fixtures are out of date with the API: {drifted}; regenerate with OPS_UI_REGEN=1"
    )


def test_the_fixture_covers_every_route_and_both_non_200_states(monkeypatch,
                                                               tmp_path: Path) -> None:
    payloads = _build(monkeypatch, tmp_path)
    expected = {stem for stem, _ in ROUTES} | {"api-empty-cards", "api-error-store"}
    assert set(payloads) == expected


def test_the_fixture_carries_the_shapes_the_page_reads(monkeypatch,
                                                       tmp_path: Path) -> None:
    payloads = _build(monkeypatch, tmp_path)

    # /cards: list.cards[] keys are lowercase; a null findings stays null
    cards = payloads["api-cards"]
    assert set(cards) == {"schema", "command", "ok", "cards", "findings"}
    # v1.4.0 rows carry the machine's shape: the two R37 members are joined by the
    # scope and staleness fields the page already reads from the same row.
    assert set(cards["cards"][0]) == {
        "id", "name", "adapter", "state", "account", "region", "path",
        "cost_per_day", "size", "specs", "stale"}
    assert cards["findings"] is None
    assert [card["cost_per_day"] for card in cards["cards"]] == ["1.20", "?"]

    # /status: `total` is james' number (not len(cards)); costs[].card is a path;
    # mismatches is null, never an invented empty array
    status = payloads["api-status"]
    assert status["total"] == 2
    assert [cost["card"] for cost in status["costs"]] == [
        "machines/gms-recorder.yaml", "machines/gms-storage1-fit.yaml",
    ]
    assert status["mismatches"] is None
    assert status["stale"] == ["machines/gms-storage1-fit.yaml"]
    assert status["next"]["steps"]

    # /card/{id}: show.card keys are capitalised, Watch is null, ChangeLog has At
    show = payloads["api-card-gms-storage1-fit"]
    assert {"id", "name", "adapter", "declared", "observed", "watch",
            "change_log"} <= set(show["card"])
    assert show["card"]["watch"] is None
    assert show["card"]["change_log"][0]["at"] == ""
    assert show["cost_per_day"] == "?"
    assert show["card"]["declared"]["key_pointer"] == "~/.ssh/kevin-tailscale-tokyo.pem"

    # /info: the plugin's own version beside james' verbatim answer
    info = payloads["api-info"]
    assert info["plugin"] == "ops"
    assert info["james"] == sample_replies()["version"]["json"]
    assert info["james"]["version"] == "v1.2.0"

    # /doctor and /sync carry their register keys, nulls included
    doctor = payloads["api-doctor"]
    assert doctor["store_ok"] is True and doctor["unmanaged"] is None
    assert payloads["api-sync"]["proposals"][0]["card"] == "gms-storage1-fit"

    # the two non-200 states
    assert payloads["api-empty-cards"]["cards"] == []
    assert payloads["api-empty-cards"]["findings"] is None
    assert payloads["api-error-store"]["status"] == 503
    assert payloads["api-error-store"]["body"]["code"] == "store_unavailable"
