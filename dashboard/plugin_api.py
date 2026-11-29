"""Ops — read-only data routes for the desktop page (S5 section 6, OPS-13).

Mounted by the plugin system at ``/api/plugins/ops/``. Two GET routes serve
everything the page needs:

  GET  /cards          every card (destroyed included) plus the fleet summary, the
                       sync age, the untracked list and each tile's drift/liveness
  GET  /cards/{name}   one card: its fields, field classes, mounts, incarnations,
                       its latest 50 log rows, its liveness block, its full drift,
                       the copy-paste commands and the `hermes ops set` command

Read-only by construction: every request opens the store with ``mode=ro`` plus
``PRAGMA query_only = 1`` (``immutable=1`` when no ``-wal`` file exists) and never
creates the file or its directory. Every figure -- $/day, staleness, mismatch, sync
age -- comes from ``views``/``store``/``cost``, the same functions ``hermes ops list``
prints, so the page cannot drift from the CLI. There is no POST/PUT/PATCH/DELETE
route, no migration and no ``store.connect``: a store newer than this build answers
503 and its bytes stay untouched.

OPS-22: the sync age, the untracked list, the drift and the liveness verdicts are
read from the stored tables with a fixed number of statements -- four extra queries
per list request, one per table, never one per card -- and no provider or process is
called. A store older than those tables (schema v1 has no ``sync_run``/``untracked``/
``drift``, v2 has no ``liveness`` column) still answers: the new keys take their
empty values.

Errors are compact JSON ``{"error": "<message>"}`` -- 404 for an unknown card, 500 for
an unreadable store, 503 for a newer schema -- never a traceback.
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import importlib.util
import sqlite3
import sys
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import JSONResponse

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_PKG = "hermes_ops_pkg"


def _plugin_package():
    """The plugin root as a PRIVATE package.

    The Hermes server runs every plugin in one interpreter, and other plugins ship
    top-level ``store.py`` / ``model.py`` too: a plain ``import store`` returns whichever
    loaded first. Importing through a uniquely named package never touches the bare names.
    """
    package = sys.modules.get(_PKG)
    if package is None:
        spec = importlib.util.spec_from_file_location(
            _PKG, _PLUGIN_ROOT / "__init__.py", submodule_search_locations=[str(_PLUGIN_ROOT)]
        )
        package = importlib.util.module_from_spec(spec)
        sys.modules[_PKG] = package
        try:
            spec.loader.exec_module(package)
        except Exception:
            sys.modules.pop(_PKG, None)
            raise
    return package


_plugin_package()
cost = importlib.import_module(f"{_PKG}.cost")
model = importlib.import_module(f"{_PKG}.model")
store = importlib.import_module(f"{_PKG}.store")
syncer = importlib.import_module(f"{_PKG}.syncer")
views = importlib.import_module(f"{_PKG}.views")

router = APIRouter()

#: The page's fixed thresholds: one day, and the latest 50 log rows (S5 sections 2-3).
STALE_HOURS = 24
LOG_LIMIT = 50

#: The one projection the list route answers (S5 section 6); nothing is recomputed.
CARD_FIELDS = (
    "name", "type", "account", "region", "state", "purpose", "keep",
    "dollars_per_day", "rate_text", "rate_source", "last_observed_at",
    "observed_age_s", "observed_text", "stale",
)
MOUNT_FIELDS = ("product", "build_tag", "source")

#: OPS-22: the stored `liveness` verdict (model.LIVENESS) as the page names it.
LIVENESS_STATES = {"ok": "alive", "down": "dead"}
#: The keys of one untracked row the page gets (`seen_at` stays home).
UNTRACKED_FIELDS = (
    "provider_id", "provider", "account", "region", "size", "state", "dollars_per_day",
)


# ---------------------------------------------------------------------- plumbing

def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


def _guarded(handler):
    """Answer a store failure with compact JSON instead of a traceback."""

    @functools.wraps(handler)
    def wrapper(*args, **kwargs):
        try:
            return handler(*args, **kwargs)
        except sqlite3.Error as exc:
            return _error(500, "store unreadable: %s" % (exc,))
        except model.Refused as exc:
            return _error(404, str(exc))

    return wrapper


def _open_ro() -> Optional[sqlite3.Connection]:
    """A read-only connection to the store, or None when the db does not exist yet.

    ``mode=ro`` never creates the db. It does, however, make SQLite create its
    ``-shm``/``-wal`` bookkeeping files for a WAL-mode db, so a store with no WAL is
    opened ``immutable=1`` first: with no ``-wal`` file every committed page is in the
    main db and nothing has to be created to read it.
    """
    path = store.db_path()
    if not path.is_file():
        return None
    encoded = quote(str(path.resolve()))
    has_wal = Path("%s-wal" % path).exists() or Path("%s-shm" % path).exists()
    uris = ["file:%s?mode=ro" % encoded] if has_wal else [
        "file:%s?mode=ro&immutable=1" % encoded, "file:%s?mode=ro" % encoded,
    ]
    failure: Optional[sqlite3.Error] = None
    for uri in uris:
        try:
            con = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as exc:
            failure = exc
            continue
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only = 1")
        except sqlite3.Error:
            con.close()
            raise
        return con
    raise failure if failure is not None else sqlite3.OperationalError("unreadable store")


@contextlib.contextmanager
def _reading() -> Iterator[Optional[sqlite3.Connection]]:
    con = _open_ro()
    try:
        yield con
    finally:
        if con is not None:
            con.close()


def _schema_version(con: sqlite3.Connection) -> int:
    return con.execute("PRAGMA user_version").fetchone()[0]


def _newer_store(version: int) -> JSONResponse:
    return _error(
        503,
        "ops db is schema v%d, this build understands up to v%d;"
        " upgrade the plugin (db untouched)" % (version, store.LATEST_VERSION),
    )


def _unknown(name) -> JSONResponse:
    """The same message ``views.card_detail`` refuses with, for a store that is absent."""
    return _error(404, "no card named %r" % (name,))


def _empty_cards() -> dict:
    return {
        "cards": [],
        "summary": {
            "cards_total": 0,
            "by_state": {state: 0 for state in model.STATES},
            "fleet_dollars_per_day": 0.0,
            "unpriced": 0,
            "stale": 0,
            "stale_hours": STALE_HOURS,
            "sync": None,
            "untracked": 0,
            "drifted": 0,
        },
        "untracked": [],
    }


# ------------------------------------------------------------------ sync and drift

def _sync_summary(con, now) -> Optional[dict]:
    """The fleet's newest sync and its age, or None until the first sync ran.

    Ages go through ``cost.age_seconds`` and the staleness through ``cost.is_stale``:
    the same one-day rule the page's STALE_HOURS pins, so equal is still fresh.
    """
    try:
        runs = store.get_sync_runs(con)
        scanned = syncer.scanned_accounts(con)
        runs = [run for run in runs if run["account"] in scanned]
    except sqlite3.OperationalError:        # a store older than the sync_run table
        return None
    if not runs:
        return None
    last = max(run["at"] for run in runs)
    return {
        "last_sync_at": last,
        "age_s": cost.age_seconds(last, now),
        "stale": cost.is_stale(last, now, STALE_HOURS),
        "accounts": [
            {"account": run["account"], "region": run["region"], "at": run["at"]}
            for run in runs
        ],
    }


def _untracked_list(con) -> list:
    """Every untracked row the last sync left, in `list_untracked` order, sans seen_at."""
    try:
        rows = store.list_untracked(con, hide_known=True)
    except sqlite3.OperationalError:        # a store older than the untracked table
        return []
    return [
        {field: row[field] for field in UNTRACKED_FIELDS} for row in rows
    ]


def _drift_by_card(con) -> dict:
    """card -> its drift rows, in `list_drift` order (card, field): one query for all."""
    try:
        rows = store.list_drift(con)
    except sqlite3.OperationalError:        # a store older than the drift table
        return {}
    grouped = {}
    for row in rows:
        grouped.setdefault(row["card"], []).append(row)
    return grouped


def _checked_at(con) -> dict:
    """card -> the `at` of its newest change_log row whose actor is `check`."""
    rows = con.execute(
        "SELECT card, at FROM change_log WHERE id IN"
        " (SELECT max(id) FROM change_log WHERE actor = 'check' GROUP BY card)"
    ).fetchall()
    return {row["card"]: row["at"] for row in rows}


def _fleet_extras(con, now) -> dict:
    """The one list request's extra reads: one statement per table, never one per card."""
    return {
        "sync": _sync_summary(con, now),
        "untracked": _untracked_list(con),
        "drift": _drift_by_card(con),
        "checked_at": _checked_at(con),
    }


