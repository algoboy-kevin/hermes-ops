"""Guarded start and stop: the plan body, the plan checks and the read-back wait.

No argparse, no printing, no store and no cloud: `cli.py` parses argv, opens the
store, calls the provider and prints. This module only builds the plan body from
facts it is handed, refuses a stored plan that is not this verb's or card's, is
already used or is expired, and polls `describe` until the instance reaches the
state the verb asked for. A failed read is never "gone", and every plan check is
pure, so the same stored plan always gives the same verdict (S3 section 6).
"""

from __future__ import annotations

import time
from typing import Optional, Tuple

try:
    from . import model, plan, providers
except ImportError:
    import model  # type: ignore[no-redef]
    import plan  # type: ignore[no-redef]
    import providers  # type: ignore[no-redef]

#: The billing sentence each (card type, verb) pair prints in its dry run: the
#: owner reads the cost of the verb before he approves it (S3 section 6.1).
BILLING = {
    ("ec2", "stop"): "compute stops; EBS volumes keep billing",
    ("ec2", "start"): "compute billing resumes; the public address will change",
    ("droplet", "stop"): "a powered-off droplet still bills in full",
    ("droplet", "start"): "compute billing resumes",
}

#: The state a card must be in for the verb to make sense ...
REQUIRED_STATE = {"start": "stopped", "stop": "running"}
#: ... and the state the verb leaves it in (what the wait polls for).
TARGET_STATE = {"start": "running", "stop": "stopped"}

#: Reads after the write call before the verb gives up and says "unconfirmed".
READS = 6
#: Seconds between those reads (a module seam tests replace with a no-op).
SLEEP_SECONDS = 5

sleep = time.sleep


def billing_text(card_type, verb) -> str:
    """The billing line for CARD_TYPE + VERB; a pair without one is a ValueError."""
    try:
        return BILLING[(card_type, verb)]
    except KeyError:
        raise ValueError("no billing line for %r %r" % (card_type, verb))


def services_list(text) -> list:
    """The `container:NAME`/`unit:NAME` entries `check` stored, in its sorted order."""
    if not text or not str(text).strip():
        return []
    return [part.strip() for part in str(text).split(",") if part.strip()]


def build_plan_body(*, verb, card, provider, instance, registry_state, mounts) -> dict:
    """The JSON-able body a dry run stores as a `start`/`stop` proposal (S3 6.1)."""
    return {
        "verb": verb,
        "card": card["name"],
        "provider": provider,
        "account": card["account"],
        "region": card["region"],
        "provider_id": instance.provider_id,
        "name": instance.name,
        "live_state": instance.state,
        "registry_state": registry_state,
        "billing": billing_text(card["type"], verb),
        "mounts": [
            {"product": row["product"], "build_tag": row["build_tag"],
             "source": row["source"]}
            for row in mounts
        ],
        "services": services_list(card.get("services")) if verb == "stop" else [],
    }


def check_plan(proposal, verb, name, *, now) -> dict:
    """Refuse a plan for another verb/card, an already used one, an expired one.

    Pure: it reads the stored row it is handed and returns its body. The expired
    test is the exact expiry second, so a plan is dead the moment it arrives there.
    """
    plan_id = proposal["id"]
    body = proposal["body"]
    hint = "try: hermes ops %s %s" % (verb, name)
    if proposal["kind"] != verb or body.get("card") != name:
        raise model.Refused(
            "plan_mismatch",
            "plan %s is for %s %s; %s" % (plan_id, proposal["kind"], body.get("card"), hint),
            field="plan",
        )
    if proposal["applied_at"] is not None:
        raise model.Refused(
            "applied", "plan %s was already used; %s" % (plan_id, hint), field="plan",
        )
    if plan.is_expired(proposal["expires_at"], now):
        raise model.Refused(
            "expired", "plan %s expired at %s; %s" % (plan_id, proposal["expires_at"], hint),
            field="plan",
        )
    return body


def wait_for(impl, card, provider_id, target) -> Tuple[Optional[object], bool]:
    """Read the instance up to READS times until it reports TARGET, sleeping between.

    Returns (last instance seen, reached). A ProviderError is a failed read, not a
    state: the verb keeps polling and reports `unconfirmed` rather than guessing.
    """
    live = None
    for attempt in range(READS):
        if attempt:
            sleep(SLEEP_SECONDS)
        try:
            live = impl.describe(card["account"], card["region"], provider_id)
        except providers.ProviderError:
            live = None
        if live is not None and live.state == target:
            return live, True
    return live, False
