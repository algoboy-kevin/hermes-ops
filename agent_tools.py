"""Read-only agent tools over the ``hermes ops`` CLI: ``ops_list``, ``ops_show``,
``ops_lint`` and ``ops_sync_proposal`` (card OPS-21).

Each tool is the matching CLI verb plus ``--json``: the handler validates the few
arguments it accepts, builds one of those four argvs and returns the CLI's own
``out`` string unchanged -- one JSON object, ok or refusal, byte for byte what
``hermes ops ... --json`` prints. A refused argument is answered here, before the
CLI is called, in the same shape as a handler failure (``rule`` "tool").

Nothing here can write a card, apply a proposal, start, stop or run anything: the
verb word of every argv is one of ``list``, ``show``, ``lint`` and ``sync``, and
``--apply`` is never built. ``sync`` writes only the proposal and sync-run rows the
verb itself writes. This module starts no process and opens no network connection.
"""

from __future__ import annotations

import json
import os
import re

try:  # package submodule (Hermes plugin loader)
    from . import cli
except ImportError:  # top-level module (test suite)
    import cli  # type: ignore[no-redef]

TOOLSET = "ops"

STATES = ("drafted", "running", "stopped", "destroyed")
PROVIDER_KINDS = ("aws", "digitalocean")
STALE_HOURS_MIN = 1
STALE_HOURS_MAX = 8760
#: A value that can never be read as an option: no leading '-', no whitespace.
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: The one `--max-age` spelling `hermes ops sync` accepts (30s, 5m, 2h).
MAX_AGE_RE = re.compile(r"^[0-9]{1,4}[smh]$")


class _RefusedArg(Exception):
    """An argument the tool will not forward: answered here, never passed on."""


# --------------------------------------------------------------------- arguments
def _state(value):
    if value not in STATES:
        raise _RefusedArg("state must be one of %s: %r" % (", ".join(STATES), value))
    return value


def _flag(value, name):
    if not isinstance(value, bool):
        raise _RefusedArg("%s must be true or false: %r" % (name, value))
    return value