def _liveness_state(card) -> str:
    """The page's word for the card's stored verdict: alive, dead, or unknown."""
    return LIVENESS_STATES.get(card.get("liveness"), "unknown")


def _liveness_block(card, checked_at) -> dict:
    """The detail page's liveness block, built from the card's stored columns only."""
    return {
        "state": _liveness_state(card),
        "process_alive": card.get("process_alive"),
        "newest_file_age_s": card.get("newest_file_age_s"),
        "watch_free_gb": card.get("watch_free_gb"),
        "uptime_s": card.get("uptime_s"),
        "checked_at": checked_at,
    }


def _card_drift(con, name) -> list:
    """One card's drift rows with the time each was seen, in field order."""
    try:
        rows = con.execute(
            "SELECT field, cloud_value, card_value, seen_at FROM drift WHERE card = ?"
            " ORDER BY field",
            (name,),
        ).fetchall()
    except sqlite3.OperationalError:        # a store older than the drift table
        return []
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------- payloads

def _card_payload(card, *, drift=None, checked_at=None) -> dict:
    """The list tile: the view card's derived values, mounts without their seen time.

    OPS-22 adds the first drift row of the card (by field order) with the number of
    rows it holds, the stored liveness as the page's word, and the check stamp.
    """
    payload = {field: card[field] for field in CARD_FIELDS}
    payload["mounts"] = [
        {field: mount[field] for field in MOUNT_FIELDS} for mount in card["mounts"]
    ]
    payload["mismatch"] = card["mismatch"]
    rows = drift or []
    payload["drift"] = None if not rows else {
        "field": rows[0]["field"],
        "cloud_value": rows[0]["cloud_value"],
        "card_value": rows[0]["card_value"],
        "count": len(rows),
    }
    payload["liveness"] = _liveness_state(card)
    payload["checked_at"] = checked_at
    return payload


