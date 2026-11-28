"""cloud.py tests: exact argv, hand-written CLI JSON, and failure classification.

No test here calls `aws` or `doctl`. A fake runner records every argv and returns
hand-written payloads; the conftest bomb catches any call that forgets the runner.
"""

from __future__ import annotations

import json

import pytest

import cloud
import providers
import spawn

REGIONS_ARGV_AWS = (
    "aws", "--profile", "kevin", "--region", "us-east-1",
    "ec2", "describe-regions", "--output", "json",
)
LIST_ARGV_AWS = (
    "aws", "--profile", "kevin", "--region", "eu-west-1",
    "ec2", "describe-instances", "--output", "json",
)
REGIONS_ARGV_DO = (
    "doctl", "--context", "do-prod", "compute", "region", "list", "--output", "json",
)
LIST_ARGV_DO = (
    "doctl", "--context", "do-prod", "compute", "droplet", "list",
    "--region", "sgp1", "--output", "json",
)

AWS_PAYLOAD = {"Reservations": [{"Instances": [
    {
        "InstanceId": "i-1", "InstanceType": "t3.micro", "PublicIpAddress": "1.2.3.4",
        "LaunchTime": "2026-11-27T09:00:00+00:00",
        "CpuOptions": {"CoreCount": 2, "ThreadsPerCore": 2},
        "Tags": [{"Key": "name", "Value": "wrong"}, {"Key": "Name", "Value": "box-one"}],
        "State": {"Name": "running"},
    },
    {
        "InstanceId": "i-2", "InstanceType": "t3.small", "PublicIpAddress": "",
        "LaunchTime": "2026-11-27T10:30:00.000Z", "Tags": [],
        "State": {"Name": "stopped"},
    },
    {"InstanceId": "i-3", "InstanceType": "t2.nano", "Tags": [],
     "State": {"Name": "terminated"}},
    {"InstanceId": "i-4", "InstanceType": "t2.micro", "Tags": [],
     "State": {"Name": "pending"}},
]}]}

DO_PAYLOAD = [
    {
        "id": 101, "name": "box-one", "size_slug": "s-1vcpu-1gb", "vcpus": 1,
        "memory": 1024, "disk": 25,
        "networks": {"v4": [
            {"type": "private", "ip_address": "10.0.0.1"},
            {"type": "public", "ip_address": "1.2.3.4"},
        ]},
        "created_at": "2026-11-27T09:00:00Z", "region": {"slug": "sgp1"},
        "status": "active",
    },
    {
        "id": 102, "name": "box-two", "size_slug": "s-2vcpu-2gb", "vcpus": 2,
        "memory": 2048, "disk": 50, "networks": {"v4": []},
        "created_at": "2026-11-27T10:30:00Z", "region": {"slug": "sgp1"},
        "status": "off",
    },
    {"id": 103, "name": "gone", "size_slug": "s-1vcpu-1gb", "networks": {"v4": []},
     "created_at": "2026-11-27T11:00:00Z", "region": {"slug": "sgp1"},
     "status": "archive"},
    {"id": 104, "name": "new", "size_slug": "s-1vcpu-1gb", "networks": {"v4": []},
     "created_at": "2026-11-27T11:00:00Z", "region": {"slug": "sgp1"},
     "status": "new"},
]


class FakeRunner:
    """A runner keyed by the exact argv tuple; remembers every call and timeout."""

    def __init__(self, replies):
        self.replies = {tuple(argv): reply for argv, reply in replies}
        self.argv = []
        self.timeouts = []

    def __call__(self, argv, *, timeout):
        self.argv.append(tuple(argv))
        self.timeouts.append(timeout)
        reply = self.replies[tuple(argv)]
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _ok(payload):
    return spawn.Completed(0, json.dumps(payload))


