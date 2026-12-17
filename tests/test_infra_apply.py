"""Manual clusters and broadcasters from the workbook (v0.0.40): plan, wait, apply."""

from __future__ import annotations

import io

import pytest

from app.models import AuditEvent, db
from app.zen import importer as imp
from app.zen import workbook as wbk
from tests.test_apply import DEFAULTS, apply, posts

NEW_CLUSTER = {
    "name": "MXC-NEW",
    "type": "Manual",
    "tags": "ops",
    "dtls": "Dual mode",
}
NEW_BX = {
    "cluster": "MXC-NEW",
    "name": "mxc-bx-1",
    "public_ip": "203.0.113.20",
    "private_ip": "10.0.0.20",
    "api_user": "admin",
    "api_password": "bx-api-secret",
    "remote_access": "bx-tunnel",
}


@pytest.fixture(autouse=True)
def inline(app):
    app.config["APPLY_INLINE"] = True


def book(clusters=(), bxs=(), paths=(), defaults=(DEFAULTS,)):
    return wbk.build(
        {
            "Clusters": list(clusters),
            "Broadcasters": list(bxs),
            "Paths": list(paths),
            "Defaults": list(defaults),
        }
    )


def state(clusters=(), bxs=(), remote=({"id": 5, "name": "bx-tunnel"},)):
    return imp.ZenState(
        sources=[],
        channel_groups={"delivery": []},
        target_groups={"srt": []},
        clusters=list(clusters) or [{"id": 7, "name": "us-east", "dns_prefix": "us-east"}],
        broadcasters=list(bxs) or [{"id": 70, "name": "bx-1", "broadcaster_cluster_id": 7}],
        tags=[{"id": 3, "name": "ops"}],
        profiles=[],
        remote_access=list(remote),
    )


def plan(data, zen_state=None):
    return imp.make_plan(imp.read_workbook(data), zen_state or state(), "acct")


def infra(p):
    return {x.path: x for x in p.infra}


def test_new_manual_cluster_body_and_defaults():
    p = plan(book([NEW_CLUSTER]))
    (c,) = p.infra
    assert c.action == "create" and p.ok
    body = c.steps[0].body
    assert body == {
        "name": "MXC-NEW",
        "resource_tag_ids": [3],
        "dtls": 1,
        "auth_mode": "zen",
        "http_streaming_port": 7777,
        "dns_prefix": "mxc-new",
    }


def test_new_cluster_rules():
    p = plan(
        book(
            [
                {"name": "A", "type": "Manual"},
                {
                    "name": "B",
                    "type": "Manual",
                    "tags": "ops",
                    "dtls": "Clear only",
                    "auth_mode": "Global password",
                },
                {"name": "us east", "type": "Manual", "tags": "ops", "dtls": "Clear only"},
                {"name": "C", "type": "Azure", "region": "eastus"},
            ]
        )
    )
    by = infra(p)
    assert "needs at least one tag" in " ".join(by["A"].errors)
    assert "DTLS is required" in " ".join(by["A"].errors)
    assert "needs a Global password" in " ".join(by["B"].errors)
    assert "DNS prefix “us-east” is already used" in " ".join(by["us east"].errors)
    assert "created in ZEN Master" in " ".join(by["C"].errors)
    assert not p.ok


def test_existing_clusters_are_checked_not_recreated():
    zen = state(
        clusters=[
            {
                "id": 7,
                "name": "us-east",
                "dns_prefix": "us-east",
                "auth_mode": "zen",
                "dtls": 1,
                "http_streaming_port": 7777,
                "resourceTags": [{"id": 3, "name": "ops"}],
            },
            {"id": 8, "name": "cloud", "aws_account_id": 2},
        ]
    )
    rows = [
        {"name": "us-east", "type": "Manual", "tags": "ops", "dtls": "DTLS only"},
        {"name": "cloud", "type": "AWS"},
    ]
    by = infra(plan(book(rows), zen))
    assert by["cloud"].action == "unchanged"
    step = by["us-east"].steps[0]
    assert step.action == "update" and ("DTLS", "1", "2") in [
        (c.field, c.old, c.new) for c in step.changes
    ]


