"""Zixi push sources in the workbook: another ZEN broadcaster pushes a source to this cluster."""

from __future__ import annotations

import io

from app.zen import apply as zapply
from app.zen import workbook as wbk
from tests.test_apply import DEFAULTS as APPLY_DEFAULTS
from tests.test_apply import apply, inline, posts  # noqa: F401 - inline: fixture
from tests.test_importer import DEFAULTS, book, path, plan, zen_source, zen_state

PUSH = wbk.SOURCE_ZIXI_PUSH
WEST = {**DEFAULTS, "cluster": "west", "source_broadcaster": "bx-west"}


def origin(**kw):
    """The source on the east cluster that bx-5 pushes west."""
    return zen_source(500, "SRC-1", **kw)


def push(**kw):
    """The pushed copy on the west cluster, with its channel."""
    return {
        "path": "west-1",
        "cluster": "west",
        "source": "WEST-SRC-1",
        "source_mode": PUSH,
        "source_push_from": "SRC-1",
        "source_latency": 3000,
        "channel": "WEST-CH-1",
        **kw,
    }


def two_clusters(rows):
    return book(rows, defaults=(DEFAULTS, WEST))


def errors(p):
    return {x.path: " ".join(x.errors) for x in p.paths}


def test_zixi_push_plans_a_broadcaster_push_source():
    p = plan(two_clusters([push()]), zen_state(sources=[origin()]))
    assert p.ok, errors(p)
    src = p.paths[0].steps[0]
    assert src.action == "create"
    body = src.body
    assert body["broadcaster_id"] == 20885  # the origin's broadcaster sends it
    assert body["input_id"] == "SRC-1"  # the origin's name
    assert body["latency"] == 3000 and body["encryption"] == "auto"
    assert body["broadcaster_cluster_id"] == 99 and body["target_broadcaster_id"] == 30000
    for absent in ("srt_mode", "listening_port", "remote_host", "max_bitrate", "password"):
        assert absent not in body
    assert zapply.create_path(src) == "/sources/broadcasterPush"
    assert "protocol" not in zapply._body(src, None)  # it only routes the request


def test_push_of_a_source_this_workbook_creates():
    rows = [path(1, source="SRC-1", channel="SRC-1"), push()]
    p = plan(two_clusters(rows))
    assert p.ok, errors(p)
    by = {x.path: x for x in p.paths}
    assert by["p1"].action == "create" and by["west-1"].action == "create"
    src = by["west-1"].steps[0]
    # Its broadcaster comes from the origin's row (here its cluster's Defaults: bx-5),
    # and apply creates the origin first.
    assert src.body["broadcaster_id"] == 20885 and src.body["input_id"] == "SRC-1"
    assert src.after == "SRC-1"
    assert "source_id" not in zapply._body(src, 777)  # not a demux: no source_id
    # If that source's rows all have errors, the push row says so.
    broken = [path(1, source="SRC-1", channel="SRC-1", source_port=None), push()]
    errs = errors(plan(two_clusters(broken)))
    assert "its Push from source “SRC-1” has errors on Paths row" in errs["west-1"]


def test_push_waits_when_the_origins_cluster_is_new():
    new = {"name": "new-1", "type": "Manual", "tags": "other", "dtls": "Dual mode"}
    data = wbk.build(
        {
            "Clusters": [new],
            "Defaults": [DEFAULTS, WEST, {**DEFAULTS, "cluster": "new-1"}],
            "Paths": [path(1, source="SRC-1", channel="SRC-1", cluster="new-1"), push()],
        }
    )
    by = {x.path: x for x in plan(data).paths}
    assert by["p1"].waits == "cluster new-1 is created by this workbook"
    assert "on cluster new-1, created by this workbook" in by["west-1"].waits


def test_zixi_push_mistakes():
    rows = [
        push(path="no-from", source="A", channel="A-CH", source_push_from=None),
        push(path="ports", source="B", channel="B-CH", source_port=2088, source_host="h"),
        push(path="nowhere", source="C", channel="C-CH", source_push_from="NOPE"),
        push(path="same", source="D", channel="D-CH", cluster="east", source_broadcaster="bx-5"),
        push(path="self", source="SRC-1", channel="E-CH"),
        path(9, source_push_from="SRC-1"),
    ]
    errs = errors(plan(two_clusters(rows), zen_state(sources=[origin()])))
    assert "a Zixi push source needs Push from" in errs["no-from"]
    assert "takes no Source port, Source remote host; leave them blank" in errs["ports"]
    assert "Push from “NOPE” isn't a source on this sheet or in ZEN" in errs["nowhere"]
    assert "a push crosses clusters" in errs["same"]
    assert "a source can't push itself" in errs["self"]
    assert "Push from is for Zixi push sources" in errs["p9"]
    assert "Source port is required" not in errs["no-from"]


def test_push_needs_the_origin_on_a_named_broadcaster():
    loose = origin(target_broadcaster_id=-1)
    errs = errors(plan(two_clusters([push()]), zen_state(sources=[loose])))
    assert "isn't on one named broadcaster" in errs["west-1"]
    # On the sheet too: a demux origin left on "Prefer primary".
    rows = [
        path(1, source="MPTS", channel=None, target=None),
        path(
            2,
            source="SRC-1",
            channel="SRC-1",
            source_port=None,
            source_passphrase=None,
            source_mode=None,
            source_demux="MPTS",
            source_program=1,
            source_broadcaster="Prefer primary",
        ),
        push(),
    ]
    errs = errors(plan(two_clusters(rows)))
    assert "isn't on one named broadcaster" in errs["west-1"]


