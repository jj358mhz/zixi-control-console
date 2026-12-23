"""A cluster's setup on the Clusters page, and creating and editing manual clusters."""

from __future__ import annotations

from app.models import AuditEvent, db
from app.zen import cluster_config as cc
from app.zen import forms

MANUAL = {
    "id": 7,
    "name": "us-east",
    "dns_prefix": "us-east",
    "auth_mode": "password",
    "auth_param": "s3cret-global",
    "dtls": 1,
    "http_streaming_port": 7777,
    "resourceTags": [{"id": 3, "name": "ops"}],
    "allow_unmanaged_inputs": 0,
    "bx_input_bw_limit": 900,
    "inputs_billing_code": "BILL-1",
    "inputs_billing_password": "s3cret-bill",
    "alt_cluster_id": 8,
    "created_at": "2026-12-01T10:00:00.000Z",
}
AWS = {
    "id": 8,
    "name": "aws-east",
    "aws_account_id": 2,
    "region": "us-east-1",
    "instance_type": "c5.xlarge",
    "vpc": "vpc-1",
    "api_user": "admin",
    "api_password": "s3cret-api",
    "activation_key": "s3cret-activation",
    "user_data": "#!/bin/sh\nexport TOKEN=s3cret-boot",
    "auth_mode": "zen",
    "dtls": 0,
}


def _items(sections):
    return {s.title: {i.label: i.value for i in s.items} for s in sections}


def test_setup_groups_settings_and_hides_secrets():
    got = _items(cc.setup(MANUAL, cluster_names={8: "aws-east"}))
    assert got["General"]["Type"] == "Manual"
    assert got["General"]["Access tags"] == "ops"
    assert got["General"]["Alternate cluster"] == "aws-east"
    assert got["General"]["Created"] == "2026-12-01 10:00 UTC"
    sec = got["Access and security"]
    assert (sec["Auth mode"], sec["Global password"], sec["DTLS"]) == (
        "Global password",
        "Set",
        "Dual mode",
    )
    assert sec["Unmanaged inputs"] == "No"
    assert got["Ports"]["HTTP streaming"] == "7777"
    assert got["Load and limits"]["Broadcaster input limit"] == "900 Mb/s"
    assert got["Billing"] == {"Inputs billing code": "BILL-1", "Inputs billing password": "Set"}
    assert "Manual settings" not in got
    text = repr(got)
    assert "s3cret" not in text


def test_setup_for_a_cloud_cluster():
    got = _items(cc.setup(AWS))
    cloud = got["AWS settings"]
    assert cloud["Instance type"] == "c5.xlarge" and cloud["VPC"] == "vpc-1"
    assert cloud["API password"] == "Set" and cloud["Activation key"] == "Set"
    assert "Global password" not in got["Access and security"]
    assert "s3cret" not in repr(got)


def test_setup_panel_and_raw_view(admin_client, account, zen):
    zen.lookups["/clusters"] = [MANUAL, AWS]
    page = admin_client.get("/clusters?refresh=1").get_data(as_text=True)
    assert f"/clusters/{account.id}/7/setup" in page
    assert f"/clusters/{account.id}/7/edit" in page  # manual: editable
    assert f"/clusters/{account.id}/8/edit" not in page  # cloud: not
    assert f"/clusters/{account.id}/8/raw" in page and "New cluster" in page

    html = admin_client.get(f"/clusters/{account.id}/7/setup").get_data(as_text=True)
    assert "Dual mode" in html and "aws-east" in html and "s3cret" not in html

    raw = admin_client.get(f"/clusters/{account.id}/8/raw").get_data(as_text=True)
    assert "c5.xlarge" in raw and "s3cret" not in raw and "Cluster #8" in raw


def test_setup_reports_zen_errors(admin_client, account, zen):
    zen.fail[("GET", "/clusters/7")] = (500, "Boom")
    html = admin_client.get(f"/clusters/{account.id}/7/setup").get_data(as_text=True)
    assert "Boom" in html


