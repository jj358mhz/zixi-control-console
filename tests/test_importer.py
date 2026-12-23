"""Planning an uploaded workbook against ZEN Master (v0.0.24, issue #32). Writes nothing."""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook

from app.models import AdminEvent, db
from app.zen import importer as imp
from app.zen import workbook as wbk
from tests.conftest import login

L_SRC, C_SRC = wbk.SOURCE_LISTENER, wbk.SOURCE_CALLER
L_TGT, C_TGT = wbk.TARGET_LISTENER, wbk.TARGET_CALLER

DEFAULTS = {
    "cluster": "east",
    "tags": "team-a",
    "source_mode": L_SRC,
    "source_broadcaster": "bx-5",
    "source_latency": 1000,
    "source_max_bitrate": 25,
    "target_mode": L_TGT,
    "target_latency": 1000,
    "target_encryption": "aes256",
}


def path(n, **kw):
    row = {
        "path": f"p{n}",
        "cluster": "east",
        "source": f"SRC-{n}",
        "source_port": 40000 + n,
        "source_passphrase": "src-pass-secret",
        "channel": f"SRC-{n}",
        "target": f"OUT-{n}",
        "target_port": 45000 + n,
        "target_passphrase": "tgt-pass-secret",
    }
    return {**row, **kw}


def book(paths, defaults=(DEFAULTS,)) -> bytes:
    return wbk.build({"Paths": list(paths), "Defaults": list(defaults)})


def zen_state(sources=(), channels=(), targets=(), **kw) -> imp.ZenState:
    return imp.ZenState(
        sources=list(sources),
        channel_groups={"delivery": list(channels), **kw.pop("channel_groups", {})},
        target_groups={"srt": list(targets), **kw.pop("target_groups", {})},
        clusters=[{"id": 4328, "name": "east"}, {"id": 99, "name": "west"}],
        broadcasters=[
            {"id": 20885, "name": "bx-5", "broadcaster_cluster_id": 4328},
            {"id": 30000, "name": "bx-west", "broadcaster_cluster_id": 99},
        ],
        tags=[{"id": 1, "name": "team-a"}, {"id": 2, "name": "other"}],
        profiles=[{"id": 7, "name": "Standard"}],
        pid_profiles=[{"id": 3, "name": "Keep video+audio"}, {"id": 4, "name": "Drop teletext"}],
    )


def plan(data: bytes, state: imp.ZenState | None = None) -> imp.Plan:
    return imp.make_plan(imp.read_workbook(data), state or zen_state(), "acct")


def zen_source(id, name, **kw):
    row = {
        "id": id,
        "name": name,
        "type": "srt",
        "srt_mode": "push",
        "listening_port": 40001,
        "latency": 1000,
        "max_bitrate": 25_000_000,
        "target_broadcaster_id": 20885,
        "broadcaster_cluster_id": 4328,
        "resourceTags": [{"id": 1, "name": "team-a"}],
        "password": "src-pass-secret",
    }
    return {**row, **kw}


def zen_channel(id, name, source_id, **kw):
    return {
        "id": id,
        "name": name,
        "broadcaster_cluster_id": 4328,
        "target_broadcaster_id": 0,
        "sources": [{"source_id": source_id, "primary": 1}],
        "resourceTags": [{"id": 1, "name": "team-a"}],
        **kw,
    }


def zen_target(id, name, channel_id, **kw):
    row = {
        "id": id,
        "name": name,
        "pull_mode": 1,
        "port": 45001,
        "latency": 1000,
        "encryption": "aes256",
        "password": "tgt-pass-secret",
        "passthrough_channel_id": channel_id,
        "resourceTags": [{"id": 1, "name": "team-a"}],
        "reassignment_protection": 0,
    }
    return {**row, **kw}


def actions(p: imp.PathPlan) -> list[str]:
    return [s.action for s in p.steps]


# ---- reading ---------------------------------------------------------------------


def test_reads_the_template_example():
    parsed = imp.read_workbook(wbk.example())
    assert parsed.problems == []
    assert len(parsed.rows["Paths"]) == 5 and len(parsed.rows["Defaults"]) == 2
    first = parsed.rows["Paths"][0]
    assert first.number == wbk.FIRST_ROW and first.values["source_port"] == 40005