def _hours(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise _RefusedArg("stale_hours must be a whole number of hours: %r" % (value,))
    if not STALE_HOURS_MIN <= value <= STALE_HOURS_MAX:
        raise _RefusedArg(
            "stale_hours must be between %d and %d: %r"
            % (STALE_HOURS_MIN, STALE_HOURS_MAX, value)
        )
    return value


def _identifier(value, name):
    """A short plain token: no option, path separator, quote or whitespace gets in."""
    if not isinstance(value, str) or not IDENTIFIER_RE.fullmatch(value):
        raise _RefusedArg(
            "%s must be 1-64 characters of A-Z, a-z, 0-9, '.', '_' or '-', starting"
            " with a letter or digit: %r" % (name, value)
        )
    return value


def _provider(value):
    _identifier(value, "provider")
    if value not in PROVIDER_KINDS:
        raise _RefusedArg("provider must be aws or digitalocean: %r" % (value,))
    return value


def _max_age(value):
    if not isinstance(value, str) or not MAX_AGE_RE.fullmatch(value):
        raise _RefusedArg(
            "max_age must be a count with s, m or h (30s, 5m, 2h): %r" % (value,)
        )
    return value


# -------------------------------------------------------------------- argv builders
def _argv_list(args) -> list:
    """``hermes ops list --json`` plus the three read-only filters."""
    argv = ["list", "--json"]
    if args.get("state") is not None:
        argv += ["--state", _state(args["state"])]
    if args.get("all") is not None and _flag(args["all"], "all"):
        argv.append("--all")
    if args.get("stale_hours") is not None:
        argv += ["--stale-hours", str(_hours(args["stale_hours"]))]
    return argv


def _argv_show(args) -> list:
    """``hermes ops show NAME --json``."""
    name = args.get("name")
    if name is None:
        raise _RefusedArg("name is required: the card to show")
    return ["show", _identifier(name, "name"), "--json"]


def _argv_lint(args) -> list:
    """``hermes ops lint --json``: no arguments."""
    return ["lint", "--json"]


def _argv_sync_proposal(args) -> list:
    """``hermes ops sync --json``: a proposal is read, never applied (no --apply)."""
    argv = ["sync", "--json"]
    if args.get("account") is not None:
        argv += ["--account", _identifier(args["account"], "account")]
    if args.get("region") is not None:
        argv += ["--region", _identifier(args["region"], "region")]
    if args.get("provider") is not None:
        argv += ["--provider", _provider(args["provider"])]
    if args.get("max_age") is not None:
        argv += ["--max-age", _max_age(args["max_age"])]
    return argv


# ------------------------------------------------------------------------ handlers
def _failure(message: str, rule: str, exit_code: int = cli.EXIT_REFUSED) -> str:
    return json.dumps({"ok": False, "exit": exit_code, "error": message, "rule": rule})


def _tool(name: str, builder):
    """Wrap one argv builder as a tool handler: never raises, always returns JSON."""

    def handler(args, **kwargs) -> str:
        try:
            argv = builder(args if isinstance(args, dict) else {})
        except _RefusedArg as exc:            # refused here: the CLI is never called
            return _failure(str(exc), "tool")
        except Exception as exc:              # noqa: BLE001 - a tool call never raises
            return _failure("%s: %s" % (type(exc).__name__, exc), "tool")
        try:
            rc, out, err = cli.run(argv, db=None, now=None, tty=False,
                                   env=dict(os.environ))
        except Exception as exc:              # noqa: BLE001 - a tool call never raises
            return _failure("%s: %s" % (type(exc).__name__, exc), "tool")
        if out:
            return out                        # the CLI's one --json object, unchanged
        return _failure((err or "").strip() or "no output", "usage", rc)

    handler.__name__ = "handle_" + name
    handler.__doc__ = builder.__doc__
    return handler


OPS_LIST_SCHEMA = {
    "name": "ops_list",
    "description": (
        "One line per ops card (state, $/day, mounted build, last observation) plus the"
        " fleet line -- the same JSON as `hermes ops list --json`. Read this before you"
        " ask the owner for anything the store already knows."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "state": {
                "type": "string",
                "enum": list(STATES),
                "description": "Only cards in this state (default: every state but destroyed).",
            },
            "all": {
                "type": "boolean",
                "description": "Include destroyed cards.",
            },
            "stale_hours": {
                "type": "integer",
                "minimum": STALE_HOURS_MIN,
                "maximum": STALE_HOURS_MAX,
                "description": "Hours without an observation before a card counts as stale"
                               " (default 24).",
            },
        },
        "required": [],
    },
}

OPS_SHOW_SCHEMA = {
    "name": "ops_show",
    "description": (
        "Every field, mount, incarnation and the recent change log of one card -- the"
        " same JSON as `hermes ops show NAME --json`."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Card name, as `ops_list` prints it."},
        },
        "required": ["name"],
    },
}

OPS_LINT_SCHEMA = {
    "name": "ops_lint",
    "description": (
        "Every lint finding over the cards (key pointer, mount mismatch, missing rates)"
        " -- the same JSON as `hermes ops lint --json`."
    ),
    "parameters": {"type": "object", "properties": {}, "required": []},
}

OPS_SYNC_PROPOSAL_SCHEMA = {
    "name": "ops_sync_proposal",
    "description": (
        "Read the clouds through the registered providers and return the sync PROPOSAL"
        " -- the same JSON as `hermes ops sync --json`. It writes nothing but the"
        " proposal and sync-run rows and never applies: to apply, show the proposal to"
        " the owner and run `hermes ops sync --apply ID` yourself."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "account": {
                "type": "string",
                "description": "AWS profile or doctl context to scan (default: every scope).",
            },
            "region": {"type": "string", "description": "Scan only this region."},
            "provider": {
                "type": "string",
                "enum": list(PROVIDER_KINDS),
                "description": "Scan only this provider.",
            },
            "max_age": {
                "type": "string",
                "description": "Skip a fresh scan: 30s, 5m or 2h.",
            },
        },
        "required": [],
    },
}

TOOLS = (
    ("ops_list", OPS_LIST_SCHEMA, _tool("ops_list", _argv_list), "🗂️"),
    ("ops_show", OPS_SHOW_SCHEMA, _tool("ops_show", _argv_show), "🔎"),
    ("ops_lint", OPS_LINT_SCHEMA, _tool("ops_lint", _argv_lint), "🧹"),
    ("ops_sync_proposal", OPS_SYNC_PROPOSAL_SCHEMA,
     _tool("ops_sync_proposal", _argv_sync_proposal), "🛰️"),
)
