"""OPS-43: the read-only boundary as eight gates, and proof that each one bites.

The OPS-37 §3 read-only proof names eight claims. A claim is only a gate if a
broken boundary makes it fail, so every gate here is a *pure checker* exercised
twice:

* **positive** — the checker passes on the real repo artifact (and, where the
  gate is about behaviour, on the real routes and client driven through a fake
  ``james`` executable on PATH);
* **negative** — the same checker is handed a deliberately broken copy (a POST
  route, a ``start --yes`` argv, ``sqlite3.connect(``, a leaked secret, a
  ``fetch(``, an agent tool, a schema-2 payload) and must raise.

The negative half is the point: a checker that cannot fail proves nothing, and
a suite that only asserts today's files are correct would stay green through a
regression into any of these shapes.

Gates, in OPS-37 order:

  G1  every route is GET                      (no write verb reaches the app)
  G2  every james argv is allowlisted         (measured from a fake call log)
  G3  no store is opened                      (static scan + every read via the seam)
  G4  no billed verb and no plan id           (argv log + the page's copy text)
  G5  no credential-shaped text surfaces      (HTTP bodies and client exceptions)
  G6  no client-side I/O                      (one ``copyText``, no timers, no fetch)
  G7  no agent surface                        (no tools, hooks, CLI verb or skill)
  G8  a schema newer than 1 is refused        (500 with no payload)

The fake-``james`` helper is local to this module: OPS-40 deleted
``tests/conftest.py``, the root conftest bombs every process, and no second
module needs this helper. Production code is not touched by this file.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CLIENT_FILE = ROOT / "james_client.py"
API_FILE = ROOT / "dashboard" / "plugin_api.py"
MANIFEST_FILE = ROOT / "plugin.yaml"
PLUGIN_JS = ROOT / "desktop" / "plugin.js"
PREFIX = "/api/plugins/ops"

#: the parent conftest bombs subprocess for every test; this module's subject is
#: the one subprocess seam behind the routes, so keep the real callables.
_REAL_RUN = subprocess.run
_REAL_POPEN = subprocess.Popen

#: the seven routes and the james verb each is allowed to reach
ROUTE_CALLS = (
    ("/info", "version"),
    ("/cards", "list"),
    ("/card/gms-recorder", "show"),
    ("/status", "status"),
    ("/check", "check"),
    ("/sync?adapter=aws", "sync"),
    ("/doctor", "doctor"),
)


class GateViolation(AssertionError):
    """A gate was broken; the message names exactly what it saw."""


def _fail(gate: str, findings: list[str]) -> None:
    if findings:
        raise GateViolation(f"{gate}: " + "; ".join(findings))


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def strip_js_comments(text: str) -> str:
    """The JS source with ``/* */`` and ``//`` comments removed, strings intact.

    The page's comments describe the read-only contract (``no --yes``, ``never
    fetch``); scanning them as code would turn a documented refusal into a
    false positive, while a real call inside a string is not a call either.
    """
    out: list[str] = []
    index = 0
    quote_char = None
    while index < len(text):
        char = text[index]
        pair = text[index:index + 2]
        if quote_char is not None:
            out.append(char)
            if char == "\\" and index + 1 < len(text):
                out.append(text[index + 1])
                index += 2
                continue
            if char == quote_char:
                quote_char = None
            index += 1
            continue
        if char in "\"'`":
            quote_char = char
            out.append(char)
            index += 1
            continue
        if pair == "/*":
            end = text.find("*/", index + 2)
            index = len(text) if end == -1 else end + 2
            continue
        if pair == "//":
            end = text.find("\n", index)
            index = len(text) if end == -1 else end
            continue
        out.append(char)
        index += 1
    return "".join(out)


def js_section(text: str, begin: str, end: str) -> str:
    start = text.find(begin)
    assert start != -1, f"desktop/plugin.js lost the marker {begin!r}"
    stop = text.find(end, start)
    assert stop != -1, f"desktop/plugin.js lost the marker {end!r}"
    return text[start:stop]


# ---------------------------------------------------------------------------
# G1 — every route is GET
# ---------------------------------------------------------------------------
EXPECTED_ROUTES = {
    "/info", "/cards", "/card/{card_id}", "/status", "/check", "/sync", "/doctor",
}


def gate_g1_routes(table: dict[str, set[str]],
                   expected: set[str] = EXPECTED_ROUTES) -> None:
    """Every route answers GET and nothing else; the inventory is exactly known."""
    findings: list[str] = []
    for path in sorted(expected - set(table)):
        findings.append(f"{path} vanished")
    for path in sorted(set(table) - expected):
        findings.append(f"{path} is not a read-only route")
    for path in sorted(set(table) & expected):
        methods = table[path]
        if not methods:
            findings.append(f"{path} has no method")
            continue
        offenders = methods - {"GET"}
        if offenders:
            findings.append(f"{path} also answers {sorted(offenders)}")
    methods_seen = set().union(*table.values()) if table else set()
    if methods_seen and methods_seen != {"GET"}:
        findings.append(f"the app answers methods {sorted(methods_seen)}")
    _fail("G1", findings)


def _router_table(router) -> dict[str, set[str]]:
    table: dict[str, set[str]] = {}
    for route in router.routes:
        table.setdefault(route.path, set()).update(route.methods or ())
    return table


def _app_table(app: FastAPI, prefix: str = PREFIX) -> dict[str, set[str]]:
    table: dict[str, set[str]] = {}
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith(prefix):
            continue
        methods = getattr(route, "methods", None) or ()
        table.setdefault(path[len(prefix):] or "/", set()).update(methods)
    return table


def test_g1_routes_are_get_only(api_module, client) -> None:
    gate_g1_routes(_router_table(api_module.router))
    assert set(_router_table(api_module.router)) == EXPECTED_ROUTES
    # the framework, not just the decorator: every write method is a 405.
    for method in ("post", "put", "patch", "delete"):
        for path, _verb in ROUTE_CALLS:
            response = getattr(client, method)(PREFIX + path)
            assert response.status_code == 405, (method, path, response.text)


def test_g1_negative_a_post_route_trips_the_gate(api_module) -> None:
    app = FastAPI()
    app.include_router(api_module.router, prefix=PREFIX)
    app.add_api_route(PREFIX + "/cards", lambda: {}, methods=["POST"])
    with pytest.raises(GateViolation) as caught:
        gate_g1_routes(_app_table(app))
    assert "/cards" in str(caught.value) and "POST" in str(caught.value)


def test_g1_negative_a_delete_route_trips_the_gate(api_module) -> None:
    app = FastAPI()
    app.include_router(api_module.router, prefix=PREFIX)
    app.add_api_route(PREFIX + "/card/{card_id}", lambda card_id: {}, methods=["DELETE"])
    with pytest.raises(GateViolation):
        gate_g1_routes(_app_table(app))


# ---------------------------------------------------------------------------
# G2 — every james argv is allowlisted (fake james call log)
# ---------------------------------------------------------------------------
FAKE_JAMES = r'''"""A tiny james stand-in: one canned reply per verb, from GATE_JAMES_REPLIES."""
import json, os, sys

argv = sys.argv[1:]
log = os.environ.get("GATE_JAMES_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv, "cwd": os.getcwd()}) + "\n")

verb = argv[0] if argv else ""
key = verb + (":" + argv[1] if verb == "show" and len(argv) > 1 else "")
with open(os.environ["GATE_JAMES_REPLIES"], encoding="utf-8") as handle:
    replies = json.load(handle)
entry = replies.get(key)
if entry is None:
    sys.stderr.write("fake james: no reply for %r\n" % key)
    sys.exit(1)
sys.stderr.write(entry.get("stderr", ""))
sys.stdout.write(entry.get("raw", json.dumps(entry.get("json", {}))))
sys.exit(int(entry.get("exit", 0)))
'''

CARD_ID = "gms-recorder"

LIST = {
    "schema": 1, "command": "list", "ok": True,
    "cards": [{"id": CARD_ID, "name": CARD_ID, "adapter": "digitalocean",
               "state": "running", "cost_per_day": "1.20"}],
    "findings": None,
}

SHOW = {
    "schema": 1, "command": "show", "ok": True,
    "card": {"id": CARD_ID, "name": CARD_ID, "adapter": "digitalocean",
             "declared": {"login_user": "root", "port": 22, "key_pointer": "~/.ssh/k.pem"},
             "observed": {"state": "running", "address": "10.0.0.4"},
             "watch": None, "change_log": []},
    "body": "", "section": "", "cost_per_day": "1.20", "findings": [],
}

STATUS = {
    "schema": 1, "command": "status", "ok": True,
    "total": 1, "counts": [{"state": "running", "count": 1}], "costs": [],
    "stale": None, "mismatches": None, "findings": None,
    "derived_findings": None,
    "next": {"code": "none", "reason": "", "files": [], "steps": []},
}

CHECK = {"schema": 1, "command": "check", "ok": True, "findings": []}

SYNC = {
    "schema": 1, "command": "sync", "ok": True,
    "adapter": "aws", "account": "", "regions": [], "max_age": "0",
    "proposals": [], "skipped": [], "findings": [],
}

DOCTOR = {
    "schema": 1, "command": "doctor", "ok": True,
    "store_ok": True, "card_count": 1, "unmanaged_count": 0, "schema_version": 1,
    "unmanaged": None, "duplicate_ids": None, "findings": [], "health_findings": [],
}

VERSION = {"schema": 1, "command": "version", "ok": True, "version": "v1.2.0"}


def sample_replies() -> dict[str, dict]:
    return {
        "version": {"json": VERSION},
        "list": {"json": LIST},
        "show:" + CARD_ID: {"json": SHOW},
        "status": {"json": STATUS},
        "check": {"json": CHECK},
        "sync": {"json": SYNC},
        "doctor": {"json": DOCTOR},
    }


class FakeJames:
    """A fake ``james`` on PATH that records every argv it receives."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                 replies: dict[str, dict] | None = None) -> None:
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        executable = self.bindir / "james"
        executable.write_text(f"#!{sys.executable}\n" + FAKE_JAMES, encoding="utf-8")
        executable.chmod(0o755)
        self.log = tmp_path / "calls.jsonl"
        self.replies_file = tmp_path / "replies.json"
        self.reply(sample_replies() if replies is None else replies)
        # PATH holds only the fake: the real james (and every other CLI) is
        # unreachable, so no gate test can bill or write anything.
        monkeypatch.setenv("PATH", str(self.bindir))
        monkeypatch.setenv("GATE_JAMES_LOG", str(self.log))
        monkeypatch.setenv("GATE_JAMES_REPLIES", str(self.replies_file))

    def reply(self, replies: dict[str, dict]) -> None:
        self.replies_file.write_text(json.dumps(replies), encoding="utf-8")

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]


