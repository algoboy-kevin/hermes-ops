"""The `check` probe: one ssh session, a fixed read-only whitelist, parsed facts.

Pure by construction: this module starts no process, opens no store and reads no
clock of its own. `build_script` turns a card into the exact remote script,
`parse` turns that script's output into the observed fields, the mount tags and
the UNKNOWN lines, and `target_for` names the host. Nothing else is ever run: the
script is the whole whitelist of S3 section 4 (A21), and a section that failed is
reported UNKNOWN instead of guessed.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

try:
    from . import sshrun
except ImportError:
    import sshrun  # type: ignore[no-redef]


#: The probe's own shell matches `pgrep -f`; every line carrying this is dropped.
MARKER = "hops-check-probe"

#: The fixed commands, in the order they run; keys are the section names.
FIXED_COMMANDS = (
    ("nproc", "nproc"),
    ("free", "free -m"),
    ("df_root", "df -BG /"),
    ("uptime", "uptime"),
    ("date", "date +%s"),
    ("docker", 'docker ps --format \'{{.Names}}|{{.Image}}|{{.Label'
               ' "org.opencontainers.image.revision"}}\''),
    ("systemd", "systemctl list-units --no-legend"),
)

#: Ruling 7: the only product names that may be spliced into a command.
_PRODUCT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,38}$")

#: Ruling 5: a full sha is stored short, so equal-compare cannot show a false MISMATCH.
_FULL_SHA_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
#: Ruling 5(b): a commit-like token, else a version number, in `P --version`.
_COMMIT_RE = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b")
_VERSION_RE = re.compile(r"v?\d+\.\d+(?:\.\d+)?(?:[-+][\w.]+)?")

_UPTIME_PATTERNS = (
    # up 3 days,  4:05
    (re.compile(r"up\s+(\d+)\s+days?,\s+(\d{1,2}):(\d{2})"), "dhm"),
    # up 3 days, 4 min
    (re.compile(r"up\s+(\d+)\s+days?,\s+(\d+)\s+min"), "dm"),
    # up  4:05
    (re.compile(r"up\s+(\d{1,2}):(\d{2})"), "hm"),
    # up 4 min
    (re.compile(r"up\s+(\d+)\s+min"), "m"),
    # up 3 days
    (re.compile(r"up\s+(\d+)\s+days?"), "d"),
)


@dataclass(frozen=True)
class ProbeResult:
    """What one probe proved: card fields, mount tags, UNKNOWN lines, the verdict."""

    fields: Dict[str, object] = field(default_factory=dict)
    mounts: Dict[str, str] = field(default_factory=dict)
    unknown: List[Tuple[str, str]] = field(default_factory=list)
    liveness: Dict[str, object] = field(default_factory=dict)


# --- the script -------------------------------------------------------------------

def valid_product(name) -> bool:
    """Ruling 7: a product name may enter a command only in this shape."""
    return isinstance(name, str) and _PRODUCT_RE.match(name) is not None


def _quote_path(path: str) -> str:
    """A watch path as ONE shell word; a leading `~` becomes `"$HOME"` (ruling 7)."""
    if path.startswith("~"):
        return '"$HOME"' + shlex.quote(path[1:])
    return shlex.quote(path)


def _commands(card, products) -> List[Tuple[str, str]]:
    """The whitelist for this card: the fixed commands, then the templated ones."""
    card = card or {}
    commands = list(FIXED_COMMANDS)

    process = card.get("watch_process")
    if process:
        commands.append(("pgrep", "pgrep -af -- %s" % shlex.quote(str(process))))

    path = card.get("watch_path")
    if path:
        quoted = _quote_path(str(path))
        commands.append((
            "find",
            "timeout 25 find %s -type f -printf '%%T@\\n' 2>/dev/null | sort -n | tail -n 1"
            % quoted,
        ))
        commands.append(("df_watch", "df -BG -- %s" % quoted))

    for product in sorted(products or []):
        if valid_product(product):
            commands.append(("version:%s" % product, "%s --version" % product))
        # An invalid name is never spliced into a command; `parse` reports it UNKNOWN.
    return commands


def build_script(card, products) -> str:
    """The whole remote script: the marker line, one triple per command, `exit 0`."""
    lines = [": " + MARKER]
    for key, command in _commands(card, products):
        lines.append("echo '@@%s'; %s 2>&1; echo \"@@rc=$?\"" % (key, command))
    lines.append("exit 0")
    return "\n".join(lines) + "\n"


def target_for(card) -> sshrun.SshTarget:
    """The ssh target a card names: the route wins over the address (OPS-9)."""
    card = card or {}
    return sshrun.SshTarget(
        host=card.get("route") or card.get("address"),
        port=card.get("ssh_port") or 22,
        user=card.get("login_user"),
        key_pointer=card.get("key_pointer"),
    )


# --- parsing ----------------------------------------------------------------------

def _sections(output) -> Dict[str, Tuple[Optional[int], List[str]]]:
    """Split the script's output into key -> (rc, body lines)."""
    sections: Dict[str, Tuple[Optional[int], List[str]]] = {}
    key: Optional[str] = None
    body: List[str] = []
    for line in str(output or "").splitlines():
        if line.startswith("@@"):
            token = line[2:].strip()
            if token.startswith("rc="):
                if key is not None:
                    sections[key] = (_as_int(token[3:]), body)
                key, body = None, []
            else:
                if key is not None:                      # a section with no @@rc
                    sections[key] = (None, body)
                key, body = token, []
        elif key is not None:
            body.append(line)
    if key is not None:
        sections[key] = (None, body)
    return sections


