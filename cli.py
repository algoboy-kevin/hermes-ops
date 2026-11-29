"""CLI for the `ops` plugin: the verb tree of S4, a thin layer over the modules.

Every fact, field rule and number comes from `store`, `model`, `cost`, `views` and
`syncer`; this module only parses argv, opens the store (a throwaway copy under
`--dry-run`), formats the text lines or the ONE JSON object and maps a refusal to
exit 1. `sync` reads clouds, and `start`/`stop` do the same through `lifecycle`,
only through the registered providers: cli.py itself never spawns a process, opens
a socket or talks to a provider CLI. `ssh`/`run`/`tunnel` build one argv and hand
it to the registered ssh runner (spawn.py, reached only through sshreal.py). When
one of those three cannot connect, its failure carries a diagnosis (instance state,
what port 22 allows, this machine's egress address) read through the providers and
egress.py only — a fix command is printed, never run. The remaining four verbs of
S4 are loud stubs that say so and exit 2.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Tuple

try:
    from . import (access, catalog, cloud, cost, egress, lifecycle, model, plan, probe,
                   providers, sshrun, store, syncer, views)
except ImportError:
    import access  # type: ignore[no-redef]
    import catalog  # type: ignore[no-redef]
    import cloud  # type: ignore[no-redef]
    import cost  # type: ignore[no-redef]
    import egress  # type: ignore[no-redef]
    import lifecycle  # type: ignore[no-redef]
    import model  # type: ignore[no-redef]
    import plan  # type: ignore[no-redef]
    import probe  # type: ignore[no-redef]
    import providers  # type: ignore[no-redef]
    import sshrun  # type: ignore[no-redef]
    import store  # type: ignore[no-redef]
    import syncer  # type: ignore[no-redef]
    import views  # type: ignore[no-redef]


CLI_NAME = "ops"
EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
NOT_IMPLEMENTED_EXIT = EXIT_USAGE

STUB_VERBS = (
    "destroy", "create", "deploy", "fetch",
)
#: OPS-10: start and stop act on the provider interface, guarded by a plan id.
LIFECYCLE_VERBS = ("start", "stop")
#: OPS-9: the three verbs that reach a running card's host over ssh.
ACCESS_VERBS = ("ssh", "run", "tunnel")
#: `run` gives one command this long before the ssh session is cut (seconds).
RUN_TIMEOUT_DEFAULT_S = 60
RUN_TIMEOUT_MIN_S = 1
RUN_TIMEOUT_MAX_S = 600
CLOUD_VERBS = ("sync",)
#: OPS-8: check writes observed fields and mounts with actor `check`.
WRITE_VERBS = ("add", "set", "observe", "adopt", "check")
READ_VERBS = ("show", "list", "log", "lint")
VERB_NAMES = (WRITE_VERBS + READ_VERBS + CLOUD_VERBS + LIFECYCLE_VERBS + ACCESS_VERBS
              + ("catalog",))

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
    "  sync [--account A] [--region R] [--provider aws|digitalocean] [--max-age 5m]",
    "      [--apply ID] [--json]",
    "  adopt PROVIDER_ID NAME [--note T] [--dry-run] [--actor A] [--json]",
    "  check NAME [--dry-run] [--actor A] [--json]",
    "  start NAME [--yes] [--plan ID] [--actor A] [--json]",
    "  stop NAME [--yes] [--plan ID] [--actor A] [--json]",
    "  ssh NAME [--print] [--actor A] [--json]",
    "  run NAME [--timeout N] [--actor A] [--json] -- CMD...",
    "  tunnel NAME -L [BIND:]PORT:HOST:PORT [--print] [--actor A] [--json]",
    "  catalog list [--provider P] | show SPEC | set-price SPEC REGION --hour N --source T | refresh --provider digitalocean --account A --spec SLUG[,SLUG...]  [--json]",
    "  destroy create deploy fetch   (not implemented yet)",
    "",
    "write verbs take --dry-run (same checks on a throwaway copy), --actor and --json;",
    "start and stop without --yes store a plan and print it (--yes --plan ID acts);",
    "ssh, run and tunnel open the real store and reach a running card over ssh:",
    "--print prints the exact ssh command instead, and every run is logged;",
    "read verbs and sync take --json.",
)
USAGE = "\n".join(USAGE_LINES) + "\n"

DASH = "-"

#: OPS-6: the provider names in `untracked` map to the two card types of S2.
PROVIDER_TYPES = {"aws": "ec2", "digitalocean": "droplet"}
#: OPS-6: the declared fields a fresh adopted card still needs from the owner.
ADOPT_MISSING_FIELDS = ("purpose", "key_pointer", "running_rate", "stopped_rate")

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
    p_add.add_argument("--spec", default=None, help="Catalog spec: fills type, size and rates")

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

    p_adopt = subs.add_parser("adopt", help="Create a card from an untracked instance")
    p_adopt.add_argument("provider_id", metavar="PROVIDER_ID",
                         help="Provider id from the last sync's untracked list")
    p_adopt.add_argument("name", help="Card name: lowercase, hyphenated, 3-40 chars")
    _write_options(p_adopt, note=True)

    p_check = subs.add_parser("check", help="Probe the host once and record what it sees")
    p_check.add_argument("name", help="Card name")
    _write_options(p_check, note=False)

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

    p_cat = subs.add_parser("catalog", help="Read and write the offline spec catalog")
    cat_subs = p_cat.add_subparsers(dest="catalog_action", metavar="ACTION")
    p_cat_list = cat_subs.add_parser("list", help="One line per spec")
    p_cat_list.add_argument("--provider", default=None)
    p_cat_show = cat_subs.add_parser("show", help="Every field and price of one spec")
    p_cat_show.add_argument("spec")
    p_cat_set = cat_subs.add_parser("set-price", help="Write one price")
    p_cat_set.add_argument("spec")
    p_cat_set.add_argument("region")
    p_cat_set.add_argument("--hour", type=float, default=None)
    p_cat_set.add_argument("--source", default=None)
    p_cat_set.add_argument("--stopped-day", dest="stopped_day", type=float, default=None)
    p_cat_set.add_argument("--provider", choices=("aws", "digitalocean"), default=None)
    p_cat_set.add_argument("--vcpu", type=int, default=None)
    p_cat_set.add_argument("--ram-mb", dest="ram_mb", type=int, default=None)
    p_cat_set.add_argument("--arch", default=None)
    p_cat_ref = cat_subs.add_parser("refresh", help="Read DigitalOcean sizes once")
    p_cat_ref.add_argument("--provider", choices=("aws", "digitalocean"), default=None)
    p_cat_ref.add_argument("--account", default=None)
    p_cat_ref.add_argument("--spec", dest="specs", default=None)
    p_cat_apply = cat_subs.add_parser("apply", help="Fill an existing card from the catalog")
    p_cat_apply.add_argument("name")
    _write_options(p_cat_apply, note=False)
    for p in (p_cat_list, p_cat_show, p_cat_set, p_cat_ref):
        p.add_argument("--json", dest="json_out", action="store_true", default=False)
    p_sync = subs.add_parser("sync", help="Scan the clouds and print a proposal")
    p_sync.add_argument("--account", default=None,
                        help="AWS profile or doctl context to scan (default: all)")
    p_sync.add_argument("--region", default=None, help="Scan only this region")
    p_sync.add_argument("--provider", choices=("aws", "digitalocean"), default=None,
                        help="Scan only this provider")
    p_sync.add_argument("--max-age", dest="max_age", default=None, metavar="5m",
                        help="Skip a fresh scan (30s, 5m, 2h)")
    p_sync.add_argument("--apply", dest="apply_id", default=None, metavar="ID",
                        help="Write the changes of an existing proposal")
    p_sync.add_argument("--json", dest="json_out", action="store_true", default=False,
                        help="Print one JSON object")

    for verb in LIFECYCLE_VERBS:
        p_life = subs.add_parser(verb, help="%s a card through its provider, guarded by a plan"
                                 % verb.capitalize())
        p_life.add_argument("name", help="Card name")
        p_life.add_argument("--yes", dest="yes", action="store_true", default=False,
                            help="Act on the plan id instead of printing one")
        p_life.add_argument("--plan", dest="plan_id", default=None, metavar="ID",
                            help="The plan id a dry run printed (needs --yes)")
        p_life.add_argument("--actor", default=None,
                            help="Who is asking (default: HERMES_OPS_ACTOR, else tty owner/agent)")
        p_life.add_argument("--json", dest="json_out", action="store_true", default=False,
                            help="Print one JSON object")

    p_ssh = subs.add_parser("ssh", help="Open a shell on a card's host")
    p_ssh.add_argument("name", help="Card name")
    _access_options(p_ssh)

    p_run = subs.add_parser("run", help="Run one command on a card's host")
    p_run.add_argument("name", help="Card name")
    p_run.add_argument("--timeout", dest="timeout", type=int, default=RUN_TIMEOUT_DEFAULT_S,
                       metavar="N", help="Seconds the command may take (default 60, 1-600)")
    p_run.add_argument("--actor", default=None,
                       help="Who is running it (default: HERMES_OPS_ACTOR, else tty owner/agent)")
    p_run.add_argument("--json", dest="json_out", action="store_true", default=False,
                       help="Print one JSON object")
    p_run.add_argument("command", nargs=argparse.REMAINDER, metavar="CMD",
                       help="The command, after --")

    p_tunnel = subs.add_parser("tunnel", help="Forward a local port to a card's host")
    p_tunnel.add_argument("name", help="Card name")
    p_tunnel.add_argument("-L", dest="spec", default=None, required=True,
                          metavar="[BIND:]PORT:HOST:PORT",
                          help="The forward, as ssh -L spells it")
    _access_options(p_tunnel)

    for verb in STUB_VERBS:
        p_stub = subs.add_parser(verb, help="NOT IMPLEMENTED in v0.2.0")
        p_stub.add_argument("--json", dest="json_out", action="store_true", default=False,
                            help="Print one JSON object")
        p_stub.add_argument("rest", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)


def _access_options(parser: argparse.ArgumentParser) -> None:
    """The flags `ssh` and `tunnel` share: print, actor and JSON (never --dry-run)."""
    parser.add_argument("--print", dest="print_only", action="store_true", default=False,
                        help="Print the ssh command instead of running it")
    parser.add_argument("--actor", default=None,
                        help="Who is asking (default: HERMES_OPS_ACTOR, else tty owner/agent)")
    parser.add_argument("--json", dest="json_out", action="store_true", default=False,
                        help="Print one JSON object")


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
    if action == "run":
        _hoist_run_options(args)
    json_mode = bool(getattr(args, "json_out", False))
    if action is None:
        return EXIT_OK, USAGE, ""
    if action in STUB_VERBS:
        if json_mode:
            return EXIT_USAGE, json.dumps({
                "ok": False, "exit": EXIT_USAGE, "error": STUB_MESSAGE % action,
            }) + "\n", ""
        return EXIT_USAGE, "", STUB_MESSAGE % action + "\n"

    context = {"name": getattr(args, "name", None), "values": {}, "tty": tty,
               "verb": action}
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
                        json_mode=json_mode, verb=action)


def _run_verb(args, action, context, *, db, now, actor, json_mode):
    if action == "catalog":
        if getattr(args, "catalog_action", None) == "apply":
            return _catalog_apply(args, context, db=db, actor=actor, now=now, json_mode=json_mode)
        return _verb_catalog(args, context, now=now, json_mode=json_mode)
    if (action in WRITE_VERBS or action in CLOUD_VERBS or action in LIFECYCLE_VERBS
            or action in ACCESS_VERBS):
        # sync, start/stop and the access verbs always open the real store: a dry
        # run must persist its proposal, and `run`'s log row is the audit trail.
        dry_run = (False if action in CLOUD_VERBS or action in LIFECYCLE_VERBS
                   or action in ACCESS_VERBS else bool(getattr(args, "dry_run", False)))
        con, cleanup = _open_write_store(db, dry_run=dry_run)
        try:
            handler = {
                "add": _verb_add,
                "set": _verb_set,
                "observe": _verb_observe,
                "adopt": _verb_adopt,
                "check": _verb_check,
                "sync": _verb_sync,
                "start": _verb_start,
                "stop": _verb_stop,
                "ssh": _verb_ssh,
                "run": _verb_run,
                "tunnel": _verb_tunnel,
            }[action]
            if action in CLOUD_VERBS:
                return handler(con, args, context, now=now, json_mode=json_mode)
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

def _verb_catalog(args, context, *, now, json_mode):
    try:
        return catalog.dispatch(args, now=now, json_mode=json_mode)
    except catalog.CatalogError as exc:
        raise model.Refused(exc.rule, str(exc))


def _catalog_apply(args, context, *, db, actor, now, json_mode):
    name = args.name
    dry = bool(getattr(args, "dry_run", False))
    con, cleanup = _open_write_store(db, dry_run=dry)
    try:
        card = store.get_card(con, name)
        if card is None:
            raise model.Refused("unknown_card", "no card named %r" % name, field="name")
        if card["state"] == "destroyed":
            raise model.Refused("state", "card %r is destroyed" % name, field="name")
        spec = card.get("size_slug")
        if not spec:
            raise model.Refused("unknown_spec", "card %r has no size_slug; try: hermes ops catalog list" % name)
        try:
            entry = catalog.load().get(spec)
        except catalog.CatalogError as exc:
            raise model.Refused(exc.rule, str(exc))
        if entry is None:
            raise model.Refused("unknown_spec", "unknown spec %r; try: hermes ops catalog list" % spec)
        declared, observed, how, suffix = catalog.apply_fields(entry, spec, card["region"], card)
        if not declared and not observed:
            if json_mode:
                payload = {"ok": True, "exit": EXIT_OK, "dry_run": dry, "card": name, "changes": [], "filled": []}
                return EXIT_OK, json.dumps(payload) + "\n", ""
            return EXIT_OK, ("(dry run) " if dry else "") + "nothing to fill\n", ""
        mark = _log_mark(con)
        if observed:
            store.observe_card(con, name, observed, how=how, actor=actor, now=now)
        if declared:
            store.set_card(con, name, declared, note=suffix, actor=actor, now=now)
        return _write_result("apply", name, _rows_since(con, name, mark), args=args, now=now, json_mode=json_mode)
    finally:
        cleanup()


def _verb_add(con, args, context, *, actor, now, json_mode):
    fields = {}
    for field, _help in ADD_FIELDS:
        value = getattr(args, field, None)
        if value is not None:
            fields[field] = value
    context["name"] = args.name
    spec_name = getattr(args, "spec", None)
    note, empty_note, observed, how = args.note, None, None, None
    if spec_name:
        try:
            entry = catalog.load().get(spec_name)
        except catalog.CatalogError as exc:
            raise model.Refused(exc.rule, str(exc))
        if entry is None:
            raise model.Refused(
                "unknown_spec", "unknown spec %r; try: hermes ops catalog list" % spec_name)
        card_type = PROVIDER_TYPES.get(entry["provider"])
        if fields.get("type") not in (None, card_type):
            raise model.Refused("enum", "--type disagrees with spec %s" % spec_name)
        fields["type"] = card_type
        fields, observed, how, suffix = catalog.enrich(
            entry, spec_name, fields.get("region"), fields)
        if suffix:
            note = (note + "; " if note else "") + suffix
        else:
            empty_note = "no catalog price for %s: rates left empty" % fields.get("region")
    context["values"] = dict(fields)
    mark = _log_mark(con)
    store.add_card(con, args.name, fields, actor=actor, note=note, now=now)
    if observed:
        store.observe_card(con, args.name, observed, how=how, actor=actor, now=now)
    rows = _rows_since(con, args.name, mark)
    result = _write_result("add", args.name, rows, args=args, now=now, json_mode=json_mode)
    if empty_note:
        if json_mode:
            payload = json.loads(result[1]); payload["note"] = empty_note
            result = (result[0], json.dumps(payload) + "\n", result[2])
        else:
            result = (result[0], result[1] + empty_note + "\n", result[2])
    return result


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


def _card_holding(con, provider_id):
    """The card that already owns this provider id, if any (open or ended row)."""
    row = con.execute(
        "SELECT card FROM incarnation WHERE provider_id = ? ORDER BY card, n LIMIT 1",
        (provider_id,),
    ).fetchone()
    return None if row is None else row[0]


def _adopt_live(card_type, account, region, provider_id):
    """The one read-only describe `adopt` makes (OPS-29): a failed read is no refusal."""

    def skipped(message):
        return ("note: live read skipped (%s): address, launch time and CPU not"
                " recorded" % (message,))

    try:
        kind = providers.provider_kind_for(card_type)
        cloud.ensure_registered(kind)
        live = providers.get(kind).describe(account, region, provider_id)
    except (providers.ProviderError, NotImplementedError) as exc:
        return None, skipped(getattr(exc, "message", str(exc)))
    return (live, None) if live is not None else (None, skipped("instance not found"))


def _verb_adopt(con, args, context, *, actor, now, json_mode):
    """Create one drafted card from the last sync's untracked row.

    The untracked table is the source of truth and is never written: a second sync
    of the scope removes the row once the incarnation makes the instance known.
    `add_card` and `observe_card` each take the write lock themselves; call them in
    order and do not add a third lock around them.
    """
    provider_id = args.provider_id
    context["name"] = args.name
    row = next((entry for entry in store.list_untracked(con)
                if entry["provider_id"] == provider_id), None)
    if row is None:
        raise model.Refused(
            "not_untracked",
            "provider id %r is not in the last sync's untracked list;"
            " try: hermes ops sync" % (provider_id,),
            field="provider_id",
        )
    card_type = PROVIDER_TYPES.get(row["provider"])
    if card_type is None:
        raise model.Refused(
            "unknown_provider",
            "provider %r on untracked id %r is neither aws nor digitalocean;"
            " try: hermes ops sync" % (row["provider"], provider_id),
            field="provider",
        )

    # The untracked row survives until the next sync of its scope, so the same
    # instance can be adopted again under a different name. One instance, one card:
    # when the holder IS the requested name, add_card still refuses `duplicate`.
    holder = _card_holding(con, provider_id)
    if holder is not None and holder != args.name:
        raise model.Refused(
            "already_adopted",
            "provider id %r is already card %r; try: hermes ops show %s"
            % (provider_id, holder, holder),
            field="provider_id",
        )

    fields = {
        "type": card_type,
        "account": row["account"],
        "region": row["region"],
    }
    cat_entry, suffix = None, None
    try:
        cat_entry = catalog.load().get(row["size"])
    except catalog.CatalogError:
        pass                      # W5: a corrupt catalog never breaks adopt
    if cat_entry is not None:
        price = catalog.price_for(cat_entry, row["region"])
        if price and price.get("day") is not None:
            fields["running_rate"] = price["day"]
            fields["rate_source"] = "catalog"
            if price.get("stopped_day") is not None:
                fields["stopped_rate"] = price["stopped_day"]
            suffix = "rates from catalog %s %s %s" % (
                row["size"], row["region"], cat_entry["date"])
    # Coerce before the first write so a malformed row cannot leave a half card.
    observed = {
        "state": model.coerce("state", row["state"]),
        "size_slug": model.coerce("size_slug", row.get("size")),
    }
    # A stopped instance would need drafted -> stopped, which the state machine
    # forbids. Refuse before add_card so a refusal never leaves a half card.
    model.check_transition("drafted", observed["state"])
    # One read-only describe, after every refusal and before the first write (OPS-29):
    # the facts land in the same observation that records state and size. A failed or
    # empty read never fails the adopt; it only leaves the facts unrecorded.
    live, live_note = _adopt_live(card_type, row["account"], row["region"], provider_id)
    recorded, proposed = {}, []
    if live is not None:
        for field, value in (("address", live.address), ("launched_at", live.launched_at),
                             ("cpu_count", live.cpu_count), ("ram_mb", live.ram_mb),
                             ("storage_gb", live.storage_gb)):
            if value is not None:
                # Coerced here: a malformed fact must refuse BEFORE add_card writes.
                recorded[field] = model.coerce(field, value)
        observed.update(recorded)
        for field, value in (("purpose", live.purpose), ("key_pointer", live.key_name)):
            if value:
                fields[field] = value
                proposed.append(field)
    context["values"] = dict(fields)
    how = "adopt %s" % provider_id

    try:
        note = args.note
        if suffix:
            note = (note + "; " if note else "") + suffix
        if proposed:
            note = ((note + "; " if note else "")
                    + "proposed from the cloud: " + ", ".join(proposed))
        store.add_card(con, args.name, fields, actor=actor, note=note, now=now)
    except model.Refused as exc:
        if exc.rule == "duplicate":
            # add_card raises this under the write lock; keep its rule and name,
            # and add the command that shows the card already using the name.
            raise model.Refused(
                "duplicate", "%s; try: hermes ops show %s" % (exc, args.name),
                field="name",
            )
        raise
    store.observe_card(con, args.name, observed, how=how, incarnation=provider_id,
                       started_at=(live.launched_at if live is not None else None),
                       actor=actor, now=now)

    card = store.get_card(con, args.name)
    if card is None:  # add_card just created it; this is a defensive guard
        raise model.Refused("unknown_card", "adopt did not create %r" % (args.name,),
                            field="name")
    if cat_entry is not None:
        extra = {field: cat_entry[key] for field, key in (
            ("cpu_count", "vcpu"), ("ram_mb", "ram_mb"), ("storage_gb", "disk_gb"))
            if card.get(field) is None and cat_entry.get(key) is not None}
        if extra:
            store.observe_card(con, args.name, extra,
                               how="catalog:%s@%s" % (row["size"], cat_entry["date"]),
                               actor=actor, now=now)
    seen = {
        "state": card["state"],
        "size_slug": card["size_slug"],
        "incarnation": provider_id,
    }
    seen.update(recorded)
    missing = [field for field in ADOPT_MISSING_FIELDS if card.get(field) is None]
    dry_run = bool(getattr(args, "dry_run", False))

    if json_mode:
        payload = {
            "ok": True,
            "exit": EXIT_OK,
            "dry_run": dry_run,
            "card": args.name,
            "created": True,
            "observed": seen,
            "missing": missing,
        }
        return EXIT_OK, json.dumps(payload) + "\n", (live_note + "\n" if live_note else "")

    prefix = "(dry run) " if dry_run else ""
    lines = [
        prefix + "adopt %s: created (drafted)" % args.name,
        prefix + "observed  state=%s  size=%s  incarnation=%s" % (
            _value_text(seen["state"]), _value_text(seen["size_slug"]),
            _value_text(seen["incarnation"]),
        ),
    ]
    if recorded:
        lines.append(prefix + "recorded  " + " ".join(
            "%s=%s" % (field, _value_text(value)) for field, value in recorded.items()))
    lines += [prefix + "missing  " + field for field in (missing or ["none"])]
    lines.append(prefix + "next: hermes ops set %s FIELD=VALUE ..." % args.name)
    return EXIT_OK, "\n".join(lines) + "\n", (live_note + "\n" if live_note else "")


# --- check: one probe, fixed whitelist, actor `check` (OPS-8) ---------------------

#: The how text every `check` observation is stored with.
CHECK_HOW = "check %s over ssh"
#: The probe's own deadline: one ssh call, a remote `find` already cut at 25 s.
CHECK_TIMEOUT_S = 60


def _verb_check(con, args, context, *, actor, now, json_mode):
    """Probe NAME's host once and write what the whitelist showed.

    The actor is always `check`: the probe is a machine reading a machine, whoever
    typed the command. `--dry-run` still runs the probe (it is read-only) on a
    throwaway copy of the store, so only the throwaway receives the writes.
    """
    name = args.name
    context["name"] = name
    card = store.get_card(con, name)
    if card is None:
        raise model.Refused(
            "unknown_card",
            "no card named %r; try: hermes ops show %s" % (name, name),
            field="name",
        )
    if card["state"] != "running":
        raise model.Refused(
            "state",
            "%s is %s; check probes a running card; try: hermes ops show %s"
            % (name, card["state"], name),
            field="state",
        )
    if not card["address"]:
        raise model.Refused(
            "no_address",
            '%s has no address; try: hermes ops observe %s address=<ip>'
            ' --how "<how you know>"' % (name, name),
            field="address",
        )

    products = sorted({mount["product"] for mount in store.get_mounts(con, name)})
    target = probe.target_for(card)
    script = probe.build_script(card, products)
    runner = sshrun.get_runner()
    try:
        result = runner.run(target, script, timeout=CHECK_TIMEOUT_S)
    except sshrun.SshError as exc:
        raise model.Refused(
            "ssh",
            "ssh %s: %s | try: %s" % (exc.kind, exc.message, sshrun.ssh_print(target)),
            field="address",
        )
    if result.rc == 255:
        detail = "ssh exited rc 255"
        tail = (result.stderr or "").strip().splitlines()
        if tail:
            detail += ": " + tail[-1]
        raise model.Refused(
            "ssh", "%s | try: %s" % (detail, sshrun.ssh_print(target)), field="address",
        )
    if result.rc != 0:
        raise model.Refused(
            "probe", "probe exited rc %d on %s" % (result.rc, name), field="address",
        )

    probed = probe.parse(result.stdout, card, products)
    how = CHECK_HOW % name
    mark = _log_mark(con)
    store.observe_card(con, name, probed.fields, how=how, mounts=probed.mounts,
                       actor="check", now=now)
    rows = _rows_since(con, name, mark)
    return _check_result(name, rows, probed, args=args, json_mode=json_mode)


def _check_result(name, rows, probed, *, args, json_mode):
    """The changed-field lines, then the liveness line and one line per UNKNOWN."""
    code, out, err = _write_result("check", name, rows, args=args, now=None,
                                   json_mode=json_mode)
    verdict = probed.liveness
    if json_mode:
        payload = json.loads(out)
        payload["probe"] = {
            "fields": dict(probed.fields),
            "mounts": dict(probed.mounts),
            "liveness": verdict["liveness"],
            "unknown": [{"key": key, "reason": reason} for key, reason in probed.unknown],
        }
        return code, json.dumps(payload) + "\n", err

    prefix = "(dry run) " if bool(getattr(args, "dry_run", False)) else ""
    process = verdict["process_alive"] or DASH
    age = verdict["newest_file_age_s"]
    free = verdict["watch_free_gb"]
    lines = out.splitlines()
    lines.append(prefix + "liveness: %s (process %s, newest file %s, free %s)" % (
        verdict["liveness"], process,
        "%ss ago" % age if age is not None else DASH,
        "%sGB" % free if free is not None else DASH,
    ))
    for key, reason in probed.unknown:
        lines.append(prefix + "UNKNOWN  %s: %s" % (key, reason))
    return code, "\n".join(lines) + "\n", err


# --- access: ssh, run and tunnel reach a running card (OPS-9) ---------------------
#
# The connection comes from the card (the route wins over the address), the card
# must be running, and a stale observation is re-read once through the provider
# before the command is built. `run` writes its log row BEFORE the connection:
# an attempted command is a logged command, and the row outlives a failed one.

#: The one form a `-L` may take, and the command that shows how to spell it.
TUNNEL_SPEC_HINT = (
    "tunnel needs -L [BIND:]PORT:HOST:PORT; try: hermes ops tunnel %s -L 8080:localhost:80"
)
NO_TTY_HINT = "ssh needs a terminal; try: hermes ops ssh %s --print"


def _verb_ssh(con, args, context, *, actor, now, json_mode):
    return _verb_access(con, "ssh", args, context, actor=actor, now=now,
                        json_mode=json_mode)


def _verb_run(con, args, context, *, actor, now, json_mode):
    return _verb_access(con, "run", args, context, actor=actor, now=now,
                        json_mode=json_mode)


def _verb_tunnel(con, args, context, *, actor, now, json_mode):
    return _verb_access(con, "tunnel", args, context, actor=actor, now=now,
                        json_mode=json_mode)


def _verb_access(con, verb, args, context, *, actor, now, json_mode):
    """The one path all three verbs take: checks, refresh, then print or connect."""
    name = args.name
    context["name"] = name
    card = _access_card(con, verb, name)

    forwards = ()
    if verb == "tunnel":
        if not access.valid_spec(getattr(args, "spec", None)):
            raise model.Refused("spec", TUNNEL_SPEC_HINT % name, field="spec")
        forwards = (args.spec,)
    command = None
    timeout = None
    if verb == "run":
        command = _access_command(args)
        timeout = _access_timeout(args)

    if not (card["route"] or card["address"]):
        raise model.Refused(
            "no_address",
            '%s has no address; try: hermes ops observe %s address=<ip>'
            ' --how "<how you know>"' % (name, name),
            field="address",
        )
    card, note = _access_refresh(con, verb, card, actor=actor, now=now)
    target = probe.target_for(card)

    if verb == "run":
        return _run_remote(con, card, target, command, timeout, actor=actor, now=now,
                           json_mode=json_mode, note=note)

    tty = verb == "ssh"
    print_only = bool(getattr(args, "print_only", False))
    if verb == "ssh" and not print_only and not context.get("tty"):
        raise model.Refused("no_tty", NO_TTY_HINT % name, field="tty")
    argv = sshrun.ssh_argv(target, None, tty=tty, forwards=forwards, accept_new=True)
    if print_only:
        if json_mode:
            return EXIT_OK, json.dumps({
                "ok": True, "exit": EXIT_OK, "card": name, "verb": verb, "argv": argv,
            }) + "\n", note
        return EXIT_OK, sshrun.ssh_print(target, None, tty=tty, forwards=forwards,
                                        accept_new=True) + "\n", note

    try:
        rc = sshrun.get_runner().interactive(argv)
    except sshrun.SshError as exc:
        message = "ssh %s: %s | try: %s" % (
            exc.kind, exc.message,
            sshrun.ssh_print(target, None, tty=tty, forwards=forwards, accept_new=True),
        )
        raise model.Refused(
            "ssh", "\n".join([message] + _diagnose_connection(con, card)),
            field="address",
        )
    if rc == 255:
        # R33: the hand-over failed to connect; the diagnosis goes to stderr, one
        # line each, and rides in the JSON payload when --json asked for one.
        found = _diagnose_connection(con, card)
        if json_mode:
            return rc, json.dumps({
                "ok": rc == 0, "exit": rc, "card": name, "verb": verb, "argv": argv,
                "diagnosis": found,
            }) + "\n", note
        return rc, "", note + "\n".join(found) + "\n"
    if json_mode:
        return rc, json.dumps({
            "ok": rc == 0, "exit": rc, "card": name, "verb": verb, "argv": argv,
        }) + "\n", note
    return rc, "", note


def _access_card(con, verb, name):
    """a) the card exists, b) `run` is allowed on it, c) it is running."""
    card = store.get_card(con, name)
    if card is None:
        raise model.Refused("unknown_card", "no card named %r" % (name,), field="name")
    if verb == "run" and str(card.get("allow_run") or "").strip().lower() == "no":
        raise model.Refused(
            "allow_run",
            "%s has allow_run=no; try: hermes ops set %s allow_run=yes" % (name, name),
            field="allow_run",
        )
    if card["state"] != "running":
        raise model.Refused(
            "state",
            "%s is %s; %s needs running; try: hermes ops show %s"
            % (name, card["state"], verb, name),
            field="state",
        )
    return card


def _access_command(args):
    """The remote command string: one argv element as typed, several shlex-joined."""
    parts = list(getattr(args, "command", None) or [])
    if parts and parts[0] == "--":
        parts = parts[1:]
    if not parts:
        raise model.Refused(
            "usage", "run needs a command; try: hermes ops run %s -- CMD" % (args.name,),
            field="command",
        )
    return access.join_command(parts)


def _access_timeout(args):
    value = getattr(args, "timeout", None)
    if not isinstance(value, int) or not (
        RUN_TIMEOUT_MIN_S <= value <= RUN_TIMEOUT_MAX_S
    ):
        raise model.Refused(
            "timeout",
            "--timeout must be between %d and %d seconds: %r"
            % (RUN_TIMEOUT_MIN_S, RUN_TIMEOUT_MAX_S, value),
            field="timeout",
        )
    return value


def _access_refresh(con, verb, card, *, actor, now):
    """Best effort: re-read a stale card's instance; never blocks the verb.

    Answers (card, note): the card re-read from the store after a successful
    refresh, and the ONE stderr line to print when the read could not happen. A
    fresh card makes no provider call at all.
    """
    if not access.stale(card.get("last_observed_at"), now):
        return card, ""
    name = card["name"]
    how = "%s refresh" % verb
    provider_id = _open_instance_id(con, name)
    reason = None
    if provider_id is None:
        reason = "%s has no instance id" % name
    else:
        try:
            kind, impl = _provider_for(card)
            live = impl.describe(card["account"], card["region"], provider_id)
        except model.Refused as exc:            # no implementation registered at all
            reason = str(exc)
        except NotImplementedError:              # the real providers until OPS-24
            reason = "the %s provider cannot describe yet (OPS-24)" % (
                providers.provider_kind_for(card["type"]),)
        except providers.ProviderError as exc:
            reason = _unknown_text(exc)
        else:
            if live is None:
                reason = "provider id %s is not in %s/%s" % (
                    provider_id, card["account"], card["region"])
            else:
                _require_no_drift(card, live)   # a refusal, not a refresh failure
                fields = {}
                if live.address is not None and live.address != card["address"]:
                    fields["address"] = live.address
                store.observe_card(con, name, fields, how=how, actor=actor, now=now)
                return store.get_card(con, name), ""
    return card, "note: address not refreshed (%s)\n" % (reason,)


def _open_instance_id(con, name):
    """The provider id of the card's open incarnation, or None (never a refusal)."""
    for row in store.get_incarnations(con, name):
        if row["ended_at"] is None:
            return row["provider_id"]
    return None


