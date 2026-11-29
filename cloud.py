"""The real AWS and DigitalOcean providers: build argv, call the runner, parse JSON.

This module is the only place that names `aws` or `doctl`. It never opens a socket
and never reads credentials: the owner's CLI profiles/contexts do that. Every call
takes a 60 second timeout with no retry, and a failed call is a `ProviderError`
that says whether the cloud denied it, so the caller can report UNKNOWN instead of
absence (S3 section 2).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

try:
    from . import providers, spawn
except ImportError:
    import providers  # type: ignore[no-redef]
    import spawn  # type: ignore[no-redef]

CALL_TIMEOUT = 60

AWS_PROFILES = ("kevin",)

AWS_FALLBACK_REGIONS = (
    "us-east-1", "us-east-2", "us-west-1", "us-west-2", "eu-west-1", "eu-west-2",
    "eu-west-3", "eu-central-1", "eu-north-1", "ap-south-1", "ap-northeast-1",
    "ap-northeast-2", "ap-northeast-3", "ap-southeast-1", "ap-southeast-2",
    "ca-central-1", "sa-east-1",
)

_AWS_DENIED = (
    "UnauthorizedOperation", "AccessDenied", "AuthFailure", "UnauthorizedAccess",
    "OptInRequired",
)
_DO_DENIED = ("401", "403", "unable to authenticate", "forbidden")
#: A describe that says "no such instance" is not a failed read (OPS-24).
_AWS_NOT_FOUND = ("InvalidInstanceID.NotFound",)
_DO_NOT_FOUND = ("404", "could not be found")
#: The id shapes a provider id must have before any argv is built (OPS-24).
_AWS_ID = re.compile(r"i-[0-9a-f]{8,17}")
_DO_ID = re.compile(r"[0-9]{1,20}")
#: Returned by `_call` instead of raising when the cloud says "not found".
_MISSING = object()
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_AWS_STATES = {
    "running": "running", "stopped": "stopped", "terminated": "destroyed",
    "pending": "transitioning", "stopping": "transitioning",
    "shutting-down": "transitioning",
}
_DO_STATES = {
    "active": "running", "off": "stopped", "new": "transitioning",
    "archive": "destroyed",
}


def _normalise_stamp(text):
    """CLI ISO stamps become the store's one UTC second-precision form."""
    if not text:
        return None
    value = str(text)
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime(_STAMP_FORMAT)


def parse_aws_instances(account, region, payload) -> list:
    """Turn `aws ec2 describe-instances --output json` into Instance rows."""
    instances = []
    reservations = payload.get("Reservations", []) if isinstance(payload, dict) else []
    for reservation in reservations:
        for raw in reservation.get("Instances", []):
            tags = {
                tag.get("Key"): tag.get("Value")
                for tag in raw.get("Tags", []) if isinstance(tag, dict)
            }
            cpu = None
            options = raw.get("CpuOptions") or {}
            if options.get("CoreCount") is not None and options.get("ThreadsPerCore") is not None:
                cpu = int(options["CoreCount"]) * int(options["ThreadsPerCore"])
            state = (raw.get("State") or {}).get("Name")
            instances.append(providers.Instance(
                provider="aws", account=account, region=region,
                provider_id=str(raw.get("InstanceId")), name=tags.get("Name"),
                state=_AWS_STATES.get(state, "transitioning"),
                size_slug=raw.get("InstanceType"), cpu_count=cpu,
                ram_mb=None, storage_gb=None,
                address=raw.get("PublicIpAddress") or None,
                launched_at=_normalise_stamp(raw.get("LaunchTime")),
                key_name=raw.get("KeyName") or None,
                purpose=tags.get("Purpose") or tags.get("Name") or None,
            ))
    return instances


def parse_do_droplets(account, payload) -> list:
    """Turn `doctl compute droplet list --output json` into Instance rows."""
    instances = []
    rows = payload if isinstance(payload, list) else []
    for raw in rows:
        address = None
        for network in (raw.get("networks") or {}).get("v4", []):
            if network.get("type") == "public":
                address = network.get("ip_address") or None
                break
        instances.append(providers.Instance(
            provider="digitalocean", account=account,
            region=(raw.get("region") or {}).get("slug"),
            provider_id=str(raw.get("id")), name=raw.get("name"),
            state=_DO_STATES.get(raw.get("status"), "transitioning"),
            size_slug=raw.get("size_slug"), cpu_count=raw.get("vcpus"),
            ram_mb=raw.get("memory"), storage_gb=raw.get("disk"),
            address=address, launched_at=_normalise_stamp(raw.get("created_at")),
        ))
    return instances


