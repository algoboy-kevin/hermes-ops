"""A dependency-free process seam over james' ``--json`` contract.

The ops page is a viewer over james, not a second backend. Every machine fact
the page shows comes from exactly one place: a ``james <verb> --json`` process
started here. This module builds that argv from a fixed allowlist, runs it with
``shell=False``, and turns every failure into a typed error whose ``code``,
``message`` and ``fix`` the page can render. It imports nothing outside the
standard library, keeps no cache, opens no store, and writes no product file.

Two contract facts shape the code:

* james always emits ``schema`` and ``ok``. A present schema other than
  ``SUPPORTED_SCHEMA`` is refused (``schema_too_new`` / ``bad_schema``) instead
  of parsed best-effort, and a present ``ok:false`` is an error even on exit 0.
* A non-zero exit is an error even when a full envelope is present (live
  ``james show does-not-exist --json`` prints ``ok:false`` and exits 1). When a
  non-zero exit carries no JSON at all, exit 2 means the store is not readable
  (``store_unavailable``); any other exit is a generic ``james_error``.

stderr is captured only to keep it out of the terminal. It is never parsed for
a message and never placed in an exception, because james' empty-store text
carries a filesystem path and other failures can carry credential-shaped data.
Only james' own ``error.code``/``error.message``/``error.fix`` from a parsed
envelope are surfaced.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

#: the only envelope version this client understands
SUPPORTED_SCHEMA = 1

#: default subprocess budget for one verb, in seconds
DEFAULT_TIMEOUT = 20.0

#: the executable this seam is allowed to start
EXECUTABLE = "james"

#: every verb the viewer may run; all read-only, all support ``--json``
ALLOWED_VERBS = frozenset({
    "list", "show", "status", "check", "sync", "doctor", "version",
})

#: verbs that write the store, bill a provider, or open a session
DENIED_VERBS = frozenset({
    "init", "new", "set", "observe", "import-ops", "export", "adopt",
    "start", "stop", "destroy", "ssh", "tunnel",
})

#: flags that turn a proposal into a write or skip the two-step gate
DENIED_FLAGS = frozenset({"--apply", "--yes", "--plan"})

#: card ids as the james machine schema defines them
_CARD_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: plain provider tokens for sync filters (adapter, region, account)
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


# ------------------------------------------------------------------- errors
class JamesError(Exception):
    """Any failure talking to james, carrying james' own code/message/fix."""

    code = "james_error"

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        fix: str = "",
        verb: str = "",
        exit_code: Optional[int] = None,
        payload: Optional[dict] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.fix = fix
        self.verb = verb
        self.exit_code = exit_code
        self.payload = payload or {}

    def __str__(self) -> str:
        return self.message + (f"  fix: {self.fix}" if self.fix else "")


class JamesMissing(JamesError):
    """The ``james`` executable is not on PATH."""

    code = "james_missing"

    def __init__(self, executable: str = EXECUTABLE) -> None:
        super().__init__(
            f"{executable} is not installed on this machine (or is not on PATH)."
            " The Ops page reads every fact from james v1.2.0;"
            " install james and reopen the page.",
            fix=f"install {executable} v1.2.0",
        )
        self.executable = executable


class ArgvRejected(JamesError):
    """A verb, flag, or argument outside the read-only allowlist was refused."""

    code = "argv_rejected"

    def __init__(self, message: str, *, argument: str = "") -> None:
        super().__init__(message, code=self.code)
        self.argument = argument


class StoreUnavailable(JamesError):
    """james exited 2 without JSON: its store is not readable."""

    code = "store_unavailable"

    def __init__(self, *, verb: str = "", exit_code: Optional[int] = 2) -> None:
        super().__init__(
            "james reports that its store is not readable, so no card data is"
            " available. Initialise the store in a terminal, then reopen the page.",
            code=self.code,
            fix="james init --yes",
            verb=verb,
            exit_code=exit_code,
        )


class BadJson(JamesError):
    """james answered with something that is not a JSON object."""

    code = "bad_json"


class BadSchema(JamesError):
    """The envelope's ``schema`` is missing, non-numeric, or not supported."""

    code = "bad_schema"


