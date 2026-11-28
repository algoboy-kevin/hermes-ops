"""syncer.py tests: pure selection, reading and change building with stubs only.

Every store lives under tmp_path and every cloud call goes through StubProvider.
No process, no socket, no real ~/.hermes store.
"""

from __future__ import annotations

import pytest

import cloud
import model
import providers
import store
import syncer

NOW = "2026-11-27T12:00:00Z"


def _db(tmp_path):
    return store.connect(tmp_path / "ops.db")


def _card(con, name, *, kind="ec2", account="kevin", region="eu-west-1",
          state="running", incarnation=None, **observed):
    store.add_card(con, name, {"type": kind, "account": account, "region": region}, now=NOW)
    if state != "drafted":
        fields = {"state": "running"}
        fields.update(observed)
        store.observe_card(con, name, fields, how="seed", incarnation=incarnation, now=NOW)
        if state == "stopped":
            store.observe_card(con, name, {"state": "stopped"}, how="seed", now=NOW)
        if state == "destroyed":
            store.observe_card(con, name, {"state": "destroyed"}, how="seed", now=NOW)


def _inst(provider="aws", account="kevin", region="eu-west-1", provider_id="i-1", name=None,
          state="running", **extra):
    return providers.Instance(
        provider=provider, account=account, region=region, provider_id=provider_id,
        name=name, state=state, **extra,
    )


def _stub(kind, instances=(), regions=None, denied=()):
    stub = providers.StubProvider(provider=kind, instances=list(instances),
                                  regions=regions, denied=denied)
    providers.register(kind, stub)
    return stub


def test_parse_max_age_and_age_label():
    for text, seconds in (("30s", 30), ("5m", 300), ("2h", 7200), ("0s", 0)):
        assert syncer.parse_max_age(text) == seconds
    for text in ("5", "5d", "-1m", "m5", "5M", " 5m", "", None, 5):
        with pytest.raises(model.Refused) as excinfo:
            syncer.parse_max_age(text)
        assert excinfo.value.rule == "max_age"
    for seconds, label in ((0, "0s"), (59, "59s"), (60, "1m"), (3599, "59m"),
                           (3600, "1h"), (7260, "2h")):
        assert syncer.age_label(seconds) == label


def test_select_targets(tmp_path):
    con = _db(tmp_path)
    assert syncer.select_targets(con) == [
        syncer.Target("aws", "kevin"), syncer.Target("aws", "default"),
    ]
    _card(con, "do-card", kind="droplet", account="do-prod", region="sgp1")
    _card(con, "do-two", kind="droplet", account="do-2", region="nyc1", state="drafted")
    assert syncer.select_targets(con) == [
        syncer.Target("aws", "kevin"), syncer.Target("aws", "default"),
        syncer.Target("digitalocean", "do-2"), syncer.Target("digitalocean", "do-prod"),
    ]
    assert syncer.select_targets(con, account="kevin") == [syncer.Target("aws", "kevin")]
    assert syncer.select_targets(con, provider="digitalocean") == [
        syncer.Target("digitalocean", "do-2"), syncer.Target("digitalocean", "do-prod"),
    ]
    assert syncer.select_targets(con, account="do-prod", provider="digitalocean") == [
        syncer.Target("digitalocean", "do-prod"),
    ]
    assert syncer.select_targets(con, account="do-new", provider="digitalocean") == [
        syncer.Target("digitalocean", "do-new"),
    ]
    with pytest.raises(model.Refused) as excinfo:
        syncer.select_targets(con, account="no-such-account")
    assert excinfo.value.rule == "usage" and "--provider" in str(excinfo.value)
    with pytest.raises(model.Refused):
        syncer.select_targets(con, provider="gce")
    con.close()


