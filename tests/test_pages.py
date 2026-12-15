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


# ---- play in VLC ----------------------------------------------------------------

TOKEN_URL = "zixi://__s:SeCrEtToKeN.abc+def@54.1.2.3:2077/cam-1-xyz"
PRIVATE_URL = "zixi://__s:SeCrEtToKeN.abc+def@10.0.0.5:2077/cam-1-xyz"


def _source(n=1):
    from app.models import ZenObject, db

    return db.session.query(ZenObject).filter_by(kind="source", zen_id=n).one()


def test_play_link_is_read_live_and_audited_without_token(admin_client, account, zen):
    from app.models import AuditEvent, db

    zen.sources[0].update(view_url=TOKEN_URL, view_url_private=PRIVATE_URL)
    s = _source()
    page = admin_client.get(f"/objects/{s.id}").get_data(as_text=True)
    assert "Play in VLC" in page and f"/objects/{s.id}/play" in page
    assert "SeCrEtToKeN" not in page

    assert admin_client.post(f"/objects/{s.id}/play").get_json() == {"url": TOKEN_URL}
    resp = admin_client.post(f"/objects/{s.id}/play", data={"private": "1"})
    assert resp.get_json() == {"url": PRIVATE_URL}

    events = db.session.query(AuditEvent).order_by(AuditEvent.id).all()[-2:]
    assert [e.action for e in events] == ["play link", "play link (private IP)"]
    assert all("SeCrEtToKeN" not in e.response_snippet for e in events)
    assert "zixi://__s:••••••@54.1.2.3:2077/cam-1-xyz" in events[0].response_snippet


def test_play_link_missing_or_failing(admin_client, account, zen):
    s = _source()
    resp = admin_client.post(f"/objects/{s.id}/play")
    assert resp.status_code == 502 and "no play link" in resp.get_json()["error"]
    zen.fail[("GET", "/sources/1")] = (500, "Down")
    assert admin_client.post(f"/objects/{s.id}/play").get_json()["error"] == "Down"


def test_play_is_for_sources_only(admin_client, account, zen):
    from app.models import ZenObject, db

    t = db.session.query(ZenObject).filter_by(kind="target", zen_id=100).one()
    assert admin_client.post(f"/objects/{t.id}/play").status_code == 404
    assert "Play in VLC" not in admin_client.get(f"/objects/{t.id}").get_data(as_text=True)


def test_play_needs_account_access(client, account, zen, make_user):
    from tests.conftest import login

    zen.sources[0]["view_url"] = TOKEN_URL
    make_user()
    login(client, "op@example.com", "operator-pass-1")
    assert client.post(f"/objects/{_source().id}/play").status_code == 404
    assert not any(c[1].endswith("/sources/1") for c in zen.calls if c[0] == "GET")


def test_tokens_are_masked_in_raw_json_and_action_audits(admin_client, account, zen):
    from app.models import AuditEvent, db

    zen.sources[0].update(view_url=TOKEN_URL, password="hunter2")
    s = _source()
    raw = admin_client.get(f"/objects/{s.id}/raw").get_data(as_text=True)
    assert "SeCrEtToKeN" not in raw and "__s:••••••@54.1.2.3" in raw

    # An ordinary action's audit used to keep ZEN Master's reply as-is.
    admin_client.post(f"/objects/{s.id}/action", data={"action": "mute"})
    e = db.session.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
    assert e.action.startswith("mute")
    assert "SeCrEtToKeN" not in (e.response_snippet or "")
    assert "hunter2" not in (e.response_snippet or "")


def test_overview_counts_broadcasters_and_lists_those_in_trouble(admin_client, account, zen):
    zen.lookups["/clusters"] = [{"id": 7, "name": "us-east"}]
    zen.lookups["/broadcasters"] = [
        {"id": 70, "name": "bx-ok", "broadcaster_cluster_id": 7, "generalStatus": "good"},
        {
            "id": 71,
            "name": "bx-hot",
            "broadcaster_cluster_id": 7,
            "generalStatus": "error",
            "activeStates": [{"type": "error", "code": "CPU", "short_message": "CPU"}],
        },
        {"id": 72, "name": "bx-off", "broadcaster_cluster_id": 7, "is_enabled": 0},
    ]
    html = " ".join(admin_client.get("/").get_data(as_text=True).split())
    assert ">Broadcasters</a>" in html
    assert "1 bad" in html and "1 disabled" in html
    assert "bx-hot" in html and "Broadcaster · us-east" in html
    assert f"/clusters#cluster-{account.id}-7" in html
    assert '<div class="alert-line alert-line--error">CPU</div>' in html
    assert "bx-ok" not in html and "bx-off" not in html


def test_overview_counts_every_status_and_muted(admin_client, account, zen):
    zen.lookups["/broadcasters"] = [
        {"id": 70, "name": "bx-ok", "generalStatus": "good", "active_mute": True},
        {"id": 71, "name": "bx-2", "generalStatus": "good"},
    ]
    o = db.session.query(ZenObject).filter_by(kind="source").first()
    o.muted = True
    db.session.commit()
    html = " ".join(admin_client.get("/").get_data(as_text=True).split())
    assert "2 good</a>" in html  # good is counted in words too, not just as a colour
    assert html.count("1 muted</span>") == 2  # the source and the broadcaster


def test_overview_hides_the_account_column_for_one_account(admin_client, account):
    html = admin_client.get("/").get_data(as_text=True)
    assert "<th>Account</th>" not in html and "overview-layout" in html


def test_overview_alerts_say_how_long(admin_client, account, zen):
    from datetime import UTC, datetime, timedelta

    since = (datetime.now(UTC) - timedelta(days=3, hours=1)).isoformat()
    zen.lookups["/broadcasters"] = [
        {
            "id": 71,
            "name": "bx-hot",
            "generalStatus": "error",
            "activeStates": [{"type": "error", "short_message": "CPU", "created_at": since}],
        },
    ]
    html = " ".join(admin_client.get("/").get_data(as_text=True).split())
    assert f'CPU <span class="alert-line__age" title="since {since}">3d</span>' in html


def test_age_filter():
    from datetime import UTC, datetime

    from app.timefmt import fmt_age

    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    assert fmt_age("2026-12-15T11:56:00.000Z", now) == "4m"
    assert fmt_age("2026-12-10T22:40:52.000Z", now) == "4d"
    assert fmt_age("", now) == fmt_age(None, now) == fmt_age("nonsense", now) == ""


def test_overview_survives_an_unreadable_broadcaster_list(admin_client, account, zen):
    zen.fail[("GET", "/broadcasters")] = (403, "Forbidden")
    resp = admin_client.get("/")
    assert resp.status_code == 200
    assert "read them from ZEN Master" in resp.get_data(as_text=True)
    # The failure is cached: the poll doesn't ask ZEN Master again straight away.
    calls = sum(1 for c in zen.calls if c[1] == "/broadcasters")
    admin_client.get("/overview/poll")
    assert sum(1 for c in zen.calls if c[1] == "/broadcasters") == calls
