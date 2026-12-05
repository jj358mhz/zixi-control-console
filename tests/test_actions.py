"""Enable / disable / mute / refresh / assign, through the routes."""

from __future__ import annotations

from app.models import AuditEvent, ZenObject, db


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
    method, path, body = zen.calls[-1]
    assert path == "/targets/assignToChannel"
    assert body == {"passthrough_channel_id": 12, "srt_targets": [100], "zixi_push": [101]}
    db.session.refresh(t1)
    assert t1.relations["channel"]["id"] == 12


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
