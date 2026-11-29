"""The one provider interface for `ops`: instances, states and the denial rule.

A provider is a small set of calls behind an interface, so every verb drives the
same object and the tests drive a stub. Nothing here starts a process, dials a
host or reads the environment: the real providers shell out on their own, and
OPS-5 registers them. `denied=True` means the cloud refused the call, which the
caller reports as UNKNOWN and never as absence (S3 section 2).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Dict, List, Optional, Set

#: Which provider backs a card type.
PROVIDER_OF_TYPE = {"ec2": "aws", "droplet": "digitalocean"}

#: The states an instance is reported in (a terminated one may still be listed).
INSTANCE_STATES = ("running", "stopped", "destroyed", "transitioning")


@dataclass(frozen=True)
class Instance:
    """One instance as a provider reports it, in the shape the store can log."""

    provider: str
    account: str
    region: str
    provider_id: str
    name: Optional[str] = None
    state: str = "running"
    size_slug: Optional[str] = None
    cpu_count: Optional[int] = None
    ram_mb: Optional[int] = None
    storage_gb: Optional[int] = None
    address: Optional[str] = None
    launched_at: Optional[str] = None
    key_name: Optional[str] = None
    purpose: Optional[str] = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Ingress:
    """What a security group lets reach port 22, as the diagnosis reports it (R33).

    `sources` are the IPv4 CIDR strings that may connect on port 22 through the
    instance's groups and `group_id` is the group the fix command would extend (None
    when the provider cannot say which one it is).
    """

    group_id: Optional[str] = None
    sources: tuple = ()


class ProviderError(Exception):
    """A provider call that failed; `denied` says the cloud refused it."""

    def __init__(self, call: str, message: str, *, denied: bool = False):
        super().__init__("%s: %s" % (call, message))
        self.call = call
        self.message = message
        self.denied = denied

    def __str__(self) -> str:
        return "%s: %s" % (self.call, self.message)


class Provider:
    """The interface every provider kind implements; the base refuses every call."""

    def regions(self, account) -> list:
        raise NotImplementedError("Provider.regions")

    def list_instances(self, account, region) -> list:
        raise NotImplementedError("Provider.list_instances")

    def describe(self, account, region, provider_id) -> Optional[Instance]:
        raise NotImplementedError("Provider.describe")

    def ingress_sources(self, account, region, provider_id) -> Ingress:
        """What may reach port 22 (R33); the real providers say so until OPS-24."""
        raise NotImplementedError("Provider.ingress_sources")

    def start(self, account, region, provider_id) -> None:
        raise NotImplementedError("Provider.start")

    def stop(self, account, region, provider_id) -> None:
        raise NotImplementedError("Provider.stop")


class StubProvider(Provider):
    """A provider driven by a list of instances: what every test uses."""

    def __init__(self, provider="aws", instances=(), regions=None, denied=(),
                 start_address=None):
        self.provider = provider
        self.start_address = start_address
        self.denied: Set[str] = set(denied)
        self.calls: List[tuple] = []
        self._instances: List[Instance] = list(instances)
        self._regions = None if regions is None else list(regions)
        self._ingress: Dict[str, Ingress] = {}

    def set_instances(self, instances) -> None:
        """Replace what the stub reports: "the cloud changed afterwards"."""
        self._instances = list(instances)

    def _record(self, method, account, region, provider_id=None) -> None:
        self.calls.append((method, account, region, provider_id))

    def _refuse_if_denied(self, method, region) -> None:
        if method in self.denied:
            raise ProviderError(method, "denied by the stub", denied=True)
        if region is not None and "%s:%s" % (method, region) in self.denied:
            raise ProviderError(method, "denied by the stub", denied=True)

    def _find(self, account, region, provider_id):
        for instance in self._instances:
            if (instance.account, instance.region, instance.provider_id) == (
                account, region, provider_id
            ):
                return instance
        return None

    def regions(self, account) -> list:
        self._record("regions", account, None)
        self._refuse_if_denied("regions", None)
        if self._regions is not None:
            return list(self._regions)
        found = {
            instance.region for instance in self._instances if instance.account == account
        }
        return sorted(found)

    def list_instances(self, account, region) -> list:
        self._record("list_instances", account, region)
        self._refuse_if_denied("list_instances", region)
        return [
            instance for instance in self._instances
            if instance.account == account and instance.region == region
        ]

    def describe(self, account, region, provider_id) -> Optional[Instance]:
        self._record("describe", account, region, provider_id)
        self._refuse_if_denied("describe", region)
        return self._find(account, region, provider_id)

    def set_ingress(self, provider_id, group_id=None, sources=()) -> None:
        """Script the Ingress `ingress_sources` answers for PROVIDER_ID (R33)."""
        self._ingress[provider_id] = Ingress(group_id=group_id, sources=tuple(sources))

    def ingress_sources(self, account, region, provider_id) -> Ingress:
        self._record("ingress_sources", account, region, provider_id)
        self._refuse_if_denied("ingress_sources", region)
        if self._find(account, region, provider_id) is None:
            raise ProviderError("ingress_sources", "no such instance")
        return self._ingress.get(provider_id, Ingress())

    def start(self, account, region, provider_id) -> None:
        self._record("start", account, region, provider_id)
        self._refuse_if_denied("start", region)
        self._move("start", account, region, provider_id, "running", self.start_address)

    def stop(self, account, region, provider_id) -> None:
        self._record("stop", account, region, provider_id)
        self._refuse_if_denied("stop", region)
        self._move("stop", account, region, provider_id, "stopped", None)

    def _move(self, method, account, region, provider_id, state, address) -> None:
        """Replace the instance in place: unknown ids fail as "no such instance"."""
        target = self._find(account, region, provider_id)
        if target is None:
            raise ProviderError(method, "no such instance", denied=False)
        updated = replace(target, state=state)
        if address is not None:
            updated = replace(updated, address=address)
        index = self._instances.index(target)
        self._instances[index] = updated


#: The provider implementations registered at run time (empty here: OPS-5 adds them).
_REGISTRY: Dict[str, Provider] = {}


def register(provider_kind, impl) -> None:
    _REGISTRY[provider_kind] = impl


def is_registered(provider_kind) -> bool:
    """True when a real or stub implementation is registered for this kind."""
    return provider_kind in _REGISTRY


def get(provider_kind) -> Provider:
    try:
        return _REGISTRY[provider_kind]
    except KeyError:
        raise ProviderError("get", "no provider registered for %r" % (provider_kind,))


def reset() -> None:
    _REGISTRY.clear()


def provider_kind_for(card_type) -> str:
    """The provider that backs CARD_TYPE; an unknown type is a ValueError."""
    try:
        return PROVIDER_OF_TYPE[card_type]
    except KeyError:
        raise ValueError("no provider kind for card type %r" % (card_type,))
