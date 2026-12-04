"""OPS-40: the seven GET routes serve james' envelopes, and nothing else.

A fake ``james`` executable stands on PATH and answers one canned ``--json``
envelope per verb (``JAMES_REPLIES``); the API is loaded from disk the way the
Hermes host loads it, so every assertion crosses the real process seam. No test
needs james installed, and none can reach a store: the fake only prints JSON.

The tests pin, in this order: the route inventory (seven GETs, no other method),
the envelope each route returns (header plus that verb's registered fields, byte
for byte from the fake), the id validation that happens before any argv, the
typed error statuses, and the absence of any file or store access in the API
source. ``sample_replies`` is shared with ``tests/test_ui_fixtures.py`` so the
page fixtures are generated from the same envelopes.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "dashboard" / "plugin_api.py"
MANIFEST_FILE = ROOT / "plugin.yaml"
PREFIX = "/api/plugins/ops"

#: the parent conftest bombs process creation for every test; this module's
#: subject is the subprocess seam behind the API, so keep the real callables.
_REAL_RUN = subprocess.run
_REAL_POPEN = subprocess.Popen

FAKE_JAMES = r'''"""A tiny james stand-in: one canned reply per verb, from JAMES_REPLIES."""
import json, os, sys

argv = sys.argv[1:]
log = os.environ.get("JAMES_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv, "cwd": os.getcwd()}) + "\n")

verb = argv[0] if argv else ""
key = verb + (":" + argv[1] if verb == "show" and len(argv) > 1 else "")
with open(os.environ["JAMES_REPLIES"], encoding="utf-8") as handle:
    replies = json.load(handle)
entry = replies.get(key)
if entry is None:
    sys.stderr.write("fake james: no reply for %r\n" % key)
    sys.exit(1)
sys.stderr.write(entry.get("stderr", ""))
sys.stdout.write(entry["raw"] if "raw" in entry else json.dumps(entry.get("json", {})))
sys.exit(int(entry.get("exit", 0)))
'''

#: every response is the verb's header plus the fields the JSON register names
REGISTER: dict[str, set[str]] = {
    "list": {"cards", "findings"},
    "show": {"card", "body", "section", "cost_per_day", "findings"},
    "status": {"total", "counts", "costs", "stale", "mismatches", "findings",
               "derived_findings", "next"},
    "check": {"findings"},
    "sync": {"adapter", "account", "regions", "max_age", "proposals", "skipped",
             "findings"},
    "doctor": {"store_ok", "card_count", "unmanaged_count", "schema_version",
               "unmanaged", "duplicate_ids", "findings", "health_findings"},
    "version": {"version"},
}

#: the one show reply each test route reads
SHOW_ID = "gms-storage1-fit"

LIST = {
    "schema": 1, "command": "list", "ok": True,
    "cards": [
        # james v1.4.0 row shape: the two R37 members ride on every row, "" when the
        # card never observed them.
        {"id": "gms-recorder", "name": "gms-recorder", "adapter": "digitalocean",
         "state": "running", "account": "default", "region": "sgp1",
         "path": "machines/gms-recorder.yaml", "cost_per_day": "1.20",
         "size": "s-1vcpu-1gb", "specs": "1 vCPU / 1024 MiB", "stale": False},
        {"id": "gms-storage1-fit", "name": "gms-storage1-fit", "adapter": "aws",
         "state": "stopped", "account": "default", "region": "ap-northeast-1",
         "path": "machines/gms-storage1-fit.yaml", "cost_per_day": "?",
         "size": "t4g.large", "specs": "2 vCPU / 7802 MiB", "stale": True},
    ],
    # james emits null, not []: the page must render "none", never a row.
    "findings": None,
}

_CHANGE = {"field": "state", "verb": "observe", "how": "james import-ops",
           "at": ""}

SHOW_STORAGE = {
    "schema": 1, "command": "show", "ok": True,
    "card": {
        "id": "gms-storage1-fit",
        "name": "gms-storage1-fit",
        "adapter": "aws",
        "declared": {
            "purpose": "STORAGE1 8GiB ARM fit test",
            "notes": "v0.1.2-dev fit run; rollback compose.aster.yaml.pre-gms24",
            "keep": True,
            "key_pointer": "~/.ssh/kevin-tailscale-tokyo.pem",
            "login_user": "ubuntu",
            "port": 22,
            "route": "",
            "hourly_rate": "",
            "monthly_rate": "",
            "rate_source": "catalog",
            "desired_build": "",
        },
        "observed": {
            "state": "stopped",
            "address": "",
            "size": "t4g.large",
            "specs": "2 vCPU / 7802 MiB",
            "running_build": "",
            "provider_id": "i-080a2beab250eb953",
        },
        "watch": None,
        "scope": None,
        "incarnations": None,
        "change_log": [_CHANGE],
    },
    "body": "",
    "section": "",
    "cost_per_day": "?",
    "findings": [
        {"code": "watch_not_configured", "severity": "warning",
         "field": "derived.freshness",
         "message": "no watched process or path is declared",
         "fix": "declare a watch source and run the read verb again"},
    ],
}

SHOW_RECORDER = {
    "schema": 1, "command": "show", "ok": True,
    "card": {
        "id": "gms-recorder",
        "name": "gms-recorder",
        "adapter": "digitalocean",
        "declared": {
            "purpose": "record calls", "notes": "", "keep": False,
            "key_pointer": "", "login_user": "", "port": 0, "route": "",
            "hourly_rate": "0.05", "monthly_rate": "", "rate_source": "manual",
            "desired_build": "",
            "desired_builds": {"gms": "v0.2.0", "gmd": "v0.3.1"},
        },
        "observed": {
            "state": "running", "address": "10.0.0.4", "size": "s-1vcpu-1gb",
            "specs": "1 vCPU / 1024 MiB", "running_build": "82ddc55",
            "workloads": [{"name": "gms", "version": "v0.1.2-dev-aff9ff8"},
                          {"name": "gmd", "version": "v0.3.1"}],
            "provider_id": "398124477",
        },
        "watch": None,
        "scope": None,
        "incarnations": None,
        "change_log": [{"field": "state", "verb": "observe",
                        "how": "doctl compute droplet list", "at": ""}],
    },
    "body": "",
    "section": "",
    "cost_per_day": "1.20",
    "findings": [],
}

UNRESOLVED = {
    "schema": 1, "command": "show", "ok": False,
    "error": {"code": "unresolved_ref", "message": 'unresolved ref "ghost-box"',
              "fix": "run james list --json to see the card ids"},
}

STATUS = {
    "schema": 1, "command": "status", "ok": True,
    "total": 2,
    "counts": [{"state": "running", "count": 1}, {"state": "stopped", "count": 1}],
    "costs": [
        {"card": "machines/gms-recorder.yaml", "per_day": "1.20",
         "finding": {"code": "", "severity": "", "message": "", "fix": ""}},
        {"card": "machines/gms-storage1-fit.yaml", "per_day": "?",
         "finding": {"code": "", "severity": "", "message": "", "fix": ""}},
    ],
    "stale": ["machines/gms-storage1-fit.yaml"],
    "mismatches": None,
    "findings": [
        {"code": "stale", "severity": "warning",
         "card": "machines/gms-storage1-fit.yaml", "field": "change_log",
         "message": 'last observation "never" is older than 24h0m0s',
         "fix": "refresh the observation with a named --how command or API read"},
    ],
    "derived_findings": [
        {"code": "watch_not_configured", "severity": "warning",
         "field": "derived.freshness",
         "message": "no watched process or path is declared",
         "fix": "declare a watch source and run the read verb again"},
    ],
    "next": {
        "code": "stale",
        "reason": 'last observation "never" is older than 24h0m0s',
        "files": ["machines/gms-storage1-fit.yaml"],
        "steps": ["refresh the observation with james observe --how ...",
                  "run james status --json to confirm"],
    },
}

CHECK = {"schema": 1, "command": "check", "ok": True, "findings": []}

SYNC = {
    "schema": 1, "command": "sync", "ok": True,
    "adapter": "aws", "account": "", "regions": ["us-east-1"], "max_age": "0",
    "proposals": [
        {"card": "gms-storage1-fit", "field": "state", "from": "stopped",
         "to": "running", "how": "aws ec2 describe-instances"},
    ],
    "skipped": [],
    "findings": [],
}

DOCTOR = {
    "schema": 1, "command": "doctor", "ok": True,
    "store_ok": True, "card_count": 2, "unmanaged_count": 0, "schema_version": 1,
    "unmanaged": None, "duplicate_ids": None, "findings": [], "health_findings": [],
}

VERSION = {"schema": 1, "command": "version", "ok": True, "version": "v1.2.0"}

EMPTY_LIST = {"schema": 1, "command": "list", "ok": True, "cards": [], "findings": None}


def sample_replies() -> dict[str, dict]:
    """One canned answer per verb, in the fake's ``JAMES_REPLIES`` shape."""
    return {
        "version": {"json": VERSION},
        "list": {"json": LIST},
        "show:" + SHOW_ID: {"json": SHOW_STORAGE},
        "show:gms-recorder": {"json": SHOW_RECORDER},
        "show:ghost-box": {"exit": 1, "json": UNRESOLVED},
        "status": {"json": STATUS},
        "check": {"json": CHECK},
        "sync": {"json": SYNC},
        "doctor": {"json": DOCTOR},
    }


