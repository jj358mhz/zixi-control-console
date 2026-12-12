"""Router by target (v0.0.32): outputs (targets) moved between feed channels."""

from __future__ import annotations

import pytest

from app.models import AuditEvent, RouteLock, ZenObject, db
from app.zen.sync import sync_account
from tests.conftest import login
from tests.fake_zen import channel, source


@pytest.fixture
def feeds(account, zen):
    """A second feed: CBS-IN → CBS-CHANNEL, beside main-out (cam-1)."""
    zen.sources.append(source(3, "CBS-IN"))
    zen.channels["delivery"].append(channel(12, "CBS-CHANNEL", source_id=3))
    sync_account(account)


def obj(kind, zen_id):
    return db.session.query(ZenObject).filter_by(kind=kind, zen_id=zen_id).one()


def test_page_lists_outputs_with_their_feed(admin_client, feeds):
    html = admin_client.get("/router/targets").get_data(as_text=True)
    assert "By target" in html and "srt-cdn" in html and "push-partner" in html
    assert "hls-out" not in html  # on an adaptive channel: not this router's
    assert "main-out" in html and "← cam-1" in html
    assert 'title="CBS-CHANNEL ← CBS-IN"' in html  # a preset choice, its source on hover
    assert "By channel" in admin_client.get("/router").get_data(as_text=True)


def test_take_moves_the_target_and_is_audited(admin_client, feeds, zen):
    t, cbs = obj("target", 100), obj("channel", 12)
    resp = admin_client.post(f"/router/targets/{t.id}/take", data={"channel_id": cbs.id})
    assert resp.status_code == 200 and "On CBS-CHANNEL" in resp.get_data(as_text=True)
    body = next(c[2] for c in zen.calls if c[1] == "/targets/assignToChannel")
    assert body["passthrough_channel_id"] == 12 and body["srt_targets"] == [100]
    ev = db.session.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
    assert ev.action == "assign → CBS-CHANNEL" and not ev.dry_run
    assert "CBS-CHANNEL" in admin_client.get("/router/targets").get_data(as_text=True)


def test_dry_run_and_same_channel(admin_client, feeds, zen):
    t, cbs, main = obj("target", 100), obj("channel", 12), obj("channel", 10)
    html = admin_client.post(
        f"/router/targets/{t.id}/take", data={"channel_id": cbs.id, "dry_run": "1"}
    ).get_data(as_text=True)
    assert "Dry run" in html and not any(c[1] == "/targets/assignToChannel" for c in zen.calls)
    html = admin_client.post(f"/router/targets/{t.id}/take", data={"channel_id": main.id})
    assert "Already on main-out" in html.get_data(as_text=True)


def test_lock_blocks_takes_and_only_owner_or_admin_unlocks(client, feeds, zen, make_user):
    t, cbs = obj("target", 100), obj("channel", 12)
    op = make_user("op@example.com", "operator-pass-1", accounts=[t.account])
    login(client, "op@example.com", "operator-pass-1")
    client.post(f"/router/targets/{t.id}/lock")
    assert db.session.query(RouteLock).filter_by(channel_id=t.id, user_id=op.id).one()
    html = client.post(f"/router/targets/{t.id}/take", data={"channel_id": cbs.id})
    assert "Locked by op@example.com" in html.get_data(as_text=True)
    assert not any(c[1] == "/targets/assignToChannel" for c in zen.calls)
    client.post(f"/router/targets/{t.id}/lock", data={"unlock": "1"})
    assert db.session.query(RouteLock).filter_by(channel_id=t.id).first() is None


def test_zen_refusal_is_shown(admin_client, feeds, zen):
    t, cbs = obj("target", 100), obj("channel", 12)
    zen.assign_refuse[100] = "Reassignment protection is on"
    html = admin_client.post(f"/router/targets/{t.id}/take", data={"channel_id": cbs.id})
    assert "Reassignment protection is on" in html.get_data(as_text=True)


def test_access_and_bad_requests(client, feeds, make_user):
    t, cbs, src = obj("target", 100), obj("channel", 12), obj("source", 3)
    make_user("op@example.com", "operator-pass-1", accounts=[])
    login(client, "op@example.com", "operator-pass-1")
    assert (
        client.post(f"/router/targets/{t.id}/take", data={"channel_id": cbs.id}).status_code == 404
    )
    assert "srt-cdn" not in client.get("/router/targets").get_data(as_text=True)
    client.post("/auth/logout")
    login(client)
    assert (
        client.post(f"/router/targets/{t.id}/take", data={"channel_id": src.id}).status_code == 400
    )
    assert (
        client.post(f"/router/targets/{src.id}/take", data={"channel_id": cbs.id}).status_code
        == 404
    )


def test_poll_returns_out_of_band_cells(admin_client, feeds):
    t = obj("target", 100)
    html = admin_client.get(f"/router/targets/poll/{t.account_id}").get_data(as_text=True)
    assert f'id="out-current-{t.id}"' in html and 'hx-swap-oob="true"' in html
