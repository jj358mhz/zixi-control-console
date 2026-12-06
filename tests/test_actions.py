"""Enable / disable / mute / refresh / assign, through the routes."""

from __future__ import annotations

from app.models import AuditEvent, ZenObject, db
from tests.fake_zen import FakeResponse


def obj(kind, zen_id):
    return db.session.query(ZenObject).filter_by(kind=kind, zen_id=zen_id).one()


def test_disable_target_puts_and_updates_row(admin_client, account, zen):
    t = obj("target", 100)
    resp = admin_client.post(f"/objects/{t.id}/action", data={"action": "disable"})
    assert resp.status_code == 200
    assert ("PUT", "/targets/srt/100", {"is_enabled": False}) in zen.calls
    db.session.refresh(t)
    assert t.is_enabled is False
    assert t.status == "disabled"
    html = resp.get_data(as_text=True)
    assert f'id="status-{t.id}" hx-swap-oob="true"' in html
    assert "Disabled." in html
    # Enable is the next button
    assert '"action": "enable"' in html
    event = db.session.query(AuditEvent).one()
    assert event.action == "disable" and event.status_code == 200 and not event.dry_run


def test_mute_channel_uses_channel_path(admin_client, account, zen):
    c = obj("channel", 11)
    admin_client.post(f"/objects/{c.id}/action", data={"action": "mute"})
    assert ("PUT", "/channels/transcoded/11", {"muted": True}) in zen.calls
    db.session.refresh(c)
    assert c.muted


def test_dry_run_sends_nothing(admin_client, account, zen):
    s = obj("source", 1)
    before = len(zen.calls)
    resp = admin_client.post(f"/objects/{s.id}/action", data={"action": "disable", "dry_run": "1"})
    assert len(zen.calls) == before
    assert "Dry run" in resp.get_data(as_text=True)
    db.session.refresh(s)
    assert s.is_enabled
    assert db.session.query(AuditEvent).one().dry_run


def test_failed_action_shows_error_and_audits(admin_client, account, zen):
    s = obj("source", 1)
    zen.fail[("PUT", "/sources/1")] = (400, "Source is locked")
    resp = admin_client.post(f"/objects/{s.id}/action", data={"action": "disable"})
    html = resp.get_data(as_text=True)
    assert "Source is locked" in html and "HTTP 400" in html
    event = db.session.query(AuditEvent).one()
    assert event.status_code == 400 and not event.ok


def test_unknown_action_400(admin_client, account):
    s = obj("source", 1)
    assert (
        admin_client.post(f"/objects/{s.id}/action", data={"action": "delete"}).status_code == 400
    )


def test_refresh_reads_object(admin_client, account, zen):
    s = obj("source", 2)
    zen.sources[1]["generalStatus"] = "good"
    zen.sources[1]["activeStates"] = []
    admin_client.post(f"/objects/{s.id}/refresh")
    db.session.refresh(s)
    assert s.status == "good" and s.alerts == []


def test_refresh_gone_object_marks_inactive(admin_client, account, zen):
    s = obj("source", 2)
    zen.sources.pop()
    resp = admin_client.post(f"/objects/{s.id}/refresh")
    assert "No longer in ZEN Master" in resp.get_data(as_text=True)
    db.session.refresh(s)
    assert not s.is_active


def test_assign_targets(admin_client, account, zen):
    zen.channels["delivery"].append(
        {"id": 12, "name": "backup", "generalStatus": "good", "is_enabled": 1}
    )
    from app.zen.sync import sync_account

    sync_account(account)
    t1, t2 = obj("target", 100), obj("target", 101)
    ch = db.session.query(ZenObject).filter_by(kind="channel", zen_id=12).one()
    resp = admin_client.post(
        "/targets/assign", data={"channel_id": ch.id, "target_ids": [t1.id, t2.id]}
    )
    assert resp.status_code == 302
    body = next(c[2] for c in zen.calls if c[1] == "/targets/assignToChannel")
    assert body == {"passthrough_channel_id": 12, "srt_targets": [100], "zixi_push": [101]}
    # Each target is re-read afterwards to confirm.
    assert ("GET", "/targets/srt/100", None) in zen.calls
    db.session.refresh(t1)
    assert t1.relations["channel"]["id"] == 12
    page = admin_client.get("/targets").get_data(as_text=True)
    assert "Assigned 2 target(s) to backup." in page


