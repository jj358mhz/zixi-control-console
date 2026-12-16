"""The account-wide events log: the Overview's Recent Events and the Events page."""

from __future__ import annotations

import pytest

from app.models import ZenObject, db
from tests.test_events import at, ev


@pytest.fixture
def keyed(account, zen):
    """The account with an events key."""
    from app.crypto import encrypt

    zen.events_only_keys.add("events-key-123")
    account.events_key_encrypted = encrypt("events-key-123")
    db.session.commit()
    return account


def sample(zen):
    zen.events = [
        ev("e1", "source", 1, at(0), event_type="info", short_message="Source connected"),
        ev(
            "e2",
            "passthrough_channel",
            10,
            at(10),
            event_type="warning",
            short_message="Low bitrate",
        ),
        ev(
            "e3",
            "srt_target",
            100,
            at(20),
            event_type="error",
            short_message="SRT refused",
            error_code="reconnection",
        ),
        ev("e4", "broadcaster", 70, at(30), event_type="error", short_message="CPU high"),
        ev("e5", "cluster", 7, at(40), event_type="success", short_message="Cluster healthy"),
        ev("e6", "source", 999, at(50), event_type="warning", short_message="Someone else's"),
        ev(
            "e7",
            "push_target",
            101,
            at(60),
            event_type="user_action",
            short_message="Target edited",
            message="by ops",
        ),
    ]


def test_events_page_lists_every_object_newest_first_and_links_them(admin_client, keyed, zen):
    sample(zen)
    page = admin_client.get("/events").get_data(as_text=True)
    assert 'href="/events"' in page and "/events/log" in page

    html = admin_client.get("/events/log").get_data(as_text=True)
    order = [
        "Target edited",
        "Someone else",
        "Cluster healthy",
        "CPU high",
        "SRT refused",
        "Low bitrate",
        "Source connected",
    ]
    assert [html.index(m) for m in order] == sorted(html.index(m) for m in order)
    srt = db.session.query(ZenObject).filter_by(kind="target", zen_id=100).one()
    cam = db.session.query(ZenObject).filter_by(kind="source", zen_id=1).one()
    assert f'href="/objects/{srt.id}">srt-cdn</a>' in html
    assert f'href="/objects/{cam.id}">cam-1</a>' in html
    assert ">bx-1</a>" in html and f"#cluster-{keyed.id}-7" in html and ">us-east</a>" in html
    assert "#999" in html and "Source" in html  # not in the console: no link
    assert 'All <span class="events-filter__n">7</span>' in html
    # One account-wide read of the window, with the events key.
    assert len(zen.events_params) == 1 and set(zen.events_params[0]) == {"from", "to"}


def test_events_page_filters_by_type_and_search(admin_client, keyed, zen):
    sample(zen)
    html = admin_client.get("/events/log?type=error").get_data(as_text=True)
    assert "SRT refused" in html and "CPU high" in html
    assert "Low bitrate" not in html and "Source connected" not in html
    assert 'Error <span class="events-filter__n">2</span>' in html

    html = admin_client.get("/events/log?q=srt-CDN").get_data(as_text=True)  # object name
    assert "SRT refused" in html and "CPU high" not in html
    html = admin_client.get("/events/log?q=by+ops").get_data(as_text=True)  # details
    assert "Target edited" in html and "SRT refused" not in html
    html = admin_client.get("/events/log?type=success&q=nothing").get_data(as_text=True)
    assert "No success events matching" in html
    # The account's window is read once and cached for the other requests.
    assert len(zen.events_params) == 1


def test_overview_recent_events_shows_newest_errors_and_warnings(admin_client, keyed, zen):
    sample(zen)
    page = admin_client.get("/").get_data(as_text=True)
    assert 'id="recent-events"' in page and "/overview/events" in page and "hx-preserve" in page

    html = admin_client.get("/overview/events").get_data(as_text=True)
    assert (
        "Someone else" in html
        and "CPU high" in html
        and "SRT refused" in html
        and "Low bitrate" in html
    )
    assert html.index("CPU high") < html.index("Low bitrate")
    assert (
        "Source connected" not in html
        and "Target edited" not in html
        and "Cluster healthy" not in html
    )
    assert 'href="/events"' in html

    zen.events = [ev("x", "source", 1, at(0), event_type="info", short_message="fine")]
    from app.objects import service

    service._ACCOUNT_EVENTS_CACHE.clear()
    html = admin_client.get("/overview/events").get_data(as_text=True)
    assert "No errors or warnings in the last 24 hours" in html


def test_without_an_events_key_nothing_is_asked_of_zen(admin_client, account, zen):
    sample(zen)
    for url in ("/overview/events", "/events/log"):
        html = admin_client.get(url).get_data(as_text=True)
        assert "administrator API keys" in html and "ZEN Accounts" in html
    assert not zen.events_params


def test_a_refused_read_is_reported(admin_client, keyed, zen):
    zen.fail[("GET", "/events")] = (500, "Events unavailable")
    html = admin_client.get("/events/log").get_data(as_text=True)
    assert "Couldn't read Prod's events" in html and "Events unavailable" in html
    html = admin_client.get("/overview/events").get_data(as_text=True)
    assert "Couldn't read Prod's events" in html
    assert "No errors or warnings" not in html


def test_operators_see_only_their_accounts(client, keyed, make_user, zen):
    from tests.conftest import login

    sample(zen)
    make_user()  # no accounts
    login(client, "op@example.com", "operator-pass-1")
    html = client.get("/events/log").get_data(as_text=True)
    assert "SRT refused" not in html and "No ZEN accounts" in html
    assert not zen.events_params


def test_bad_filters_fall_back(admin_client, keyed, zen):
    sample(zen)
    html = admin_client.get("/events/log?range=1y&type=bogus").get_data(as_text=True)
    assert "SRT refused" in html and "Source connected" in html
    page = admin_client.get("/events?range=1y").get_data(as_text=True)
    assert 'seg__btn seg__btn--on"' in page