def _summary_payload(summary, extras) -> dict:
    return {
        "cards_total": summary["cards_total"],
        "by_state": summary["by_state"],
        "fleet_dollars_per_day": summary["dollars_per_day"],
        "unpriced": summary["unpriced"],
        "stale": summary["stale"],
        "stale_hours": summary["stale_hours"],
        "sync": extras["sync"],
        "untracked": len(extras["untracked"]),
        "drifted": len(extras["drift"]),      # cards with a drift row, not rows
    }


# ------------------------------------------------------------------------ routes

@router.get("/cards")
@_guarded
def list_cards():
    """Every card in the store, destroyed included, plus the fleet summary."""
    now = store.now_utc()
    with _reading() as con:
        if con is None:
            return _empty_cards()
        version = _schema_version(con)
        if version > store.LATEST_VERSION:
            return _newer_store(version)
        if version == 0:                    # a file with no schema holds no cards
            return _empty_cards()
        view = views.list_view(
            con, include_destroyed=True, now=now, stale_hours=STALE_HOURS
        )
        extras = _fleet_extras(con, now)
    drift, checked = extras["drift"], extras["checked_at"]
    return {
        "cards": [
            _card_payload(
                card, drift=drift.get(card["name"]), checked_at=checked.get(card["name"])
            )
            for card in view["cards"]
        ],
        "summary": _summary_payload(view["summary"], extras),
        "untracked": extras["untracked"],
    }


@router.get("/cards/{name}")
@_guarded
def card_detail(name: str):
    """One card: fields, field classes, mounts, incarnations, latest log, edit command."""
    now = store.now_utc()
    with _reading() as con:
        if con is None:
            return _unknown(name)
        version = _schema_version(con)
        if version > store.LATEST_VERSION:
            return _newer_store(version)
        if version == 0:                    # a file with no schema holds no cards
            return _unknown(name)
        detail = views.card_detail(
            con, name, now=now, stale_hours=STALE_HOURS, log_limit=LOG_LIMIT
        )
        drift = _card_drift(con, name)
        checked_at = _checked_at(con).get(name)
    copy_commands, unavailable = views.commands(detail["card"])
    return {
        "card": detail["card"],
        "classes": detail["classes"],
        "mounts": detail["card"]["mounts"],
        "incarnations": detail["incarnations"],
        "log": detail["log"],
        "log_total": detail["log_total"],
        "command": detail["command"],
        "liveness": _liveness_block(detail["card"], checked_at),
        "drift": drift,
        "commands": copy_commands,
        "unavailable": unavailable,
    }


__all__ = ["router", "cost", "model", "store", "views"]