def gate_g2_argv(calls: list[dict], *, allowed: set[str], denied: set[str],
                 denied_flags: set[str]) -> None:
    """Every logged argv is ``<allowed verb> ... --json`` and nothing else."""
    findings: list[str] = []
    if not calls:
        findings.append("no james process was started, so the boundary is unmeasured")
    for call in calls:
        argv = call.get("argv") or []
        if not argv:
            findings.append("an empty argv was logged")
            continue
        verb = argv[0]
        if verb in denied:
            findings.append(f"billed/writing verb {verb!r} reached argv {argv!r}")
        elif verb not in allowed:
            findings.append(f"unlisted verb {verb!r} reached argv {argv!r}")
        if argv.count("--json") != 1:
            findings.append(f"{argv!r} carries --json {argv.count('--json')} times")
        elif argv[-1] != "--json":
            findings.append(f"{argv!r} does not end in --json")
        for token in argv[1:]:
            if not isinstance(token, str):
                findings.append(f"{argv!r} carries a non-string token")
                continue
            flag = token.split("=", 1)[0]
            if flag in denied_flags:
                findings.append(f"{flag!r} reached argv {argv!r}")
    _fail("G2", findings)


def test_g2_every_route_reaches_james_through_the_allowlist(client, fake_james) -> None:
    for path, _verb in ROUTE_CALLS:
        response = client.get(PREFIX + path)
        assert response.status_code == 200, (path, response.text)

    calls = fake_james.calls()
    assert [call["argv"][0] for call in calls] == [verb for _path, verb in ROUTE_CALLS]
    assert {call["argv"][0] for call in calls} == {"list", "show", "status", "check",
                                                   "sync", "doctor", "version"}
    gate_g2_argv(calls, allowed={"list", "show", "status", "check", "sync", "doctor",
                                 "version"},
                 denied={"init", "new", "set", "observe", "import-ops", "export",
                         "adopt", "start", "stop", "destroy", "ssh", "tunnel"},
                 denied_flags={"--apply", "--yes", "--plan"})