def _second_channel(account, zen):
    from app.zen.sync import sync_account

    zen.channels["delivery"].append(
        {"id": 12, "name": "backup", "generalStatus": "good", "is_enabled": 1}
    )
    sync_account(account)
    return db.session.query(ZenObject).filter_by(kind="channel", zen_id=12).one()


def test_assign_reports_targets_zen_refused(admin_client, account, zen):
    """ZEN Master answers 200 with a per-target failure; the console must say so."""
    ch = _second_channel(account, zen)
    t1, t2 = obj("target", 100), obj("target", 101)
    zen.assign_refuse[100] = "Target is in use by another channel's failover group"
    admin_client.post("/targets/assign", data={"channel_id": ch.id, "target_ids": [t1.id, t2.id]})
    page = admin_client.get("/targets").get_data(as_text=True)
    assert "Assigned 1 of 2 to backup." in page
    assert "srt-cdn: Target is in use by another channel" in page
    db.session.refresh(t1)
    db.session.refresh(t2)
    assert t1.relations["channel"]["id"] == 10  # unchanged, as in ZEN Master
    assert t2.relations["channel"]["id"] == 12
    events = {e.zen_object_id: e for e in db.session.query(AuditEvent)}
    assert not events[t1.id].ok and "in use by another channel" in events[t1.id].response_snippet
    assert events[t2.id].ok


def test_assign_that_silently_does_nothing_is_caught(admin_client, account, zen, monkeypatch):
    ch = _second_channel(account, zen)
    t = obj("target", 100)
    original = zen.handle

    def no_op(method, url, params=None, json=None, headers=None):
        if url.endswith("/targets/assignToChannel"):
            zen.calls.append((method, "/targets/assignToChannel", json))
            return FakeResponse(200, {"success": True, "result": {}})
        return original(method, url, params=params, json=json, headers=headers)

    monkeypatch.setattr(zen, "handle", no_op)
    admin_client.post("/targets/assign", data={"channel_id": ch.id, "target_ids": [t.id]})
    page = admin_client.get("/targets").get_data(as_text=True)
    assert "Not assigned." in page and "isn&#39;t on the channel" in page
    db.session.refresh(t)
    assert t.relations["channel"]["id"] == 10


def test_assign_refuses_http_target(admin_client, account, zen):
    t = obj("target", 102)
    ch = obj("channel", 10)
    before = len(zen.calls)
    admin_client.post("/targets/assign", data={"channel_id": ch.id, "target_ids": [t.id]})
    assert len(zen.calls) == before


def test_assign_refuses_non_passthrough_channel(admin_client, account, zen):
    t = obj("target", 100)
    ch = obj("channel", 11)
    before = len(zen.calls)
    resp = admin_client.post(
        "/targets/assign", data={"channel_id": ch.id, "target_ids": [t.id]}, follow_redirects=True
    )
    assert len(zen.calls) == before
    assert "Pass-Through" in resp.get_data(as_text=True)


def test_preview_proxied(admin_client, account, zen):
    s = obj("source", 1)
    resp = admin_client.get(f"/objects/{s.id}/preview.jpg")
    assert resp.status_code == 200
    assert resp.mimetype == "image/jpeg"
    assert resp.data == zen.preview


def test_poll_returns_cells_and_change_flag(admin_client, account):
    from app.models import User
    from app.objects.routes import section_sig
    from app.objects.service import objects_query

    html = admin_client.get(f"/objects/poll/source/{account.id}?sig=stale").get_data(as_text=True)
    assert 'id="status-' in html and "hx-swap-oob" in html
    changed = f'id="changed-{account.id}" class="section-changed" hx-swap-oob="true"'
    assert changed + ">" in html  # shown

    admin = db.session.query(User).filter_by(email="test@example.com").one()
    sig = section_sig(objects_query(admin, "source").all())
    html = admin_client.get(f"/objects/poll/source/{account.id}?sig={sig}").get_data(as_text=True)
    assert changed + " hidden>" in html


# ---- timed mute -----------------------------------------------------------------