def test_aws_argv_and_parser():
    runner = FakeRunner([
        (REGIONS_ARGV_AWS, _ok({"Regions": [{"RegionName": "eu-west-1"},
                                           {"RegionName": "us-east-1"}]})),
        (LIST_ARGV_AWS, _ok(AWS_PAYLOAD)),
    ])
    impl = cloud.AwsProvider(runner)
    assert impl.regions("kevin") == ["eu-west-1", "us-east-1"]
    found = impl.list_instances("kevin", "eu-west-1")
    assert runner.argv == [REGIONS_ARGV_AWS, LIST_ARGV_AWS]
    assert set(runner.timeouts) == {60}
    assert [(i.provider, i.account, i.region, i.provider_id) for i in found] == [
        ("aws", "kevin", "eu-west-1", "i-1"),
        ("aws", "kevin", "eu-west-1", "i-2"),
        ("aws", "kevin", "eu-west-1", "i-3"),
        ("aws", "kevin", "eu-west-1", "i-4"),
    ]
    first = found[0]
    assert (first.name, first.size_slug, first.address) == ("box-one", "t3.micro", "1.2.3.4")
    assert first.launched_at == "2026-11-27T09:00:00Z"
    assert (first.cpu_count, first.ram_mb, first.storage_gb) == (4, None, None)
    assert first.state == "running"
    assert (found[1].address, found[1].name, found[1].cpu_count) == (None, None, None)
    assert found[1].launched_at == "2026-11-27T10:30:00Z"
    assert [i.state for i in found[2:]] == ["destroyed", "transitioning"]
    assert found[1].as_dict()["provider_id"] == "i-2"


def test_do_argv_and_parser():
    runner = FakeRunner([
        (REGIONS_ARGV_DO, _ok([
            {"slug": "sgp1", "available": True},
            {"slug": "nyc1", "available": False},
            {"slug": "ams3", "available": True},
        ])),
        (LIST_ARGV_DO, _ok(DO_PAYLOAD)),
    ])
    impl = cloud.DoProvider(runner)
    assert impl.regions("do-prod") == ["ams3", "sgp1"]
    found = impl.list_instances("do-prod", "sgp1")
    assert runner.argv == [REGIONS_ARGV_DO, LIST_ARGV_DO]
    assert set(runner.timeouts) == {60}
    first = found[0]
    assert (first.provider, first.account, first.region, first.provider_id) == (
        "digitalocean", "do-prod", "sgp1", "101",
    )
    assert (first.name, first.size_slug, first.address) == (
        "box-one", "s-1vcpu-1gb", "1.2.3.4",
    )
    assert (first.cpu_count, first.ram_mb, first.storage_gb) == (1, 1024, 25)
    assert first.launched_at == "2026-11-27T09:00:00Z"
    assert [i.state for i in found] == ["running", "stopped", "destroyed", "transitioning"]


@pytest.mark.parametrize("stderr", [
    "An error occurred (UnauthorizedOperation) when calling the DescribeInstances operation",
    "An error occurred (AccessDenied) when calling the DescribeRegions operation",
    "An error occurred (AuthFailure): credentials are invalid",
    "An error occurred (UnauthorizedAccess)",
    "An error occurred (OptInRequired): enable the region",
])
def test_aws_denial_wording(stderr):
    runner = FakeRunner([(LIST_ARGV_AWS, spawn.Completed(1, "", stderr + "\nsecond line"))])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).list_instances("kevin", "eu-west-1")
    assert excinfo.value.denied is True
    assert excinfo.value.call == "list_instances"
    assert str(stderr)[:200] in str(excinfo.value)
    assert "second line" not in str(excinfo.value)


@pytest.mark.parametrize("stderr", [
    "Error: 401 unauthorized", "Error: 403 forbidden", "unable to authenticate",
    "FORBIDDEN for this token",
])
def test_do_denial_wording_is_case_insensitive(stderr):
    runner = FakeRunner([(LIST_ARGV_DO, spawn.Completed(2, "", stderr))])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.DoProvider(runner).list_instances("do-prod", "sgp1")
    assert excinfo.value.denied is True
    assert excinfo.value.call == "list_instances"


