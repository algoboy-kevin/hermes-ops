"""ops: Hermes ops plugin.

Registers one CLI command, ``hermes ops`` (cards in one SQLite file). No tools, no
hooks, no network, no credentials in v0.1.0. ``register(ctx)`` must never raise.
"""

from __future__ import annotations

import logging

_log = logging.getLogger(__name__)
CLI_NAME = "ops"


def register(ctx) -> None:
    """Register the CLI command. Never raise."""
    try:
        from .cli import ops_command, register_cli
    except Exception:  # pragma: no cover - defensive, import-time only
        _log.exception("ops: could not import its modules; nothing registered")
        return

    try:
        ctx.register_cli_command(
            name=CLI_NAME,
            help="Hermes ops: cards for your cloud machines",
            setup_fn=register_cli,
            handler_fn=ops_command,
            description="Hermes ops plugin: cards (cost per day, mounted build, specs, state) for the machines you keep. Cloud verbs arrive in v0.2.0.",
        )
    except Exception:  # pragma: no cover - a failure must not kill plugin loading
        _log.exception("ops: CLI command %s not registered", CLI_NAME)
