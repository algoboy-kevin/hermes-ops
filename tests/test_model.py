"""Pure model rules for the `ops` plugin (no sqlite3, no file reads, no Hermes imports).

Each test pins one rule from S1 section 3/5 and the OPS-4 card:
names, field ownership per verb, coercion, the state machine, mount comparison and
the key-pointer check (which must never open a file).
"""

from __future__ import annotations

import os

import pytest

import model


# --- names -------------------------------------------------------------------

def test_validate_name():
    for good in ("gms-recorder", "abc", "a1-b2"):
        assert model.validate_name(good) == good
    for bad in ("ab", "Gms", "a_b", "-ab", "ab-", "a b", "a" * 41):
        with pytest.raises(model.Refused) as excinfo:
            model.validate_name(bad)
        assert excinfo.value.rule == "name", bad


# --- field ownership ---------------------------------------------------------

def test_owner_of_partitions_fields():
    assert set(model.DECLARED).isdisjoint(set(model.OBSERVED))
    assert model.owner_of("state") == "observed"
    assert model.owner_of("purpose") == "declared"
    assert model.owner_of("bogus") is None
    for name in model.DECLARED:
        assert model.owner_of(name) == "declared"
    for name in model.OBSERVED:
        assert model.owner_of(name) == "observed"


def test_check_owner_names_the_owning_verb():
    with pytest.raises(model.Refused) as excinfo:
        model.check_owner("state", "set")
    assert excinfo.value.rule == "wrong_verb"
    assert excinfo.value.verb == "observe"
    assert "observe" in str(excinfo.value)

    for field in ("purpose", "key_pointer", "running_rate"):
        with pytest.raises(model.Refused) as excinfo:
            model.check_owner(field, "observe")
        assert excinfo.value.verb == "set", field
        assert "set" in str(excinfo.value)

    with pytest.raises(model.Refused) as excinfo:
        model.check_owner("state", "add")
    assert excinfo.value.verb == "observe"

    for field in model.DECLARED:
        model.check_owner(field, "set")
        model.check_owner(field, "add")
    for field in model.OBSERVED:
        model.check_owner(field, "observe")

    with pytest.raises(model.Refused) as excinfo:
        model.check_owner("bogus", "set")
    assert excinfo.value.rule == "unknown_field"
    assert "region" in str(excinfo.value)


# --- coercion ----------------------------------------------------------------

def test_coerce_enums_and_ranges():
    assert model.coerce("type", "ec2") == "ec2"
    with pytest.raises(model.Refused) as excinfo:
        model.coerce("type", "vm")
    assert excinfo.value.rule == "enum"

    assert model.coerce("ssh_port", "22") == 22
    for bad in ("0", "70000"):
        with pytest.raises(model.Refused) as excinfo:
            model.coerce("ssh_port", bad)
        assert excinfo.value.rule == "range", bad
    with pytest.raises(model.Refused) as excinfo:
        model.coerce("ssh_port", "x")
    assert excinfo.value.rule == "format"

    assert model.coerce("running_rate", "1.20") == 1.2
    with pytest.raises(model.Refused) as excinfo:
        model.coerce("running_rate", "-1")
    assert excinfo.value.rule == "range"

    assert model.coerce("launched_at", "2026-11-27T10:00:00Z") == "2026-11-27T10:00:00Z"
    with pytest.raises(model.Refused) as excinfo:
        model.coerce("launched_at", "2026-11-27 10:00")
    assert excinfo.value.rule == "format"

    assert model.coerce("purpose", "") is None
    with pytest.raises(model.Refused) as excinfo:
        model.coerce("type", "")
    assert excinfo.value.rule == "missing"

    assert model.coerce("state", "running") == "running"
    with pytest.raises(model.Refused) as excinfo:
        model.coerce("state", "terminated")
    assert excinfo.value.rule == "enum"


# --- state machine -----------------------------------------------------------

