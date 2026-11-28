"""OPS-24: the real providers' describe/start/stop (and AWS ingress_sources).

No test here calls `aws` or `doctl`: every provider is handed a fake runner that
records the exact argv and answers hand-written CLI JSON. The conftest bomb stays,
so a provider that forgot its runner fails loudly before any process starts. The
argv a start or stop sends is billed and state-changing, so each one is pinned in
full, an id is checked before any argv exists, and a write call is made at most
once.
"""

from __future__ import annotations

import json

import pytest

import cli
import cloud
import lifecycle
import providers
import spawn
import store

AWS_ID = "i-0abc1234def567890"
DO_ID = "98765432"
NAME = "box-one"
NOW = "2026-11-27T12:00:00Z"

AWS_DESCRIBE_ARGV = (
    "aws", "--profile", "kevin", "--region", "eu-west-1",
    "ec2", "describe-instances", "--instance-ids", AWS_ID, "--output", "json",
)
AWS_START_ARGV = (
    "aws", "--profile", "kevin", "--region", "eu-west-1",
    "ec2", "start-instances", "--instance-ids", AWS_ID, "--output", "json",
)
AWS_STOP_ARGV = (
    "aws", "--profile", "kevin", "--region", "eu-west-1",
    "ec2", "stop-instances", "--instance-ids", AWS_ID, "--output", "json",
)
AWS_GROUPS_ARGV = (
    "aws", "--profile", "kevin", "--region", "eu-west-1",
    "ec2", "describe-security-groups", "--group-ids", "sg-0aaa", "sg-0bbb",
    "--output", "json",
)
AWS_GROUPS_ARGV_ONE = (
    "aws", "--profile", "kevin", "--region", "eu-west-1",
    "ec2", "describe-security-groups", "--group-ids", "sg-0aaa", "--output", "json",
)
DO_DESCRIBE_ARGV = (
    "doctl", "--context", "do-prod", "compute", "droplet", "get", DO_ID,
    "--output", "json",
)
DO_START_ARGV = (
    "doctl", "--context", "do-prod", "compute", "droplet-action", "power-on", DO_ID,
    "--output", "json",
)
DO_STOP_ARGV = (
    "doctl", "--context", "do-prod", "compute", "droplet-action", "shutdown", DO_ID,
    "--output", "json",
)

AWS_BAD_IDS = [
    "i-1", "i-ZZZ", "i-0abc; rm", "",
    # parent review: shapes inside the length window that must still be refused
    "i-0abc1234;ls", "i-zzzzzzzz", "i-0ABC1234DEF567890", "i-0abc1234def5678901",
    "i-0abc123", "i-0abc1234def567890\n", "x-0abc1234def567890", "i-0abc1234 def5",
]
DO_BAD_IDS = ["abc", "12 34", ""]

AWS_NOT_FOUND = (
    "An error occurred (InvalidInstanceID.NotFound) when calling the"
    " DescribeInstances operation: The instance ID '%s' does not exist" % AWS_ID
)
AWS_DENIED = (
    "An error occurred (UnauthorizedOperation) when calling the"
    " StopInstances operation: You are not authorized to perform this operation"
)
DO_NOT_FOUND = (
    "Error: GET https://api.digitalocean.com/v2/droplets/%s: 404 The resource you"
    " requested could not be found" % DO_ID
)


def _ok(payload):
    return spawn.Completed(0, json.dumps(payload))


class FakeRunner:
    """A runner keyed by the exact argv tuple; one reply per argv, every call kept."""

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