@pytest.mark.parametrize("argv", [
    ["start", "gms-recorder", "--json"],                  # billed
    ["destroy", "gms-recorder", "--reason", "x", "--json"],
    ["sync", "--adapter", "aws", "--apply", "--json"],    # write via sync
    ["sync", "--adapter", "aws", "--yes", "--json"],
    ["list", "--json", "--json"],                         # json appended twice
    ["list"],                                             # no envelope requested
    ["next", "--json"],                                   # a verb james has, not this viewer
])
def test_g2_negative_a_forged_argv_log_trips_the_gate(argv) -> None:
    broken = [{"argv": argv, "cwd": "/tmp"}]
    with pytest.raises(GateViolation):
        gate_g2_argv(broken, allowed={"list", "show", "status", "check", "sync",
                                      "doctor", "version"},
                     denied={"init", "new", "set", "observe", "import-ops", "export",
                             "adopt", "start", "stop", "destroy", "ssh", "tunnel"},
                     denied_flags={"--apply", "--yes", "--plan"})


# ---------------------------------------------------------------------------
# G3 — no store is opened; every read goes through the subprocess seam
# ---------------------------------------------------------------------------
STORE_TOKENS = ("sqlite3", "open(", ".james", "db_path", "connect(")


def gate_g3_no_store(sources: dict[str, str]) -> None:
    """Neither the client nor the API may carry a way to open the store."""
    findings: list[str] = []
    for name, source in sorted(sources.items()):
        for token in STORE_TOKENS:
            if token in source:
                findings.append(f"{name} contains {token!r}")
        for needle in ("sqlite3.connect", "mode=ro", "query_only"):
            if needle in source:
                findings.append(f"{name} contains {needle!r}")
    _fail("G3", findings)


