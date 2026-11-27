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