class ScriptedRunner:
    """A runner whose replies per argv are a LIST consumed in order, last repeating.

    The end-to-end verbs read the same describe argv several times and must see the
    state move: `running` for the dry run, `stopped` after the write call.
    """

    def __init__(self, replies):
        self.replies = {tuple(argv): list(queue) for argv, queue in replies}
        self.argv = []
        self.timeouts = []

    def __call__(self, argv, *, timeout):
        key = tuple(argv)
        self.argv.append(key)
        self.timeouts.append(timeout)
        queue = self.replies.get(key)
        assert queue, "unexpected argv %r" % (key,)
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _aws_payload(state="running", address="203.0.113.10",
                 groups=("sg-0aaa", "sg-0bbb")):
    raw = {
        "InstanceId": AWS_ID, "InstanceType": "t3.micro",
        "LaunchTime": "2026-11-27T09:00:00+00:00",
        "CpuOptions": {"CoreCount": 1, "ThreadsPerCore": 2},
        "Tags": [{"Key": "Name", "Value": NAME}],
        "State": {"Name": state},
    }
    if address is not None:
        raw["PublicIpAddress"] = address
    if groups is not None:
        raw["SecurityGroups"] = [{"GroupId": group} for group in groups]
    return {"Reservations": [{"Instances": [raw]}]}


def _do_payload(state="active", address="10.0.0.4"):
    v4 = []
    if address is not None:
        v4.append({"type": "public", "ip_address": address})
        v4.append({"type": "private", "ip_address": "10.0.0.99"})
    return {
        "id": int(DO_ID), "name": "gms-box", "size_slug": "s-1vcpu-1gb", "vcpus": 1,
        "memory": 1024, "disk": 25, "networks": {"v4": v4},
        "created_at": "2026-11-27T09:00:00Z", "region": {"slug": "sgp1"},
        "status": state,
    }


#: sg-0aaa opens only 80; sg-0bbb opens 22 three ways and also 443 (ignored).
AWS_GROUPS_PAYLOAD = {"SecurityGroups": [
    {"GroupId": "sg-0aaa", "IpPermissions": [
        {"IpProtocol": "tcp", "FromPort": 80, "ToPort": 80,
         "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
    ]},
    {"GroupId": "sg-0bbb", "IpPermissions": [
        {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [
            {"CidrIp": "203.0.113.7/32"}, {"CidrIp": "198.51.100.0/28"},
            {"CidrIp": "198.51.100.0/28"},
        ]},
        {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "10.0.0.0/8"}]},
        {"IpProtocol": "tcp", "FromPort": 0, "ToPort": 65535,
         "IpRanges": [{"CidrIp": "192.0.2.0/24"}]},
        {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
         "IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
        {"IpProtocol": "udp", "FromPort": 22, "ToPort": 22,
         "IpRanges": [{"CidrIp": "172.16.0.0/12"}]},
        {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
         "Ipv6Ranges": [{"CidrIpv6": "2001:db8::/32"}]},
    ]},
]}


# --- argv: AWS ---------------------------------------------------------------

def test_aws_describe_argv_is_exact_and_parses_one_instance():
    runner = FakeRunner([(AWS_DESCRIBE_ARGV, _ok(_aws_payload()))])
    found = cloud.AwsProvider(runner).describe("kevin", "eu-west-1", AWS_ID)

    assert runner.argv == [AWS_DESCRIBE_ARGV]
    assert runner.timeouts == [60]
    assert (found.provider, found.account, found.region, found.provider_id) == (
        "aws", "kevin", "eu-west-1", AWS_ID)
    assert (found.state, found.address, found.name) == ("running", "203.0.113.10", NAME)


def test_aws_start_argv_is_exact_and_returns_none():
    runner = FakeRunner([(AWS_START_ARGV, _ok({"StartingInstances": []}))])

    assert cloud.AwsProvider(runner).start("kevin", "eu-west-1", AWS_ID) is None
    assert runner.argv == [AWS_START_ARGV]
    assert runner.timeouts == [60]


def test_aws_stop_argv_is_exact_and_returns_none():
    runner = FakeRunner([(AWS_STOP_ARGV, _ok({"StoppingInstances": []}))])

    assert cloud.AwsProvider(runner).stop("kevin", "eu-west-1", AWS_ID) is None
    assert runner.argv == [AWS_STOP_ARGV]
    assert runner.timeouts == [60]


