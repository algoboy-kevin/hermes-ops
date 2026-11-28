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

import spawn


@pytest.fixture(autouse=True)
def _no_process_through_any_copy_of_spawn(monkeypatch):
    def bomb(*args, **kwargs):
        raise AssertionError("a test must not start a process")

    monkeypatch.setattr(spawn.subprocess, "run", bomb)
    monkeypatch.setattr(spawn.subprocess, "Popen", bomb)
    yield
