"""Live bitrate and uptime on the sources (v0.0.19) and targets (v0.0.21) lists."""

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


def test_no_live_column_on_channels(admin_client, account):
    assert ">Live</th>" not in admin_client.get("/channels").get_data(as_text=True)


# ---- targets ---------------------------------------------------------------------


def tgt(zen_id):
    return db.session.query(ZenObject).filter_by(kind="target", zen_id=zen_id).one()


# Trimmed from real GET /targets/srt/{id} replies (2026-12-10).
def target_status(up_time, net_bitrate, send_errors=0):
    return {
        "active_broadcaster": {"id": 20885, "name": "zixi005-mse"},
        "ip": "52.204.165.61" if up_time else "",
        "stats": {"net_bitrate": net_bitrate, "send_errors": send_errors},
        "up_time": up_time,
    }


def test_sync_stores_target_live_state(app, account, zen):
    zen.targets["srt"][0]["status"] = target_status(128020, 10066141, 1744)
    zen.targets["push"][0]["status"] = target_status(0, 0)
    sync_account(account)
    on, off = tgt(100), tgt(101)
    assert on.live_online is True and on.live_bitrate == 10066141
    assert 128010 <= on.live_up_seconds <= 128030
    assert off.live_online is False and off.live_bitrate == 0 and off.live_up_seconds is None


def test_target_without_status_has_no_live_state(app, account, zen):
    sync_account(account)
    t = tgt(100)
    assert t.live_online is None and t.live_bitrate is None and t.live_up_since is None


def test_targets_list_shows_live_column(admin_client, account, zen):
    zen.targets["srt"][0]["status"] = target_status(2039, 16570240)
    zen.targets["push"][0]["status"] = target_status(0, 0)
    sync_account(account)
    html = admin_client.get("/targets").get_data(as_text=True)
    assert ">Live</th>" in html and f'id="live-{tgt(100).id}"' in html
    assert "16.6 Mb/s" in html and "up 33 min" in html and "Offline" in html


def test_target_poll_refreshes_the_live_cell(admin_client, account, zen):
    zen.targets["srt"][0]["status"] = target_status(30, 2_000_000)
    account.last_synced_at = None  # due for a sync
    db.session.commit()
    html = admin_client.get(f"/objects/poll/target/{account.id}").get_data(as_text=True)
    assert f'id="live-{tgt(100).id}" hx-swap-oob="true"' in html and "2.00 Mb/s" in html


def test_channel_page_lists_its_targets_with_live_cells(admin_client, account, zen):
    zen.targets["srt"][0]["status"] = target_status(60, 5_000_000)
    sync_account(account)
    ch = db.session.query(ZenObject).filter_by(kind="channel", zen_id=10).one()
    html = admin_client.get(f"/objects/{ch.id}").get_data(as_text=True)
    assert "5.00 Mb/s" in html


def test_poll_refreshes_the_live_cell(admin_client, account, zen):
    zen.sources[0]["status"] = {"online": True, "bitrate": 2000, "up_time": 30}
    account.last_synced_at = None  # due for a sync
    db.session.commit()
    html = admin_client.get(f"/objects/poll/source/{account.id}").get_data(as_text=True)
    s = src(1)
    assert f'id="live-{s.id}" hx-swap-oob="true"' in html and "2.00 Mb/s" in html


def test_sync_reads_status_per_enabled_target(app, account, zen):
    zen.targets["srt"][0]["status"] = target_status(60, 5_000_000)
    zen.targets["push"][0].update(is_enabled=0, status=target_status(60, 1))
    zen.calls.clear()
    sync_account(account)
    gets = [path for method, path, _ in zen.calls if method == "GET"]
    assert "/targets/srt/100" in gets and "/targets/push/101" not in gets
    assert tgt(100).live_bitrate == 5_000_000 and tgt(101).live_bitrate is None


def test_a_failing_target_get_does_not_stop_the_sync(app, account, zen):
    zen.targets["srt"][0]["status"] = target_status(60, 5_000_000)
    zen.targets["push"][0]["status"] = target_status(60, 7_000_000)
    zen.fail[("GET", "/targets/srt/100")] = (500, "Boom")
    result = sync_account(account)
    assert result.ok and tgt(100).live_bitrate is None and tgt(101).live_bitrate == 7_000_000
