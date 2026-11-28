"""OPS-21 A89/A90: the four read-only agent tools over the ``hermes ops`` CLI.

The tools are thin: each validates its arguments, builds one of four read-only
verb argvs (``list``, ``show``, ``lint``, ``sync``) and returns the CLI's own
``--json`` bytes unchanged. Nothing here may reach a write verb, forward
``--apply`` or start a process: conftest arms the process bomb and an empty
provider registry, and every test gets a throwaway ``HERMES_HOME``.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import ruamel.yaml

import providers
import store

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_NAME = "ops_plugin_tools_under_test"
PLUGIN_YAML = ROOT / "plugin.yaml"

TOOL_NAMES = {"ops_list", "ops_show", "ops_lint", "ops_sync_proposal"}
READ_VERBS = {"list", "show", "lint", "sync"}
OTHER_VERBS = {
    "add", "set", "observe", "adopt", "check", "start", "stop", "run", "ssh",
    "tunnel", "create", "deploy", "fetch", "destroy", "log",
}
FIXED_NOW = "2026-11-28T12:00:00Z"
STUB_OUT = '{"ok": true, "exit": 0}\n'


# ------------------------------------------------------------------ test helpers
def _plugin():
    """Load the plugin the way Hermes does: ``__init__.py`` with relative imports."""
    if PLUGIN_NAME in sys.modules:
        return sys.modules[PLUGIN_NAME]
    spec = importlib.util.spec_from_file_location(
        PLUGIN_NAME, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[PLUGIN_NAME] = module
    spec.loader.exec_module(module)
    return module


def _tools():
    """The plugin's ``agent_tools`` module, imported as the package loads it."""
    _plugin()
    return importlib.import_module(PLUGIN_NAME + ".agent_tools")


def _package_module(name: str):
    """One of the plugin's own submodules, as a loaded plugin sees it."""
    _plugin()
    return importlib.import_module(PLUGIN_NAME + "." + name)


def _handlers() -> dict:
    return {name: handler for name, _schema, handler, _emoji in _tools().TOOLS}


class ToolCtx:
    """Records what ``register(ctx)`` asks of a Hermes PluginContext, tools included."""

    def __init__(self, *, tool: bool = True, skills: bool = True, sections: bool = True) -> None:
        self.cli: list = []
        self.tools: list = []
        self.skills: list = []
        self.sections: list = []
        if not tool:
            self.register_tool = None
        if not skills:
            self.register_skill = None
        if not sections:
            self.register_system_prompt_section = None

    def register_cli_command(self, **kwargs) -> None:
        self.cli.append(kwargs)

    def register_skill(self, name, path, description="", frontmatter=None) -> None:
        self.skills.append({"name": name, "path": Path(path), "description": description})

    def register_system_prompt_section(self, id, content, **kwargs) -> None:
        self.sections.append({"id": id, "content": content, **kwargs})

    def register_tool(self, **call) -> None:
        self.tools.append(call)


def _ctx(**kwargs) -> ToolCtx:
    return ToolCtx(**kwargs)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    return tmp_path / "hermes-home"


@pytest.fixture()
def recorded(monkeypatch: pytest.MonkeyPatch):
    """Replace the CLI entry point the handlers call with a recorder."""
    calls: list = []

    def fake_run(argv, **kwargs):
        calls.append((list(argv), dict(kwargs)))
        return 0, STUB_OUT, ""

    monkeypatch.setattr(_tools().cli, "run", fake_run)
    return calls


@pytest.fixture()
def frozen(monkeypatch: pytest.MonkeyPatch) -> str:
    """Freeze the clock the CLI reads when ``now`` is None (both sides of a compare)."""
    monkeypatch.setattr(_tools().cli.store, "now_utc", lambda: FIXED_NOW)
    return FIXED_NOW


def _read_only_argv(argv) -> list:
    """Every argv a tool builds is one of the four read-only verbs, nothing more."""
    assert isinstance(argv, list) and argv, argv
    assert argv[0] in READ_VERBS, argv
    assert "--apply" not in argv, argv
    assert "--json" in argv, argv
    assert not (set(argv) & OTHER_VERBS), argv
    return argv


