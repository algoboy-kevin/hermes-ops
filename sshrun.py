"""The ssh runner for `ops`: a pure argv builder, a result type and a stub.

Nothing is spawned and nothing is dialled here: `SshRunner` is the interface the
access verbs call, `StubSsh` answers from a script in tests, and `ssh_argv` builds
the exact command line (also what `--print` shows and the page copies).
BatchMode=yes is always present: the plugin never prompts for a password.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from os.path import expanduser
from typing import Dict, List, Optional

CONNECT_TIMEOUT_S = 10
CALL_TIMEOUT_S = 60

#: A key pointer with one of these prefixes is a file; anything else is a provider
#: key NAME, which ssh resolves itself (so no -i is passed).
_KEY_FILE_PREFIXES = ("/", "~", "./")


@dataclass(frozen=True)
class SshTarget:
    host: str
    port: int = 22
    user: Optional[str] = None
    key_pointer: Optional[str] = None


@dataclass(frozen=True)
class SshResult:
    rc: int
    stdout: str = ""
    stderr: str = ""


class SshError(Exception):
    """A connection that did not happen; `kind` names why."""

    def __init__(self, kind: str, message: str):
        super().__init__("%s: %s" % (kind, message))
        self.kind = kind
        self.message = message

    def __str__(self) -> str:
        return "%s: %s" % (self.kind, self.message)


class SshRunner:
    """The interface every runner implements; the base refuses every call."""

    def run(self, target, command, *, timeout=CALL_TIMEOUT_S) -> SshResult:
        raise NotImplementedError("SshRunner.run")

    def interactive(self, argv) -> int:
        """Hand the terminal to this argv and answer its return code (OPS-9)."""
        raise NotImplementedError("SshRunner.interactive")


class StubSsh(SshRunner):
    """A runner that answers from a dict of exact command strings: what tests use."""

    def __init__(self, script=None, error=None, interactive_rc=0):
        self.script: Dict[str, SshResult] = dict(script or {})
        self.error = error
        self.interactive_rc = interactive_rc
        self.calls: List[tuple] = []

    def run(self, target, command, *, timeout=CALL_TIMEOUT_S) -> SshResult:
        self.calls.append((target, command))
        if self.error is not None:
            raise self.error
        scripted = self.script.get(command)
        if scripted is not None:
            return scripted
        return SshResult(127, "", "stub: no script for " + command)

    def interactive(self, argv) -> int:
        self.calls.append(("interactive", list(argv)))
        return self.interactive_rc


def ssh_argv(target, remote_command=None, *, tty=False, forwards=(), accept_new=False) -> list:
    """The exact argv an ssh call uses.

    `tty` is an interactive hand-over, `forwards` is one `-L SPEC` per entry with a
    matching `-N`, and `accept_new` trusts a host's key the first time (OPS-9). The
    defaults are byte-identical to the argv every earlier caller built.
    """
    argv = ["ssh", "-o", "ConnectTimeout=%d" % CONNECT_TIMEOUT_S, "-o", "BatchMode=yes"]
    if accept_new:
        argv.extend(["-o", "StrictHostKeyChecking=accept-new"])
    if tty:
        argv.append("-t")
    if forwards:
        argv.append("-N")
        for spec in forwards:
            argv.extend(["-L", str(spec)])
    argv.extend(["-p", str(target.port)])
    pointer = target.key_pointer
    if pointer and str(pointer).startswith(_KEY_FILE_PREFIXES):
        argv.extend(["-i", expanduser(str(pointer))])
    argv.append("%s@%s" % (target.user, target.host) if target.user else target.host)
    if remote_command is not None:
        argv.append(remote_command)
    return argv


def ssh_print(target, remote_command=None, *, tty=False, forwards=(), accept_new=False) -> str:
    """The argv as ONE copyable shell string (what `--print` prints)."""
    return shlex.join(ssh_argv(target, remote_command, tty=tty, forwards=forwards,
                               accept_new=accept_new))


# --- the runner registry ---------------------------------------------------------
#
# `check` asks for "the" runner; tests swap one in, and the real one is imported
# lazily so this module keeps its promise of no process and no network (the
# import of sshreal.py — and so spawn.py — only happens when nothing is set).

_runner: Optional[SshRunner] = None


def set_runner(runner) -> None:
    """Make RUNNER the runner `get_runner` answers with (a test does this)."""
    global _runner
    _runner = runner


def get_runner() -> SshRunner:
    """The registered runner, else the real one, built once and cached."""
    global _runner
    if _runner is None:
        try:
            from .sshreal import RealSsh
        except ImportError:
            from sshreal import RealSsh  # type: ignore[no-redef]
        _runner = RealSsh()
    return _runner


def reset_runner() -> None:
    """Forget the registered runner: the next `get_runner` is the real one again."""
    global _runner
    _runner = None
