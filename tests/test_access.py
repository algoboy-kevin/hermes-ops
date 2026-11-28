"""OPS-9: access.py — the four pure helpers the access verbs share.

Nothing here reads the store, builds an ssh argv or prints: `access` is a pure
module, and these tests pin each helper's table.
"""

from __future__ import annotations

from pathlib import Path

import access

ACCESS_SOURCE = Path(__file__).resolve().parent.parent / "access.py"

NOW = "2026-11-28T10:00:00Z"


# --- valid_spec: [BIND:]PORT:HOST:PORT -------------------------------------------

def test_valid_tunnel_specs():
    for text in ("8080:localhost:80", "8080:db:5432", "127.0.0.1:8080:db:5432",
                 "1:1:1:1", "65535:host.example:65535", "10.0.0.1:2222:db.internal:5432"):
        assert access.valid_spec(text) is True, text


def test_invalid_tunnel_specs():
    for text in ("70000:x:80", "0:x:80", "8080:x", "8080:x;rm:80", "8080:x:99999",
                 "", "8080::80", "8080:x:80:80:80", "-1:x:80", "8080:local host:80",
                 " 8080:x:80", "8080:x:80 ", "8080:x:80\n"):
        assert access.valid_spec(text) is False, repr(text)
    assert access.valid_spec(None) is False


def test_the_ports_are_bounded_in_code_not_only_in_the_pattern():
    """The regex accepts five digits; the integer check is what refuses 99999."""
    assert access.valid_spec("99999:x:80") is False
    assert access.valid_spec("8080:x:65536") is False
    assert access.valid_spec("8080:x:65535") is True


# --- join_command ----------------------------------------------------------------

def test_one_part_is_used_as_is():
    assert access.join_command(["nproc"]) == "nproc"
    assert access.join_command(["echo hi | wc -l"]) == "echo hi | wc -l"
    assert access.join_command(["echo 'a b'"]) == "echo 'a b'"


def test_many_parts_are_shlex_joined():
    assert access.join_command(["echo", "a b", "c"]) == "echo 'a b' c"
    assert access.join_command(["ls", "-la", "/data/out"]) == "ls -la /data/out"
    assert access.join_command(["python3", "-c", "print(1)"]) == "python3 -c 'print(1)'"


# --- stale -----------------------------------------------------------------------

def test_stale_is_strictly_more_than_the_limit():
    assert access.stale(None, NOW) is True                # never observed is stale
    assert access.stale("", NOW) is True
    assert access.stale("2026-11-28T09:55:00Z", NOW) is False   # exactly 300 s
    assert access.stale("2026-11-28T09:54:59Z", NOW) is True    # 301 s
    assert access.stale("2026-11-27T10:00:00Z", NOW) is True


def test_stale_honours_a_custom_limit():
    assert access.stale("2026-11-28T09:55:00Z", NOW, limit=60) is True
    assert access.stale("2026-11-28T09:59:30Z", NOW, limit=60) is False
    assert access.stale("2026-11-28T09:59:30Z", NOW) is False


# --- is_host_key_change ----------------------------------------------------------

def test_is_host_key_change_matches_ssh_itself():
    banner = (
        "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
        "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
        "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
        "IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!\n"
    )
    assert access.is_host_key_change(banner) is True
    assert access.is_host_key_change("REMOTE HOST IDENTIFICATION HAS CHANGED!") is True
    assert access.is_host_key_change("ssh: connect to host x port 22: refused") is False
    assert access.is_host_key_change("Host key verification failed.") is False
    assert access.is_host_key_change("") is False
    assert access.is_host_key_change(None) is False


# --- purity ----------------------------------------------------------------------

def test_access_module_is_pure():
    text = ACCESS_SOURCE.read_text(encoding="utf-8")
    for token in ("import store", "import sshrun", "import spawn", "subprocess",
                  "socket", "sqlite3", "print("):
        assert token not in text, token


def test_spec_with_non_ascii_digits_is_refused():
    assert access.valid_spec("8080:localhost:80") is True
    assert access.valid_spec("\u0668\u0660\u0668\u0660:localhost:80") is False
