"""OPS-34: the default scan set is `kevin`, and sync info counts only scanned scopes.

The stored `sync_run` rows are never rewritten: an account that a default sync would
not scan now (the DigitalOcean `default` rows from a one-off run, and the AWS
`default` profile the owner does not want scanned) cannot hold the fleet's sync age.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

import cli  # noqa: E402
import cloud  # noqa: E402
import store  # noqa: E402
import syncer  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
API_FILE = ROOT / "dashboard" / "plugin_api.py"
NOW = "2026-11-27T12:00:00Z"


def _page_api():
    """Load dashboard/plugin_api.py under a unique name, as the host would."""
    name = "ops_plugin_api_scanned_scopes"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _page_sync(con):
    return _page_api()._sync_summary(con, NOW)


def _card(db, name="box-one", *, kind="ec2", account="kevin", region="eu-west-1"):
    con = store.connect(db)
    try:
        store.add_card(con, name, {"type": kind, "account": account, "region": region,
                                   "purpose": "seed"}, now="2026-11-26T12:00:00Z")
        store.observe_card(con, name, {"state": "running"}, how="seed", incarnation="i-1",
                           now="2026-11-26T12:00:00Z")
    finally:
        con.close()


def _sync_run(db, account, region, at):
    con = store.connect(db)
    try:
        store.put_sync_run(con, account, region, proposal_id="p", calls=1, denied=0, now=at)
    finally:
        con.close()


def _run(db, argv):
    return cli.run(list(argv), db=db, now=NOW, tty=False, env={})


def _stored(db):
    """What the stored rows say: never rewritten by a read."""
    con = store.connect(db)
    try:
        rows = store.get_sync_runs(con)
    finally:
        con.close()
    return (len(rows), min(row["at"] for row in rows))


def test_aws_profiles_is_kevin_only(tmp_path):
    assert cloud.AWS_PROFILES == ("kevin",)
    con = store.connect(tmp_path / "ops.db")
    try:
        assert syncer.select_targets(con) == [syncer.Target("aws", "kevin")]
        assert syncer.scanned_accounts(con) == {"kevin"}
    finally:
        con.close()


def test_list_and_page_count_only_scanned_accounts(tmp_path):
    """A fresh `kevin` run and a stale `default` DO run: the default one is ignored."""
    db = tmp_path / "ops.db"
    _sync_run(db, "kevin", "eu-west-1", "2026-11-27T11:55:00Z")     # 5 min old
    _sync_run(db, "default", "sgp1", "2026-11-27T08:00:00Z")        # 4 h old, unscanned

    rc, out, err = _run(db, ["list"])
    assert (rc, err) == (0, "")
    assert "sync: oldest 5m ago" in out
    listed = json.loads(_run(db, ["list", "--json"])[1])
    assert listed["sync"]["oldest_age_s"] == 300
    assert listed["sync"]["scopes"] == 1

    con = store.connect(db)
    try:
        summary = _page_sync(con)
    finally:
        con.close()
    assert summary["last_sync_at"] == "2026-11-27T11:55:00Z"
    assert summary["age_s"] == 300
    assert [row["account"] for row in summary["accounts"]] == ["kevin"]


def test_a_default_droplet_card_scans_default_again(tmp_path):
    """The DO context of a droplet card is scanned, so its runs count once more."""
    db = tmp_path / "ops.db"
    _card(db, "do-box", kind="droplet", account="default", region="sgp1")
    _sync_run(db, "kevin", "eu-west-1", "2026-11-27T11:55:00Z")
    _sync_run(db, "default", "sgp1", "2026-11-27T08:00:00Z")

    rc, out, err = _run(db, ["list"])
    assert (rc, err) == (0, "")
    assert "sync: oldest 4h ago" in out
    listed = json.loads(_run(db, ["list", "--json"])[1])
    assert listed["sync"]["oldest_age_s"] == 4 * 3600
    assert listed["sync"]["scopes"] == 2

    con = store.connect(db)
    try:
        summary = _page_sync(con)
    finally:
        con.close()
    assert summary["age_s"] == 300                 # the page reports the newest run
    assert [row["account"] for row in summary["accounts"]] == ["default", "kevin"]


def test_only_unscanned_runs_reads_as_never_synced(tmp_path):
    db = tmp_path / "ops.db"
    _card(db)
    bare = tmp_path / "bare.db"
    _card(bare)
    _sync_run(db, "default", "sgp1", "2026-11-27T08:00:00Z")

    assert _run(db, ["list"]) == _run(bare, ["list"])
    assert "sync" not in json.loads(_run(db, ["list", "--json"])[1])

    con = store.connect(db)
    try:
        assert _page_sync(con) is None
    finally:
        con.close()


def test_sync_run_rows_are_not_rewritten(tmp_path):
    db = tmp_path / "ops.db"
    _sync_run(db, "kevin", "eu-west-1", "2026-11-27T11:55:00Z")
    _sync_run(db, "default", "sgp1", "2026-11-27T08:00:00Z")
    before = _stored(db)

    _run(db, ["list"])
    _run(db, ["list", "--json"])
    con = store.connect(db)
    try:
        _page_sync(con)
    finally:
        con.close()

    assert _stored(db) == before == (2, "2026-11-27T08:00:00Z")
