"""OPS-29: `adopt` records what the cloud returned; the incarnation starts at launch.

One read-only describe of the instance feeds the same observation that records
state/size (S8 A102-A104): address, launch time, CPU and, on DigitalOcean, RAM and
disk; the Purpose (or Name) tag and the KeyName become the card's declared purpose
and key_pointer. A failed or empty read never fails the adopt.

Every case drives the public ``cli.run`` surface on a throwaway HERMES_HOME and db;
the stub provider is registered through ``providers.register``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import cli
import cloud
import providers
import store

NOW = "2026-11-29T09:00:00Z"
SEEN = "2026-11-29T08:30:00Z"
ACCOUNT = "kevin"
REGION = "ap-northeast-1"
AWS_ID = "i-0123456789abcdef0"
DO_ID = "987654321"
NAME = "vm-live"
SIZE = "s-2vcpu-2gb"          # absent from the bundled seed: adopt sees no catalog
ADDRESS = "203.0.113.54"
LAUNCHED = "2026-11-26T13:35:43Z"
KEY = "kevin-tailscale-tokyo"
PURPOSE = "STORAGE1 8GiB ARM fit test"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "aws-describe-instance.json"


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


def _run(argv, db, *, now=NOW):
    return cli.run(list(argv), db=db, now=now, tty=False, env={})


def _seed(db, *, provider="aws", provider_id=AWS_ID, size=SIZE, state="running",
          account=ACCOUNT, region=REGION):
    con = store.connect(db)
    try:
        store.replace_untracked(con, account, region, [{
            "provider_id": provider_id, "provider": provider, "size": size,
            "state": state, "dollars_per_day": None,
        }], now=SEEN)
    finally:
        con.close()


def _instance(**over):
    fields = dict(provider="aws", account=ACCOUNT, region=REGION, provider_id=AWS_ID,
                  name="gms-storage1-fit", state="running", size_slug=SIZE,
                  address=ADDRESS, launched_at=LAUNCHED, cpu_count=2,
                  key_name=KEY, purpose=PURPOSE)
    fields.update(over)
    return providers.Instance(**fields)


def _stub(*instances, kind="aws", denied=()):
    stub = providers.StubProvider(provider=kind, instances=list(instances),
                                  denied=denied)
    providers.register(kind, stub)
    return stub


def _card(db, name=NAME):
    con = store.connect(db)
    try:
        return store.get_card(con, name)
    finally:
        con.close()


def _incarnations(db, name=NAME):
    con = store.connect(db)
    try:
        return store.get_incarnations(con, name)
    finally:
        con.close()


def _log(db, name=NAME):
    con = store.connect(db)
    try:
        return store.get_log(con, name)
    finally:
        con.close()


def _counts(db, name=NAME):
    con = store.connect(db)
    try:
        return (len(store.list_cards(con)), len(store.get_incarnations(con, name)),
                store.count_log(con))
    finally:
        con.close()


def _plain_lines(provider_id=AWS_ID, state="running"):
    return [
        "adopt %s: created (drafted)" % NAME,
        "observed  state=%s  size=%s  incarnation=%s" % (state, SIZE, provider_id),
        "missing  purpose",
        "missing  key_pointer",
        "missing  running_rate",
        "missing  stopped_rate",
        "next: hermes ops set %s FIELD=VALUE ..." % NAME,
    ]


# --- A102: the live facts land on the card and in the incarnation -----------------

def test_a102_adopt_records_the_live_facts_and_starts_the_incarnation_at_launch(home):
    db = home / "ops.db"
    _seed(db)
    _stub(_instance())

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--actor", "kevin",
                         "--note", "seen by sync"], db)
    assert (rc, err) == (0, "")
    assert out.splitlines() == [
        "adopt %s: created (drafted)" % NAME,
        "observed  state=running  size=%s  incarnation=%s" % (SIZE, AWS_ID),
        "recorded  address=%s launched_at=%s cpu_count=2" % (ADDRESS, LAUNCHED),
        "missing  running_rate",
        "missing  stopped_rate",
        "next: hermes ops set %s FIELD=VALUE ..." % NAME,
    ]

    card = _card(db)
    assert (card["address"], card["launched_at"], card["cpu_count"]) == (
        ADDRESS, LAUNCHED, 2)
    assert (card["purpose"], card["key_pointer"]) == (PURPOSE, KEY)
    assert (card["state"], card["size_slug"]) == ("running", SIZE)
    assert (card["ram_mb"], card["storage_gb"]) == (None, None)  # AWS reports neither
    assert card["last_observed_how"] == "adopt " + AWS_ID

    incs = _incarnations(db)
    assert len(incs) == 1
    assert (incs[0]["provider_id"], incs[0]["started_at"], incs[0]["ended_at"]) == (
        AWS_ID, LAUNCHED, None)

    add_rows = [row for row in _log(db) if row["kind"] == "add"]
    assert {row["field"] for row in add_rows} == {
        "type", "account", "region", "purpose", "key_pointer"}
    assert all(row["note"] == "seen by sync; proposed from the cloud: purpose, key_pointer"
               for row in add_rows)


def test_a102_json_observed_carries_the_recorded_keys(home):
    db = home / "ops.db"
    _seed(db)
    _stub(_instance())

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--json"], db)
    assert (rc, err) == (0, "")
    payload = json.loads(out)
    assert payload["observed"] == {
        "state": "running", "size_slug": SIZE, "incarnation": AWS_ID,
        "address": ADDRESS, "launched_at": LAUNCHED, "cpu_count": 2,
    }
    assert payload["missing"] == ["running_rate", "stopped_rate"]


def test_a102_shape_parse_aws_instances_reads_the_sanitised_fixture():
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    found = cloud.parse_aws_instances(ACCOUNT, REGION, payload)
    assert len(found) == 1
    instance = found[0]
    assert (instance.provider_id, instance.state) == (AWS_ID, "running")
    assert (instance.address, instance.launched_at, instance.cpu_count) == (
        ADDRESS, LAUNCHED, 2)
    assert (instance.key_name, instance.purpose) == ("example-key", PURPOSE)


def test_purpose_falls_back_to_the_name_tag():
    payload = {"Reservations": [{"Instances": [{
        "InstanceId": "i-1", "KeyName": "some-key",
        "Tags": [{"Key": "Name", "Value": "only-a-name"}],
        "State": {"Name": "running"},
    }]}]}
    instance = cloud.parse_aws_instances(ACCOUNT, REGION, payload)[0]
    assert (instance.purpose, instance.key_name) == ("only-a-name", "some-key")


def test_empty_tag_and_key_values_are_none():
    payload = {"Reservations": [{"Instances": [{
        "InstanceId": "i-2", "KeyName": "",
        "Tags": [{"Key": "Purpose", "Value": ""}, {"Key": "Name", "Value": ""}],
        "State": {"Name": "running"},
    }]}]}
    instance = cloud.parse_aws_instances(ACCOUNT, REGION, payload)[0]
    assert (instance.purpose, instance.key_name) == (None, None)


def test_digitalocean_instances_have_no_key_name_or_purpose():
    payload = [{"id": 7, "name": "box", "size_slug": "s-1vcpu-1gb", "vcpus": 1,
                "memory": 1024, "disk": 25, "networks": {"v4": []},
                "created_at": "2026-11-27T09:00:00Z", "region": {"slug": "sgp1"},
                "status": "active"}]
    instance = cloud.parse_do_droplets(ACCOUNT, payload)[0]
    assert (instance.key_name, instance.purpose) == (None, None)


# --- A103: a read that fails, finds nothing or knows nothing never fails adopt ----

def test_a103_an_instance_with_no_facts_records_nothing_and_says_nothing(home):
    db = home / "ops.db"
    _seed(db)
    _stub(providers.Instance(provider="aws", account=ACCOUNT, region=REGION,
                             provider_id=AWS_ID))

    rc, out, err = _run(["adopt", AWS_ID, NAME], db)
    assert (rc, err) == (0, "")
    assert out.splitlines() == _plain_lines()
    assert "recorded" not in out

    card = _card(db)
    assert (card["purpose"], card["key_pointer"]) == (None, None)
    assert (card["address"], card["launched_at"], card["cpu_count"]) == (None, None, None)
    assert card["state"] == "running"
    assert _incarnations(db)[0]["started_at"] == NOW


def test_a103_a_denied_describe_leaves_the_adopt_exactly_as_before(home):
    db = home / "ops.db"
    _seed(db)
    _stub(_instance(), denied=("describe",))

    rc, out, err = _run(["adopt", AWS_ID, NAME], db)
    assert rc == 0
    assert err == ("note: live read skipped (denied by the stub): address, launch time"
                   " and CPU not recorded\n")
    assert out.splitlines() == _plain_lines()

    card = _card(db)
    assert (card["purpose"], card["key_pointer"], card["address"]) == (None, None, None)
    assert (card["state"], card["size_slug"]) == ("running", SIZE)
    assert _incarnations(db)[0]["started_at"] == NOW
    assert _counts(db) == (1, 1, 6)             # one whole card, no half write


def test_a103_a_describe_that_finds_nothing_leaves_the_adopt_exactly_as_before(home):
    db = home / "ops.db"
    _seed(db)
    _stub()                                     # registered, but the id is not there

    rc, out, err = _run(["adopt", AWS_ID, NAME], db)
    assert rc == 0
    assert err == ("note: live read skipped (instance not found): address, launch time"
                   " and CPU not recorded\n")
    assert out.splitlines() == _plain_lines()
    assert _counts(db) == (1, 1, 6)


# --- A104: DigitalOcean reports RAM and disk too ---------------------------------

def test_a104_digitalocean_records_ram_and_storage_and_the_launch_time(home):
    db = home / "ops.db"
    _seed(db, provider="digitalocean", provider_id=DO_ID)
    _stub(providers.Instance(provider="digitalocean", account=ACCOUNT, region=REGION,
                             provider_id=DO_ID, name="box", state="running",
                             address="203.0.113.7", launched_at=LAUNCHED,
                             cpu_count=2, ram_mb=2048, storage_gb=60),
          kind="digitalocean")

    rc, out, err = _run(["adopt", DO_ID, NAME], db)
    assert (rc, err) == (0, "")
    assert ("recorded  address=203.0.113.7 launched_at=%s cpu_count=2"
            " ram_mb=2048 storage_gb=60" % LAUNCHED) in out

    card = _card(db)
    assert (card["address"], card["launched_at"], card["cpu_count"], card["ram_mb"],
            card["storage_gb"]) == ("203.0.113.7", LAUNCHED, 2, 2048, 60)
    assert (card["purpose"], card["key_pointer"]) == (None, None)
    assert _incarnations(db)[0]["started_at"] == LAUNCHED


# --- live first, catalog second (OPS-30) -----------------------------------------

def _catalog(home, *, vcpu=2, ram_mb=8192, priced=True):
    entry = {"provider": "aws", "arch": "arm64", "vcpu": vcpu, "ram_mb": ram_mb,
             "disk_gb": None, "date": "2026-11-29", "prices": {}}
    if priced:
        entry["prices"] = {REGION: {"hour": 0.0864, "day": 2.0736, "stopped_day": None,
                                    "source": "AWS price list", "date": "2026-11-24"}}
    path = home / "ops" / "catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "specs": {SIZE: entry}}), encoding="utf-8")
    return path


def test_live_values_win_over_the_catalog_and_the_catalog_still_prices(home):
    db = home / "ops.db"
    _seed(db)
    _catalog(home)
    _stub(_instance(cpu_count=4, ram_mb=4096))

    rc, out, err = _run(["adopt", AWS_ID, NAME], db)
    assert (rc, err) == (0, "")
    card = _card(db)
    assert (card["cpu_count"], card["ram_mb"]) == (4, 4096)
    assert (card["running_rate"], card["rate_source"]) == (2.0736, "catalog")
    assert "missing  running_rate" not in out
    assert "missing  stopped_rate" in out      # the catalog has no stopped price


def test_the_catalog_fills_ram_when_the_cloud_does_not_report_it(home):
    db = home / "ops.db"
    _seed(db)
    _catalog(home)
    _stub(_instance(cpu_count=4, ram_mb=None))

    rc, out, err = _run(["adopt", AWS_ID, NAME], db)
    assert (rc, err) == (0, "")
    card = _card(db)
    assert (card["cpu_count"], card["ram_mb"]) == (4, 8192)


# --- the row, not the describe, owns state and size ------------------------------

def test_live_state_and_size_never_replace_the_synced_row(home):
    db = home / "ops.db"
    _seed(db)
    _stub(_instance(state="stopped", size_slug="m5.large"))

    rc, out, err = _run(["adopt", AWS_ID, NAME], db)
    assert (rc, err) == (0, "")
    card = _card(db)
    assert (card["state"], card["size_slug"]) == ("running", SIZE)


# --- dry run stays a dry run -----------------------------------------------------

def test_dry_run_with_live_facts_writes_nothing(home):
    db = home / "ops.db"
    _seed(db)
    _stub(_instance())
    before = db.read_bytes()

    rc, out, err = _run(["adopt", AWS_ID, NAME, "--dry-run"], db)
    assert (rc, err) == (0, "")
    assert ("(dry run) recorded  address=%s launched_at=%s cpu_count=2"
            % (ADDRESS, LAUNCHED)) in out
    assert db.read_bytes() == before
    assert _card(db) is None


# --- store: the incarnation starts when the instance launched --------------------

STAMP = LAUNCHED


def _seeded_store(tmp_path):
    con = store.connect(tmp_path / "ops.db")
    store.add_card(con, "box-one", {"type": "ec2", "account": ACCOUNT, "region": REGION},
                   now=SEEN)
    return con


def test_started_at_sets_the_first_incarnation_stamp(tmp_path):
    con = _seeded_store(tmp_path)
    try:
        store.observe_card(con, "box-one", {"state": "running"}, how="adopt i-1",
                           incarnation="i-1", started_at=STAMP, now=NOW)
        rows = store.get_incarnations(con, "box-one")
        assert (rows[0]["provider_id"], rows[0]["started_at"], rows[0]["ended_at"]) == (
            "i-1", STAMP, None)
    finally:
        con.close()


def test_started_at_sets_the_replacing_incarnation_stamp(tmp_path):
    con = _seeded_store(tmp_path)
    try:
        store.observe_card(con, "box-one", {"state": "running"}, how="adopt i-1",
                           incarnation="i-1", now=SEEN)
        store.observe_card(con, "box-one", {}, how="adopt i-2", incarnation="i-2",
                           started_at=STAMP, now=NOW)
        rows = store.get_incarnations(con, "box-one")
        assert [(row["provider_id"], row["started_at"]) for row in rows] == [
            ("i-1", SEEN), ("i-2", STAMP)]
        assert rows[0]["ended_at"] == NOW
    finally:
        con.close()


def test_started_at_none_keeps_todays_stamp(tmp_path):
    con = _seeded_store(tmp_path)
    try:
        store.observe_card(con, "box-one", {"state": "running"}, how="adopt i-1",
                           incarnation="i-1", started_at=None, now=NOW)
        assert store.get_incarnations(con, "box-one")[0]["started_at"] == NOW
    finally:
        con.close()