def _run_remote(con, card, target, command, timeout, *, actor, now, json_mode, note):
    """Log the attempt, run it once, and hand the remote rc back unchanged."""
    name = card["name"]
    printed = sshrun.ssh_print(target, accept_new=True)
    store.log_run(con, name, command, actor=actor, now=now)
    try:
        result = sshrun.get_runner().run(target, command, timeout=timeout)
    except sshrun.SshError as exc:
        raise model.Refused(
            "ssh",
            "\n".join(["ssh %s: %s | try: %s" % (exc.kind, exc.message, printed)]
                      + _diagnose_connection(con, card)),
            field="address",
        )
    if result.rc == 255:
        if access.is_host_key_change(result.stderr or ""):
            raise model.Refused(
                "host_key",
                "the host key of %s changed; if the instance was replaced, run:"
                " ssh-keygen -R %s | try: ssh-keygen -R %s"
                % (target.host, target.host, target.host),
                field="address",
            )
        detail = "ssh exited rc 255"
        tail = (result.stderr or "").strip().splitlines()
        if tail:
            detail += ": " + tail[-1]
        raise model.Refused(
            "ssh", "\n".join(["%s | try: %s" % (detail, printed)]
                             + _diagnose_connection(con, card)),
            field="address",
        )
    if json_mode:
        payload = {
            "ok": True, "exit": result.rc, "card": name, "command": command,
            "rc": result.rc, "stdout": result.stdout, "stderr": result.stderr,
        }
        return result.rc, json.dumps(payload) + "\n", note
    return result.rc, result.stdout, note + (result.stderr or "")