class SchemaTooNew(JamesError):
    """james answered with a schema this client refuses to guess at."""

    code = "schema_too_new"

    def __init__(self, found: Any, *, supported: int = SUPPORTED_SCHEMA,
                 verb: str = "") -> None:
        super().__init__(
            f"james answered with schema {found!r}; this plugin understands schema"
            f" {supported}. Update the plugin before reading this store.",
            code=self.code, verb=verb,
        )
        self.found = found
        self.supported = supported


class JamesTimeout(JamesError):
    """One verb exceeded the subprocess budget; there is no partial row."""

    code = "timeout"

    def __init__(self, verb: str, timeout: float) -> None:
        super().__init__(
            f"james {verb} timed out after {timeout:g}s", code=self.code, verb=verb,
        )


class RefNotFound(JamesError):
    """A card id does not resolve; the page treats this as a 404."""

    code = "unresolved_ref"


# ------------------------------------------------------------------- argv
def _check_verb(verb: Any) -> str:
    if not isinstance(verb, str):
        raise ArgvRejected(f"refusing to run a non-string verb {verb!r}", argument=str(verb))
    if verb in DENIED_VERBS:
        raise ArgvRejected(
            f"refusing to run {verb!r}: it writes the store, bills a provider,"
            " or opens a session. The Ops page is a read-only viewer.",
            argument=verb,
        )
    if verb not in ALLOWED_VERBS:
        raise ArgvRejected(
            f"refusing to run {verb!r}: not one of the read-only verbs"
            f" ({', '.join(sorted(ALLOWED_VERBS))}).",
            argument=verb,
        )
    return verb


def _check_args(args: tuple[Any, ...]) -> list[str]:
    checked: list[str] = []
    for arg in args:
        if not isinstance(arg, str):
            raise ArgvRejected(f"refusing to pass non-string argument {arg!r}", argument=str(arg))
        if not arg or "\x00" in arg:
            raise ArgvRejected(f"refusing to pass empty or NUL-bearing argument {arg!r}",
                               argument=arg)
        if arg == "--json":
            raise ArgvRejected(
                "refusing a caller-supplied --json: this seam appends it exactly once.",
                argument=arg,
            )
        flag = arg.split("=", 1)[0]
        if flag in DENIED_FLAGS:
            raise ArgvRejected(
                f"refusing {flag!r}: it turns a read-only proposal into a write"
                " or skips james' two-step gate.",
                argument=arg,
            )
        checked.append(arg)
    return checked


def _card_id(card_id: Any) -> str:
    if not isinstance(card_id, str) or not _CARD_ID_RE.match(card_id):
        raise ArgvRejected(
            f"refusing to pass {card_id!r} to james show: it is not a card id"
            " (lowercase letters, digits and single hyphens).",
            argument=str(card_id),
        )
    return card_id


def _token(name: str, value: Any) -> str:
    if not isinstance(value, str) or not _TOKEN_RE.match(value):
        raise ArgvRejected(f"refusing {name} {value!r}: not a plain provider token",
                           argument=str(value))
    return value