# ------------------------------------------------------------------ A89: the tools
def test_a89_registers_exactly_the_four_read_only_tools(home: Path):
    _plugin()
    tools = _tools()
    assert tools.TOOLSET == "ops"
    assert {entry[0] for entry in tools.TOOLS} == TOOL_NAMES

    ctx = _ctx()
    _plugin().register(ctx)
    assert [c["name"] for c in ctx.cli] == ["ops"]
    assert {tool["name"] for tool in ctx.tools} == TOOL_NAMES
    assert {tool["toolset"] for tool in ctx.tools} == {"ops"}
    for call in ctx.tools:
        schema = call["schema"]
        assert schema["name"] == call["name"]
        assert schema["parameters"]["type"] == "object"
        assert isinstance(schema["parameters"]["required"], list)
        assert call["description"] == schema["description"]
        assert isinstance(call["emoji"], str) and call["emoji"]
        assert callable(call["handler"])


def test_a89_the_argv_of_every_tool_is_one_of_the_four_read_verb_shapes(home: Path, recorded):
    cases = (
        ("ops_list", {}, ["list", "--json"]),
        ("ops_list", {"state": "running"}, ["list", "--json", "--state", "running"]),
        ("ops_list", {"all": True}, ["list", "--json", "--all"]),
        ("ops_list", {"all": False}, ["list", "--json"]),
        ("ops_list", {"stale_hours": 1}, ["list", "--json", "--stale-hours", "1"]),
        ("ops_list", {"state": "destroyed", "all": True, "stale_hours": 8760},
         ["list", "--json", "--state", "destroyed", "--all", "--stale-hours", "8760"]),
        ("ops_show", {"name": "gms-recorder"}, ["show", "gms-recorder", "--json"]),
        ("ops_lint", {}, ["lint", "--json"]),
        ("ops_sync_proposal", {}, ["sync", "--json"]),
        ("ops_sync_proposal", {"account": "kevin"}, ["sync", "--json", "--account", "kevin"]),
        ("ops_sync_proposal", {"region": "eu-west-1"},
         ["sync", "--json", "--region", "eu-west-1"]),
        ("ops_sync_proposal", {"provider": "digitalocean"},
         ["sync", "--json", "--provider", "digitalocean"]),
        ("ops_sync_proposal", {"max_age": "5m"}, ["sync", "--json", "--max-age", "5m"]),
        ("ops_sync_proposal",
         {"account": "do", "region": "sgp1", "provider": "digitalocean", "max_age": "2h"},
         ["sync", "--json", "--account", "do", "--region", "sgp1",
          "--provider", "digitalocean", "--max-age", "2h"]),
    )
    handlers = _handlers()
    for name, args, expected in cases:
        result = handlers[name](dict(args))
        assert result == STUB_OUT, (name, args, result)
        assert recorded[-1][0] == expected, (name, args, recorded[-1])
        _read_only_argv(recorded[-1][0])
        assert recorded[-1][1]["tty"] is False
    assert {call[0][0] for call in recorded} <= READ_VERBS


def test_a89_the_extra_key_apply_is_ignored_and_never_forwarded(home: Path, recorded):
    handlers = _handlers()
    for name, args in (
        ("ops_list", {"apply": True}),
        ("ops_show", {"name": "gms-recorder", "apply": True}),
        ("ops_lint", {"apply": True}),
        ("ops_sync_proposal", {"apply": True, "apply_id": "P-1", "yes": True, "dry_run": True}),
    ):
        assert handlers[name](dict(args)) == STUB_OUT
        argv = _read_only_argv(recorded[-1][0])
        assert "--apply" not in argv
        assert not any(token in ("--apply-id", "--yes", "--dry-run") for token in argv), argv


HOSTILE = (
    ("ops_list", {"state": "x"}),
    ("ops_list", {"state": "--all"}),
    ("ops_list", {"all": "yes"}),
    ("ops_list", {"all": 1}),
    ("ops_list", {"stale_hours": True}),
    ("ops_list", {"stale_hours": "5"}),
    ("ops_list", {"stale_hours": 0}),
    ("ops_list", {"stale_hours": 8761}),
    ("ops_list", {"stale_hours": 5.5}),
    ("ops_show", {}),
    ("ops_show", {"name": None}),
    ("ops_show", {"name": "--apply"}),
    ("ops_show", {"name": "-h"}),
    ("ops_show", {"name": ""}),
    ("ops_show", {"name": "x" * 65}),
    ("ops_show", {"name": "bad name"}),
    ("ops_show", {"name": "x; rm -rf /"}),
    ("ops_show", {"name": 42}),
    ("ops_sync_proposal", {"account": "-h"}),
    ("ops_sync_proposal", {"account": ""}),
    ("ops_sync_proposal", {"account": 7}),
    ("ops_sync_proposal", {"region": "--apply"}),
    ("ops_sync_proposal", {"provider": "gcp"}),
    ("ops_sync_proposal", {"provider": "--apply"}),
    ("ops_sync_proposal", {"max_age": "5m; rm"}),
    ("ops_sync_proposal", {"max_age": "5"}),
    ("ops_sync_proposal", {"max_age": "50000m"}),
    ("ops_sync_proposal", {"max_age": "5d"}),
    ("ops_sync_proposal", {"max_age": True}),
)