def _diagnosis_error(exc):
    """A provider failure as the text after `UNKNOWN <call>:` (the call is named by the line)."""
    return exc.message + (" (denied)" if exc.denied else "")


def _diagnose_connection(con, card):
    """Why a connection failed, as lines (R33): reads only, never raises, writes nothing.

    The only provider calls are `describe` (the instance state) and, on an AWS card,
    `ingress_sources` (what port 22 allows); the operator's own address comes from
    `egress`. Nothing here stores a row, observes the card or logs a run, and the fix
    command the lines may carry is printed, never run.
    """
    name = card["name"]
    provider_id = _open_instance_id(con, name)
    if provider_id is None:
        return ["diagnosis  UNKNOWN describe: %s has no instance id" % (name,)]

    kind = account = region = None
    state = ingress = None
    state_error = ingress_error = egress_error = None
    impl = None
    try:
        kind = providers.provider_kind_for(card["type"])
        account, region = card["account"], card["region"]
        _kind, impl = _provider_for(card)
    except (ValueError, model.Refused) as exc:
        state_error = str(exc)
    if impl is not None:
        try:
            live = impl.describe(account, region, provider_id)
        except NotImplementedError:                   # the real providers until OPS-24
            state_error = "not available yet (OPS-24)"
        except providers.ProviderError as exc:
            state_error = _diagnosis_error(exc)
        except Exception as exc:                      # a diagnosis never raises
            state_error = str(exc)
        else:
            if live is None:
                state_error = "not found in %s/%s" % (account, region)
            else:
                state = live.state
        if kind == "aws":
            try:
                ingress = impl.ingress_sources(account, region, provider_id)
            except NotImplementedError:               # the real providers until OPS-24
                ingress_error = "not available yet (OPS-24)"
            except providers.ProviderError as exc:
                ingress_error = _diagnosis_error(exc)
            except Exception as exc:                  # a diagnosis never raises
                ingress_error = str(exc)

    egress_address = None
    try:
        egress_address = egress.get_source().address()
    except NotImplementedError:
        egress_error = "not available yet"
    except Exception as exc:
        egress_error = str(exc)

    try:
        return access.diagnose(
            kind=kind, account=account, region=region, provider_id=provider_id,
            state=state, state_error=state_error, ingress=ingress,
            ingress_error=ingress_error, egress=egress_address,
            egress_error=egress_error,
        )
    except Exception as exc:                          # a diagnosis never raises
        return ["diagnosis  UNKNOWN internal: %s" % (exc,)]


