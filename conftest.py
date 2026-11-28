"""Make the plugin's top-level modules importable from tests.

The plugin's modules are loaded by Hermes via relative imports; plain pytest needs
the repo root on sys.path. This keeps `cli.py` testable with no Hermes install.
"""

from __future__ import annotations
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


import pytest  # noqa: E402

import egress  # noqa: E402
import providers  # noqa: E402
import spawn  # noqa: E402
import sshrun  # noqa: E402


@pytest.fixture(autouse=True)
def _no_process_and_no_registered_provider(monkeypatch):
    """No test may start a process, and no test may leak a registered provider.

    Real providers look `spawn.run_command` up at call time, so replacing it here
    makes an accidental cloud call fail loudly before any argv is built. A test
    that deliberately exercises the runner saves the original at import time.
    """
    def bomb(*args, **kwargs):
        raise AssertionError("a test must not start a process")

    monkeypatch.setattr(spawn, "run_command", bomb)
    # The same for the interactive hand-over: no test hands over a real terminal.
    monkeypatch.setattr(spawn, "run_interactive", bomb)
    yield
    providers.reset()
    # A runner registered by one test must never answer for the next one.
    sshrun.reset_runner()
    # Nor may an egress address scripted by one test leak into the next one.
    egress.reset_source()


@pytest.fixture(autouse=True)
def _never_touch_the_real_hermes_home(tmp_path_factory, monkeypatch):
    """Safety net: every test gets a throwaway HERMES_HOME, so a fixture that forgets
    the explicit `home` fixture can never write into the real ~/.hermes store.
    Tests that set their own HERMES_HOME (the `home` fixture) simply override this."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path_factory.mktemp("hermes-home-guard")))
