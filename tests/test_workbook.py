"""The commissioning workbook: template, example and export (v0.0.23, issue #32)."""

from __future__ import annotations

import io

from openpyxl import load_workbook

from app.models import AdminEvent, db
from app.zen import workbook as wbk
from tests.conftest import login


def load(data: bytes):
    return load_workbook(io.BytesIO(data))


def headers(ws) -> list[str]:
    return [c.value for c in ws[1] if c.value is not None]


def data_rows(ws) -> list[dict]:
    keys = [c.key for c in wbk.SHEETS[ws.title]]
    out = []
    for row in ws.iter_rows(min_row=wbk.FIRST_ROW, values_only=True):
        if any(v is not None for v in row):
            out.append({k: v for k, v in zip(keys, row, strict=False) if v is not None})
    return out


# ---- template ---------------------------------------------------------------------


def test_template_sheets_headers_and_lists():
    wb = load(wbk.template())
    assert wb.sheetnames == [
        "Guide",
        "Defaults",
        "Paths",
        "Targets",
        "Clusters",
        "Broadcasters",
        "Tags",
        "Lists",
    ]
    assert wb["Lists"].sheet_state == "hidden" and wb["Lists"]["B1"].value == wbk.FORMAT_VERSION
    for name, cols in wbk.SHEETS.items():
        assert headers(wb[name]) == [c.header for c in cols]
        assert wb[name].freeze_panes.endswith(str(wbk.FIRST_ROW))
        assert data_rows(wb[name]) == []
    # Every header is unique across a sheet, so the importer never reads by position.
    for cols in wbk.SHEETS.values():
        assert len({c.header for c in cols}) == len(cols)
    assert set(wbk.LISTS) <= set(wb.defined_names)


def test_template_dropdowns_and_text_cells():
    ws = load(wbk.template())["Paths"]
    by_formula = {dv.formula1: dv for dv in ws.data_validations.dataValidation}
    assert "SourceModes" in by_formula and "TargetModes" in by_formula
    assert by_formula["SourceModes"].showErrorMessage is True
    # A broadcaster's name is allowed as well as the list's choices.
    assert by_formula["SourceBroadcasters"].showErrorMessage is False
    col = [c.key for c in wbk.SHEETS["Paths"]].index("source_passphrase") + 1
    assert ws.cell(row=wbk.FIRST_ROW, column=col).number_format == "@"


def test_both_srt_modes_offered_for_sources_and_targets():
    wb = load(wbk.template())
    lists = wb["Lists"]
    values = {
        lists.cell(row=1, column=c).value: [
            lists.cell(row=r, column=c).value
            for r in range(2, 8)
            if lists.cell(row=r, column=c).value
        ]
        for c in range(3, 3 + len(wbk.LISTS))
    }
    assert values["SourceModes"] == [
        wbk.SOURCE_LISTENER,
        wbk.SOURCE_CALLER,
        wbk.SOURCE_UDP,
        wbk.SOURCE_RTP,
        wbk.SOURCE_ZIXI_PULL,
        wbk.SOURCE_ZIXI_PUSH,
    ]
    assert values["TargetModes"] == [wbk.TARGET_LISTENER, wbk.TARGET_CALLER]


def test_example_rows_are_complete():
    wb = load(wbk.example())
    paths, defaults = data_rows(wb["Paths"]), data_rows(wb["Defaults"])
    clusters = {d["cluster"] for d in defaults}
    required = [c.key for c in wbk.SHEETS["Paths"] if c.required]
    assert len(paths) == 5
    for p in paths:
        assert all(k in p for k in required), p
        assert p["cluster"] in clusters
    assert {p.get("source_mode") for p in paths} == {None, wbk.SOURCE_CALLER}


# ---- export -------------------------------------------------------------------------

CLUSTERS = [{"id": 4328, "name": "east"}]
BROADCASTERS = [
    {"id": 20885, "name": "bx-5", "broadcaster_cluster_id": 4328, "public_ip": "54.1.2.3"}
]


