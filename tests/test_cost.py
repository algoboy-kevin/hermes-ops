"""Tests for the pure cost/age helpers in cost.py (no store, no clock, no files)."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cost

NOW = "2026-11-27T10:00:00Z"


def _ago(seconds):
    """The stamp `seconds` before NOW, in the wire format."""
    stamp = datetime(2026, 11, 27, 10, 0, 0, tzinfo=timezone.utc) - timedelta(seconds=seconds)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _card(state, running_rate=None, stopped_rate=None, rate_source=None):
    return {
        "state": state,
        "running_rate": running_rate,
        "stopped_rate": stopped_rate,
        "rate_source": rate_source,
    }


def test_dollars_per_day_by_state():
    assert cost.dollars_per_day(_card("running", 1.2, 0.08)) == 1.2
    assert cost.dollars_per_day(_card("stopped", 1.2, 0.08)) == 0.08
    # drafted and destroyed are a KNOWN zero, with or without rates stored.
    assert cost.dollars_per_day(_card("drafted", 1.2, 0.08)) == 0.0
    assert cost.dollars_per_day(_card("drafted")) == 0.0
    assert cost.dollars_per_day(_card("destroyed", 1.2, 0.08)) == 0.0
    assert cost.dollars_per_day(_card("destroyed")) == 0.0
    # a missing rate in the active slot is unknown.
    assert cost.dollars_per_day(_card("running", None, 0.08)) is None
    assert cost.dollars_per_day(_card("stopped", 1.2, None)) is None
    # the running rate must NOT stand in for a stopped card.
    assert cost.dollars_per_day(_card("stopped", 1.2, None)) is None
    assert cost.dollars_per_day(_card("bogus", 1.2, 0.08)) is None


def test_format_rate():
    assert cost.format_rate(_card("running", 1.2, None, "manual")) == "$1.20/day (manual)"
    assert cost.format_rate(_card("running", 12, None, "catalog")) == "$12.00/day (catalog)"
    assert cost.format_rate(_card("running", 0.08, None, "catalog")) == "$0.08/day (catalog)"
    # a known value with no source prints no parenthesis.
    assert cost.format_rate(_card("drafted", None, None, None)) == "$0.00/day"
    assert cost.format_rate(_card("drafted", None, None, "")) == "$0.00/day"
    assert cost.format_rate(_card("running", None, None, "manual")) == "?"
    assert cost.format_rate(_card("bogus", 1.2, 0.08, "manual")) == "?"


def test_fleet_summary_and_line():
    cards = [
        _card("running", 1.20, None, "manual"),
        _card("stopped", 1.20, 0.08, "catalog"),
        _card("running", None, None, "manual"),
    ]
    summary = cost.fleet_summary(cards)
    assert summary == {"dollars_per_day": 1.28, "unpriced": 1, "cards_total": 3}
    assert cost.fleet_line(summary) == "fleet: $1.28/day (estimate), 3 cards, 1 unpriced"

    empty = cost.fleet_summary([])
    assert empty == {"dollars_per_day": 0.0, "unpriced": 0, "cards_total": 0}
    assert cost.fleet_line(empty) == "fleet: $0.00/day (estimate), 0 cards, 0 unpriced"

    # destroyed/drafted are priced at zero and never counted as unpriced.
    spent = cost.fleet_summary([_card("destroyed"), _card("drafted")])
    assert spent == {"dollars_per_day": 0.0, "unpriced": 0, "cards_total": 2}
    # one card keeps the fixed plural wording.
    assert cost.fleet_line(cost.fleet_summary([_card("running", 1.2, None, "manual")])) == (
        "fleet: $1.20/day (estimate), 1 cards, 0 unpriced"
    )


def test_parse_utc():
    stamp = cost.parse_utc("2026-11-27T10:00:00Z")
    assert isinstance(stamp, datetime)
    assert stamp.utcoffset() == timedelta(0)
    assert stamp.year == 2026 and stamp.month == 11 and stamp.day == 27
    assert stamp.hour == 10 and stamp.minute == 0 and stamp.second == 0
    assert stamp.strftime("%Y-%m-%dT%H:%M:%SZ") == "2026-11-27T10:00:00Z"
    for bad in ("2026-11-27 10:00", "", "2026-11-27T10:00:00", "yesterday"):
        try:
            cost.parse_utc(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("parse_utc(%r) did not raise ValueError" % (bad,))


def test_age_seconds():
    assert cost.age_seconds(_ago(3 * 3600), NOW) == 10800
    assert cost.age_seconds(NOW, NOW) == 0
    assert cost.age_seconds(_ago(-3600), NOW) == 0  # a future stamp clamps to zero
    assert cost.age_seconds(None, NOW) is None
    assert cost.age_seconds("", NOW) is None


def test_is_stale_boundary():
    assert cost.is_stale(_ago(24 * 3600), NOW) is False
    assert cost.is_stale(_ago(24 * 3600 + 1), NOW) is True
    assert cost.is_stale(None, NOW) is True
    assert cost.is_stale("", NOW) is True
    assert cost.is_stale(_ago(3600), NOW, hours=1) is False
    assert cost.is_stale(_ago(3601), NOW, hours=1) is True


def test_age_text_buckets():
    assert cost.age_text(_ago(5), NOW) == "just now"
    assert cost.age_text(_ago(59), NOW) == "just now"
    assert cost.age_text(_ago(60), NOW) == "1m ago"
    assert cost.age_text(_ago(3599), NOW) == "59m ago"
    assert cost.age_text(_ago(3600), NOW) == "1h ago"
    assert cost.age_text(_ago(86399), NOW) == "23h ago"
    assert cost.age_text(_ago(86400), NOW) == "1d ago"
    assert cost.age_text(_ago(3 * 86400), NOW) == "3d ago"
    assert cost.age_text(None, NOW) == "never"
    assert cost.age_text("", NOW) == "never"


def test_observed_text():
    assert cost.observed_text(_ago(3 * 3600), NOW) == "observed 3h ago"
    # The brief's example reads "observed 30h ago STALE", but its own age_text bucket
    # rule (>= 86400 s -> "%dd ago") and the S4 sample ("observed 2d ago STALE") make
    # 30 h render as days; S4 declares the age wording free. STALE is what is asserted.
    assert cost.observed_text(_ago(30 * 3600), NOW) == "observed 1d ago STALE"
    assert cost.observed_text(_ago(23 * 3600), NOW) == "observed 23h ago"
    assert cost.observed_text(_ago(25 * 3600), NOW) == "observed 1d ago STALE"
    assert cost.observed_text(None, NOW) == "never STALE"
    assert cost.observed_text("", NOW) == "never STALE"
    assert cost.observed_text(_ago(2 * 3600), NOW, hours=1) == "observed 2h ago STALE"


def test_module_is_pure():
    source = (Path(cost.__file__)).read_text(encoding="utf-8")
    for banned in ("sqlite3", "open(", "datetime.now", "utcnow", "time.time"):
        assert banned not in source, "cost.py must not contain %r" % banned
    tree = ast.parse(source)
    modules = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    assert modules <= {"__future__", "datetime", "typing"}, modules
