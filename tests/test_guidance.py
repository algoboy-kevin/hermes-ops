"""Guidance surfaces (F9 / R19): the bundled skill and the one-line session hint.

Two read-only surfaces: the skill ``ops:using-ops`` and a system-prompt section that
appears only when the store file already holds a card that is not ``destroyed``.
Nothing here reaches the real store: every test gets its own ``HERMES_HOME``, and the
hint must never create, migrate or write the db it only reads.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

import store

ROOT = Path(__file__).resolve().parent.parent
SKILL_FILE = ROOT / "skills" / "using-ops" / "SKILL.md"
PLUGIN_NAME = "ops_plugin_guidance_under_test"
LIVE = "gms-recorder"
DEAD = "old-ec2"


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


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test gets its own HERMES_HOME: the real ~/.hermes is never touched."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    return tmp_path / "hermes-home"


@pytest.fixture()
def plugin(home: Path):
    return _plugin()


def _seed(live: bool = True, dead: bool = False) -> None:
    """Create cards through the store's own writes (never by hand-writing SQL)."""
    con = store.connect()
    try:
        if live:
            store.add_card(
                con, LIVE,
                {"type": "droplet", "account": "do", "region": "sgp1", "purpose": "record"},
            )
            store.observe_card(
                con, LIVE, {"state": "running", "address": "10.0.0.5"},
                how="doctl compute droplet get 12345",
            )
        if dead:
            store.add_card(
                con, DEAD,
                {"type": "ec2", "account": "prod", "region": "ap-southeast-1"},
            )
            store.observe_card(
                con, DEAD, {"state": "destroyed"},
                how="aws ec2 describe-instances --profile kevin",
            )
    finally:
        con.close()


def _digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _user_version(path: Path) -> int:
    con = sqlite3.connect(str(path))
    try:
        return con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()


# --------------------------------------------------------------- the skill file
def test_skill_file_exists_and_matches_the_source_text():
    assert SKILL_FILE.is_file(), SKILL_FILE
    text = SKILL_FILE.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    header = text.split("---\n")[1]
    assert re.search(r"^name:\s*using-ops\s*$", header, re.MULTILINE), header
    for needle in ("hermes ops set", "hermes ops observe", "--how", "Never store secrets"):
        assert needle in text, "skill lost %r" % needle
    assert len(text) < 6000


def test_skill_description_is_short_and_registered(plugin):
    description = plugin.SKILL_DESCRIPTION
    assert len(description) < 60
    assert description == "Use when you start, stop or find a cloud machine."

    ctx = FakeCtx()
    plugin.register(ctx)
    assert len(ctx.skills) == 1
    skill = ctx.skills[0]
    assert skill["name"] == "using-ops"
    assert skill["path"].is_file()
    assert skill["path"] == SKILL_FILE
    assert skill["description"] == description

    header = SKILL_FILE.read_text(encoding="utf-8").split("---\n")[1]
    found = re.search(r'^description:\s*"?(.+?)"?\s*$', header, re.MULTILINE)
    assert found, header
    assert found.group(1).strip() == description


# --------------------------------------------------------------- register(ctx)
class FakeCtx:
    """Records what ``register(ctx)`` asks of a Hermes PluginContext."""

    def __init__(self, *, skills: bool = True, sections: bool = True) -> None:
        self.cli: list = []
        self.skills: list = []
        self.sections: list = []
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


def test_register_survives_a_ctx_without_the_new_methods(plugin):
    plain = FakeCtx(skills=False, sections=False)
    plugin.register(plain)                                       # must not raise
    assert [c["name"] for c in plain.cli] == ["ops"]
    assert plain.skills == [] and plain.sections == []

    class RefusingSkill(FakeCtx):
        def register_skill(self, *args, **kwargs):
            raise RuntimeError("host refused the skill")

    refusing = RefusingSkill()
    plugin.register(refusing)                                    # must not raise either
    assert [c["name"] for c in refusing.cli] == ["ops"]
    assert [s["id"] for s in refusing.sections] == ["ops"]


def test_section_registered_with_budget(plugin):
    ctx = FakeCtx()
    plugin.register(ctx)
    assert len(ctx.sections) == 1
    section = ctx.sections[0]
    assert section["id"] == "ops"
    assert section["content"] is plugin._prompt_section
    assert section["max_chars"] == 600


