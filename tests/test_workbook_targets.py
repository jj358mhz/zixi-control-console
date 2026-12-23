"""The Targets sheet: one row per output, starting on a channel from Paths or ZEN."""

from __future__ import annotations

import io

from openpyxl import load_workbook

from app.models import ApplyRun, db
from app.zen import workbook as wbk
from tests.test_apply import DEFAULTS as APPLY_DEFAULTS
from tests.test_apply import apply, form_fields, inline, posts  # noqa: F401 - inline: fixture
from tests.test_importer import DEFAULTS, plan, zen_channel, zen_source, zen_state, zen_target


def feed(n=1, **kw):
    """A source and its channel on Paths, no target."""
    return {
        "path": f"feed-{n}",
        "cluster": "east",
        "source": f"FEED-{n}",
        "source_port": 40000 + n,
        "channel": f"FEED-{n}-CH",
        **kw,
    }


def out(n, channel="FEED-1-CH", **kw):
    """A slicer's input on the Targets sheet."""
    return {
        "target": f"SLCE{n:03d}",
        "cluster": "east",
        "channel": channel,
        "target_port": 45000 + 5 * n,
        "target_passphrase": "slicer-pass-secret",
        **kw,
    }


def book(paths=(), targets=(), defaults=(DEFAULTS,)) -> bytes:
    return wbk.build({"Paths": list(paths), "Targets": list(targets), "Defaults": list(defaults)})


def test_many_targets_start_on_one_channel_without_repeating_the_source():
    p = plan(book([feed()], [out(1), out(2), out(3)]))
    assert p.ok, [(x.path, x.errors) for x in p.paths]
    rows = [x for x in p.paths if x.sheet == "Targets"]
    assert [x.path for x in sorted(rows, key=lambda x: x.row)] == ["SLCE001", "SLCE002", "SLCE003"]
    tg = rows[0].steps[0]
    assert tg.kind == "target" and tg.action == "create"
    assert tg.after == "FEED-1-CH"  # apply creates the channel first
    assert "starts on FEED-1-CH" in tg.messages
    assert tg.body["port"] == 45005 and tg.body["encryption"] == "aes256"
    assert tg.body["resource_tag_ids"] == [1] and tg.body["latency"] == 1000
    # One source and one channel to create, three targets.
    counts = p.counts()
    assert (counts["source"]["create"], counts["channel"]["create"]) == (1, 1)
    assert counts["target"]["create"] == 3


def test_a_target_can_start_on_a_channel_already_in_zen():
    state = zen_state(
        sources=[zen_source(500, "ABC-IN")], channels=[zen_channel(600, "ABC-CH", 500)]
    )
    p = plan(book([], [out(1, channel="ABC-CH")]), state)
    assert p.ok, [x.errors for x in p.paths]
    tg = p.paths[0].steps[0]
    assert tg.body["passthrough_channel_id"] == 600 and tg.after is None


def test_an_existing_target_stays_on_the_channel_the_router_put_it_on():
    state = zen_state(
        sources=[zen_source(500, "ABC-IN"), zen_source(501, "CBS-IN", listening_port=40002)],
        channels=[zen_channel(600, "ABC-CH", 500), zen_channel(601, "CBS-CH", 501)],
        # The router has moved SLCE001 to CBS.
        targets=[zen_target(700, "SLCE001", 601, port=45005)],
    )
    p = plan(book([], [out(1, channel="ABC-CH", target_passphrase=None)]), state)
    tg = p.paths[0].steps[0]
    assert tg.action == "unchanged", tg.changes
    # A real change updates the target but still doesn't move it.
    p = plan(
        book([], [out(1, channel="ABC-CH", target_latency=2000, target_passphrase=None)]), state
    )
    tg = p.paths[0].steps[0]
    assert tg.action == "update"
    assert [c.field for c in tg.changes] == ["Latency (ms)"]
    assert "passthrough_channel_id" not in tg.body


def test_targets_sheet_mistakes():
    west = dict(DEFAULTS, cluster="west", source_broadcaster="bx-west")
    state = zen_state(
        sources=[zen_source(500, "W-IN", broadcaster_cluster_id=99, target_broadcaster_id=30000)],
        channels=[zen_channel(600, "W-CH", 500, broadcaster_cluster_id=99)],
    )
    targets = [
        out(1, channel="NOWHERE"),
        out(2, channel="W-CH"),  # in ZEN, but on west
        out(3, target_port=None),
        out(4, target="SLCE004", target_port=45900),
        out(5, target="SLCE004", target_port=45905),  # same name again
        out(6, target_port=45900),  # SLCE004's port, same cluster
        out(7, target="ON-PATHS", target_port=45910),
        out(8, cluster="nowhere"),
    ]
    paths = [
        feed(),
        feed(2, target="ON-PATHS", target_port=45950, target_passphrase="x" * 10),
    ]
    p = plan(book(paths, targets, (DEFAULTS, west)), state)
    by_row = {x.row: x for x in p.paths if x.sheet == "Targets"}

    def said(n):
        x = by_row[n + 2]
        return " ".join(x.errors + [m for s in x.steps for m in s.messages])

    assert "channel “NOWHERE” isn't on the Paths sheet or in ZEN" in said(1)
    assert "channel “W-CH” is on cluster west in ZEN" in said(2)
    assert "Target port is required" in said(3)
    assert "target name repeats Targets row 6" in said(5)
    assert "listening port 45900 in cluster east is also used by" in said(6)
    assert "target name is also on Paths row 4" in said(7)
    assert "cluster “nowhere” has no Defaults row" in said(8)


