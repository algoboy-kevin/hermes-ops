"""The only process boundary in `ops`: one narrow wrapper around subprocess.run.

Nothing else in the plugin starts a process. The wrapper takes an argv LIST, never
a shell string, reads no environment and no credential file, and turns the two
failures it can describe into `SpawnError` so callers can report them as a failed
cloud call rather than a missing instance (S3 section 2).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Completed:
    """One finished command: its return code and the two text streams."""

    rc: int
    stdout: str = ""
    stderr: str = ""


class SpawnError(Exception):
    """A command that could not be run: `kind` is "timeout" or "missing"."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def run_interactive(argv) -> int:
    """Run ARGV with the caller's own stdio; answer its return code (OPS-9).

    No capture and no deadline: this is a terminal handed over to ssh, so the user
    reads ssh's own prompts and messages. Only a missing binary is describable.
    """
    try:
        done = subprocess.run(list(argv), check=False)
    except FileNotFoundError:
        raise SpawnError("missing")
    return done.returncode


def run_command(argv, *, timeout) -> Completed:
    """Run ARGV with a deadline; never through a shell, never with inherited stdin."""
    try:
        done = subprocess.run(
            list(argv), capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL, check=False,
        )
    except subprocess.TimeoutExpired:
        raise SpawnError("timeout")
    except FileNotFoundError:
        raise SpawnError("missing")
    return Completed(rc=done.returncode, stdout=done.stdout, stderr=done.stderr)
