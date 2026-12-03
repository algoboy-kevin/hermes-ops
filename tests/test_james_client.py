"""OPS-38: the james seam -- allowlisted argv, typed failures, no leaked text.

A fake ``james`` executable on PATH stands in for the real Go binary: every test
crosses the real subprocess boundary (argv, cwd, timeout, exit code, stderr)
without james installed in CI and without any store access. The fake logs its
argv and cwd to a JSON-lines file so the allowlist is measured, not asserted.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import james_client as jc

#: the parent conftests bomb subprocess for every test; this module's subject is
#: the subprocess seam itself, so keep the real callables from import time.
_REAL_RUN = subprocess.run
_REAL_POPEN = subprocess.Popen

FAKE_JAMES = r'''"""A tiny james stand-in driven by JAMES_* environment variables."""
import json, os, sys, time

args = sys.argv[1:]
log = os.environ.get("JAMES_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": args, "cwd": os.getcwd()}) + "\n")

delay = os.environ.get("JAMES_SLEEP")
if delay:
    time.sleep(float(delay))
sys.stdout.write(os.environ.get("JAMES_STDOUT", ""))
sys.stderr.write(os.environ.get("JAMES_STDERR", ""))
sys.exit(int(os.environ.get("JAMES_EXIT", "0")))
'''


@pytest.fixture(autouse=True)
def _real_subprocess_for_this_module(monkeypatch):
    """Restore the real process callables for this module only.

    ``tests/conftest.py`` bombs ``subprocess.run``/``Popen`` so no test can reach
    a cloud CLI. This module's subject *is* one subprocess boundary, so it puts
    the real callables back and keeps PATH to its own fake-james directory: no
    real ``james`` (or anything else) can be reached from these tests.
    """
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    monkeypatch.setattr(subprocess, "Popen", _REAL_POPEN)
    yield


def envelope(verb: str = "list", **fields):
    body = {"schema": 1, "command": verb, "ok": True}
    body.update(fields)
    return body


class FakeJames:
    """Writes a fake ``james`` onto PATH and records every argv it receives."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        self.executable = self.bindir / "james"
        self.executable.write_text(f"#!{sys.executable}\n" + FAKE_JAMES, encoding="utf-8")
        self.executable.chmod(0o755)
        self.log = tmp_path / "calls.jsonl"
        # PATH holds only the fake: the real james (and every other CLI) is
        # unreachable, so a test cannot accidentally bill or write anything.
        monkeypatch.setenv("PATH", str(self.bindir))
        monkeypatch.setenv("JAMES_LOG", str(self.log))
        for key in ("JAMES_STDOUT", "JAMES_STDERR", "JAMES_EXIT", "JAMES_SLEEP"):
            monkeypatch.delenv(key, raising=False)

    def answer(self, payload, *, exit_code: int = 0, stderr: str = "",
               raw: "str | None" = None) -> None:
        os.environ["JAMES_STDOUT"] = (json.dumps(payload) if raw is None else raw)
        os.environ["JAMES_STDERR"] = stderr
        os.environ["JAMES_EXIT"] = str(exit_code)

    def sleep(self, seconds: float) -> None:
        os.environ["JAMES_SLEEP"] = str(seconds)

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeJames:
    return FakeJames(tmp_path, monkeypatch)


# --------------------------------------------------------------- allowlist
def test_allowlist_is_exactly_the_seven_read_only_verbs():
    assert jc.ALLOWED_VERBS == {
        "list", "show", "status", "check", "sync", "doctor", "version",
    }
    assert jc.SUPPORTED_SCHEMA == 1
    assert jc.DEFAULT_TIMEOUT == 20.0


def test_every_helper_runs_an_allowlisted_verb_with_json_last(fake):
    fake.answer(envelope("version", version="v1.2.0"))
    calls = [
        ("list", jc.list_cards),
        ("show", lambda: jc.show("gms-storage1-fit")),
        ("status", jc.status),
        ("check", jc.check),
        ("doctor", jc.doctor),
        ("version", jc.version),
        ("sync", lambda: jc.sync(adapter="aws")),
    ]
    for verb, call in calls:
        payload = call()
        assert payload["ok"] is True
        assert payload["schema"] == 1

    logged = fake.calls()
    assert [entry["argv"][0] for entry in logged] == [verb for verb, _ in calls]
    for entry in logged:
        argv = entry["argv"]
        assert argv[0] in jc.ALLOWED_VERBS
        assert argv[-1] == "--json"
        assert argv.count("--json") == 1
        assert entry["cwd"] == str(Path.home())


