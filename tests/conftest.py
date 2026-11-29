"""Parent hardening (OPS-21 review): no test may start a process, through ANY copy of spawn.py.

The plugin also loads as a PACKAGE (tests/test_guidance.py, tests/test_agent_tools.py), which
imports its own copy of spawn.py that the root conftest's module-level bomb does not reach: once,
a draft test ran the real `aws` CLI against the owner's profiles through that copy. The one
function every copy ends in is the process module's `run` (and `Popen`): bomb both for every
test. A test that really needs them patches them itself afterwards (tests/test_spawn.py does).
This file lives under tests/ because a source-purity test counts the root modules that name
the process module.
"""

from __future__ import annotations

import pytest

import cli
import providers
import spawn


@pytest.fixture(autouse=True)
def _no_process_through_any_copy_of_spawn(monkeypatch):
    def bomb(*args, **kwargs):
        raise AssertionError("a test must not start a process")

    monkeypatch.setattr(spawn.subprocess, "run", bomb)
    monkeypatch.setattr(spawn.subprocess, "Popen", bomb)
    yield


@pytest.fixture(autouse=True)
def _offline_adopt_live_read(monkeypatch):
    """Every `adopt` now makes one provider read (OPS-29): keep it offline by default.

    Registering stubs in `providers._REGISTRY` before every test would contradict the
    tests that pin an empty registry (test_providers, test_guidance), so the offline
    answer is injected at adopt's own lookup instead: a kind the test registered itself
    is left alone, and an unstubbed kind answers with an Instance whose optional facts
    are all None (so nothing is recorded and no stderr note is printed).
    """
    real = cli._adopt_live

    def offline(card_type, account, region, provider_id):
        kind = providers.provider_kind_for(card_type)
        if providers.is_registered(kind):
            return real(card_type, account, region, provider_id)
        return providers.Instance(provider=kind, account=account, region=region,
                                  provider_id=provider_id), None

    monkeypatch.setattr(cli, "_adopt_live", offline)
    yield