# --------------------------------------------------------------- the session hint
def test_hint_is_empty_without_a_store_file_and_creates_nothing(plugin, home: Path):
    db = store.db_path()
    assert not db.exists()
    assert plugin._prompt_section() == ""
    assert plugin._prompt_section({"cwd": "/tmp"}) == ""
    assert not db.exists()
    assert not (home / "ops").exists()


def test_hint_names_the_skill_and_the_live_count(plugin, home: Path):
    _seed(live=True, dead=True)
    text = plugin._prompt_section()
    assert text != ""
    assert "ops:using-ops" in text
    assert "(1 live)" in text
    assert "(2 live)" not in text
    assert "hermes ops observe" in text
    assert "--how" in text
    assert len(text) <= 560
    assert len(text) <= plugin.PROMPT_SECTION_MAX_CHARS


def test_hint_is_empty_when_every_card_is_destroyed_or_the_store_is_empty(plugin, home: Path):
    con = store.connect()                                        # an empty, migrated store
    con.close()
    assert store.db_path().is_file()
    assert plugin._prompt_section() == ""

    _seed(live=False, dead=True)
    con = store.connect()
    try:
        assert [row["state"] for row in store.list_cards(con, include_destroyed=True)] == ["destroyed"]
    finally:
        con.close()
    assert plugin._prompt_section() == ""


