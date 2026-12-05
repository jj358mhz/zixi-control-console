"""Syncing an account into zen_objects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models import ZenObject, db
from app.zen.catalog import normalize_status, subtype_label
from app.zen.sync import sync_account, sync_if_stale
from tests.fake_zen import source


def objs(kind=None):
    q = db.session.query(ZenObject).filter_by(is_active=True)
    if kind:
        q = q.filter_by(kind=kind)
    return {(o.kind, o.subtype, o.zen_id): o for o in q}


def test_sync_stores_every_kind(account):
    got = objs()
    assert ("source", "", 1) in got
    assert ("channel", "passthrough", 10) in got
    # adaptive list + is_transcoding → transcoded path
    assert ("channel", "transcoded", 11) in got
    assert ("target", "srt", 100) in got
    assert ("target", "push", 101) in got
    # publishing_target list key → http path
    assert ("target", "http", 102) in got
    assert account.last_sync_error is None


def test_sync_normalizes_fields(account):
    got = objs()
    bad = got[("source", "", 2)]
    assert bad.status == "bad"
    assert bad.alerts[0]["short_message"] == "No input"
    assert bad.type_label == "srt"
    assert got[("target", "srt", 100)].relations["channel"] == {
        "subtypes": ["passthrough"],
        "id": 10,
    }
    assert got[("target", "http", 102)].relations["channel"]["subtypes"] == [
        "adaptive",
        "transcoded",
    ]
    assert got[("channel", "passthrough", 10)].relations["source_ids"] == [1]


def test_sync_marks_removed_and_readds(account, zen):
    zen.sources = zen.sources[:1]
    result = sync_account(account)
    assert result.removed == 1
    assert ("source", "", 2) not in objs()
    zen.sources.append(source(2, "cam-2"))
    result = sync_account(account)
    assert result.added == 1
    assert ("source", "", 2) in objs()


def test_sync_failure_keeps_objects(account, zen):
    zen.fail[("GET", "/targets")] = (500, "down")
    result = sync_account(account)
    assert not result.ok
    assert "down" in account.last_sync_error
    assert len(objs("target")) == 3  # untouched


def test_sync_if_stale_throttles(account, zen):
    calls = len(zen.calls)
    assert sync_if_stale(account, 60) is None
    assert len(zen.calls) == calls
    account.last_synced_at = datetime.now(UTC) - timedelta(seconds=120)
    db.session.commit()
    assert sync_if_stale(account, 60) is not None


def test_paused_account_not_synced(account):
    account.is_paused = True
    account.last_synced_at = None
    assert sync_if_stale(account, 0) is None


def test_normalize_status():
    assert normalize_status("good", True) == "good"
    assert normalize_status("GOOD", True) == "good"
    assert normalize_status("error", True) == "bad"
    assert normalize_status("good", False) == "disabled"
    assert normalize_status(None, True) == "unknown"


def test_subtype_labels():
    assert subtype_label("target", "udp_rtp") == "UDP/RTP"
    assert subtype_label("channel", "passthrough") == "Pass-Through"
    assert subtype_label("source", "zixi_push") == "Zixi Push"
    assert subtype_label("source", "srt_pull") == "SRT Pull"
    assert subtype_label("source", "broadcaster") == "Broadcaster"