def test_excel_values_are_normalised():
    data = book(
        [path(1, source_port="40001.0", target_port=45001.0)],
        [
            {
                **DEFAULTS,
                "source_max_bitrate": "12.5",
                "reassignment_protection": "yes",
                "termination_protection": 0,
            }
        ],
    )
    parsed = imp.read_workbook(data)
    p, d = parsed.rows["Paths"][0].values, parsed.rows["Defaults"][0].values
    assert p["source_port"] == 40001 and p["target_port"] == 45001
    assert d["source_max_bitrate"] == 12.5
    assert d["reassignment_protection"] is True and d["termination_protection"] is False


def test_bad_cells_are_reported_on_their_row():
    p = plan(book([path(1, source_port="forty", target_port=-5)]))
    (only,) = p.paths
    assert only.action == imp.ERROR
    assert any("Source port: “forty”" in e for e in only.errors)
    assert any("Target port" in e for e in only.errors)


def test_unreadable_uploads():
    with pytest.raises(imp.WorkbookError, match="isn't an .xlsx"):
        imp.read_workbook(b"name,port\nx,1\n")
    with pytest.raises(imp.WorkbookError, match="over 10 MB"):
        imp.read_workbook(b"0" * (imp.MAX_UPLOAD_BYTES + 1))


def _raw_book(sheets: dict[str, list[list]]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_missing_sheets_and_columns():
    parsed = imp.read_workbook(_raw_book({"Paths": [["Path ID", "Cluster"]]}))
    assert any("No “Defaults” sheet" in p for p in parsed.problems)
    assert any("Paths: no column named Source name" in p for p in parsed.problems)


def test_own_layout_without_notes_row_and_any_column_order():
    heads = [c.header for c in wbk.SHEETS["Defaults"]]
    d_row = [DEFAULTS.get(c.key) for c in wbk.SHEETS["Defaults"]]
    p_cols = [
        "Target port",
        "Source name",
        "Path ID",
        "Cluster",
        "Source port",
        "Channel name",
        "Target name",
        "Extra column",
    ]
    data = _raw_book(
        {
            "defaults": [heads, d_row],  # sheet names match regardless of case
            "Paths": [p_cols, [45001, "S1", "p1", "east", 40001, "S1", "T1", "ignored"]],
        }
    )
    parsed = imp.read_workbook(data)
    assert parsed.problems == []
    (row,) = parsed.rows["Paths"]
    assert row.number == 2 and row.values["source"] == "S1" and row.values["target_port"] == 45001


def test_formulas_without_saved_values_are_flagged():
    heads = [c.header for c in wbk.SHEETS["Paths"]]
    data = _raw_book(
        {
            "Defaults": [[c.header for c in wbk.SHEETS["Defaults"]]],
            "Paths": [heads, ["=Plan!A2", "east"]],
        }
    )
    parsed = imp.read_workbook(data)
    assert any("formula cells have no saved value" in p for p in parsed.problems)


# ---- planning: new objects -------------------------------------------------------------


def test_everything_new_is_created():
    p = plan(book([path(1), path(2, source_mode=C_SRC, source_host="10.0.0.9")]))
    assert p.problems == [] and p.ok
    assert all(actions(x) == ["create"] * 3 for x in p.paths)
    assert p.counts()["source"]["create"] == 2 and p.path_counts()["create"] == 2
    src, ch, tg = p.paths[0].steps
    assert src.body["srt_mode"] == "push" and src.body["listening_port"] == 40001
    assert src.body["target_broadcaster_id"] == 20885 and src.body["max_bitrate"] == 25_000_000
    assert src.body["resource_tag_ids"] == [1] and src.body["broadcaster_cluster_id"] == 4328
    assert tg.body["pull_mode"] is True and tg.body["encryption"] == "aes256"
    caller = p.paths[1].steps[0].body
    assert caller["srt_mode"] == "pull" and caller["remote_host"] == "10.0.0.9"
    assert caller["remote_port"] == 40002 and "listening_port" not in caller


def test_path_cells_override_defaults():
    p = plan(
        book(
            [
                path(
                    1,
                    source_latency=2000,
                    target_mode=C_TGT,
                    target_host="slicer.x",
                    target_encryption="none",
                    target_passphrase=None,
                )
            ]
        )
    )
    src, _, tg = p.paths[0].steps
    assert src.body["latency"] == 2000
    assert tg.body["pull_mode"] is False and tg.body["host"] == "slicer.x"
    assert "encryption" not in tg.body  # ZEN takes only aes*; no encryption leaves it out


def test_defaults_problems():
    bad = {**DEFAULTS, "cluster": "nowhere", "tags": "team-a, ghost", "alerting_profile": "Nope"}
    p = plan(book([path(1, cluster="nowhere")], [bad]))
    text = " ".join(p.problems)
    assert "cluster “nowhere” isn't in ZEN" in text and "Access tag “ghost”" in text
    assert "alerting profile “Nope”" in text
    assert "Defaults row has errors" in p.paths[0].errors[0]
    p2 = plan(book([path(1, cluster="west")]))
    assert "has no Defaults row" in p2.paths[0].errors[0]


def test_mode_rules():
    p = plan(
        book(
            [
                path(1, source_mode=C_SRC),  # caller without a host
                path(2, target_mode=C_TGT),  # caller target without a host
                path(3, source_broadcaster="Prefer primary"),  # listener needs a named broadcaster
                path(4, target_passphrase=None),  # encrypted without a passphrase
                path(5, source_broadcaster="bx-west"),  # broadcaster from another cluster
            ]
        )
    )
    errors = {x.path: " ".join(x.errors) for x in p.paths}
    assert "Caller source needs Source remote host" in errors["p1"]
    assert "Caller target needs Target host" in errors["p2"]
    assert "Listener source needs a broadcaster's name" in errors["p3"]
    assert "encryption needs a Target passphrase" in errors["p4"]
    assert "isn't in this path's cluster" in errors["p5"]
    assert all(x.action == imp.ERROR for x in p.paths)


def test_old_mode_labels_still_read():
    """Workbooks exported before the labels said push/pull plan exactly as before."""
    rows = [
        path(1),
        path(2, source_mode=C_SRC, source_host="10.0.0.9", target_mode=C_TGT, target_host="h"),
        path(3, source_mode=wbk.SOURCE_UDP, source_passphrase=None),
    ]
    old = {new: old for m in wbk.LEGACY_MODE_LABELS.values() for old, new in m.items()}

    def aged(row):
        return {k: old.get(v, v) if k.endswith("_mode") else v for k, v in row.items()}

    p_new = plan(book(rows))
    p_old = plan(book([aged(r) for r in rows], defaults=(aged(DEFAULTS),)))
    assert p_old.problems == [] and p_old.ok
    assert [s.body for x in p_old.paths for s in x.steps] == [
        s.body for x in p_new.paths for s in x.steps
    ]
    # Every old label maps onto a current one (Zixi push came later, so it has none).
    assert set(old) <= {*wbk.SOURCE_MODES, *wbk.TARGET_MODES} and len(old) == 7


def test_mode_labels_say_push_or_pull():
    for label in (*wbk.SOURCE_MODES, *wbk.TARGET_MODES):
        assert label.endswith((" / PUSH", " / PULL")), label


def test_required_and_duplicate_rows():
    p = plan(book([path(1), path(1, source="X", channel="X"), {"path": "p9", "cluster": "east"}]))
    by = {x.row: x for x in p.paths}
    assert "Path ID repeats row 3" in " ".join(by[4].errors) and by[4].steps == []
    assert "Source name is required" in " ".join(by[5].errors)


def test_paths_may_share_a_source_and_channel_when_they_agree():
    p = plan(book([path(1), path(2, source="SRC-1", channel="SRC-1", source_port=40001)]))
    first, second = sorted(p.paths, key=lambda x: x.row)
    assert second.action == imp.CREATE and second.steps[0].shared_with == first.row
    assert p.counts()["source"]["create"] == 1 and p.counts()["target"]["create"] == 2
    p2 = plan(book([path(1), path(2, source="SRC-1", channel="SRC-1", source_port=40009)]))
    assert "also on row 3 with different source port" in " ".join(p2.paths[0].errors)


def test_listener_port_clashes():
    p = plan(book([path(1), path(2, source_port=40001)]))
    assert all(x.steps[0].action == imp.ERROR for x in p.paths)
    assert "port 40001 on broadcaster bx-5 is also used by SRC-" in p.paths[0].steps[0].messages[0]
    # A listener already in ZEN on that port, not in the sheet.
    state = zen_state(sources=[zen_source(5, "existing", listening_port=40001)])
    p2 = plan(book([path(1)]), state)
    assert "also used by existing" in p2.paths[0].steps[0].messages[0]


# ---- planning: existing objects -----------------------------------------------------------


def test_matching_objects_are_unchanged():
    state = zen_state(
        sources=[zen_source(1, "SRC-1")],
        channels=[zen_channel(10, "SRC-1", 1)],
        targets=[zen_target(100, "OUT-1", 10)],
    )
    (p,) = plan(book([path(1)]), state).paths
    assert actions(p) == ["unchanged"] * 3, [s.changes for s in p.steps]
    assert [s.zen_id for s in p.steps] == [1, 10, 100]


def test_differences_become_updates_without_showing_secrets():
    state = zen_state(
        sources=[zen_source(1, "SRC-1", latency=4000, password="previous-pw")],
        channels=[zen_channel(10, "SRC-1", 1, resourceTags=[{"id": 2, "name": "other"}])],
        targets=[zen_target(100, "OUT-1", 55, port=45999)],
    )
    (p,) = plan(book([path(1)]), state).paths
    assert actions(p) == ["update"] * 3
    src, ch, tg = p.steps
    assert ("Latency (ms)", "4000", "1000") in [(c.field, c.old, c.new) for c in src.changes]
    assert ("Passphrase", "•••", "new value") in [(c.field, c.old, c.new) for c in src.changes]
    assert ("Access tags", "other", "team-a") in [(c.field, c.old, c.new) for c in ch.changes]
    fields = {c.field: c for c in tg.changes}
    assert fields["Port"].new == "45001" and fields["Channel"].old == "#55"
    shown = repr([s.changes for s in p.steps])
    assert "previous-pw" not in shown and "secret" not in shown


def test_blank_cells_leave_existing_values_alone():
    state = zen_state(
        sources=[zen_source(1, "SRC-1", password="kept")],
        channels=[zen_channel(10, "SRC-1", 1)],
        targets=[zen_target(100, "OUT-1", 10, password="kept")],
    )
    (p,) = plan(book([path(1, source_passphrase=None, target_passphrase=None)]), state).paths
    assert actions(p) == ["unchanged"] * 3


def test_name_taken_by_another_kind_of_object():
    state = zen_state(
        sources=[zen_source(1, "SRC-1", type="file")],
        channel_groups={"adaptive": [{"id": 20, "name": "SRC-2"}]},
        target_groups={"rtmp": [{"id": 30, "name": "OUT-3"}]},
    )
    p = plan(book([path(1), path(2), path(3)]), state)
    msgs = {x.path: " ".join(m for s in x.steps for m in s.messages) for x in p.paths}
    assert "exists in ZEN as a file source" in msgs["p1"]
    assert "exists as a adaptive channel" in msgs["p2"]
    assert "exists as a rtmp target" in msgs["p3"]


def test_reassignment_protection_blocks_a_move():
    state = zen_state(
        channels=[zen_channel(10, "elsewhere", 1)],
        targets=[zen_target(100, "OUT-1", 10, reassignment_protection=1)],
    )
    (p,) = plan(book([path(1)]), state).paths
    tg = p.steps[2]
    assert tg.action == imp.ERROR and "reassignment protection is on" in tg.messages[0]
    assert tg.changes[0].old == "elsewhere"


def test_objects_not_in_the_sheet_are_listed():
    state = zen_state(
        sources=[
            zen_source(1, "SRC-1"),
            zen_source(2, "spare", listening_port=1),
            zen_source(3, "file-src", type="file"),
        ],
        channels=[zen_channel(10, "SRC-1", 1), zen_channel(11, "spare-ch", 2)],
        targets=[zen_target(100, "OUT-1", 10), zen_target(101, "spare-out", 11, port=1)],
    )
    p = plan(book([path(1)]), state)
    assert p.not_in_sheet == [
        ("channel", "spare-ch", 11),
        ("source", "spare", 2),
        ("target", "spare-out", 101),
    ]


# ---- the page ------------------------------------------------------------------------------


def upload(client, account, data, name="plan.xlsx"):
    return client.post(
        "/admin/workbook/plan",
        data={"account_id": account.id, "workbook": (io.BytesIO(data), name)},
        content_type="multipart/form-data",
    )


def test_plan_page_writes_nothing_and_is_audited(admin_client, account, zen):
    zen.lookups["/clusters"] = [{"id": 4328, "name": "east"}]
    zen.lookups["/broadcasters"] = [{"id": 20885, "name": "bx-5", "broadcaster_cluster_id": 4328}]
    zen.lookups["/tags"] = [{"id": 1, "name": "team-a"}]
    zen.calls.clear()
    resp = upload(admin_client, account, book([path(1), path(2, source_port=40001)]))
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "nothing was sent to ZEN Master" in html and "SRC-1" in html
    assert "is also used by" in html  # the port clash
    assert "secret" not in html  # passphrases never shown
    assert {m for m, _, _ in zen.calls} == {"GET"}
    ev = db.session.query(AdminEvent).order_by(AdminEvent.id.desc()).first()
    assert ev.action == "plan" and "plan.xlsx" in ev.summary


def test_plan_page_shows_what_isnt_in_the_sheet(admin_client, account, zen):
    html = upload(admin_client, account, book([path(1)])).get_data(as_text=True)
    assert "In ZEN Master but not in the workbook" in html and "srt-cdn" in html


def test_bad_uploads_go_back_with_a_message(admin_client, account, zen):
    resp = upload(admin_client, account, b"not a workbook", "x.csv")
    assert resp.status_code == 302
    assert "an .xlsx workbook" in admin_client.get("/admin/workbook").get_data(as_text=True)
    resp = admin_client.post("/admin/workbook/plan", data={"account_id": account.id})
    assert resp.status_code == 302
    zen.fail[("GET", "/sources")] = (500, "Boom")
    upload(admin_client, account, book([path(1)]))
    assert "Boom" in admin_client.get("/admin/workbook").get_data(as_text=True)


def test_plan_is_admin_only(client, account, make_user):
    make_user("op@example.com", "operator-pass-1", accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    assert upload(client, account, book([path(1)])).status_code == 403


# ---- per-path tags (v0.0.25) ---------------------------------------------------------


def test_path_tags_replace_the_clusters():
    p = plan(book([path(1, tags="other"), path(2), path(3, tags="team-a, other")]))
    by = {x.path: x for x in p.paths}
    assert [s.body["resource_tag_ids"] for s in by["p1"].steps] == [[2], [2], [2]]
    assert by["p2"].steps[0].body["resource_tag_ids"] == [1]
    assert by["p3"].steps[2].body["resource_tag_ids"] == [1, 2]


def test_unknown_path_tag_is_an_error_on_its_row():
    (only,) = plan(book([path(1, tags="team-a, ghost")])).paths
    assert (
        only.action == imp.ERROR
        and "Access tag “ghost” isn't in ZEN or on the Tags sheet" in only.errors
    )
    (blank,) = plan(book([path(1, tags=" , ")])).paths
    assert "Access tags has no tag names" in blank.errors


def test_path_tags_show_as_an_update():
    state = zen_state(
        sources=[zen_source(1, "SRC-1")],
        channels=[zen_channel(10, "SRC-1", 1)],
        targets=[zen_target(100, "OUT-1", 10)],
    )
    (p,) = plan(book([path(1, tags="other")]), state).paths
    assert actions(p) == ["update"] * 3
    assert all(
        ("Access tags", "team-a", "other") in [(c.field, c.old, c.new) for c in s.changes]
        for s in p.steps
    )


def test_shared_source_rows_must_agree_on_tags():
    p = plan(
        book([path(1), path(2, source="SRC-1", channel="SRC-1", source_port=40001, tags="other")])
    )
    assert "with different tags" in " ".join(p.paths[0].errors)


def test_template_has_the_paths_tags_column_after_encryption():
    keys = [c.key for c in wbk.SHEETS["Paths"]]
    assert keys.index("tags") == keys.index("target_encryption") + 1
    # The columns before it keep their letters (A..S), so existing formulas still line up.
    assert keys[:3] == ["path", "cluster", "source"] and keys.index("target_passphrase") == 15


# ---- listener ports per broadcaster (v0.0.26) --------------------------------------------

TWO_BX = [
    {"id": 20885, "name": "bx-5", "broadcaster_cluster_id": 4328},
    {"id": 20886, "name": "bx-6", "broadcaster_cluster_id": 4328},
]


def test_sources_on_different_broadcasters_may_share_a_port():
    state = zen_state()
    state.broadcasters = TWO_BX
    p = plan(book([path(1), path(2, source_port=40001, source_broadcaster="bx-6")]), state)
    assert all(x.steps[0].action == imp.CREATE for x in p.paths), [
        x.steps[0].messages for x in p.paths
    ]


def test_targets_need_unique_ports_across_the_cluster():
    state = zen_state()
    state.broadcasters = TWO_BX
    p = plan(book([path(1), path(2, source_broadcaster="bx-6", target_port=45001)]), state)
    tgts = [x.steps[2] for x in p.paths]
    assert all(t.action == imp.ERROR for t in tgts)
    assert "port 45001 in cluster east is also used by OUT-" in tgts[0].messages[0]
    # Another cluster may reuse it.
    west = {**DEFAULTS, "cluster": "west", "source_broadcaster": "bx-west"}
    state.broadcasters = [*TWO_BX, {"id": 30000, "name": "bx-west", "broadcaster_cluster_id": 99}]
    p2 = plan(book([path(1), path(2, cluster="west", target_port=45001)], [DEFAULTS, west]), state)
    assert all(x.steps[2].action == imp.CREATE for x in p2.paths)


def test_existing_zen_target_on_the_port_clashes():
    state = zen_state(
        channels=[zen_channel(10, "other-ch", 9)],
        targets=[zen_target(100, "live-out", 10, port=45001)],
    )
    (p,) = plan(book([path(1)]), state).paths
    assert p.steps[2].action == imp.ERROR and "also used by live-out" in p.steps[2].messages[0]


def test_source_and_target_on_one_port_is_a_warning():
    (p,) = plan(book([path(1, target_port=40001)])).paths
    src, _, tg = p.steps
    assert src.action == imp.CREATE and tg.action == imp.CREATE and p.action == imp.CREATE
    assert tg.messages[0].startswith("Warning: source SRC-1 on bx-5 also listens on port 40001")


def test_caller_sources_and_targets_hold_no_listening_port():
    p = plan(
        book(
            [
                path(1),
                path(
                    2,
                    source_mode=C_SRC,
                    source_host="10.0.0.1",
                    source_port=40001,
                    target_mode=C_TGT,
                    target_host="rx",
                    target_port=45001,
                ),
            ]
        )
    )
    assert all(a == imp.CREATE for x in p.paths for a in actions(x))


# ---- PID mapping profile and SCTE-35 PID on targets (v0.0.27) ----------------------------


def test_pid_columns_sit_before_notes_so_earlier_letters_stay():
    keys = [c.key for c in wbk.SHEETS["Paths"]]
    assert keys.index("target_pid_mapping") == keys.index("tags") + 1
    assert keys.index("target_scte35_pid") == keys.index("target_pid_mapping") + 1
    assert keys.index("source_multicast") == keys.index("target_scte35_pid") + 1
    assert keys.index("tags") == 19  # column T, as in v0.0.25
    assert "target_pid_mapping" in [c.key for c in wbk.SHEETS["Defaults"]]


def test_pid_profile_comes_from_defaults_and_paths_override_it():
    d = {**DEFAULTS, "target_pid_mapping": "Keep video+audio"}
    p = plan(book([path(1), path(2, target_pid_mapping="Drop teletext")], [d]))
    assert p.ok
    one, two = (x.steps[2].body for x in p.paths)
    assert one["pid_mapping_profile_id"] == 3 and two["pid_mapping_profile_id"] == 4
    assert "scte35_pid" not in one
    (bare,) = plan(book([path(1)])).paths
    assert "pid_mapping_profile_id" not in bare.steps[2].body


def test_scte35_pid_is_sent_and_range_checked():
    (ok,) = plan(book([path(1, target_scte35_pid=500)])).paths
    assert ok.steps[2].body["scte35_pid"] == 500
    for bad in (15, 8191):
        (row,) = plan(book([path(1, target_scte35_pid=bad)])).paths
        assert row.action == imp.ERROR and "SCTE-35 PID must be 16–8190" in row.errors


def test_unknown_pid_profile_is_an_error():
    (row,) = plan(book([path(1, target_pid_mapping="Ghost")])).paths
    assert "PID mapping profile “Ghost” isn't in ZEN" in row.errors
    p = plan(book([path(1)], [{**DEFAULTS, "target_pid_mapping": "Ghost"}]))
    assert "PID mapping profile “Ghost” isn't in ZEN" in " ".join(p.problems)


def test_pid_changes_show_on_an_existing_target():
    state = zen_state(
        sources=[zen_source(1, "SRC-1")],
        channels=[zen_channel(10, "SRC-1", 1)],
        targets=[zen_target(100, "OUT-1", 10, pid_mapping_profile_id=3, scte35_pid=500)],
    )
    (same,) = plan(
        book([path(1, target_pid_mapping="Keep video+audio", target_scte35_pid=500)]), state
    ).paths
    assert same.steps[2].action == imp.UNCHANGED
    (p,) = plan(
        book([path(1, target_pid_mapping="Drop teletext", target_scte35_pid=600)]), state
    ).paths
    changes = [(c.field, c.old, c.new) for c in p.steps[2].changes]
    assert ("PID mapping profile", "Keep video+audio", "Drop teletext") in changes
    assert ("SCTE-35 PID", "500", "600") in changes
    # Blank cells leave both alone.
    (blank,) = plan(book([path(1)]), state).paths
    assert blank.steps[2].action == imp.UNCHANGED


# ---- router inputs: source-only rows and UDP/RTP sources (v0.0.29) ------------------------

UDP, RTP = wbk.SOURCE_UDP, wbk.SOURCE_RTP


def src_only(n, **kw):
    row = path(n, channel=None, target=None, target_port=None, target_passphrase=None)
    return {**row, **kw}


def test_source_only_row_plans_just_the_source():
    p = plan(book([path(1), src_only(2), src_only(3, source_mode=UDP, source_passphrase=None)]))
    assert p.ok, (p.problems, [x.errors for x in p.paths])
    by = {x.path: x for x in p.paths}
    assert [s.kind for s in by["p2"].steps] == ["source"] and by["p2"].action == "create"
    assert p.counts()["source"]["create"] == 3 and p.counts()["target"]["create"] == 1


def test_a_target_needs_a_channel_and_a_port():
    (one,) = plan(book([path(1, channel=None)])).paths
    assert "a target needs a Channel name" in one.errors
    (two,) = plan(book([path(1, target_port=None)])).paths
    assert "Target port is required" in two.errors


def test_a_source_only_row_may_repeat_a_path_rows_source():
    p = plan(book([path(1), src_only(9, source="SRC-1", source_port=40001)]))
    assert p.ok and p.counts()["source"]["create"] == 1


def test_udp_and_rtp_source_bodies():
    p = plan(
        book(
            [
                src_only(
                    1,
                    source_mode=UDP,
                    source_passphrase=None,
                    source_multicast="239.1.1.17",
                    source_nic="10.20.0.10",
                    source_max_bitrate=40,
                ),
                src_only(2, source_mode=RTP, source_passphrase=None, source_fec="Yes"),
            ]
        )
    )
    assert p.ok, [x.errors for x in p.paths]
    udp, rtp = (x.steps[0].body for x in p.paths)
    assert udp["protocol"] == "udp" and udp["listening_port"] == 40001
    assert udp["multicast_address"] == "239.1.1.17" and udp["input_nic"] == "10.20.0.10"
    assert udp["max_bitrate"] == 40_000_000 and udp["target_broadcaster_id"] == 20885
    for key in ("srt_mode", "latency", "password", "use_fec"):
        assert key not in udp
    assert rtp["protocol"] == "rtp" and rtp["use_fec"] is True


def test_ip_source_rules():
    def errors(**kw):
        (x,) = plan(
            book([src_only(1, **{"source_mode": UDP, "source_passphrase": None, **kw})])
        ).paths
        return " ".join(x.errors)

    assert "isn't 224.0.0.0–239.255.255.255" in errors(source_multicast="10.1.1.1")
    assert "isn't an IPv4 address" in errors(source_nic="eth0")
    assert "Source FEC is for RTP" in errors(source_fec="Yes")
    assert "needs a broadcaster's name" in errors(source_broadcaster="Prefer primary")
    assert "has no passphrase" in errors(source_passphrase="secret")
    (srt,) = plan(book([src_only(1, source_multicast="239.1.1.1")])).paths
    assert "multicast group is for UDP and RTP" in " ".join(srt.errors)


def test_srt_source_needs_latency_when_defaults_leave_it_blank():
    d = {**DEFAULTS, "source_latency": None}
    p = plan(book([src_only(1), src_only(2, source_mode=UDP, source_passphrase=None)], [d]))
    by = {x.path: x for x in p.paths}
    assert "an SRT source needs Source latency" in by["p1"].errors
    assert by["p2"].action == "create"


def test_ip_ports_clash_on_a_broadcaster_unless_groups_differ():
    ip = {"source_mode": UDP, "source_passphrase": None}
    p = plan(
        book(
            [
                src_only(1, source_port=5000, **ip),
                src_only(2, source_port=5000, **ip),  # unicast clash
                src_only(3, source_port=6000, source_multicast="239.1.1.1", **ip),
                src_only(4, source_port=6000, source_multicast="239.1.1.2", **ip),
                src_only(5, source_port=7000, **ip),
                src_only(6, source_port=7000),  # SRT listener: also UDP on 7000
            ]
        )
    )
    msgs = {x.path: " ".join(m for s in x.steps for m in s.messages) for x in p.paths}
    assert "also used by SRC-2" in msgs["p1"] and "also used by SRC-1" in msgs["p2"]
    assert msgs["p3"] == "" and msgs["p4"] == ""
    assert "also used by SRC-6" in msgs["p5"]


def test_existing_udp_source_in_zen_holds_its_port():
    zen_udp = zen_source(
        9, "IRD-OLD", type="udp", protocol="udp", srt_mode=None, listening_port=5000
    )
    (x,) = plan(
        book([src_only(1, source_mode=UDP, source_passphrase=None, source_port=5000)]),
        zen_state(sources=[zen_udp]),
    ).paths
    assert "also used by IRD-OLD" in " ".join(x.steps[0].messages)


def test_existing_udp_source_updates_and_type_changes_fail():
    zen_udp = zen_source(
        1,
        "SRC-1",
        type="udp",
        protocol="udp",
        srt_mode=None,
        listening_port=40001,
        multicast_address="239.1.1.1",
        password=None,
    )
    state = zen_state(sources=[zen_udp])
    ip = {"source_mode": UDP, "source_passphrase": None}
    (same,) = plan(book([src_only(1, source_multicast="239.1.1.1", **ip)]), state).paths
    assert same.steps[0].action == "unchanged"
    (moved,) = plan(book([src_only(1, source_multicast="239.1.1.9", **ip)]), state).paths
    assert ("Multicast group", "239.1.1.1", "239.1.1.9") in [
        (c.field, c.old, c.new) for c in moved.steps[0].changes
    ]
    (srt,) = plan(book([src_only(1)]), state).paths
    assert "exists in ZEN as a UDP source, not SRT" in " ".join(srt.steps[0].messages)


def test_source_pid_mapping_profile():
    (x,) = plan(book([src_only(1, source_pid_mapping="Drop teletext")])).paths
    assert x.steps[0].body["pid_mapping_profile_id"] == 4
    (bad,) = plan(book([src_only(1, source_pid_mapping="Ghost")])).paths
    assert "PID mapping profile “Ghost” isn't in ZEN" in bad.errors


def test_plan_page_shows_a_source_only_row(admin_client, account, zen):
    data = wbk.build(
        {
            "Paths": [
                {
                    "path": "in-1",
                    "cluster": "us-east",
                    "source": "IRD-1",
                    "source_mode": UDP,
                    "source_port": 5000,
                    "source_broadcaster": "bx-1",
                }
            ],
            "Defaults": [{**DEFAULTS, "cluster": "us-east", "tags": "ops"}],
        }
    )
    resp = admin_client.post(
        "/admin/workbook/plan",
        data={"account_id": account.id, "workbook": (io.BytesIO(data), "w.xlsx")},
        content_type="multipart/form-data",
    )
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200 and "Source only: no channel yet" in html


# ---- one channel per feed: source + channel rows (v0.0.30) --------------------------------


def feed(n, **kw):
    row = path(n, channel=f"SRC-{n}-CH", target=None, target_port=None, target_passphrase=None)
    return {**row, **kw}


def test_source_and_channel_row_plans_both():
    p = plan(book([feed(1), feed(2)]))
    assert p.ok, [x.errors for x in p.paths]
    first = p.paths[0]
    assert [s.kind for s in first.steps] == ["source", "channel"]
    assert first.steps[1].body["sources"] == [{"source_id": None, "primary": True}]
    assert p.counts()["channel"]["create"] == 2 and p.counts()["target"]["create"] == 0


def test_targets_start_on_a_feeds_channel():
    # Slicers start on the ABC feed's channel; the other feeds' channels wait for them.
    slicers = [
        path(
            n,
            path=f"slce{n}",
            source="SRC-1",
            source_port=40001,
            channel="SRC-1-CH",
            target=f"SLCE{n}",
        )
        for n in (1, 2)
    ]
    p = plan(book([feed(1), *slicers, feed(3)]))
    assert p.ok, [x.errors for x in p.paths]
    counts = p.counts()
    assert counts["source"]["create"] == 2 and counts["channel"]["create"] == 2
    assert counts["target"]["create"] == 2


def test_feed_rows_sharing_a_channel_must_agree():
    p = plan(book([feed(1), feed(9, source="SRC-OTHER", channel="SRC-1-CH")]))
    by = {x.path: x for x in p.paths}
    assert "channel “SRC-1-CH” also on row 3 with different source" in " ".join(by["p9"].errors)


def test_plan_page_shows_a_feed_channel_row(admin_client, account, zen):
    data = wbk.build(
        {
            "Paths": [
                {
                    "path": "cbs",
                    "cluster": "us-east",
                    "source": "CBS-IN",
                    "source_port": 40020,
                    "source_broadcaster": "bx-1",
                    "channel": "CBS-CHANNEL",
                }
            ],
            "Defaults": [{**DEFAULTS, "cluster": "us-east", "tags": "ops"}],
        }
    )
    resp = admin_client.post(
        "/admin/workbook/plan",
        data={"account_id": account.id, "workbook": (io.BytesIO(data), "w.xlsx")},
        content_type="multipart/form-data",
    )
    assert "No target yet" in resp.get_data(as_text=True)