def test_a_target_waits_for_a_channel_on_a_cluster_this_workbook_creates():
    new = {"name": "new-1", "type": "Manual", "tags": "team-a", "dtls": "Dual mode"}
    d_new = dict(DEFAULTS, cluster="new-1")
    data = wbk.build(
        {
            "Clusters": [new],
            "Defaults": [DEFAULTS, d_new],
            "Paths": [feed(cluster="new-1")],
            "Targets": [out(1), out(2, cluster="new-1")],
        }
    )
    p = plan(data)
    rows = {x.path: x for x in p.paths if x.sheet == "Targets"}
    # SLCE001 is on east, but its channel is on new-1: that row waits first.
    assert rows["SLCE001"].waits == "its channel FEED-1-CH waits (Paths row 3)"
    assert rows["SLCE002"].waits == "cluster new-1 is created by this workbook"


def test_old_workbooks_without_a_targets_sheet_still_plan():
    data = wbk.build({"Paths": [feed()], "Defaults": [DEFAULTS]})
    wb = load_workbook(io.BytesIO(data))
    del wb["Targets"]
    buf = io.BytesIO()
    wb.save(buf)
    p = plan(buf.getvalue())
    assert p.ok and [x.sheet for x in p.paths] == ["Paths"]


# ---- through the console, against the fake ZEN ----------------------------------------

ABC = {"path": "abc", "cluster": "us-east", "source": "ABC-IN", "source_port": 40005}
ABC_CH = dict(ABC, channel="ABC-CH")


def slicer(n, **kw):
    return {
        "target": f"SLCE{n:03d}",
        "cluster": "us-east",
        "channel": "ABC-CH",
        "target_port": 45000 + 5 * n,
        "target_passphrase": "slicer-pass-secret",
        **kw,
    }


def upload(client, account, paths, targets):
    data = wbk.build({"Paths": paths, "Targets": targets, "Defaults": [APPLY_DEFAULTS]})
    resp = client.post(
        "/admin/workbook/plan",
        data={"account_id": account.id, "workbook": (io.BytesIO(data), "team-a.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def test_apply_creates_the_channel_then_its_targets(admin_client, account, zen):
    html = upload(admin_client, account, [ABC_CH], [slicer(1), slicer(2)])
    flat = " ".join(html.split())
    assert "Targets row 3" in flat and 'value="Targets" checked' in flat
    run = apply(admin_client, html)
    assert run.status == "done" and run.counts == {"created": 4}, run.items
    sent = posts(zen)
    assert [p for p, _ in sent] == [
        "/sources/srtPushListener",
        "/channels/passthrough",
        "/targets/srt",
        "/targets/srt",
    ]
    ids = {i.name: i.zen_id for i in run.items}
    assert {b["passthrough_channel_id"] for p, b in sent if p == "/targets/srt"} == {ids["ABC-CH"]}

    # The download fills each Targets row's ZEN target ID.
    resp = admin_client.get(f"/admin/workbook/runs/{run.id}/workbook.xlsx")
    ws = load_workbook(io.BytesIO(resp.data))["Targets"]
    col = {c.value: c.column for c in ws[1]}["ZEN target ID"]
    assert [ws.cell(r, col).value for r in (3, 4)] == [ids["SLCE001"], ids["SLCE002"]]

    # Planned again, everything is there.
    assert "nothing to apply" in upload(admin_client, account, [ABC_CH], [slicer(1), slicer(2)])


def test_targets_alone_skip_a_starting_channel_that_isnt_in_this_apply(admin_client, account, zen):
    from tests.test_infra_apply import _apply_parts

    html = upload(admin_client, account, [ABC_CH], [slicer(1)])
    resp = _apply_parts(admin_client, html, ["Targets"])
    run = db.session.get(ApplyRun, int(resp.headers["Location"].rstrip("/").split("/")[-1]))
    assert posts(zen) == []
    (item,) = run.items
    assert item.outcome == "skipped" and "channel ABC-CH isn't in this apply" in item.message

    # Once the channel exists, Targets applies on its own.
    apply(admin_client, upload(admin_client, account, [ABC_CH], []))
    html = upload(admin_client, account, [ABC_CH], [slicer(1)])
    resp = _apply_parts(admin_client, html, ["Targets"])
    assert resp.status_code == 302
    assert [p for p, _ in posts(zen)][-1] == "/targets/srt"


def test_export_writes_targets_and_plans_back_unchanged():
    srcs = [zen_source(500, "ABC-IN", listening_port=40005)]
    chans = [zen_channel(600, "ABC-CH", 500)]
    tgts = [
        zen_target(700, "SLCE001", 600, port=45005),
        zen_target(701, "SLCE002", 600, port=45010),
    ]
    lookups = {
        "clusters": [{"id": 4328, "name": "east"}],
        "broadcasters": [{"id": 20885, "name": "bx-5", "broadcaster_cluster_id": 4328}],
        "tags": [{"id": 1, "name": "team-a"}],
    }
    out_ = wbk.export_rows(srcs, {"delivery": chans}, {"srt": tgts}, lookups)
    (row,) = out_.sheets["Paths"]
    assert (row["source"], row["channel"], row.get("target")) == ("ABC-IN", "ABC-CH", None)
    assert [(t["target"], t["channel"], t["target_port"]) for t in out_.sheets["Targets"]] == [
        ("SLCE001", "ABC-CH", 45005),
        ("SLCE002", "ABC-CH", 45010),
    ]
    p = plan(wbk.build(out_.sheets), zen_state(sources=srcs, channels=chans, targets=tgts))
    assert p.ok, [(x.path, x.errors) for x in p.paths]
    actions = {(s.kind, s.name): s.action for x in p.paths for s in x.steps}
    assert set(actions.values()) == {"unchanged"}, actions
    assert ("target", "SLCE002") in actions and not p.not_in_sheet