def test_show_puts_the_card_id_directly_before_json(fake):
    fake.answer(envelope("show"))
    jc.show("gms-storage1-fit")
    assert fake.calls()[0]["argv"] == ["show", "gms-storage1-fit", "--json"]


def test_sync_builds_only_read_only_proposal_flags(fake):
    fake.answer(envelope("sync"))
    jc.sync(adapter="aws", region="us-west-2", account="123456789012", max_age=3)
    assert fake.calls()[0]["argv"] == [
        "sync", "--adapter", "aws", "--region", "us-west-2",
        "--account", "123456789012", "--max-age", "3", "--json",
    ]


def test_envelope_is_returned_verbatim(fake):
    payload = envelope("status", total=1, counts=[{"state": "stopped", "count": 1}],
                       next={"code": "start", "reason": "stopped"})
    fake.answer(payload)
    assert jc.status() == payload


# ---------------------------------------------------------------- refusals
@pytest.mark.parametrize("verb", sorted(jc.DENIED_VERBS))
def test_write_and_billed_verbs_are_refused_before_any_process(fake, verb):
    with pytest.raises(jc.ArgvRejected) as caught:
        jc.run(verb)
    assert caught.value.code == "argv_rejected"
    assert caught.value.argument == verb
    assert fake.calls() == []


@pytest.mark.parametrize("flag", ["--apply", "--yes", "--plan", "--apply=true", "--yes=1"])
def test_write_flags_are_refused_before_any_process(fake, flag):
    with pytest.raises(jc.ArgvRejected) as caught:
        jc.run("sync", "--adapter", "aws", flag)
    assert caught.value.code == "argv_rejected"
    assert fake.calls() == []


def test_unknown_verb_is_refused(fake):
    with pytest.raises(jc.ArgvRejected):
        jc.run("next")                      # not registered for this viewer
    assert fake.calls() == []


def test_caller_supplied_json_is_refused(fake):
    with pytest.raises(jc.ArgvRejected):
        jc.run("list", "--json")
    assert fake.calls() == []


@pytest.mark.parametrize("card_id", ["../etc/passwd", "Card", "a--b", "--apply", "", "a b"])
def test_show_refuses_a_non_card_id(fake, card_id):
    with pytest.raises(jc.ArgvRejected):
        jc.show(card_id)
    assert fake.calls() == []


@pytest.mark.parametrize("kwargs", [
    {"adapter": "aws --apply"}, {"adapter": "aws", "region": "$(rm -rf /)"},
    {"adapter": "aws", "account": "-x"}, {"adapter": "aws", "max_age": -1},
    {"adapter": "aws", "max_age": "3"},
])
def test_sync_refuses_unsafe_or_malformed_filters(fake, kwargs):
    with pytest.raises(jc.ArgvRejected):
        jc.sync(**kwargs)
    assert fake.calls() == []


