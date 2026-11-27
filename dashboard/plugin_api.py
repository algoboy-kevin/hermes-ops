"""Ops — read-only data routes for the desktop page (S5 section 6, OPS-13).

Mounted by the plugin system at ``/api/plugins/ops/``. Two GET routes serve
everything the page needs:

  GET  /cards          every card (destroyed included) plus the fleet summary
  GET  /cards/{name}   one card: its fields, field classes, mounts, incarnations,
                       its latest 50 log rows and the `hermes ops set` command

Read-only by construction: every request opens the store with ``mode=ro`` plus
``PRAGMA query_only = 1`` (``immutable=1`` when no ``-wal`` file exists) and never
creates the file or its directory. Every figure -- $/day, staleness, mismatch -- comes
from ``views``/``store``/``cost``, the same functions ``hermes ops list`` prints, so the
page cannot drift from the CLI. There is no POST/PUT/PATCH/DELETE route, no migration
and no ``store.connect``: a store newer than this build answers 503 and its bytes stay
untouched.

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
        },
    }


# ---------------------------------------------------------------------- payloads

def _card_payload(card) -> dict:
    """The list tile: the view card's derived values, mounts without their seen time."""
    payload = {field: card[field] for field in CARD_FIELDS}
    payload["mounts"] = [
        {field: mount[field] for field in MOUNT_FIELDS} for mount in card["mounts"]
    ]
    payload["mismatch"] = card["mismatch"]
    return payload


def _summary_payload(summary) -> dict:
    return {
        "cards_total": summary["cards_total"],
        "by_state": summary["by_state"],
        "fleet_dollars_per_day": summary["dollars_per_day"],
        "unpriced": summary["unpriced"],
        "stale": summary["stale"],
        "stale_hours": summary["stale_hours"],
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
    return {
        "cards": [_card_payload(card) for card in view["cards"]],
        "summary": _summary_payload(view["summary"]),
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
    return {
        "card": detail["card"],
        "classes": detail["classes"],
        "mounts": detail["card"]["mounts"],
        "incarnations": detail["incarnations"],
        "log": detail["log"],
        "log_total": detail["log_total"],
        "command": detail["command"],
    }


__all__ = ["router", "cost", "model", "store", "views"]
