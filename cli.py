"""CLI for the `ops` plugin: the verb tree of S4, a thin layer over the modules.

Every fact, field rule and number comes from `store`, `model`, `cost` and `views`;
this module only parses argv, opens the store (a throwaway copy under `--dry-run`),
formats the text lines or the ONE JSON object and maps a refusal to exit 1. It never
talks to a cloud provider, opens a socket or spawns a process: the nine verbs of S4
section 4 are loud stubs that say so and exit 2.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Tuple

try:
    from . import cost, model, store, views
except ImportError:
    import cost  # type: ignore[no-redef]
    import model  # type: ignore[no-redef]
    import store  # type: ignore[no-redef]
    import views  # type: ignore[no-redef]


CLI_NAME = "ops"
EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
NOT_IMPLEMENTED_EXIT = EXIT_USAGE

STUB_VERBS = (
    "sync", "adopt", "check", "ssh", "run", "tunnel", "start", "stop", "destroy", "create",
    "deploy", "fetch",
)
WRITE_VERBS = ("add", "set", "observe")
READ_VERBS = ("show", "list", "log", "lint")
VERB_NAMES = WRITE_VERBS + READ_VERBS

STUB_MESSAGE = "hermes ops %s: NOT IMPLEMENTED in v0.2.0 (planned: v0.3.0 or later)"

USAGE_LINES = (
    "usage: hermes ops <VERB> [args]",
    "",
    "verbs:",
    "  add NAME --type ec2|droplet --account A --region R [--purpose T] [--notes T]",
    "      [--keep keep|throwaway] [--key PATH_OR_NAME] [--user U] [--port N]",
    "      [--route X] [--running-rate N] [--stopped-rate N] [--rate-source S]",
    "  set NAME FIELD=VALUE ... [--mount PRODUCT=TAG] [--note T]",
    "  observe NAME FIELD=VALUE ... --how T [--mount PRODUCT=TAG] [--incarnation ID]",
    "  show NAME",
    "  list [--state S] [--all] [--stale-hours N]",
    "  log [NAME] [--limit N]",
    "  lint",
    "  sync adopt check ssh run tunnel start stop destroy create deploy fetch   (not implemented yet)",
    "",
    "write verbs take --dry-run (same checks on a throwaway copy), --actor and --json;",
    "read verbs take --json.",
)
USAGE = "\n".join(USAGE_LINES) + "\n"

DASH = "-"

#: add's flags, in the order the fields are logged (dest == model field name).
ADD_FIELDS = (
    ("type", "ec2 or droplet"),
    ("account", "AWS profile or doctl context name (never a credential)"),
    ("region", "Provider region"),
    ("purpose", "Why this machine exists"),
    ("notes", "Free markdown the agent keeps"),
    ("keep", "keep or throwaway"),
    ("key_pointer", "Key file path or provider key name (never contents)"),
    ("login_user", "SSH login user"),
    ("ssh_port", "SSH port (default 22)"),
    ("route", "Hostname, tailnet name or public"),
    ("running_rate", "Dollars per day while running"),
    ("stopped_rate", "Dollars per day while stopped"),
    ("rate_source", "api, catalog or manual"),
    ("watch_process", "pgrep -f pattern of the process that proves the card is alive"),
    ("watch_path", "Directory on the host whose newest file proves the card is writing"),
    ("allow_run", "yes or no: may `run` execute commands on this card"),
)


# --- argparse tree ---------------------------------------------------------------

def register_cli(subparser: argparse.ArgumentParser) -> None:
    """Build the verb tree of S4 on the parser Hermes hands over."""
    subparser.description = (
        "Hermes ops: cards for the machines you keep, written by the agent and read"
        " from one SQLite file. No cloud call yet."
    )
    subs = subparser.add_subparsers(dest="ops_action", metavar="VERB")

    p_add = subs.add_parser("add", help="Create a card (state drafted)")
    p_add.add_argument("name", help="Card name: lowercase, hyphenated, 3-40 chars")
    for field, help_text in ADD_FIELDS:
        option = "--" + field.replace("_", "-")
        if field in ("type", "account", "region"):
            p_add.add_argument(option, dest=field, default=None, help=help_text)
        elif field == "key_pointer":
            p_add.add_argument("--key", dest=field, default=None, help=help_text)
        elif field == "login_user":
            p_add.add_argument("--user", dest=field, default=None, help=help_text)
        elif field == "ssh_port":
            p_add.add_argument("--port", dest=field, default=None, help=help_text)
        else:
            p_add.add_argument(option, dest=field, default=None, help=help_text)
    _write_options(p_add, note=True)

    p_set = subs.add_parser("set", help="Change declared fields of a card")
    p_set.add_argument("name", help="Card name")
    p_set.add_argument("pairs", nargs="*", metavar="FIELD=VALUE", default=[],
                       help="Declared fields (type, purpose, running_rate, ...)")
    p_set.add_argument("--mount", dest="mounts", action="append", default=[],
                       metavar="PRODUCT=TAG", help="A product the owner says should be there")
    _write_options(p_set, note=True)

    p_observe = subs.add_parser("observe", help="Record what you saw on a card")
    p_observe.add_argument("name", help="Card name")
    p_observe.add_argument("pairs", nargs="*", metavar="FIELD=VALUE", default=[],
                           help="Observed fields (state, address, size_slug, ...)")
    p_observe.add_argument("--how", default=None,
                           help="What you ran or read to know this (required)")
    p_observe.add_argument("--mount", dest="mounts", action="append", default=[],
                           metavar="PRODUCT=TAG", help="A product tag you saw")
    p_observe.add_argument("--incarnation", default=None, metavar="PROVIDER_ID",
                           help="Provider id; a different one opens a new incarnation")
    _write_options(p_observe, note=False)

    p_show = subs.add_parser("show", help="Every field, mount, incarnation and recent log")
    p_show.add_argument("name", help="Card name")
    p_show.add_argument("--json", dest="json_out", action="store_true", default=False,
                        help="Print one JSON object")

    p_list = subs.add_parser("list", help="One line per card, then the fleet line")
    p_list.add_argument("--state", default=None, help="drafted, running, stopped or destroyed")
    p_list.add_argument("--all", dest="all", action="store_true", default=False,
                        help="Include destroyed cards")
    p_list.add_argument("--stale-hours", dest="stale_hours", type=int, default=24,
                        help="Stale threshold in hours (default 24)")
    p_list.add_argument("--json", dest="json_out", action="store_true", default=False,
                        help="Print one JSON object")

    p_log = subs.add_parser("log", help="Change log, newest first")
    p_log.add_argument("name", nargs="?", default=None, help="Only this card")
    p_log.add_argument("--limit", type=int, default=50, help="Rows to show (default 50)")
    p_log.add_argument("--json", dest="json_out", action="store_true", default=False,
                        help="Print one JSON object")

    p_lint = subs.add_parser("lint", help="Findings: key pointer, mismatch, no rates")
    p_lint.add_argument("--json", dest="json_out", action="store_true", default=False,
                        help="Print one JSON object")

    for verb in STUB_VERBS:
        p_stub = subs.add_parser(verb, help="NOT IMPLEMENTED in v0.2.0")
        p_stub.add_argument("rest", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)


def _write_options(parser: argparse.ArgumentParser, *, note: bool) -> None:
    if note:
        parser.add_argument("--note", default=None, help="Note stored with the change")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=False,
                        help="Run the same verb on a throwaway copy: nothing written")
    parser.add_argument("--actor", default=None,
                        help="Who is writing (default: HERMES_OPS_ACTOR, else tty owner/agent)")
    parser.add_argument("--json", dest="json_out", action="store_true", default=False,
                        help="Print one JSON object")


# --- entry points ----------------------------------------------------------------

def ops_command(args: argparse.Namespace) -> int:
    """Print what dispatch returns and hand the exit code to Hermes."""
    rc, out, err = dispatch(args)
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return rc


def run(argv, *, db=None, now=None, tty=None, env=None) -> Tuple[int, str, str]:
    """Parse ARGV with the real tree and dispatch it; never prints by itself."""
    parser = argparse.ArgumentParser(prog="hermes ops")
    register_cli(parser)
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_USAGE
        if code == EXIT_OK:
            return EXIT_OK, "", ""
        return EXIT_USAGE, "", parser.format_usage()
    return dispatch(args, db=db, now=now, tty=tty, env=env)


def dispatch(args, *, db=None, now=None, tty=None, env=None) -> Tuple[int, str, str]:
    """Route one parsed namespace to its verb; returns (exit code, stdout, stderr)."""
    if db is None:
        db = store.db_path()
    if now is None:
        now = store.now_utc()
    if tty is None:
        tty = sys.stdin.isatty()
    if env is None:
        env = os.environ

    action = getattr(args, "ops_action", None)
    json_mode = bool(getattr(args, "json_out", False))
    if action is None:
        return EXIT_OK, USAGE, ""
    if action in STUB_VERBS:
        return EXIT_USAGE, "", STUB_MESSAGE % action + "\n"

    context = {"name": getattr(args, "name", None), "values": {}}
    try:
        actor = _resolve_actor(args, env=env, tty=tty)
        return _run_verb(args, action, context, db=db, now=now, actor=actor,
                         json_mode=json_mode)
    except model.Refused as exc:
        return _refusal(exc, context, json_mode=json_mode)
    except store.StoreError as exc:
        return _refusal(exc, context, json_mode=json_mode)
    except sqlite3.OperationalError as exc:
        return _failure("database is busy, try again: %s" % (exc,), "busy",
                        json_mode=json_mode)


def _run_verb(args, action, context, *, db, now, actor, json_mode):
    if action in WRITE_VERBS:
        con, cleanup = _open_write_store(db, dry_run=bool(getattr(args, "dry_run", False)))
        try:
            handler = {
                "add": _verb_add,
                "set": _verb_set,
                "observe": _verb_observe,
            }[action]
            return handler(con, args, context, actor=actor, now=now, json_mode=json_mode)
        finally:
            cleanup()

    con, cleanup = _open_read_store(db)
    try:
        if action == "show":
            return _verb_show(con, args, now=now, json_mode=json_mode)
        if action == "list":
            return _verb_list(con, args, now=now, json_mode=json_mode)
        if action == "log":
            return _verb_log(con, args, json_mode=json_mode)
        return _verb_lint(con, args, json_mode=json_mode)
    finally:
        cleanup()


def _resolve_actor(args, *, env, tty) -> str:
    """--actor, else HERMES_OPS_ACTOR, else `owner` on a tty, else `agent`."""
    given = getattr(args, "actor", None)
    if given:
        return given
    from_env = (env or {}).get("HERMES_OPS_ACTOR")
    if from_env:
        return from_env
    return "owner" if tty else "agent"


# --- store handles ---------------------------------------------------------------

def _open_read_store(db):
    """Read verbs never create the file: no db means an empty in-memory store."""
    path = Path(db)
    if path.exists():
        con = store.connect(path)
    else:
        con = store.connect(":memory:")
    return con, con.close


def _open_write_store(db, *, dry_run):
    """Open the real store, or a throwaway copy of it for --dry-run."""
    path = Path(db)
    if not dry_run:
        con = store.connect(path)
        return con, con.close

    temp_dir = tempfile.mkdtemp(prefix="hermes-ops-dry-run-")
    target = Path(temp_dir) / (path.name or "ops.db")
    try:
        if path.exists():
            source = sqlite3.connect(str(path))
            try:
                copy = sqlite3.connect(str(target))
                try:
                    source.backup(copy)
                finally:
                    copy.close()
            finally:
                source.close()
        con = store.connect(target)
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    def cleanup():
        try:
            con.close()
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    return con, cleanup


# --- write verbs -----------------------------------------------------------------

def _verb_add(con, args, context, *, actor, now, json_mode):
    fields = {}
    for field, _help in ADD_FIELDS:
        value = getattr(args, field, None)
        if value is not None:
            fields[field] = value
    context["name"] = args.name
    context["values"] = dict(fields)

    mark = _log_mark(con)
    store.add_card(con, args.name, fields, actor=actor, note=args.note, now=now)
    rows = _rows_since(con, args.name, mark)
    return _write_result("add", args.name, rows, args=args, now=now, json_mode=json_mode)


def _verb_set(con, args, context, *, actor, now, json_mode):
    fields = _parse_pairs(args.pairs)
    mounts = _parse_mounts(args.mounts)
    context["name"] = args.name
    context["values"] = dict(fields)

    mark = _log_mark(con)
    store.set_card(con, args.name, fields, mounts=mounts, actor=actor,
                   note=args.note, now=now)
    rows = _rows_since(con, args.name, mark)
    return _write_result("set", args.name, rows, args=args, now=now, json_mode=json_mode)


def _verb_observe(con, args, context, *, actor, now, json_mode):
    fields = _parse_pairs(args.pairs)
    mounts = _parse_mounts(args.mounts)
    context["name"] = args.name
    context["values"] = dict(fields)

    mark = _log_mark(con)
    store.observe_card(con, args.name, fields, how=args.how, mounts=mounts,
                       incarnation=args.incarnation, actor=actor, now=now)
    rows = _rows_since(con, args.name, mark)
    return _write_result("observe", args.name, rows, args=args, now=now,
                         json_mode=json_mode)


def _parse_pairs(pairs):
    """FIELD=VALUE pairs, split at the FIRST '=': values may contain '='."""
    values = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise model.Refused("format", "expected FIELD=VALUE: %r" % (pair,))
        field, value = pair.split("=", 1)
        values[field] = value
    return values


def _parse_mounts(raw_mounts):
    mounts = {}
    for pair in raw_mounts or []:
        if "=" not in pair:
            raise model.Refused("format", "expected PRODUCT=TAG: %r" % (pair,))
        product, tag = pair.split("=", 1)
        mounts[product] = tag
    return mounts


def _log_mark(con):
    """The newest change_log id before a write (0 when the log is empty)."""
    newest = store.get_log(con, None, limit=1)
    return newest[0]["id"] if newest else 0


def _rows_since(con, name, mark):
    """The rows THIS write appended (id above the mark), oldest first.

    Keyed on the row id, never on the timestamp: two writes in the same second
    must not replay each other's changes.
    """
    rows = store.get_log(con, name, limit=200)
    return [row for row in reversed(rows) if row["id"] > mark]


def _write_result(verb, name, rows, *, args, now, json_mode):
    dry_run = bool(getattr(args, "dry_run", False))
    if json_mode:
        payload = {
            "ok": True,
            "exit": EXIT_OK,
            "dry_run": dry_run,
            "card": name,
            "changes": [
                {"field": row["field"], "old": row["old"], "new": row["new"]} for row in rows
            ],
        }
        return EXIT_OK, json.dumps(payload) + "\n", ""

    prefix = "(dry run) " if dry_run else ""
    if rows:
        lines = [
            prefix + "%s %s %s: %s -> %s" % (
                verb, name, row["field"], _value_text(row["old"]), _value_text(row["new"]),
            )
            for row in rows
        ]
    elif verb == "observe":
        lines = [prefix + "observe %s: unchanged (observed %s)" % (name, now)]
    else:
        lines = [prefix + "%s %s: unchanged" % (verb, name)]
    return EXIT_OK, "\n".join(lines) + "\n", ""


# --- read verbs ------------------------------------------------------------------

def _verb_show(con, args, *, now, json_mode):
    detail = views.card_detail(con, args.name, now=now, log_limit=10)
    if json_mode:
        return EXIT_OK, json.dumps(detail) + "\n", ""

    card = detail["card"]
    lines = [_card_line(card), "fields:"]
    for field in list(model.DECLARED) + list(model.OBSERVED):
        lines.append("  %s (%s): %s" % (
            field, detail["classes"][field], _value_text(card.get(field))))
    for field in ("last_observed_at", "last_observed_how"):
        lines.append("  %s (observed): %s" % (field, _value_text(card.get(field))))

    lines.append("mounts:")
    if not card["mount_flags"]:
        lines.append("  (none)")
    for flag in card["mount_flags"]:
        lines.append("  %s  observed=%s  declared=%s  %s" % (
            flag["product"], _value_text(flag["observed"]),
            _value_text(flag["declared"]), flag["status"],
        ))

    lines.append("incarnations:")
    if not detail["incarnations"]:
        lines.append("  (none)")
    for row in detail["incarnations"]:
        lines.append("  #%d %s started %s ended %s last_address %s" % (
            row["n"], row["provider_id"], row["started_at"],
            row["ended_at"] or "(open)", _value_text(row["last_address"]),
        ))

    lines.append("log (latest 10 of %d):" % detail["log_total"])
    if not detail["log"]:
        lines.append("  (none)")
    for row in detail["log"]:
        lines.append("  " + _log_line(row))
    lines.append("edit: %s" % detail["command"])
    return EXIT_OK, "\n".join(lines) + "\n", ""


def _verb_list(con, args, *, now, json_mode):
    state = args.state
    if state is not None:
        state = model.coerce("state", state)
    payload = views.list_view(con, state=state, include_destroyed=args.all, now=now,
                              stale_hours=args.stale_hours)
    if json_mode:
        data = dict(payload)
        data["fleet_dollars_per_day"] = payload["summary"]["dollars_per_day"]
        data["unpriced"] = payload["summary"]["unpriced"]
        data["cards_total"] = payload["summary"]["cards_total"]
        return EXIT_OK, json.dumps(data) + "\n", ""

    lines = []
    if not payload["cards"]:
        lines.append(
            "no cards yet: hermes ops add <name> --type ec2|droplet"
            " --account <profile> --region <region>"
        )
    for card in payload["cards"]:
        lines.append(_card_line(card))
    lines.append(cost.fleet_line(payload["summary"]))
    return EXIT_OK, "\n".join(lines) + "\n", ""


def _verb_log(con, args, *, json_mode):
    rows = store.get_log(con, args.name, limit=args.limit)
    if json_mode:
        payload = {"log": rows, "log_total": store.count_log(con, args.name)}
        return EXIT_OK, json.dumps(payload) + "\n", ""
    if not rows:
        return EXIT_OK, "", ""
    return EXIT_OK, "\n".join(_log_line(row) for row in rows) + "\n", ""


def _verb_lint(con, args, *, json_mode):
    findings = views.lint_findings(con)
    if json_mode:
        return EXIT_OK, json.dumps({"findings": findings}) + "\n", ""
    lines = ["%s: %s: %s" % (f["card"], f["rule"], f["text"]) for f in findings]
    lines.append("lint: %d findings" % len(findings))
    return EXIT_OK, "\n".join(lines) + "\n", ""


# --- formatting ------------------------------------------------------------------

def _value_text(value):
    if value is None or value == "":
        return DASH
    return str(value)


def _card_line(card):
    """`name  type  state  $/day (source)  mounts  observed` plus the mismatches."""
    line = "  ".join((
        str(card["name"]),
        str(card["type"]),
        str(card["state"]),
        card["rate_text"],
        _mounts_text(card["mount_flags"]),
        card["observed_text"],
    ))
    for flag in card["mismatch"]:
        line += " MISMATCH %s:%s!=%s" % (flag["product"], flag["observed"], flag["declared"])
    return line


def _mounts_text(flags):
    if not flags:
        return DASH
    parts = []
    for flag in flags:
        if flag["observed"] is not None:
            parts.append("%s@%s" % (flag["product"], flag["observed"]))
        else:
            parts.append("%s@%s(declared)" % (flag["product"], flag["declared"]))
    return ",".join(parts)


def _log_line(row):
    line = "%s %s %s %s %s: %s -> %s" % (
        row["at"], row["kind"], row["actor"], row["card"], row["field"],
        _value_text(row["old"]), _value_text(row["new"]),
    )
    if row["note"]:
        line += " | %s" % row["note"]
    return line


# --- refusals --------------------------------------------------------------------

def _refusal(exc, context, *, json_mode):
    message = str(exc)
    rule = getattr(exc, "rule", "store")
    if json_mode:
        return _failure(message, rule, json_mode=True)

    line = "refused: " + message
    if rule == "wrong_verb":
        field = getattr(exc, "field", None)
        verb = getattr(exc, "verb", None) or "set"
        value = (context.get("values") or {}).get(field)
        line += " | try: hermes ops %s %s %s=%s" % (
            verb, context.get("name") or "<name>", field, "" if value is None else value,
        )
        if verb == "observe":
            line += ' --how "<how you know>"'
    return EXIT_REFUSED, "", line + "\n"


def _failure(message, rule, *, json_mode):
    if json_mode:
        payload = {"ok": False, "exit": EXIT_REFUSED, "error": message, "rule": rule}
        return EXIT_REFUSED, json.dumps(payload) + "\n", ""
    return EXIT_REFUSED, "", "refused: " + message + "\n"
