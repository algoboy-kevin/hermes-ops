"""Pure model rules for the `ops` plugin: names, field ownership, coercion, states.

No sqlite3, no file reads, no Hermes imports. The store (store.py) validates every
raw string here BEFORE it writes anything, and the schema carries no CHECK
constraints on enumerations: adding a value is a model change, not a table rebuild.
"""

from __future__ import annotations

import os
import re
from typing import Optional

TYPES = ("ec2", "droplet")
KEEP = ("keep", "throwaway")
ALLOW_RUN = ("yes", "no")
#: OPS-8: what the process table said, and the one verdict derived from it (ruling 2).
PROCESS_ALIVE = ("true", "false", "unknown")
LIVENESS = ("ok", "down", "unknown")
STATES = ("drafted", "running", "stopped", "destroyed")
RATE_SOURCES = ("api", "catalog", "manual")
MOUNT_SOURCES = ("observed", "declared")
KINDS = ("add", "set", "observe", "run")

DECLARED = (
    "type", "account", "region", "purpose", "notes", "keep", "key_pointer",
    "login_user", "ssh_port", "route", "running_rate", "stopped_rate", "rate_source",
    "watch_process", "watch_path", "allow_run",
)
OBSERVED = (
    "state", "address", "size_slug", "cpu_count", "ram_mb", "storage_gb",
    "disk_used_gb", "launched_at", "uptime_s", "process_alive",
    "newest_file_age_s", "watch_free_gb", "liveness", "services",
)

LEGAL_MOVES = {
    "drafted": ("running", "destroyed"),
    "running": ("stopped", "destroyed"),
    "stopped": ("running", "destroyed"),
    "destroyed": (),
}

#: Fields whose value may be absent; everything else is refused as "missing".
NULLABLE = (
    "purpose", "notes", "key_pointer", "login_user", "route", "running_rate",
    "stopped_rate", "rate_source", "address", "size_slug", "cpu_count", "ram_mb",
    "storage_gb", "disk_used_gb", "launched_at", "watch_process", "watch_path",
    "uptime_s", "process_alive", "newest_file_age_s", "watch_free_gb", "liveness",
    "services",
)

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")
_LAUNCHED_AT_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
_ENUMS = {
    "type": TYPES, "keep": KEEP, "rate_source": RATE_SOURCES, "state": STATES,
    "allow_run": ALLOW_RUN, "process_alive": PROCESS_ALIVE, "liveness": LIVENESS,
}
_PATH_PREFIXES = ("/", "~", "./")


class Refused(Exception):
    """A value or a verb the model does not accept. `rule` names why."""

    def __init__(self, rule: str, message: str, *, field=None, verb=None):
        super().__init__(message)
        self.rule = rule
        self.message = message
        self.field = field
        self.verb = verb

    def __str__(self) -> str:
        return self.message


def validate_name(name) -> str:
    """3-40 chars of lowercase letters, digits and hyphens; no leading/trailing hyphen."""
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise Refused(
            "name",
            "card name must be 3-40 characters of a-z, 0-9 and '-', and must not"
            " start or end with '-': %r" % (name,),
            field="name",
        )
    return name


def owner_of(field) -> Optional[str]:
    """"declared", "observed" or None for a field the schema does not have."""
    if field in DECLARED:
        return "declared"
    if field in OBSERVED:
        return "observed"
    return None


def check_owner(field, verb) -> None:
    """The one verb that may write `field`: add/set for declared, observe for observed."""
    owner = owner_of(field)
    if owner is None:
        allowed = OBSERVED if verb == "observe" else DECLARED
        raise Refused(
            "unknown_field",
            "%r is not a field; allowed for %s: %s" % (field, verb, ", ".join(allowed)),
            field=field,
            verb=verb,
        )
    if owner == "declared":
        accepted = verb in ("add", "set")
    else:
        accepted = verb == "observe"
    if not accepted:
        owning_verb = "set" if owner == "declared" else "observe"
        raise Refused(
            "wrong_verb",
            "%s is %s %s field; use %s, not %s"
            % (field, "an" if owner == "observed" else "a", owner, owning_verb, verb),
            field=field,
            verb=owning_verb,
        )