def test_aws_ingress_argv_is_exact_and_reads_the_port_22_sources():
    runner = FakeRunner([
        (AWS_DESCRIBE_ARGV, _ok(_aws_payload())),
        (AWS_GROUPS_ARGV, _ok(AWS_GROUPS_PAYLOAD)),
    ])

    ingress = cloud.AwsProvider(runner).ingress_sources("kevin", "eu-west-1", AWS_ID)

    assert runner.argv == [AWS_DESCRIBE_ARGV, AWS_GROUPS_ARGV]
    assert runner.timeouts == [60, 60]
    # The group the fix command would extend is the first one that opens 22.
    assert ingress.group_id == "sg-0bbb"
    assert ingress.sources == (
        "10.0.0.0/8", "192.0.2.0/24", "198.51.100.0/28", "203.0.113.7/32")
    assert "0.0.0.0/0" not in ingress.sources      # 80-80 and 443-443 do not count
    assert "172.16.0.0/12" not in ingress.sources  # udp 22-22 is not tcp 22-22
    assert not [s for s in ingress.sources if ":" in s]   # IPv6 is ignored


# --- argv: DigitalOcean ------------------------------------------------------

def test_do_describe_argv_is_exact_and_parses_the_droplet():
    runner = FakeRunner([(DO_DESCRIBE_ARGV, _ok(_do_payload()))])
    found = cloud.DoProvider(runner).describe("do-prod", "sgp1", DO_ID)

    assert runner.argv == [DO_DESCRIBE_ARGV]
    assert runner.timeouts == [60]
    assert (found.provider, found.account, found.region, found.provider_id) == (
        "digitalocean", "do-prod", "sgp1", DO_ID)
    assert (found.state, found.address, found.name) == ("running", "10.0.0.4", "gms-box")


def test_do_start_argv_is_exact_and_returns_none():
    runner = FakeRunner([(DO_START_ARGV, _ok({"action": {"id": 7, "status": "in-progress"}}))])

    assert cloud.DoProvider(runner).start("do-prod", "sgp1", DO_ID) is None
    assert runner.argv == [DO_START_ARGV]
    assert runner.timeouts == [60]


def test_do_stop_argv_is_exact_and_returns_none():
    runner = FakeRunner([(DO_STOP_ARGV, _ok({"action": {"id": 8, "status": "in-progress"}}))])

    assert cloud.DoProvider(runner).stop("do-prod", "sgp1", DO_ID) is None
    assert runner.argv == [DO_STOP_ARGV]
    assert runner.timeouts == [60]
    assert "power-off" not in runner.argv[0] and "--wait" not in runner.argv[0]


# --- not found is not a failure ----------------------------------------------

def test_aws_describe_returns_none_when_aws_says_not_found():
    runner = FakeRunner([(AWS_DESCRIBE_ARGV, spawn.Completed(255, "", AWS_NOT_FOUND))])

    assert cloud.AwsProvider(runner).describe("kevin", "eu-west-1", AWS_ID) is None
    assert runner.argv == [AWS_DESCRIBE_ARGV]


def test_describe_of_an_empty_answer_returns_none():
    runner = FakeRunner([(AWS_DESCRIBE_ARGV, _ok({"Reservations": []}))])
    assert cloud.AwsProvider(runner).describe("kevin", "eu-west-1", AWS_ID) is None

    runner = FakeRunner([(DO_DESCRIBE_ARGV, _ok({}))])
    assert cloud.DoProvider(runner).describe("do-prod", "sgp1", DO_ID) is None


@pytest.mark.parametrize("stderr", [
    DO_NOT_FOUND,
    "Error: droplet 98765432 could not be found",
])
def test_do_describe_returns_none_when_doctl_says_not_found(stderr):
    runner = FakeRunner([(DO_DESCRIBE_ARGV, spawn.Completed(1, "", stderr))])

    assert cloud.DoProvider(runner).describe("do-prod", "sgp1", DO_ID) is None


