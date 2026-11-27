"""ops: Hermes ops plugin (scaffold).

Registers one CLI command, ``hermes ops``, whose only behaviour is a loud
NOT IMPLEMENTED (exit 2). No tools, no hooks, no network, no credentials.
``register(ctx)`` must never raise.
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
            help="Hermes ops (scaffold: not implemented)",
            setup_fn=register_cli,
            handler_fn=ops_command,
            description="Hermes ops plugin. Scaffold: every verb is a stub until the product is defined.",
        )
    except Exception:  # pragma: no cover - a failure must not kill plugin loading
        _log.exception("ops: CLI command %s not registered", CLI_NAME)
