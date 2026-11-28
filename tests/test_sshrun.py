"""sshrun.py tests: the pure argv builder, the stub runner and the error type.

No test here connects anywhere: the argv is a list, the stub answers from a dict,
and the module must not import subprocess, socket or read os.environ.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

import pytest

import sshrun

SSHRUN_SOURCE = Path(__file__).resolve().parent.parent / "sshrun.py"


def test_ssh_argv_defaults():
    target = sshrun.SshTarget(host="box")
    assert sshrun.ssh_argv(target) == [
        "ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", "-p", "22", "box",
    ]
    assert sshrun.CONNECT_TIMEOUT_S == 10
    assert sshrun.CALL_TIMEOUT_S == 60
    assert target.port == 22 and target.user is None and target.key_pointer is None


def test_ssh_argv_with_user_key_port_command_and_tty():
    target = sshrun.SshTarget(host="box", port=2222, user="u", key_pointer="/k/id")
    assert sshrun.ssh_argv(target, "nproc", tty=True) == [
        "ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", "-t", "-p", "2222",
        "-i", "/k/id", "u@box", "nproc",
    ]

    home = sshrun.ssh_argv(sshrun.SshTarget(host="box", key_pointer="~/k"))
    assert "-i" in home
    assert os.path.expanduser("~/k") in home

    here = sshrun.ssh_argv(sshrun.SshTarget(host="box", key_pointer="./k"))
    assert "-i" in here and os.path.expanduser("./k") in here

    named = sshrun.ssh_argv(sshrun.SshTarget(host="box", key_pointer="gms-key"))
    assert "-i" not in named
    assert named[-1] == "box"

    plain = sshrun.ssh_argv(sshrun.SshTarget(host="box"), "echo hi")
    assert plain[-1] == "echo hi"
    assert "-t" not in plain


def test_ssh_print_round_trips_through_shlex():
    target = sshrun.SshTarget(host="box", user="u")
    printed = sshrun.ssh_print(target, "echo 'a b'")
    assert shlex.split(printed) == sshrun.ssh_argv(target, "echo 'a b'")
    assert printed.startswith("ssh -o ConnectTimeout=10 -o BatchMode=yes ")


def test_stub_ssh_scripted_and_unscripted():
    target = sshrun.SshTarget(host="box")
    stub = sshrun.StubSsh(script={"nproc": sshrun.SshResult(0, "4\n", "")})
    assert stub.run(target, "nproc") == sshrun.SshResult(0, "4\n", "")

    missing = stub.run(target, "free -m")
    assert missing.rc == 127
    assert missing.stdout == ""
    assert missing.stderr == "stub: no script for free -m"
    assert stub.calls == [(target, "nproc"), (target, "free -m")]


def test_stub_ssh_error_is_raised_and_call_recorded():
    target = sshrun.SshTarget(host="box")
    error = sshrun.SshError("timeout", "no route to host")
    stub = sshrun.StubSsh(error=error)
    with pytest.raises(sshrun.SshError) as excinfo:
        stub.run(target, "nproc")
    assert excinfo.value is error
    assert stub.calls == [(target, "nproc")]


def test_ssh_error_str():
    error = sshrun.SshError("auth", "permission denied")
    assert error.kind == "auth"
    assert error.message == "permission denied"
    assert str(error) == "auth: permission denied"
    for kind in ("timeout", "refused", "auth", "other"):
        assert str(sshrun.SshError(kind, "x")) == "%s: x" % kind

    with pytest.raises(NotImplementedError) as excinfo:
        sshrun.SshRunner().run(sshrun.SshTarget(host="box"), "nproc")
    assert str(excinfo.value) == "SshRunner.run"


def test_sshrun_module_has_no_process_or_network_access():
    text = SSHRUN_SOURCE.read_text(encoding="utf-8")
    for token in ("subprocess", "socket", "os.environ"):
        assert token not in text, token


# --- the runner registry (OPS-8) -------------------------------------------------

def test_set_runner_is_what_get_runner_answers():
    stub = sshrun.StubSsh(script={"nproc": sshrun.SshResult(0, "4\n", "")})
    sshrun.set_runner(stub)
    assert sshrun.get_runner() is stub
    assert sshrun.get_runner() is stub


def test_reset_runner_forgets_the_registered_one():
    sshrun.set_runner(sshrun.StubSsh())
    sshrun.reset_runner()
    runner = sshrun.get_runner()
    import sshreal

    assert isinstance(runner, sshreal.RealSsh)
    assert sshrun.get_runner() is runner          # built once, then cached


def test_get_runner_defaults_to_the_real_runner():
    import sshreal

    sshrun.reset_runner()
    assert isinstance(sshrun.get_runner(), sshreal.RealSsh)


def test_conftest_forgets_a_registered_runner_between_tests():
    """The autouse fixture resets the slot, so the earlier test's runner is gone."""
    assert sshrun._runner is None                 # the previous test cached a RealSsh
    sshrun.set_runner(sshrun.StubSsh(script={"nproc": sshrun.SshResult(0, "9\n", "")}))
    assert sshrun.get_runner().run(sshrun.SshTarget(host="box"), "nproc").stdout == "9\n"


# --- OPS-9: trust on first use, forward-only sessions, the hand-over ---------------

def test_accept_new_sits_right_after_the_batchmode_option():
    target = sshrun.SshTarget(host="box")
    argv = sshrun.ssh_argv(target, accept_new=True)
    assert argv == [
        "ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new", "-p", "22", "box",
    ]
    assert "StrictHostKeyChecking=accept-new" not in sshrun.ssh_argv(target)


def test_forwards_add_dash_n_and_one_dash_l_per_spec_before_the_target():
    target = sshrun.SshTarget(host="box", port=2222, user="u")
    argv = sshrun.ssh_argv(target, None, forwards=("8080:localhost:80",),
                           accept_new=True)
    assert argv == [
        "ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new", "-N", "-L", "8080:localhost:80",
        "-p", "2222", "u@box",
    ]
    two = sshrun.ssh_argv(target, None, forwards=("8080:localhost:80", "5432:db:5432"))
    assert two.count("-L") == 2 and two.count("-N") == 1
    assert two.index("-N") < two.index("-L") < two.index("u@box")
    assert sshrun.ssh_argv(target, None) == sshrun.ssh_argv(target, None, forwards=())


def test_ssh_print_carries_the_same_two_keywords():
    target = sshrun.SshTarget(host="box", port=2222)
    printed = sshrun.ssh_print(target, None, tty=True, accept_new=True)
    assert shlex.split(printed) == sshrun.ssh_argv(target, None, tty=True, accept_new=True)
    assert "-N" not in printed
    tunnel = sshrun.ssh_print(target, None, tty=False, forwards=("8080:db:80",),
                              accept_new=True)
    assert shlex.split(tunnel) == sshrun.ssh_argv(
        target, None, tty=False, forwards=("8080:db:80",), accept_new=True)


def test_stub_ssh_interactive_records_the_argv_and_returns_its_rc():
    stub = sshrun.StubSsh()
    assert stub.interactive_rc == 0
    argv = ["ssh", "-o", "BatchMode=yes", "u@box"]
    assert stub.interactive(argv) == 0
    assert stub.calls == [("interactive", argv)]

    stub.interactive_rc = 42
    assert stub.interactive(argv) == 42
    assert stub.calls[-1] == ("interactive", argv)


def test_the_base_runner_refuses_interactive():
    with pytest.raises(NotImplementedError) as excinfo:
        sshrun.SshRunner().interactive(["ssh", "box"])
    assert str(excinfo.value) == "SshRunner.interactive"
