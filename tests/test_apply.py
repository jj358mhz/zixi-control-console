"""Workbook apply (v0.0.37): plan → dry run / apply → results, against the fake ZEN."""

from __future__ import annotations

import io
import re

import pytest
from openpyxl import load_workbook

from app.models import ApplyRun, AuditEvent, WorkbookUpload, db
from app.zen import apply as applier
from app.zen import workbook as wbk
from tests.conftest import login

DEFAULTS = {
    "cluster": "us-east",
    "tags": "ops",
    "source_mode": wbk.SOURCE_LISTENER,
    "source_broadcaster": "bx-1",
    "source_latency": 1000,
    "source_max_bitrate": 15,
    "target_mode": wbk.TARGET_LISTENER,
    "target_latency": 1000,
    "target_encryption": "aes256",
}
ROWS = [
    # A feed: ABC's source and its channel, waiting for slicers.
    {
        "path": "abc",
        "cluster": "us-east",
        "source": "ABC-IN",
        "source_port": 40005,
        "channel": "ABC-CH",
    },
    # Two slicers that start on ABC's channel.
    {
        "path": "s1",
        "cluster": "us-east",
        "source": "ABC-IN",
        "source_port": 40005,
        "channel": "ABC-CH",
        "target": "SLCE001",
        "target_port": 45005,
        "target_passphrase": "slicer-pass-secret",
    },
    {
        "path": "s2",
        "cluster": "us-east",
        "source": "ABC-IN",
        "source_port": 40005,
        "channel": "ABC-CH",
        "target": "SLCE002",
        "target_port": 45010,
        "target_passphrase": "slicer-pass-secret",
    },
    # A router input with no channel yet.
    {"path": "cbs", "cluster": "us-east", "source": "CBS-IN", "source_port": 40010},
]


@pytest.fixture(autouse=True)
def inline(app):
    app.config["APPLY_INLINE"] = True