# ------------------------------------------------------------------ errors
def test_missing_binary_is_typed(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(jc.JamesMissing) as caught:
        jc.list_cards()
    assert caught.value.code == "james_missing"
    assert "james" in caught.value.message


def test_nonzero_with_error_envelope_preserves_james_message(fake):
    fake.answer({"schema": 1, "command": "show", "ok": False,
                 "error": {"code": "unresolved_ref", "message": "no card named nope",
                           "fix": "james list"}}, exit_code=1)
    with pytest.raises(jc.RefNotFound) as caught:
        jc.show("nope")
    error = caught.value
    assert error.code == "unresolved_ref"
    assert error.message == "no card named nope"
    assert error.fix == "james list"
    assert error.exit_code == 1
    assert error.payload["command"] == "show"


def test_ok_false_on_exit_zero_is_still_an_error(fake):
    fake.answer({"schema": 1, "command": "check", "ok": False,
                 "error": {"code": "check_failed", "message": "one finding",
                           "fix": "james check"}})
    with pytest.raises(jc.JamesError) as caught:
        jc.check()
    assert caught.value.code == "check_failed"
    assert caught.value.message == "one finding"


def test_nonzero_without_json_exit_two_is_store_unavailable(fake):
    fake.answer(None, raw="", exit_code=2,
                stderr="james: list cannot run: open /Users/kevin/.james/machines:"
                       " no such file or directory\n")
    with pytest.raises(jc.StoreUnavailable) as caught:
        jc.list_cards()
    error = caught.value
    assert error.code == "store_unavailable"
    assert error.verb == "list"
    assert error.exit_code == 2
    assert error.fix == "james init --yes"
    assert "/Users/kevin" not in str(error)
    assert ".james" not in str(error)
    assert "cannot run" not in str(error)


def test_exit_two_with_non_json_stdout_is_also_store_unavailable(fake):
    fake.answer(None, raw="not json at all\n", exit_code=2, stderr="nope")
    with pytest.raises(jc.StoreUnavailable):
        jc.status()


@pytest.mark.parametrize("exit_code", [1, 3])
def test_nonzero_without_json_other_exit_is_generic(fake, exit_code):
    fake.answer(None, raw="", exit_code=exit_code, stderr="boom: /secret/path\n")
    with pytest.raises(jc.JamesError) as caught:
        jc.doctor()
    assert caught.value.code == "james_error"
    assert str(exit_code) in caught.value.message
    assert "boom" not in caught.value.message
    assert "/secret/path" not in str(caught.value)


def test_empty_stdout_on_success_is_bad_json(fake):
    fake.answer(None, raw="   \n", exit_code=0)
    with pytest.raises(jc.BadJson) as caught:
        jc.list_cards()
    assert caught.value.code == "bad_json"


@pytest.mark.parametrize("raw", ["[1, 2, 3]", '"a string"', "42", "null", "not json"])
def test_non_object_stdout_on_success_is_bad_json(fake, raw):
    fake.answer(None, raw=raw, exit_code=0)
    with pytest.raises(jc.BadJson) as caught:
        jc.list_cards()
    assert caught.value.code == "bad_json"
    assert "not json" not in caught.value.message


def test_schema_two_is_refused(fake):
    fake.answer({"schema": 2, "command": "list", "ok": True, "cards": []})
    with pytest.raises(jc.SchemaTooNew) as caught:
        jc.list_cards()
    assert caught.value.code == "schema_too_new"
    assert caught.value.found == 2


@pytest.mark.parametrize("payload", [
    {"command": "list", "ok": True, "cards": []},          # missing
    {"schema": 0, "command": "list", "ok": True},          # too old
    {"schema": "1", "command": "list", "ok": True},        # string
    {"schema": True, "command": "list", "ok": True},       # bool is not an int
    {"schema": 1.0, "command": "list", "ok": True},        # float
])
def test_malformed_schema_is_bad_schema(fake, payload):
    fake.answer(payload)
    with pytest.raises(jc.BadSchema) as caught:
        jc.list_cards()
    assert caught.value.code == "bad_schema"


def test_timeout_is_typed_and_kills_the_child(fake):
    fake.answer(envelope("status"))
    fake.sleep(5)
    with pytest.raises(jc.JamesTimeout) as caught:
        jc.status(timeout=0.3)
    assert caught.value.code == "timeout"
    assert "timed out" in caught.value.message


# ------------------------------------------------------------------ secrets
SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
CREDENTIAL_STDERR = (
    f"AWS_SECRET_ACCESS_KEY={SECRET}\n"
    "AKIAIOSFODNN7EXAMPLE\n"
    "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEA\n"
    "-----END OPENSSH PRIVATE KEY-----\n"
    "/Users/kevin/.ssh/id_ed25519\n"
)


def test_credential_shaped_stderr_never_reaches_the_error(fake):
    fake.answer(None, raw="", exit_code=2, stderr=CREDENTIAL_STDERR)
    with pytest.raises(jc.StoreUnavailable) as caught:
        jc.list_cards()
    text = " ".join([str(caught.value), caught.value.message, caught.value.fix,
                     repr(caught.value)])
    for needle in (SECRET, "AKIA", "OPENSSH", "MIIEow", "id_ed25519"):
        assert needle not in text


def test_stderr_is_not_used_when_an_envelope_is_present(fake):
    fake.answer({"schema": 1, "command": "show", "ok": False,
                 "error": {"code": "unresolved_ref", "message": "no such card",
                           "fix": "james list"}},
                exit_code=1, stderr=CREDENTIAL_STDERR)
    with pytest.raises(jc.RefNotFound) as caught:
        jc.show("nope")
    text = " ".join([str(caught.value), caught.value.message, caught.value.fix,
                     repr(caught.value), json.dumps(caught.value.payload)])
    for needle in (SECRET, "AKIA", "OPENSSH", "id_ed25519"):
        assert needle not in text


# ------------------------------------------------------------- no store I/O
def test_client_source_has_no_store_access_or_third_party_import():
    source = Path(jc.__file__).read_text(encoding="utf-8")
    for banned in ("sqlite3", ".james", "connect(", "open("):
        assert banned not in source, banned

    allowed = {"__future__", "json", "re", "shutil", "subprocess", "pathlib", "typing"}
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= allowed, imported - allowed
