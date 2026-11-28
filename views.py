"""Plain-dict payloads for the `ops` CLI and the desktop page.

One implementation, two consumers: `list`, `show` and `lint` print these dicts here,
and the page API serves them there, so the figures cannot drift apart. Nothing in
this module writes to the store, and no function reads the clock on its own: `now`
is a parameter whose only default is `store.now_utc()` inside `list_view` and
`card_detail`.
"""

from __future__ import annotations

import os
import shlex
from typing import Callable, List, Optional, Tuple

try:
    from . import cost, lifecycle, model, store
except ImportError:
    import cost  # type: ignore[no-redef]
    import lifecycle  # type: ignore[no-redef]
    import model  # type: ignore[no-redef]
    import store  # type: ignore[no-redef]


COMMAND_TEMPLATE = "hermes ops set %s FIELD=VALUE [--mount PRODUCT=TAG] [--note TEXT]"

#: What the page's tunnel button offers: `--print` so a pasted command never hangs.
TUNNEL_FORWARD = "-L 8080:localhost:80 --print"
#: The state each guarded verb needs; `start`/`stop` read it from `lifecycle` below.
PROBE_STATE = "running"
#: The word each button prints in its reason line (the page's own labels).
COMMAND_WORDS = {
    "sync": "sync", "check": "check", "ssh": "ssh", "tunnel": "tunnel",
    "start_plan": "start", "stop_plan": "stop",
}


def commands(card) -> Tuple[dict, dict]:
    """The six copy-paste strings for CARD and, per string left null, its reason (keyed by
    the command's own key, so the page can put it on that button as a tooltip).

    Pure -- a card dict in, (commands, unavailable) out: no store, no clock, no I/O.
    `start_plan`/`stop_plan` read their required state from `lifecycle.REQUIRED_STATE`,
    the same table the verbs check, so the page cannot offer a verb that would refuse.
    The name goes through `shlex.quote`: a validated card name comes back unchanged,
    and a name a shell would split is quoted (tested).
    """
    raw = str(card.get("name") or "")
    name = shlex.quote(raw)
    state = card.get("state")
    required = {
        "check": PROBE_STATE,
        "ssh": PROBE_STATE,
        "tunnel": PROBE_STATE,
        "start_plan": lifecycle.REQUIRED_STATE["start"],
        "stop_plan": lifecycle.REQUIRED_STATE["stop"],
    }
    offered = {
        "sync": "hermes ops sync --account %s --region %s"
                % (card.get("account"), card.get("region")),
        "check": "hermes ops check %s" % name,
        "ssh": "hermes ops ssh %s" % name,
        "tunnel": "hermes ops tunnel %s %s" % (name, TUNNEL_FORWARD),
        "start_plan": "hermes ops start %s" % name,
        "stop_plan": "hermes ops stop %s" % name,
    }
    # sync is always offered; every other verb only in the state that makes it work.
    available = {
        verb: (None if verb != "sync" and state != required[verb] else text)
        for verb, text in offered.items()
    }
    unavailable = {
        verb: "%s is %s; %s needs %s" % (raw, state, COMMAND_WORDS[verb], required[verb])
        for verb, text in available.items()
        if text is None
    }
    return available, unavailable


def card_view(con, card, *, now, stale_hours=24) -> dict:
    """One card dict plus the figures every consumer prints: rate, mounts, age, stale."""
    mounts = store.get_mounts(con, card["name"])
    mount_flags = model.mount_flags(mounts)
    view = dict(card)
    view["dollars_per_day"] = cost.dollars_per_day(card)
    view["rate_text"] = cost.format_rate(card)
    view["mounts"] = mounts
    view["mount_flags"] = mount_flags
    view["mismatch"] = [flag for flag in mount_flags if flag["status"] == "mismatch"]
    view["observed_age_s"] = cost.age_seconds(card["last_observed_at"], now)
    view["observed_text"] = cost.observed_text(card["last_observed_at"], now, stale_hours)
    view["stale"] = cost.is_stale(card["last_observed_at"], now, stale_hours)
    return view


def list_view(con, *, state=None, include_destroyed=False, now=None, stale_hours=24) -> dict:
    """The `list` payload: the cards shown, plus a summary over the whole store."""
    if now is None:
        now = store.now_utc()
    shown = [
        card_view(con, card, now=now, stale_hours=stale_hours)
        for card in store.list_cards(con, state=state, include_destroyed=include_destroyed)
    ]
    every_card = store.list_cards(con, include_destroyed=True)
    fleet = cost.fleet_summary(shown)
    by_state = {value: 0 for value in model.STATES}
    for card in every_card:
        if card["state"] in by_state:
            by_state[card["state"]] += 1
    return {
        "cards": shown,
        "summary": {
            "cards_total": len(shown),
            "store_total": len(every_card),
            "dollars_per_day": fleet["dollars_per_day"],
            "unpriced": fleet["unpriced"],
            "stale": sum(1 for card in shown if card["stale"]),
            "by_state": by_state,
            "stale_hours": stale_hours,
        },
    }


def card_detail(con, name, *, now=None, stale_hours=24, log_limit=50) -> dict:
    """The `show` payload: the card view, field classes, incarnations and its log."""
    if now is None:
        now = store.now_utc()
    card = store.get_card(con, name)
    if card is None:
        raise model.Refused("unknown_card", "no card named %r" % (name,), field="name")
    return {
        "card": card_view(con, card, now=now, stale_hours=stale_hours),
        "classes": {
            field: model.owner_of(field) for field in model.DECLARED + model.OBSERVED
        },
        "incarnations": store.get_incarnations(con, name),
        "log": store.get_log(con, name, limit=log_limit),
        "log_total": store.count_log(con, name),
        "command": COMMAND_TEMPLATE % name,
    }


def lint_findings(con, *, exists: Optional[Callable] = None,
                  mode: Optional[Callable] = None) -> List[dict]:
    """The `lint` payload: one {card, rule, text} dict per problem, by card name.

    `exists`/`mode` are injected so a test can describe a key file without one; the
    key-pointer rule only ever stats, it never reads a file's content.
    """
    check_exists = os.path.exists if exists is None else exists
    check_mode = (lambda path: os.stat(path).st_mode & 0o777) if mode is None else mode
    findings = []

    def add(rule: str, text: str) -> None:
        findings.append({"card": card["name"], "rule": rule, "text": text})

    # Destroyed cards are history: they keep their row, mounts and log, but not a lint.
    for card in store.list_cards(con, include_destroyed=False):
        pointer = model.key_pointer_finding(
            card["key_pointer"], exists=check_exists, mode=check_mode
        )
        if pointer is not None:
            add("key_pointer", pointer)
        for flag in model.mount_flags(store.get_mounts(con, card["name"])):
            if flag["status"] == "mismatch":
                add(
                    "mismatch",
                    "%s: observed %s != declared %s"
                    % (flag["product"], flag["observed"], flag["declared"]),
                )
        # Only a damaged row can be non-drafted with no observation: every state
        # change goes through `observe`, which always stamps.
        if card["state"] != "drafted" and card["last_observed_at"] is None:
            add("never_observed", "never observed")
        if card["state"] == "running" and card["running_rate"] is None:
            add("no_rates", "running with no rate for that state")
        if card["state"] == "stopped" and card["stopped_rate"] is None:
            add("no_rates", "stopped with no rate for that state")
    return findings
