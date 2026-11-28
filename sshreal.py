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
    """Ssh via the system `ssh` binary, never through a shell, never interactive."""

    def run(self, target, command, *, timeout=sshrun.CALL_TIMEOUT_S):
        """Run COMMAND on TARGET; a connection that did not happen raises SshError."""
        argv = sshrun.ssh_argv(target, command)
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