def src(id, name, **kw):
    row = {
        "id": id,
        "name": name,
        "type": "srt",
        "srt_mode": "push",
        "listening_port": 40005,
        "latency": 1000,
        "max_bitrate": 25_000_000,
        "target_broadcaster_id": 20885,
        "broadcaster_cluster_id": 4328,
        "password": "s3cret-source",
        "resourceTags": [{"id": 1, "name": "team-a"}],
    }
    return {**row, **kw}


def chan(id, name, source_id, **kw):
    return {
        "id": id,
        "name": name,
        "broadcaster_cluster_id": 4328,
        "target_broadcaster_id": 0,
        "sources": [{"source_id": source_id, "primary": 1}],
        **kw,
    }


def tgt(id, name, channel_id, **kw):
    row = {
        "id": id,
        "name": name,
        "pull_mode": 1,
        "host": None,
        "port": 45899,
        "latency": 1000,
        "encryption": "aes256",
        "password": "s3cret-target",
        "passthrough_channel_id": channel_id,
        "reassignment_protection": 0,
        "termination_protection": 0,
        "is_enabled": 1,
    }
    return {**row, **kw}


def run_export(sources, channels, targets):
    return wbk.export_rows(
        sources,
        {"delivery": channels},
        targets,
        {"clusters": CLUSTERS, "broadcasters": BROADCASTERS},
    )


def test_export_paths_defaults_and_overrides():
    res = run_export(
        [
            src(1, "src-1"),
            src(2, "src-2", listening_port=40010),
            src(
                3,
                "src-3",
                srt_mode="pull",
                remote_host="47.1.1.1",
                remote_port=10122,
                listening_port=0,
                latency=4000,
            ),
        ],
        [chan(10, "src-1", 1), chan(11, "src-2", 2), chan(12, "src-3", 3)],
        {
            "srt": [
                tgt(100, "out-1", 10),
                tgt(101, "out-2", 11, port=45900),
                tgt(102, "out-3", 12, pull_mode=0, host="slicer.example", srt_stream_id="x"),
            ]
        },
    )
    (d,) = res.sheets["Defaults"]
    assert d["cluster"] == "east" and d["tags"] == "team-a"
    assert d["source_mode"] == wbk.SOURCE_LISTENER and d["target_mode"] == wbk.TARGET_LISTENER
    assert d["source_broadcaster"] == "bx-5" and d["source_max_bitrate"] == 25
    assert d["source_latency"] == 1000 and d["target_encryption"] == "aes256"

    # Paths: one source + channel row per channel; targets are on the Targets sheet.
    p1, p2, p3 = res.sheets["Paths"]
    # Values equal to the cluster's default are left blank.
    assert p1["source_mode"] is None and p1["source_latency"] is None
    assert (p1["source"], p1["channel"], p1["target"]) == ("src-1", "src-1", None)
    assert p1["source_port"] == 40005
    assert (p1["source_id"], p1["channel_id"], p1["target_id"]) == (1, 10, None)
    assert p2["source_port"] == 40010
    # A caller source carries its own mode, host and port.
    assert p3["source_mode"] == wbk.SOURCE_CALLER and p3["source_host"] == "47.1.1.1"
    assert p3["source_port"] == 10122 and p3["source_latency"] == 4000

    t1, t2, t3 = res.sheets["Targets"]
    assert (t1["target"], t1["cluster"], t1["channel"]) == ("out-1", "east", "src-1")
    assert (t1["target_port"], t1["target_id"]) == (45899, 100)
    assert t1["target_mode"] is None and t1["target_encryption"] is None  # the defaults
    assert t2["target_port"] == 45900
    # A caller target carries its own mode and host.
    assert t3["target_mode"] == wbk.TARGET_CALLER and t3["target_host"] == "slicer.example"
    assert t3["target_stream_id"] == "x" and t3["channel"] == "src-3"
    assert res.skipped == []