def test_check_transition_grid():
    for old in model.STATES:
        for new in model.STATES:
            legal = old == new or new in model.LEGAL_MOVES[old]
            if legal:
                model.check_transition(old, new)
                continue
            with pytest.raises(model.Refused) as excinfo:
                model.check_transition(old, new)
            assert excinfo.value.rule == "transition"
            message = str(excinfo.value)
            if old == "destroyed":
                assert "terminal" in message
            else:
                assert any(move in message for move in model.LEGAL_MOVES[old])


# --- mounts ------------------------------------------------------------------

def test_mount_flags():
    rows = [
        {"product": "gms", "build_tag": "A", "source": "observed"},
        {"product": "gms", "build_tag": "B", "source": "declared"},
    ]
    flags = model.mount_flags(rows)
    assert flags == [
        {"product": "gms", "observed": "A", "declared": "B", "status": "mismatch"}
    ]

    flags = model.mount_flags([
        {"product": "gms", "build_tag": "A", "source": "observed"},
        {"product": "gms", "build_tag": "A", "source": "declared"},
    ])
    assert flags[0]["status"] == "ok"
    assert flags[0]["observed"] == "A" and flags[0]["declared"] == "A"

    flags = model.mount_flags([{"product": "gms", "build_tag": "A", "source": "observed"}])
    assert flags == [{"product": "gms", "observed": "A", "declared": None, "status": "observed"}]
    flags = model.mount_flags([{"product": "gms", "build_tag": "A", "source": "declared"}])
    assert flags == [{"product": "gms", "observed": None, "declared": "A", "status": "declared"}]

    flags = model.mount_flags([
        {"product": "gms", "build_tag": "A", "source": "observed"},
        {"product": "go-mm-driver", "build_tag": "C", "source": "observed"},
    ])
    assert [f["product"] for f in flags] == ["gms", "go-mm-driver"]


# --- key pointer -------------------------------------------------------------

def test_key_pointer_finding():
    calls = []

    def exists(path):
        calls.append(("exists", path))
        return False

    def mode(path):
        calls.append(("mode", path))
        return 0o644

    finding = model.key_pointer_finding("/kept/missing.pem", exists=exists, mode=mode)
    assert finding is not None and "missing" in finding

    finding = model.key_pointer_finding(
        "/kept/present.pem", exists=lambda path: True, mode=lambda path: 0o644
    )
    assert finding is not None
    assert "0o600" in finding and "0o644" in finding

    assert model.key_pointer_finding(
        "/kept/present.pem", exists=lambda path: True, mode=lambda path: 0o600
    ) is None

    calls.clear()
    assert model.key_pointer_finding("my-key-name", exists=exists, mode=mode) is None
    assert model.key_pointer_finding(None, exists=exists, mode=mode) is None
    assert calls == []

    seen = []
    model.key_pointer_finding(
        "~/.ssh/x.pem", exists=lambda path: seen.append(path) or False, mode=lambda path: 0o600
    )
    assert seen and os.path.isabs(seen[0])


def test_key_pointer_finding_never_reads_the_file(tmp_path, monkeypatch):
    key_file = tmp_path / "probe.pem"
    key_file.write_text("PRIVATE")
    key_file.chmod(0o600)

    def boom(*args, **kwargs):
        raise AssertionError("model must never open the key file")

    monkeypatch.setattr("builtins.open", boom)

    assert model.key_pointer_finding(
        str(key_file),
        exists=os.path.exists,
        mode=lambda path: os.stat(path).st_mode & 0o777,
    ) is None


# --- v0.2.0 declared fields (OPS-20) -----------------------------------------

def test_new_fields_are_declared_in_order():
    assert model.DECLARED[-3:] == ("watch_process", "watch_path", "allow_run")
    for field in ("watch_process", "watch_path", "allow_run"):
        assert model.owner_of(field) == "declared"


