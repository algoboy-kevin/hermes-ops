"""The real ssh runner: one argv, one `spawn.run_command`, nothing else.

This module owns no policy: `sshrun.ssh_argv` builds the command line (BatchMode=yes
always, so the plugin never prompts), `spawn.run_command` is looked up at call time
(so conftest's process bomb applies to any test that forgets to register a stub),
and a spawn failure becomes the `SshError` kind the CLI prints and refuses with.
"""

from __future__ import annotations

try:
    from . import spawn, sshrun
except ImportError:
    import spawn  # type: ignore[no-redef]
    import sshrun  # type: ignore[no-redef]


class RealSsh(sshrun.SshRunner):
    """Ssh via the system `ssh` binary, never through a shell.

    The host key is trusted the first time it is seen (`accept_new`): a machine the
    store has never met must not stop an owner who typed the command, while a key
    that CHANGED is still refused by ssh itself.
    """

    def run(self, target, command, *, timeout=sshrun.CALL_TIMEOUT_S):
        """Run COMMAND on TARGET; a connection that did not happen raises SshError."""
        argv = sshrun.ssh_argv(target, command, accept_new=True)
        try:
            done = spawn.run_command(argv, timeout=timeout)
        except spawn.SpawnError as exc:
            if exc.kind == "missing":
                raise sshrun.SshError("missing", "ssh not found")
            if exc.kind == "timeout":
                raise sshrun.SshError(
                    "timeout", "ssh did not answer within %ss" % (timeout,)
                )
            raise sshrun.SshError(exc.kind, "ssh could not be run")
        return sshrun.SshResult(rc=done.rc, stdout=done.stdout, stderr=done.stderr)

    def interactive(self, argv) -> int:
        """Hand the terminal to ARGV: the rc is ssh's own (OPS-9, no parsing)."""
        try:
            return spawn.run_interactive(list(argv))
        except spawn.SpawnError as exc:
            if exc.kind == "missing":
                raise sshrun.SshError("missing", "ssh not found")
            raise sshrun.SshError(exc.kind, "ssh could not be run")