def _hoist_run_options(args):
    """Lift `run`'s own options out of the REMAINDER command.

    argparse stops at NAME once `command` is a REMAINDER, so `run NAME --timeout 30
    -- CMD` would otherwise send `--timeout 30` to the host. Only the tokens before
    the first `--` are looked at, so the command keeps its own flags.
    """
    parts = list(getattr(args, "command", None) or [])
    kept = []
    index = 0
    while index < len(parts):
        token = parts[index]
        if token == "--":
            kept.extend(parts[index:])
            break
        following = parts[index + 1] if index + 1 < len(parts) else None
        key, sep, value = token.partition("=")
        if token == "--json":
            args.json_out = True
            index += 1
            continue
        if sep and key in ("--timeout", "--actor"):
            index += 1
        elif token in ("--timeout", "--actor") and following is not None:
            key, value = token, following
            index += 2
        else:
            kept.extend(parts[index:])  # the command starts here: its flags are its own
            break
        if key == "--timeout":
            try:
                args.timeout = int(value)
            except (TypeError, ValueError):
                args.timeout = None     # the range check in _access_timeout refuses it
        else:
            args.actor = value
    args.command = kept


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


# --- sync: one proposal, one apply, no process in this module --------------------

def _verb_sync(con, args, context, *, now, json_mode):
    proposal_id = getattr(args, "apply_id", None)
    max_age_text = getattr(args, "max_age", None)
    if proposal_id and max_age_text:
        raise model.Refused(
            "usage", "--apply and --max-age cannot be combined; pick one", field="max_age",
        )
    if proposal_id:
        return _apply_proposal(con, proposal_id, now=now, json_mode=json_mode)

    max_age = syncer.parse_max_age(max_age_text) if max_age_text else None
    if max_age is not None:
        age = _fresh_age(con, args, max_age, now)
        if age is not None:
            if json_mode:
                return EXIT_OK, json.dumps({
                    "ok": True, "exit": EXIT_OK, "fresh": True, "age_s": age,
                }) + "\n", ""
            return EXIT_OK, "fresh (%s ago), nothing to do\n" % syncer.age_label(age), ""

    targets = syncer.select_targets(con, account=args.account, provider=args.provider)
    reading = syncer.read_clouds(con, targets, region=args.region)
    changes, _matched = syncer.build_changes(con, reading)
    changes = syncer.sort_changes(changes)
    new_id = syncer.changes_id(changes)
    body = syncer.body_of(reading, changes, targets, args.region)
    stored = store.put_proposal(con, "sync", body, proposal_id=new_id, now=now)
    for scope in reading.scopes:
        if scope.error is None:
            store.put_sync_run(con, scope.account, scope.region, proposal_id=new_id,
                               calls=scope.calls, denied=scope.denied, now=now)
    return _proposal_result(new_id, stored, body, json_mode=json_mode)