def _call(call, argv, runner, markers, *, folded=False, missing=()):
    try:
        done = runner(list(argv), timeout=CALL_TIMEOUT)
    except spawn.SpawnError as exc:
        raise providers.ProviderError(call, exc.kind, denied=False)
    if done.rc != 0:
        stderr = done.stderr or ""
        searchable = stderr.lower() if folded else stderr
        if missing and any(marker in searchable for marker in missing):
            return _MISSING
        lines = stderr.splitlines()
        message = (lines[0] if lines else "")[:200]
        text = message.lower() if folded else message
        denied = any(marker in text for marker in markers)
        raise providers.ProviderError(call, message, denied=denied)
    try:
        return json.loads(done.stdout)
    except (ValueError, TypeError):
        raise providers.ProviderError(call, "unreadable output", denied=False)


def _instance_id(call, provider_id, pattern) -> str:
    """The id as text, or a ProviderError raised before any argv exists (OPS-24)."""
    text = "" if provider_id is None else str(provider_id)
    if pattern.fullmatch(text) is None:
        raise providers.ProviderError(
            call, "invalid instance id %r" % (text,), denied=False)
    return text


def _instance_groups(payload):
    """(names an instance, its group ids): the first instance's SecurityGroups."""
    reservations = payload.get("Reservations", []) if isinstance(payload, dict) else []
    for reservation in reservations:
        for raw in reservation.get("Instances", []):
            groups = [
                group.get("GroupId") for group in raw.get("SecurityGroups") or []
                if isinstance(group, dict) and group.get("GroupId")
            ]
            return True, groups
    return False, []


def _rule_opens_22(rule) -> bool:
    """True when an IpPermission lets traffic reach port 22 (any protocol is `-1`)."""
    if not isinstance(rule, dict):
        return False
    protocol = rule.get("IpProtocol")
    if protocol == "-1":
        return True
    if protocol != "tcp":
        return False
    low, high = rule.get("FromPort"), rule.get("ToPort")
    if low is None or high is None:
        return False
    try:
        low, high = int(low), int(high)
    except (TypeError, ValueError):
        return False
    return low <= 22 <= high