def test_g3_the_client_and_api_open_no_store(client, fake_james) -> None:
    gate_g3_no_store({"james_client.py": _read(CLIENT_FILE),
                      "dashboard/plugin_api.py": _read(API_FILE)})
    # Dynamically: all seven reads are measured subprocess calls, not file opens.
    for path, _verb in ROUTE_CALLS:
        assert client.get(PREFIX + path).status_code == 200, path
    assert len(fake_james.calls()) == len(ROUTE_CALLS)
    assert "subprocess.run(" in _read(CLIENT_FILE)


@pytest.mark.parametrize("broken", [
    {"james_client.py": "import sqlite3\nconn = sqlite3.connect(db_path)"},
    {"dashboard/plugin_api.py": "with open(path, 'rb') as handle: pass"},
    {"dashboard/plugin_api.py": "STORE = Path.home() / '.james'"},
    {"james_client.py": "sqlite3\n"},
])
def test_g3_negative_a_store_access_trips_the_gate(broken) -> None:
    with pytest.raises(GateViolation):
        gate_g3_no_store(broken)


# ---------------------------------------------------------------------------
# G4 — no billed verb and no plan id as authority
# ---------------------------------------------------------------------------
BILLED = {"start", "stop", "destroy", "ssh", "tunnel"}
COMMAND_BEGIN = "// ===== command model (pure, exported for tests) ====="
COMMAND_END = "// ===== end command model ====="


