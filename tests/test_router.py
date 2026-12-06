"""The router page: takes, locks, polling."""

from __future__ import annotations

import re

from app.models import AuditEvent, RouteLock, ZenObject, db
from app.zen.sync import sync_account


def obj(kind, zen_id, account=None):
    q = db.session.query(ZenObject).filter_by(kind=kind, zen_id=zen_id)
    if account is not None:
        q = q.filter_by(account_id=account.id)
    return q.one()


def take(client, channel, source, **extra):
    return client.post(f"/router/{channel.id}/take", data={"source_id": source.id, **extra})


def test_page_lists_pass_through_channels_with_their_fixed_outputs(admin_client, account):
    html = admin_client.get("/router").get_data(as_text=True)
    assert "main-out" in html
    assert "srt-cdn" in html and "push-partner" in html  # its fixed outputs
    assert "abr" not in html  # transcoded channels aren't routable
    c = obj("channel", 10)
    assert f'id="route-current-{c.id}" data-source-id="{obj("source", 1).id}"' in html
    assert 'href="/router"' in html  # in the nav


def test_take_routes_the_source(admin_client, account, zen):
    c, s2 = obj("channel", 10), obj("source", 2)
    resp = take(admin_client, c, s2)
    assert zen.calls[-1] == (
        "PUT",
        "/channels/passthrough/10",
        {"sources": [{"source_id": 2, "primary": True}]},
    )
    html = resp.get_data(as_text=True)
    assert "Routed cam-2." in html
    assert re.search(
        rf'id="route-current-{c.id}" data-source-id="{s2.id}"[^>]*hx-swap-oob="true"', html
    )
    db.session.refresh(c)
    assert c.relations["primary_source_id"] == 2
    # Targets are never part of a take.
    assert not any(path.startswith("/targets") for _, path, _ in zen.calls if _ == "PUT")
    event = db.session.query(AuditEvent).one()
    assert event.action == "route main-out ← cam-2" and event.status_code == 200


def test_take_to_the_current_source_makes_no_call(admin_client, account, zen):
    before = len(zen.calls)
    resp = take(admin_client, obj("channel", 10), obj("source", 1))
    assert "Already on cam-1." in resp.get_data(as_text=True)
    assert len(zen.calls) == before


def test_dry_run_take(admin_client, account, zen):
    before = len(zen.calls)
    c = obj("channel", 10)
    resp = take(admin_client, c, obj("source", 2), dry_run="1")
    assert len(zen.calls) == before
    assert "Dry run: would have routed cam-2." in resp.get_data(as_text=True)
    db.session.refresh(c)
    assert c.relations["primary_source_id"] == 1
    assert db.session.query(AuditEvent).one().dry_run


def test_zen_reply_that_disagrees_is_reported(admin_client, account, zen, monkeypatch):
    original = zen.handle

    def stubborn(method, url, params=None, json=None, headers=None):
        resp = original(method, url, params=params, json=json, headers=headers)
        if method == "PUT" and "/channels/" in url:
            row = zen.channels["delivery"][0]
            row["source_id"], row["sources"] = 1, [{"source_id": 1, "primary": 1}]
            return original("GET", url, headers=headers)
        return resp

    monkeypatch.setattr(zen, "handle", stubborn)
    html = take(admin_client, obj("channel", 10), obj("source", 2)).get_data(as_text=True)
    assert "the channel shows source #1" in html and "obj-result--error" in html


def test_zen_error(admin_client, account, zen):
    zen.fail[("PUT", "/channels/passthrough/10")] = (400, "Source is not compatible")
    html = take(admin_client, obj("channel", 10), obj("source", 2)).get_data(as_text=True)
    assert "Source is not compatible" in html and "HTTP 400" in html
    assert db.session.query(AuditEvent).one().status_code == 400


def test_multi_source_channel_is_left_to_zen(admin_client, account, zen):
    zen.channels["delivery"][0]["alt_source_id"] = 2
    sync_account(account)
    c = obj("channel", 10)
    before = len(zen.calls)
    html = take(admin_client, c, obj("source", 2)).get_data(as_text=True)
    assert "several sources" in html
    assert len(zen.calls) == before
    page = admin_client.get("/router").get_data(as_text=True)
    assert "2 sources, managed in ZEN Master" in page