# ------------------------------------------------------------------- seam
def run(verb: str, *args: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Run one allowlisted ``james <verb> [args...] --json`` and validate it.

    The executable is resolved with :func:`shutil.which` on every call; no
    absolute path is assumed and nothing is cached. ``shell`` is never used.
    ``cwd`` is the user's home so behaviour does not depend on where Hermes was
    launched, and james itself resolves its store from the home directory.
    """
    verb = _check_verb(verb)
    checked = _check_args(args)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError(f"timeout must be a positive number of seconds, got {timeout!r}")

    executable = shutil.which(EXECUTABLE)
    if executable is None:
        raise JamesMissing(EXECUTABLE)

    command = [executable, verb, *checked, "--json"]
    try:
        proc = subprocess.run(
            command,
            cwd=str(Path.home()),
            shell=False,
            capture_output=True,
            text=True,
            timeout=float(timeout),
            check=False,
        )
    except FileNotFoundError as exc:
        raise JamesMissing(EXECUTABLE) from exc
    except subprocess.TimeoutExpired as exc:
        raise JamesTimeout(verb, float(timeout)) from exc

    stdout = proc.stdout or ""
    payload = _object_or_none(stdout)
    if proc.returncode != 0:
        if payload is None:
            if proc.returncode == 2:
                raise StoreUnavailable(verb=verb, exit_code=2)
            raise JamesError(
                f"james {verb} exited {proc.returncode} without a JSON envelope",
                verb=verb, exit_code=proc.returncode,
            )
        raise _failure(payload, verb=verb, exit_code=proc.returncode)

    if payload is None:
        if not stdout.strip():
            raise BadJson(f"james {verb} answered with empty stdout, expected a JSON object",
                          verb=verb)
        raise BadJson(f"james {verb} did not answer with a JSON object", verb=verb)
    return _validate(payload, verb=verb)


# --------------------------------------------------------------- envelopes
def _object_or_none(stdout: str) -> Optional[dict[str, Any]]:
    """The parsed JSON object, or None for blank / non-object / invalid JSON.

    stdout is never quoted into an error: it can carry a value the page must
    not show.
    """
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        candidate = json.loads(text)
    except (TypeError, ValueError):
        return None
    return candidate if isinstance(candidate, dict) else None


def _failure(payload: dict[str, Any], *, verb: str, exit_code: Optional[int],
             ) -> JamesError:
    code, message, fix = _error_fields(payload)
    error = RefNotFound if code == "unresolved_ref" else JamesError
    fallback = (f"james {verb} exited {exit_code}" if exit_code
                else f"james {verb} failed")
    return error(
        message or fallback,
        code=code, fix=fix, verb=verb, exit_code=exit_code, payload=payload,
    )


def _error_fields(payload: dict[str, Any]) -> tuple[str, str, str]:
    error = payload.get("error")
    if isinstance(error, dict):
        return (
            str(error.get("code") or "james_error"),
            str(error.get("message") or ""),
            str(error.get("fix") or ""),
        )
    if isinstance(error, str):
        return "james_error", error, ""
    return "james_error", "", ""


def _validate(payload: dict[str, Any], *, verb: str) -> dict[str, Any]:
    schema = payload.get("schema")
    if isinstance(schema, bool) or not isinstance(schema, int):
        raise BadSchema(
            f"james {verb} answered without an integer schema ({schema!r})",
            verb=verb, payload=payload,
        )
    if schema > SUPPORTED_SCHEMA:
        raise SchemaTooNew(schema, verb=verb)
    if schema != SUPPORTED_SCHEMA:
        raise BadSchema(
            f"james {verb} answered with unsupported schema {schema!r}",
            verb=verb, payload=payload,
        )
    if payload.get("ok") is False:
        raise _failure(payload, verb=verb, exit_code=0)
    return payload


# ------------------------------------------------------------------ verbs
def list_cards(*, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """``james list --json``: ``cards[]`` and ``findings``."""
    return run("list", timeout=timeout)


def show(card_id: str, *, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """``james show <id> --json``: one card's declared and observed facts."""
    return run("show", _card_id(card_id), timeout=timeout)


def status(*, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """``james status --json``: totals, counts, costs, stale, next."""
    return run("status", timeout=timeout)


def check(*, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """``james check --json``: consistency findings."""
    return run("check", timeout=timeout)


def doctor(*, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """``james doctor --json``: store health, unmanaged paths, duplicates."""
    return run("doctor", timeout=timeout)


def version(*, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """``james version --json``: the backend version string, verbatim."""
    return run("version", timeout=timeout)


def sync(
    *,
    adapter: str,
    region: Optional[str] = None,
    account: Optional[str] = None,
    max_age: Optional[int] = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """``james sync ... --json``: read-only proposals, never an apply.

    Every flag here is built by this function, so ``--apply``/``--yes``/
    ``--plan`` cannot reach argv from a caller.
    """
    args = ["--adapter", _token("adapter", adapter)]
    if region is not None:
        args += ["--region", _token("region", region)]
    if account is not None:
        args += ["--account", _token("account", account)]
    if max_age is not None:
        if isinstance(max_age, bool) or not isinstance(max_age, int) or max_age < 0:
            raise ArgvRejected(
                f"refusing max_age {max_age!r}: expected a non-negative integer",
                argument=str(max_age),
            )
        args += ["--max-age", str(max_age)]
    return run("sync", *args, timeout=timeout)