class AwsProvider(providers.Provider):
    """`aws` with --profile and --region on every single call."""

    def __init__(self, runner=None):
        self.runner = runner

    def _run(self, call, argv, *, missing=()):
        return _call(call, argv, self.runner or spawn.run_command, _AWS_DENIED,
                     missing=missing)

    def _instance_argv(self, account, region, action, instance_id):
        """One EC2 instance action: profile, region, the action, the id, json last."""
        return [
            "aws", "--profile", account, "--region", region,
            "ec2", action, "--instance-ids", instance_id, "--output", "json",
        ]

    def regions(self, account) -> list:
        payload = self._run("regions", [
            "aws", "--profile", account, "--region", "us-east-1",
            "ec2", "describe-regions", "--output", "json",
        ])
        names = payload.get("Regions", []) if isinstance(payload, dict) else []
        return sorted(name.get("RegionName") for name in names if name.get("RegionName"))

    def list_instances(self, account, region) -> list:
        payload = self._run("list_instances", [
            "aws", "--profile", account, "--region", region,
            "ec2", "describe-instances", "--output", "json",
        ])
        return parse_aws_instances(account, region, payload)

    def describe(self, account, region, provider_id):
        instance_id = _instance_id("describe", provider_id, _AWS_ID)
        payload = self._run(
            "describe", self._instance_argv(account, region, "describe-instances", instance_id),
            missing=_AWS_NOT_FOUND,
        )
        if payload is _MISSING:
            return None
        found = parse_aws_instances(account, region, payload)
        return found[0] if found else None

    def start(self, account, region, provider_id) -> None:
        instance_id = _instance_id("start", provider_id, _AWS_ID)
        self._run("start",
                  self._instance_argv(account, region, "start-instances", instance_id))

    def stop(self, account, region, provider_id) -> None:
        instance_id = _instance_id("stop", provider_id, _AWS_ID)
        self._run("stop",
                  self._instance_argv(account, region, "stop-instances", instance_id))

    def ingress_sources(self, account, region, provider_id):
        """The groups' port-22 sources: describe the instance, then its groups (R33)."""
        instance_id = _instance_id("ingress_sources", provider_id, _AWS_ID)
        payload = self._run(
            "ingress_sources",
            self._instance_argv(account, region, "describe-instances", instance_id),
            missing=_AWS_NOT_FOUND,
        )
        if payload is _MISSING:
            raise providers.ProviderError("ingress_sources", "no such instance")
        found, group_ids = _instance_groups(payload)
        if not found:
            raise providers.ProviderError("ingress_sources", "no such instance")
        if not group_ids:
            return providers.Ingress(None, ())
        groups = self._run("ingress_sources", [
            "aws", "--profile", account, "--region", region,
            "ec2", "describe-security-groups",
            "--group-ids"] + list(group_ids) + ["--output", "json",
        ])
        by_id = {}
        for group in (groups.get("SecurityGroups", []) if isinstance(groups, dict) else []):
            if isinstance(group, dict):
                by_id[group.get("GroupId")] = group
        sources = set()
        opening = None
        for group_id in group_ids:
            rules = [
                rule for rule in (by_id.get(group_id) or {}).get("IpPermissions") or []
                if _rule_opens_22(rule)
            ]
            if not rules:
                continue
            if opening is None:
                opening = group_id
            for rule in rules:
                for rng in rule.get("IpRanges") or []:
                    cidr = rng.get("CidrIp") if isinstance(rng, dict) else None
                    if cidr:
                        sources.add(str(cidr))
        return providers.Ingress(opening or group_ids[0], tuple(sorted(sources)))


class DoProvider(providers.Provider):
    """`doctl` with an explicit --context on every call (region on droplet list)."""

    def __init__(self, runner=None):
        self.runner = runner

    def _run(self, call, argv, *, missing=()):
        return _call(call, argv, self.runner or spawn.run_command, _DO_DENIED,
                     folded=True, missing=missing)

    def regions(self, account) -> list:
        payload = self._run("regions", [
            "doctl", "--context", account, "compute", "region", "list", "--output", "json",
        ])
        return sorted(row["slug"] for row in payload if row.get("available"))

    def list_instances(self, account, region) -> list:
        payload = self._run("list_instances", [
            "doctl", "--context", account, "compute", "droplet", "list",
            "--region", region, "--output", "json",
        ])
        return parse_do_droplets(account, payload)

    def describe(self, account, region, provider_id):
        droplet_id = _instance_id("describe", provider_id, _DO_ID)
        payload = self._run("describe", [
            "doctl", "--context", account, "compute", "droplet", "get", droplet_id,
            "--output", "json",
        ], missing=_DO_NOT_FOUND)
        if payload is _MISSING:
            return None
        if isinstance(payload, list):
            rows = payload
        elif isinstance(payload, dict) and payload:
            rows = [payload]
        else:
            rows = []
        found = parse_do_droplets(account, rows)
        return found[0] if found else None

    def start(self, account, region, provider_id) -> None:
        droplet_id = _instance_id("start", provider_id, _DO_ID)
        self._run("start", [
            "doctl", "--context", account, "compute", "droplet-action", "power-on",
            droplet_id, "--output", "json",
        ])

    def stop(self, account, region, provider_id) -> None:
        droplet_id = _instance_id("stop", provider_id, _DO_ID)
        self._run("stop", [
            "doctl", "--context", account, "compute", "droplet-action", "shutdown",
            droplet_id, "--output", "json",
        ])


def ensure_registered(provider_kind, runner=None) -> None:
    """Register the real provider only when the registry has no implementation."""
    if provider_kind == "aws":
        impl = AwsProvider(runner)
    elif provider_kind == "digitalocean":
        impl = DoProvider(runner)
    else:
        raise providers.ProviderError(
            "ensure_registered", "unknown provider kind %r" % (provider_kind,), denied=False
        )
    if not providers.is_registered(provider_kind):
        providers.register(provider_kind, impl)
