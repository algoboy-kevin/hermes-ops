"""Pure cost and age helpers for the `ops` plugin.

Nothing here reads the store, a file or the clock: the caller passes the card dicts
and the current stamp, so `list` and the desktop page can compute the same figures
offline. Rates are an estimate, never billing (S2).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


def dollars_per_day(card) -> Optional[float]:
    """Current $/day for one card: running/stopped use their own rate, the rest are 0."""
    state = card.get("state")
    if state == "running":
        rate = card.get("running_rate")
    elif state == "stopped":
        rate = card.get("stopped_rate")
    elif state in ("drafted", "destroyed"):
        return 0.0
    else:
        return None
    if rate is None:
        return None
    return float(rate)


def format_rate(card) -> str:
    """One card's figure: `$1.20/day (manual)`, `$0.00/day`, or `?` when unknown."""
    value = dollars_per_day(card)
    if value is None:
        return "?"
    text = "$%.2f/day" % value
    source = card.get("rate_source")
    if isinstance(source, str) and source:
        text += " (%s)" % source
    return text


def fleet_summary(cards) -> dict:
    """Sum the known figures and count the unpriced cards over the cards shown."""
    items = list(cards)
    total = 0.0
    unpriced = 0
    for card in items:
        value = dollars_per_day(card)
        if value is None:
            unpriced += 1
        else:
            total += value
    return {
        "dollars_per_day": round(total, 6),
        "unpriced": unpriced,
        "cards_total": len(items),
    }


def fleet_line(summary) -> str:
    """The `list` tail line; "cards" stays plural even for one (fixed wording)."""
    return "fleet: $%.2f/day (estimate), %d cards, %d unpriced" % (
        summary["dollars_per_day"],
        summary["cards_total"],
        summary["unpriced"],
    )


def parse_utc(text) -> datetime:
    """Parse the store's `%Y-%m-%dT%H:%M:%SZ` stamp into an aware UTC datetime."""
    if not isinstance(text, str):
        raise ValueError("not a timestamp: %r" % (text,))
    parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    return parsed.replace(tzinfo=timezone.utc)


def age_seconds(last_observed_at, now) -> Optional[int]:
    """Whole seconds between an observation stamp and `now`; a future stamp gives 0."""
    if last_observed_at is None or last_observed_at == "":
        return None
    seconds = int((parse_utc(now) - parse_utc(last_observed_at)).total_seconds())
    if seconds < 0:
        return 0
    return seconds


def is_stale(last_observed_at, now, hours=24) -> bool:
    """Stale when never observed, or strictly older than `hours`; equal is fresh."""
    age = age_seconds(last_observed_at, now)
    if age is None:
        return True
    return age > hours * 3600


def age_text(last_observed_at, now) -> str:
    """Human age: `never`, `just now`, `5m ago`, `3h ago`, `2d ago`."""
    seconds = age_seconds(last_observed_at, now)
    if seconds is None:
        return "never"
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return "%dm ago" % (seconds // 60)
    if seconds < 86400:
        return "%dh ago" % (seconds // 3600)
    return "%dd ago" % (seconds // 86400)


def observed_text(last_observed_at, now, hours=24) -> str:
    """The `observed` column: `observed 3h ago`, `observed 2d ago STALE`, `never STALE`."""
    if last_observed_at is None or last_observed_at == "":
        return "never STALE"
    text = "observed " + age_text(last_observed_at, now)
    if is_stale(last_observed_at, now, hours):
        text += " STALE"
    return text
