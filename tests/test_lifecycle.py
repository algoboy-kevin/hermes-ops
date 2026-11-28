"""Pure tests for `lifecycle.py`: the plan body, the plan checks and the wait.

No store, no cli, no provider: every function here takes its inputs and returns a
value, so these tests drive `lifecycle` directly and never touch a db or a cloud.
"""

from __future__ import annotations

import pytest

import lifecycle
import model
import plan
import providers

NOW = "2026-11-27T12:00:00Z"
EXPIRY = "2026-11-27T12:15:00Z"


def _instance(provider_id="i-1", name="box-one", state="running", address=None):
    return providers.Instance(provider="aws", account="kevin", region="eu-west-1",
                              provider_id=provider_id, name=name, state=state,
                              address=address)


def _card(state="running", card_type="ec2"):
    return {"name": "box-one", "type": card_type, "account": "kevin",
            "region": "eu-west-1", "state": state}


def _mounts():
    return [
        {"product": "gms", "build_tag": "82ddc55", "source": "observed",
         "seen_at": NOW},
        {"product": "quant", "build_tag": "v3-1", "source": "declared", "seen_at": NOW},
    ]


def _proposal(kind="stop", card="box-one", *, applied_at=None, expires=EXPIRY):
    return {"id": "abc1234567", "kind": kind, "created_at": NOW, "expires_at": expires,
            "applied_at": applied_at, "body": {"verb": kind, "card": card}}


def test_billing_text_is_exact_for_every_card_type_and_verb():
    assert lifecycle.billing_text("ec2", "stop") == "compute stops; EBS volumes keep billing"
    assert lifecycle.billing_text("ec2", "start") == \
        "compute billing resumes; the public address will change"
    assert lifecycle.billing_text("droplet", "stop") == "a powered-off droplet still bills in full"
    assert lifecycle.billing_text("droplet", "start") == "compute billing resumes"
    with pytest.raises(ValueError):
        lifecycle.billing_text("ec2", "destroy")


def test_build_plan_body_carries_the_documented_keys_and_no_seen_at():
    body = lifecycle.build_plan_body(verb="stop", card=_card(), provider="aws",
                                     instance=_instance(), registry_state="running",
                                     mounts=_mounts())
    assert list(body) == ["verb", "card", "provider", "account", "region",
                          "provider_id", "name", "live_state", "registry_state",
                          "billing", "mounts", "services"]
    assert body == {
        "verb": "stop", "card": "box-one", "provider": "aws", "account": "kevin",
        "region": "eu-west-1", "provider_id": "i-1", "name": "box-one",
        "live_state": "running", "registry_state": "running",
        "billing": "compute stops; EBS volumes keep billing",
        "mounts": [
            {"product": "gms", "build_tag": "82ddc55", "source": "observed"},
            {"product": "quant", "build_tag": "v3-1", "source": "declared"},
        ],
        "services": [],
    }


def test_build_plan_body_keeps_a_missing_instance_name_as_none():
    body = lifecycle.build_plan_body(verb="start", card=_card(state="stopped"),
                                     provider="aws", instance=_instance(name=None),
                                     registry_state="stopped", mounts=[])
    assert body["name"] is None and body["mounts"] == []


def test_check_plan_refuses_a_plan_for_another_card():
    with pytest.raises(model.Refused) as excinfo:
        lifecycle.check_plan(_proposal(card="box-two"), "stop", "box-one", now=NOW)
    assert excinfo.value.rule == "plan_mismatch"
    assert str(excinfo.value) == (
        "plan abc1234567 is for stop box-two; try: hermes ops stop box-one"
    )


def test_check_plan_refuses_a_plan_for_another_verb():
    with pytest.raises(model.Refused) as excinfo:
        lifecycle.check_plan(_proposal(kind="start"), "stop", "box-one", now=NOW)
    assert excinfo.value.rule == "plan_mismatch"
    assert str(excinfo.value) == (
        "plan abc1234567 is for start box-one; try: hermes ops stop box-one"
    )


