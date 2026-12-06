"""Pages render, and users only see their accounts."""

from __future__ import annotations

from app.models import ZenObject, db
from tests.conftest import login


def test_health(client):
    assert client.get("/health").get_json() == {"status": "ok"}


def test_pages_need_login(client):
    for path in ("/", "/sources", "/channels", "/targets", "/history"):
        assert client.get(path).status_code == 302


def test_list_pages_render(admin_client, account):
    html = admin_client.get("/sources").get_data(as_text=True)
    assert "cam-1" in html and "cam-2" in html and "No input" in html
    html = admin_client.get("/channels").get_data(as_text=True)
    assert "main-out" in html and "Pass-Through" in html and "Transcoded" in html
    html = admin_client.get("/targets").get_data(as_text=True)
    assert "srt-cdn" in html and "HTTP Publishing" in html
    assert "Assign to channel" in html
    # Target row links to its channel
    assert "main-out" in html


def test_overview_counts_and_problems(admin_client, account):
    html = admin_client.get("/").get_data(as_text=True)
    assert "Prod" in html
    assert "Needs attention" in html
    assert "cam-2" in html  # bad source
    assert "push-partner" in html  # warning target
    assert "cam-1" not in html


def test_detail_pages(admin_client, account):
    for o in db.session.query(ZenObject):
        resp = admin_client.get(f"/objects/{o.id}")
        assert resp.status_code == 200, o
    ch = db.session.query(ZenObject).filter_by(kind="channel", zen_id=10).one()
    html = admin_client.get(f"/objects/{ch.id}").get_data(as_text=True)
    assert "srt-cdn" in html and "push-partner" in html and "cam-1" in html


def test_user_without_account_sees_nothing(client, account, make_user):
    make_user()
    login(client, "op@example.com", "operator-pass-1")
    html = client.get("/sources").get_data(as_text=True)
    assert "cam-1" not in html
    o = db.session.query(ZenObject).first()
    assert client.get(f"/objects/{o.id}").status_code == 404
    assert client.post(f"/objects/{o.id}/action", data={"action": "disable"}).status_code == 404
    assert client.get("/admin/accounts").status_code == 403


def test_user_with_account_can_act(client, account, make_user, zen):
    make_user(accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    assert "cam-1" in client.get("/sources").get_data(as_text=True)
    o = db.session.query(ZenObject).filter_by(kind="source", zen_id=1).one()
    client.post(f"/objects/{o.id}/action", data={"action": "mute"})
    assert ("PUT", "/sources/1", {"muted": True}) in zen.calls


def test_paused_account_hidden(admin_client, account):
    account.is_paused = True
    db.session.commit()
    assert "cam-1" not in admin_client.get("/sources").get_data(as_text=True)


def test_history_and_audit(admin_client, account):
    o = db.session.query(ZenObject).filter_by(kind="source", zen_id=1).one()
    admin_client.post(f"/objects/{o.id}/action", data={"action": "mute"})
    assert "cam-1" in admin_client.get("/history").get_data(as_text=True)
    html = admin_client.get("/admin/audit").get_data(as_text=True)
    assert "cam-1" in html and "test@example.com" in html
    assert admin_client.get("/admin/audit?tab=admin").status_code == 200


def test_static_urls_carry_the_version(admin_client, account):
    from app import APP_VERSION

    html = admin_client.get("/sources").get_data(as_text=True)
    assert f"css/app.css?v={APP_VERSION}" in html
    assert f"js/objects.js?v={APP_VERSION}" in html


# ---- raw JSON -----------------------------------------------------------------


def test_raw_json_is_live_and_masks_secrets(admin_client, account, zen):
    from app.models import ZenObject, db

    zen.targets["srt"][0].update(
        password="hunter2",
        mediaconnect_flow_id=None,
        nested={"srt_passphrase": "s3cret", "port": 9000},
        name="srt-cdn-renamed",
    )
    t = db.session.query(ZenObject).filter_by(kind="target", zen_id=100).one()
    page = admin_client.get(f"/objects/{t.id}").get_data(as_text=True)
    assert "Raw JSON from ZEN Master" in page and f"/objects/{t.id}/raw" in page

    html = admin_client.get(f"/objects/{t.id}/raw").get_data(as_text=True)
    assert "hunter2" not in html and "s3cret" not in html
    assert "&#34;password&#34;: &#34;••••••&#34;" in html
    assert "&#34;port&#34;: 9000" in html and "mediaconnect_flow_id" in html
    db.session.refresh(t)
    assert t.name == "srt-cdn-renamed"  # the read refreshes the console's copy


def test_raw_json_error_is_shown(admin_client, account, zen):
    from app.models import ZenObject, db

    t = db.session.query(ZenObject).filter_by(kind="target", zen_id=100).one()
    zen.fail[("GET", "/targets/srt/100")] = (500, "Boom")
    assert "Boom" in admin_client.get(f"/objects/{t.id}/raw").get_data(as_text=True)