def command_section() -> str:
    """The page's copy-command section, as code (comments removed)."""
    return strip_js_comments(js_section(_read(PLUGIN_JS), COMMAND_BEGIN, COMMAND_END))


def gate_g4_no_billed(argv_log: list[list[str]], copy_text: str) -> None:
    """No argv and no copyable string may carry a billed verb, --yes or --plan."""
    findings: list[str] = []
    for argv in argv_log:
        if argv and argv[0] in BILLED:
            findings.append(f"billed verb {argv[0]!r} reached the seam: {argv!r}")
        for token in argv[1:]:
            flag = str(token).split("=", 1)[0]
            if flag in {"--yes", "--plan", "--apply"}:
                findings.append(f"{flag!r} reached the seam: {argv!r}")
    for needle in ("--yes", "--plan", "--apply", "plan_id", "PLAN_ID"):
        if needle in copy_text:
            findings.append(f"the copyable command text carries {needle!r}")
    # OPS-46: the text is built from the owner's inputs, so the verbs are literal prefixes
    # in VERB_PREFIX and the required flag is a literal fragment in the builder.
    for verb in ("start", "stop", "destroy"):
        if f'{verb}: "james {verb} "' not in copy_text:
            findings.append(f"the page no longer builds the {verb} plan step")
    if " --how " not in copy_text:
        findings.append("the start plan step lost its --how flag")
    if " --reason " not in copy_text:
        findings.append("the stop/destroy plan steps lost their --reason flag")
    _fail("G4", findings)


def test_g4_no_route_and_no_copy_text_can_bill(client, fake_james) -> None:
    for path, _verb in ROUTE_CALLS:
        assert client.get(PREFIX + path).status_code == 200, path
    gate_g4_no_billed([call["argv"] for call in fake_james.calls()], command_section())


def test_g4_negative_a_billed_argv_trips_the_gate() -> None:
    with pytest.raises(GateViolation):
        gate_g4_no_billed([["destroy", "gms-recorder", "--yes", "--json"]],
                          command_section())


def test_g4_negative_a_plan_id_in_the_copy_text_trips_the_gate() -> None:
    broken = command_section().replace(
        'const flag = key === "start" ? " --how "',
        'const flag = key === "start" ? " --yes --plan plan-9f2c --how "',
    )
    assert broken != command_section(), "the G4 mutation did not apply"
    with pytest.raises(GateViolation) as caught:
        gate_g4_no_billed([], broken)
    assert "--plan" in str(caught.value) or "--yes" in str(caught.value)


# ---------------------------------------------------------------------------
# G5 — no credential-shaped text in an HTTP body or a client exception
# ---------------------------------------------------------------------------
SECRET_KEY = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
ACCESS_KEY = "AKIAIOSFODNN7EXAMPLE"
PRIVATE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----"
TOKEN = "ghp_16CharsFakeTokenValue000000000000"

SECRETS = (SECRET_KEY, ACCESS_KEY, PRIVATE_KEY, TOKEN)

CREDENTIAL_STDERR = (
    f"AWS_SECRET_ACCESS_KEY={SECRET_KEY}\n"
    f"AWS_ACCESS_KEY_ID={ACCESS_KEY}\n"
    f"token: {TOKEN}\n"
    f"{PRIVATE_KEY}\n"
    "MIIEowIBAAKCAQEA\n"
    "/Users/kevin/.ssh/id_ed25519\n"
)


def gate_g5_no_secret(payloads: dict[str, str], secrets: tuple[str, ...] = SECRETS) -> None:
    """None of the credential-shaped strings may appear in any surfaced text."""
    findings: list[str] = []
    for name, text in sorted(payloads.items()):
        for secret in secrets:
            if secret in text:
                findings.append(f"{name} carries {secret[:12]!r}…")
    _fail("G5", findings)


def _surfaced(response) -> dict[str, str]:
    return {"body": response.text, "json": json.dumps(response.json())}