def test_mute_for_a_duration_sends_muted_until(admin_client, account, zen):
    from datetime import UTC, datetime, timedelta

    t = obj("target", 100)
    before = datetime.now(UTC)
    resp = admin_client.post(f"/objects/{t.id}/action", data={"action": "mute", "minutes": "60"})
    method, path, body = zen.calls[-1]
    assert (method, path) == ("PUT", "/targets/srt/100")
    assert body["muted"] is True
    sent = datetime.fromisoformat(body["muted_until"].replace("Z", "+00:00"))
    assert timedelta(minutes=59) < sent - before < timedelta(minutes=61)
    assert body["muted_until"].endswith(".000Z")

    db.session.refresh(t)
    assert t.muted and abs(t.muted_until_utc - sent) < timedelta(seconds=1)
    html = resp.get_data(as_text=True)
    assert "Muted for 1 hour." in html
    assert "data-local-time" in html
    assert "in 59m" in html or "in 1h" in html
    # Muted now, so the button offers Unmute and no timed-mute menu.
    assert '"action": "unmute"' in html and "mute-menu" not in html
    assert db.session.query(AuditEvent).one().action.startswith("mute until ")


def test_mute_until_a_time(admin_client, account, zen):
    from datetime import UTC, datetime, timedelta

    c = obj("channel", 10)
    end = (datetime.now(UTC) + timedelta(hours=3)).replace(microsecond=0)
    resp = admin_client.post(
        f"/objects/{c.id}/action",
        data={"action": "mute", "until": end.isoformat().replace("+00:00", "Z")},
    )
    assert zen.calls[-1][2] == {
        "muted": True,
        "muted_until": end.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    }
    assert f"Muted until {end:%Y-%m-%d %H:%M} UTC." in resp.get_data(as_text=True)
    db.session.refresh(c)
    assert c.muted_until_utc == end


def test_bad_mute_times_are_refused_without_a_call(admin_client, account, zen):
    from datetime import UTC, datetime, timedelta

    t = obj("target", 100)
    before = len(zen.calls)
    cases = {
        "minutes=7": ({"minutes": "7"}, "Pick one of the listed mute times."),
        "unreadable": ({"until": "tomorrow-ish"}, "read that date and time."),
        "past": (
            {"until": (datetime.now(UTC) - timedelta(hours=1)).isoformat()},
            "Pick a time in the future.",
        ),
        "too far": (
            {"until": (datetime.now(UTC) + timedelta(days=45)).isoformat()},
            "30 days at most",
        ),
    }
    for data, message in cases.values():
        resp = admin_client.post(f"/objects/{t.id}/action", data={"action": "mute", **data})
        assert message in resp.get_data(as_text=True)
    assert len(zen.calls) == before
    db.session.refresh(t)
    assert not t.muted
    assert db.session.query(AuditEvent).count() == 0


def test_unmute_clears_the_end_time(admin_client, account, zen):
    t = obj("target", 100)
    admin_client.post(f"/objects/{t.id}/action", data={"action": "mute", "minutes": "15"})
    db.session.refresh(t)
    assert t.muted_until is not None
    admin_client.post(f"/objects/{t.id}/action", data={"action": "unmute"})
    assert zen.calls[-1][2] == {"muted": False}
    db.session.refresh(t)
    assert not t.muted and t.muted_until is None


def test_timed_mute_dry_run(admin_client, account, zen):
    t = obj("target", 100)
    before = len(zen.calls)
    resp = admin_client.post(
        f"/objects/{t.id}/action", data={"action": "mute", "minutes": "240", "dry_run": "1"}
    )
    assert len(zen.calls) == before
    assert "Dry run: would have muted it for 4 hours." in resp.get_data(as_text=True)


def test_sync_reads_muted_until(admin_client, account, zen):
    from datetime import UTC, datetime

    from app.zen.sync import sync_account

    zen.targets["srt"][0].update(muted=1, active_mute=True, muted_until="2026-12-31T18:00:00.000Z")
    zen.sources[0].update(muted=1, active_mute=False, muted_until="2026-01-01T00:00:00.000Z")
    sync_account(account)
    t, s = obj("target", 100), obj("source", 1)
    assert t.muted and t.muted_until_utc == datetime(2026, 12, 31, 18, tzinfo=UTC)
    # Expired: ZEN Master reports it unmuted, so the old end is dropped.
    assert not s.muted and s.muted_until is None


def test_unmuted_objects_offer_the_timed_mute_menu(admin_client, account):
    html = admin_client.get("/targets").get_data(as_text=True)
    assert 'class="mute-menu"' in html
    assert '"minutes": "60"' in html and "1 hour" in html
    assert 'id="batch-mute-for"' in html
