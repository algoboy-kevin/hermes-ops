"""The Ops dashboard API must not depend on bare top-level module names.

In the Hermes server several plugins share one interpreter and another plugin may ship a
top-level ``store``, ``model``, ``cost``, ``views`` or ``cli``. A plain ``import store`` in
our ``plugin_api`` would then return THAT module (the product plugin hit exactly this with
feature-graph's ``store``). Regression: register look-alike modules in ``sys.modules``,
drop the plugin root from ``sys.path``, and the two GET routes must still serve correctly.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "dashboard" / "plugin_api.py"
IMPORT_NAMES = ("store", "model", "cost", "views", "cli")
PREFIX = "/api/plugins/ops"
RECORD = "doctl compute droplet list"
DESCRIBE = "aws ec2 describe-instances"


def _imposter(name: str) -> types.ModuleType:
    """A look-alike module from another plugin: same name, different file."""
    module = types.ModuleType(name)
    module.__file__ = "/elsewhere/hermes-product/%s.py" % name
    return module


def _seed() -> Path:
    """The four cards tests/test_views.py seeds, through the REAL store functions."""
    import store as real_store          # imported before the imposters go in

    con = real_store.connect()
    try:
        real_store.add_card(
            con, "gms-recorder",
            {"type": "droplet", "account": "do-prod", "region": "sgp1", "purpose": "record calls"},
            now="2026-11-26T08:00:00Z",
        )
        real_store.set_card(
            con, "gms-recorder",
            {"running_rate": "1.20", "stopped_rate": "1.20", "rate_source": "manual"},
            mounts={"gms": "9f3a1c2"}, now="2026-11-26T09:00:00Z",
        )
        real_store.observe_card(
            con, "gms-recorder", {"state": "running", "address": "10.0.0.4"},
            how=RECORD, mounts={"gms": "82ddc55"}, incarnation="d-1", now="2026-11-27T09:00:00Z",
        )
        real_store.add_card(
            con, "old-ec2",
            {"type": "ec2", "account": "prod", "region": "ap-southeast-1", "purpose": "old box"},
            now="2026-11-24T08:00:00Z",
        )
        real_store.set_card(
            con, "old-ec2",
            {"running_rate": "0.50", "stopped_rate": "0.08", "rate_source": "catalog"},
            now="2026-11-24T09:00:00Z",
        )
        real_store.observe_card(
            con, "old-ec2", {"state": "running"}, how=DESCRIBE,
            incarnation="i-1", now="2026-11-25T09:00:00Z",
        )
        real_store.observe_card(
            con, "old-ec2", {"state": "stopped"}, how=DESCRIBE, now="2026-11-25T12:00:00Z",
        )
        real_store.add_card(
            con, "draft-box",
            {"type": "ec2", "account": "prod", "region": "ap-southeast-1", "purpose": "not yet"},
            now="2026-11-26T10:00:00Z",
        )
        real_store.add_card(
            con, "gone-box",
            {"type": "droplet", "account": "do-prod", "region": "sgp1"},
            now="2026-11-24T10:00:00Z",
        )
        real_store.observe_card(
            con, "gone-box", {"state": "destroyed"}, how=RECORD, now="2026-11-24T11:00:00Z",
        )
    finally:
        con.close()
    return real_store.db_path()


def test_api_serves_with_foreign_top_level_modules(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    _seed()                                        # seed BEFORE the imposters exist

    for name in IMPORT_NAMES:
        monkeypatch.setitem(sys.modules, name, _imposter(name))
    # the plugin root must not rescue a bare import through sys.path either
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry != str(ROOT)])

    name = "hermes_dashboard_plugin_ops"           # the host's module name
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)

    app = FastAPI()
    app.include_router(module.router, prefix=PREFIX)
    client = TestClient(app)

    listed = client.get(PREFIX + "/cards")
    assert listed.status_code == 200, listed.text
    payload = listed.json()
    assert sorted(card["name"] for card in payload["cards"]) == [
        "draft-box", "gms-recorder", "gone-box", "old-ec2"
    ]
    assert payload["summary"]["fleet_dollars_per_day"] == 1.28

    detail = client.get(PREFIX + "/cards/gms-recorder")
    assert detail.status_code == 200, detail.text
    assert detail.json()["card"]["name"] == "gms-recorder"
    assert detail.json()["command"].startswith("hermes ops set gms-recorder ")

    assert client.get(PREFIX + "/cards/nope").status_code == 404


def test_foreign_modules_are_left_untouched(tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))

    for name in IMPORT_NAMES:
        monkeypatch.setitem(sys.modules, name, _imposter(name))
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry != str(ROOT)])

    name = "hermes_dashboard_plugin_ops_second_load"
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)

    for imported in IMPORT_NAMES:
        assert sys.modules[imported].__file__.startswith("/elsewhere/"), imported
