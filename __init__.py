"""ops: Hermes ops plugin.

Registers one CLI command, ``hermes ops`` (cards in one SQLite file), four read-only
agent tools in the ``ops`` toolset (``ops_list``, ``ops_show``, ``ops_lint``,
``ops_sync_proposal``, each the matching ``--json`` verb) and a one-line session
hint. No hooks, no network of its own, no credentials; every write stays a CLI verb.
``register(ctx)`` must never raise.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from urllib.parse import quote

_log = logging.getLogger(__name__)
CLI_NAME = "ops"
SKILL_NAME = "using-ops"
SKILL_DESCRIPTION = "Use when you start, stop or find a cloud machine."
PROMPT_SECTION_ID = "ops"
PROMPT_SECTION_MAX_CHARS = 600
PROMPT_SECTION_BUDGET = 560

#: The hint's fixed parts; only the counts and the middle sentence ever change.
HINT_FIRST = "Cloud machines are tracked as ops cards (%d live)."
HINT_CHECK = "Check first: %s."
HINT_MIDDLE = (
    "After any start, stop, deploy, address change or check you perform on a machine,"
    " update its card in the same turn: hermes ops set NAME FIELD=VALUE (declared facts)"
    ' or hermes ops observe NAME FIELD=VALUE --how "<the command you ran>" (what you saw).'
)
HINT_TAIL = "Run hermes ops list before guessing what is running. Skill: ops:using-ops."


def _hint_text(count, stale, drift, untracked, unpriced) -> str:
    """The hint for these counts, inside ``PROMPT_SECTION_BUDGET``.

    With every count zero the text is exactly what the plugin printed before the
    counts existed. Otherwise one sentence joins the first, and if the whole would
    not fit, the trailing words of the middle instruction sentence go first: the
    counts and the skill reference are never dropped.
    """
    present = [
        "%d %s" % (value, label) for label, value in (
            ("stale", stale), ("drift", drift), ("untracked", untracked),
            ("unpriced", unpriced),
        ) if value
    ]
    lead = HINT_FIRST % count
    if present:
        lead += " " + HINT_CHECK % ", ".join(present)
    text = " ".join((lead, HINT_MIDDLE, HINT_TAIL))
    if len(text) <= PROMPT_SECTION_BUDGET:
        return text
    words = HINT_MIDDLE.split()
    while words:
        words.pop()
        text = " ".join((lead, " ".join(words), HINT_TAIL))
        if len(text) <= PROMPT_SECTION_BUDGET:
            return text
    return " ".join((lead, HINT_TAIL))


def _prompt_section(session_info=None) -> str:
    """One line naming the skill when the store already holds a card that is not gone.

    Read-only in the strictest sense: it never creates the store, never migrates it
    (``store.connect`` would) and never raises -- the renderer reads "" as "no
    section". Any db it cannot read as this build's schema (missing table, locked,
    corrupt, written by a newer build) stays silent. The four counts are the same
    reads ``hermes ops list`` makes: no provider is called and nothing is written.
    """
    try:
        from . import store, views
        db_file = store.db_path()
        if not db_file.is_file():          # never create the db just to ask about it
            return ""
        # Read-only URI connection: the hint must not create, migrate or write the db.
        con = sqlite3.connect("file:%s?mode=ro" % quote(str(db_file.resolve())), uri=True)
        try:
            if con.execute("PRAGMA user_version").fetchone()[0] > store.LATEST_VERSION:
                return ""                  # a newer build's db: read nothing from it
            con.row_factory = sqlite3.Row  # the view and the rows are read by name
            count = con.execute(
                "SELECT count(*) FROM card WHERE state != 'destroyed'"
            ).fetchone()[0]
            if not count:
                return ""
            summary = views.list_view(con, now=store.now_utc())["summary"]
            drift = len(store.list_drift(con))
            untracked = len(store.list_untracked(con, hide_known=True))
        finally:
            con.close()
        return _hint_text(count, summary["stale"], drift, untracked, summary["unpriced"])
    except Exception:  # noqa: BLE001 - guidance must never break session start
        _log.debug("ops: prompt section skipped", exc_info=True)
        return ""


def register(ctx) -> None:
    """Register the CLI command. Never raise."""
    try:
        from .cli import ops_command, register_cli
    except Exception:  # pragma: no cover - defensive, import-time only
        _log.exception("ops: could not import its modules; nothing registered")
        return

    try:
        ctx.register_cli_command(
            name=CLI_NAME,
            help="Hermes ops: cards for your cloud machines",
            setup_fn=register_cli,
            handler_fn=ops_command,
            description="Hermes ops plugin: cards (cost per day, mounted build, specs, state) for the machines you keep. Cloud verbs arrive in v0.2.0.",
        )
    except Exception:  # pragma: no cover - a failure must not kill plugin loading
        _log.exception("ops: CLI command %s not registered", CLI_NAME)

    # OPS-21: the four read-only tools. A host without `register_tool` simply has none.
    register_tool = getattr(ctx, "register_tool", None)
    if callable(register_tool):
        try:
            from .agent_tools import TOOLS, TOOLSET
        except Exception:  # pragma: no cover - defensive, import-time only
            _log.exception("ops: could not import the agent tools; none registered")
        else:
            for name, schema, handler, emoji in TOOLS:
                try:
                    register_tool(
                        name=name,
                        toolset=TOOLSET,
                        schema=schema,
                        handler=handler,
                        description=schema["description"],
                        emoji=emoji,
                    )
                except Exception:  # pragma: no cover - a name clash must not kill the rest
                    _log.exception("ops: tool %s not registered", name)

    # Opt-in surfaces newer Hermes versions offer; older ones simply lack the method.
    register_skill = getattr(ctx, "register_skill", None)
    if callable(register_skill):
        try:
            register_skill(
                SKILL_NAME,
                Path(__file__).resolve().parent / "skills" / SKILL_NAME / "SKILL.md",
                SKILL_DESCRIPTION,
            )
        except Exception:  # pragma: no cover - diagnostics only, never fatal
            _log.exception("ops: skill %s not registered", SKILL_NAME)

    register_section = getattr(ctx, "register_system_prompt_section", None)
    if callable(register_section):
        try:
            register_section(PROMPT_SECTION_ID, _prompt_section, max_chars=PROMPT_SECTION_MAX_CHARS)
        except Exception:  # pragma: no cover - diagnostics only, never fatal
            _log.exception("ops: system prompt section not registered")