def test_source_from_another_account_is_refused(admin_client, account, zen):
    from app.crypto import encrypt
    from app.models import ZenAccount
    from tests.fake_zen import API_BASE, API_KEY

    other = ZenAccount(label="Other", api_base=API_BASE, api_key_encrypted=encrypt(API_KEY))
    db.session.add(other)
    db.session.commit()
    sync_account(other)
    before = len(zen.calls)
    html = take(admin_client, obj("channel", 10, account), obj("source", 2, other)).get_data(
        as_text=True
    )
    assert "same ZEN account" in html
    assert len(zen.calls) == before


def test_bad_source_or_channel(admin_client, account):
    c = obj("channel", 10)
    assert admin_client.post(f"/router/{c.id}/take", data={"source_id": 999}).status_code == 400
    t = obj("target", 100)
    assert take(admin_client, t, obj("source", 2)).status_code == 404


# ---- locks ------------------------------------------------------------------------


def test_lock_blocks_takes_and_only_owner_or_admin_unlocks(
    client, admin_client, account, make_user, zen
):
    from tests.conftest import login

    c = obj("channel", 10)
    html = admin_client.post(f"/router/{c.id}/lock").get_data(as_text=True)
    assert "Locked." in html and "🔒" in html
    lock = db.session.query(RouteLock).one()
    assert lock.user_email == "test@example.com"

    before = len(zen.calls)
    html = take(admin_client, c, obj("source", 2)).get_data(as_text=True)
    assert "Locked by test@example.com." in html
    assert len(zen.calls) == before
    page = admin_client.get("/router").get_data(as_text=True)
    assert 'data-blocked="1"' in page

    # Another operator can't unlock someone else's lock.
    admin_client.post("/auth/logout")
    make_user(accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    html = client.post(f"/router/{c.id}/lock", data={"unlock": "1"}).get_data(as_text=True)
    assert "Only test@example.com or an admin can unlock." in html
    assert db.session.query(RouteLock).count() == 1

    # The admin can.
    client.post("/auth/logout")
    login(client)
    html = client.post(f"/router/{c.id}/lock", data={"unlock": "1"}).get_data(as_text=True)
    assert "Unlocked." in html
    assert db.session.query(RouteLock).count() == 0
    actions = [e.action for e in db.session.query(AuditEvent).order_by(AuditEvent.id)]
    assert actions == ["route lock", "route unlock"]


def test_audit_shows_locks_as_console_actions(admin_client, account):
    c = obj("channel", 10)
    admin_client.post(f"/router/{c.id}/lock")
    html = admin_client.get("/history").get_data(as_text=True)
    assert ">console<" in html


# ---- access and polling -----------------------------------------------------------


def test_needs_account_access(client, account, make_user, zen):
    from tests.conftest import login

    make_user()
    login(client, "op@example.com", "operator-pass-1")
    assert "main-out" not in client.get("/router").get_data(as_text=True)
    c = obj("channel", 10)
    assert take(client, c, obj("source", 2)).status_code == 404
    assert client.post(f"/router/{c.id}/lock").status_code == 404
    assert client.get(f"/router/poll/{account.id}").status_code == 404


def test_poll_refreshes_cells_but_not_presets(admin_client, account, zen):
    c = obj("channel", 10)
    zen.channels["delivery"][0].update(source_id=2, sources=[{"source_id": 2, "primary": 1}])
    sync_account(account)
    html = admin_client.get(f"/router/poll/{account.id}").get_data(as_text=True)
    assert f'id="route-current-{c.id}" data-source-id="{obj("source", 2).id}"' in html
    assert f'id="route-tally-{c.id}"' in html
    assert "route-preset__select" not in html


def test_sync_reads_the_primary_source(app, account, zen):
    zen.channels["delivery"][0].update(
        source_id=1,
        sources=[{"source_id": 1, "primary": 0}, {"source_id": 2, "primary": 1}],
    )
    sync_account(account)
    rel = obj("channel", 10).relations
    assert rel["primary_source_id"] == 2 and rel["source_ids"] == [1, 2]


def test_headers_carry_the_zixi_names(admin_client, account):
    html = admin_client.get("/router").get_data(as_text=True)
    for term in ("channel → targets", "channel status", "next source"):
        assert f'<span class="th-zixi">{term}</span>' in html