def test_existing_push_source_updates_and_name_clash():
    have = zen_source(
        700,
        "WEST-SRC-1",
        type="zixi_push",
        protocol="zixi_push",
        srt_mode=None,
        listening_port=None,
        broadcaster_id=1,  # pushed by some other broadcaster
        input_id="SRC-1",
        latency=3000,
        target_broadcaster_id=30000,
        broadcaster_cluster_id=99,
        max_bitrate=None,
    )
    p = plan(two_clusters([push()]), zen_state(sources=[origin(), have]))
    src = p.paths[0].steps[0]
    assert src.action == "update" and src.zen_id == 700
    assert [c.field for c in src.changes] == ["Pushed by"]
    srt = zen_source(701, "WEST-SRC-1", broadcaster_cluster_id=99, target_broadcaster_id=30000)
    src = plan(two_clusters([push()]), zen_state(sources=[origin(), srt])).paths[0].steps[0]
    assert src.action == "error"
    assert "exists in ZEN as an SRT source, not Zixi push" in " ".join(src.messages)


def test_apply_creates_a_zixi_push_source(admin_client, account, zen):
    zen.lookups["/clusters"].append({"id": 8, "name": "us-west"})
    zen.lookups["/broadcasters"].append({"id": 80, "name": "bx-2", "broadcaster_cluster_id": 8})
    zen.sources.append(
        {
            "id": 50,
            "name": "SRC-1",
            "type": "srt",
            "srt_mode": "push",
            "target_broadcaster_id": 70,
            "broadcaster_cluster_id": 7,
        }
    )
    west = {**APPLY_DEFAULTS, "cluster": "us-west", "source_broadcaster": "bx-2"}
    rows = [push(cluster="us-west")]
    data = wbk.build({"Paths": rows, "Defaults": [APPLY_DEFAULTS, west]})
    resp = admin_client.post(
        "/admin/workbook/plan",
        data={"account_id": account.id, "workbook": (io.BytesIO(data), "wb.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    run = apply(admin_client, resp.get_data(as_text=True))
    assert run.status == "done" and run.counts == {"created": 2}, run.items
    sent = posts(zen)
    assert [p for p, _ in sent] == ["/sources/broadcasterPush", "/channels/passthrough"]
    body = sent[0][1]
    assert body["broadcaster_id"] == 70 and body["input_id"] == "SRC-1"
    assert body["encryption"] == "auto" and "protocol" not in body


def test_export_writes_zixi_push_rows():
    sources = [
        {
            "id": 1,
            "name": "SRC-1",
            "type": "srt",
            "srt_mode": "push",
            "listening_port": 40001,
            "latency": 1000,
            "broadcaster_cluster_id": 7,
        },
        {
            "id": 2,
            "name": "WEST-SRC-1",
            "type": "zixi_push",
            "protocol": "zixi_push",
            "broadcaster_id": 70,
            "input_id": "SRC-1",
            "latency": 3000,
            "broadcaster_cluster_id": 8,
        },
    ]
    clusters = [{"id": 7, "name": "us-east"}, {"id": 8, "name": "us-west"}]
    out = wbk.export_rows(sources, {"delivery": []}, {}, {"clusters": clusters})
    row = next(r for r in out.sheets["Paths"] if r["source"] == "WEST-SRC-1")
    defaults = next(d for d in out.sheets["Defaults"] if d["cluster"] == "us-west")
    assert (row["source_mode"] or defaults["source_mode"]) == PUSH
    assert row["source_push_from"] == "SRC-1"
    assert row.get("source_port") is None and row.get("source_host") is None


def test_template_offers_zixi_push_and_the_push_from_column():
    assert PUSH in wbk.LISTS["SourceModes"]
    assert "Push from" in [c.header for c in wbk.SHEETS["Paths"]]


def test_apply_creates_the_origin_then_its_push_in_one_run(admin_client, account, zen):
    zen.lookups["/clusters"].append({"id": 8, "name": "us-west"})
    zen.lookups["/broadcasters"].append({"id": 80, "name": "bx-2", "broadcaster_cluster_id": 8})
    west = {**APPLY_DEFAULTS, "cluster": "us-west", "source_broadcaster": "bx-2"}
    rows = [
        {"path": "east-1", "cluster": "us-east", "source": "SRC-1", "source_port": 40001},
        push(cluster="us-west"),
    ]
    data = wbk.build({"Paths": rows, "Defaults": [APPLY_DEFAULTS, west]})
    resp = admin_client.post(
        "/admin/workbook/plan",
        data={"account_id": account.id, "workbook": (io.BytesIO(data), "wb.xlsx")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    run = apply(admin_client, resp.get_data(as_text=True))
    assert run.status == "done", run.items
    sent = [p for p, _ in posts(zen)]
    assert sent.index("/sources/srtPushListener") < sent.index("/sources/broadcasterPush")
    body = dict(posts(zen))["/sources/broadcasterPush"]
    assert body["broadcaster_id"] == 70 and body["input_id"] == "SRC-1"
    assert "source_id" not in body
