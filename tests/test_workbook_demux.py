"""Demux sources in the workbook (#56): one MPTS source, a source per program."""

from __future__ import annotations

from app.zen import importer as imp
from app.zen import workbook as wbk
from tests.test_apply import DEFAULTS as APPLY_DEFAULTS
from tests.test_apply import apply, inline, plan_page, posts  # noqa: F401 - inline: fixture
from tests.test_importer import DEFAULTS, book, plan, zen_source, zen_state

UDP = wbk.SOURCE_UDP


def mpts(**kw):
    """An IRD's MPTS, multicast UDP, on a source-only row."""
    return {
        "path": "ird-1",
        "cluster": "east",
        "source": "IRD-1-MPTS",
        "source_mode": UDP,
        "source_port": 5000,
        "source_multicast": "239.1.1.1",
        **kw,
    }


def prog(n, program, **kw):
    """One program of the MPTS, with its own channel."""
    return {
        "path": f"prog-{n}",
        "cluster": "east",
        "source": f"PROG-{n}",
        "source_demux": "IRD-1-MPTS",
        "source_program": program,
        "channel": f"PROG-{n}-CH",
        **kw,
    }


def test_demux_rows_plan_after_their_mpts_source():
    # The programs come first on the sheet: order doesn't matter.
    p = plan(book([prog(1, 101), prog(2, 102), mpts()]))
    assert p.ok, [x.errors for x in p.paths]
    by_path = {x.path: x for x in p.paths}
    src = by_path["prog-1"].steps[0]
    assert src.after == "IRD-1-MPTS" and src.action == "create"
    assert src.messages == ["demux of program 101 from IRD-1-MPTS"]
    body = src.body
    assert body["protocol"] == "demux" and body["demux_program_number"] == 101
    assert body["source_id"] is None  # the MPTS is new: apply fills it in
    assert body["broadcaster_cluster_id"] == 4328 and body["target_broadcaster_id"] == 20885
    assert body["autopull_latency"] == 1000 and body["max_bitrate"] == 25_000_000
    assert "listening_port" not in body and "srt_mode" not in body and "password" not in body
    assert [s.kind for s in by_path["prog-2"].steps] == ["source", "channel"]
    assert by_path["ird-1"].steps[0].body["multicast_address"] == "239.1.1.1"


def test_demux_from_a_source_already_in_zen():
    have = zen_source(500, "IRD-1-MPTS", type="udp_rtp", protocol="udp")
    p = plan(book([prog(1, 101)]), zen_state(sources=[have]))
    assert p.ok
    assert p.paths[0].steps[0].body["source_id"] == 500


def test_demux_row_mistakes():
    have_demux = zen_source(600, "ZEN-DEMUX", type="demux", protocol="demux")
    rows = [
        mpts(),
        prog(1, None),  # no program
        prog(2, 70000),  # out of range
        prog(3, 103, source_demux="NOWHERE"),
        prog(4, 104, source_demux=None),  # program without a source
        prog(5, 105, source_port=4000, source_multicast="239.1.1.2"),  # input cells
        prog(6, 106, source_demux="PROG-7"),  # a demux of a demux
        prog(7, 107),
        prog(8, 108, source_demux="ZEN-DEMUX"),
        prog(9, 109, source_demux="PROG-9"),
    ]
    p = plan(book(rows), zen_state(sources=[have_demux]))
    errs = {x.path: " ".join(x.errors) for x in p.paths}
    assert "needs Demux program" in errs["prog-1"]
    assert "must be 1–65535" in errs["prog-2"]
    assert "“NOWHERE” isn't a source on this sheet or in ZEN" in errs["prog-3"]
    assert "Demux program needs Demux from" in errs["prog-4"]
    assert "takes no Source port, Source multicast group" in errs["prog-5"]
    assert "is a demux source itself" in errs["prog-6"]
    assert errs["prog-7"] == ""
    assert "is a demux source itself" in errs["prog-8"]
    assert "can't demux itself" in errs["prog-9"]


def test_rows_sharing_a_demux_source_must_agree():
    p = plan(book([mpts(), prog(1, 101), prog(1, 102, path="again", channel="OTHER-CH")]))
    errs = " ".join(e for x in p.paths for e in x.errors)
    assert "also on row" in errs and "source program" in errs


def test_existing_demux_source_updates_and_name_clash():
    current = zen_source(
        700,
        "PROG-1",
        type="demux",
        protocol="demux",
        source_id=500,
        demux_program_number=101,
        autopull_latency=1000,
    )
    mpts_row = zen_source(500, "IRD-1-MPTS", type="udp_rtp", protocol="udp")
    state = zen_state(sources=[mpts_row, current])
    p = plan(book([{**prog(1, 101), "channel": None}]), state)
    assert p.paths[0].steps[0].action == "unchanged"
    p = plan(book([{**prog(1, 102), "channel": None}]), state)
    step = p.paths[0].steps[0]
    assert step.action == "update"
    assert [(c.field, c.old, c.new) for c in step.changes] == [("Demux program", "101", "102")]

    srt = zen_source(800, "PROG-1")  # an SRT source has the name
    p = plan(book([{**prog(1, 101), "channel": None}]), zen_state(sources=[mpts_row, srt]))
    step = p.paths[0].steps[0]
    assert step.action == "error"
    assert "exists in ZEN as an SRT source, not a demux source" in " ".join(step.messages)