class FakeJames:
    """A fake ``james`` on PATH that records every argv it receives."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                 replies: dict[str, dict]) -> None:
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        self.executable = self.bindir / "james"
        self.executable.write_text(f"#!{sys.executable}\n" + FAKE_JAMES, encoding="utf-8")
        self.executable.chmod(0o755)
        self.log = tmp_path / "calls.jsonl"
        self.replies_file = tmp_path / "replies.json"
        self.reply(replies)
        # PATH holds only the fake: the real james is unreachable from these tests.
        monkeypatch.setenv("PATH", str(self.bindir))
        monkeypatch.setenv("JAMES_LOG", str(self.log))
        monkeypatch.setenv("JAMES_REPLIES", str(self.replies_file))

    def reply(self, replies: dict[str, dict]) -> None:
        self.replies_file.write_text(json.dumps(replies), encoding="utf-8")

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]


def install_fake_james(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                       replies: "dict[str, dict] | None" = None) -> FakeJames:
    return FakeJames(tmp_path, monkeypatch, sample_replies() if replies is None else replies)


def allow_real_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo the parent conftest's process bomb for one module."""
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    monkeypatch.setattr(subprocess, "Popen", _REAL_POPEN)


def _load_api():
    """Load dashboard/plugin_api.py by file path, as the Hermes host does."""
    name = "ops_plugin_api_under_test"
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _manifest_version() -> str:
    for line in MANIFEST_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    raise AssertionError("plugin.yaml carries no version line")