def test_log_scte35_on_new_and_existing_clusters():
    from app.zen import apply as apply_mod

    (c,) = plan(book([{**NEW_CLUSTER, "log_scte": "Yes"}])).infra
    assert c.steps[0].body["configure_scte_reports"] is True
    (c,) = plan(book([NEW_CLUSTER])).infra
    assert "configure_scte_reports" not in c.steps[0].body  # blank: ZEN's default

    current = {
        "id": 7,
        "name": "us-east",
        "dns_prefix": "us-east",
        "auth_mode": "zen",
        "dtls": 1,
        "http_streaming_port": 7777,
        "resourceTags": [{"id": 3, "name": "ops"}],
    }
    row = {"name": "us-east", "type": "Manual", "tags": "ops", "log_scte": "Yes"}
    step = infra(plan(book([row]), state(clusters=[{**current, "configure_scte_reports": 0}])))[
        "us-east"
    ].steps[0]
    assert step.action == "update" and step.body["configure_scte_reports"] is True
    assert ("Log SCTE-35", "No", "Yes") in [(c.field, c.old, c.new) for c in step.changes]
    same = state(clusters=[{**current, "configure_scte_reports": 1}])
    assert infra(plan(book([row]), same))["us-east"].action == "unchanged"
    # A reply without the field says nothing about it: no change, nothing re-sent.
    assert infra(plan(book([row]), state(clusters=[current])))["us-east"].action == "unchanged"
    assert "configure_scte_reports" in apply_mod._update_fields("cluster")


def test_broadcaster_rules():
    p = plan(
        book(
            [NEW_CLUSTER],
            [
                NEW_BX,
                {**NEW_BX, "name": "no-creds", "api_user": None, "api_password": None},
                {**NEW_BX, "name": "bad-key", "remote_access": "nope"},
                {**NEW_BX, "name": "orphan", "cluster": "GHOST"},
            ],
        )
    )
    by = infra(p)
    assert by["mxc-bx-1"].action == "create"
    assert by["mxc-bx-1"].steps[0].body["broadcaster_cluster_id"] is None  # filled at apply
    assert by["mxc-bx-1"].steps[0].body["remote_access_key_id"] == 5
    assert "API user is required" in " ".join(by["no-creds"].errors)
    assert "SSH key “nope” isn't in ZEN" in " ".join(by["bad-key"].errors)
    assert "cluster “GHOST” isn't in ZEN" in " ".join(by["orphan"].errors)


def test_existing_broadcaster_updates_and_cant_move():
    zen = state(
        bxs=[
            {
                "id": 70,
                "name": "bx-1",
                "broadcaster_cluster_id": 7,
                "private_ip": "10.0.0.1",
                "status": {"ip": "198.51.100.1"},
            }
        ]
    )
    row = {"cluster": "us-east", "name": "bx-1", "public_ip": "198.51.100.9"}
    (b,) = plan(book([], [row]), zen).infra
    assert b.action == "update" and ("Public IP", "198.51.100.1", "198.51.100.9") in [
        (c.field, c.old, c.new) for c in b.steps[0].changes
    ]
    zen.clusters.append({"id": 9, "name": "other"})
    (moved,) = plan(book([], [{**row, "cluster": "other"}]), zen).infra
    assert moved.action == "error" and "can't move a broadcaster" in " ".join(
        moved.steps[0].messages
    )


def test_paths_on_a_new_cluster_wait():
    path = {"path": "p1", "cluster": "MXC-NEW", "source": "S1", "source_port": 40001}
    d = {**DEFAULTS, "cluster": "MXC-NEW", "source_broadcaster": "mxc-bx-1"}
    p = plan(book([NEW_CLUSTER], [NEW_BX], [path], [d]))
    (only,) = p.paths
    assert only.action == "waits" and "MXC-NEW is created by this workbook" in only.waits
    assert p.ok and p.waiting == 1