def _as_int(text):
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return None


def _grams(token) -> Optional[int]:
    """`39G` (or a bare number) as whole gigabytes, None when it is not a number."""
    text = str(token).strip()
    if text.endswith("G"):
        text = text[:-1]
    value = _as_int(text)
    return value if value is not None and value >= 0 else None


def parse_uptime(text) -> Optional[int]:
    """uptime_s from the five forms of `uptime`, or None for anything else."""
    if not isinstance(text, str):
        return None
    for pattern, shape in _UPTIME_PATTERNS:
        match = pattern.search(text)
        if match is None:
            continue
        numbers = [int(group) for group in match.groups()]
        if shape == "dhm":
            days, hours, minutes = numbers
            return days * 86400 + hours * 3600 + minutes * 60
        if shape == "dm":
            days, minutes = numbers
            return days * 86400 + minutes * 60
        if shape == "hm":
            hours, minutes = numbers
            return hours * 3600 + minutes * 60
        if shape == "m":
            return numbers[0] * 60
        return numbers[0] * 86400
    return None


def normalise_tag(tag) -> Optional[str]:
    """Ruling 5: a 40- or 64-character hex tag is stored as its first 7."""
    if tag is None:
        return None
    text = str(tag).strip()
    if not text:
        return None
    if _FULL_SHA_RE.match(text):
        return text[:7]
    return text


def _image_parts(image) -> Tuple[str, Optional[str]]:
    """`(repository, tag)` of a docker image reference; registry path stripped."""
    text = str(image or "").strip()
    if not text:
        return "", None
    text = text.split("@", 1)[0]                     # drop any digest
    tag = None
    name = text
    if ":" in text.rsplit("/", 1)[-1]:
        name, tag = text.rsplit(":", 1)
    repository = name.rsplit("/", 1)[-1]
    return repository, tag


def _row_tokens(line) -> List[str]:
    return str(line).split()


def _docker_rows(lines) -> List[Tuple[str, str, str]]:
    """`(name, image, revision)` per `docker ps` line; a bad line is skipped."""
    rows = []
    for line in lines or []:
        parts = str(line).split("|")
        if len(parts) < 2:
            continue
        name = parts[0].strip()
        image = parts[1].strip()
        revision = parts[2].strip() if len(parts) > 2 else ""
        if name:
            rows.append((name, image, revision))
    return rows