def test_any_other_describe_failure_is_a_provider_error():
    runner = FakeRunner([(AWS_DESCRIBE_ARGV, spawn.Completed(
        255, "", "An error occurred (InvalidParameterValue) when calling the operation"))])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).describe("kevin", "eu-west-1", AWS_ID)
    assert (excinfo.value.call, excinfo.value.denied) == ("describe", False)
    assert "InvalidParameterValue" in str(excinfo.value)

    runner = FakeRunner([(DO_DESCRIBE_ARGV, spawn.Completed(
        1, "", "Error: 500 internal server error"))])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.DoProvider(runner).describe("do-prod", "sgp1", DO_ID)
    assert (excinfo.value.call, excinfo.value.denied) == ("describe", False)


def test_a_denied_describe_is_classified_as_denied():
    runner = FakeRunner([(AWS_DESCRIBE_ARGV, spawn.Completed(255, "", (
        "An error occurred (UnauthorizedOperation) when calling the"
        " DescribeInstances operation")))])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).describe("kevin", "eu-west-1", AWS_ID)
    assert excinfo.value.denied is True

    runner = FakeRunner([(DO_DESCRIBE_ARGV, spawn.Completed(1, "", "Error: 403 Forbidden"))])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.DoProvider(runner).describe("do-prod", "sgp1", DO_ID)
    assert excinfo.value.denied is True


# --- the id is checked before any argv exists --------------------------------

@pytest.mark.parametrize("provider_id", AWS_BAD_IDS)
def test_aws_describe_rejects_a_malformed_id_without_calling_the_runner(provider_id):
    runner = FakeRunner([])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).describe("kevin", "eu-west-1", provider_id)
    assert (excinfo.value.call, excinfo.value.denied) == ("describe", False)
    assert "invalid instance id" in str(excinfo.value)
    assert runner.argv == []


@pytest.mark.parametrize("provider_id", AWS_BAD_IDS)
def test_aws_start_rejects_a_malformed_id_without_calling_the_runner(provider_id):
    runner = FakeRunner([])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).start("kevin", "eu-west-1", provider_id)
    assert (excinfo.value.call, excinfo.value.denied) == ("start", False)
    assert "invalid instance id" in str(excinfo.value)
    assert runner.argv == []


@pytest.mark.parametrize("provider_id", AWS_BAD_IDS)
def test_aws_stop_rejects_a_malformed_id_without_calling_the_runner(provider_id):
    runner = FakeRunner([])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).stop("kevin", "eu-west-1", provider_id)
    assert (excinfo.value.call, excinfo.value.denied) == ("stop", False)
    assert "invalid instance id" in str(excinfo.value)
    assert runner.argv == []


@pytest.mark.parametrize("provider_id", AWS_BAD_IDS)
def test_aws_ingress_rejects_a_malformed_id_without_calling_the_runner(provider_id):
    runner = FakeRunner([])
    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).ingress_sources("kevin", "eu-west-1", provider_id)
    assert (excinfo.value.call, excinfo.value.denied) == ("ingress_sources", False)
    assert "invalid instance id" in str(excinfo.value)
    assert runner.argv == []


@pytest.mark.parametrize("provider_id", DO_BAD_IDS)
def test_do_describe_start_and_stop_reject_a_malformed_id(provider_id):
    runner = FakeRunner([])
    impl = cloud.DoProvider(runner)
    for method in ("describe", "start", "stop"):
        with pytest.raises(providers.ProviderError) as excinfo:
            getattr(impl, method)("do-prod", "sgp1", provider_id)
        assert (excinfo.value.call, excinfo.value.denied) == (method, False)
        assert "invalid instance id" in str(excinfo.value)
    assert runner.argv == []


def test_a_none_id_is_a_provider_error_before_any_argv():
    runner = FakeRunner([])
    with pytest.raises(providers.ProviderError):
        cloud.AwsProvider(runner).describe("kevin", "eu-west-1", None)
    with pytest.raises(providers.ProviderError):
        cloud.DoProvider(runner).stop("do-prod", "sgp1", None)
    assert runner.argv == []


