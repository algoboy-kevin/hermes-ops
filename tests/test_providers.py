"""providers.py tests: the interface, the scriptable stub and the registry.

Nothing here touches a cloud, a process or a socket: the stub is the only
implementation that exists at import, and the real ones belong to OPS-5.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import providers
from providers import Instance

PROVIDER_SOURCE = Path(__file__).resolve().parent.parent / "providers.py"


def _inst(provider="aws", account="prod", region="eu-west-1", provider_id="i-1", **extra):
    return Instance(provider=provider, account=account, region=region,
                    provider_id=provider_id, **extra)


def test_stub_lists_by_account_and_region():
    stub = providers.StubProvider(instances=[
        _inst(provider_id="i-1", region="eu-west-1"),
        _inst(provider_id="i-2", region="us-east-1"),
        _inst(provider_id="i-3", account="other"),
        _inst(provider="digitalocean", provider_id="d-1", region="sgp1"),
    ])
    eu = stub.list_instances("prod", "eu-west-1")
    assert [instance.provider_id for instance in eu] == ["i-1"]
    assert eu[0].as_dict()["provider_id"] == "i-1"
    assert [i.provider_id for i in stub.list_instances("prod", "us-east-1")] == ["i-2"]
    assert [i.provider_id for i in stub.list_instances("other", "eu-west-1")] == ["i-3"]
    assert stub.list_instances("prod", "nowhere") == []
    assert stub.list_instances("no-such-account", "eu-west-1") == []
    assert stub.calls[0] == ("list_instances", "prod", "eu-west-1", None)
    assert len(stub.calls) == 5

    assert stub.regions("prod") == ["eu-west-1", "sgp1", "us-east-1"]
    assert stub.regions("other") == ["eu-west-1"]
    assert providers.StubProvider(instances=[_inst()], regions=["a", "b"]).regions("prod") == [
        "a", "b",
    ]


def test_describe_none_is_not_found_only_in_that_region():
    stub = providers.StubProvider(instances=[_inst(provider_id="i-1", region="eu-west-1")])
    found = stub.describe("prod", "eu-west-1", "i-1")
    assert isinstance(found, Instance)
    assert (found.provider, found.account, found.region) == ("aws", "prod", "eu-west-1")
    assert stub.describe("prod", "us-east-1", "i-1") is None
    assert stub.describe("prod", "eu-west-1", "i-9") is None
    assert stub.describe("other", "eu-west-1", "i-1") is None


def test_denied_call_raises_provider_error_with_denied_true():
    stub = providers.StubProvider(
        instances=[_inst(provider_id="i-1", region="eu-west-1"),
                   _inst(provider_id="i-2", region="us-east-1")],
        denied=("describe", "list_instances:eu-west-1"),
    )
    with pytest.raises(providers.ProviderError) as excinfo:
        stub.describe("prod", "eu-west-1", "i-1")
    assert excinfo.value.denied is True
    assert excinfo.value.call == "describe"
    assert str(excinfo.value) == "describe: denied by the stub"

    with pytest.raises(providers.ProviderError) as excinfo:
        stub.list_instances("prod", "eu-west-1")
    assert excinfo.value.denied is True
    assert excinfo.value.call == "list_instances"

    # the other region still answers: a denial is never absence everywhere
    assert [i.provider_id for i in stub.list_instances("prod", "us-east-1")] == ["i-2"]


def test_calls_are_recorded_before_a_raise():
    stub = providers.StubProvider(instances=[_inst()], denied=("start",))
    with pytest.raises(providers.ProviderError):
        stub.start("prod", "eu-west-1", "i-1")
    assert stub.calls == [("start", "prod", "eu-west-1", "i-1")]


def test_start_and_stop_change_state_and_address():
    stub = providers.StubProvider(
        instances=[_inst(provider_id="i-1", state="stopped")], start_address="10.1.1.1",
    )
    stub.start("prod", "eu-west-1", "i-1")
    listed = stub.list_instances("prod", "eu-west-1")
    assert listed[0].state == "running"
    assert listed[0].address == "10.1.1.1"

    stub.stop("prod", "eu-west-1", "i-1")
    listed = stub.list_instances("prod", "eu-west-1")
    assert listed[0].state == "stopped"
    assert listed[0].address == "10.1.1.1"      # stop keeps the last address

    quiet = providers.StubProvider(instances=[_inst(provider_id="i-2", state="stopped")])
    quiet.start("prod", "eu-west-1", "i-2")
    assert quiet.list_instances("prod", "eu-west-1")[0].address is None


def test_start_unknown_id_raises_not_denied():
    stub = providers.StubProvider(instances=[_inst()])
    with pytest.raises(providers.ProviderError) as excinfo:
        stub.start("prod", "eu-west-1", "i-9")
    assert excinfo.value.denied is False
    assert excinfo.value.call == "start"
    assert "no such instance" in str(excinfo.value)

    with pytest.raises(providers.ProviderError) as excinfo:
        stub.stop("prod", "eu-west-1", "i-9")
    assert excinfo.value.denied is False
    assert excinfo.value.call == "stop"


def test_set_instances_changes_what_the_next_call_sees():
    stub = providers.StubProvider(instances=[_inst(provider_id="i-1")])
    assert stub.describe("prod", "eu-west-1", "i-1") is not None
    stub.set_instances([_inst(provider_id="i-2")])
    assert stub.describe("prod", "eu-west-1", "i-1") is None
    assert stub.describe("prod", "eu-west-1", "i-2") is not None


def test_interface_methods_raise_not_implemented():
    bare = providers.Provider()
    calls = [
        ("Provider.regions", lambda: bare.regions("prod")),
        ("Provider.list_instances", lambda: bare.list_instances("prod", "eu-west-1")),
        ("Provider.describe", lambda: bare.describe("prod", "eu-west-1", "i-1")),
        ("Provider.start", lambda: bare.start("prod", "eu-west-1", "i-1")),
        ("Provider.stop", lambda: bare.stop("prod", "eu-west-1", "i-1")),
    ]
    for message, call in calls:
        with pytest.raises(NotImplementedError) as excinfo:
            call()
        assert str(excinfo.value) == message


def test_registry_starts_empty_get_raises_register_and_reset():
    assert providers._REGISTRY == {}
    with pytest.raises(providers.ProviderError) as excinfo:
        providers.get("aws")
    assert excinfo.value.call == "get"
    assert excinfo.value.denied is False
    assert "no provider registered for 'aws'" in str(excinfo.value)

    stub = providers.StubProvider()
    try:
        providers.register("aws", stub)
        assert providers.get("aws") is stub
    finally:
        providers.reset()
    assert providers._REGISTRY == {}


def test_provider_kind_for_types():
    assert providers.PROVIDER_OF_TYPE == {"ec2": "aws", "droplet": "digitalocean"}
    assert providers.INSTANCE_STATES == ("running", "stopped", "destroyed", "transitioning")
    assert providers.provider_kind_for("ec2") == "aws"
    assert providers.provider_kind_for("droplet") == "digitalocean"
    with pytest.raises(ValueError):
        providers.provider_kind_for("gce")


def test_providers_module_has_no_process_or_network_access():
    text = PROVIDER_SOURCE.read_text(encoding="utf-8")
    for token in ("subprocess", "socket", "os.environ", "urllib", "http"):
        assert token not in text, token


# --- OPS-26: the ingress interface and the stub's scripted answer ------------------

def test_stub_ingress_sources_answers_from_the_script_and_records_the_call():
    stub = providers.StubProvider(instances=[_inst(provider_id="i-1")])
    assert stub.ingress_sources("prod", "eu-west-1", "i-1") == providers.Ingress()
    assert stub.calls[-1] == ("ingress_sources", "prod", "eu-west-1", "i-1")

    stub.set_ingress("i-1", "sg-123", ("198.51.100.0/28",))
    assert stub.ingress_sources("prod", "eu-west-1", "i-1") == providers.Ingress(
        group_id="sg-123", sources=("198.51.100.0/28",))
    assert stub.calls[-1] == ("ingress_sources", "prod", "eu-west-1", "i-1")


def test_stub_ingress_sources_denies_like_every_other_call():
    stub = providers.StubProvider(instances=[_inst(provider_id="i-1")],
                                  denied=("ingress_sources",))
    with pytest.raises(providers.ProviderError) as excinfo:
        stub.ingress_sources("prod", "eu-west-1", "i-1")
    assert excinfo.value.call == "ingress_sources"
    assert excinfo.value.denied is True
    assert stub.calls == [("ingress_sources", "prod", "eu-west-1", "i-1")]


def test_stub_ingress_sources_refuses_an_id_it_does_not_hold():
    stub = providers.StubProvider(instances=[_inst(provider_id="i-1")])
    with pytest.raises(providers.ProviderError) as excinfo:
        stub.ingress_sources("prod", "eu-west-1", "i-9")
    assert excinfo.value.denied is False
    assert str(excinfo.value) == "ingress_sources: no such instance"
    assert stub.calls == [("ingress_sources", "prod", "eu-west-1", "i-9")]


def test_base_provider_ingress_sources_raises_not_implemented():
    with pytest.raises(NotImplementedError) as excinfo:
        providers.Provider().ingress_sources("prod", "eu-west-1", "i-1")
    assert str(excinfo.value) == "Provider.ingress_sources"
