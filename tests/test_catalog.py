"""OPS-30: the offline spec catalog, its four verbs, and the add/adopt hooks.

Every case drives the public ``cli.run`` surface on a throwaway HERMES_HOME and
db, with a fake doctl runner; conftest.py bombs any real process.
"""

from __future__ import annotations

import builtins
import importlib
import json
import os
import sys
from pathlib import Path

import pytest

import cli
import cloud
import probe
import providers
import spawn
import sshrun
import store

try:
    import catalog
except ImportError:                       # gate 1: the module does not exist yet
    catalog = None

NOW = "2026-11-29T12:00:00Z"
TODAY = "2026-11-29"
REGION = "ap-northeast-1"
SEED_SPECS = ("t4g.nano", "t4g.micro", "t4g.small", "t4g.medium", "t4g.large",
              "t4g.xlarge", "t4g.2xlarge")
SEED_RAM = (512, 1024, 2048, 4096, 8192, 16384, 32768)
SEED_CPU = (2, 2, 2, 2, 2, 4, 8)
PRICE = {"hour": 0.0864, "day": 2.0736, "stopped_day": None,
         "source": "AWS price list", "date": "2026-11-24"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _spec(**over):
    entry = {"provider": "aws", "arch": "arm64", "vcpu": 2, "ram_mb": 8192,
             "disk_gb": None, "date": TODAY, "prices": {}}
    entry.update(over)
    return entry


def _catalog_file(home, specs=None, *, version=1, raw=None):
    path = home / "ops" / "catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    else:
        path.write_text(json.dumps({"version": version,
                                    "specs": {} if specs is None else specs}),
                        encoding="utf-8")
    return path


def _json_file(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _run(argv, home, *, db=None):
    target = db if db is not None else home / "ops.db"
    return cli.run(list(argv), db=target, now=NOW, tty=False, env={})


def _payload(rule, out, err, text):
    if err.startswith("refused: "):
        return {"rule": None, "text": err}
    doc = json.loads(out)
    doc["text"] = text
    return doc


class Runner:
    """A fake doctl: records the exact argv and timeout cloud._call uses."""

    def __init__(self, payload=None, *, rc=0, stderr=""):
        self.payload = payload
        self.rc = rc
        self.stderr = stderr
        self.argv = None
        self.kwargs = None

    def __call__(self, argv, *, timeout):
        self.argv = list(argv)
        self.kwargs = {"timeout": timeout}
        out = "" if self.payload is None else json.dumps(self.payload)
        return spawn.Completed(rc=self.rc, stdout=out, stderr=self.stderr)


def _do_size(slug, *, vcpus=2, memory=4096, disk=80, hour=0.1, available=True):
    return {"slug": slug, "available": available, "vcpus": vcpus,
            "memory": memory, "disk": disk, "price_hourly": hour}


# --- seed and import -------------------------------------------------------------

def test_the_seed_is_small_and_has_no_price():
    path = Path(cli.__file__).resolve().parent / "catalog" / "specs.json"
    assert path.stat().st_size <= 4096
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["version"] == 1
    assert tuple(sorted(doc["specs"])) == tuple(sorted(SEED_SPECS))
    for name, entry in doc["specs"].items():
        assert entry["provider"] == "aws" and entry["arch"] == "arm64"
        assert entry["date"] == "2026-11-29" and entry["prices"] == {}
        assert set(entry) == {"provider", "arch", "vcpu", "ram_mb", "disk_gb",
                              "date", "prices"}
    assert [doc["specs"][n]["vcpu"] for n in SEED_SPECS] == list(SEED_CPU)
    assert [doc["specs"][n]["ram_mb"] for n in SEED_SPECS] == list(SEED_RAM)


def test_importing_catalog_reads_no_file(monkeypatch):
    def bomb(*args, **kwargs):
        raise AssertionError("importing catalog read a file")

    monkeypatch.setattr(builtins, "open", bomb)
    monkeypatch.setattr(Path, "read_text", bomb)
    original = sys.modules.get("catalog")
    sys.modules.pop("catalog", None)
    try:
        module = importlib.import_module("catalog")
        assert module.VERSION == 1
    finally:
        sys.modules.pop("catalog", None)
        if original is not None:
            sys.modules["catalog"] = original


# --- load / merge / validation ---------------------------------------------------

def test_user_wins_per_spec_and_per_region(tmp_path):
    seed = _json_file(tmp_path / "seed.json", {"version": 1, "specs": {
        "t4g.large": _spec(prices={"r1": PRICE, "r2": PRICE})}})
    user = _json_file(tmp_path / "user.json", {"version": 1, "specs": {
        "t4g.large": _spec(vcpu=99, prices={"r1": dict(PRICE, hour=1.0)}),
        "new.spec": _spec(provider="digitalocean", arch=None)}})
    got = catalog.load(seed_path=seed, user_path=user)
    assert got["t4g.large"]["vcpu"] == 99
    assert got["t4g.large"]["prices"]["r1"]["hour"] == 1.0
    assert got["t4g.large"]["prices"]["r2"]["hour"] == 0.0864
    assert got["new.spec"]["provider"] == "digitalocean"


def test_missing_user_file_is_seed_only(tmp_path):
    got = catalog.load(user_path=tmp_path / "absent" / "catalog.json")
    assert tuple(sorted(got)) == tuple(sorted(SEED_SPECS))
    assert not (tmp_path / "absent").exists()


def test_corrupt_json_names_the_file(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(catalog.CatalogError) as exc:
        catalog.load(seed_path=path, user_path=tmp_path / "none.json")
    assert str(path) in str(exc.value)


def test_wrong_version_names_the_file(tmp_path):
    path = _json_file(tmp_path / "v2.json", {"version": 2, "specs": {}})
    with pytest.raises(catalog.CatalogError) as exc:
        catalog.load(seed_path=path, user_path=tmp_path / "none.json")
    assert str(path) in str(exc.value)


@pytest.mark.parametrize("entry", [
    {"provider": 7, "arch": "arm64", "vcpu": 2, "ram_mb": 8, "date": TODAY, "prices": {}},
    {"provider": "aws", "arch": "arm64", "vcpu": "2", "ram_mb": 8, "date": TODAY, "prices": {}},
    {"provider": "aws", "arch": "arm64", "vcpu": 2, "ram_mb": 8, "date": TODAY,
     "prices": {"r1": {"hour": "0.1", "day": 2.4, "source": "x", "date": TODAY}}},
])
def test_wrong_field_type_names_the_file(tmp_path, entry):
    path = _json_file(tmp_path / "typed.json", {"version": 1, "specs": {"t4g.large": entry}})
    with pytest.raises(catalog.CatalogError) as exc:
        catalog.load(seed_path=path, user_path=tmp_path / "none.json")
    assert str(path) in str(exc.value)


def test_read_never_creates_ops_dir(tmp_path):
    target = tmp_path / "ops" / "catalog.json"
    got = catalog.load(user_path=target)
    assert len(got) == len(SEED_SPECS) and not target.parent.exists()


def test_price_for_exact_region_then_star_then_none():
    entry = {"prices": {"r1": PRICE, "*": dict(PRICE, hour=0.2)}}
    assert catalog.price_for(entry, "r1") is PRICE
    assert catalog.price_for(entry, "other")["hour"] == 0.2
    assert catalog.price_for({"prices": {}}, "r1") is None


# --- the four catalog verbs ------------------------------------------------------

def test_catalog_list_text_and_json(home):
    rc, out, err = _run(["catalog", "list"], home)
    assert (rc, err) == (0, "")
    lines = out.splitlines()
    assert len(lines) == len(SEED_SPECS)
    assert lines[0].startswith("t4g.2xlarge  aws  arm64  8x  32768  0 price(s)")
    assert lines[-1].startswith("t4g.xlarge  aws  arm64  4x  16384  0 price(s)")

    rc, out, err = _run(["catalog", "list", "--json"], home)
    assert (rc, err) == (0, "")
    payload = json.loads(out)
    assert payload["ok"] is True and payload["exit"] == 0
    assert [s["name"] for s in payload["specs"]] == sorted(SEED_SPECS)

    rc, out, err = _run(["catalog", "list", "--provider", "digitalocean", "--json"], home)
    assert (rc, err) == (0, "")
    assert json.loads(out)["specs"] == []
    rc, out, err = _run(["catalog", "list", "--provider", "digitalocean"], home)
    assert out == "(empty)\n"


def test_catalog_show_and_unknown_spec(home):
    rc, out, err = _run(["catalog", "show", "t4g.large"], home)
    assert (rc, err) == (0, "")
    for field in ("provider: aws", "arch: arm64", "vcpu: 2", "ram_mb: 8192",
                  "date: 2026-11-29"):
        assert field in out
    rc, out, err = _run(["catalog", "show", "t4g.large", "--json"], home)
    assert (rc, err) == (0, "")
    assert json.loads(out)["spec"]["vcpu"] == 2

    rc, out, err = _run(["catalog", "show", "nope", "--json"], home)
    assert rc == 1 and err == ""
    payload = json.loads(out)
    assert payload["rule"] == "unknown_spec"
    assert "try: hermes ops catalog list" in payload["error"]


def test_set_price_rounds_day_and_requires_source(home):
    rc, out, err = _run(["catalog", "set-price", "t4g.large", REGION,
                         "--hour", "0.0864", "--source", "AWS price list"], home)
    assert (rc, err) == (0, "")
    got = catalog.load()[ "t4g.large"]["prices"][REGION]
    assert got["hour"] == 0.0864 and got["day"] == round(0.0864 * 24, 4) == 2.0736
    assert got["source"] == "AWS price list" and got["date"] == TODAY
    assert got.get("stopped_day") is None

    rc, out, err = _run(["catalog", "set-price", "t4g.large", "r2",
                         "--hour", "0.5", "--source", "x", "--stopped-day", "0.2"], home)
    assert (rc, err) == (0, "")
    assert catalog.load()["t4g.large"]["prices"]["r2"]["stopped_day"] == 0.2

    rc, out, err = _run(["catalog", "set-price", "t4g.large", "r3",
                         "--hour", "0.5", "--json"], home)
    assert rc == 1 and err == ""
    assert json.loads(out)["rule"] == "missing"


def test_set_price_creates_an_unknown_spec_with_the_three_flags(home):
    rc, out, err = _run(["catalog", "set-price", "s-2vcpu-4gb", "*", "--hour", "0.2",
                         "--source", "do", "--provider", "digitalocean", "--vcpu", "2",
                         "--ram-mb", "4096"], home)
    assert (rc, err) == (0, "")
    got = catalog.load()["s-2vcpu-4gb"]
    assert got["provider"] == "digitalocean" and got["vcpu"] == 2
    assert got["ram_mb"] == 4096 and got["date"] == TODAY
    assert got["prices"]["*"]["day"] == 4.8

    rc, out, err = _run(["catalog", "set-price", "unknown", "r1", "--hour", "0.2",
                         "--source", "do", "--json"], home)
    assert rc == 1 and json.loads(out)["rule"] == "unknown_spec"


def test_set_price_atomic_write_keeps_the_old_file(home, monkeypatch):
    path = _catalog_file(home, {"t4g.large": _spec()})
    before = path.read_bytes()

    def bomb(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", bomb)
    rc, out, err = _run(["catalog", "set-price", "t4g.large", REGION,
                         "--hour", "0.1", "--source", "x"], home)
    assert rc == 1
    assert "disk full" in err + out
    assert path.read_bytes() == before
    assert (home / "ops" / "catalog.json.tmp").exists()


def test_refresh_runs_the_exact_argv_once_and_writes_star(home, monkeypatch):
    runner = Runner([_do_size("s-2vcpu-4gb"), _do_size("s-1vcpu-1gb", memory=1024)])
    monkeypatch.setattr(spawn, "run_command", runner)
    rc, out, err = _run(["catalog", "refresh", "--provider", "digitalocean",
                         "--account", "kevin", "--spec",
                         "s-2vcpu-4gb,s-1vcpu-1gb", "--json"], home)
    assert (rc, err) == (0, "")
    assert runner.argv == ["doctl", "--context", "kevin", "compute", "size", "list",
                           "--output", "json"]
    assert runner.kwargs["timeout"] == cloud.CALL_TIMEOUT
    payload = json.loads(out)
    assert payload["argv"] == runner.argv
    entries = catalog.load()
    got = entries["s-2vcpu-4gb"]
    assert got["provider"] == "digitalocean" and got["arch"] is None
    assert (got["vcpu"], got["ram_mb"], got["disk_gb"]) == (2, 4096, 80)
    assert list(got["prices"]) == ["*"]
    assert got["prices"]["*"] == {"hour": 0.1, "day": 2.4,
                                  "source": "doctl size list", "date": TODAY}
    assert "s-1vcpu-1gb" in entries


def test_refresh_is_all_or_nothing_for_an_unknown_slug(home, monkeypatch):
    runner = Runner([_do_size("s-2vcpu-4gb")])
    monkeypatch.setattr(spawn, "run_command", runner)
    rc, out, err = _run(["catalog", "refresh", "--provider", "digitalocean",
                         "--account", "kevin", "--spec", "s-2vcpu-4gb,absent",
                         "--json"], home)
    assert rc == 1 and err == ""
    assert json.loads(out)["rule"] == "unknown_spec"
    assert not (home / "ops" / "catalog.json").exists()


def test_refresh_unavailable_slug_is_unknown_spec(home, monkeypatch):
    monkeypatch.setattr(spawn, "run_command",
                        Runner([_do_size("s-2vcpu-4gb", available=False)]))
    rc, out, err = _run(["catalog", "refresh", "--provider", "digitalocean",
                         "--account", "kevin", "--spec", "s-2vcpu-4gb", "--json"], home)
    assert rc == 1 and json.loads(out)["rule"] == "unknown_spec"


def test_refresh_maps_a_doctl_failure_to_provider(home, monkeypatch):
    monkeypatch.setattr(spawn, "run_command", Runner(rc=1, stderr="Error: unauthorized\nmore"))
    rc, out, err = _run(["catalog", "refresh", "--provider", "digitalocean",
                         "--account", "kevin", "--spec", "s-2vcpu-4gb", "--json"], home)
    assert rc == 1 and err == ""
    payload = json.loads(out)
    assert payload["rule"] == "provider" and "Error: unauthorized" in payload["error"]
    assert not (home / "ops" / "catalog.json").exists()


def test_refresh_refuses_aws(home):
    rc, out, err = _run(["catalog", "refresh", "--provider", "aws", "--account", "kevin",
                         "--spec", "t4g.large", "--json"], home)
    assert rc == 1 and err == ""
    payload = json.loads(out)
    assert payload["rule"] == "format" and "catalog set-price" in payload["error"]


@pytest.mark.parametrize("argv", [
    ["catalog", "refresh", "--provider", "digitalocean", "--spec", "s-2vcpu-4gb"],
    ["catalog", "refresh", "--provider", "digitalocean", "--account", "kevin"],
    ["catalog", "refresh", "--provider", "digitalocean", "--account", "kevin", "--spec", " , "],
    ["catalog", "refresh", "--account", "kevin", "--spec", "s-2vcpu-4gb"],
    ["catalog", "refresh"],
])
def test_refresh_without_its_three_flags_starts_no_process(home, monkeypatch, argv):
    runner = Runner([_do_size("s-2vcpu-4gb")])
    monkeypatch.setattr(spawn, "run_command", runner)
    rc, out, err = _run(argv + ["--json"], home)
    assert rc == 1 and err == "" and runner.argv is None, (out, runner.argv)
    payload = json.loads(out)
    assert payload["rule"] == "missing" and "try:" in payload["error"]
    assert not (home / "ops" / "catalog.json").exists()


def test_catalog_verbs_never_open_the_store(home, monkeypatch):
    monkeypatch.setattr(spawn, "run_command", Runner([_do_size("s-2vcpu-4gb")]))
    db = home / "ops.db"
    for argv in (
        ["catalog", "list"],
        ["catalog", "show", "t4g.large"],
        ["catalog", "set-price", "t4g.large", REGION, "--hour", "0.1", "--source", "x"],
        ["catalog", "refresh", "--provider", "digitalocean", "--account", "kevin",
         "--spec", "s-2vcpu-4gb"],
    ):
        rc, out, err = _run(argv, home, db=db)
        assert rc == 0, (argv, err)
    assert not db.exists()


# --- add --spec (A106) -----------------------------------------------------------

def test_add_spec_creates_a_priced_drafted_card(home):
    _catalog_file(home, {"t4g.large": _spec(prices={REGION: PRICE})})
    db = home / "ops.db"
    rc, out, err = _run(["add", "box-x", "--spec", "t4g.large", "--account", "kevin",
                         "--region", REGION], home, db=db)
    assert (rc, err) == (0, "")
    con = store.connect(db)
    try:
        card = store.get_card(con, "box-x")
        log = store.get_log(con, "box-x")
    finally:
        con.close()
    assert card["state"] == "drafted" and card["type"] == "ec2"
    assert (card["size_slug"], card["cpu_count"], card["ram_mb"]) == (
        "t4g.large", 2, 8192)
    assert card["running_rate"] == 2.0736 and card["rate_source"] == "catalog"
    assert card["last_observed_how"] == "catalog:t4g.large@2026-11-29"
    assert any("rates from catalog t4g.large %s 2026-11-29" % REGION in (row["note"] or "")
               for row in log)


def test_add_spec_unknown_refuses_without_a_card(home):
    db = home / "ops.db"
    rc, out, err = _run(["add", "box-x", "--spec", "nope", "--account", "a",
                         "--region", "r", "--json"], home, db=db)
    assert rc == 1 and err == ""
    payload = json.loads(out)
    assert payload["rule"] == "unknown_spec"
    assert "try: hermes ops catalog list" in payload["error"]
    con = store.connect(db)
    try:
        assert store.list_cards(con) == []
    finally:
        con.close()


def test_add_spec_type_conflict_is_refused(home):
    _catalog_file(home, {"t4g.large": _spec()})
    rc, out, err = _run(["add", "box-x", "--spec", "t4g.large", "--type", "droplet",
                         "--account", "a", "--region", "r", "--json"], home)
    assert rc == 1 and json.loads(out)["rule"] == "enum"


def test_add_spec_without_a_price_succeeds_and_says_so(home):
    _catalog_file(home, {"t4g.large": _spec()})
    db = home / "ops.db"
    rc, out, err = _run(["add", "box-x", "--spec", "t4g.large", "--account", "a",
                         "--region", "r"], home, db=db)
    assert (rc, err) == (0, "")
    assert out.strip().endswith("no catalog price for r: rates left empty")
    con = store.connect(db)
    try:
        card = store.get_card(con, "box-x")
    finally:
        con.close()
    assert card["running_rate"] is None and card["rate_source"] is None


def test_add_spec_explicit_rate_and_source_win(home):
    _catalog_file(home, {"t4g.large": _spec(prices={REGION: PRICE})})
    db = home / "ops.db"
    rc, out, err = _run(["add", "box-x", "--spec", "t4g.large", "--account", "a",
                         "--region", REGION, "--running-rate", "9.9", "--rate-source",
                         "manual"], home, db=db)
    assert (rc, err) == (0, "")
    con = store.connect(db)
    try:
        card = store.get_card(con, "box-x")
    finally:
        con.close()
    assert card["running_rate"] == 9.9 and card["rate_source"] == "manual"


# --- adopt (A105) ----------------------------------------------------------------

def _seed_untracked(db, *, pid="i-0abc123", size="t4g.large", region=REGION,
                    state="running"):
    con = store.connect(db)
    try:
        store.replace_untracked(con, "kevin", region, [{
            "provider_id": pid, "provider": "aws", "size": size,
            "state": state, "dollars_per_day": None,
        }], now="2026-11-28T08:30:00Z")
    finally:
        con.close()


def _card(db, name):
    con = store.connect(db)
    try:
        return store.get_card(con, name)
    finally:
        con.close()


def test_adopt_fills_cpu_ram_and_rate_from_a_priced_size(home):
    _catalog_file(home, {"t4g.large": _spec(prices={REGION: PRICE})})
    db = home / "ops.db"
    _seed_untracked(db)
    rc, out, err = _run(["adopt", "i-0abc123", "vm-cat"], home, db=db)
    assert (rc, err) == (0, "")
    card = _card(db, "vm-cat")
    assert (card["cpu_count"], card["ram_mb"]) == (2, 8192)
    assert card["running_rate"] == 2.0736 and card["rate_source"] == "catalog"
    assert card["last_observed_how"] == "catalog:t4g.large@2026-11-29"
    assert "missing  purpose" in out and "missing  running_rate" not in out


def test_adopt_in_an_unpriced_region_leaves_rates_empty(home):
    _catalog_file(home, {"t4g.large": _spec()})
    db = home / "ops.db"
    _seed_untracked(db)
    rc, out, err = _run(["adopt", "i-0abc123", "vm-cat"], home, db=db)
    assert (rc, err) == (0, "")
    card = _card(db, "vm-cat")
    assert (card["cpu_count"], card["ram_mb"]) == (2, 8192)
    assert card["running_rate"] is None and card["rate_source"] is None
    assert "missing  running_rate" in out


def test_adopt_an_unknown_size_is_unchanged(home):
    db = home / "ops.db"
    _seed_untracked(db, size="s-2vcpu-2gb")
    rc, out, err = _run(["adopt", "i-0abc123", "vm-cat"], home, db=db)
    assert (rc, err) == (0, "")
    card = _card(db, "vm-cat")
    assert card["cpu_count"] is None and card["running_rate"] is None
    assert card["last_observed_how"] == "adopt i-0abc123"


def test_adopt_survives_a_corrupt_user_catalog(home):
    _catalog_file(home, raw="{broken")
    db = home / "ops.db"
    _seed_untracked(db)
    rc, out, err = _run(["adopt", "i-0abc123", "vm-cat"], home, db=db)
    assert (rc, err) == (0, "")
    card = _card(db, "vm-cat")
    assert card["size_slug"] == "t4g.large" and card["cpu_count"] is None
    assert card["running_rate"] is None


def test_an_owner_set_rate_is_never_reapplied_by_a_second_adopt(home):
    priced = _spec(prices={REGION: PRICE})
    _catalog_file(home, {"t4g.large": priced})
    db = home / "ops.db"
    _seed_untracked(db)
    assert _run(["adopt", "i-0abc123", "vm-one"], home, db=db)[0] == 0
    con = store.connect(db)
    try:
        store.set_card(con, "vm-one", {"running_rate": 99.0, "rate_source": "manual"},
                       now=NOW)
    finally:
        con.close()
    _seed_untracked(db, pid="i-0def456", size="t4g.large")
    assert _run(["adopt", "i-0def456", "vm-two"], home, db=db)[0] == 0
    first = _card(db, "vm-one")
    assert first["running_rate"] == 99.0 and first["rate_source"] == "manual"
    assert _card(db, "vm-two")["running_rate"] == 2.0736


# --- W4: card verbs never load the catalog ---------------------------------------

def test_card_verbs_never_load_the_catalog(home, monkeypatch):
    db = home / "ops.db"
    con = store.connect(db)
    try:
        store.add_card(con, "box-one", {"type": "ec2", "account": "kevin",
                                        "region": REGION}, now=NOW)
        store.observe_card(con, "box-one", {"state": "running", "size_slug": "t4g.large"},
                           how="seed", incarnation="i-1", now=NOW)
        store.observe_card(con, "box-one", {"state": "stopped", "address": "10.0.0.1"},
                           how="seed", now=NOW)
        store.add_card(con, "box-two", {"type": "ec2", "account": "kevin",
                                        "region": REGION}, now=NOW)
        store.observe_card(con, "box-two", {"state": "running", "size_slug": "t4g.large",
                                            "address": "10.0.0.2"},
                           how="seed", incarnation="i-2", now=NOW)
        store.replace_untracked(con, "kevin", REGION, [{
            "provider_id": "i-9", "provider": "aws", "size": "t4g.large",
            "state": "running", "dollars_per_day": None,
        }], now=NOW)
    finally:
        con.close()
    providers.register("aws", providers.StubProvider(
        provider="aws", instances=[
            providers.Instance(provider="aws", account="kevin", region=REGION,
                               provider_id="i-1", state="stopped"),
            providers.Instance(provider="aws", account="kevin", region=REGION,
                               provider_id="i-2", state="running"),
        ], regions=[REGION]))

    con = store.connect(db)
    try:
        script = probe.build_script(store.get_card(con, "box-two"), [])
    finally:
        con.close()
    sshrun.set_runner(sshrun.StubSsh(script={
        "echo hi": sshrun.SshResult(0, "hi\n", ""),
        script: sshrun.SshResult(0, "", ""),
    }))

    def bomb(*args, **kwargs):
        raise AssertionError("a card verb loaded the catalog")

    monkeypatch.setattr(catalog, "load", bomb)
    for argv in (
        ["list"], ["show", "box-one"], ["log"], ["lint"],
        ["set", "box-one", "purpose=x"],
        ["observe", "box-one", "cpu_count=4", "--how", "seed"],
        ["sync", "--account", "kevin"],
        ["start", "box-one"],
        ["stop", "box-two"],
        ["ssh", "box-two", "--print"],
        ["run", "box-two", "--", "echo", "hi"],
        ["check", "box-two"],
        ["tunnel", "box-two", "-L", "8080:localhost:80", "--print"],
    ):
        rc, out, err = _run(argv, home, db=db)
        assert rc == 0, (argv, rc, out, err)