def _self_contained_copy(db: Path, dest: Path, user_version: int) -> Path:
    """A standalone copy of ``db`` (no -wal sidecars) stamped with ``user_version``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(str(db))
    try:
        source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        source.close()
    shutil.copy2(db, dest)
    con = sqlite3.connect(str(dest))
    try:
        con.execute("PRAGMA journal_mode = DELETE")          # self-contained: no sidecars
        con.execute("PRAGMA user_version = %d" % int(user_version))
        con.commit()
    finally:
        con.close()
    return dest


def test_hint_never_writes(plugin, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _seed(live=True, dead=True)
    db = store.db_path()

    # 1. The store this build owns: bytes and schema version are untouched.
    before = (_digest(db), _user_version(db))
    assert plugin._prompt_section() != ""
    assert (_digest(db), _user_version(db)) == before

    # 2. An empty db file is NOT migrated into a store (store.connect would build v1).
    empty_home = tmp_path / "empty-home"
    (empty_home / "ops").mkdir(parents=True)
    empty = empty_home / "ops" / "ops.db"
    empty.write_bytes(b"")
    monkeypatch.setenv("HERMES_HOME", str(empty_home))
    assert store.db_path() == empty
    assert plugin._prompt_section() == ""
    assert empty.read_bytes() == b""                     # nothing created, nothing migrated

    # 3. A db written by a newer build (user_version above ours) stays silent and untouched.
    newer_home = tmp_path / "newer-home"
    newer = _self_contained_copy(db, newer_home / "ops" / "ops.db", 999)
    assert _user_version(newer) == 999
    check = sqlite3.connect(str(newer))
    try:
        assert check.execute("SELECT count(*) FROM card").fetchone()[0] == 2
    finally:
        check.close()
    monkeypatch.setenv("HERMES_HOME", str(newer_home))
    assert store.db_path() == newer
    newer_before = _digest(newer)
    assert plugin._prompt_section() == ""
    assert _digest(newer) == newer_before


def test_hint_swallows_a_corrupt_file(plugin, home: Path):
    db = store.db_path()
    db.parent.mkdir(parents=True)
    db.write_bytes(b"not a database")
    before = db.read_bytes()
    assert plugin._prompt_section() == ""
    assert db.read_bytes() == before


def test_hint_counts_drafted_and_stopped_cards_as_live(plugin, home: Path):
    """Live means "not destroyed": a drafted or stopped machine is still on the books."""
    con = store.connect()
    try:
        for name, state in (("draft-box", None), ("cold-box", "stopped")):
            store.add_card(con, name, {"type": "ec2", "account": "prod", "region": "ap-southeast-1"})
            if state:
                store.observe_card(con, name, {"state": "running"}, how="aws ec2 describe-instances",
                                   incarnation="i-1")
                store.observe_card(con, name, {"state": state}, how="aws ec2 describe-instances")
    finally:
        con.close()
    assert "(2 live)" in plugin._prompt_section()


# --------------------------------------------------------- OPS-21 A91: the counts
#: The hint text before OPS-21, pinned byte for byte: the all-zero case must not move.
PREVIOUS_HINT = (
    "Cloud machines are tracked as ops cards (1 live). "
    "After any start, stop, deploy, address change or check you perform on a machine, "
    "update its card in the same turn: hermes ops set NAME FIELD=VALUE (declared facts) "
    'or hermes ops observe NAME FIELD=VALUE --how "<the command you ran>" (what you saw). '
    "Run hermes ops list before guessing what is running. Skill: ops:using-ops."
)
PRICED = {"running_rate": 0.5, "stopped_rate": 0.0, "rate_source": "manual"}


def _seed_problems(*, unpriced: bool = False) -> None:
    """One stale card, one drifted card, one untracked instance (and maybe unpriced)."""
    con = store.connect()
    try:
        store.add_card(con, "box-warm", {"type": "ec2", "account": "kevin",
                                         "region": "eu-west-1", **PRICED})
        store.observe_card(con, "box-warm", {"state": "running"},
                           how="aws ec2 describe-instances --profile kevin",
                           incarnation="i-1", now="2020-01-01T00:00:00Z")
        store.add_card(con, "box-drift", {"type": "ec2", "account": "kevin",
                                          "region": "eu-west-1", **PRICED})
        store.observe_card(con, "box-drift", {"state": "running"},
                           how="aws ec2 describe-instances --profile kevin",
                           incarnation="i-2", now=store.now_utc())
        store.replace_drift(con, "kevin", "eu-west-1", [
            {"card": "box-drift", "field": "state", "cloud_value": "stopped",
             "card_value": "running"},
        ])
        store.replace_untracked(con, "kevin", "eu-west-1", [
            {"provider_id": "i-9", "provider": "aws", "state": "running", "size": "t3.nano"},
            {"provider_id": "i-10", "provider": "aws", "state": "running", "size": "t3.micro"},
        ])
        if unpriced:
            store.add_card(con, "box-noprice", {"type": "ec2", "account": "kevin",
                                                "region": "eu-west-1"})
            store.observe_card(con, "box-noprice", {"state": "running"},
                               how="aws ec2 describe-instances --profile kevin",
                               incarnation="i-3", now=store.now_utc())
    finally:
        con.close()


def test_a91_the_hint_names_the_problem_counts(plugin, home: Path):
    _seed_problems()
    text = plugin._prompt_section()
    assert "ops:using-ops" in text
    assert "(2 live)" in text
    assert "Check first: 1 stale, 1 drift, 2 untracked." in text
    assert "unpriced" not in text.split("Check first:", 1)[1].split(".", 1)[0]
    assert len(text) <= plugin.PROMPT_SECTION_BUDGET == 560
    assert text.endswith("Skill: ops:using-ops.")
    # One sentence, right after the first one, and the rest of the text is untouched.
    assert text.startswith("Cloud machines are tracked as ops cards (2 live). Check first:")
    assert text.replace(" Check first: 1 stale, 1 drift, 2 untracked.", "") == \
        PREVIOUS_HINT.replace("(1 live)", "(2 live)")


def test_a91_the_hint_lists_only_the_nonzero_counts(plugin, home: Path):
    _seed_problems(unpriced=True)
    text = plugin._prompt_section()
    assert "Check first: 1 stale, 1 drift, 2 untracked, 1 unpriced." in text
    assert text.endswith("Skill: ops:using-ops.")
    assert len(text) <= 560


def test_a91_the_hint_is_byte_identical_when_every_count_is_zero(plugin, home: Path):
    con = store.connect()
    try:
        store.add_card(con, "box-calm", {"type": "ec2", "account": "kevin",
                                         "region": "eu-west-1", **PRICED},
                       now="2026-11-27T12:00:00Z")
        store.observe_card(con, "box-calm", {"state": "running"},
                           how="aws ec2 describe-instances --profile kevin",
                           incarnation="i-1", now=store.now_utc())
    finally:
        con.close()
    assert plugin._prompt_section() == PREVIOUS_HINT
    assert "Check first" not in PREVIOUS_HINT


def test_a91_the_hint_never_writes_and_never_calls_a_provider(
        plugin, home: Path, monkeypatch: pytest.MonkeyPatch):
    """The count reads are reads: bytes, schema version and the registry all stand."""
    import providers

    _seed_problems(unpriced=True)
    db = store.db_path()
    before = (_digest(db), _user_version(db))
    seen: list = []
    real_connect = sqlite3.connect

    def recording_connect(*args, **kwargs):
        seen.append((args, kwargs))
        return real_connect(*args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(sqlite3, "connect", recording_connect)
        text = plugin._prompt_section()
    assert "Check first: 1 stale, 1 drift, 2 untracked, 1 unpriced." in text
    assert (_digest(db), _user_version(db)) == before
    assert seen, "the hint read no store at all"
    for args, kwargs in seen:
        assert kwargs.get("uri") is True, kwargs
        assert "mode=ro" in str(args[0] if args else kwargs.get("database")), args
    # A provider call would have needed one of these, and the bomb would have fired.
    pkg_providers = importlib.import_module(PLUGIN_NAME + ".providers")
    assert providers.is_registered("aws") is False
    assert providers.is_registered("digitalocean") is False
    assert pkg_providers.is_registered("aws") is False
    assert pkg_providers.is_registered("digitalocean") is False


def test_a91_the_worst_case_hint_still_fits_and_ends_with_the_skill(plugin):
    counts = (1, 9999, 9999, 9999, 9999)
    text = plugin._hint_text(*counts)
    assert "9999 stale, 9999 drift, 9999 untracked, 9999 unpriced" in text
    assert text.endswith("Skill: ops:using-ops.")
    assert len(text) <= plugin.PROMPT_SECTION_BUDGET == 560
    assert text.count("9999") == 4


def test_a91_an_over_budget_hint_keeps_the_counts_and_the_skill(plugin, monkeypatch):
    """If it ever had to shrink, the middle sentence goes first, never the ends."""
    monkeypatch.setattr(plugin, "PROMPT_SECTION_BUDGET", 300)
    text = plugin._hint_text(1, 1, 1, 1, 1)
    assert len(text) <= 300
    assert text.startswith("Cloud machines are tracked as ops cards (1 live)."
                           " Check first: 1 stale, 1 drift, 1 untracked, 1 unpriced.")
    assert text.endswith("Run hermes ops list before guessing what is running."
                         " Skill: ops:using-ops.")
    assert plugin.HINT_MIDDLE not in text          # the middle sentence, not the ends, gave way


# --------------------------------------------------------- OPS-21 A92: the skill
RULES = (
    "1. Read before you write:",
    "2. Never type an observed field",
    "3. Read the sync proposal",
    "4. A billed action is a two-step",
    "5. Use `--max-age` before syncing",
    "6. Never put a secret",
    "7. An UNKNOWN is not",
    "8. After acting, record what changed",
)


def test_a92_the_skill_carries_the_eight_v0_2_0_rules():
    text = SKILL_FILE.read_text(encoding="utf-8")
    assert "## v0.2.0 rules" in text
    for rule in RULES:
        assert rule in text, rule
    for number in range(1, 9):
        assert re.search(r"^%d\. " % number, text, re.MULTILINE), number
    for needle in ("`ops_sync_proposal`", "`hermes ops sync`", "`hermes ops sync --apply ID`",
                   "`hermes ops stop NAME`", "`--yes --plan ID`", "`--max-age`",
                   "`observe --how`", "UNKNOWN"):
        assert needle in text, needle


def test_a92_the_skill_says_v0_2_0_updates_the_observed_fields():
    text = SKILL_FILE.read_text(encoding="utf-8")
    assert "v0.1.0 has no cloud sync" not in text
    assert "update the observed fields" in text
    assert "## Not in v0.1.0" not in text


def test_a92_the_skill_has_a_tools_section_naming_the_four_read_only_tools():
    text = SKILL_FILE.read_text(encoding="utf-8")
    assert "## Tools" in text
    section = text.split("## Tools", 1)[1]
    for name in ("ops_list", "ops_show", "ops_lint", "ops_sync_proposal"):
        assert name in section, name
    assert "read-only" in section
    assert "CLI" in section


def test_a92_the_skill_stays_short_with_its_description_unchanged(plugin):
    text = SKILL_FILE.read_text(encoding="utf-8")
    assert len(text) < 6000, len(text)
    header = text.split("---\n")[1]
    found = re.search(r'^description:\s*"?(.+?)"?\s*$', header, re.MULTILINE)
    assert found, header
    assert found.group(1).strip() == plugin.SKILL_DESCRIPTION
    assert len(plugin.SKILL_DESCRIPTION) < 60