def test_allow_run_enum_and_nullability():
    assert model.ALLOW_RUN == ("yes", "no")
    assert model.coerce("allow_run", "yes") == "yes"
    assert model.coerce("allow_run", "no") == "no"
    assert "allow_run" not in model.NULLABLE

    with pytest.raises(model.Refused) as excinfo:
        model.coerce("allow_run", "maybe")
    assert excinfo.value.rule == "enum"
    assert str(excinfo.value) == "allow_run must be one of: yes, no"
    assert excinfo.value.field == "allow_run"

    with pytest.raises(model.Refused) as excinfo:
        model.coerce("allow_run", "")
    assert excinfo.value.rule == "missing"
    assert excinfo.value.field == "allow_run"


def test_watch_fields_nullable_and_validated():
    for field in ("watch_process", "watch_path"):
        assert field in model.NULLABLE
        assert model.coerce(field, None) is None
        assert model.coerce(field, "") is None

    assert model.coerce("watch_path", "/data/out") == "/data/out"
    assert model.coerce("watch_path", "~/data") == "~/data"
    with pytest.raises(model.Refused) as excinfo:
        model.coerce("watch_path", "relative/dir")
    assert excinfo.value.rule == "format"
    assert excinfo.value.field == "watch_path"
    assert "absolute" in str(excinfo.value)

    assert model.coerce("watch_process", "python3 -m collector") == "python3 -m collector"
    for bad in ("a\nb", "a\rb", "a\0b"):
        with pytest.raises(model.Refused) as excinfo:
            model.coerce("watch_process", bad)
        assert excinfo.value.rule == "format"
        assert excinfo.value.field == "watch_process"
        assert "one line" in str(excinfo.value)


def test_kinds_include_run():
    assert model.KINDS == ("add", "set", "observe", "run")


# --- the six probe fields (OPS-8) ---------------------------------------------------

PROBE_FIELDS = ("uptime_s", "process_alive", "newest_file_age_s", "watch_free_gb",
                "liveness", "services")


def test_probe_fields_are_observed_nullable_and_last():
    assert model.OBSERVED[-6:] == PROBE_FIELDS
    for field in PROBE_FIELDS:
        assert model.owner_of(field) == "observed", field
        assert field in model.NULLABLE, field
        assert model.coerce(field, None) is None, field
        assert model.coerce(field, "") is None, field
        model.check_owner(field, "observe")
        with pytest.raises(model.Refused) as excinfo:
            model.check_owner(field, "set")
        assert excinfo.value.rule == "wrong_verb", field


def test_process_alive_and_liveness_enums():
    assert model.PROCESS_ALIVE == ("true", "false", "unknown")
    assert model.LIVENESS == ("ok", "down", "unknown")
    for field, values in (("process_alive", model.PROCESS_ALIVE),
                          ("liveness", model.LIVENESS)):
        for value in values:
            assert model.coerce(field, value) == value, (field, value)
        with pytest.raises(model.Refused) as excinfo:
            model.coerce(field, "yes")
        assert excinfo.value.rule == "enum"
        assert str(excinfo.value) == "%s must be one of: %s" % (field, ", ".join(values))


@pytest.mark.parametrize("field", ["uptime_s", "newest_file_age_s", "watch_free_gb"])
def test_probe_seconds_and_gigabytes_are_whole_and_never_negative(field):
    assert model.coerce(field, "0") == 0
    assert model.coerce(field, 120) == 120
    assert model.coerce(field, "240") == 240
    for bad, rule in (("-1", "range"), ("1.5", "format"), ("x", "format")):
        with pytest.raises(model.Refused) as excinfo:
            model.coerce(field, bad)
        assert excinfo.value.rule == rule, (field, bad)
        assert excinfo.value.field == field


def test_services_is_one_line_free_text():
    assert model.coerce("services", "container:gms,unit:gms.service") == (
        "container:gms,unit:gms.service"
    )
    for bad in ("a\nb", "a\rb", "a\0b"):
        with pytest.raises(model.Refused) as excinfo:
            model.coerce("services", bad)
        assert excinfo.value.rule == "format"
        assert excinfo.value.field == "services"
        assert "one line" in str(excinfo.value)
