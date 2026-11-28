"""OPS-26: where the operator's own address comes from — stubs only, no curl.

`StubEgress` answers from a script; `RealEgress` runs exactly one curl through
`spawn.run_command`, which every test replaces (`conftest` already bombs it), so no
test dials a network or starts a process.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import egress
import spawn

EGRESS_SOURCE = Path(__file__).resolve().parent.parent / "egress.py"

#: The exact argv the real source builds; pinned here, not read off the module.
ARGV = ["curl", "--silent", "--show-error", "--max-time", "10",
        "https://checkip.amazonaws.com"]


def _completed(rc=0, stdout="", stderr=""):
    return spawn.Completed(rc=rc, stdout=stdout, stderr=stderr)


# --- the interface and the script -------------------------------------------------

def test_the_base_source_refuses_to_answer():
    with pytest.raises(NotImplementedError) as excinfo:
        egress.EgressSource().address()
    assert str(excinfo.value) == "EgressSource.address"


def test_the_stub_answers_its_scripted_address():
    assert egress.StubEgress("203.0.113.7").address() == "203.0.113.7"


def test_the_stub_raises_the_scripted_error():
    error = egress.EgressError("curl exited rc 6")
    with pytest.raises(egress.EgressError) as excinfo:
        egress.StubEgress(error=error).address()
    assert str(excinfo.value) == "curl exited rc 6"


# --- the registry ----------------------------------------------------------------

def test_the_registry_answers_with_a_cached_real_source_until_one_is_set():
    try:
        first = egress.get_source()
        assert isinstance(first, egress.RealEgress)
        assert egress.get_source() is first          # built once, then cached
        stub = egress.StubEgress("203.0.113.7")
        egress.set_source(stub)
        assert egress.get_source() is stub
        egress.reset_source()
        second = egress.get_source()
        assert isinstance(second, egress.RealEgress) and second is not first
    finally:
        egress.reset_source()


# --- the real source: one curl, through spawn -------------------------------------

def test_the_real_source_runs_the_exact_argv_once_and_answers_the_address(monkeypatch):
    calls = []

    def fake_run_command(argv, *, timeout):
        calls.append((list(argv), timeout))
        return _completed(stdout="203.0.113.7\n")

    monkeypatch.setattr(spawn, "run_command", fake_run_command)

    assert egress.RealEgress().address() == "203.0.113.7"
    assert calls == [(ARGV, 15)]


def test_the_real_source_rejects_a_non_zero_return_code(monkeypatch):
    monkeypatch.setattr(spawn, "run_command",
                        lambda argv, *, timeout: _completed(rc=6, stdout="", stderr=""))
    with pytest.raises(egress.EgressError) as excinfo:
        egress.RealEgress().address()
    assert "6" in str(excinfo.value)


def test_the_real_source_rejects_text_that_is_not_an_address(monkeypatch):
    monkeypatch.setattr(spawn, "run_command",
                        lambda argv, *, timeout: _completed(stdout="not an address\n"))
    with pytest.raises(egress.EgressError) as excinfo:
        egress.RealEgress().address()
    assert "not an IP address" in str(excinfo.value)


def test_the_real_source_rejects_an_ipv6_address(monkeypatch):
    monkeypatch.setattr(spawn, "run_command",
                        lambda argv, *, timeout: _completed(stdout="2001:db8::1\n"))
    with pytest.raises(egress.EgressError) as excinfo:
        egress.RealEgress().address()
    assert "not an IPv4 address" in str(excinfo.value)


def test_the_real_source_reports_a_command_it_could_not_run(monkeypatch):
    def missing(argv, *, timeout):
        raise spawn.SpawnError("missing")

    monkeypatch.setattr(spawn, "run_command", missing)
    with pytest.raises(egress.EgressError) as excinfo:
        egress.RealEgress().address()
    assert "missing" in str(excinfo.value)


# --- purity ----------------------------------------------------------------------

def test_the_egress_module_imports_no_process_socket_or_urllib():
    text = EGRESS_SOURCE.read_text(encoding="utf-8")
    for token in ("subprocess", "socket", "urllib", "os.environ"):
        assert token not in text, token
    assert "checkip.amazonaws.com" in text