def _fresh_age(con, args, max_age, now):
    """The oldest recorded sync age when every selected scope is younger."""
    targets = syncer.select_targets(con, account=args.account, provider=args.provider)
    rows = store.get_sync_runs(con)
    ages = []
    for target in targets:
        scoped = [
            row for row in rows if row["account"] == target.account
            and (args.region is None or row["region"] == args.region)
        ]
        if not scoped:
            return None
        ages.extend(
            int((plan.parse_utc(now) - plan.parse_utc(row["at"])).total_seconds())
            for row in scoped
        )
    oldest = max(ages) if ages else None
    if oldest is None or oldest >= max_age:      # younger only: equality is not fresh
        return None
    return oldest


def _apply_proposal(con, proposal_id, now, *, json_mode):
    proposal = store.get_proposal(con, proposal_id)
    if proposal is None:
        raise model.Refused(
            "unknown_proposal", "no proposal %r; run the dry run again" % (proposal_id,),
            field="proposal",
        )
    if plan.is_expired(proposal["expires_at"], now):
        raise model.Refused(
            "expired",
            "proposal %s expired at %s; read a fresh one"
            % (proposal_id, proposal["expires_at"]),
            field="proposal",
        )

    body = proposal["body"]
    targets = [
        syncer.Target(row["provider"], row["account"]) for row in body.get("targets", [])
    ]
    if not targets:
        targets = syncer.select_targets(con)
    reading = syncer.read_clouds(con, targets, region=body.get("region"))
    changes, matched = syncer.build_changes(con, reading)
    changes = syncer.sort_changes(changes)
    new_id = syncer.changes_id(changes)

    if new_id != proposal_id:
        fresh_body = syncer.body_of(reading, changes, targets, body.get("region"))
        store.put_proposal(con, "sync", fresh_body, proposal_id=new_id, now=now)
        error = ("the cloud changed since proposal %s | try: hermes ops sync --apply %s"
                 % (proposal_id, new_id))
        stderr = "" if json_mode else "refused: %s\n" % (error,)
        stored = store.get_proposal(con, new_id)
        if json_mode:
            payload = {
                "ok": False, "exit": EXIT_REFUSED, "rule": "changed", "error": error,
                "proposal": _proposal_payload(new_id, stored, fresh_body),
            }
            return EXIT_REFUSED, json.dumps(payload) + "\n", stderr
        return EXIT_REFUSED, _proposal_text(new_id, stored, fresh_body), stderr

    if proposal["applied_at"] is not None:
        if json_mode:
            return EXIT_OK, json.dumps({
                "ok": True, "exit": EXIT_OK, "applied": proposal_id, "already_applied": True,
            }) + "\n", ""
        return EXIT_OK, "already applied\n", ""

    written = store.apply_sync(
        con, proposal_id, changes, matched, body.get("scopes", []), now=now,
    )
    if json_mode:
        return EXIT_OK, json.dumps({
            "ok": True, "exit": EXIT_OK, "applied": proposal_id, "written": written,
        }) + "\n", ""
    return EXIT_OK, (
        "sync applied %s: %d observe, %d new-incarnation written;"
        " %d untracked, %d drift stored\n"
        % (proposal_id, written["observe"], written["new_incarnation"],
           written["untracked"], written["drift"])
    ), ""


