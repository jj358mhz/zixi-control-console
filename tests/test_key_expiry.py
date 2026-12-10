"""The ZEN API key's expiry date: stored per account, warned about (v0.0.20)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models import AdminEvent, ZenAccount, db
from tests.conftest import login


def today():
    return datetime.now(UTC).date()


def test_expiry_state():
    a = ZenAccount(label="x", api_base="https://x", api_key_encrypted="x")
    assert a.key_days_left is None and a.key_expiry_state is None
    a.api_key_expires_on = today() + timedelta(days=31)
    assert a.key_days_left == 31 and a.key_expiry_state is None
    a.api_key_expires_on = today() + timedelta(days=30)
    assert a.key_expiry_state == "soon"
    a.api_key_expires_on = today()
    assert a.key_days_left == 0 and a.key_expiry_state == "soon"
    a.api_key_expires_on = today() - timedelta(days=1)
    assert a.key_expiry_state == "expired"


def test_edit_sets_expiry_and_audits_it(admin_client, account):
    resp = admin_client.post(
        f"/admin/accounts/{account.id}/edit",
        data={
            "label": account.label,
            "api_base": account.api_base,
            "api_key": "",
            "api_key_expires_on": "2027-12-09",
        },
    )
    assert resp.status_code == 302
    db.session.refresh(account)
    assert account.api_key_expires_on.isoformat() == "2027-12-09"
    assert (
        "key expiry" in db.session.query(AdminEvent).order_by(AdminEvent.id.desc()).first().summary
    )
    html = admin_client.get("/admin/accounts").get_data(as_text=True)
    assert "Dec 9, 2027" in html and "Key expires" in html


def test_no_banner_when_far_off_or_unset(admin_client, account):
    assert "key-banner" not in admin_client.get("/sources").get_data(as_text=True)
    account.api_key_expires_on = today() + timedelta(days=200)
    db.session.commit()
    assert "key-banner" not in admin_client.get("/sources").get_data(as_text=True)


def test_banner_warns_admins_soon_and_after(admin_client, account):
    account.api_key_expires_on = today() + timedelta(days=12)
    db.session.commit()
    html = admin_client.get("/sources").get_data(as_text=True)
    assert "key-banner--soon" in html and "expires in 12 days" in html
    assert f"/admin/accounts/{account.id}/edit" in html

    account.api_key_expires_on = today() - timedelta(days=3)
    db.session.commit()
    html = admin_client.get("/").get_data(as_text=True)
    assert "key-banner--expired" in html and "can't reach ZEN Master" in html
    assert "expired 3 days ago" in admin_client.get("/admin/accounts").get_data(as_text=True)


def test_banner_is_for_admins_only(client, account, make_user):
    account.api_key_expires_on = today() + timedelta(days=5)
    db.session.commit()
    make_user("op@example.com", "operator-pass-1", accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    assert "key-banner" not in client.get("/sources").get_data(as_text=True)