def test_paths_on_a_new_broadcaster_in_an_existing_cluster_wait():
    bx = {**NEW_BX, "cluster": "us-east", "name": "bx-new"}
    path = {
        "path": "p1",
        "cluster": "us-east",
        "source": "S1",
        "source_port": 40001,
        "source_broadcaster": "bx-new",
    }
    p = plan(book([], [bx], [path], [{**DEFAULTS}]))
    assert p.paths[0].action == "waits" and p.ok


# ---- through the pages, against the fake ZEN ----------------------------------------------


def upload(client, account, data):
    resp = client.post(
        "/admin/workbook/plan",
        data={"account_id": account.id, "workbook": (io.BytesIO(data), "infra.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def test_apply_creates_cluster_then_broadcaster(admin_client, account, zen):
    path = {"path": "p1", "cluster": "MXC-NEW", "source": "S1", "source_port": 40001}
    d = {**DEFAULTS, "cluster": "MXC-NEW", "tags": "ops", "source_broadcaster": "mxc-bx-1"}
    html = upload(admin_client, account, book([NEW_CLUSTER], [NEW_BX], [path], [d]))
    flat = " ".join(html.split())
    assert "· create 1 cluster<" in flat and "· create 1 broadcaster<" in flat
    assert "Waits: cluster MXC-NEW is created by this workbook" in flat
    run = apply(admin_client, html)
    assert run.status == "done" and run.counts == {"created": 2}
    sent = posts(zen)
    assert [p for p, _ in sent] == ["/clusters/manual", "/broadcasters"]
    cluster_id = next(i.zen_id for i in run.items if i.kind == "cluster")
    assert sent[1][1]["broadcaster_cluster_id"] == cluster_id
    snippets = " ".join(e.response_snippet or "" for e in db.session.query(AuditEvent))
    assert "bx-api-secret" not in snippets
    # Planning again: the infra is unchanged and the path is ready.
    html = upload(admin_client, account, book([NEW_CLUSTER], [NEW_BX], [path], [d]))
    p = " ".join(html.split())
    assert "Waits:" not in p and "create 1 source" in p


def test_export_round_trips_cluster_settings_without_passwords():
    res = wbk.export_rows(
        [],
        {"delivery": []},
        {},
        {
            "clusters": [
                {
                    "id": 1,
                    "name": "m",
                    "dns_prefix": "m",
                    "auth_mode": "zen",
                    "dtls": 2,
                    "http_streaming_port": 7777,
                    "configure_scte_reports": 1,
                    "resourceTags": [{"name": "ops"}],
                }
            ],
            "broadcasters": [
                {
                    "id": 2,
                    "name": "b",
                    "broadcaster_cluster_id": 1,
                    "is_backup": 1,
                    "api_user": "admin",
                    "api_password": "s3cret",
                    "remote_access_key_id": 5,
                    "status": {"ip": "1.2.3.4"},
                }
            ],
            "ssh_keys": [{"id": 5, "name": "bx-tunnel"}],
        },
    )
    (c,) = res.sheets["Clusters"]
    assert (c["type"], c["auth_mode"], c["dtls"], c["http_port"], c["tags"], c["log_scte"]) == (
        "Manual",
        "ZEN Master",
        "DTLS only",
        7777,
        "ops",
        "Yes",
    )
    (b,) = res.sheets["Broadcasters"]
    assert (b["role"], b["api_user"], b["remote_access"], b["public_ip"]) == (
        "Backup",
        "admin",
        "bx-tunnel",
        "1.2.3.4",
    )
    assert "api_password" not in b and "s3cret" not in repr(res.sheets)


def test_broadcaster_keys_are_ssh_keys_not_remote_access_profiles(account, zen):
    """remote_access_key_id is an SSH tunnel key (GET /access_keys), not a
    Remote Access profile (GET /remote_access)."""
    from app.zen.sync import client_for

    zen_state = imp.read_zen(client_for(account))
    assert [k["name"] for k in zen_state.remote_access] == ["bx-tunnel"]
    bxs = [NEW_BX, {**NEW_BX, "name": "profile-name", "remote_access": "bx-profile"}]
    by = infra(plan(book([NEW_CLUSTER], bxs), zen_state))
    assert by["mxc-bx-1"].steps[0].body["remote_access_key_id"] == 5
    assert "SSH key “bx-profile” isn't in ZEN" in " ".join(by["profile-name"].errors)


def test_plan_tiles_count_cluster_and_broadcaster_rows(admin_client, account, zen):
    """A workbook with only infra rows shows its creates in the summary tiles."""
    p = plan(book([NEW_CLUSTER], [NEW_BX]))
    assert p.path_counts()["create"] == 0
    assert p.row_counts()["create"] == 2
    html = " ".join(upload(admin_client, account, book([NEW_CLUSTER], [NEW_BX])).split())
    assert '<span class="plan__num">0</span> paths' in html
    assert '<span class="plan__num">2</span> rows on Clusters, Broadcasters' in html
    assert '<span class="plan__num">2</span> create' in html


BAD_AWS = {
    "name": "AWS-BAD",
    "type": "AWS",
    "region": "us-east-1",
    "tags": "ops",
    "dtls": "Dual mode",
}


def _apply_parts(client, html, parts, dry_run=False):
    from tests.test_apply import form_fields

    data = {**form_fields(html), "parts": list(parts), "dry_run": "1" if dry_run else "0"}
    return client.post("/admin/workbook/apply", data=data)


def test_a_part_applies_without_the_rows_with_errors(admin_client, account, zen):
    """A cluster row with errors no longer stops the rest: Clusters can be applied alone."""
    html = upload(admin_client, account, book([NEW_CLUSTER, BAD_AWS], [NEW_BX]))
    flat = " ".join(html.split())
    assert "Apply to ZEN Master" in flat and "1 row with errors left out" in flat
    assert 'value="Clusters" checked' in flat and 'value="Broadcasters" checked' in flat
    resp = _apply_parts(admin_client, html, ["Clusters"])
    assert resp.status_code == 302
    assert [p for p, _ in posts(zen)] == ["/clusters/manual"]  # not AWS-BAD, no broadcaster


def test_a_part_without_what_it_needs_is_skipped_with_the_reason(admin_client, account, zen):
    from app.models import ApplyRun

    html = upload(admin_client, account, book([NEW_CLUSTER], [NEW_BX]))
    resp = _apply_parts(admin_client, html, ["Broadcasters"])
    run = db.session.get(ApplyRun, int(resp.headers["Location"].rstrip("/").split("/")[-1]))
    assert posts(zen) == []
    (item,) = run.items
    assert item.outcome == "skipped" and "cluster MXC-NEW isn't in this apply" in item.message


def test_a_blocked_part_cant_be_ticked_or_applied(admin_client, account, zen):
    dupe = [DEFAULTS, DEFAULTS]  # a second Defaults row for one cluster stops Paths
    html = upload(admin_client, account, book([NEW_CLUSTER], paths=[], defaults=dupe))
    flat = " ".join(html.split())
    assert 'value="Clusters" checked' in flat
    resp = _apply_parts(admin_client, html, ["Clusters", "Paths"])
    assert resp.status_code == 200 and "applied until its problems are fixed" in resp.get_data(
        as_text=True
    )
    assert posts(zen) == []
    resp = _apply_parts(admin_client, html, [])
    assert "Tick at least one part" in resp.get_data(as_text=True) and posts(zen) == []


def test_rows_with_errors_count_as_errors_and_say_why():
    p = plan(book([NEW_CLUSTER, BAD_AWS], [{**NEW_BX, "name": "bx-aws", "cluster": "AWS-BAD"}]))
    assert p.counts()["cluster"] == {**p.counts()["cluster"], "create": 1, "error": 1}
    by = infra(p)
    assert by["bx-aws"].errors == ["cluster “AWS-BAD” has errors on the Clusters sheet"]
    assert [x["name"] for x in p.parts() if x["ready"]] == ["Clusters"]
