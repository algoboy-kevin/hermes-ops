"""Ops — the seven read-only GET routes the desktop page reads (OPS-40).

Mounted by the plugin system at ``/api/plugins/ops/``. Every answer is a james
``--json`` envelope, returned field for field: this module owns no schema, keeps
no cache, opens no store and computes no machine fact. ``james_client`` is the
single process seam (OPS-38); the page is a viewer over james, not a second
backend.

  GET  /info        james version, its schema, and the plugin's own version
  GET  /cards       ``list``: cards[] and findings
  GET  /card/{id}   ``show``: card, body, section, cost_per_day, findings
  GET  /status      ``status``: total, counts, costs, stale, mismatches,
                    findings, derived_findings, next
  GET  /check       ``check``: findings
  GET  /sync        ``sync``: read-only proposals for one adapter
  GET  /doctor      ``doctor``: store health, unmanaged paths, duplicate ids

Each response is that verb's registered header (``schema``, ``command``, ``ok``)
plus the payload keys the register names for it, in the register's order.
Nothing is renamed, joined, summarised or defaulted, so a ``null`` array stays
null and an unpriced card keeps james' ``?``. A card id is checked against the
machine schema's id shape before it can reach an argv; an id james does not
resolve answers 404 with james' own ``unresolved_ref`` message and fix.

There is no POST, PUT, PATCH or DELETE route: the framework answers those with
405, and nothing in this module can write a card or bill a provider. ``/info``
reads the plugin version from ``plugin.yaml`` on every request, so a version
bump cannot ship a page that reports the previous release. Errors are compact
JSON ``{"error": ..., "code": ..., "fix": ...}`` carrying james' own wording,
never a traceback and never a filesystem path.
"""

from __future__ import annotations

import functools
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

_CLIENT_NAME = "hermes_ops_james_client"
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def _load_client():
    """Load the sibling client without a bare import (other plugins ship modules)."""
    module = sys.modules.get(_CLIENT_NAME)
    if module is not None:
        return module
    path = _PLUGIN_ROOT / "james_client.py"
    spec = importlib.util.spec_from_file_location(_CLIENT_NAME, path)
    if spec is None or spec.loader is None:               # pragma: no cover
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_CLIENT_NAME] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(_CLIENT_NAME, None)
        raise
    return module


jc = _load_client()

router = APIRouter()
PLUGIN = "ops"

#: the file that owns the plugin version; re-read on every /info request
PLUGIN_YAML = _PLUGIN_ROOT / "plugin.yaml"

#: card ids as the machine schema defines them (*not* a path, never interpolated)
CARD_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: the adapters james v1.2.0 answers for (``james adapters --json``.providers)
ADAPTERS = ("aws", "digitalocean")

#: every envelope carries these three; they are never dropped
HEADER_KEYS = ("schema", "command", "ok")

#: the payload keys the JSON register names for each verb, in its order
ENVELOPE_FIELDS: dict[str, tuple[str, ...]] = {
    "list": ("cards", "findings"),
    "show": ("card", "body", "section", "cost_per_day", "findings"),
    "status": ("total", "counts", "costs", "stale", "mismatches", "findings",
               "derived_findings", "next"),
    "check": ("findings",),
    "sync": ("adapter", "account", "regions", "max_age", "proposals", "skipped",
             "findings"),
    "doctor": ("store_ok", "card_count", "unmanaged_count", "schema_version",
               "unmanaged", "duplicate_ids", "findings", "health_findings"),
    "version": ("version",),
}


# -------------------------------------------------------------------- plumbing
def _error(status: int, message: str, code: str = "", fix: str = "") -> JSONResponse:
    content: dict[str, Any] = {"error": message}
    if code:
        content["code"] = code
    if fix:
        content["fix"] = fix
    return JSONResponse(status_code=status, content=content)