def test_read_clouds_counts_calls_and_region_flag(tmp_path):
    con = _db(tmp_path)
    aws = _stub("aws", [_inst(account="kevin", region="eu-west-1"),
                        _inst(account="default", region="us-east-1", provider_id="i-2")],
                regions=["eu-west-1", "us-east-1"])
    targets = syncer.select_targets(con)
    reading = syncer.read_clouds(con, targets)
    assert [(s.provider, s.account, s.region) for s in reading.scopes] == [
        ("aws", "kevin", "eu-west-1"), ("aws", "kevin", "us-east-1"),
        ("aws", "default", "eu-west-1"), ("aws", "default", "us-east-1"),
    ]
    assert all(s.calls == 2 and s.denied == 0 and s.error is None for s in reading.scopes)
    assert (reading.calls, reading.denied, reading.unknown) == (8, 0, [])
    assert len(aws.calls) == 2 + 4      # one regions call per account, four list calls

    aws.calls.clear()
    reading = syncer.read_clouds(con, targets, region="eu-west-1")
    assert [s.region for s in reading.scopes] == ["eu-west-1", "eu-west-1"]
    assert all(s.calls == 1 for s in reading.scopes)
    assert [call[0] for call in aws.calls] == ["list_instances", "list_instances"]
    con.close()


def test_regions_denial_falls_back_and_is_unknown(tmp_path):
    con = _db(tmp_path)
    _card(con, "box", account="kevin", region="ap-southeast-1", incarnation="i-1")
    aws = _stub("aws", denied=("regions",))
    reading = syncer.read_clouds(con, [syncer.Target("aws", "kevin")])
    assert len(reading.unknown) == 1
    assert (reading.unknown[0]["call"], reading.unknown[0]["denied"]) == ("regions", True)
    assert [s.region for s in reading.scopes] == sorted(
        set(["ap-southeast-1"] + list(cloud.AWS_FALLBACK_REGIONS))
    )
    assert aws.calls[0][0] == "regions"
    assert all(s.calls == 2 and s.denied == 1 for s in reading.scopes)

    # DigitalOcean has no fallback list: only the regions its cards are in.
    _card(con, "do-card", kind="droplet", account="do-prod", region="sgp1",
          incarnation="d-1")
    _stub("digitalocean", denied=("regions",))
    do_reading = syncer.read_clouds(con, [syncer.Target("digitalocean", "do-prod")])
    assert [s.region for s in do_reading.scopes] == ["sgp1"]
    con.close()


def _full_reading(tmp_path):
    con = _db(tmp_path)
    _card(con, "box-one", incarnation="i-1", address="1.1.1.1", size_slug="t3.micro")
    _card(con, "box-two", incarnation="i-2")
    _card(con, "box-three", incarnation="i-3")
    _card(con, "box-four", incarnation="i-4")
    _card(con, "box-five", incarnation="i-5", state="stopped")
    aws = _stub("aws", [
        _inst(provider_id="i-1", name="box-one", state="stopped", address="2.2.2.2",
              size_slug="t3.small", cpu_count=4, launched_at="2026-11-27T09:00:00Z"),
        _inst(provider_id="i-9", name="box-two", state="running"),
        _inst(provider_id="i-11", name="stray-box", state="running"),
        _inst(provider_id="i-12", name="gone-box", state="destroyed"),
        _inst(provider_id="i-13", name="moving-box", state="transitioning"),
    ], regions=["eu-west-1", "us-east-1"], denied=("list_instances:us-east-1",))
    targets = [syncer.Target("aws", "kevin")]
    reading = syncer.read_clouds(con, targets)
    return con, aws, targets, reading


def test_build_changes_every_kind_and_matched(tmp_path):
    con, _aws, targets, reading = _full_reading(tmp_path)
    changes, matched = syncer.build_changes(con, reading)
    by_key = {(change["kind"], change.get("card"), change["field"]): change
              for change in changes}
    assert set(by_key) >= {
        ("observe", "box-one", "address"), ("observe", "box-one", "cpu_count"),
        ("observe", "box-one", "launched_at"),
        ("drift", "box-one", "state"), ("drift", "box-one", "size_slug"),
        ("new-incarnation", "box-two", "incarnation"),
        ("drift", "box-three", "state"), ("untracked", None, "untracked"),
        ("unknown", None, "list_instances"),
    }
    observe = by_key[("observe", "box-one", "address")]
    assert (observe["old"], observe["new"]) == ("1.1.1.1", "2.2.2.2")
    assert observe["provider_id"] == "i-1"
    assert by_key[("observe", "box-one", "cpu_count")]["new"] == 4
    assert by_key[("drift", "box-one", "state")]["old"] == "running"
    assert by_key[("drift", "box-one", "state")]["new"] == "stopped"
    assert by_key[("drift", "box-three", "state")]["new"] == "absent"
    assert by_key[("new-incarnation", "box-two", "incarnation")]["old"] == "i-2"
    assert by_key[("new-incarnation", "box-two", "incarnation")]["new"] == "i-9"
    untracked = [c for c in changes if c["kind"] == "untracked"]
    assert [c["provider_id"] for c in untracked] == ["i-11"]
    assert untracked[0]["new"] == "running" and untracked[0]["size"] is None
    unknown = by_key[("unknown", None, "list_instances")]
    assert unknown["new"] == "UNKNOWN" and unknown["denied"] is True
    assert "denied by the stub" in unknown["detail"]
    assert ("drift", "box-five", "state") in by_key   # stopped card in a failed region? no:
    # box-five is in eu-west-1, so it too drifts when its id is absent.
    required = {"kind", "card", "provider", "account", "region", "provider_id", "field",
                "old", "new", "detail"}
    assert all(required <= set(change) for change in changes)
    assert {"card": "box-one", "account": "kevin", "region": "eu-west-1"} in matched
    assert {"card": "box-two", "account": "kevin", "region": "eu-west-1"} in matched
    assert not [m for m in matched if m["card"] == "box-three"]
    con.close()