def test_a89_a_refused_argument_never_reaches_the_cli(home: Path, recorded):
    handlers = _handlers()
    for name, args in HOSTILE:
        result = handlers[name](dict(args))
        payload = json.loads(result)
        assert payload["ok"] is False, (name, args, result)
        assert payload["rule"] == "tool", (name, args, result)
        assert payload["exit"] == 1, (name, args, result)
        assert payload["error"], (name, args, result)
        assert recorded == [], (name, args, recorded)
    # A hostile call does not poison the next good one.
    assert handlers["ops_list"]({}) == STUB_OUT
    assert recorded[-1][0] == ["list", "--json"]


def test_a89_a_handler_never_raises_on_a_wrong_args_type(home: Path, recorded):
    """A non-dict ``args`` is no arguments: still one JSON object, never an exception."""
    handlers = _handlers()
    for name in sorted(TOOL_NAMES):
        for args in (None, "string", 42, ["list"], 3.5):
            payload = json.loads(handlers[name](args))
            assert isinstance(payload, dict), (name, args, payload)
    for argv, _kwargs in recorded:
        _read_only_argv(argv)


def test_a89_a_cli_failure_is_the_cli_bytes_and_an_empty_one_is_a_usage_error(
        home: Path, monkeypatch):
    tools = _tools()
    handlers = _handlers()

    monkeypatch.setattr(tools.cli, "run", lambda argv, **kw: (1, '{"ok": false}\n', ""))
    assert handlers["ops_lint"]({}) == '{"ok": false}\n'      # the CLI's own refusal

    monkeypatch.setattr(tools.cli, "run", lambda argv, **kw: (2, "", "usage: hermes ops\n"))
    payload = json.loads(handlers["ops_list"]({}))
    assert payload == {"ok": False, "exit": 2, "error": "usage: hermes ops", "rule": "usage"}

    monkeypatch.setattr(tools.cli, "run", lambda argv, **kw: (2, "", "   "))
    payload = json.loads(handlers["ops_list"]({}))
    assert payload["error"] == "no output" and payload["rule"] == "usage"

    def boom(argv, **kwargs):
        raise RuntimeError("the store exploded")

    monkeypatch.setattr(tools.cli, "run", boom)
    payload = json.loads(handlers["ops_show"]({"name": "gms-recorder"}))
    assert payload == {"ok": False, "exit": 1,
                       "error": "RuntimeError: the store exploded", "rule": "tool"}


# ------------------------------------------------------------------ A90: parity
def _instance(provider, account, region, provider_id, name, **extra):
    return providers.Instance(provider=provider, account=account, region=region,
                              provider_id=provider_id, name=name, state="running", **extra)


@pytest.fixture()
def stubbed(home: Path, frozen: str, monkeypatch: pytest.MonkeyPatch):
    """Stub clouds in the registry the PACKAGE ``cli`` consults.

    Hermes loads the plugin as one package, so its ``providers``/``spawn`` modules
    are the package's own: conftest's top-level bomb and empty registry do not
    reach them. This fixture registers the stubs there, arms the same process bomb
    on the package's spawn, and resets both afterwards.
    """
    pkg_providers = _package_module("providers")
    pkg_spawn = _package_module("spawn")

    def bomb(*args, **kwargs):
        raise AssertionError("a tool must not start a process")

    monkeypatch.setattr(pkg_spawn, "run_command", bomb)
    monkeypatch.setattr(pkg_spawn, "run_interactive", bomb)
    pkg_providers.register("aws", providers.StubProvider(
        provider="aws", regions=["eu-west-1"],
        instances=[_instance("aws", "kevin", "eu-west-1", "i-1", "box-one",
                             address="1.1.1.1"),
                   _instance("aws", "kevin", "eu-west-1", "i-2", "stray-box",
                             size_slug="t3.nano")],
    ))
    pkg_providers.register("digitalocean", providers.StubProvider(
        provider="digitalocean", regions=["sgp1"], instances=[],
    ))
    try:
        yield pkg_providers
    finally:
        pkg_providers.reset()