def test_template_has_the_columns_and_old_workbooks_still_read():
    headers = [c.header for c in wbk.SHEETS["Paths"]]
    assert "Demux from" in headers and "Demux program" in headers
    parsed = imp.read_workbook(book([mpts(source_mode=wbk.SOURCE_LISTENER, source_multicast=None)]))
    assert parsed.rows["Paths"][0].values.get("source_demux") is None


# ---- apply ---------------------------------------------------------------------------

IRD_ROWS = [
    {
        "path": "p1",
        "cluster": "us-east",
        "source": "P1",
        "source_demux": "IRD-MPTS",
        "source_program": 11,
        "channel": "P1-CH",
    },
    {
        "path": "ird",
        "cluster": "us-east",
        "source": "IRD-MPTS",
        "source_mode": UDP,
        "source_port": 5000,
        "source_multicast": "239.1.1.1",
    },
    {
        "path": "p2",
        "cluster": "us-east",
        "source": "P2",
        "source_demux": "IRD-MPTS",
        "source_program": 12,
    },
]


def test_apply_creates_the_mpts_before_its_programs(admin_client, account, zen):
    assert APPLY_DEFAULTS["cluster"] == "us-east"
    html = plan_page(admin_client, account, IRD_ROWS)
    run = apply(admin_client, html)
    assert run.status == "done" and run.counts == {"created": 4}, run.items
    sent = posts(zen)
    paths = [p for p, _ in sent]
    assert paths[0] == "/sources/udpRtp"
    assert paths[1:3] == ["/sources/demux", "/sources/demux"]
    assert paths[3] == "/channels/passthrough"
    ids = {i.name: i.zen_id for i in run.items}
    demux = {b["name"]: b for p, b in sent if p == "/sources/demux"}
    assert demux["P1"]["source_id"] == ids["IRD-MPTS"] and demux["P1"]["protocol"] == "demux"
    assert demux["P2"]["demux_program_number"] == 12
    assert sent[3][1]["sources"] == [{"source_id": ids["P1"], "primary": True}]

    # Planned again, everything is already there.
    assert "nothing to apply" in plan_page(admin_client, account, IRD_ROWS)


def test_export_writes_demux_rows():
    sources = [
        {
            "id": 1,
            "name": "IRD-MPTS",
            "type": "udp_rtp",
            "protocol": "udp",
            "listening_port": 5000,
            "broadcaster_cluster_id": 7,
        },
        {
            "id": 2,
            "name": "P1",
            "type": "demux",
            "protocol": "demux",
            "source_id": 1,
            "demux_program_number": 11,
            "broadcaster_cluster_id": 7,
            "autopull_latency": 1000,
        },
    ]
    out = wbk.export_rows(
        sources, {"delivery": []}, {}, {"clusters": [{"id": 7, "name": "us-east"}]}
    )
    rows = {r["source"]: r for r in out.sheets["Paths"]}
    assert rows["P1"]["source_demux"] == "IRD-MPTS" and rows["P1"]["source_program"] == 11
    assert rows["P1"].get("source_port") is None and not rows["P1"].get("source_mode")


def test_programs_of_an_mpts_with_errors_are_held():
    # The MPTS row is missing its port: its programs can't be created either.
    broken = mpts(source_port=None)
    shared = {**prog(1, 101), "path": "prog-1b", "channel": "PROG-1B-CH"}
    p = plan(book([broken, prog(1, 101), shared, prog(2, 102)]))
    by_path = {x.path: x for x in p.paths}
    assert "Source port is required" in by_path["ird-1"].errors
    for path in ("prog-1", "prog-1b", "prog-2"):
        row = by_path[path]
        assert row.action == "error" and not row.steps
        assert row.errors == ["its MPTS source “IRD-1-MPTS” has errors on Paths row 3"]


def test_mpts_already_in_zen_is_enough():
    # The sheet's MPTS row has errors, but ZEN has the source: programs go ahead.
    have = zen_source(500, "IRD-1-MPTS", type="udp_rtp", protocol="udp")
    p = plan(book([mpts(source_port=None), prog(1, 101)]), zen_state(sources=[have]))
    by_path = {x.path: x for x in p.paths}
    assert by_path["prog-1"].action == "create"
    assert by_path["prog-1"].steps[0].body["source_id"] == 500


def test_targets_on_a_held_program_say_why():
    data = wbk.build(
        {
            "Paths": [mpts(source_port=None), prog(1, 101)],
            "Targets": [
                {"target": "OUT-1", "cluster": "east", "channel": "PROG-1-CH", "target_port": 45005}
            ],
            "Defaults": [DEFAULTS],
        }
    )
    p = plan(data)
    (tg,) = [x for x in p.paths if x.sheet == "Targets"]
    assert tg.action == "error"
    assert "its channel “PROG-1-CH” has errors on Paths row 4" in tg.errors
