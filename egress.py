"""Where the operator's own address comes from: one curl, behind an interface.

A security group must allow the address this machine leaves from, not an address of
the instance, so the connection diagnosis has to know its own egress address (R33).
`EgressSource` is the interface, `StubEgress` answers from a script in tests, and
`RealEgress` runs ONE curl through spawn.py — the plugin's only process boundary —
so this module stays free of any client of its own and dials nothing itself.
"""

from __future__ import annotations

import ipaddress
from typing import Optional

#: The one public-address service and how long curl may take (seconds).
CHECKIP_URL = "https://checkip.amazonaws.com"
CURL_TIMEOUT_S = 10
CALL_TIMEOUT_S = 15


class EgressError(Exception):
    """An address that could not be learned; the message says which way it failed."""


class EgressSource:
    """The interface every source implements; the base refuses to answer."""

    def address(self) -> str:
        raise NotImplementedError("EgressSource.address")


class StubEgress(EgressSource):
    """A source that answers IP, or raises ERROR: what tests use."""

    def __init__(self, ip=None, error=None):
        self.ip = ip
        self.error = error

    def address(self) -> str:
        if self.error is not None:
            raise self.error
        return self.ip


class RealEgress(EgressSource):
    """This machine's public IPv4, read from CHECKIP_URL by one curl via spawn.py."""

    def address(self) -> str:
        try:
            from . import spawn
        except ImportError:
            import spawn  # type: ignore[no-redef]
        argv = ["curl", "--silent", "--show-error", "--max-time", str(CURL_TIMEOUT_S),
                CHECKIP_URL]
        try:
            done = spawn.run_command(argv, timeout=CALL_TIMEOUT_S)
        except spawn.SpawnError as exc:
            raise EgressError("could not run curl: %s" % (exc.kind,))
        if done.rc != 0:
            raise EgressError("curl exited rc %d" % (done.rc,))
        text = (done.stdout or "").strip()
        try:
            parsed = ipaddress.ip_address(text)
        except ValueError:
            raise EgressError("not an IP address: %r" % (text,))
        if parsed.version != 4:
            raise EgressError("not an IPv4 address: %s" % (parsed,))
        return str(parsed)


# --- the source registry ---------------------------------------------------------
#
# `get_source` asks for "the" source; tests swap one in, and the real one is built
# lazily so importing this module reads nothing and runs nothing.

_source: Optional[EgressSource] = None


def set_source(source) -> None:
    """Make SOURCE the source `get_source` answers with (a test does this)."""
    global _source
    _source = source


def get_source() -> EgressSource:
    """The registered source, else the real one, built once and cached."""
    global _source
    if _source is None:
        _source = RealEgress()
    return _source


def reset_source() -> None:
    """Forget the registered source: the next `get_source` is the real one again."""
    global _source
    _source = None
