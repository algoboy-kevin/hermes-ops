"""The Ops page API must not depend on bare top-level module names.

In the Hermes server several plugins share one interpreter and another plugin may
ship a top-level ``store``, ``model``, ``views``, ``cli`` — or even ``james_client``.
A plain ``import store`` in our ``plugin_api`` would return THAT module (the product
plugin hit exactly this with feature-graph's ``store``), and a plain
``import james_client`` would answer from another plugin's client.

Regression: register look-alike modules in ``sys.modules``, drop the plugin root
from ``sys.path``, install a fake ``james`` on PATH, and all seven routes must still
serve from our own ``james_client.py``, loaded by file path under a private name.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from test_dashboard_james import (  # noqa: E402
    allow_real_subprocess, install_fake_james, sample_replies,
)

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "dashboard" / "plugin_api.py"
PREFIX = "/api/plugins/ops"

#: every bare name another plugin could have loaded first
IMPORT_NAMES = ("store", "model", "cost", "views", "cli", "syncer", "james_client",
                "plugin_api")


@pytest.fixture(autouse=True)
def _real_subprocess_for_this_module(monkeypatch):
    """The routes cross the real subprocess seam; only this module may un-bomb it."""
    allow_real_subprocess(monkeypatch)
    yield


def _imposter(name: str) -> types.ModuleType:
    """A look-alike module from another plugin: same name, different file."""
    module = types.ModuleType(name)
    module.__file__ = "/elsewhere/hermes-product/%s.py" % name
    return module


def _load(name: str, monkeypatch: pytest.MonkeyPatch):
    """Load dashboard/plugin_api.py under the host's module name."""
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def _client(module) -> TestClient:
    app = FastAPI()
    app.include_router(module.router, prefix=PREFIX)
    return TestClient(app)


def _hostile_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in IMPORT_NAMES:
        monkeypatch.setitem(sys.modules, name, _imposter(name))
    # the plugin root must not rescue a bare import through sys.path either
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry != str(ROOT)])


def test_api_serves_from_its_own_client_with_foreign_modules_present(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_james(tmp_path, monkeypatch)
    _hostile_environment(monkeypatch)

    module = _load("hermes_dashboard_plugin_ops", monkeypatch)

    # our client is the one on disk, not the imposter registered under its name
    assert Path(module.jc.__file__) == ROOT / "james_client.py"

    client = _client(module)
    listed = client.get(PREFIX + "/cards")
    assert listed.status_code == 200, listed.text
    assert listed.json() == sample_replies()["list"]["json"]

    detail = client.get(PREFIX + "/card/gms-recorder")
    assert detail.status_code == 200, detail.text
    assert detail.json()["card"]["id"] == "gms-recorder"

    assert client.get(PREFIX + "/card/ghost-box").status_code == 404
    for route in ("/status", "/check", "/doctor", "/info"):
        assert client.get(PREFIX + route).status_code == 200, route


def test_foreign_modules_are_left_untouched(tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_james(tmp_path, monkeypatch)
    _hostile_environment(monkeypatch)

    _load("hermes_dashboard_plugin_ops_second_load", monkeypatch)

    for imported in IMPORT_NAMES:
        assert sys.modules[imported].__file__.startswith("/elsewhere/"), imported
