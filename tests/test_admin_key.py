"""An account's admin key: workbooks plan and apply with it (tags need an administrator).

On a live ZEN Master, a role-limited key lists only its role's tag and is refused
POST /tags ("Unauthorized", HTTP 500) even with Write on Tags. The fake does the same
once `zen.role_tag` is set.
"""

from __future__ import annotations

import pytest

from app.crypto import decrypt, encrypt
from app.models import AdminEvent, db
from tests.fake_zen import ADMIN_KEY, API_KEY
from tests.test_apply import apply, posts
from tests.test_infra_apply import upload
from tests.test_workbook_tags import NEW_CLUSTER, book


@pytest.fixture(autouse=True)
def inline(app):
    app.config["APPLY_INLINE"] = True


# "csl" exists in ZEN, but the role-limited key can't see it; "east" is new.
CLUSTER = {**NEW_CLUSTER, "tags": "ops, csl, east"}
TAGS = [{"name": "ops"}, {"name": "csl"}, {"name": "east"}]


def _admin(account):
    account.admin_key_encrypted = encrypt(ADMIN_KEY)
    db.session.commit()


def test_without_an_admin_key_the_plan_warns_and_zen_refuses_tags(admin_client, account, zen):
    zen.role_tag = "ops"
    html = upload(admin_client, account, book(TAGS, [CLUSTER]))
    flat = " ".join(html.split())
    assert "has no <strong>admin key</strong>" in flat and "with its API key" in flat
    assert "· create 2 tags<" in flat  # csl looks new: the key can't see it
    run = apply(admin_client, html)
    failed = {i.name: i.message for i in run.items if i.outcome == "failed"}
    assert set(failed) == {"csl", "east"} and "Unauthorized" in failed["east"]
    assert [i.outcome for i in run.items if i.kind == "cluster"] == ["skipped"]


def test_with_an_admin_key_workbooks_see_and_create_every_tag(admin_client, account, zen):
    zen.role_tag = "ops"
    _admin(account)
    html = upload(admin_client, account, book(TAGS, [CLUSTER]))
    flat = " ".join(html.split())
    assert "with its admin key" in flat and "has no <strong>admin key</strong>" not in flat
    assert "· create 1 tag<" in flat  # csl is found
    zen.keys_used.clear()
    run = apply(admin_client, html)
    assert run.status == "done" and run.counts == {"created": 2, "unchanged": 2}
    assert [p for p, _ in posts(zen)] == ["/tags", "/clusters/manual"]
    tags = {t["name"]: t["id"] for t in zen.lookups["/tags"]}
    (cluster_body,) = [b for p, b in posts(zen) if p == "/clusters/manual"]
    assert sorted(cluster_body["resource_tag_ids"]) == sorted([3, 4, tags["east"]])
    keys = {k for p, k in zen.keys_used if p in ("/tags", "/clusters/manual")}
    assert keys == {ADMIN_KEY}


def test_everything_else_keeps_the_main_key(admin_client, account, zen):
    _admin(account)
    zen.keys_used.clear()
    admin_client.post(f"/admin/accounts/{account.id}/sync")
    admin_client.get("/sources")
    assert zen.keys_used and {k for _, k in zen.keys_used} == {API_KEY}


def test_account_form_sets_shows_tests_and_removes_the_admin_key(admin_client, account, zen):
    data = {
        "label": "Prod",
        "api_base": account.api_base,
        "admin_key": ADMIN_KEY,
        "admin_key_expires_on": "2027-12-16",
    }
    assert admin_client.post(f"/admin/accounts/{account.id}/edit", data=data).status_code == 302
    db.session.refresh(account)
    assert decrypt(account.admin_key_encrypted) == ADMIN_KEY
    page = admin_client.get("/admin/accounts").get_data(as_text=True)
    assert ">Admin<" in page and "Dec 16, 2027" in page and ADMIN_KEY not in page
    form = admin_client.get(f"/admin/accounts/{account.id}/edit").get_data(as_text=True)
    assert ADMIN_KEY not in form and "Remove the admin key" in form
    flashes = admin_client.post(f"/admin/accounts/{account.id}/test", follow_redirects=True)
    assert "admin key works" in flashes.get_data(as_text=True)

    data = {"label": "Prod", "api_base": account.api_base, "remove_admin_key": "y"}
    admin_client.post(f"/admin/accounts/{account.id}/edit", data=data)
    db.session.refresh(account)
    assert account.admin_key_encrypted is None and account.admin_key_expires_on is None
    last = db.session.query(AdminEvent).order_by(AdminEvent.id.desc()).first()
    assert "admin key removed" in last.summary