def test_id_ignores_order_and_detail_but_not_content(tmp_path):
    con, _aws, _targets, reading = _full_reading(tmp_path)
    changes, _matched = syncer.build_changes(con, reading)
    pid = syncer.changes_id(changes)
    reversed_with_detail = [dict(c, detail="different %d" % i)
                            for i, c in enumerate(reversed(changes))]
    assert syncer.changes_id(reversed_with_detail) == pid
    changed = [dict(c) for c in changes]
    changed[0]["new"] = "something-else"
    assert syncer.changes_id(changed) != pid
    kinds = [c["kind"] for c in syncer.sort_changes(reversed(changes))]
    ranks = {kind: i for i, kind in enumerate(
        ("observe", "new-incarnation", "drift", "untracked", "unknown")
    )}
    assert kinds == sorted(kinds, key=lambda kind: ranks[kind])
    con.close()


def test_same_cloud_same_id_and_size_observe_only_when_card_has_none(tmp_path):
    con = _db(tmp_path)
    _card(con, "box-one", incarnation="i-1")
    stub = _stub("aws", [
        _inst(provider_id="i-1", name="box-one", size_slug="t3.micro", address="1.2.3.4"),
    ], regions=["eu-west-1"])
    targets = [syncer.Target("aws", "kevin")]
    first, _ = syncer.build_changes(con, syncer.read_clouds(con, targets))
    second, _ = syncer.build_changes(con, syncer.read_clouds(con, targets))
    assert syncer.changes_id(first) == syncer.changes_id(second)
    assert [(c["kind"], c["field"]) for c in first] == [
        ("observe", "address"), ("observe", "size_slug"),
    ]

    # An ended incarnation id and a transitioning/destroyed instance are never untracked.
    store.observe_card(con, "box-one", {"state": "stopped"}, how="seed", now=NOW)
    store.observe_card(con, "box-one", {"state": "running"}, how="seed",
                       incarnation="i-2", now=NOW)
    stub.set_instances([
        _inst(provider_id="i-1", name="old-box"),
        _inst(provider_id="i-3", name="moving-box", state="transitioning"),
        _inst(provider_id="i-4", name="destroyed-box", state="destroyed"),
        _inst(provider_id="i-5", name="free-box"),
    ])
    changes, _ = syncer.build_changes(con, syncer.read_clouds(con, targets))
    assert [c["provider_id"] for c in changes if c["kind"] == "untracked"] == ["i-5"]
    con.close()


def test_body_of_shape(tmp_path):
    con, _aws, targets, reading = _full_reading(tmp_path)
    changes, _ = syncer.build_changes(con, reading)
    body = syncer.body_of(reading, changes, targets, "eu-west-1")
    assert body["targets"] == [{"provider": "aws", "account": "kevin"}]
    assert body["region"] == "eu-west-1"
    assert len(body["scopes"]) == 2
    assert body["scopes"][0] == {
        "provider": "aws", "account": "kevin", "region": "eu-west-1",
        "ok": True, "calls": 2, "denied": 0,
    }
    assert body["scopes"][1]["ok"] is False
    assert (body["calls"], body["denied"]) == (4, 1)
    assert body["changes"] == changes
    con.close()