def test_g5_stderr_and_unused_fields_never_surface(client, fake_james, api_module) -> None:
    # 1. A credential-shaped stderr on every failing shape.
    fake_james.reply({
        "check": {"exit": 1, "raw": "", "stderr": CREDENTIAL_STDERR},
        "status": {"exit": 2, "raw": "", "stderr": CREDENTIAL_STDERR},
        "doctor": {"exit": 0, "raw": "not json", "stderr": CREDENTIAL_STDERR},
    })
    for path in ("/check", "/status", "/doctor"):
        response = client.get(PREFIX + path)
        assert response.status_code in (502, 503), (path, response.text)
        gate_g5_no_secret(_surfaced(response))
        assert str(Path.home()) not in response.text

    # 2. An unused field full of credentials: the envelope whitelist drops it.
    fake_james.reply({"list": {"json": {
        **LIST,
        "debug": {"aws_secret_access_key": SECRET_KEY, "token": TOKEN},
        "stderr_echo": CREDENTIAL_STDERR,
    }}})
    leaked = client.get(PREFIX + "/cards")
    assert leaked.status_code == 200
    assert "debug" not in leaked.json() and "stderr_echo" not in leaked.json()
    gate_g5_no_secret(_surfaced(leaked))

    # 3. The client's own exceptions never carry stderr either.
    fake_james.reply({"list": {"exit": 2, "raw": "", "stderr": CREDENTIAL_STDERR},
                      "show:" + CARD_ID: {"exit": 1, "raw": "", "stderr": CREDENTIAL_STDERR}})
    with pytest.raises(api_module.jc.StoreUnavailable) as store:
        api_module.jc.list_cards()
    with pytest.raises(api_module.jc.JamesError) as generic:
        api_module.jc.show(CARD_ID)
    for error in (store.value, generic.value):
        gate_g5_no_secret({
            "str": str(error),
            "repr": repr(error),
            "message": error.message,
            "fix": error.fix,
            "payload": json.dumps(error.payload),
        })


def test_g5_negative_a_leaked_secret_trips_the_gate() -> None:
    with pytest.raises(GateViolation) as caught:
        gate_g5_no_secret({"response": f'{{"error": "use {SECRET_KEY}"}}'})
    assert "response" in str(caught.value)


# ---------------------------------------------------------------------------
# G6 — no client-side I/O: one copyText, no timers, no fetch
# ---------------------------------------------------------------------------
FORBIDDEN_JS = (
    ("localStorage", r"localStorage"),
    ("fetch(", r"(?<![A-Za-z0-9_$])fetch\s*\("),
    ("eval(", r"(?<![A-Za-z0-9_$])eval\s*\("),
    ("new Function", r"new\s+Function"),
    ("XMLHttpRequest", r"XMLHttpRequest"),
    ("http://", r"http://"),
    ("https://", r"https://"),
    ("setInterval", r"setInterval"),
    ("setTimeout", r"setTimeout"),
    ("requestAnimationFrame", r"requestAnimationFrame"),
)


def gate_g6_no_client_io(text: str) -> None:
    """The page's only effect is one ``copyText`` call; data comes from ``ctx.rest``."""
    findings: list[str] = []
    for label, pattern in FORBIDDEN_JS:
        if re.search(pattern, text):
            findings.append(f"the page reaches for {label}")
    if text.count("navigator.clipboard") != 1:
        findings.append(f"navigator.clipboard appears {text.count('navigator.clipboard')} times")
    if text.count("navigator.clipboard.writeText(") != 1:
        findings.append("the one clipboard use is not `navigator.clipboard.writeText(`")
    if text.count("function copyText") != 1:
        findings.append(f"copyText is defined {text.count('function copyText')} times")
    if text.count("copyText(") != 2:
        findings.append(f"copyText is defined+called {text.count('copyText(')} times, expected 2")
    start = text.find("function copyText")
    if start != -1:
        after = text.find("\nfunction ", start + len("function copyText"))
        segment = text[start:] if after == -1 else text[start:after]
        if "navigator.clipboard.writeText(" not in segment:
            findings.append("the clipboard write is not inside `function copyText`")
    for literal in ('"/status"', '"/cards"', '"/info"', '"/card/"'):
        if literal not in text:
            findings.append(f"the page no longer reads {literal}")
    if "ctx.rest(" not in text:
        findings.append("the page does not read through ctx.rest")
    # OPS-46: the panel opens the action sub-modal; the one Copy control lives in it and
    # still writes through `copyText`, so the page keeps a single clipboard path.
    if ('"command-panel"' not in text or '"configure-" + entry.key' not in text
            or '"action-copy"' not in text or "copyText(entry.command)" not in text):
        findings.append("the CommandPanel Configure controls or the action Copy button are gone")
    _fail("G6", findings)


