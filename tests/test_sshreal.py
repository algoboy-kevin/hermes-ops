"""sshreal.py: one argv, one spawn call, and the two failures it can describe.

Nothing here dials anywhere: `spawn.run_command` is replaced by a recorder, and the
argv is compared as a list against `sshrun.ssh_argv` byte for byte.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import spawn
import sshreal
import sshrun

TARGET = sshrun.SshTarget(host="10.0.0.4", port=2222, user="ubuntu",
                          key_pointer="/keys/gms.pem")
COMMAND = ": hops-check-probe\necho '@@nproc'; nproc 2>&1\n"

SSHREAL_SOURCE = Path(__file__).resolve().parent.parent / "sshreal.py"


def _record(monkeypatch, *, completed=None, error=None):
    calls = []

    def fake(argv, *, timeout):
        calls.append((list(argv), timeout))
        if error is not None:
            raise error
        return completed

    monkeypatch.setattr(spawn, "run_command", fake)
    return calls


def test_argv_is_sshrun_ssh_argv_byte_for_byte(monkeypatch):
    calls = _record(monkeypatch, completed=spawn.Completed(0, "4\n", ""))
    result = sshreal.RealSsh().run(TARGET, COMMAND, timeout=17)

    assert len(calls) == 1
    argv, timeout = calls[0]
    assert argv == sshrun.ssh_argv(TARGET, COMMAND, accept_new=True)
    assert "BatchMode=yes" in argv
    assert "StrictHostKeyChecking=accept-new" in argv
    assert argv[0] == "ssh" and argv[-1] == COMMAND
    assert timeout == 17
    assert result == sshrun.SshResult(0, "4\n", "")


def test_default_timeout_is_the_shared_constant(monkeypatch):
    calls = _record(monkeypatch, completed=spawn.Completed(0, "", ""))
    sshreal.RealSsh().run(TARGET, COMMAND)
    assert calls[0][1] == sshrun.CALL_TIMEOUT_S == 60


def test_result_carries_rc_and_both_streams(monkeypatch):
    _record(monkeypatch, completed=spawn.Completed(3, "out", "err"))
    result = sshreal.RealSsh().run(TARGET, COMMAND)
    assert (result.rc, result.stdout, result.stderr) == (3, "out", "err")


def test_spawn_timeout_becomes_an_ssh_timeout(monkeypatch):
    _record(monkeypatch, error=spawn.SpawnError("timeout"))
    with pytest.raises(sshrun.SshError) as excinfo:
        sshreal.RealSsh().run(TARGET, COMMAND, timeout=5)
    assert excinfo.value.kind == "timeout"
    assert "5" in excinfo.value.message


def test_spawn_missing_ssh_says_so(monkeypatch):
    _record(monkeypatch, error=spawn.SpawnError("missing"))
    with pytest.raises(sshrun.SshError) as excinfo:
        sshreal.RealSsh().run(TARGET, COMMAND)
    assert excinfo.value.kind == "missing"
    assert excinfo.value.message == "ssh not found"


def test_an_unknown_spawn_failure_keeps_its_kind(monkeypatch):
    _record(monkeypatch, error=spawn.SpawnError("permission"))
    with pytest.raises(sshrun.SshError) as excinfo:
        sshreal.RealSsh().run(TARGET, COMMAND)
    assert excinfo.value.kind == "permission"


def test_spawn_is_looked_up_at_call_time_so_the_test_bomb_applies():
    """conftest replaces spawn.run_command; a call-time lookup must see the bomb."""
    with pytest.raises(AssertionError) as excinfo:
        sshreal.RealSsh().run(TARGET, COMMAND)
    assert "must not start a process" in str(excinfo.value)


def test_sshreal_module_never_imports_a_process_module_directly():
    text = SSHREAL_SOURCE.read_text(encoding="utf-8")
    assert "subprocess" not in text
    assert "import os" not in text


# --- OPS-9: the interactive hand-over ---------------------------------------------

def _record_interactive(monkeypatch, *, rc=0, error=None):
    calls = []

    def fake(argv):
        calls.append(list(argv))
        if error is not None:
            raise error
        return rc

    monkeypatch.setattr(spawn, "run_interactive", fake)
    return calls


def test_interactive_hands_the_terminal_to_spawn_and_returns_its_rc(monkeypatch):
    calls = _record_interactive(monkeypatch, rc=9)
    argv = sshrun.ssh_argv(TARGET, None, tty=True, accept_new=True)
    assert sshreal.RealSsh().interactive(argv) == 9
    assert calls == [argv]


def test_interactive_maps_a_spawn_failure_to_an_ssh_error(monkeypatch):
    _record_interactive(monkeypatch, error=spawn.SpawnError("missing"))
    with pytest.raises(sshrun.SshError) as excinfo:
        sshreal.RealSsh().interactive(["ssh", "box"])
    assert excinfo.value.kind == "missing"
    assert excinfo.value.message == "ssh not found"


def test_interactive_is_looked_up_at_call_time_so_the_test_bomb_applies():
    with pytest.raises(AssertionError) as excinfo:
        sshreal.RealSsh().interactive(["ssh", "box"])
    assert "must not start a process" in str(excinfo.value)
