"""probe.py: the fixed whitelist, the script it builds and the facts it parses.

Everything here is pure: no process, no socket, no store, no ssh. The captured
output is a plausible Ubuntu host, written by hand once and judged by the parser.
"""

from __future__ import annotations

import pytest

import probe

MARKER = "hops-check-probe"

DOCKER = ("docker ps --format '{{.Names}}|{{.Image}}|{{.Label"
          ' "org.opencontainers.image.revision"}}\'')

#: A card with both watch fields: the shape every probe test starts from.
WATCH_CARD = {
    "name": "gms-recorder",
    "address": "10.0.0.4",
    "ssh_port": 2222,
    "login_user": "ubuntu",
    "key_pointer": "/keys/gms.pem",
    "watch_process": "python3 -m collector",
    "watch_path": "/data/out",
}

#: One plausible Ubuntu host: 4 cpus, 7937 MB, a wrapped df name, "up 3 days, 4:05".
CAPTURED = """@@nproc
4
@@rc=0
@@free
              total        used        free      shared  buff/cache   available
Mem:           7937        1234        2345         123        4357        6300
Swap:             0           0           0
@@rc=0
@@df_root
Filesystem     1G-blocks  Used Available Use% Mounted on
/dev/mapper/ubuntu--vg-ubuntu--lv
                      98G   21G       73G  23% /
@@rc=0
@@uptime
 14:22:01 up 3 days,  4:05,  2 users,  load average: 0.08, 0.03, 0.01
@@rc=0
@@date
1764330000
@@rc=0
@@docker
gms-recorder|ghcr.io/kevin/gms:1.2.3|
rec-hub|registry.example.com:5000/team/rec:9.9.9|82ddc55a1b2c3d4e5f60718293a4b5c6d7e8f901
@@rc=0
@@systemd
  ssh.service loaded active running OpenBSD Secure Shell server
  gms.service loaded active running GMS recorder
  cron.service loaded active running Regular background job scheduler
  apache2.service loaded failed failed The Apache HTTP Server
@@rc=0
@@pgrep
412300 python3 -m collector --serve
412311 /bin/sh -c : hops-check-probe; echo '@@nproc'
@@rc=0
@@find
1764329880.5000000
@@rc=0
@@df_watch
Filesystem     1G-blocks  Used Available Use% Mounted on
/dev/nvme0n1p1        39G   12G       26G  32% /data/out
@@rc=0
@@version:gms
gms version 1.2.3 (commit 9f3a1c2)
@@rc=0
@@version:hub
hub 0.4.0
@@rc=0
"""


def script_commands(script):
    """The command between the structural echoes of every script line."""
    suffix = ' 2>&1; echo "@@rc=$?"'
    commands = []
    for line in script.splitlines()[1:]:
        if line.startswith("exit "):
            continue
        head, rest = line.split("; ", 1)
        assert head.startswith("echo '@@"), head
        assert rest.endswith(suffix), rest
        commands.append(rest[: -len(suffix)])
    return commands


# --- the whitelist (A21) --------------------------------------------------------

def test_fixed_commands_are_the_literal_whitelist():
    assert probe.FIXED_COMMANDS == (
        ("nproc", "nproc"),
        ("free", "free -m"),
        ("df_root", "df -BG /"),
        ("uptime", "uptime"),
        ("date", "date +%s"),
        ("docker", DOCKER),
        ("systemd", "systemctl list-units --no-legend"),
    )
    assert probe.MARKER == MARKER


def test_script_starts_with_the_marker_and_ends_with_exit_zero():
    script = probe.build_script(WATCH_CARD, ["gms", "hub"])
    lines = script.splitlines()
    assert lines[0] == ": " + MARKER
    assert lines[-1] == "exit 0"
    assert script.endswith("\n")


def test_script_holds_exactly_the_whitelisted_commands():
    script = probe.build_script(WATCH_CARD, ["gms", "hub"])
    assert script_commands(script) == [
        "nproc",
        "free -m",
        "df -BG /",
        "uptime",
        "date +%s",
        DOCKER,
        "systemctl list-units --no-legend",
        "pgrep -af -- 'python3 -m collector'",
        "timeout 25 find /data/out -type f -printf '%T@\\n' 2>/dev/null | sort -n | tail -n 1",
        "df -BG -- /data/out",
        "gms --version",
        "hub --version",
    ]


