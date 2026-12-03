"""Test environment for the ops plugin: import path, no processes, no real home.

The plugin's modules are loaded by Hermes by file path; plain pytest needs the
repo root on ``sys.path`` so ``import james_client`` works in the tests.

Two autouse guards apply to every test:

* ``subprocess.run``/``Popen`` are replaced with a loud failure. The only process
  seam left in the plugin is ``james_client``, and the tests that exercise it
  install a fake ``james`` on PATH and put the real callables back themselves
  (``tests/test_dashboard_james.py::allow_real_subprocess``). Nothing else may
  start a process.
* ``HERMES_HOME`` points at a throwaway directory, so a test that forgets its own
  home can never write into the real ``~/.hermes``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def _no_process_by_default(monkeypatch):
    """No test may start a process unless it explicitly restores the real seam."""

    def bomb(*args, **kwargs):
        raise AssertionError("a test must not start a process")

    monkeypatch.setattr(subprocess, "run", bomb)
    monkeypatch.setattr(subprocess, "Popen", bomb)
    yield


@pytest.fixture(autouse=True)
def _never_touch_the_real_hermes_home(tmp_path_factory, monkeypatch):
    """Safety net: every test gets a throwaway HERMES_HOME."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path_factory.mktemp("hermes-home-guard")))