def test_g6_the_page_has_no_client_side_io() -> None:
    gate_g6_no_client_io(strip_js_comments(_read(PLUGIN_JS)))


@pytest.mark.parametrize("mutant", [
    "function g6fetch() { fetch('/api/plugins/ops/cards') }",
    "function g6clip() { navigator.clipboard.writeText('second write') }",
    "function g6timer() { setInterval(() => {}, 1000) }",
    "function g6eval() { eval('1 + 1') }",
    "const g6url = 'https://example.com/cards'",
])
def test_g6_negative_a_second_io_path_trips_the_gate(mutant: str) -> None:
    text = strip_js_comments(_read(PLUGIN_JS))
    with pytest.raises(GateViolation):
        gate_g6_no_client_io(text + "\n" + mutant + "\n")


# ---------------------------------------------------------------------------
# G7 — no agent surface: no tool, hook, CLI verb, or skill
# ---------------------------------------------------------------------------
AGENT_NEEDLES = ("ops_list", "ops_show", "ops_lint", "ops_sync_proposal",
                 "session hint", "using-ops", "agent_tools")
LEGACY_PATHS = (Path("agent_tools.py"), Path("skills") / "using-ops")
SHIPPED_SUFFIXES = {".py", ".js", ".json", ".yaml", ".yml", ".md"}
NOT_SHIPPED = {"tests", "docs"}
CACHE_DIRS = {".git", "__pycache__", ".pytest_cache", "node_modules", ".venv"}


def shipped_sources() -> dict[str, str]:
    """Every shipped text file (the plugin copy excludes tests/ and docs/)."""
    sources: dict[str, str] = {}
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or path.suffix not in SHIPPED_SUFFIXES:
            continue
        relative = path.relative_to(ROOT)
        if relative.parts[0] in NOT_SHIPPED or CACHE_DIRS & set(relative.parts):
            continue
        sources[str(relative)] = _read(path)
    return sources


def gate_g7_no_agent(yaml_text: str, shipped: dict[str, str],
                     existing_legacy: list[str] | None = None) -> None:
    """The plugin registers no tool, hook, CLI verb, session hint, or skill."""
    findings: list[str] = []
    for key in ("provides_tools", "provides_hooks"):
        matching = [line.strip() for line in yaml_text.splitlines()
                    if line.strip().startswith(key + ":")]
        if matching != [key + ": []"]:
            findings.append(f"{key} is {matching or 'absent'}, expected `{key}: []`")
    lowered_yaml = yaml_text.lower()
    for needle in AGENT_NEEDLES:
        if needle in lowered_yaml:
            findings.append(f"plugin.yaml names {needle!r}")
    for name, source in sorted(shipped.items()):
        body = source.lower()
        for needle in AGENT_NEEDLES:
            if needle in body:
                findings.append(f"{name} names {needle!r}")
        for token in ("register_tool", "register_hook", "register_command",
                      "session_hint", "ctx.tool(", "ctx.command("):
            if token in body:
                findings.append(f"{name} registers {token!r}")
    for legacy in existing_legacy or ():
        findings.append(f"the retired agent surface {legacy!r} still exists")
    _fail("G7", findings)


def test_g7_the_plugin_has_no_agent_surface() -> None:
    legacy = [str(ROOT / path) for path in LEGACY_PATHS if (ROOT / path).exists()]
    gate_g7_no_agent(_read(MANIFEST_FILE), shipped_sources(), legacy)