def test_script_never_names_a_config_file_or_a_second_command():
    script = probe.build_script(WATCH_CARD, ["gms", "hub"])
    for token in ("cat ", "printenv", "/etc/", ".env", "config", "sudo", "rm "):
        assert token not in script, token
    # `env` only ever rides inside a longer word, never as its own command
    assert " env" not in script and not script.startswith("env")
    for line in script.splitlines()[1:]:
        if line.startswith("exit "):
            continue
        rest = line.split("; ", 1)[1][: -len('; echo "@@rc=$?"')]
        assert ";" not in rest, line
    stripped = script.replace("2>&1", "").replace("2>/dev/null", "")
    assert ">" not in stripped
    assert "$HOME" in probe.build_script(dict(WATCH_CARD, watch_path="~/out"), [])


def test_script_skips_an_invalid_product_name():
    script = probe.build_script(WATCH_CARD, ["gms", "Bad Name", "gms; rm -rf /"])
    assert "Bad Name" not in script
    assert "rm -rf" not in script
    assert "gms --version" in script


def test_script_templated_commands_need_their_input():
    script = probe.build_script({"watch_process": None, "watch_path": None}, [])
    assert "pgrep" not in script and "find" not in script and "df_watch" not in script


def test_tilde_watch_path_is_home_plus_quoted_rest():
    script = probe.build_script({"watch_path": "~/out dir"}, [])
    assert '"$HOME"\'/out dir\'' in script
    assert "timeout 25 find \"$HOME\"'/out dir' -type f" in script


# --- the parsed facts ------------------------------------------------------------

def test_captured_output_parses_to_the_expected_fields():
    result = probe.parse(CAPTURED, WATCH_CARD, ["gms", "hub"])
    assert result.fields["cpu_count"] == 4
    assert result.fields["ram_mb"] == 7937
    assert result.fields["storage_gb"] == 98          # size, counted from the right
    assert result.fields["disk_used_gb"] == 21        # used, counted from the right
    assert result.fields["uptime_s"] == 3 * 86400 + 4 * 3600 + 5 * 60
    assert result.fields["process_alive"] == "true"   # the probe's own line was dropped
    assert result.fields["newest_file_age_s"] == 1764330000 - 1764329880
    assert result.fields["watch_free_gb"] == 26
    assert result.fields["liveness"] == "ok"
    assert result.fields["services"] == "container:gms-recorder,container:rec-hub,unit:gms.service"
    assert result.unknown == []
    assert result.mounts == {"gms": "1.2.3", "hub": "0.4.0"}


def test_liveness_verdict_block_is_what_the_cli_prints():
    result = probe.parse(CAPTURED, WATCH_CARD, [])
    assert result.liveness == {
        "liveness": "ok",
        "process_alive": "true",
        "newest_file_age_s": 120,
        "watch_free_gb": 26,
    }


def test_card_without_watch_fields_is_unknown_and_reset():
    result = probe.parse(CAPTURED, dict(WATCH_CARD, watch_process=None, watch_path=None), [])
    assert result.fields["process_alive"] == "unknown"
    assert result.fields["newest_file_age_s"] is None
    assert result.fields["watch_free_gb"] is None
    assert result.fields["liveness"] == "unknown"
    assert result.fields["cpu_count"] == 4             # the rest of the probe still lands


def test_watch_path_alone_keeps_file_figures_but_no_verdict():
    card = dict(WATCH_CARD, watch_process=None)
    result = probe.parse(CAPTURED, card, [])
    assert result.fields["newest_file_age_s"] == 120
    assert result.fields["watch_free_gb"] == 26
    assert result.fields["process_alive"] == "unknown"
    assert result.fields["liveness"] == "unknown"      # a directory's mtime is not life


# --- pgrep ------------------------------------------------------------------------

def test_pgrep_with_only_the_probe_line_is_a_dead_process():
    output = CAPTURED.replace("412300 python3 -m collector --serve\n", "")
    result = probe.parse(output, WATCH_CARD, [])
    assert result.fields["process_alive"] == "false"
    assert result.fields["liveness"] == "down"


