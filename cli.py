"""CLI for the `ops` plugin: scaffold only.

No verb exists yet. `hermes ops` prints that nothing is implemented and exits 2, so a
caller can never mistake the scaffold for a working command.
"""

from __future__ import annotations

import argparse
import sys

CLI_NAME = "ops"
NOT_IMPLEMENTED_EXIT = 2


def register_cli(subparser: argparse.ArgumentParser) -> None:
    """Attach the (empty) verb tree to the `hermes ops` subparser."""
    subparser.description = "Hermes ops plugin. Scaffold: nothing is implemented yet."


def ops_command(args: argparse.Namespace) -> int:
    """Loud stub: never a silent success."""
    print("hermes ops: NOT IMPLEMENTED (scaffold only, no verbs defined yet)", file=sys.stderr)
    return NOT_IMPLEMENTED_EXIT