@pytest.fixture(autouse=True)
def _real_subprocess_for_this_module(monkeypatch):
    allow_real_subprocess(monkeypatch)
    yield


@pytest.fixture(autouse=True)
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeJames:
    """Every test in this module runs against the fake james, never the real one."""
    return install_fake_james(tmp_path, monkeypatch)


@pytest.fixture
def api_module():
    return _load_api()


@pytest.fixture
def client(api_module) -> TestClient:
    app = FastAPI()
    app.include_router(api_module.router, prefix=PREFIX)
    return TestClient(app)


# ------------------------------------------------------------- route inventory
def test_route_inventory_is_exactly_the_seven_get_routes(api_module):
    routes = {route.path: route.methods for route in api_module.router.routes}
    assert routes == {
        "/info": {"GET"},
        "/cards": {"GET"},
        "/card/{card_id}": {"GET"},
        "/status": {"GET"},
        "/check": {"GET"},
        "/sync": {"GET"},
        "/doctor": {"GET"},
    }


def test_the_named_field_lists_are_the_james_register(api_module):
    assert {verb: set(fields) for verb, fields in api_module.ENVELOPE_FIELDS.items()} == REGISTER


# ---------------------------------------------------------------- pass-through
ROUTES = [
    (PREFIX + "/cards", "list", "list"),
    (PREFIX + "/status", "status", "status"),
    (PREFIX + "/check", "check", "check"),
    (PREFIX + "/doctor", "doctor", "doctor"),
    (PREFIX + "/sync?adapter=aws", "sync", "sync"),
    (PREFIX + "/card/" + SHOW_ID, "show", "show:" + SHOW_ID),
]


