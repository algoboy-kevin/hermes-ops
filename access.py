"""The pure helpers the access verbs share: a spec, a command, a clock, a banner.

Nothing here reads the store, builds an ssh argv or writes to a stream: cli.py
holds the handlers and the wording, `sshrun` holds the argv, and this module only
answers yes/no questions about text and time (S3 section 5, OPS-9) plus the lines
of a connection diagnosis (R33, OPS-26).
"""

from __future__ import annotations

import ipaddress
import re
import shlex

try:
    from . import plan
except ImportError:
    import plan  # type: ignore[no-redef]

#: One tunnel forward, `[BIND:]PORT:HOST:PORT` (the brief's pattern, verbatim).
SPEC_PATTERN = (
    r"^([A-Za-z0-9][A-Za-z0-9.-]*:)?\d{1,5}:[A-Za-z0-9][A-Za-z0-9._-]*:\d{1,5}$"
)
_SPEC_RE = re.compile(SPEC_PATTERN, re.ASCII)

PORT_MIN = 1
PORT_MAX = 65535

#: A card observed longer ago than this is stale enough to re-read (seconds).
STALE_SECONDS = 300

#: What ssh prints when the host it reached is not the host that was pinned.
HOST_KEY_CHANGED = "REMOTE HOST IDENTIFICATION HAS CHANGED"


def valid_spec(text) -> bool:
    """True for `[BIND:]PORT:HOST:PORT` with both ports inside 1..65535."""
    if not isinstance(text, str) or not text:
        return False
    match = _SPEC_RE.match(text)
    if match is None or match.end() != len(text):   # `$` alone would allow a newline
        return False
    tokens = text.split(":")
    try:
        ports = (int(tokens[-3]), int(tokens[-1]))   # PORT, HOST, PORT
    except (IndexError, ValueError):
        return False
    return all(PORT_MIN <= port <= PORT_MAX for port in ports)


def join_command(parts) -> str:
    """One element is the command as typed; several are quoted for a remote shell."""
    parts = list(parts or [])
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return shlex.join(parts)


def stale(last_observed_at, now, limit=STALE_SECONDS) -> bool:
    """True when the card was last observed more than LIMIT seconds before NOW."""
    if not last_observed_at:
        return True
    age = (plan.parse_utc(now) - plan.parse_utc(last_observed_at)).total_seconds()
    return age > limit


def is_host_key_change(stderr) -> bool:
    """True when ssh's own banner says the host key is not the one we pinned."""
    return HOST_KEY_CHANGED in (stderr or "")


def diagnose(*, kind, account, region, provider_id, state, state_error,
             ingress, ingress_error, egress, egress_error) -> list:
    """The lines of a failed connection's diagnosis, in order; nothing printed (R33).

    Every fact is handed in: `state`/`ingress`/`egress` when the provider and the
    network answered, the matching `*_error` text when they did not. An AWS card
    whose address is not allowed gets the exact read-only fix command, PRINTED and
    never run; a DigitalOcean card gets the firewall line and no command at all.
    A source CIDR that cannot be parsed is ignored, so the function never raises.
    """
    lines = []
    if state is not None:
        lines.append("diagnosis  instance %s is %s" % (provider_id, state))
    else:
        lines.append("diagnosis  UNKNOWN describe: %s" % (state_error,))
    if egress is not None:
        lines.append("diagnosis  your address is %s" % (egress,))
    else:
        lines.append("diagnosis  UNKNOWN egress: %s" % (egress_error,))

    aws = kind == "aws"
    if aws:
        if ingress is not None:
            sources = ", ".join(ingress.sources) if ingress.sources else "nothing"
            lines.append("diagnosis  port 22 is open to: %s  (group %s)"
                         % (sources, ingress.group_id or "-"))
        else:
            lines.append("diagnosis  UNKNOWN ingress_sources: %s" % (ingress_error,))

    if state is not None and state != "running":
        lines.append("diagnosis  the provider reports the instance %s, not running;"
                     " try: hermes ops sync" % (state,))

    if aws and egress is not None and ingress is not None:
        allowed = False
        try:
            address = ipaddress.ip_address(str(egress))
        except ValueError:
            address = None
        if address is not None:
            for source in ingress.sources:
                try:
                    network = ipaddress.ip_network(str(source), strict=False)
                except ValueError:
                    continue                # a source we cannot parse allows nothing
                if network.version == address.version and address in network:
                    allowed = True
                    break
        if allowed:
            lines.append("diagnosis  your address is allowed on port 22; the cause is"
                         " elsewhere (sshd, key, route, host firewall)")
        else:
            lines.append("diagnosis  your address is NOT allowed on port 22")
            if ingress.group_id is None:
                lines.append("diagnosis  no security group id is known; look at the"
                             " instance's groups in the console")
            else:
                lines.append("diagnosis  fix (printed, not run): " + " ".join([
                    "aws", "--profile", shlex.quote(str(account)),
                    "--region", shlex.quote(str(region)),
                    "ec2", "authorize-security-group-ingress",
                    "--group-id", shlex.quote(str(ingress.group_id)),
                    "--protocol", "tcp", "--port", "22",
                    "--cidr", shlex.quote("%s/32" % (egress,)),
                ]))

    if kind == "digitalocean":
        target = "%s/32" % (egress,) if egress is not None else "your address"
        lines.append("diagnosis  DigitalOcean cloud firewalls are not read in v0.2.0;"
                     " check the firewall of droplet %s for %s" % (provider_id, target))
    return lines