@pytest.fixture()
def seeded(home: Path, frozen: str, stubbed):
    """A store a real sync left behind: cards, one proposal, one apply, stub clouds."""
    con = store.connect()
    try:
        store.add_card(con, "box-one",
                       {"type": "ec2", "account": "kevin", "region": "eu-west-1",
                        "purpose": "records", "running_rate": 0.5, "stopped_rate": 0.0,
                        "rate_source": "manual"},
                       now="2026-11-27T11:00:00Z")
        store.observe_card(con, "box-one", {"state": "running", "address": "1.1.1.1"},
                           how="seed", incarnation="i-1", now="2026-11-27T12:00:00Z")
        store.add_card(con, "box-two",
                       {"type": "droplet", "account": "do", "region": "sgp1",
                        "purpose": "unpriced on purpose"},
                       now="2026-11-27T11:00:00Z")
        store.observe_card(con, "box-two", {"state": "running", "address": "2.2.2.2"},
                           how="seed", incarnation="d-1", now="2026-11-27T12:00:00Z")
    finally:
        con.close()

    rc, out, err = _tools().cli.run(["sync", "--json"], db=None, now=None, tty=False, env={})
    assert (rc, err) == (0, ""), out
    proposal_id = json.loads(out)["proposal"]["id"]
    rc, out, err = _tools().cli.run(["sync", "--json", "--apply", proposal_id],
                                    db=None, now=None, tty=False, env={})
    assert rc == 0, (out, err)
    assert json.loads(out)["applied"] == proposal_id
    return proposal_id


def test_a90_each_tool_returns_the_cli_json_bytes(seeded, frozen: str):
    cli = _tools().cli
    handlers = _handlers()
    # Reads first, the one writing verb last: the tool's own proposal must not land
    # between the two halves of an earlier pair.
    cases = (
        ("ops_list", {}, ["list", "--json"]),
        ("ops_list", {"state": "running"}, ["list", "--json", "--state", "running"]),
        ("ops_list", {"all": True, "stale_hours": 48},
         ["list", "--json", "--all", "--stale-hours", "48"]),
        ("ops_show", {"name": "box-one"}, ["show", "box-one", "--json"]),
        ("ops_lint", {}, ["lint", "--json"]),
        ("ops_sync_proposal", {}, ["sync", "--json"]),
        ("ops_sync_proposal", {"account": "kevin", "region": "eu-west-1", "provider": "aws"},
         ["sync", "--json", "--account", "kevin", "--region", "eu-west-1",
          "--provider", "aws"]),
    )
    for name, args, argv in cases:
        tool_out = handlers[name](dict(args))
        rc, out, err = cli.run(argv, db=None, now=None, tty=False, env={})
        assert (rc, err) == (0, ""), (name, args)
        assert tool_out == out, (name, args)
        assert tool_out.endswith("\n")
        assert isinstance(json.loads(tool_out), dict)


def test_a90_no_store_answers_valid_json_and_creates_no_file(home: Path):
    assert not store.db_path().exists()
    cli = _tools().cli
    handlers = _handlers()

    listing = json.loads(handlers["ops_list"]({}))
    assert listing["cards"] == [] and listing["cards_total"] == 0
    assert listing == json.loads(cli.run(["list", "--json"], db=None, now=None,
                                         tty=False, env={})[1])

    lint = json.loads(handlers["ops_lint"]({}))
    assert lint == {"findings": []}
    assert lint == json.loads(cli.run(["lint", "--json"], db=None, now=None,
                                      tty=False, env={})[1])

    assert not store.db_path().exists()
    assert not store.db_path().parent.exists()


def test_a90_show_of_an_unknown_card_is_the_cli_refusal(home: Path):
    cli = _tools().cli
    tool_out = _handlers()["ops_show"]({"name": "not-a-card"})
    rc, out, err = cli.run(["show", "not-a-card", "--json"], db=None, now=None,
                           tty=False, env={})
    assert (rc, out, err) == (1, tool_out, "")
    payload = json.loads(tool_out)
    assert payload["ok"] is False
    assert payload["rule"] == "unknown_card"
    assert payload["exit"] == 1
    assert payload["error"] == "no card named 'not-a-card'; try: hermes ops list"


