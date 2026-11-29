"""Pure sync logic: which accounts to scan, what the cloud said, what to propose.

No process, no argv, no socket, no clock of its own. Every cloud call arrives as
a `ScopeRead` from the registered provider, and every proposal change is one flat
dict; the CLI formats them and the store writes them (S3 sections 2 and 3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

try:
    from . import cloud, model, plan, providers, store
except ImportError:
    import cloud  # type: ignore[no-redef]
    import model  # type: ignore[no-redef]
    import plan  # type: ignore[no-redef]
    import providers  # type: ignore[no-redef]
    import store  # type: ignore[no-redef]

OBSERVE_FIELDS = ("address", "cpu_count", "ram_mb", "storage_gb", "launched_at")
DRIFT_FIELDS = ("state", "size_slug")

_MAX_AGE_RE = re.compile(r"^\d+[smh]$")
_UNITS = {"s": 1, "m": 60, "h": 3600}
_KIND_RANK = {
    "observe": 0, "new-incarnation": 1, "drift": 2, "untracked": 3, "unknown": 4,
}


def parse_max_age(text) -> int:
    """`30s`, `5m`, `2h` -> seconds; anything else is a usage refusal."""
    if not isinstance(text, str) or not _MAX_AGE_RE.match(text):
        raise model.Refused(
            "max_age", "max-age must be a number followed by s, m or h: %r" % (text,),
            field="max_age",
        )
    return int(text[:-1]) * _UNITS[text[-1]]


def age_label(seconds) -> str:
    """Floor seconds to the coarsest whole unit under an hour."""
    seconds = int(seconds)
    if seconds < 60:
        return "%ds" % seconds
    if seconds < 3600:
        return "%dm" % (seconds // 60)
    return "%dh" % (seconds // 3600)


@dataclass(frozen=True)
class Target:
    provider: str
    account: str


def select_targets(con, *, account=None, provider=None) -> list:
    """AWS profiles plus the DO contexts already used by droplet cards."""
    if provider is not None and provider not in ("aws", "digitalocean"):
        raise model.Refused(
            "usage", "provider must be aws or digitalocean: %r" % (provider,),
            field="provider",
        )
    targets = [Target("aws", name) for name in cloud.AWS_PROFILES]
    rows = con.execute(
        "SELECT DISTINCT account FROM card WHERE type = 'droplet' ORDER BY account"
    )
    targets.extend(Target("digitalocean", row["account"]) for row in rows)
    if account is not None:
        wanted = Target("digitalocean", account)
        if provider == "digitalocean" and wanted not in targets:
            targets.append(wanted)             # first use of a new DO context
        targets = [target for target in targets if target.account == account]
    if provider is not None:
        targets = [target for target in targets if target.provider == provider]
    if account is not None and not targets:
        raise model.Refused(
            "usage",
            "no provider uses account %r; name --provider aws|digitalocean" % (account,),
            field="account",
        )
    if not targets:
        raise model.Refused("usage", "no scopes to scan; name --account and --provider",
                            field="account")
    return targets


def scanned_accounts(con) -> set:
    """The accounts a default sync would scan now (profiles plus DO card contexts)."""
    return {target.account for target in select_targets(con)}


@dataclass
class ScopeRead:
    provider: str
    account: str
    region: str
    instances: list
    error: Optional[dict]
    calls: int
    denied: int


@dataclass
class Reading:
    scopes: list
    unknown: list
    calls: int
    denied: int


def _card_regions(con, target) -> list:
    card_type = "ec2" if target.provider == "aws" else "droplet"
    rows = con.execute(
        "SELECT DISTINCT region FROM card WHERE type = ? AND account = ? ORDER BY region",
        (card_type, target.account),
    )
    return [row["region"] for row in rows]


def read_clouds(con, targets, *, region=None) -> Reading:
    """Read each target scope; one failed call never stops the other scopes."""
    reading = Reading(scopes=[], unknown=[], calls=0, denied=0)
    for target in targets:
        cloud.ensure_registered(target.provider)
        impl = providers.get(target.provider)
        regions_call_made = region is None
        regions_denied = False
        if region is not None:
            regions = [region]
        else:
            try:
                regions = sorted(set(impl.regions(target.account)))
            except providers.ProviderError as exc:
                regions = sorted(set(_card_regions(con, target)))
                if target.provider == "aws":
                    regions = sorted(set(regions) | set(cloud.AWS_FALLBACK_REGIONS))
                regions_denied = exc.denied
                reading.unknown.append({
                    "provider": target.provider, "account": target.account, "region": None,
                    "call": exc.call, "message": exc.message, "denied": exc.denied,
                })
        for scope_region in regions:
            calls = 2 if regions_call_made else 1
            denied = 1 if regions_denied else 0
            try:
                instances = list(impl.list_instances(target.account, scope_region))
                error = None
            except providers.ProviderError as exc:
                instances = []
                error = {
                    "call": exc.call, "message": exc.message, "denied": exc.denied,
                }
                if exc.denied:
                    denied += 1
            reading.scopes.append(ScopeRead(
                target.provider, target.account, scope_region, instances, error,
                calls, denied,
            ))
    reading.calls = sum(scope.calls for scope in reading.scopes)
    reading.denied = sum(scope.denied for scope in reading.scopes)
    return reading


def _change(kind, *, provider, account, region, provider_id, field, old=None, new=None,
            card=None, detail=None, **extra) -> dict:
    value = {
        "kind": kind, "card": card, "provider": provider, "account": account,
        "region": region, "provider_id": provider_id, "field": field,
        "old": old, "new": new, "detail": detail,
    }
    value.update(extra)
    return value


def _compare(card, instance, scope, changes) -> None:
    # Ruling 2: size_slug is observed only while the card has no size yet; once it
    # has one, a difference is drift and is never applied to the card.
    for field in OBSERVE_FIELDS + ("size_slug",):
        new = getattr(instance, field)
        old = card.get(field)
        if new is None or new == old:
            continue
        if field == "size_slug" and old is not None:
            continue
        changes.append(_change(
            "observe", provider=scope.provider, account=scope.account, region=scope.region,
            provider_id=instance.provider_id, card=card["name"], field=field, old=old, new=new,
        ))
    for field in DRIFT_FIELDS:
        old = card.get(field)
        new = getattr(instance, field)
        if field == "size_slug" and old is None:
            continue
        if new == old:
            continue
        changes.append(_change(
            "drift", provider=scope.provider, account=scope.account, region=scope.region,
            provider_id=instance.provider_id, card=card["name"], field=field, old=old,
            new=new if new is not None else "absent",
        ))


def build_changes(con, reading) -> tuple:
    """Return (changes, matched cards) for every scope that answered."""
    changes = []
    matched = []
    known_ids = {
        row["provider_id"] for row in con.execute("SELECT provider_id FROM incarnation")
    }
    cards = store.list_cards(con, include_destroyed=True)
    open_ids = {}
    for card in cards:
        row = store._open_incarnation(con, card["name"])
        if row is not None:
            open_ids[card["name"]] = row["provider_id"]
    claimed_ids = set()

    for scope in reading.scopes:
        if scope.error is not None:
            error = scope.error
            changes.append(_change(
                "unknown", provider=scope.provider, account=scope.account,
                region=scope.region, provider_id=None, field=error["call"], new="UNKNOWN",
                detail=error["message"], denied=error["denied"],
            ))
            continue
        by_id = {}
        for instance in scope.instances:
            by_id.setdefault(instance.provider_id, instance)
        for card in cards:
            name = card["name"]
            if (card["account"], card["region"]) != (scope.account, scope.region):
                continue
            if card["state"] in ("drafted", "destroyed"):
                continue
            open_id = open_ids.get(name)
            if open_id is None:
                continue
            if open_id in by_id:
                instance = by_id[open_id]
                matched.append({
                    "card": name, "account": scope.account, "region": scope.region,
                })
                _compare(card, instance, scope, changes)
                continue
            candidates = [
                instance for instance in scope.instances
                if instance.name == name and instance.state in ("running", "stopped")
                and instance.provider_id not in known_ids
                and instance.provider_id not in claimed_ids
            ]
            if len(candidates) == 1:
                instance = candidates[0]
                claimed_ids.add(instance.provider_id)
                changes.append(_change(
                    "new-incarnation", provider=scope.provider, account=scope.account,
                    region=scope.region, provider_id=instance.provider_id, card=name,
                    field="incarnation", old=open_id, new=instance.provider_id,
                ))
                matched.append({
                    "card": name, "account": scope.account, "region": scope.region,
                })
                _compare(card, instance, scope, changes)
            else:
                changes.append(_change(
                    "drift", provider=scope.provider, account=scope.account,
                    region=scope.region, provider_id=open_id, card=name, field="state",
                    old=card["state"], new="absent",
                ))
        for instance in scope.instances:
            if instance.state not in ("running", "stopped"):
                continue
            if instance.provider_id in known_ids or instance.provider_id in claimed_ids:
                continue
            changes.append(_change(
                "untracked", provider=scope.provider, account=scope.account,
                region=scope.region, provider_id=instance.provider_id, field="untracked",
                old=None, new=instance.state, size=instance.size_slug,
            ))

    for entry in reading.unknown:
        changes.append(_change(
            "unknown", provider=entry["provider"], account=entry["account"],
            region=entry["region"], provider_id=None, field=entry["call"], new="UNKNOWN",
            detail=entry["message"], denied=entry["denied"],
        ))
    return changes, matched


def changes_id(changes) -> str:
    """The id hashes changes only: `detail` carries error text and is excluded."""
    return plan.proposal_id([
        {key: value for key, value in change.items() if key != "detail"}
        for change in changes
    ])


def body_of(reading, changes, targets, region) -> dict:
    """The exact body stored with the proposal."""
    return {
        "targets": [{"provider": target.provider, "account": target.account}
                    for target in targets],
        "region": region,
        "scopes": [{
            "provider": scope.provider, "account": scope.account, "region": scope.region,
            "ok": scope.error is None, "calls": scope.calls, "denied": scope.denied,
        } for scope in reading.scopes],
        "calls": reading.calls,
        "denied": reading.denied,
        "changes": changes,
    }


def sort_changes(changes) -> list:
    """A stable display order: by kind, then card, field and provider id."""
    return sorted(changes, key=lambda change: (
        _KIND_RANK.get(change["kind"], 99),
        change.get("card") or "",
        change["field"],
        change.get("provider_id") or "",
    ))