# --- a write call is made once, never repeated -------------------------------

def test_aws_start_and_stop_make_exactly_one_runner_call_each():
    runner = FakeRunner([
        (AWS_START_ARGV, _ok({"StartingInstances": []})),
        (AWS_STOP_ARGV, _ok({"StoppingInstances": []})),
    ])
    impl = cloud.AwsProvider(runner)

    impl.start("kevin", "eu-west-1", AWS_ID)
    assert len(runner.argv) == 1
    impl.stop("kevin", "eu-west-1", AWS_ID)
    assert runner.argv == [AWS_START_ARGV, AWS_STOP_ARGV]


def test_do_start_and_stop_make_exactly_one_runner_call_each():
    runner = FakeRunner([
        (DO_START_ARGV, _ok({"action": {"id": 7}})),
        (DO_STOP_ARGV, _ok({"action": {"id": 8}})),
    ])
    impl = cloud.DoProvider(runner)

    impl.start("do-prod", "sgp1", DO_ID)
    assert len(runner.argv) == 1
    impl.stop("do-prod", "sgp1", DO_ID)
    assert len(runner.argv) == 2


def test_a_failing_stop_raises_once_and_is_not_repeated():
    runner = FakeRunner([(AWS_STOP_ARGV, spawn.Completed(255, "", AWS_DENIED))])

    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).stop("kevin", "eu-west-1", AWS_ID)

    assert (excinfo.value.call, excinfo.value.denied) == ("stop", True)
    assert runner.argv == [AWS_STOP_ARGV]


def test_a_failing_do_start_raises_once_and_is_not_repeated():
    runner = FakeRunner([(DO_START_ARGV, spawn.Completed(1, "", "Error: 403 forbidden"))])

    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.DoProvider(runner).start("do-prod", "sgp1", DO_ID)

    assert (excinfo.value.call, excinfo.value.denied) == ("start", True)
    assert runner.argv == [DO_START_ARGV]


# --- ingress details ---------------------------------------------------------