def _proposal_payload(proposal_id, stored, body) -> dict:
    return {
        "id": proposal_id,
        "expires_at": stored["expires_at"],
        "calls": body["calls"],
        "denied": body["denied"],
        "scopes": body["scopes"],
        "changes": body["changes"],
    }


def _proposal_result(proposal_id, stored, body, *, json_mode):
    if json_mode:
        payload = {
            "ok": True, "exit": EXIT_OK, "fresh": False,
            "proposal": _proposal_payload(proposal_id, stored, body),
        }
        return EXIT_OK, json.dumps(payload) + "\n", ""
    return EXIT_OK, _proposal_text(proposal_id, stored, body), ""


def _proposal_text(proposal_id, stored, body) -> str:
    lines = [
        "sync proposal %s  (%d scans, %d calls, %d denied)"
        % (proposal_id, len(body["scopes"]), body["calls"], body["denied"])
    ]
    if not body["changes"]:
        lines.append("no changes")
    for change in body["changes"]:
        kind = change["kind"]
        scope = "%s %s/%s" % (
            change["provider"], _value_text(change["account"]),
            _value_text(change.get("region")),
        )
        if kind == "observe":
            lines.append("observe  %s  %s: %s -> %s" % (
                _value_text(change["card"]), change["field"],
                _value_text(change["old"]), _value_text(change["new"]),
            ))
        elif kind == "new-incarnation":
            lines.append("new-incarnation  %s  %s -> %s" % (
                _value_text(change["card"]), _value_text(change["old"]),
                _value_text(change["new"]),
            ))
        elif kind == "drift":
            lines.append("drift  %s  %s: card %s, cloud %s" % (
                _value_text(change["card"]), change["field"],
                _value_text(change["old"]), _value_text(change["new"]),
            ))
        elif kind == "untracked":
            lines.append("untracked  %s %s  %s %s" % (
                scope, _value_text(change["provider_id"]),
                _value_text(change.get("size")), _value_text(change["new"]),
            ))
        elif kind == "unknown":
            lines.append("UNKNOWN  %s %s: %s" % (
                scope, change["field"], _value_text(change.get("detail")),
            ))
    lines.append("apply: hermes ops sync --apply %s  (valid until %s)"
                 % (proposal_id, stored["expires_at"]))
    return "\n".join(lines) + "\n"


