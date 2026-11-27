"""Acceptance-criteria gap tests for the page API (parent, after the OPS-13 review).

A49: notes set through the CLI come back unchanged from `show` and from the API.
A61: every route the API mounts answers GET only.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import cli  # noqa: E402
import store  # noqa: E402

API_FILE = Path(__file__).resolve().parent.parent / "dashboard" / "plugin_api.py"
NOTES = "Runbook:\n\n- restart with `make up`\n- disk alerts at 80% = and = signs"


def _api():
    name = "ops_plugin_api_criteria_gaps"
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_notes_come_back_unchanged_from_show_and_from_the_api(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    db = store.db_path()
    kw = dict(db=str(db), now="2026-11-27T12:00:00Z", tty=False, env={})
    assert cli.run(["add", "note-box", "--type", "ec2", "--account", "prod",
                    "--region", "ap-southeast-1"], **kw)[0] == 0
    rc, out, err = cli.run(["set", "note-box", "notes=" + NOTES], **kw)
    assert rc == 0, err

    rc, out, err = cli.run(["show", "note-box", "--json"], **kw)
    assert rc == 0, err
    assert json.loads(out)["card"]["notes"] == NOTES

    app = FastAPI()
    app.include_router(_api().router, prefix="/api/plugins/ops")
    response = TestClient(app).get("/api/plugins/ops/cards/note-box")
    assert response.status_code == 200, response.text
    assert response.json()["card"]["notes"] == NOTES


def test_every_mounted_route_is_a_get(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    api = _api()
    methods = set()
    paths = set()
    for route in api.router.routes:
        paths.add(route.path)
        methods |= set(route.methods or ())
    assert paths == {"/cards", "/cards/{name}"}
    assert methods <= {"GET", "HEAD"}, methods