def test_ingress_ignores_a_port_80_rule_and_falls_back_to_the_first_group():
    groups = {"SecurityGroups": [{"GroupId": "sg-0aaa", "IpPermissions": [
        {"IpProtocol": "tcp", "FromPort": 80, "ToPort": 80,
         "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]}]}
    runner = FakeRunner([
        (AWS_DESCRIBE_ARGV, _ok(_aws_payload(groups=("sg-0aaa",)))),
        (AWS_GROUPS_ARGV_ONE, _ok(groups)),
    ])

    ingress = cloud.AwsProvider(runner).ingress_sources("kevin", "eu-west-1", AWS_ID)

    assert ingress == providers.Ingress("sg-0aaa", ())
    assert runner.argv == [AWS_DESCRIBE_ARGV, AWS_GROUPS_ARGV_ONE]


def test_ingress_reads_all_protocols_and_a_full_tcp_range():
    groups = {"SecurityGroups": [{"GroupId": "sg-0aaa", "IpPermissions": [
        {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "10.1.0.0/16"}]},
        {"IpProtocol": "tcp", "FromPort": 0, "ToPort": 65535,
         "IpRanges": [{"CidrIp": "192.0.2.0/24"}]},
        {"IpProtocol": "tcp", "FromPort": 2222, "ToPort": 2222,
         "IpRanges": [{"CidrIp": "198.18.0.0/15"}]},
    ]}]}
    runner = FakeRunner([
        (AWS_DESCRIBE_ARGV, _ok(_aws_payload(groups=("sg-0aaa",)))),
        (AWS_GROUPS_ARGV_ONE, _ok(groups)),
    ])

    ingress = cloud.AwsProvider(runner).ingress_sources("kevin", "eu-west-1", AWS_ID)

    assert ingress == providers.Ingress("sg-0aaa", ("10.1.0.0/16", "192.0.2.0/24"))


def test_ingress_on_an_instance_with_no_groups_makes_one_call():
    runner = FakeRunner([(AWS_DESCRIBE_ARGV, _ok(_aws_payload(groups=None)))])

    ingress = cloud.AwsProvider(runner).ingress_sources("kevin", "eu-west-1", AWS_ID)

    assert ingress == providers.Ingress(None, ())
    assert runner.argv == [AWS_DESCRIBE_ARGV]


def test_ingress_on_a_missing_instance_is_a_provider_error():
    runner = FakeRunner([(AWS_DESCRIBE_ARGV, spawn.Completed(255, "", AWS_NOT_FOUND))])

    with pytest.raises(providers.ProviderError) as excinfo:
        cloud.AwsProvider(runner).ingress_sources("kevin", "eu-west-1", AWS_ID)

    assert excinfo.value.call == "ingress_sources"
    assert str(excinfo.value) == "ingress_sources: no such instance"


def test_do_ingress_sources_stays_not_implemented():
    with pytest.raises(NotImplementedError):
        cloud.DoProvider(FakeRunner([])).ingress_sources("do-prod", "sgp1", DO_ID)


# --- end to end: the guarded verbs drive the real provider --------------------

def _run(db, argv, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=False, env={})


def _card(db, name=NAME, *, kind="ec2", account="kevin", region="eu-west-1",
          state="running", incarnation=None, purpose="do not touch", **observed):
    """Seed one card exactly as tests/test_cli_lifecycle.py does."""
    con = store.connect(db)
    store.add_card(con, name, {"type": kind, "account": account, "region": region,
                               "purpose": purpose}, now="2026-11-26T12:00:00Z")
    if state != "drafted":
        fields = {"state": "running"}
        fields.update(observed)
        store.observe_card(con, name, fields, how="seed", incarnation=incarnation,
                           now="2026-11-26T12:00:00Z")
        if state == "stopped":
            store.observe_card(con, name, {"state": "stopped"}, how="seed", now=NOW)
    con.close()


def _plan_id(out):
    """The plan id from the dry run's `apply:` line (the last line)."""
    apply = [line for line in out.splitlines() if line.startswith("apply: ")]
    assert len(apply) == 1, out
    return apply[0].split()[-1]


def _proposals(db):
    con = store.connect(db)
    try:
        rows = con.execute(
            "SELECT id, kind, applied_at FROM proposal ORDER BY rowid").fetchall()
    finally:
        con.close()
    return [dict(row) for row in rows]


def _card_row(db, name=NAME):
    con = store.connect(db)
    try:
        return dict(store.get_card(con, name))
    finally:
        con.close()


def _script():
    return ScriptedRunner([
        (AWS_DESCRIBE_ARGV, [
            _ok(_aws_payload("running")),                              # the dry run
            _ok(_aws_payload("running")),                              # the act's read
            _ok(_aws_payload("stopped", address=None)),                # the read-back
        ]),
        (AWS_STOP_ARGV, [_ok({"StoppingInstances": []})]),
        (AWS_START_ARGV, [_ok({"StartingInstances": []})]),
    ])


def test_stop_on_the_real_provider_reads_writes_and_reads_back(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "sleep", lambda seconds: None)
    db = tmp_path / "ops.db"
    _card(db, incarnation=AWS_ID, address="198.51.100.9")
    runner = _script()
    providers.register("aws", cloud.AwsProvider(runner))

    rc, out, err = _run(db, ["stop", NAME])
    assert (rc, err) == (0, "")
    pid = _plan_id(out)

    rc, out, err = _run(db, ["stop", NAME, "--yes", "--plan", pid])
    assert (rc, err) == (0, "")
    assert out.strip() == "stop box-one: stopped"
    assert runner.argv == [
        AWS_DESCRIBE_ARGV, AWS_DESCRIBE_ARGV, AWS_STOP_ARGV, AWS_DESCRIBE_ARGV]
    assert set(runner.timeouts) == {60}
    assert _card_row(db)["state"] == "stopped"
    assert _proposals(db)[0]["applied_at"] == NOW


def test_start_on_the_real_provider_stores_the_new_address(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "sleep", lambda seconds: None)
    db = tmp_path / "ops.db"
    _card(db, state="stopped", incarnation=AWS_ID, address="198.51.100.9")
    runner = ScriptedRunner([
        (AWS_DESCRIBE_ARGV, [
            _ok(_aws_payload("stopped", address=None)),
            _ok(_aws_payload("stopped", address=None)),
            _ok(_aws_payload("running", address="203.0.113.77")),
        ]),
        (AWS_START_ARGV, [_ok({"StartingInstances": []})]),
    ])
    providers.register("aws", cloud.AwsProvider(runner))
    pid = _plan_id(_run(db, ["start", NAME])[1])

    rc, out, err = _run(db, ["start", NAME, "--yes", "--plan", pid])

    assert (rc, err) == (0, "")
    assert out.splitlines() == ["start box-one: running", "address  203.0.113.77"]
    assert runner.argv == [
        AWS_DESCRIBE_ARGV, AWS_DESCRIBE_ARGV, AWS_START_ARGV, AWS_DESCRIBE_ARGV]
    card = _card_row(db)
    assert (card["state"], card["address"]) == ("running", "203.0.113.77")
    assert card["last_observed_how"] == "start %s" % pid


def test_a_dry_run_on_the_real_provider_makes_only_the_describe_call(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation=AWS_ID)
    runner = _script()
    providers.register("aws", cloud.AwsProvider(runner))

    rc, out, err = _run(db, ["stop", NAME])

    assert (rc, err) == (0, "")
    assert _plan_id(out)
    assert runner.argv == [AWS_DESCRIBE_ARGV]


def test_a_denied_stop_on_the_real_provider_leaves_the_plan_and_card_alone(tmp_path):
    db = tmp_path / "ops.db"
    _card(db, incarnation=AWS_ID)
    runner = ScriptedRunner([
        (AWS_DESCRIBE_ARGV, [_ok(_aws_payload("running"))]),
        (AWS_STOP_ARGV, [spawn.Completed(255, "", AWS_DENIED)]),
    ])
    providers.register("aws", cloud.AwsProvider(runner))
    pid = _plan_id(_run(db, ["stop", NAME])[1])

    rc, out, err = _run(db, ["stop", NAME, "--yes", "--plan", pid])

    assert rc == 1 and out == ""
    assert err.startswith("refused: UNKNOWN stop: ")
    assert err.strip().endswith("(denied); try: hermes ops sync")
    assert runner.argv == [AWS_DESCRIBE_ARGV, AWS_DESCRIBE_ARGV, AWS_STOP_ARGV]
    assert [row["applied_at"] for row in _proposals(db)] == [None]
    assert _card_row(db)["state"] == "running"


def test_stop_on_the_real_do_provider_shuts_the_droplet_down(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "sleep", lambda seconds: None)
    db = tmp_path / "ops.db"
    _card(db, kind="droplet", account="do-prod", region="sgp1",
          incarnation=DO_ID, address="10.0.0.4")
    runner = ScriptedRunner([
        (DO_DESCRIBE_ARGV, [
            _ok(_do_payload("active")),
            _ok(_do_payload("active")),
            _ok(_do_payload("off", address=None)),
        ]),
        (DO_STOP_ARGV, [_ok({"action": {"id": 8, "status": "in-progress"}})]),
    ])
    providers.register("digitalocean", cloud.DoProvider(runner))
    pid = _plan_id(_run(db, ["stop", NAME])[1])

    rc, out, err = _run(db, ["stop", NAME, "--yes", "--plan", pid])

    assert (rc, err) == (0, "")
    assert out.strip() == "stop box-one: stopped"
    assert runner.argv == [
        DO_DESCRIBE_ARGV, DO_DESCRIBE_ARGV, DO_STOP_ARGV, DO_DESCRIBE_ARGV]
    assert _card_row(db)["state"] == "stopped"
