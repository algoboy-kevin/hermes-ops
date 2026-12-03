"""spawn.py tests: one narrow wrapper around subprocess.run.

The conftest replaces `spawn.run_command` with a bomb for every test so no test
can start a process by accident. This file saves the real function at import time
and patches `spawn.subprocess.run` with a fake when it needs to exercise it.
"""

from __future__ import annotations

import subprocess

import pytest

import spawn

REAL_RUN_COMMAND = spawn.run_command
REAL_RUN_INTERACTIVE = spawn.run_interactive


def test_run_command_calls_subprocess_run_exactly(monkeypatch):
    seen = {}

    def fake(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(argv, 0, "the-output", "the-error")

    monkeypatch.setattr(spawn, "run_command", REAL_RUN_COMMAND)
    monkeypatch.setattr(spawn.subprocess, "run", fake)

    done = spawn.run_command(["aws", "--version"], timeout=60)
    assert done == spawn.Completed(rc=0, stdout="the-output", stderr="the-error")
    assert seen["argv"] == ["aws", "--version"]
    assert seen["kwargs"] == {
        "capture_output": True, "text": True, "timeout": 60,
        "stdin": subprocess.DEVNULL, "check": False, "env": spawn.child_env(),
    }
    assert "shell" not in seen["kwargs"]
    assert spawn.Completed(7) == spawn.Completed(7, "", "")


def test_run_command_maps_timeout_and_missing(monkeypatch):
    monkeypatch.setattr(spawn, "run_command", REAL_RUN_COMMAND)

    def timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(spawn.subprocess, "run", timeout)
    with pytest.raises(spawn.SpawnError) as excinfo:
        spawn.run_command(["aws"], timeout=60)
    assert excinfo.value.kind == "timeout"

    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(spawn.subprocess, "run", missing)
    with pytest.raises(spawn.SpawnError) as excinfo:
        spawn.run_command(["aws"], timeout=60)
    assert excinfo.value.kind == "missing"


def test_spawn_is_the_only_module_with_subprocess():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    modules = sorted(path.name for path in root.glob("*.py")
                     if "subprocess" in path.read_text(encoding="utf-8"))
    assert modules == ["james_client.py", "spawn.py"], modules


# --- OPS-9: the interactive hand-over ---------------------------------------------

def test_run_interactive_inherits_stdio_and_returns_the_returncode(monkeypatch):
    seen = {}

    def fake(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(argv, 7)

    monkeypatch.setattr(spawn, "run_interactive", REAL_RUN_INTERACTIVE)
    monkeypatch.setattr(spawn.subprocess, "run", fake)
    assert spawn.run_interactive(["ssh", "-t", "u@box"]) == 7
    assert seen["argv"] == ["ssh", "-t", "u@box"]
    assert seen["kwargs"] == {"check": False, "env": spawn.child_env()}   # stdio inherited, nothing captured


def test_run_interactive_maps_a_missing_binary(monkeypatch):
    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(spawn, "run_interactive", REAL_RUN_INTERACTIVE)
    monkeypatch.setattr(spawn.subprocess, "run", missing)
    with pytest.raises(spawn.SpawnError) as excinfo:
        spawn.run_interactive(["ssh", "box"])
    assert excinfo.value.kind == "missing"


def test_a_child_never_inherits_the_python_that_runs_hermes(monkeypatch):
    """Found in the first live sync: Hermes' PYTHONPATH made the Homebrew `aws` (another Python)
    import Hermes' prompt_toolkit and crash, so every region read UNKNOWN."""
    monkeypatch.setenv("PYTHONPATH", "/hermes/site-packages")
    monkeypatch.setenv("PYTHONHOME", "/hermes/home")
    monkeypatch.setenv("PYTHONSTARTUP", "/hermes/startup.py")
    monkeypatch.setenv("VIRTUAL_ENV", "/hermes/venv")
    monkeypatch.setenv("AWS_PROFILE", "kevin")
    monkeypatch.setenv("HOME", "/Users/someone")
    env = spawn.child_env()
    assert not [key for key in env if key.startswith("PYTHON")]
    assert "VIRTUAL_ENV" not in env
    assert env["AWS_PROFILE"] == "kevin" and env["HOME"] == "/Users/someone" and "PATH" in env


def test_both_runners_pass_the_scrubbed_environment(monkeypatch):
    seen = []

    def fake(argv, **kwargs):
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setenv("PYTHONPATH", "/hermes/site-packages")
    monkeypatch.setattr(spawn, "run_command", REAL_RUN_COMMAND)
    monkeypatch.setattr(spawn, "run_interactive", REAL_RUN_INTERACTIVE)
    monkeypatch.setattr(spawn.subprocess, "run", fake)
    spawn.run_command(["aws"], timeout=5)
    spawn.run_interactive(["ssh", "box"])
    assert len(seen) == 2 and all("PYTHONPATH" not in env for env in seen)
