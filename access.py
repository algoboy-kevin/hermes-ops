"""The four pure helpers the access verbs share: a spec, a command, a clock, a banner.

Nothing here reads the store, builds an ssh argv or writes to a stream: cli.py
holds the handlers and the wording, `sshrun` holds the argv, and this module only
answers yes/no questions about text and time (S3 section 5, OPS-9).
"""

from __future__ import annotations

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
