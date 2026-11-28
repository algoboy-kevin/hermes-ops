"""Pure ids and expiry for `ops` proposals and start/stop plans.

No store, no file reads, no clock of its own: every function takes its inputs and
returns a value, so the same changes always hash to the same id and a plan receipt
is only valid for the fifteen minutes `EXPIRY_SECONDS` names (S3 section 3).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

EXPIRY_SECONDS = 900

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def canonical_json(value) -> str:
    """The one byte form ids are computed from: sorted keys, no spaces, ASCII only."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _digest(text: str) -> str:
    """The first 10 hex characters of the sha256 of TEXT."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


def proposal_id(changes) -> str:
    """The id of a proposal: independent of the order the changes were found in."""
    ordered = sorted(canonical_json(change) for change in changes)
    return _digest(canonical_json(ordered))


def plan_id(kind, card, *, provider_id, state, created_at) -> str:
    """A plan receipt: every dry run is new because `created_at` is part of it."""
    return _digest(canonical_json({
        "kind": kind,
        "card": card,
        "provider_id": provider_id,
        "state": state,
        "created_at": created_at,
    }))


def parse_utc(text) -> datetime:
    """Parse the store's one timestamp form; a bad string raises ValueError."""
    return datetime.strptime(text, STAMP_FORMAT).replace(tzinfo=timezone.utc)


def expires_at(created_at, seconds=EXPIRY_SECONDS) -> str:
    """CREATED_AT plus SECONDS, in the same form."""
    return (parse_utc(created_at) + timedelta(seconds=seconds)).strftime(STAMP_FORMAT)


def is_expired(expires_at_text, now) -> bool:
    """True from the exact expiry second on: a proposal is dead when it arrives there."""
    return parse_utc(now) >= parse_utc(expires_at_text)