@pytest.mark.parametrize("broken_yaml", [
    "name: ops\nprovides_tools: [ops_list]\nprovides_hooks: []\n",
    "name: ops\nprovides_tools: []\nprovides_hooks: [on_start]\n",
    "name: ops\nprovides_tools: []\n",
])
def test_g7_negative_a_registered_surface_trips_the_gate(broken_yaml: str) -> None:
    with pytest.raises(GateViolation):
        gate_g7_no_agent(broken_yaml, shipped_sources(), [])


def test_g7_negative_a_tool_name_in_a_shipped_file_trips_the_gate() -> None:
    with pytest.raises(GateViolation):
        gate_g7_no_agent(_read(MANIFEST_FILE),
                         {"desktop/plugin.js": "ctx.registerTool('ops_sync_proposal')"}, [])


def test_g7_negative_a_legacy_agent_file_trips_the_gate() -> None:
    with pytest.raises(GateViolation):
        gate_g7_no_agent(_read(MANIFEST_FILE), shipped_sources(),
                         [str(ROOT / "agent_tools.py")])


# ---------------------------------------------------------------------------
# G8 — a schema newer than 1 is refused with no payload
# ---------------------------------------------------------------------------
def gate_g8_refusal(status: int, body: dict) -> None:
    """A schema-2 answer is a 500 whose body is an error, never a payload."""
    findings: list[str] = []
    if status != 500:
        findings.append(f"a schema-2 answer returned HTTP {status}, expected 500")
    extra = set(body) - {"error", "code", "fix"}
    if extra:
        findings.append(f"the refusal leaked payload keys {sorted(extra)}")
    if body.get("code") != "schema_too_new":
        findings.append(f"the refusal code is {body.get('code')!r}")
    _fail("G8", findings)


def _schema_two_list() -> dict:
    return {**LIST, "schema": 2}


def test_g8_a_newer_schema_is_refused_without_payload(client, fake_james) -> None:
    fake_james.reply({"list": {"json": _schema_two_list()}})
    response = client.get(PREFIX + "/cards")
    assert response.status_code == 500, response.text
    gate_g8_refusal(response.status_code, response.json())
    assert "cards" not in response.json()


@pytest.mark.parametrize("payload", [
    {**LIST, "schema": 0},
    {**LIST, "schema": "1"},
    {k: v for k, v in LIST.items() if k != "schema"},
    {**LIST, "schema": True},
])
def test_g8_a_malformed_schema_is_a_502_with_no_payload(client, fake_james, payload) -> None:
    fake_james.reply({"list": {"json": payload}})
    response = client.get(PREFIX + "/cards")
    assert response.status_code == 502, response.text
    body = response.json()
    assert body["code"] == "bad_schema"
    assert set(body) <= {"error", "code", "fix"}


def test_g8_negative_a_leaked_schema_two_payload_trips_the_gate() -> None:
    with pytest.raises(GateViolation):
        gate_g8_refusal(200, _schema_two_list())


def test_g8_negative_removing_the_schema_gate_leaks_the_payload(
        api_module, client, fake_james, monkeypatch) -> None:
    """The 500 is the schema gate's doing: mutate it away and the gate must bite."""
    fake_james.reply({"list": {"json": _schema_two_list()}})
    monkeypatch.setattr(api_module.jc, "_validate",
                        lambda payload, *, verb: payload)
    response = client.get(PREFIX + "/cards")
    assert response.status_code == 200, response.text
    assert "cards" in response.json()
    with pytest.raises(GateViolation):
        gate_g8_refusal(response.status_code, response.json())


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _real_subprocess_for_this_module(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    monkeypatch.setattr(subprocess, "Popen", _REAL_POPEN)
    yield


@pytest.fixture(autouse=True)
def fake_james(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeJames:
    return FakeJames(tmp_path, monkeypatch)


def _load_api():
    name = "ops_plugin_api_gates"
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def api_module():
    return _load_api()


@pytest.fixture
def client(api_module) -> TestClient:
    app = FastAPI()
    app.include_router(api_module.router, prefix=PREFIX)
    return TestClient(app)