def test_export_never_carries_passphrases():
    res = run_export([src(1, "src-1")], [chan(10, "c", 1)], {"srt": [tgt(100, "out-1", 10)]})
    data = wbk.build(res.sheets, skipped=res.skipped)
    text = repr([list(ws.values) for ws in load(data).worksheets])
    assert "s3cret" not in text


def test_export_lists_what_isnt_a_path():
    res = wbk.export_rows(
        [src(1, "src-1"), src(2, "file-1", type="file"), src(3, "lonely")],
        {
            "delivery": [chan(10, "c", 1), chan(11, "file-chan", 2), chan(12, "empty", 1)],
            "adaptive": [{"id": 20, "name": "abr"}],
        },
        {
            "srt": [tgt(100, "ok", 10), tgt(101, "unassigned", None), tgt(102, "from-file", 11)],
            "rtmp": [{"id": 200, "name": "yt"}],
        },
        {},
    )
    # Each channel is a source + channel row; a source on no channel, source only.
    by_path = {p["path"]: p for p in res.sheets["Paths"]}
    assert set(by_path) == {"c", "empty", "lonely"}
    assert by_path["empty"]["channel"] == "empty" and by_path["empty"]["target"] is None
    assert by_path["empty"]["source"] == "src-1" and by_path["empty"]["channel_id"] == 12
    assert by_path["lonely"]["channel"] is None and by_path["lonely"]["source_id"] == 3
    assert by_path["c"]["cluster"] == "#4328"  # no cluster list: shown by id
    (ok,) = res.sheets["Targets"]
    assert (ok["target"], ok["channel"], ok["cluster"]) == ("ok", "c", "#4328")
    joined = "\n".join(res.skipped)
    for words in (
        "Target yt: rtmp targets",
        "Target unassigned: not on a pass-through channel",
        "Target from-file: its channel has file source",
        "Source file-1: file sources aren't paths yet",
        "Channel abr: adaptive channels",
    ):
        assert words in joined


def test_export_notes_per_path_differences():
    res = run_export(
        [src(1, "a"), src(2, "b"), src(3, "c", resourceTags=[{"name": "other"}])],
        [chan(10, "a", 1), chan(11, "b", 2), chan(12, "c", 3)],
        {
            "srt": [
                tgt(100, "a", 10),
                tgt(101, "b", 11),
                tgt(102, "c", 12, reassignment_protection=1),
            ]
        },
    )
    c = res.sheets["Paths"][2]
    # Differing tags get the row's own column; other differences go in Notes.
    assert c["tags"] == "other" and not c.get("notes")
    assert res.sheets["Paths"][0]["tags"] is None  # same as the cluster's
    tc = res.sheets["Targets"][2]
    assert "Reassignment protection: Yes" in tc["notes"]


# ---- pages ----------------------------------------------------------------------------


def test_workbook_page_and_downloads(admin_client, account):
    html = admin_client.get("/admin/workbook").get_data(as_text=True)
    assert "Download template" in html and f"Export {account.label}" in html
    assert "Source SRT mode" in html
    for path in ("/admin/workbook/template.xlsx", "/admin/workbook/example.xlsx"):
        resp = admin_client.get(path)
        assert resp.status_code == 200 and resp.mimetype == wbk_mime()
        assert load(resp.data)["Paths"]["A1"].value == "Path ID"


def wbk_mime():
    return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_export_download_is_audited(admin_client, account, zen):
    zen.sources[0].update(srt_mode="push", listening_port=40005, broadcaster_cluster_id=7)
    resp = admin_client.post(f"/admin/accounts/{account.id}/workbook.xlsx")
    assert resp.status_code == 200 and resp.mimetype == wbk_mime()
    assert "attachment" in resp.headers["Content-Disposition"]
    wb = load(resp.data)
    assert "Not exported" in wb.sheetnames  # the fake's push target isn't a path
    ev = db.session.query(AdminEvent).order_by(AdminEvent.id.desc()).first()
    assert ev.action == "export" and "workbook" in ev.summary