def test_a90_the_sync_tool_never_applies_and_writes_only_the_proposal(seeded, frozen: str):
    con = store.connect()
    try:
        applied_before = {
            row["id"]: row["applied_at"]
            for row in con.execute("SELECT id, applied_at FROM proposal").fetchall()
        }
        untracked_before = store.list_untracked(con)
        cards_before = store.list_cards(con, include_destroyed=True)
        log_before = store.get_log(con, limit=10000)
    finally:
        con.close()

    payload = json.loads(_handlers()["ops_sync_proposal"]({}))
    assert payload["ok"] is True
    assert "applied" not in payload and "written" not in payload
    assert payload["proposal"]["id"]

    con = store.connect()
    try:
        applied_after = {
            row["id"]: row["applied_at"]
            for row in con.execute("SELECT id, applied_at FROM proposal").fetchall()
        }
        # Nothing a sync proposes is ever written: no card, no untracked row, no log
        # row, and no proposal is newly marked applied.
        assert store.list_cards(con, include_destroyed=True) == cards_before
        assert store.list_untracked(con) == untracked_before
        assert store.get_log(con, limit=10000) == log_before
        # No proposal is newly marked applied, and no applied stamp moved.
        assert {name for name, at in applied_after.items() if at} == \
            {name for name, at in applied_before.items() if at}
        for proposal_id, applied_at in applied_before.items():
            assert applied_after[proposal_id] == applied_at, proposal_id
        assert set(applied_after) >= set(applied_before)
    finally:
        con.close()


# ------------------------------------------------------- registration edges
def test_extra_registration_survives_a_ctx_without_register_tool(home: Path):
    ctx = _ctx(tool=False)
    _plugin().register(ctx)                                      # must not raise
    assert [c["name"] for c in ctx.cli] == ["ops"]
    assert not hasattr(ctx, "tools") or ctx.tools == []


def test_extra_one_failing_register_tool_does_not_stop_the_others(home: Path):
    registered: list = []

    class Picky(ToolCtx):
        def register_tool(self, **call) -> None:
            if call["name"] == "ops_lint":
                raise RuntimeError("host refused this name")
            registered.append(call["name"])

    ctx = Picky()
    _plugin().register(ctx)                                      # must not raise
    assert [c["name"] for c in ctx.cli] == ["ops"]
    assert registered == ["ops_list", "ops_show", "ops_sync_proposal"]


def test_extra_plugin_yaml_lists_the_four_tools(home: Path):
    manifest = ruamel.yaml.YAML(typ="safe").load(PLUGIN_YAML.read_text())
    assert manifest["provides_tools"] == ["ops_list", "ops_show", "ops_lint",
                                          "ops_sync_proposal"]
    assert manifest["provides_hooks"] == []
    # the version is not pinned here (a bump must not break this test): it only has to be
    # the same one the dashboard manifest declares (test_desktop_assets pins the three together)
    import json
    dashboard = json.loads((PLUGIN_YAML.parent / "dashboard" / "manifest.json").read_text())
    assert manifest["version"] == dashboard["version"]


@pytest.mark.parametrize("field,value", [
    ("name", "box-one\n"), ("account", "kevin\n"), ("region", "ap-southeast-1\n"),
])
def test_a_trailing_newline_is_refused_not_forwarded(field, value, monkeypatch):
    """Parent review: `$` matched before a trailing newline; fullmatch does not."""
    cli = _tools().cli
    calls = []
    monkeypatch.setattr(cli, "run", lambda *a, **k: calls.append(a) or (0, "{}", ""))
    tool = "ops_show" if field == "name" else "ops_sync_proposal"
    out = json.loads(_handlers()[tool]({field: value}))
    assert out["ok"] is False and out["rule"] == "tool" and calls == []


def test_a_max_age_with_a_trailing_newline_is_refused(monkeypatch):
    cli = _tools().cli
    calls = []
    monkeypatch.setattr(cli, "run", lambda *a, **k: calls.append(a) or (0, "{}", ""))
    out = json.loads(_handlers()["ops_sync_proposal"]({"max_age": "5m\n"}))
    assert out["rule"] == "tool" and calls == []