@pytest.mark.parametrize("path,verb,key", ROUTES)
def test_each_route_returns_the_james_envelope_verbatim(client, path, verb, key):
    response = client.get(path)
    assert response.status_code == 200, (path, response.text)
    payload = sample_replies()[key]["json"]
    expected = {name: payload[name] for name in ("schema", "command", "ok")}
    for name in sorted(REGISTER[verb]):
        if name in payload:
            expected[name] = payload[name]
    assert response.json() == expected
    # every field on the wire is a named james field: nothing derived, nothing added
    assert set(response.json()) - {"schema", "command", "ok"} == REGISTER[verb] & set(payload)


def test_an_empty_store_answers_an_empty_list_not_an_error(client, fake):
    fake.reply({"list": {"json": EMPTY_LIST}})
    response = client.get(PREFIX + "/cards")
    assert response.status_code == 200
    assert response.json() == EMPTY_LIST


def test_null_arrays_are_passed_through_as_null(client):
    body = client.get(PREFIX + "/cards").json()
    assert body["findings"] is None
    assert "[]" not in json.dumps(body["findings"])


def test_an_unpriced_card_keeps_james_question_mark(client):
    cards = client.get(PREFIX + "/cards").json()["cards"]
    assert [card["cost_per_day"] for card in cards] == ["1.20", "?"]


# ----------------------------------------------------------------------- /info
def test_info_reports_the_plugin_version_and_james_own_envelope(client):
    body = client.get(PREFIX + "/info").json()
    assert body["plugin"] == "ops"
    assert body["version"] == _manifest_version()
    assert body["james"] == VERSION


def test_info_reads_the_plugin_version_at_request_time(client, api_module,
                                                       tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch):
    manifest = tmp_path / "plugin.yaml"
    manifest.write_text("name: ops\nversion: 9.9.9\n", encoding="utf-8")
    monkeypatch.setattr(api_module, "PLUGIN_YAML", manifest)
    assert client.get(PREFIX + "/info").json()["version"] == "9.9.9"
    manifest.write_text("name: ops\nversion: 9.9.10\n", encoding="utf-8")
    assert client.get(PREFIX + "/info").json()["version"] == "9.9.10"