def _docker_tag(product, rows) -> Optional[str]:
    """Ruling 5(a): the container's revision label, else its image tag (not `latest`)."""
    by_name = [row for row in rows if row[0] == product]
    by_image = [row for row in rows if _image_parts(row[1])[0] == product]
    for name, image, revision in by_name or by_image:
        label = normalise_tag(revision)
        if label is not None and revision not in ("<no value>", "N/A"):
            return label
        tag = normalise_tag(_image_parts(image)[1])
        if tag is not None and tag != "latest":
            return tag
    return None


def _version_tag(first_line) -> Optional[str]:
    """Ruling 5(b): the commit-like token, else the version number, of `P --version`."""
    text = str(first_line or "")
    commit = _COMMIT_RE.search(text)
    if commit is not None:
        return normalise_tag(commit.group(0))
    version = _VERSION_RE.search(text)
    if version is not None:
        return normalise_tag(version.group(0))
    return None


def parse(output, card, products) -> ProbeResult:
    """Turn the script's output into fields, mounts, UNKNOWN lines and the verdict."""
    card = card or {}
    product_list = sorted({str(name) for name in (products or []) if name})
    sections = _sections(output)
    unknown: List[Tuple[str, str]] = []
    collected: Dict[str, object] = {}
    mounts: Dict[str, str] = {}

    def ok_section(key):
        """The body lines of a section with rc 0, else None (and UNKNOWN when it failed)."""
        entry = sections.get(key)
        if entry is None:
            unknown.append((key, "no output"))
            return None
        rc, lines = entry
        if rc != 0:
            unknown.append((key, "exited rc %s" % ("?" if rc is None else rc)))
            return None
        return lines

    # nproc -> cpu_count
    lines = ok_section("nproc")
    if lines is not None:
        cpu = _as_int(lines[0]) if lines else None
        if cpu is None:
            unknown.append(("nproc", "not a whole number"))
        else:
            collected["cpu_count"] = cpu

    # free -m, the Mem: row, second token -> ram_mb
    lines = ok_section("free")
    if lines is not None:
        mem = next((_row_tokens(line) for line in lines
                    if _row_tokens(line)[:1] == ["Mem:"]), None)
        ram = _as_int(mem[1]) if mem and len(mem) > 1 else None
        if ram is None:
            unknown.append(("free", "no Mem: row"))
        else:
            collected["ram_mb"] = ram

    # df -BG / -> size and used, counted from the right so a wrapped name works
    lines = ok_section("df_root")
    if lines is not None:
        rows = [_row_tokens(line) for line in lines if len(_row_tokens(line)) >= 5]
        last = rows[-1] if rows else None
        if last is None:
            unknown.append(("df_root", "no data row"))
        else:
            size, used = _grams(last[-5]), _grams(last[-4])
            if size is None or used is None:
                unknown.append(("df_root", "no G columns"))
            else:
                collected["storage_gb"] = size
                collected["disk_used_gb"] = used

    # uptime -> uptime_s
    lines = ok_section("uptime")
    if lines is not None:
        seconds = parse_uptime(lines[0]) if lines else None
        if seconds is None:
            unknown.append(("uptime", "unrecognised uptime text"))
        else:
            collected["uptime_s"] = seconds

    # date +%s -> the server clock the file ages are measured against
    lines = ok_section("date")
    server_now = _as_int(lines[0]) if lines else None
    if lines is not None and server_now is None:
        unknown.append(("date", "not a whole number"))

    # docker ps -> containers: the mount tags of (a) and the services list
    docker_lines = ok_section("docker")
    docker_rows = _docker_rows(docker_lines) if docker_lines is not None else []

    # systemd -> the active PRODUCT.service units
    unit_lines = ok_section("systemd")
    active_units = []
    for line in unit_lines or []:
        tokens = _row_tokens(line)
        if len(tokens) >= 3 and tokens[2] == "active":
            active_units.append(tokens[0].strip("\u25cf ").strip())

    wanted = {"%s.service" % product for product in product_list}
    services = sorted(
        ["container:%s" % row[0] for row in docker_rows]
        + ["unit:%s" % unit for unit in active_units if unit in wanted]
    )
    collected["services"] = ",".join(services) if services else None

    # the process table: the only evidence of life (ruling 2)
    process_alive = "unknown"
    if card.get("watch_process"):
        entry = sections.get("pgrep")
        if entry is None:
            unknown.append(("pgrep", "no output"))
        else:
            rc, lines = entry
            if rc == 1:
                process_alive = "false"
            elif rc == 0:
                mine = [line for line in lines if MARKER not in line]
                process_alive = "true" if mine else "false"
            else:
                unknown.append(("pgrep", "exited rc %s" % ("?" if rc is None else rc)))

    # find -> the newest file's age, from the server clock only
    if card.get("watch_path"):
        entry = sections.get("find")
        newest_age: Optional[int] = None
        if entry is None:
            unknown.append(("find", "no output"))
        else:
            rc, lines = entry
            if rc != 0:
                unknown.append(("find", "exited rc %s" % rc))
            else:
                text = next((line.strip() for line in reversed(lines) if line.strip()), "")
                mtime = _as_float(text)
                if text and mtime is None:
                    unknown.append(("find", "not an mtime"))
                elif text:
                    if server_now is None:
                        unknown.append(("find", "no server clock"))
                    else:
                        newest_age = max(0, server_now - int(mtime))
        collected["newest_file_age_s"] = newest_age

        # df of the watched path -> the free space
        entry = sections.get("df_watch")
        free: Optional[int] = None
        if entry is None:
            unknown.append(("df_watch", "no output"))
        else:
            rc, lines = entry
            if rc != 0:
                unknown.append(("df_watch", "exited rc %s" % rc))
            else:
                rows = [_row_tokens(line) for line in lines if len(_row_tokens(line)) >= 5]
                if rows:
                    free = _grams(rows[-1][-3])
                if free is None:
                    unknown.append(("df_watch", "no Avail column"))
        collected["watch_free_gb"] = free

    collected["process_alive"] = process_alive if card.get("watch_process") else "unknown"
    if card.get("watch_process"):
        verdict = "ok" if process_alive == "true" else (
            "down" if process_alive == "false" else "unknown"
        )
    else:
        # Ruling 2: a directory's mtime alone is not evidence of life.
        collected["newest_file_age_s"] = (
            collected.get("newest_file_age_s") if card.get("watch_path") else None
        )
        collected["watch_free_gb"] = (
            collected.get("watch_free_gb") if card.get("watch_path") else None
        )
        verdict = "unknown"
    collected["liveness"] = verdict

    # Ruling 5(c): a product with no tag at all gets no mount row, only an UNKNOWN.
    for product in product_list:
        if not valid_product(product):
            unknown.append(("version:%s" % product, "product name not allowed in a command"))
            continue
        tag = _docker_tag(product, docker_rows)
        if tag is None:
            entry = sections.get("version:%s" % product)
            if entry is not None and entry[0] == 0 and entry[1]:
                tag = _version_tag(entry[1][0])
            elif entry is not None and entry[0] != 0:
                unknown.append(("version:%s" % product,
                                "exited rc %s" % ("?" if entry[0] is None else entry[0])))
        if tag is None:
            unknown.append(("version:%s" % product, "no build tag"))
        else:
            mounts[product] = tag

    ordered: Dict[str, object] = {}
    for name in ("cpu_count", "ram_mb", "storage_gb", "disk_used_gb", "uptime_s",
                 "process_alive", "newest_file_age_s", "watch_free_gb", "liveness",
                 "services"):
        if name in collected:
            ordered[name] = collected[name]

    liveness = {
        "liveness": verdict,
        "process_alive": ordered.get("process_alive"),
        "newest_file_age_s": ordered.get("newest_file_age_s"),
        "watch_free_gb": ordered.get("watch_free_gb"),
    }
    return ProbeResult(fields=ordered, mounts=mounts, unknown=unknown, liveness=liveness)


def _as_float(text):
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return None