def _guarded(handler: Callable) -> Callable:
    """Turn every james failure into compact JSON with a stable status code."""

    @functools.wraps(handler)
    def wrapper(*args, **kwargs):
        try:
            return handler(*args, **kwargs)
        except jc.JamesMissing as exc:                    # james not installed
            return _error(503, exc.message, exc.code, exc.fix)
        except jc.StoreUnavailable as exc:                # exit 2, no envelope
            return _error(503, exc.message, exc.code, exc.fix)
        except jc.SchemaTooNew as exc:                    # never guessed at
            return _error(500, exc.message, exc.code, exc.fix)
        except jc.RefNotFound as exc:                     # an unknown card id
            return _error(404, exc.message, exc.code, exc.fix)
        except jc.ArgvRejected as exc:                    # bad id / bad filter
            return _error(400, exc.message, exc.code, exc.fix)
        except jc.JamesTimeout as exc:
            return _error(504, exc.message, exc.code, exc.fix)
        except jc.JamesError as exc:                      # bad JSON, other exits
            return _error(502, exc.message, exc.code, exc.fix)

    return wrapper


def _envelope(payload: dict, verb: str) -> dict:
    """The verb's header plus its named payload keys, values untouched.

    A key james did not emit is left out rather than filled with a plausible
    default: the page renders absence, never a fabricated row.
    """
    answer = {key: payload[key] for key in HEADER_KEYS if key in payload}
    for key in ENVELOPE_FIELDS[verb]:
        if key in payload:
            answer[key] = payload[key]
    return answer


def _plugin_version() -> str:
    """The plugin's version, read from ``plugin.yaml`` — the one file that owns it.

    A literal here would let a version bump ship a page that reports the last
    release. An unreadable manifest reports 0.0.0 rather than a plausible lie.
    """
    try:
        for line in PLUGIN_YAML.read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip("\"'")
    except OSError:                                       # pragma: no cover
        pass
    return "0.0.0"


# ---------------------------------------------------------------------- routes
@router.get("/info")
@_guarded
def info() -> dict:
    """The plugin version (plugin.yaml) beside james' own ``version`` envelope.

    james' ``version`` envelope calls its string ``version`` too, so the two
    cannot share a key: the plugin's string stays top-level and james' whole
    envelope, verbatim, is reported under ``james``.
    """
    return {
        "plugin": PLUGIN,
        "version": _plugin_version(),
        "james": _envelope(jc.version(), "version"),
    }


@router.get("/cards")
@_guarded
def cards() -> dict:
    """``james list``: every card as james lists it, with its findings."""
    return _envelope(jc.list_cards(), "list")


@router.get("/card/{card_id}")
@_guarded
def card(card_id: str) -> Any:
    """``james show`` for one card; the id is validated before it becomes argv."""
    if not CARD_ID_RE.match(card_id):
        return _error(
            400,
            f"{card_id!r} is not a card id (lowercase letters, digits and single"
            " hyphens, as the machine schema defines it).",
            "invalid_card_id",
            "james list --json",
        )
    return _envelope(jc.show(card_id), "show")


@router.get("/status")
@_guarded
def status() -> dict:
    """``james status``: totals, counts, costs, stale, mismatches, findings, next."""
    return _envelope(jc.status(), "status")


@router.get("/check")
@_guarded
def check() -> dict:
    """``james check``: the read-only consistency findings."""
    return _envelope(jc.check(), "check")


@router.get("/sync")
@_guarded
def sync(
    adapter: Optional[str] = Query(default=None, description="aws|digitalocean"),
    region: Optional[str] = Query(default=None, description="cloud region or scope"),
    account: Optional[str] = Query(default=None, description="named credential profile"),
    max_age: Optional[int] = Query(default=None, description="skip reads newer than this, seconds"),
) -> Any:
    """``james sync``: read-only proposals only — apply/yes/plan never reach argv."""
    if adapter is None:
        return _error(400, f"adapter is required: {'|'.join(ADAPTERS)}", "adapter_required")
    if adapter not in ADAPTERS:
        return _error(400, f"unknown adapter {adapter!r}: expected {'|'.join(ADAPTERS)}",
                      "unknown_adapter")
    return _envelope(
        jc.sync(adapter=adapter, region=region, account=account, max_age=max_age),
        "sync",
    )


@router.get("/doctor")
@_guarded
def doctor() -> dict:
    """``james doctor``: store health, unmanaged paths and duplicate ids."""
    return _envelope(jc.doctor(), "doctor")


__all__ = ["router", "jc", "CARD_ID_RE", "ENVELOPE_FIELDS", "PLUGIN"]