def test_info_reports_zero_rather_than_a_guess_when_the_manifest_is_unreadable(
        client, api_module, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(api_module, "PLUGIN_YAML", tmp_path / "absent.yaml")
    assert client.get(PREFIX + "/info").json()["version"] == "0.0.0"


# --------------------------------------------------------------- /card/{id}
@pytest.mark.parametrize("card_id", ["Bad_ID", "UPPER", "a--b", "under_score",
                                     "has space", "dot.dot"])
def test_card_route_refuses_a_non_id_before_any_argv(client, fake, card_id):
    response = client.get(PREFIX + "/card/" + quote(card_id))
    assert response.status_code == 400, (card_id, response.text)
    assert response.json()["code"] == "invalid_card_id"
    assert fake.calls() == []


def test_unknown_card_is_a_404_with_james_own_message(client):
    response = client.get(PREFIX + "/card/ghost-box")
    assert response.status_code == 404
    assert response.json() == {
        "error": 'unresolved ref "ghost-box"',
        "code": "unresolved_ref",
        "fix": "run james list --json to see the card ids",
    }


def test_a_known_card_is_shown_verbatim(client):
    body = client.get(PREFIX + "/card/" + SHOW_ID).json()
    assert body["card"]["id"] == SHOW_ID
    assert body["card"]["observed"]["state"] == "stopped"
    assert body["cost_per_day"] == "?"


# -------------------------------------------------------------- no write verbs
@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
@pytest.mark.parametrize("path", [PREFIX + one for one in
                                  ("/info", "/cards", "/card/" + SHOW_ID, "/status",
                                   "/check", "/sync?adapter=aws", "/doctor")])
def test_every_write_method_is_405(client, method, path):
    response = getattr(client, method)(path)
    assert response.status_code == 405, (method, path, response.text)


# ------------------------------------------------------------------- failures
def test_a_store_james_cannot_read_is_a_503_with_fixed_text(client, fake):
    fake.reply({"status": {"exit": 2, "raw": ""}})
    response = client.get(PREFIX + "/status")
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "store_unavailable"
    assert body["fix"] == "james init --yes"
    assert "no such file" not in body["error"]
    assert str(Path.home()) not in json.dumps(body)


def test_a_missing_binary_is_a_503_naming_the_fix(client, tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PATH", str(tmp_path / "nothing-here"))
    response = client.get(PREFIX + "/cards")
    assert response.status_code == 503
    assert response.json()["code"] == "james_missing"
    assert "install" in response.json()["fix"]


def test_a_newer_schema_is_refused_with_500(client, fake):
    fake.reply({"list": {"json": {"schema": 2, "command": "list", "ok": True,
                                  "cards": [], "findings": None}}})
    response = client.get(PREFIX + "/cards")
    assert response.status_code == 500
    assert response.json()["code"] == "schema_too_new"


def test_non_json_output_is_a_502(client, fake):
    fake.reply({"check": {"exit": 0, "raw": "not json at all"}})
    response = client.get(PREFIX + "/check")
    assert response.status_code == 502
    assert response.json()["code"] == "bad_json"


def test_a_nonzero_exit_without_json_is_a_502(client, fake):
    fake.reply({"doctor": {"exit": 5, "raw": ""}})
    response = client.get(PREFIX + "/doctor")
    assert response.status_code == 502
    assert response.json()["code"] == "james_error"


def test_stderr_is_never_echoed_into_a_response(client, fake):
    secret = "AKIAIOSFODNN7EXAMPLE"
    fake.reply({"check": {"exit": 1, "raw": "", "stderr": f"token {secret}\n"}})
    response = client.get(PREFIX + "/check")
    assert response.status_code == 502
    assert secret not in response.text


# ---------------------------------------------------------------------- /sync
def test_sync_builds_only_read_only_proposal_flags(client, fake):
    response = client.get(PREFIX + "/sync?adapter=aws&region=us-east-1&account=prod&max_age=3600")
    assert response.status_code == 200, response.text
    assert fake.calls()[-1]["argv"] == [
        "sync", "--adapter", "aws", "--region", "us-east-1", "--account", "prod",
        "--max-age", "3600", "--json",
    ]


@pytest.mark.parametrize("query", [
    "",                                   # adapter is required
    "?adapter=gcp",                       # not a james adapter
    "?adapter=aws&max_age=-1",            # negative budget
    "?adapter=aws&region=../escape",      # not a plain token
    "?adapter=aws&account=with%20space",
])
def test_sync_refuses_a_bad_filter_before_any_argv(client, fake, query):
    response = client.get(PREFIX + "/sync" + query)
    assert response.status_code == 400, (query, response.text)
    assert response.json()["code"]
    assert fake.calls() == []


# ------------------------------------------------------------- no store access
def test_the_api_opens_no_store_and_reads_only_the_manifest():
    source = API_FILE.read_text(encoding="utf-8")
    for token in ("sqlite3", "sqlite", "open(", "db_path", "connect(", ".james",
                  "query_only", "Path.home()"):
        assert token not in source, token


def test_the_api_reports_every_verb_through_the_client(api_module):
    # The client is loaded by file path, never by a bare module name.
    assert Path(api_module.jc.__file__) == ROOT / "james_client.py"
