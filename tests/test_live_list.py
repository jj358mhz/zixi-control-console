"""Live bitrate and uptime on the sources list (v0.0.19)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models import ZenObject, db
from app.zen.sync import sync_account


def src(zen_id=1):
    return db.session.query(ZenObject).filter_by(kind="source", zen_id=zen_id).one()


def test_sync_stores_live_state(app, account, zen):
    zen.sources[0]["status"] = {"online": True, "bitrate": 30523.625, "up_time": 3600}
    zen.sources[1]["status"] = {"online": False, "tr101": {"bitrate": 0}}
    sync_account(account)
    on, off = src(1), src(2)
    assert on.live_online is True and on.live_bitrate == 30523625.0
    assert 3590 <= on.live_up_seconds <= 3610
    assert off.live_online is False and off.live_up_seconds is None


def test_tr101_bitrate_wins_and_missing_status_clears(app, account, zen):
    zen.sources[0]["status"] = {"online": True, "bitrate": 1, "tr101": {"bitrate": 5_000_000}}
    sync_account(account)
    assert src(1).live_bitrate == 5_000_000
    del zen.sources[0]["status"]
    sync_account(account)
    s = src(1)
    assert s.live_online is None and s.live_bitrate is None and s.live_up_since is None


def test_sources_list_shows_live_column(admin_client, account, zen):
    s = src(1)
    s.live_online, s.live_bitrate = True, 30_523_625
    s.live_up_since = datetime.now(UTC) - timedelta(hours=8, minutes=11, seconds=5)
    off = src(2)
    off.live_online = False
    db.session.commit()
    html = admin_client.get("/sources").get_data(as_text=True)
    assert ">Live</th>" in html and 'id="live-' in html
    assert "30.5 Mb/s" in html and "up 8 h 11 min" in html and "Offline" in html


def test_live_column_is_for_sources_only(admin_client, account):
    assert ">Live</th>" not in admin_client.get("/channels").get_data(as_text=True)
    assert ">Live</th>" not in admin_client.get("/targets").get_data(as_text=True)


def test_poll_refreshes_the_live_cell(admin_client, account, zen):
    zen.sources[0]["status"] = {"online": True, "bitrate": 2000, "up_time": 30}
    account.last_synced_at = None  # due for a sync
    db.session.commit()
    html = admin_client.get(f"/objects/poll/source/{account.id}").get_data(as_text=True)
    s = src(1)
    assert f'id="live-{s.id}" hx-swap-oob="true"' in html and "2.00 Mb/s" in html
