"""plan.py tests: proposal/plan ids, canonical JSON and expiry (pure, no clock).

The module must stay a pure function library: no sqlite3, no `datetime.now`, no
`time.time`, no `import os`. The ids are pinned by the formula S3 section 3
documents, not by a magic literal, so a change to the canonical form shows up here.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

import plan

PLAN_SOURCE = Path(__file__).resolve().parent.parent / "plan.py"

CHANGE_A = {"card": "gms-recorder", "field": "state", "old": "running", "new": "stopped"}
CHANGE_B = {"card": "old-ec2", "field": "address", "old": "1.2.3.4", "new": "5.6.7.8"}


def _expected_proposal_id(changes):
    text = plan.canonical_json(sorted(plan.canonical_json(change) for change in changes))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


def test_proposal_id_is_ten_hex_and_stable():
    first = plan.proposal_id([CHANGE_A])
    assert len(first) == 10
    assert all(character in "0123456789abcdef" for character in first)
    assert first == plan.proposal_id([CHANGE_A])
    assert first == _expected_proposal_id([CHANGE_A])


def test_proposal_id_ignores_discovery_order():
    forward = plan.proposal_id([CHANGE_A, CHANGE_B])
    backward = plan.proposal_id([CHANGE_B, CHANGE_A])
    assert forward == backward
    assert forward != plan.proposal_id([CHANGE_A])


def test_proposal_id_changes_when_any_change_differs():
    base = plan.proposal_id([CHANGE_A])
    for field, value in (("card", "other-card"), ("field", "address"),
                         ("old", "drafted"), ("new", "running"), ("kind", "drift")):
        changed = dict(CHANGE_A, **{field: value})
        assert plan.proposal_id([changed]) != base, field
    assert plan.proposal_id([CHANGE_A, CHANGE_B]) != base


def test_empty_proposal_has_an_id():
    empty = plan.proposal_id([])
    assert len(empty) == 10
    assert empty == hashlib.sha256(plan.canonical_json([]).encode("utf-8")).hexdigest()[:10]


def test_plan_id_differs_per_created_at():
    kwargs = dict(provider_id="i-1", state="stopped")
    first = plan.plan_id("stop", "gms-recorder", created_at="2026-11-27T10:00:00Z", **kwargs)
    again = plan.plan_id("stop", "gms-recorder", created_at="2026-11-27T10:00:00Z", **kwargs)
    later = plan.plan_id("stop", "gms-recorder", created_at="2026-11-27T10:00:01Z", **kwargs)
    assert len(first) == 10 and first == again
    assert first != later

    expected = hashlib.sha256(plan.canonical_json({
        "kind": "stop", "card": "gms-recorder", "provider_id": "i-1",
        "state": "stopped", "created_at": "2026-11-27T10:00:00Z",
    }).encode("utf-8")).hexdigest()[:10]
    assert first == expected

    start = plan.plan_id("start", "gms-recorder", created_at="2026-11-27T10:00:00Z", **kwargs)
    assert start != first


def test_canonical_json_sorts_keys_and_is_ascii():
    assert plan.canonical_json({"b": 1, "a": [2]}) == '{"a":[2],"b":1}'
    assert plan.canonical_json({"x": "\u00e9"}) == '{"x":"\\u00e9"}'
    assert plan.canonical_json([]) == "[]"


def test_expires_at_adds_fifteen_minutes():
    assert plan.EXPIRY_SECONDS == 900
    assert plan.expires_at("2026-11-27T10:00:00Z") == "2026-11-27T10:15:00Z"
    assert plan.expires_at("2026-11-27T10:00:00Z", seconds=60) == "2026-11-27T10:01:00Z"
    assert plan.expires_at("2026-11-27T23:55:00Z") == "2026-11-28T00:10:00Z"


def test_is_expired_boundary():
    expires = "2026-11-27T10:15:00Z"
    assert plan.is_expired(expires, "2026-11-27T10:14:59Z") is False
    assert plan.is_expired(expires, "2026-11-27T10:15:00Z") is True
    assert plan.is_expired(expires, "2026-11-27T10:15:01Z") is True


def test_parse_utc_rejects_garbage():
    stamp = plan.parse_utc("2026-11-27T10:00:00Z")
    assert stamp.isoformat() == "2026-11-27T10:00:00+00:00"
    for bad in ("2026-11-27 10:00:00Z", "2026-11-27T10:00:00", "", "yesterday"):
        with pytest.raises(ValueError):
            plan.parse_utc(bad)


def test_plan_module_is_pure():
    text = PLAN_SOURCE.read_text(encoding="utf-8")
    for token in ("sqlite3", "datetime.now", "utcnow", "time.time", "import os"):
        assert token not in text, token
