"""ops: Hermes ops plugin — a UI-only viewer over james.

The plugin registers no CLI command, no tool, no hook, no skill and no session
hint. The terminal surface is ``james`` itself; the desktop page reads
``james <verb> --json`` and owns no machine facts.
"""

from __future__ import annotations


def register(ctx) -> None:
    """The page is the only surface; there is nothing to register. Never raise."""
    return None