def test_export_failure_is_shown(admin_client, account, zen):
    zen.fail[("GET", "/sources")] = (500, "Boom")
    resp = admin_client.post(f"/admin/accounts/{account.id}/workbook.xlsx")
    assert resp.status_code == 302
    assert "Boom" in admin_client.get("/admin/workbook").get_data(as_text=True)


def test_workbook_is_admin_only(client, account, make_user):
    make_user("op@example.com", "operator-pass-1", accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    assert client.get("/admin/workbook").status_code == 403
    assert client.get("/admin/workbook/template.xlsx").status_code == 403
    assert client.post(f"/admin/accounts/{account.id}/workbook.xlsx").status_code == 403


def test_export_writes_pid_profile_and_scte35_pid():
    res = wbk.export_rows(
        [src(1, "a"), src(2, "b"), src(3, "c")],
        {"delivery": [chan(10, "a", 1), chan(11, "b", 2), chan(12, "c", 3)]},
        {
            "srt": [
                tgt(100, "a", 10, pid_mapping_profile_id=3),
                tgt(101, "b", 11, pid_mapping_profile_id=3, scte35_pid=500),
                tgt(102, "c", 12, pid_mapping_profile_id=9),
            ]
        },
        {
            "clusters": CLUSTERS,
            "broadcasters": BROADCASTERS,
            "pid_mapping_profiles": [{"id": 3, "name": "Keep video+audio"}],
        },
    )
    (d,) = res.sheets["Defaults"]
    assert d["target_pid_mapping"] == "Keep video+audio"
    a, b, c = res.sheets["Targets"]
    assert a["target_pid_mapping"] is None and a["target_scte35_pid"] is None
    assert b["target_scte35_pid"] == 500
    assert c["target_pid_mapping"] == "#9"  # not in the list: shown by id


def test_export_writes_udp_sources_and_unattached_sources():
    res = wbk.export_rows(
        [
            src(
                1,
                "ird-1",
                type="udp",
                protocol="udp",
                srt_mode=None,
                latency=None,
                listening_port=5000,
                multicast_address="239.1.1.17",
                input_nic="10.0.0.5",
                pid_mapping_profile_id=3,
            ),
            src(2, "ird-2", type="rtp", protocol="rtp", srt_mode=None, use_fec=1),
        ],
        {"delivery": [chan(10, "slce-1", 1)]},
        {"srt": [tgt(100, "slce-1", 10)]},
        {
            "clusters": CLUSTERS,
            "broadcasters": BROADCASTERS,
            "pid_mapping_profiles": [{"id": 3, "name": "Program 1"}],
        },
    )
    by = {p["path"]: p for p in res.sheets["Paths"]}
    assert by["slce-1"]["source"] == "ird-1" and by["slce-1"]["source_port"] == 5000
    assert by["slce-1"]["source_multicast"] == "239.1.1.17"
    assert by["slce-1"]["source_nic"] == "10.0.0.5"
    assert by["slce-1"]["source_pid_mapping"] == "Program 1"
    assert by["ird-2"]["target"] is None and by["ird-2"]["source_fec"] == "Yes"
    modes = {by["slce-1"]["source_mode"], by["ird-2"]["source_mode"]}
    (d,) = res.sheets["Defaults"]
    # Blank on a path means "the cluster's default", so the two modes split that way.
    assert modes | {d["source_mode"]} == {None, wbk.SOURCE_UDP, wbk.SOURCE_RTP}
    assert res.skipped == []


def test_cluster_types_match_zen_and_export_fills_them():
    assert wbk.CLUSTER_TYPES == ["AWS", "GCP", "Azure", "Linode", "Manual"]
    res = wbk.export_rows(
        [],
        {"delivery": []},
        {},
        {
            "clusters": [
                {"id": 1, "name": "east", "aws_account_id": 3, "region": "us-east-1"},
                {"id": 2, "name": "ops", "region": ""},
            ]
        },
    )
    assert [(c["name"], c["type"]) for c in res.sheets["Clusters"]] == [
        ("east", "AWS"),
        ("ops", "Manual"),
    ]