# --- lifecycle: start and stop, guarded by a plan id (OPS-10) ---------------------
#
# A dry run re-reads the live state, prints the plan and stores it as a proposal;
# `--yes --plan ID` acts only on an unexpired plan of the same verb and card whose
# fresh live read still matches. Every refusal below writes nothing.

def _verb_start(con, args, context, *, actor, now, json_mode):
    return _verb_lifecycle(con, "start", args, context, actor=actor, now=now,
                           json_mode=json_mode)


def _verb_stop(con, args, context, *, actor, now, json_mode):
    return _verb_lifecycle(con, "stop", args, context, actor=actor, now=now,
                           json_mode=json_mode)


def _verb_lifecycle(con, verb, args, context, *, actor, now, json_mode):
    name = args.name
    context["name"] = name
    plan_id = getattr(args, "plan_id", None)
    yes = bool(getattr(args, "yes", False))
    if yes and not plan_id:
        raise model.Refused(
            "plan_required", "--yes needs --plan ID; try: hermes ops %s %s" % (verb, name),
            field="plan",
        )
    if plan_id and not yes:
        raise model.Refused(
            "usage", "--plan needs --yes; drop --plan to get a plan", field="plan",
        )

    card = _lifecycle_card(con, verb, name)
    provider_id = _open_provider_id(con, name)

    if plan_id:
        proposal = store.get_proposal(con, plan_id)
        if proposal is None:
            raise model.Refused(
                "unknown_proposal",
                "no proposal %r; run the dry run again; try: hermes ops %s %s"
                % (plan_id, verb, name),
                field="proposal",
            )
        body = lifecycle.check_plan(proposal, verb, name, now=now)

    kind, impl = _provider_for(card)
    live = _live_instance(kind, impl, card, provider_id)
    _require_no_drift(card, live)

    if not plan_id:
        return _lifecycle_plan(con, verb, name, card, kind, live, now=now,
                               json_mode=json_mode)

    _require_unchanged(body, card, live, plan_id, verb, name)
    _call_provider(impl, verb, card, provider_id)
    store.mark_proposal_applied(con, plan_id, now=now)
    return _lifecycle_confirm(con, verb, plan_id, card, impl, provider_id, now=now,
                              actor=actor, json_mode=json_mode)


def _lifecycle_card(con, verb, name):
    """The card exists and its state is the one the verb leaves behind."""
    card = store.get_card(con, name)
    if card is None:
        raise model.Refused("unknown_card", "no card named %r" % (name,), field="name")
    required = lifecycle.REQUIRED_STATE[verb]
    if card["state"] != required:
        raise model.Refused(
            "state",
            "%s is %s; %s needs %s; try: hermes ops show %s"
            % (name, card["state"], verb, required, name),
            field="state",
        )
    return card


def _open_provider_id(con, name):
    """The provider id of the card's open incarnation, or a refusal naming how to get one."""
    for row in store.get_incarnations(con, name):
        if row["ended_at"] is None:
            return row["provider_id"]
    raise model.Refused(
        "no_instance",
        "%s has no instance id; try: hermes ops adopt ID %s"
        " or hermes ops observe %s ... --incarnation ID" % (name, name, name),
        field="incarnation",
    )


def _provider_for(card):
    """The registered implementation of the card's provider kind (real one if none)."""
    kind = providers.provider_kind_for(card["type"])
    cloud.ensure_registered(kind)
    try:
        return kind, providers.get(kind)
    except providers.ProviderError as exc:
        raise model.Refused("provider", _unknown_text(exc), field="provider")


def _unknown_text(exc):
    text = "UNKNOWN %s: %s" % (exc.call, exc.message)
    return text + " (denied)" if exc.denied else text


def _live_instance(kind, impl, card, provider_id):
    """One describe: the only provider read a dry run makes (OPS-24: not built yet)."""
    try:
        live = impl.describe(card["account"], card["region"], provider_id)
    except NotImplementedError:
        raise model.Refused(
            "provider", "the real %s provider cannot describe yet (OPS-24)" % (kind,),
            field="provider",
        )
    except providers.ProviderError as exc:
        raise model.Refused("provider", _unknown_text(exc), field="provider")
    if live is None:
        raise model.Refused(
            "not_found",
            "provider id %s is not in %s/%s; try: hermes ops sync"
            % (provider_id, card["account"], card["region"]),
            field="provider",
        )
    return live


def _require_no_drift(card, live):
    """A live read that contradicts the card, or is in flux, is drift: never auto-resolved."""
    if live.state != card["state"] or live.state in ("transitioning", "destroyed"):
        raise model.Refused(
            "drift",
            "%s is recorded %s but the provider reports %s; try: hermes ops sync"
            % (card["name"], card["state"], live.state),
            field="state",
        )


def _lifecycle_plan(con, verb, name, card, kind, live, *, now, json_mode):
    """Store the plan of a dry run and print it; nothing else is written."""
    body = lifecycle.build_plan_body(
        verb=verb, card=card, provider=kind, instance=live,
        registry_state=card["state"], mounts=store.get_mounts(con, name),
    )
    plan_id = plan.plan_id(verb, name, provider_id=live.provider_id, state=live.state,
                           created_at=now)
    stored = store.put_proposal(con, verb, body, proposal_id=plan_id, now=now)
    if json_mode:
        payload = {"ok": True, "exit": EXIT_OK, "dry_run": True,
                   "plan": _plan_payload(plan_id, verb, stored)}
        return EXIT_OK, json.dumps(payload) + "\n", ""
    return EXIT_OK, _plan_text(verb, name, plan_id, stored), ""


def _plan_payload(plan_id, verb, stored) -> dict:
    payload = {"id": plan_id, "verb": verb, "expires_at": stored["expires_at"]}
    payload.update(stored["body"])
    return payload


def _plan_text(verb, name, plan_id, stored) -> str:
    body = stored["body"]
    lines = [
        "%s %s: plan %s  (valid until %s)" % (verb, name, plan_id, stored["expires_at"]),
        "target  %s %s/%s %s %s" % (
            body["provider"], body["account"], body["region"], body["provider_id"],
            _value_text(body["name"]),
        ),
        "state  %s" % body["live_state"],
        "billing  %s" % body["billing"],
    ]
    for mount in body["mounts"]:
        lines.append("mount  %s  %s  %s" % (
            mount["product"], _value_text(mount["build_tag"]), mount["source"],
        ))
    for service in body["services"]:
        lines.append("service  %s" % service)
    lines.append("apply: hermes ops %s %s --yes --plan %s" % (verb, name, plan_id))
    return "\n".join(lines) + "\n"