def plan_page(client, account, rows=ROWS):
    data = wbk.build({"Paths": rows, "Defaults": [DEFAULTS]})
    resp = client.post(
        "/admin/workbook/plan",
        data={"account_id": account.id, "workbook": (io.BytesIO(data), "team-a.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def form_fields(html):
    upload = re.search(r'name="upload_id" value="(\d+)"', html).group(1)
    fp = re.search(r'name="fingerprint" value="([0-9a-f]+)"', html).group(1)
    ticked = [p for p, on in re.findall(r'name="parts" value="(\w+)"\s*(checked)?', html) if on]
    return {"upload_id": upload, "fingerprint": fp, "parts": ticked}


def apply(client, html, dry_run=False):
    resp = client.post(
        "/admin/workbook/apply", data={**form_fields(html), "dry_run": "1" if dry_run else "0"}
    )
    assert resp.status_code == 302, resp.get_data(as_text=True)[:500]
    run_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    return db.session.get(ApplyRun, run_id)


def posts(zen):
    return [(c[1], c[2]) for c in zen.calls if c[0] == "POST"]


def test_plan_offers_apply_and_stores_the_upload_encrypted(admin_client, account, zen):
    html = plan_page(admin_client, account)
    assert "Apply to ZEN Master" in html and "Dry run" in html
    assert "· create 2 sources, 1 channel, 2 targets" in " ".join(html.split())
    row = db.session.query(WorkbookUpload).one()
    assert b"slicer-pass-secret" not in row.data_encrypted.encode()


def test_apply_creates_in_dependency_order(admin_client, account, zen):
    run = apply(admin_client, plan_page(admin_client, account))
    assert run.status == "done" and not run.dry_run and run.error is None
    assert run.counts == {"created": 5}
    sent = posts(zen)
    paths = [p for p, _ in sent]
    assert paths[:2] == ["/sources/srtPushListener", "/sources/srtPushListener"]
    assert paths[2:] == ["/channels/passthrough", "/targets/srt", "/targets/srt"]
    ids = {i.name: i.zen_id for i in run.items}
    channel_body = sent[2][1]
    assert channel_body["sources"] == [{"source_id": ids["ABC-IN"], "primary": True}]
    assert {b["passthrough_channel_id"] for _, b in sent[3:]} == {ids["ABC-CH"]}
    assert sent[3][1]["password"] == "slicer-pass-secret"
    # The rows' ids, for the download; the source-only row has no channel or target.
    assert run.rows["4"] == [ids["ABC-IN"], ids["ABC-CH"], ids["SLCE001"]]
    assert run.rows["6"] == [ids["CBS-IN"], None, None]


def test_apply_is_audited_without_secrets(admin_client, account, zen):
    apply(admin_client, plan_page(admin_client, account))
    events = db.session.query(AuditEvent).filter(AuditEvent.action.like("%workbook%")).all()
    assert len(events) == 5 and all(e.status_code == 200 for e in events)
    assert not any("slicer-pass-secret" in (e.response_snippet or "") for e in events)
    page = admin_client.get("/admin/workbook").get_data(as_text=True)
    assert "Apply #" in page and "team-a.xlsx" in page


def test_rerun_finds_everything_unchanged(admin_client, account, zen):
    apply(admin_client, plan_page(admin_client, account))
    html = plan_page(admin_client, account)
    assert "nothing to apply" in html and "Apply to ZEN Master" not in html


def test_dry_run_sends_nothing(admin_client, account, zen):
    run = apply(admin_client, plan_page(admin_client, account), dry_run=True)
    assert run.dry_run and run.counts == {"would_create": 5} and posts(zen) == []
    page = admin_client.get(f"/admin/workbook/runs/{run.id}").get_data(as_text=True)
    assert "nothing was sent to ZEN Master" in page and "with ZEN IDs" not in page


def test_a_failed_source_skips_what_depends_on_it(admin_client, account, zen):
    html = plan_page(admin_client, account)
    real_handle = zen.handle

    def flaky(method, url, **kw):
        body = kw.get("json") or {}
        if method == "POST" and body.get("name") == "ABC-IN":
            from tests.fake_zen import FakeResponse

            zen.calls.append((method, url, body))
            return FakeResponse(400, {"success": False, "message": "Port in use"})
        return real_handle(method, url, **kw)

    zen.handle = flaky
    run = apply(admin_client, html)
    by = {i.name: i for i in run.items}
    assert by["ABC-IN"].outcome == "failed" and "Port in use" in by["ABC-IN"].message
    assert by["ABC-CH"].outcome == "skipped" and "source ABC-IN failed" in by["ABC-CH"].message
    assert by["SLCE001"].outcome == "skipped" and by["CBS-IN"].outcome == "created"
    page = admin_client.get(f"/admin/workbook/runs/{run.id}").get_data(as_text=True)
    assert "Done, with problems" in page and "applying again only does the rest" in page


def test_zen_changed_since_the_plan_stops_apply(admin_client, account, zen):
    from tests.fake_zen import source

    html = plan_page(admin_client, account)
    zen.sources.append(source(77, "ABC-IN", srt_mode="push", listening_port=40005))
    resp = admin_client.post("/admin/workbook/apply", data={**form_fields(html), "dry_run": "0"})
    assert resp.status_code == 200 and "ZEN Master changed since you planned" in resp.get_data(
        as_text=True
    )
    assert db.session.query(ApplyRun).count() == 0 and posts(zen) == []


def test_download_fills_zen_ids(admin_client, account, zen):
    run = apply(admin_client, plan_page(admin_client, account))
    resp = admin_client.get(f"/admin/workbook/runs/{run.id}/workbook.xlsx")
    assert resp.status_code == 200 and "team-a-with-ids.xlsx" in resp.headers["Content-Disposition"]
    ws = load_workbook(io.BytesIO(resp.data))["Paths"]
    cols = {c.value: c.column for c in ws[1]}
    ids = {i.name: i.zen_id for i in run.items}
    assert ws.cell(4, cols["ZEN target ID"]).value == ids["SLCE001"]
    assert ws.cell(6, cols["ZEN source ID"]).value == ids["CBS-IN"]
    assert ws.cell(6, cols["ZEN channel ID"]).value is None


def test_expired_upload_and_access(admin_client, client, account, zen, make_user):
    resp = admin_client.post(
        "/admin/workbook/apply", data={"upload_id": 999, "fingerprint": "x", "dry_run": "1"}
    )
    assert resp.status_code == 302
    assert "has expired" in admin_client.get("/admin/workbook").get_data(as_text=True)
    admin_client.post("/auth/logout")
    make_user("op@example.com", "operator-pass-1", accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    assert client.post("/admin/workbook/apply", data={"upload_id": 1}).status_code == 403
    assert client.get("/admin/workbook/runs/1").status_code == 403


def test_update_sends_only_updatable_fields():
    from app.zen.importer import UPDATE, Step

    step = Step("target", "T", UPDATE, 5, body={"name": "T", "pull_mode": True, "port": 1})
    body = applier._body(step, 9)
    assert "pull_mode" not in body and body["passthrough_channel_id"] == 9 and body["port"] == 1


def test_unencrypted_target_leaves_encryption_out(admin_client, account, zen):
    rows = [{**ROWS[1], "target_passphrase": None, "target_encryption": "none"}]
    run = apply(admin_client, plan_page(admin_client, account, rows))
    target_body = next(b for p, b in posts(zen) if p == "/targets/srt")
    assert "encryption" not in target_body and run.counts == {"created": 3}


def test_turning_encryption_off_is_refused_in_the_plan(admin_client, account, zen):
    from tests.fake_zen import channel, source, target

    zen.sources.append(
        source(
            60,
            "ABC-IN",
            srt_mode="push",
            listening_port=40005,
            target_broadcaster_id=70,
            broadcaster_cluster_id=7,
        )
    )
    zen.channels["delivery"].append(channel(61, "ABC-CH", source_id=60))
    zen.targets["srt"].append(
        target(62, "SLCE001", channel_id=61, pull_mode=1, port=45005, encryption="aes256")
    )
    from app.zen.sync import sync_account

    sync_account(account)
    html = plan_page(
        admin_client, account, [{**ROWS[1], "target_encryption": "none", "target_passphrase": None}]
    )
    assert (
        "can&#39;t turn a target&#39;s encryption off" in html
        or "can't turn a target's encryption off" in html
    )


def test_refusals_show_zens_own_words():
    from app.zen.client import ZenAPIError

    body = (
        '{"error": "Invalid Parameters", "schemaIssues": [{"message": "Invalid enum value", '
        '"path": ["body", "encryption"]}], "success": false}'
    )
    err = ZenAPIError("ZEN Master answered HTTP 400", 400, body)
    assert (
        applier.zen_reason(err) == "Invalid Parameters; encryption: Invalid enum value (HTTP 400)"
    )
    assert applier.zen_reason(ZenAPIError("timeout")) == "timeout"
    unauthorized = ZenAPIError("x", 500, '{"error": "Unauthorized", "success": false}')
    assert applier.zen_reason(unauthorized) == "Unauthorized (HTTP 500)"