def coerce(field, raw):
    """Turn a raw CLI string (or None) into the stored value, or refuse it."""
    if field not in DECLARED and field not in OBSERVED:
        raise Refused(
            "unknown_field",
            "%r is not a field; allowed: %s" % (field, ", ".join(DECLARED + OBSERVED)),
            field=field,
        )
    value = raw.strip() if isinstance(raw, str) else raw
    if value is None or value == "":
        if field in NULLABLE:
            return None
        raise Refused("missing", "%s is required" % field, field=field)
    if field in _ENUMS:
        allowed = _ENUMS[field]
        if value not in allowed:
            raise Refused(
                "enum",
                "%s must be one of: %s" % (field, ", ".join(allowed)),
                field=field,
            )
        return value
    if field == "ssh_port":
        number = _as_int(field, value)
        if not 1 <= number <= 65535:
            raise Refused("range", "ssh_port must be 1..65535: %r" % (raw,), field=field)
        return number
    if field in ("cpu_count", "ram_mb", "storage_gb", "disk_used_gb",
                 "uptime_s", "newest_file_age_s", "watch_free_gb"):
        number = _as_int(field, value)
        if number < 0:
            raise Refused("range", "%s must be >= 0: %r" % (field, raw), field=field)
        return number
    if field in ("running_rate", "stopped_rate"):
        try:
            rate = float(value)
        except (TypeError, ValueError):
            raise Refused("format", "%s must be a number: %r" % (field, raw), field=field)
        if rate < 0:
            raise Refused("range", "%s must be >= 0: %r" % (field, raw), field=field)
        return rate
    if field == "launched_at":
        if not _LAUNCHED_AT_RE.match(str(value)):
            raise Refused(
                "format",
                "launched_at must look like 2026-11-27T10:00:00Z: %r" % (raw,),
                field=field,
            )
        return str(value)
    if field in ("watch_process", "services"):
        text = str(value)
        if "\n" in text or "\r" in text or "\0" in text:
            raise Refused("format", "%s must be one line: %r" % (field, raw), field=field)
        return text
    if field == "watch_path":
        text = str(value)
        if not text.startswith(("/", "~")):
            raise Refused(
                "format",
                "watch_path must be an absolute path on the host (/... or ~/...): %r" % (raw,),
                field=field,
            )
        return text
    return str(value)


def _as_int(field, value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise Refused("format", "%s must be a whole number: %r" % (field, value), field=field)


def check_transition(old, new) -> None:
    """The state machine: same state is a no-op, `destroyed` is terminal."""
    if old not in STATES:
        raise Refused(
            "enum",
            "unknown state %r; legal states: %s" % (old, ", ".join(STATES)),
            field="state",
            verb="observe",
        )
    if new not in STATES:
        raise Refused(
            "enum",
            "unknown state %r; legal states: %s" % (new, ", ".join(STATES)),
            field="state",
            verb="observe",
        )
    if new == old or new in LEGAL_MOVES[old]:
        return
    if not LEGAL_MOVES[old]:
        raise Refused(
            "transition",
            "%r is terminal: no further state change is allowed" % (old,),
            field="state",
            verb="observe",
        )
    raise Refused(
        "transition",
        "cannot move from %r to %r; legal moves from %r: %s"
        % (old, new, old, ", ".join(LEGAL_MOVES[old])),
        field="state",
        verb="observe",
    )


def mount_flags(mounts) -> list:
    """One row per product: observed tag, declared tag and the comparison status."""
    by_product = {}
    for mount in mounts:
        source = mount.get("source")
        if source not in MOUNT_SOURCES:
            continue
        product = mount["product"]
        entry = by_product.get(product)
        if entry is None:
            entry = {"product": product, "observed": None, "declared": None, "status": None}
            by_product[product] = entry
        entry[source] = mount.get("build_tag")
    flags = []
    for product in sorted(by_product):
        entry = by_product[product]
        observed = entry["observed"]
        declared = entry["declared"]
        if observed is not None and declared is not None:
            entry["status"] = "ok" if observed == declared else "mismatch"
        elif observed is not None:
            entry["status"] = "observed"
        else:
            entry["status"] = "declared"
        flags.append(entry)
    return flags


def key_pointer_finding(pointer, *, exists, mode) -> Optional[str]:
    """Describe what is wrong with a key file POINTER; never opens the file.

    Only an absolute path, a `~` path or a `./` path is a file pointer. A provider
    key name (or no pointer at all) is not checked and never calls exists/mode.
    """
    if not pointer or not str(pointer).startswith(_PATH_PREFIXES):
        return None
    path = os.path.expanduser(str(pointer))
    if not exists(path):
        return "key file missing: %s" % path
    bits = mode(path) & 0o777
    if bits != 0o600:
        return "key file mode 0o%s is not 0o600: %s" % (format(bits, "o"), path)
    return None