def test_check_plan_refuses_a_used_plan():
    with pytest.raises(model.Refused) as excinfo:
        lifecycle.check_plan(_proposal(applied_at=NOW), "stop", "box-one", now=NOW)
    assert excinfo.value.rule == "applied"
    assert str(excinfo.value) == (
        "plan abc1234567 was already used; try: hermes ops stop box-one"
    )


def test_check_plan_refuses_a_plan_exactly_at_its_expiry_second():
    proposal = _proposal(expires=plan.expires_at(NOW))
    assert proposal["expires_at"] == EXPIRY
    with pytest.raises(model.Refused) as excinfo:
        lifecycle.check_plan(proposal, "stop", "box-one", now=EXPIRY)
    assert excinfo.value.rule == "expired"
    assert str(excinfo.value) == (
        "plan abc1234567 expired at 2026-11-27T12:15:00Z; try: hermes ops stop box-one"
    )


def test_check_plan_returns_the_body_one_second_before_the_expiry():
    body = lifecycle.check_plan(_proposal(), "stop", "box-one",
                                now="2026-11-27T12:14:59Z")
    assert body == {"verb": "stop", "card": "box-one"}


class _Impl:
    """A provider whose describes walk a list and then repeat the last answer."""

    def __init__(self, instances):
        self.instances = list(instances)
        self.calls = []

    def describe(self, account, region, provider_id):
        self.calls.append((account, region, provider_id))
        if len(self.instances) > 1:
            return self.instances.pop(0)
        return self.instances[0]


def test_wait_for_returns_the_first_read_that_reaches_the_target(monkeypatch):
    sleeps = []
    monkeypatch.setattr(lifecycle, "sleep", lambda seconds: sleeps.append(seconds))
    impl = _Impl([_instance(state="running"), _instance(state="stopped")])

    live, reached = lifecycle.wait_for(impl, _card(), "i-1", "stopped")

    assert reached is True and live.state == "stopped"
    assert impl.calls == [("kevin", "eu-west-1", "i-1")] * 2
    assert sleeps == [5]


def test_wait_for_gives_up_after_six_reads_and_five_waits(monkeypatch):
    sleeps = []
    monkeypatch.setattr(lifecycle, "sleep", lambda seconds: sleeps.append(seconds))
    impl = _Impl([_instance(state="stopped")])

    live, reached = lifecycle.wait_for(impl, _card(state="stopped"), "i-1", "running")

    assert reached is False and live.state == "stopped"
    assert len(impl.calls) == 6
    assert sleeps == [5, 5, 5, 5, 5]


def test_wait_for_treats_a_provider_error_as_a_failed_read(monkeypatch):
    monkeypatch.setattr(lifecycle, "sleep", lambda seconds: None)
    impl = _Impl([_instance(state="stopped")])

    def denied(account, region, provider_id):
        impl.calls.append((account, region, provider_id))
        raise providers.ProviderError("describe", "denied by the stub", denied=True)

    impl.describe = denied

    live, reached = lifecycle.wait_for(impl, _card(state="stopped"), "i-1", "running")

    assert (live, reached) == (None, False)
    assert len(impl.calls) == 6


# --- OPS-25: the services the last check saw --------------------------------------

def test_services_list_splits_and_drops_empties():
    assert lifecycle.services_list(None) == []
    assert lifecycle.services_list("") == []
    assert lifecycle.services_list("  ") == []
    assert lifecycle.services_list("a") == ["a"]
    assert lifecycle.services_list("container:a,unit:b.service") == \
        ["container:a", "unit:b.service"]
    assert lifecycle.services_list(" a , ,b ") == ["a", "b"]

    card = dict(_card(), services="container:a,unit:b.service")
    stop = lifecycle.build_plan_body(verb="stop", card=card, provider="aws",
                                     instance=_instance(), registry_state="running",
                                     mounts=[])
    assert stop["services"] == ["container:a", "unit:b.service"]
    start = lifecycle.build_plan_body(
        verb="start", card=dict(_card(state="stopped"), services="container:a"),
        provider="aws", instance=_instance(state="stopped"),
        registry_state="stopped", mounts=[])
    assert start["services"] == []
