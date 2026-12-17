"""Zixi pull sources in the workbook: a stream pulled from another Zixi broadcaster."""

from __future__ import annotations

from app.models import AuditEvent, db
from app.zen import apply as zapply
from app.zen import workbook as wbk
from tests.test_apply import apply, inline, plan_page, posts  # noqa: F401 - inline: fixture
from tests.test_importer import book, plan, zen_source, zen_state

ZIXI = wbk.SOURCE_ZIXI_PULL


def pull(**kw):
    """A feed pulled from a provider's Zixi broadcaster, with its channel."""
    return {
        "path": "feed-1",
        "cluster": "east",
        "source": "FEED-1-IN",
        "source_mode": ZIXI,
        "source_host": "feeds.example.test",
        "source_stream": "feed-1-main",
        "source_passphrase": "zixi-pull-secret",
        "channel": "FEED-1-CH",
        **kw,
    }


def test_zixi_pull_plans_a_broadcaster_pull_source():
    p = plan(book([pull()]))
    assert p.ok, [x.errors for x in p.paths]
    src = p.paths[0].steps[0]
    assert src.action == "create"
    body = src.body
    assert body["protocol"] == "zixi_pull"
    assert body["remote_host"] == "feeds.example.test"
    assert body["remote_port"] == 2088  # blank port: a Zixi broadcaster's own
    assert body["input_id"] == "feed-1-main"
    assert body["password"] == "zixi-pull-secret"
    assert body["latency"] == 1000 and body["target_broadcaster_id"] == 20885
    for absent in ("srt_mode", "listening_port", "max_bitrate"):
        assert absent not in body
    assert zapply.create_path(src) == "/sources/broadcasterPull"


def test_zixi_pull_takes_a_port_and_several_hosts():
    p = plan(book([pull(source_port=2077, source_host="203.0.113.1,203.0.113.2")]))
    body = p.paths[0].steps[0].body
    assert body["remote_port"] == 2077 and body["remote_host"] == "203.0.113.1,203.0.113.2"


def test_zixi_pull_mistakes():
    rows = [
        pull(path="no-stream", source="A", channel="A-CH", source_stream=None),
        pull(path="no-host", source="B", channel="B-CH", source_host=None),
        # A stream ID on an SRT row is a mistake, not ignored.
        pull(
            path="srt",
            source="C",
            channel="C-CH",
            source_mode=wbk.SOURCE_CALLER,
            source_port=9000,
        ),
    ]
    errs = {x.path: " ".join(x.errors) for x in plan(book(rows)).paths}
    assert "a Zixi pull source needs Source stream ID" in errs["no-stream"]
    assert "a Zixi pull source needs Source remote host" in errs["no-host"]
    assert "Source stream ID is for Zixi pull sources" in errs["srt"]
    # The blank port is fine for Zixi pull, as the first two rows show.
    assert "Source port is required" not in errs["no-stream"]


def test_existing_zixi_pull_source_updates_and_name_clash():
    have = zen_source(
        700,
        "FEED-1-IN",
        type="zixi_pull",
        protocol="zixi_pull",
        srt_mode=None,
        listening_port=None,
        remote_host="feeds.example.test",
        remote_port=2088,
        input_id="feed-1-old",
        target_broadcaster_id=20885,
    )
    p = plan(book([pull(source_passphrase=None)]), zen_state(sources=[have]))
    src = p.paths[0].steps[0]
    assert src.action == "update" and src.zen_id == 700
    assert [(c.field, c.old, c.new) for c in src.changes] == [
        ("Stream ID", "feed-1-old", "feed-1-main")
    ]
    # An SRT source of the same name can't become a Zixi pull.
    srt = zen_source(701, "FEED-1-IN")
    src = plan(book([pull()]), zen_state(sources=[srt])).paths[0].steps[0]
    assert src.action == "error"
    assert "exists in ZEN as an SRT source, not Zixi pull" in " ".join(src.messages)


def test_apply_creates_a_zixi_pull_source(admin_client, account, zen):
    rows = [pull(cluster="us-east", source_broadcaster="bx-1")]
    run = apply(admin_client, plan_page(admin_client, account, rows))
    assert run.status == "done" and run.counts == {"created": 2}, run.items
    sent = posts(zen)
    assert [p for p, _ in sent] == ["/sources/broadcasterPull", "/channels/passthrough"]
    body = sent[0][1]
    assert body["input_id"] == "feed-1-main" and body["remote_port"] == 2088
    events = db.session.query(AuditEvent).filter(AuditEvent.action.like("%workbook%")).all()
    assert events and not any("zixi-pull-secret" in (e.response_snippet or "") for e in events)
    # Planned again, it's all there.
    assert "nothing to apply" in plan_page(admin_client, account, rows)


def test_export_writes_zixi_pull_rows():
    sources = [
        {
            "id": 1,
            "name": "FEED-1-IN",
            "type": "zixi_pull",
            "protocol": "zixi_pull",
            "remote_host": "feeds.example.test",
            "remote_port": 2088,
            "input_id": "feed-1-main",
            "latency": 1000,
            "broadcaster_cluster_id": 7,
        }
    ]
    out = wbk.export_rows(
        sources, {"delivery": []}, {}, {"clusters": [{"id": 7, "name": "us-east"}]}
    )
    row = out.sheets["Paths"][0]
    # The cluster's only source: its mode and latency go to the Defaults row.
    defaults = out.sheets["Defaults"][0]
    assert (row["source_mode"] or defaults["source_mode"]) == ZIXI
    assert row["source_host"] == "feeds.example.test" and row["source_port"] == 2088
    assert row["source_stream"] == "feed-1-main"
    assert (row["source_latency"] or defaults["source_latency"]) == 1000


def test_template_offers_zixi_pull_and_the_stream_id_column():
    assert ZIXI in wbk.LISTS["SourceModes"]
    assert "Source stream ID" in [c.header for c in wbk.SHEETS["Paths"]]
