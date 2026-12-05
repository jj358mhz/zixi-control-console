"""Admin: ZEN accounts and users."""

from __future__ import annotations

from app.crypto import decrypt
from app.models import AdminEvent, User, ZenAccount, ZenObject, db
from tests.fake_zen import API_BASE, API_KEY


def test_add_account_syncs(admin_client, zen):
    resp = admin_client.post(
        "/admin/accounts/new",
        data={"label": "Prod", "api_base": API_BASE, "api_key": API_KEY},
        follow_redirects=True,
    )
    html = resp.get_data(as_text=True)
    assert "Prod: 2 sources, 2 channels, 3 targets" in html
    acct = db.session.query(ZenAccount).one()
    assert decrypt(acct.api_key_encrypted) == API_KEY
    assert API_KEY not in html  # masked
    assert db.session.query(ZenObject).count() == 7


def test_add_account_requires_key(admin_client, zen):
    resp = admin_client.post("/admin/accounts/new", data={"label": "X", "api_base": API_BASE})
    assert "An API key is required" in resp.get_data(as_text=True)
    assert db.session.query(ZenAccount).count() == 0


def test_edit_keeps_key_when_blank(admin_client, account):
    admin_client.post(
        f"/admin/accounts/{account.id}/edit",
        data={"label": "Production", "api_base": API_BASE, "api_key": ""},
    )
    db.session.refresh(account)
    assert account.label == "Production"
    assert decrypt(account.api_key_encrypted) == API_KEY


def test_test_connection(admin_client, account, zen):
    html = admin_client.post(f"/admin/accounts/{account.id}/test", follow_redirects=True).get_data(
        as_text=True
    )
    assert "connected to ZEN Master" in html
    from app.crypto import encrypt

    account.api_key_encrypted = encrypt("wrong")
    db.session.commit()
    html = admin_client.post(f"/admin/accounts/{account.id}/test", follow_redirects=True).get_data(
        as_text=True
    )
    assert "Invalid API key" in html


def test_pause_resume_delete(admin_client, account):
    admin_client.post(f"/admin/accounts/{account.id}/pause")
    db.session.refresh(account)
    assert account.is_paused
    admin_client.post(f"/admin/accounts/{account.id}/resume")
    db.session.refresh(account)
    assert not account.is_paused
    admin_client.post(f"/admin/accounts/{account.id}/delete")
    assert db.session.query(ZenAccount).count() == 0
    assert db.session.query(ZenObject).count() == 0
    actions = [e.action for e in db.session.query(AdminEvent)]
    assert actions == ["pause", "resume", "delete"]


def test_sync_redirects_to_next(admin_client, account):
    resp = admin_client.post(f"/admin/accounts/{account.id}/sync", data={"next": "/targets"})
    assert resp.headers["Location"].endswith("/targets")
    resp = admin_client.post(f"/admin/accounts/{account.id}/sync", data={"next": "//evil.example"})
    assert resp.headers["Location"].endswith("/admin/accounts")


def test_user_crud_and_accounts(admin_client, account):
    admin_client.post(
        "/admin/users/new",
        data={"email": "Op@Example.com", "password": "operator-pass-1", "is_active": "y"},
    )
    user = db.session.query(User).filter_by(email="op@example.com").one()
    admin_client.post(f"/admin/users/{user.id}/accounts", data={"account_ids": [account.id]})
    db.session.refresh(user)
    assert [a.label for a in user.accounts] == ["Prod"]
    admin_client.post(f"/admin/users/{user.id}/delete")
    assert db.session.query(User).filter_by(email="op@example.com").count() == 0


def test_admin_cannot_demote_self(admin_client):
    me = db.session.query(User).filter_by(email="test@example.com").one()
    admin_client.post(f"/admin/users/{me.id}/edit", data={"email": me.email, "is_active": "y"})
    db.session.refresh(me)
    assert me.is_admin


def test_pages_render(admin_client, account):
    for path in (
        "/admin/accounts",
        "/admin/accounts/new",
        f"/admin/accounts/{account.id}/edit",
        "/admin/users",
        "/admin/users/new",
    ):
        assert admin_client.get(path).status_code == 200, path