def test_pgrep_rc_1_is_a_dead_process_not_unknown():
    output = CAPTURED.replace(
        "412300 python3 -m collector --serve\n"
        "412311 /bin/sh -c : hops-check-probe; echo '@@nproc'\n@@rc=0",
        "@@rc=1",
    )
    result = probe.parse(output, WATCH_CARD, [])
    assert result.fields["process_alive"] == "false"
    assert result.fields["liveness"] == "down"
    assert ("pgrep", "exited rc 1") not in result.unknown


def test_pgrep_any_other_rc_is_unknown():
    output = CAPTURED.replace(
        "412300 python3 -m collector --serve\n"
        "412311 /bin/sh -c : hops-check-probe; echo '@@nproc'\n@@rc=0",
        "@@rc=3",
    )
    result = probe.parse(output, WATCH_CARD, [])
    assert result.fields["process_alive"] == "unknown"
    assert result.fields["liveness"] == "unknown"
    assert ("pgrep", "exited rc 3") in result.unknown


def test_find_with_no_lines_is_none_and_not_unknown():
    output = CAPTURED.replace("1764329880.5000000\n", "")
    result = probe.parse(output, WATCH_CARD, [])
    assert result.fields["newest_file_age_s"] is None
    assert not any(key == "find" for key, _reason in result.unknown)


# --- a failed section ------------------------------------------------------------

def test_a_section_with_rc_is_unknown_while_the_others_still_land():
    output = CAPTURED.replace(
        "              total        used        free      shared  buff/cache   available\n"
        "Mem:           7937        1234        2345         123        4357        6300\n"
        "Swap:             0           0           0\n@@rc=0",
        "\nsh: free: not found\n@@rc=127",
    )
    result = probe.parse(output, WATCH_CARD, [])
    assert ("free", "exited rc 127") in result.unknown
    assert "ram_mb" not in result.fields
    assert result.fields["cpu_count"] == 4
    assert result.fields["liveness"] == "ok"


def test_missing_section_is_reported_not_guessed():
    result = probe.parse("", WATCH_CARD, [])
    keys = {key for key, _reason in result.unknown}
    assert {"nproc", "free", "df_root", "uptime", "date", "docker", "systemd"} <= keys
    assert "pgrep" in keys and "find" in keys and "df_watch" in keys
    assert result.fields["liveness"] == "unknown"
    assert result.fields["process_alive"] == "unknown"


# --- tags (ruling 5) --------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("82ddc55a1b2c3d4e5f60718293a4b5c6d7e8f901", "82ddc55"),
    ("0123456789abcdef" * 4, "0123456"),
    ("1.2.3", "1.2.3"),
    ("latest", "latest"),
    (None, None),
    ("", None),
])
def test_normalise_tag_shortens_a_full_sha(raw, expected):
    assert probe.normalise_tag(raw) == expected


def test_docker_revision_label_beats_the_image_tag():
    output = """@@docker
gms-recorder|ghcr.io/kevin/gms:1.2.3|9f3a1c2
@@rc=0
"""
    result = probe.parse(output, {}, ["gms"])
    assert result.mounts == {"gms": "9f3a1c2"}


def test_docker_image_tag_is_used_when_there_is_no_revision():
    output = """@@docker
gms-recorder|ghcr.io/kevin/gms:1.2.3|
@@rc=0
"""
    result = probe.parse(output, {}, ["gms"])
    assert result.mounts == {"gms": "1.2.3"}


def test_latest_image_tag_is_ignored_and_version_flag_wins():
    output = """@@docker
gms-recorder|ghcr.io/kevin/gms:latest|
@@rc=0
@@version:gms
gms version 4.5.6 (commit 0123abc)
@@rc=0
"""
    result = probe.parse(output, {}, ["gms"])
    assert result.mounts == {"gms": "0123abc"}


def test_docker_beats_the_version_flag():
    output = """@@docker
gms-record|registry:5000/team/gms:2.0.0|82ddc55a1b2c3d4e5f60718293a4b5c6d7e8f901
@@rc=0
@@version:gms
gms version 9.9.9
@@rc=0
"""
    result = probe.parse(output, {}, ["gms"])
    assert result.mounts == {"gms": "82ddc55"}


def test_a_product_with_no_tag_gets_no_mount_and_one_unknown():
    output = """@@version:gms
gms: command not found
@@rc=127
"""
    result = probe.parse(output, {}, ["gms"])
    assert result.mounts == {}
    assert ("version:gms", "exited rc 127") in result.unknown
    assert ("version:gms", "no build tag") in result.unknown


