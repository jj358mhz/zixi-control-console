"""The events panel: GET /events per object, filtered by ZEN Master or by the console."""

from __future__ import annotations

from app.models import ZenObject, db


def obj(kind, zen_id):
    return db.session.query(ZenObject).filter_by(kind=kind, zen_id=zen_id).one()


def at(minutes):
    """A timestamp in the last day: 10 hours ago plus `minutes`, as ZEN Master writes it."""
    from datetime import UTC, datetime, timedelta

    t = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=10) + timedelta(minutes=minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def ev(id, object_type, object_id, when, **extra):
    return {
        "id": id,
        "object_type": object_type,
        "object_id": object_id,
        "event_date": when,
        **extra,
    }


def test_channel_events_are_filtered_by_zen_master(admin_client, account, zen):
    zen.events = [
        ev(
            "a1",
            "passthrough_channel",
            10,
            at(0),
            event_type="info",
            short_message="older",
        ),
        ev(
            "a2",
            "passthrough_channel",
            10,
            at(60),
            event_type="user_action",
            short_message="newer",
            message="Target removed by ops",
        ),
        ev("a3", "passthrough_channel", 99, at(90), short_message="other"),
    ]
    c = obj("channel", 10)
    html = admin_client.get(f"/objects/{c.id}/events").get_data(as_text=True)
    assert html.index("newer") < html.index("older")
    assert "Target removed by ops" in html and "User action" in html
    assert "other" not in html
    q = zen.events_params[-1]
    assert q["passthrough_channel"] == 10
    assert q["from"].endswith("Z") and q["to"].endswith("Z")
    assert "can't filter" not in html


def test_srt_target_events_scan_the_account(admin_client, account, zen):
    zen.events = [
        ev(
            1,
            "srt_target",
            100,
            at(0),
            event_type="error",
            short_message="Assignment reverted",
        ),
        ev(2, "pull_target", 100, at(5), short_message="pull same id"),
        ev(3, "srt_target", 999, at(10), short_message="other srt"),
    ]
    t = obj("target", 100)
    html = admin_client.get(f"/objects/{t.id}/events?range=7d").get_data(as_text=True)
    assert "Assignment reverted" in html and "badge--status--bad" in html
    assert "pull same id" not in html and "other srt" not in html
    assert "can't filter" in html and "read\n    3 account events" in html
    q = zen.events_params[-1]
    assert not {"source", "passthrough_channel", "pull_target"} & set(q)


def test_reads_newest_first_and_drops_the_oldest_at_the_limit(
    admin_client, account, zen, monkeypatch
):
    """ZEN Master pages oldest first; the console slices the window backwards so
    that, when it runs out of requests, what's missing is the oldest."""
    from datetime import UTC, datetime, timedelta

    from app.zen import events as zen_events

    zen.events_page_size = 4
    monkeypatch.setattr(zen_events, "PAGE_SIZE", 4)
    monkeypatch.setattr(zen_events, "MAX_PAGES_SCAN", 20)  # tiny pages need more requests
    now = datetime.now(UTC).replace(microsecond=0)
    zen.events = [  # one an hour for the last 12 hours, oldest first like ZEN
        ev(
            i,
            "srt_target",
            100,
            (now - timedelta(hours=12 - i, minutes=30)).isoformat().replace("+00:00", ".000Z"),
            short_message=f"e{i:02d}",
        )
        for i in range(12)
    ]
    t = obj("target", 100)
    html = admin_client.get(f"/objects/{t.id}/events").get_data(as_text=True)
    assert all(f"e{i:02d}" in html for i in range(12)) and "Stopped after" not in html
    assert all("offset" not in q for q in zen.events_params)

    monkeypatch.setattr(zen_events, "MAX_PAGES_SCAN", 3)
    zen.events_params.clear()
    html = admin_client.get(f"/objects/{t.id}/events").get_data(as_text=True)
    assert len(zen.events_params) == 3
    assert "e11" in html  # the newest is always there
    assert "e00" not in html and "older ones in this window aren" in html


def test_empty_error_and_unsupported(admin_client, account, zen):
    s = obj("source", 1)
    html = admin_client.get(f"/objects/{s.id}/events?range=bogus").get_data(as_text=True)
    assert "No events for this source in the last 24 hours" in html
    zen.fail[("GET", "/events")] = (500, "Events unavailable")
    html = admin_client.get(f"/objects/{s.id}/events").get_data(as_text=True)
    assert "Events unavailable" in html

    hls = obj("target", 102)  # HTTP target: filterable
    assert admin_client.get(f"/objects/{hls.id}/events").status_code == 200


def test_detail_page_loads_the_panel(admin_client, account, zen):
    t = obj("target", 100)
    html = admin_client.get(f"/objects/{t.id}").get_data(as_text=True)
    assert 'id="events"' in html and f"/objects/{t.id}/events" in html


def test_needs_account_access(client, account, make_user, zen):
    from tests.conftest import login

    make_user()
    login(client, "op@example.com", "operator-pass-1")
    s = obj("source", 1)
    assert client.get(f"/objects/{s.id}/events").status_code == 404
    assert not zen.events_params


def test_empty_account_scan_blames_the_key(admin_client, account, zen):
    zen.targets["srt"][0]["object_link"] = "https://zen.example/targets/srt/abc/srt-cdn"
    from app.zen.sync import sync_account

    sync_account(account)
    t = obj("target", 100)
    html = admin_client.get(f"/objects/{t.id}/events").get_data(as_text=True)
    assert "ZEN Master sent no events at all" in html and "admin API keys only" in html
    assert 'href="https://zen.example/targets/srt/abc/srt-cdn"' in html
    assert "No events for this target" not in html and "read\n    0 account" not in html

    # Some account events, none this target's: the ordinary note.
    zen.events = [ev(1, "srt_target", 999, at(0), short_message="x")]
    html = admin_client.get(f"/objects/{t.id}/events").get_data(as_text=True)
    assert "sent no events at all" not in html and "No events for this target" in html


def test_empty_filtered_result_hints_at_the_key(admin_client, account, zen):
    c = obj("channel", 10)
    html = admin_client.get(f"/objects/{c.id}/events").get_data(as_text=True)
    assert (
        "No events for this channel" in html
        and "add a read-only <strong>events key</strong>" in html
    )


def test_broadcaster_events_panel(admin_client, account, zen):
    zen.lookups["/clusters"] = [{"id": 7, "name": "us-east"}]
    zen.lookups["/broadcasters"] = [
        {
            "id": 70,
            "name": "bx-1",
            "broadcaster_cluster_id": 7,
            "object_link": "https://zen.example/bx/70",
        }
    ]
    zen.events = [
        ev(
            1,
            "broadcaster",
            70,
            at(0),
            event_type="warning",
            short_message="CPU",
            message="CPU usage over 80%",
            error_code="cpu",
        ),
        ev(2, "broadcaster", 71, at(5), short_message="someone else's"),
    ]
    page = admin_client.get("/clusters?refresh=1").get_data(as_text=True)
    url = f"/clusters/{account.id}/broadcasters/70/events"
    assert url in page and f'id="bx-events-body-{account.id}-70"' in page

    html = admin_client.get(url + "?range=7d").get_data(as_text=True)
    assert "CPU usage over 80%" in html and "someone else" not in html
    assert zen.events_params[-1]["broadcaster"] == 70
    assert f'hx-target="#bx-events-body-{account.id}-70"' in html

    zen.events = []
    html = admin_client.get(url).get_data(as_text=True)
    assert "No events for this broadcaster" in html and "https://zen.example/bx/70" in html


def test_broadcaster_events_need_account_access(client, account, make_user, zen):
    from tests.conftest import login

    make_user()
    login(client, "op@example.com", "operator-pass-1")
    assert client.get(f"/clusters/{account.id}/broadcasters/70/events").status_code == 404
    assert not zen.events_params


def test_newest_first_pages_are_kept_and_followed(admin_client, account, zen, monkeypatch):
    """Live ZEN Master sends events newest first: each full page is kept and the
    next request ends at its oldest event, so no request is wasted."""
    from app.zen import events as zen_events

    zen.events_newest_first = True
    zen.events_page_size = 4
    monkeypatch.setattr(zen_events, "PAGE_SIZE", 4)
    zen.events = [
        ev(i, "broadcaster", 70, at(i * 10), short_message=f"e{i:02d}") for i in range(10)
    ]
    html = admin_client.get(f"/clusters/{account.id}/broadcasters/70/events").get_data(as_text=True)
    assert all(f"e{i:02d}" in html for i in range(10)) and "Stopped after" not in html
    assert len(zen.events_params) <= 4  # 4 + 4 + 2, plus at most one boundary repeat

    zen.events_params.clear()
    monkeypatch.setattr(zen_events, "MAX_PAGES_FILTERED", 1)
    html = admin_client.get(f"/clusters/{account.id}/broadcasters/70/events").get_data(as_text=True)
    assert "e09" in html and "e06" in html and "e05" not in html  # the newest 4
    assert "older ones in this window aren" in html


def test_events_use_the_events_key_and_nothing_else_does(admin_client, account, zen):
    from app.crypto import encrypt
    from app.models import db

    zen.events_only_keys.add("events-key-123")
    account.events_key_encrypted = encrypt("events-key-123")
    db.session.commit()
    zen.events = [ev(1, "broadcaster", 70, at(0), short_message="CPU")]
    html = admin_client.get(f"/clusters/{account.id}/broadcasters/70/events").get_data(as_text=True)
    assert "CPU" in html
    used = {path: key for path, key in zen.keys_used}
    assert used["/events"] == "events-key-123"
    assert all(k != "events-key-123" for p, k in zen.keys_used if p != "/events")


def test_account_form_sets_shows_masked_and_removes_the_events_key(admin_client, account, zen):
    from app.crypto import decrypt
    from app.models import AdminEvent, db

    zen.events_only_keys.add("events-key-abcdef123456")
    data = {
        "label": "Prod",
        "api_base": account.api_base,
        "events_key": "events-key-abcdef123456",
        "events_key_expires_on": "2027-12-15",
    }
    assert admin_client.post(f"/admin/accounts/{account.id}/edit", data=data).status_code == 302
    db.session.refresh(account)
    assert decrypt(account.events_key_encrypted) == "events-key-abcdef123456"
    assert str(account.events_key_expires_on) == "2027-12-15"
    page = admin_client.get("/admin/accounts").get_data(as_text=True)
    assert ">Events<" in page and "Dec 15, 2027" in page and "events-key-abcdef123456" not in page
    form = admin_client.get(f"/admin/accounts/{account.id}/edit").get_data(as_text=True)
    assert "events-key-abcdef123456" not in form and "Remove the events key" in form

    flashes = admin_client.post(f"/admin/accounts/{account.id}/test", follow_redirects=True)
    assert "events key works" in flashes.get_data(as_text=True)

    data = {"label": "Prod", "api_base": account.api_base, "remove_events_key": "y"}
    admin_client.post(f"/admin/accounts/{account.id}/edit", data=data)
    db.session.refresh(account)
    assert account.events_key_encrypted is None and account.events_key_expires_on is None
    last = db.session.query(AdminEvent).order_by(AdminEvent.id.desc()).first()
    assert "events key removed" in last.summary