def _require_unchanged(body, card, live, plan_id, verb, name):
    """The fresh read must still be the instance the plan was taken against."""
    if (live.provider_id != body.get("provider_id")
            or live.state != body.get("live_state")
            or card["state"] != body.get("registry_state")):
        raise model.Refused(
            "changed",
            "the instance changed since plan %s; try: hermes ops %s %s"
            % (plan_id, verb, name),
            field="plan",
        )


def _call_provider(impl, verb, card, provider_id):
    """The one write call of the verb; a failure refuses and leaves the plan unused."""
    call = impl.stop if verb == "stop" else impl.start
    try:
        call(card["account"], card["region"], provider_id)
    except providers.ProviderError as exc:
        raise model.Refused("provider", _unknown_text(exc), field="provider")


def _lifecycle_confirm(con, verb, plan_id, card, impl, provider_id, *, now, actor,
                       json_mode):
    """Read the instance back to the target state, record it, and print the result."""
    target = lifecycle.TARGET_STATE[verb]
    live, reached = lifecycle.wait_for(impl, card, provider_id, target)
    if not reached:
        state = live.state if live is not None else card["state"]
        raise model.Refused(
            "unconfirmed",
            "%s is still %s after %d reads; plan %s was used; try: hermes ops sync"
            % (card["name"], state, lifecycle.READS, plan_id),
            field="state",
        )
    address = None
    fields = {"state": target}
    if verb == "start" and live.address is not None:
        address = live.address
        fields["address"] = address
    store.observe_card(con, card["name"], fields, how="%s %s" % (verb, plan_id),
                       actor=actor, now=now)
    if json_mode:
        payload = {
            "ok": True, "exit": EXIT_OK, "dry_run": False, "card": card["name"],
            "verb": verb, "state": target, "address": address, "plan": plan_id,
        }
        return EXIT_OK, json.dumps(payload) + "\n", ""
    lines = ["%s %s: %s" % (verb, card["name"], target)]
    if address is not None:
        lines.append("address  %s" % address)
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
    runs = store.get_sync_runs(con)
    scanned = syncer.scanned_accounts(con)
    runs = [row for row in runs if row["account"] in scanned]
    sync_info = None
    if runs:
        oldest = max(
            int((plan.parse_utc(now) - plan.parse_utc(row["at"])).total_seconds())
            for row in runs
        )
        sync_info = {
            "oldest_age_s": oldest, "scopes": len(runs),
            "drift": len(store.list_drift(con)),
            "untracked": len(store.list_untracked(con, hide_known=True)),
        }
    if json_mode:
        data = dict(payload)
        data["fleet_dollars_per_day"] = payload["summary"]["dollars_per_day"]
        data["unpriced"] = payload["summary"]["unpriced"]
        data["cards_total"] = payload["summary"]["cards_total"]
        if sync_info is not None:
            data["sync"] = sync_info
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
    if sync_info is not None:
        lines.append("sync: oldest %s ago, drift %d, untracked %d" % (
            syncer.age_label(sync_info["oldest_age_s"]),
            sync_info["drift"], sync_info["untracked"],
        ))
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

#: OPS-27 (ruling 10): the ONE `try:` clause a refusal that has none gets, by its
#: rule. Each template names the command that fixes or explains the refusal
#: (ruling 2): `{name}` is the real card name when the refusal knows it, `{verb}`
#: the verb that was asked. A rule with no entry falls back to `TRY_FALLBACK`.
TRY_BY_RULE = {
    "unknown_card": "hermes ops list",
    "state": "hermes ops show {name}",
    "unknown_field": "hermes ops {verb} --help",
    "missing": "hermes ops {verb} --help",
    "name": "hermes ops {verb} --help",
    "enum": "hermes ops {verb} --help",
    "range": "hermes ops {verb} --help",
    "format": "hermes ops {verb} --help",
    "timeout": "hermes ops {verb} --help",
    "usage": "hermes ops {verb} --help",
    "wrong_verb": "hermes ops {verb} {name} FIELD=VALUE",
    "duplicate": "hermes ops show {name}",
    "how_required": "hermes ops {verb} {name} FIELD=VALUE --how HOW",
    "transition": "hermes ops show {name}",
    "max_age": "hermes ops sync",
    "store": "hermes ops lint",
    "unknown_proposal": "hermes ops sync",
    "applied": "hermes ops sync",
    "expired": "hermes ops sync",
    "stale": "hermes ops sync",
    "changed": "hermes ops {verb} {name}",
    "plan_mismatch": "hermes ops {verb} {name}",
    "plan_required": "hermes ops {verb} {name}",
    "not_found": "hermes ops sync",
    "drift": "hermes ops sync",
    "provider": "hermes ops sync",
    "unknown_provider": "hermes ops sync",
    "not_untracked": "hermes ops sync",
    "already_adopted": "hermes ops show {name}",
    "no_instance": "hermes ops sync",
    "no_address": "hermes ops {verb} {name} --help",
    "allow_run": "hermes ops set {name} allow_run=yes",
    "spec": "hermes ops tunnel {name} -L 8080:localhost:80",
    "no_tty": "hermes ops ssh {name} --print",
    "unconfirmed": "hermes ops sync",
    "probe": "hermes ops check {name}",
    "ssh": "hermes ops {verb} {name} --print",
    "host_key": "ssh-keygen -R {name}",
    "busy": "hermes ops {verb} --help",
    "unknown_spec": "hermes ops catalog list",
    "catalog_file": "hermes ops catalog list",
}
#: What a rule that is not in TRY_BY_RULE answers: always a command that parses.
TRY_FALLBACK = "hermes ops {verb} --help"


def _try_clause(rule, *, name=None, verb=None):
    """The one clause for RULE: `TRY_BY_RULE`, else the fallback (OPS-27, ruling 10)."""
    template = TRY_BY_RULE.get(rule) or TRY_FALLBACK
    return template.format(name=name or "<name>", verb=verb or "ops")


def _with_try(message, *, rule, name=None, verb=None):
    """Append `; try: ...` when MESSAGE carries no try clause yet (ruling 1)."""
    if re.search(r"\btry:", message):
        return message
    return "%s; try: %s" % (message, _try_clause(rule, name=name, verb=verb))


def _refusal(exc, context, *, json_mode):
    message = str(exc)
    rule = getattr(exc, "rule", "store")
    name = context.get("name")
    verb = context.get("verb")
    if rule == "wrong_verb":
        field = getattr(exc, "field", None)
        owning = getattr(exc, "verb", None) or "set"
        value = (context.get("values") or {}).get(field)
        message += " | try: hermes ops %s %s %s=%s" % (
            owning, name or "<name>", field, "" if value is None else value,
        )
        if owning == "observe":
            message += ' --how "<how you know>"'
    # Ruling 3: the clause goes into the message once, so --json carries it too.
    message = _with_try(message, rule=rule, name=name, verb=verb)
    if json_mode:
        return _failure(message, rule, json_mode=True)
    return EXIT_REFUSED, "", "refused: " + message + "\n"


def _failure(message, rule, *, json_mode, name=None, verb=None):
    message = _with_try(message, rule=rule, name=name, verb=verb)
    if json_mode:
        payload = {"ok": False, "exit": EXIT_REFUSED, "error": message, "rule": rule}
        return EXIT_REFUSED, json.dumps(payload) + "\n", ""
    return EXIT_REFUSED, "", "refused: " + message + "\n"