def test_an_invalid_product_is_skipped_with_an_unknown_line():
    result = probe.parse("", {}, ["gms", "Bad Name"])
    assert result.mounts == {}
    assert ("version:Bad Name", "product name not allowed in a command") in result.unknown
    assert not any(key == "version:gms" for key, _reason in result.unknown
                   if _reason == "product name not allowed in a command")


# --- the uptime table --------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    (" 14:22:01 up 3 days,  4:05,  2 users,  load average: 0.08, 0.03, 0.01",
     3 * 86400 + 4 * 3600 + 5 * 60),
    (" 14:22:01 up 3 days, 4 min,  1 user", 3 * 86400 + 4 * 60),
    (" 14:22:01 up  4:05,  1 user", 4 * 3600 + 5 * 60),
    (" 14:22:01 up 42 min,  1 user", 42 * 60),
    (" 14:22:01 up 3 days,  0 users", 3 * 86400),
    (" 14:22:01 up 1 day,  2:03", 86400 + 2 * 3600 + 3 * 60),
    (" 14:22:01 up 2 days", 2 * 86400),
])
def test_uptime_parser_forms(text, expected):
    assert probe.parse_uptime(text) == expected


@pytest.mark.parametrize("text", ["", "not uptime at all", "up", "load average: 1", None])
def test_uptime_parser_garbage(text):
    assert probe.parse_uptime(text) is None


# --- the target --------------------------------------------------------------------

def test_target_for_names_the_card_host():
    target = probe.target_for(WATCH_CARD)
    assert (target.host, target.port, target.user, target.key_pointer) == (
        "10.0.0.4", 2222, "ubuntu", "/keys/gms.pem",
    )
    default = probe.target_for({"address": "1.2.3.4"})
    assert (default.host, default.port, default.user, default.key_pointer) == (
        "1.2.3.4", 22, None, None,
    )


def test_probe_module_reads_no_clock_and_imports_no_store():
    source = (probe.__file__,)
    text = open(source[0], encoding="utf-8").read()
    for token in ("import store", "import spawn", "subprocess", "sqlite3", "datetime.now"):
        assert token not in text, token


# --- parent gap tests (OPS-8 review): survivors of the parent's mutations -----------

def test_a_failed_unit_of_a_mounted_product_is_not_a_service():
    control = probe.parse(CAPTURED, WATCH_CARD, ["gms", "hub"])
    assert "unit:gms.service" in control.fields["services"]
    failed = CAPTURED.replace("gms.service loaded active running GMS recorder",
                              "gms.service loaded failed failed GMS recorder")
    result = probe.parse(failed, WATCH_CARD, ["gms", "hub"])
    assert "unit:gms.service" not in result.fields["services"]
    assert "container:gms-recorder" in result.fields["services"]


@pytest.mark.parametrize("name", [
    "a;b", "a b", "a$(x)", "a`x`", "a/b", "A", "a|b", "a&b", "-x", "a\nb", "",
])
def test_product_names_with_shell_characters_never_reach_the_script(name):
    assert probe.valid_product(name) is False
    script = probe.build_script(WATCH_CARD, ["good", name])
    assert "good --version" in script
    assert name.strip() == "" or ("%s --version" % name) not in script


def test_a_file_newer_than_the_server_clock_has_age_zero():
    skewed = CAPTURED.replace("1764329880.5000000", "1764330099.5000000")
    result = probe.parse(skewed, WATCH_CARD, ["gms", "hub"])
    assert result.fields["newest_file_age_s"] == 0


# --- OPS-9: the route wins over the address ---------------------------------------

def test_target_for_prefers_a_route_over_an_address():
    card = dict(WATCH_CARD, route="gms-recorder.tailnet", address="10.0.0.4")
    target = probe.target_for(card)
    assert (target.host, target.port, target.user, target.key_pointer) == (
        "gms-recorder.tailnet", 2222, "ubuntu", "/keys/gms.pem",
    )
    assert probe.target_for(dict(WATCH_CARD, address="10.0.0.4")).host == "10.0.0.4"
    assert probe.target_for({"route": "box.tailnet"}).host == "box.tailnet"
    assert probe.target_for({"route": "", "address": "1.2.3.4"}).host == "1.2.3.4"