def test_nondenial_bad_json_and_spawn_failures():
    runner = FakeRunner([(LIST_ARGV_AWS, spawn.Completed(255, "", "bad gateway"))])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).list_instances("kevin", "eu-west-1")
    assert (excinfo.value.denied, excinfo.value.call) == (False, "list_instances")

    runner = FakeRunner([(LIST_ARGV_AWS, spawn.Completed(0, "not json"))])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).list_instances("kevin", "eu-west-1")
    assert excinfo.value.denied is False
    assert "unreadable output" in str(excinfo.value)

    for kind in ("timeout", "missing"):
        runner = FakeRunner([(REGIONS_ARGV_AWS, cloud.spawn.SpawnError(kind))])
        with pytest.raises(providers.ProviderError) as excinfo:
            cloud.AwsProvider(runner).regions("kevin")
        assert (excinfo.value.denied, excinfo.value.call) == (False, "regions")
        assert kind in str(excinfo.value)


def test_runner_is_looked_up_at_call_time_and_bomb_is_exercised():
    def fake(argv, *, timeout):
        return _ok({"Regions": [{"RegionName": "eu-west-1"}]})

    monkeypatch_spawn = spawn.run_command
    try:
        spawn.run_command = fake
        assert cloud.AwsProvider().regions("kevin") == ["eu-west-1"]
    finally:
        spawn.run_command = monkeypatch_spawn

    with pytest.raises(AssertionError, match="a test must not start a process"):
        cloud.AwsProvider().regions("kevin")


def test_ensure_registered_preserves_a_stub_and_rejects_unknown_kinds():
    stub = providers.StubProvider(provider="aws")
    providers.register("aws", stub)
    cloud.ensure_registered("aws")
    assert providers.get("aws") is stub

    cloud.ensure_registered("digitalocean")
    assert isinstance(providers.get("digitalocean"), cloud.DoProvider)
    cloud.ensure_registered("digitalocean")
    assert isinstance(providers.get("digitalocean"), cloud.DoProvider)
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.ensure_registered("gce")
    assert excinfo.value.denied is False


def test_real_providers_no_longer_raise_not_implemented_for_describe_start_stop():
    aws_id = "i-0abc1234def567890"
    aws_runner = FakeRunner([
        (("aws", "--profile", "kevin", "--region", "eu-west-1", "ec2",
          "describe-instances", "--instance-ids", aws_id, "--output", "json"),
         _ok(AWS_PAYLOAD)),
        (("aws", "--profile", "kevin", "--region", "eu-west-1", "ec2",
          "start-instances", "--instance-ids", aws_id, "--output", "json"),
         _ok({"StartingInstances": []})),
        (("aws", "--profile", "kevin", "--region", "eu-west-1", "ec2",
          "stop-instances", "--instance-ids", aws_id, "--output", "json"),
         _ok({"StoppingInstances": []})),
    ])
    aws = cloud.AwsProvider(aws_runner)
    assert aws.describe("kevin", "eu-west-1", aws_id).state == "running"
    assert aws.start("kevin", "eu-west-1", aws_id) is None
    assert aws.stop("kevin", "eu-west-1", aws_id) is None

    do_id = "98765432"
    do_runner = FakeRunner([
        (("doctl", "--context", "do-prod", "compute", "droplet", "get", do_id,
          "--output", "json"), _ok(DO_PAYLOAD[0])),
        (("doctl", "--context", "do-prod", "compute", "droplet-action", "power-on",
          do_id, "--output", "json"), _ok({"action": {"id": 1}})),
        (("doctl", "--context", "do-prod", "compute", "droplet-action", "shutdown",
          do_id, "--output", "json"), _ok({"action": {"id": 2}})),
    ])
    do = cloud.DoProvider(do_runner)
    assert do.describe("do-prod", "sgp1", do_id).state == "running"
    assert do.start("do-prod", "sgp1", do_id) is None
    assert do.stop("do-prod", "sgp1", do_id) is None
    with pytest.raises(NotImplementedError):
        do.ingress_sources("do-prod", "sgp1", do_id)


def test_constants_are_exact():
    assert cloud.AWS_PROFILES == ("kevin", "default")
    assert cloud.AWS_FALLBACK_REGIONS == (
        "us-east-1", "us-east-2", "us-west-1", "us-west-2", "eu-west-1", "eu-west-2",
        "eu-west-3", "eu-central-1", "eu-north-1", "ap-south-1", "ap-northeast-1",
        "ap-northeast-2", "ap-northeast-3", "ap-southeast-1", "ap-southeast-2",
        "ca-central-1", "sa-east-1",
    )
