"""View payload tests for the `ops` plugin.

`views.py` builds the plain dicts the CLI `list`/`show`/`lint` and the desktop page
API both print: one implementation, two consumers. Every fixture is seeded through
the store functions with fixed `now=` strings, so nothing depends on the wall clock.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import lifecycle
import model
import store
import views

NOW = "2026-11-27T12:00:00Z"

RECORD = "doctl compute droplet list"
DESCRIBE = "aws ec2 describe-instances"


def _seed(tmp_path):
    """gms-recorder (running, priced, mismatch), old-ec2 (stopped 48 h ago),
    draft-box (drafted, never observed), gone-box (destroyed)."""
    con = store.connect(tmp_path / "ops.db")

    store.add_card(
        con, "gms-recorder",
        {"type": "droplet", "account": "do-prod", "region": "sgp1", "purpose": "record calls"},
        now="2026-11-26T08:00:00Z",
    )
    store.set_card(
        con, "gms-recorder",
        {"running_rate": "1.20", "stopped_rate": "1.20", "rate_source": "manual"},
        mounts={"gms": "9f3a1c2"}, now="2026-11-26T09:00:00Z",
    )
    store.observe_card(
        con, "gms-recorder", {"state": "running", "address": "10.0.0.4"},
        how=RECORD, mounts={"gms": "82ddc55"}, incarnation="d-1", now="2026-11-27T09:00:00Z",
    )

    store.add_card(
        con, "old-ec2",
        {"type": "ec2", "account": "prod", "region": "ap-southeast-1", "purpose": "old box"},
        now="2026-11-24T08:00:00Z",
    )
    store.set_card(
        con, "old-ec2",
        {"running_rate": "0.50", "stopped_rate": "0.08", "rate_source": "catalog"},
        now="2026-11-24T09:00:00Z",
    )
    store.observe_card(
        con, "old-ec2", {"state": "running"}, how=DESCRIBE,
        incarnation="i-1", now="2026-11-25T09:00:00Z",
    )
    store.observe_card(
        con, "old-ec2", {"state": "stopped"}, how=DESCRIBE, now="2026-11-25T12:00:00Z",
    )

    store.add_card(
        con, "draft-box",
        {"type": "ec2", "account": "prod", "region": "ap-southeast-1", "purpose": "not yet"},
        now="2026-11-26T10:00:00Z",
    )
    store.add_card(
        con, "gone-box",
        {"type": "droplet", "account": "do-prod", "region": "sgp1"},
        now="2026-11-24T10:00:00Z",
    )
    store.observe_card(
        con, "gone-box", {"state": "destroyed"}, how=RECORD, now="2026-11-24T11:00:00Z",
    )
    return con


def _names(payload):
    return [card["name"] for card in payload["cards"]]


def _log_count(con):
    return con.execute("SELECT count(*) FROM change_log").fetchone()[0]


# --- card_view -----------------------------------------------------------------

def test_card_view_adds_the_derived_keys(tmp_path):
    con = _seed(tmp_path)
    card = store.get_card(con, "gms-recorder")
    view = views.card_view(con, card, now=NOW)

    assert view["dollars_per_day"] == 1.2
    assert view["rate_text"] == "$1.20/day (manual)"
    assert view["observed_age_s"] == 10800
    assert view["observed_text"] == "observed 3h ago"
    assert view["stale"] is False

    assert len(view["mounts"]) == 2
    assert view["mount_flags"] == model.mount_flags(view["mounts"])
    assert [(flag["product"], flag["observed"], flag["declared"]) for flag in view["mismatch"]] == [
        ("gms", "82ddc55", "9f3a1c2")
    ]

    for key, value in card.items():
        assert view[key] == value, key


# --- list_view -----------------------------------------------------------------

def test_list_view_summary(tmp_path):
    con = _seed(tmp_path)
    payload = views.list_view(con, now=NOW)

    assert _names(payload) == ["draft-box", "gms-recorder", "old-ec2"]
    summary = payload["summary"]
    assert summary["cards_total"] == 3
    assert summary["store_total"] == 4
    assert summary["by_state"] == {"drafted": 1, "running": 1, "stopped": 1, "destroyed": 1}
    assert summary["dollars_per_day"] == 1.28
    assert summary["unpriced"] == 0
    assert summary["stale"] == 2
    assert summary["stale_hours"] == 24


def test_list_view_filters(tmp_path):
    con = _seed(tmp_path)

    assert _names(views.list_view(con, now=NOW)) == ["draft-box", "gms-recorder", "old-ec2"]
    assert _names(views.list_view(con, include_destroyed=False, now=NOW)) == [
        "draft-box", "gms-recorder", "old-ec2"
    ]

    stopped = views.list_view(con, state="stopped", now=NOW)
    assert _names(stopped) == ["old-ec2"]
    assert stopped["summary"]["cards_total"] == 1

    destroyed = views.list_view(con, state="destroyed", now=NOW)
    assert _names(destroyed) == ["gone-box"]

    everything = views.list_view(con, include_destroyed=True, now=NOW)
    assert _names(everything) == ["draft-box", "gms-recorder", "gone-box", "old-ec2"]
    assert everything["summary"]["cards_total"] == 4


# --- card_detail ---------------------------------------------------------------

def test_card_detail_payload(tmp_path):
    con = _seed(tmp_path)
    payload = views.card_detail(con, "gms-recorder", now=NOW, log_limit=2)

    assert set(payload) == {"card", "classes", "incarnations", "log", "log_total", "command"}
    assert payload["card"]["name"] == "gms-recorder"
    assert payload["classes"]["state"] == "observed"
    assert payload["classes"]["purpose"] == "declared"
    assert set(payload["classes"]) == set(model.DECLARED) | set(model.OBSERVED)

    assert len(payload["log"]) == 2
    ids = [row["id"] for row in payload["log"]]
    assert ids == sorted(ids, reverse=True)
    assert payload["log_total"] == len(store.get_log(con, "gms-recorder", limit=10 ** 6))
    assert payload["log_total"] > 2
    assert [row["id"] for row in payload["log"]] == [
        row["id"] for row in store.get_log(con, "gms-recorder", limit=2)
    ]

    assert len(payload["incarnations"]) == 1
    assert payload["incarnations"][0]["provider_id"] == "d-1"
    assert payload["command"].startswith("hermes ops set gms-recorder ")


def test_card_detail_unknown_card_is_refused(tmp_path):
    con = _seed(tmp_path)
    with pytest.raises(model.Refused) as excinfo:
        views.card_detail(con, "absent-card", now=NOW)
    assert excinfo.value.rule == "unknown_card"
    assert excinfo.value.field == "name"


# --- lint ----------------------------------------------------------------------

def test_lint_findings(tmp_path):
    con = _seed(tmp_path)
    store.set_card(con, "gms-recorder", {"key_pointer": "/keys/missing.pem"},
                   now="2026-11-27T10:00:00Z")
    store.set_card(con, "old-ec2", {"key_pointer": "/keys/wide.pem"},
                   now="2026-11-27T10:00:00Z")
    store.set_card(con, "draft-box", {"key_pointer": "aws-profile-key"},
                   now="2026-11-27T10:00:00Z")
    store.add_card(
        con, "rate-less-box",
        {"type": "ec2", "account": "prod", "region": "ap-southeast-1"},
        now="2026-11-26T11:00:00Z",
    )
    store.observe_card(con, "rate-less-box", {"state": "running"}, how=DESCRIBE,
                       now="2026-11-27T11:00:00Z")
    # the public API cannot produce a non-drafted card without an observation
    con.execute("UPDATE card SET last_observed_at = NULL WHERE name = 'old-ec2'")

    seen = []

    def exists(path):
        seen.append(("exists", path))
        return path != "/keys/missing.pem"

    def mode(path):
        seen.append(("mode", path))
        return 0o644 if path == "/keys/wide.pem" else 0o600

    findings = views.lint_findings(con, exists=exists, mode=mode)

    assert findings
    assert all(set(finding) == {"card", "rule", "text"} for finding in findings)
    cards = [finding["card"] for finding in findings]
    assert cards == sorted(cards)
    assert "gone-box" not in cards  # destroyed cards are never linted

    def for_rule(card, rule):
        return [
            finding for finding in findings
            if finding["card"] == card and finding["rule"] == rule
        ]

    missing = for_rule("gms-recorder", "key_pointer")
    assert len(missing) == 1 and "missing" in missing[0]["text"]

    wide = for_rule("old-ec2", "key_pointer")
    assert len(wide) == 1 and "0o600" in wide[0]["text"]
    assert not [call for call in seen if "aws-profile-key" in call[1]]

    mismatch = for_rule("gms-recorder", "mismatch")
    assert len(mismatch) == 1
    assert "82ddc55" in mismatch[0]["text"] and "9f3a1c2" in mismatch[0]["text"]
    gms_view = views.card_view(con, store.get_card(con, "gms-recorder"), now=NOW)
    assert [flag["product"] for flag in gms_view["mismatch"]] == ["gms"]

    never = for_rule("old-ec2", "never_observed")
    assert len(never) == 1 and never[0]["text"] == "never observed"
    assert for_rule("draft-box", "never_observed") == []

    no_rates = for_rule("rate-less-box", "no_rates")
    assert len(no_rates) == 1
    assert no_rates[0]["text"] == "running with no rate for that state"


# --- read-only and clock rules -------------------------------------------------

def test_views_never_write(tmp_path):
    con = _seed(tmp_path)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    path = tmp_path / "ops.db"
    before_bytes = path.read_bytes()
    before_cards = store.list_cards(con, include_destroyed=True)
    before_log = _log_count(con)

    views.list_view(con, now=NOW)
    views.list_view(con, include_destroyed=True, now=NOW)
    views.card_detail(con, "gms-recorder", now=NOW)
    views.lint_findings(con, exists=lambda path: False, mode=lambda path: 0o644)

    assert store.list_cards(con, include_destroyed=True) == before_cards
    assert _log_count(con) == before_log
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert path.read_bytes() == before_bytes


def test_views_module_has_no_clock_calls():
    source = Path(views.__file__).read_text(encoding="utf-8")
    for needle in ("datetime.now", "utcnow", "time.time"):
        assert needle not in source, needle


# --- parent additions (review of OPS-11a): the four mutations the child's tests let survive ---

def _naked_running(con, name="naked-box"):
    store.add_card(con, name, {"type": "ec2", "account": "prod", "region": "ap-southeast-1"},
                   now="2026-11-27T09:00:00Z")
    store.observe_card(con, name, {"state": "running"}, how=DESCRIBE, incarnation="i-9",
                       now="2026-11-27T09:30:00Z")


def test_lint_flags_a_stopped_card_without_a_stopped_rate(tmp_path):
    con = _seed(tmp_path)
    store.add_card(con, "cold-box", {"type": "ec2", "account": "prod", "region": "ap-southeast-1",
                                     "running_rate": "0.50"}, now="2026-11-27T09:00:00Z")
    store.observe_card(con, "cold-box", {"state": "running"}, how=DESCRIBE, incarnation="i-8",
                       now="2026-11-27T09:10:00Z")
    store.observe_card(con, "cold-box", {"state": "stopped"}, how=DESCRIBE, now="2026-11-27T09:20:00Z")
    found = [f for f in views.lint_findings(con, exists=lambda p: True, mode=lambda p: 0o600)
             if f["card"] == "cold-box"]
    assert [(f["rule"], f["text"]) for f in found] == [("no_rates", "stopped with no rate for that state")]


def test_stale_hours_parameter_is_honoured(tmp_path):
    con = _seed(tmp_path)
    day = views.list_view(con, now=NOW, stale_hours=24)
    long = views.list_view(con, now=NOW, stale_hours=72)
    old_day = [c for c in day["cards"] if c["name"] == "old-ec2"][0]
    old_long = [c for c in long["cards"] if c["name"] == "old-ec2"][0]
    assert old_day["stale"] is True and old_long["stale"] is False
    assert "STALE" in old_day["observed_text"] and "STALE" not in old_long["observed_text"]
    assert day["summary"]["stale"] == 2 and long["summary"]["stale"] == 1
    assert long["summary"]["stale_hours"] == 72
    assert views.card_detail(con, "old-ec2", now=NOW, stale_hours=72)["card"]["stale"] is False


def test_lint_skips_destroyed_cards(tmp_path):
    con = _seed(tmp_path)
    store.set_card(con, "gone-box", {"key_pointer": "/nonexistent/gone.pem"}, now=NOW)
    findings = views.lint_findings(con, exists=lambda p: False, mode=lambda p: 0o644)
    assert all(f["card"] != "gone-box" for f in findings)
    store.set_card(con, "draft-box", {"key_pointer": "/nonexistent/draft.pem"}, now=NOW)
    findings = views.lint_findings(con, exists=lambda p: False, mode=lambda p: 0o644)
    assert any(f["card"] == "draft-box" and f["rule"] == "key_pointer" for f in findings)


def test_unpriced_counts_running_cards_without_rates(tmp_path):
    con = _seed(tmp_path)
    before = views.list_view(con, now=NOW)["summary"]
    _naked_running(con)
    after = views.list_view(con, now=NOW)["summary"]
    assert before["unpriced"] == 0 and after["unpriced"] == 1
    assert after["dollars_per_day"] == before["dollars_per_day"]
    assert after["cards_total"] == before["cards_total"] + 1


# --- commands: the copy-paste strings and their reasons (OPS-22 ruling 6) --------
#
# One pure function, no I/O: it reads a card dict and answers the six button strings
# and one reason per string it had to leave null. Every verb x state pair is pinned.

def _command_card(name="gms-recorder", state="running", account="do-prod", region="sgp1"):
    return {"name": name, "state": state, "account": account, "region": region}


SYNC = "hermes ops sync --account do-prod --region sgp1"

COMMAND_TABLE = {
    "running": {
        "sync": SYNC,
        "check": "hermes ops check gms-recorder",
        "ssh": "hermes ops ssh gms-recorder",
        "tunnel": "hermes ops tunnel gms-recorder -L 8080:localhost:80 --print",
        "start_plan": None,
        "stop_plan": "hermes ops stop gms-recorder",
    },
    "stopped": {
        "sync": SYNC,
        "check": None,
        "ssh": None,
        "tunnel": None,
        "start_plan": "hermes ops start gms-recorder",
        "stop_plan": None,
    },
    "drafted": {
        "sync": SYNC,
        "check": None,
        "ssh": None,
        "tunnel": None,
        "start_plan": None,
        "stop_plan": None,
    },
    "destroyed": {
        "sync": SYNC,
        "check": None,
        "ssh": None,
        "tunnel": None,
        "start_plan": None,
        "stop_plan": None,
    },
}

UNAVAILABLE_TABLE = {
    "running": ["gms-recorder is running; start needs stopped"],
    "stopped": [
        "gms-recorder is stopped; check needs running",
        "gms-recorder is stopped; ssh needs running",
        "gms-recorder is stopped; tunnel needs running",
        "gms-recorder is stopped; stop needs running",
    ],
    "drafted": [
        "gms-recorder is drafted; check needs running",
        "gms-recorder is drafted; ssh needs running",
        "gms-recorder is drafted; tunnel needs running",
        "gms-recorder is drafted; start needs stopped",
        "gms-recorder is drafted; stop needs running",
    ],
    "destroyed": [
        "gms-recorder is destroyed; check needs running",
        "gms-recorder is destroyed; ssh needs running",
        "gms-recorder is destroyed; tunnel needs running",
        "gms-recorder is destroyed; start needs stopped",
        "gms-recorder is destroyed; stop needs running",
    ],
}


def test_commands_tabulate_every_verb_against_every_state():
    for state, expected in COMMAND_TABLE.items():
        commands, unavailable = views.commands(_command_card(state=state))
        assert commands == expected, state
        assert list(unavailable.values()) == UNAVAILABLE_TABLE[state], state
        # one reason per null command, never one for an offered one
        nulls = [verb for verb, value in expected.items() if value is None]
        assert set(unavailable) == set(nulls), state   # keyed by the button it explains
        assert all("is %s;" % state in reason for reason in unavailable.values()), state


def test_commands_are_pure_and_read_the_required_states_from_lifecycle():
    assert views.lifecycle.REQUIRED_STATE == lifecycle.REQUIRED_STATE
    card = _command_card(state="stopped")
    assert views.commands(card) == views.commands(dict(card))
    assert views.commands(card)[0]["start_plan"] == "hermes ops start gms-recorder"
    assert lifecycle.REQUIRED_STATE == {"start": "stopped", "stop": "running"}


def test_commands_quote_a_name_a_shell_would_split():
    """A card name is validated shell-safe; a name that is not still gets quoted."""
    commands, unavailable = views.commands(_command_card(name="gms recorder"))
    assert commands["check"] == "hermes ops check 'gms recorder'"
    assert commands["ssh"] == "hermes ops ssh 'gms recorder'"
    assert commands["tunnel"] == (
        "hermes ops tunnel 'gms recorder' -L 8080:localhost:80 --print"
    )
    assert commands["stop_plan"] == "hermes ops stop 'gms recorder'"

    stopped, reasons = views.commands(_command_card(name="gms recorder", state="stopped"))
    assert stopped["start_plan"] == "hermes ops start 'gms recorder'"
    assert list(reasons.values()) == [
        "gms recorder is stopped; check needs running",
        "gms recorder is stopped; ssh needs running",
        "gms recorder is stopped; tunnel needs running",
        "gms recorder is stopped; stop needs running",
    ]
