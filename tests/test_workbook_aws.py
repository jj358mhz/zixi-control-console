"""AWS clusters from the workbook (#54): plan, apply, export; never cloud broadcasters."""

from __future__ import annotations

import pytest

from app.models import AuditEvent, db
from app.zen import workbook as wbk
from tests.test_apply import apply, posts
from tests.test_infra_apply import NEW_BX, book, infra, plan, state, upload

NEW_AWS = {
    "name": "AWS-NEW",
    "type": "AWS",
    "region": "us-east-1",
    "tags": "ops",
    "dtls": "Clear only",
    "aws_account": "prod-aws",
    "vpc": "vpc-1",
    "subnet": "subnet-a, subnet-b",
    "security_group": "sg-1",
    "key_pair": "kp-1",
    "instance_type": "c5.xlarge",
    "root_disk": 30,
    "bx_version": "18.13",
    "bx_api_user": "admin",
    "bx_api_password": "aws-api-secret",
    "activation_key": "aws-activation-secret",
}
AWS_ACCOUNTS = [{"id": 2, "name": "prod-aws"}]


@pytest.fixture(autouse=True)
def inline(app):
    app.config["APPLY_INLINE"] = True


def aws_state(**kw):
    s = state(**kw)
    s.aws_accounts = list(AWS_ACCOUNTS)
    return s


def test_new_aws_cluster_body():
    p = infra(plan(book([NEW_AWS]), aws_state()))
    step = p["AWS-NEW"].steps[0]
    assert p["AWS-NEW"].action == "create" and step.subtype == "aws"
    assert step.body == {
        "name": "AWS-NEW",
        "resource_tag_ids": [3],
        "dtls": 0,
        "auth_mode": "zen",
        "http_streaming_port": 7777,
        "dns_prefix": "aws-new",
        "aws_account_id": 2,
        "region": "us-east-1",
        "vpc": "vpc-1",
        "subnet": "subnet-a, subnet-b",
        "security_group": "sg-1",
        "key_pair": "kp-1",
        "instance_type": "c5.xlarge",
        "root_device_size": 30,
        "broadcaster_version": "18.13",
        "api_user": "admin",
        "api_password": "aws-api-secret",
        "activation_key": "aws-activation-secret",
    }


def test_new_aws_cluster_rules():
    missing = {k: v for k, v in NEW_AWS.items() if k not in ("vpc", "activation_key")}
    rows = [
        {**missing, "name": "NO-VPC"},
        {**NEW_AWS, "name": "BAD-ACCT", "aws_account": "nope"},
        {**NEW_AWS, "name": "GCP-NEW", "type": "GCP"},
    ]
    p = infra(plan(book(rows), aws_state()))
    errors = {k: " ".join(v.errors) for k, v in p.items()}
    assert "AWS VPC is required" in errors["NO-VPC"]
    assert "Activation key is required" in errors["NO-VPC"]
    assert "AWS account “nope” isn't in ZEN" in errors["BAD-ACCT"]
    assert "GCP clusters are created in ZEN Master" in errors["GCP-NEW"]


def test_existing_aws_clusters_are_only_checked():
    existing = {"id": 8, "name": "AWS-NEW", "aws_account_id": 2, "region": "us-east-1"}
    p = infra(
        plan(book([{**NEW_AWS, "instance_type": "m5.large"}]), aws_state(clusters=[existing]))
    )
    assert p["AWS-NEW"].action == "unchanged" and not p["AWS-NEW"].steps[0].body


def test_no_broadcasters_on_cloud_clusters():
    """ZEN launches a cloud cluster's broadcasters (EC2, billed): never from a workbook row."""
    existing = {"id": 8, "name": "AWS-OLD", "aws_account_id": 2, "region": "us-east-1"}
    rows = [
        {**NEW_BX, "name": "on-new", "cluster": "AWS-NEW"},
        {**NEW_BX, "name": "on-old", "cluster": "AWS-OLD"},
    ]
    p = infra(plan(book([NEW_AWS], rows), aws_state(clusters=[existing])))
    for name in ("on-new", "on-old"):
        assert p[name].action == "error"
        assert "ZEN Master launches its broadcasters" in " ".join(p[name].errors)


def test_apply_posts_an_aws_cluster_with_secrets_masked_in_the_audit(admin_client, account, zen):
    zen.lookups["/aws_accounts"] = list(AWS_ACCOUNTS)
    html = upload(admin_client, account, book([NEW_AWS]))
    assert "create 1 cluster" in " ".join(html.split())
    assert "aws-api-secret" not in html and "aws-activation-secret" not in html
    run = apply(admin_client, html)
    assert run.status == "done" and run.counts == {"created": 1}
    ((path, body),) = posts(zen)
    assert path == "/clusters/aws" and body["activation_key"] == "aws-activation-secret"
    snippets = " ".join(e.response_snippet or "" for e in db.session.query(AuditEvent))
    assert "aws-api-secret" not in snippets and "aws-activation-secret" not in snippets


def test_export_fills_aws_columns_without_secrets():
    res = wbk.export_rows(
        [],
        {"delivery": []},
        {},
        {
            "clusters": [
                {
                    "id": 8,
                    "name": "AWS-OLD",
                    "aws_account_id": 2,
                    "region": "us-east-1",
                    "vpc": "vpc-1",
                    "instance_type": "c5.xlarge",
                    "root_device_size": 30,
                    "broadcaster_version": "18.13.46943",
                    "api_user": "admin",
                    "api_password": "s3cret",
                    "activation_key": "s3cret",
                    "require_eip": 0,
                    "auth_mode": "zen",
                    "dtls": 1,
                }
            ],
            "aws_accounts": AWS_ACCOUNTS,
        },
    )
    (c,) = res.sheets["Clusters"]
    assert (c["type"], c["aws_account"], c["vpc"], c["root_disk"], c["require_eip"]) == (
        "AWS",
        "prod-aws",
        "vpc-1",
        30,
        "No",
    )
    assert c["auth_mode"] == "ZEN Master" and c["bx_api_user"] == "admin"
    assert "s3cret" not in repr(res.sheets)


def test_yes_no_cells_reach_zen_as_booleans():
    """A Yes cell is read as True, so it must not be compared with the text "Yes"."""
    row = {**NEW_AWS, "require_eip": "Yes", "log_scte": "Yes"}
    body = infra(plan(book([row]), aws_state()))["AWS-NEW"].steps[0].body
    assert body["require_eip"] is True and body["configure_scte_reports"] is True
    row = {**NEW_AWS, "require_eip": "No", "log_scte": "No"}
    body = infra(plan(book([row]), aws_state()))["AWS-NEW"].steps[0].body
    assert body["require_eip"] is False and body["configure_scte_reports"] is False
