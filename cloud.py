"""The real AWS and DigitalOcean providers: build argv, call the runner, parse JSON.

This module is the only place that names `aws` or `doctl`. It never opens a socket
and never reads credentials: the owner's CLI profiles/contexts do that. Every call
takes a 60 second timeout with no retry, and a failed call is a `ProviderError`
that says whether the cloud denied it, so the caller can report UNKNOWN instead of
absence (S3 section 2).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

try:
    from . import providers, spawn
except ImportError:
    import providers  # type: ignore[no-redef]
    import spawn  # type: ignore[no-redef]

CALL_TIMEOUT = 60

AWS_PROFILES = ("kevin", "default")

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


def _call(call, argv, runner, markers, *, folded=False):
    try:
        done = runner(list(argv), timeout=CALL_TIMEOUT)
    except spawn.SpawnError as exc:
        raise providers.ProviderError(call, exc.kind, denied=False)
    if done.rc != 0:
        lines = (done.stderr or "").splitlines()
        message = (lines[0] if lines else "")[:200]
        text = message.lower() if folded else message
        denied = any(marker in text for marker in markers)
        raise providers.ProviderError(call, message, denied=denied)
    try:
        return json.loads(done.stdout)
    except (ValueError, TypeError):
        raise providers.ProviderError(call, "unreadable output", denied=False)


class AwsProvider(providers.Provider):
    """`aws` with --profile and --region on every single call."""

    def __init__(self, runner=None):
        self.runner = runner

    def _run(self, call, argv):
        return _call(call, argv, self.runner or spawn.run_command, _AWS_DENIED)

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


class DoProvider(providers.Provider):
    """`doctl` with an explicit --context on every call (region on droplet list)."""

    def __init__(self, runner=None):
        self.runner = runner

    def _run(self, call, argv):
        return _call(call, argv, self.runner or spawn.run_command, _DO_DENIED, folded=True)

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