def test_operators_see_setup_but_cant_create_edit_or_see_raw(client, account, make_user, zen):
    from tests.conftest import login

    make_user(accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    zen.lookups["/clusters"] = [MANUAL]
    assert client.get(f"/clusters/{account.id}/7/setup").status_code == 200
    page = client.get("/clusters?refresh=1").get_data(as_text=True)
    assert "New cluster" not in page and "/7/edit" not in page
    assert client.get("/clusters/new").status_code == 403
    assert client.get(f"/clusters/{account.id}/7/edit").status_code == 403
    assert client.get(f"/clusters/{account.id}/7/raw").status_code == 403


def test_users_without_the_account_get_404(client, account, make_user):
    from tests.conftest import login

    make_user()
    login(client, "op@example.com", "operator-pass-1")
    assert client.get(f"/clusters/{account.id}/7/setup").status_code == 404


def _new(**over):
    data = {
        "f:name": "EDGE-INGEST-009",
        "f:resource_tag_ids": ["3"],
        "f:auth_mode": "zen",
        "f:dtls": "0",
        "f:http_streaming_port": "7777",
    }
    data.update(over)
    return data


def test_create_reviews_then_posts(admin_client, account, zen):
    form = admin_client.get("/clusters/new").get_data(as_text=True)
    assert "Global password" in form and "ops (#3)" in form and "Clear only" in form

    review = admin_client.post("/clusters/new", data=_new()).get_data(as_text=True)
    assert "Create manual cluster EDGE-INGEST-009" in review
    assert "edge-ingest-009" in review  # DNS prefix made from the name
    assert "ZEN Master" in review and "Clear only" in review and "ops" in review
    assert not [c for c in zen.calls if c[0] == "POST"]

    resp = admin_client.post("/clusters/new", data=_new(step="confirm"))
    assert resp.status_code == 302 and "/clusters" in resp.headers["Location"]
    post = next(c for c in zen.calls if c[0] == "POST")
    assert post[1] == "/clusters/manual"
    assert post[2] == {
        "name": "EDGE-INGEST-009",
        "dns_prefix": "edge-ingest-009",
        "resource_tag_ids": [3],
        "auth_mode": "zen",
        "dtls": 0,
        "http_streaming_port": 7777,
    }
    event = db.session.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
    assert event.action == "create manual cluster" and not event.dry_run
    assert "Manual #" in event.object_label
    assert any(c["name"] == "EDGE-INGEST-009" for c in zen.lookups["/clusters"])


def test_create_masks_the_global_password(admin_client, account, zen):
    data = _new(**{"f:auth_mode": "password", "f:auth_param": "s3cret-pw", "step": "confirm"})
    admin_client.post("/clusters/new", data=data)
    post = next(c for c in zen.calls if c[0] == "POST")
    assert post[2]["auth_param"] == "s3cret-pw"
    event = db.session.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
    assert "s3cret" not in event.response_snippet and forms.MASK in event.response_snippet


def test_create_checks(admin_client, account, zen):
    zen.lookups["/clusters"] = [MANUAL]
    cases = [
        ({"f:auth_mode": "password"}, "required when Auth mode is Global password"),
        ({"f:name": "US-EAST"}, "another cluster has this name"),
        ({"f:name": "Other", "f:dns_prefix": "US East"}, "already used by another cluster"),
        ({"f:resource_tag_ids": []}, "required"),
        ({"f:dtls": "7"}, "pick one of the listed modes"),
    ]
    for over, error in cases:
        resp = admin_client.post("/clusters/new", data=_new(**over))
        assert resp.status_code == 422, over
        assert error in resp.get_data(as_text=True), over
    assert not [c for c in zen.calls if c[0] == "POST"]


def test_create_dry_run_sends_nothing(admin_client, account, zen):
    admin_client.post("/clusters/new", data=_new(step="confirm", dry_run="1"))
    assert not [c for c in zen.calls if c[0] == "POST"]
    event = db.session.query(AuditEvent).order_by(AuditEvent.id.desc()).first()
    assert event.dry_run and event.action == "create manual cluster"


def test_create_shows_zens_reason(admin_client, account, zen):
    zen.fail[("POST", "/clusters/manual")] = (400, "dns_prefix taken")
    resp = admin_client.post("/clusters/new", data=_new(step="confirm"))
    assert resp.status_code == 502 and "dns_prefix taken" in resp.get_data(as_text=True)


def test_edit_sends_only_changes(admin_client, account, zen):
    zen.lookups["/clusters"] = [dict(MANUAL), AWS]
    form = admin_client.get(f"/clusters/{account.id}/7/edit").get_data(as_text=True)
    assert "Edit us-east" in form and "s3cret" not in form
    current = forms.current_values(cc.spec("update", 7), MANUAL)
    data = {f"f:{k}": v for k, v in current.items()}
    data["f:resource_tag_ids"] = ["3", "4"]
    data["f:bx_input_bw_limit"] = "500"
    review = admin_client.post(f"/clusters/{account.id}/7/edit", data=data).get_data(as_text=True)
    assert "Edit cluster us-east" in review and "ops, csl" in review

    data["step"] = "confirm"
    resp = admin_client.post(f"/clusters/{account.id}/7/edit", data=data)
    assert resp.status_code == 302
    put = next(c for c in zen.calls if c[0] == "PUT")
    assert put[1] == "/clusters/manual/7"
    assert put[2] == {"resource_tag_ids": [3, 4], "bx_input_bw_limit": 500}


def test_edit_keeps_an_existing_global_password(admin_client, account, zen):
    zen.lookups["/clusters"] = [dict(MANUAL)]
    current = forms.current_values(cc.spec("update", 7), MANUAL)
    data = {f"f:{k}": v for k, v in current.items()}
    data.update({"f:dtls": "2", "step": "confirm"})
    assert admin_client.post(f"/clusters/{account.id}/7/edit", data=data).status_code == 302
    put = next(c for c in zen.calls if c[0] == "PUT")
    assert put[2] == {"dtls": 2}


def test_cloud_clusters_arent_edited_here(admin_client, account, zen):
    zen.lookups["/clusters"] = [AWS]
    resp = admin_client.get(f"/clusters/{account.id}/8/edit")
    assert resp.status_code == 302
    assert not [c for c in zen.calls if c[0] == "PUT"]


def test_key_ids_arent_masked_but_keys_are():
    data = forms.masked_data(
        {"remote_access_key_id": 12, "activation_key": "s3cret", "access_key": "s3cret"}
    )
    assert data == {
        "remote_access_key_id": 12,
        "activation_key": forms.MASK,
        "access_key": forms.MASK,
    }
