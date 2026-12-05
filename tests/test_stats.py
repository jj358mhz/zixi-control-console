"""Statistics: shaping ZEN Master's series, the JSON route, the detail page."""

from __future__ import annotations

from datetime import UTC, datetime

from app.models import ZenObject, db
from app.zen import stats as zs


def obj(kind, zen_id):
    return db.session.query(ZenObject).filter_by(kind=kind, zen_id=zen_id).one()


SOURCE_REPLY = [
    {
        "name": "source",
        "columns": ["time", "bitrate", "rtt", "jitter", "not_recovered", "tr101_cc_errors"],
        "values": [
            [1764950460, 5_000_000, 40, 2.5, 0, None],
            [1764950400, 4_000_000, 38, 2.0, 1, None],
        ],
    },
    {
        "name": "source_pids",
        "tags": {"pid": 256, "type": "video"},
        "columns": ["time", "bitrate"],
        "values": [[1764950400, 999]],
    },
]


# ---- shaping ------------------------------------------------------------------


def test_shape_uses_the_objects_own_series_sorted_by_time():
    out = zs.shape("source", "", SOURCE_REPLY)
    assert out["t"] == [1764950400, 1764950460]
    by_key = {m["key"]: m for m in out["metrics"]}
    assert by_key["bitrate"]["values"] == [4_000_000, 5_000_000]
    assert by_key["rtt"]["unit"] == "ms"
    # A metric with no values at all isn't charted.
    assert "tr101_cc_errors" not in by_key
    assert [m["key"] for m in out["metrics"]] == ["bitrate", "rtt", "jitter", "not_recovered"]


def test_shape_scales_zixi_pull_and_push_kbps_to_bps():
    reply = [{"name": "t", "columns": ["time", "bitrate"], "values": [[1, 2500]]}]
    assert zs.shape("target", "push", reply)["metrics"][0]["values"] == [2_500_000]
    assert zs.shape("target", "srt", reply)["metrics"][0]["values"] == [2500]


def test_shape_accepts_millisecond_and_iso_times():
    reply = [
        {
            "name": "t",
            "columns": ["time", "bitrate"],
            "values": [[1764950400000, 1], ["2025-12-05T16:01:00Z", 2], [None, 3]],
        }
    ]
    out = zs.shape("target", "srt", reply)
    assert out["t"] == [1764950400, datetime(2025, 12, 5, 16, 1, tzinfo=UTC).timestamp()]


def test_shape_downsamples_long_series_by_averaging():
    n = zs.MAX_POINTS * 3
    reply = [
        {
            "name": "t",
            "columns": ["time", "bitrate"],
            "values": [[i, None if i % 3 == 2 else 10.0] for i in range(n)],
        }
    ]
    out = zs.shape("target", "srt", reply)
    assert len(out["t"]) == zs.MAX_POINTS
    # Gaps stay out of the average.
    assert set(out["metrics"][0]["values"]) == {10.0}


def test_shape_tolerates_odd_replies():
    for reply in (None, {}, [], [{"name": "x"}], [{"name": "x", "columns": [], "values": []}]):
        assert zs.shape("source", "", reply) == {"t": [], "metrics": []}


def test_has_stats():
    assert zs.has_stats("source", "")
    assert zs.has_stats("target", "srt") and zs.has_stats("target", "http")
    assert not zs.has_stats("target", "ndi")
    assert not zs.has_stats("channel", "passthrough")


# ---- route --------------------------------------------------------------------


def test_stats_json_for_a_target(admin_client, account, zen):
    zen.stats["/targets/srt/100/stats"] = [
        {"name": "srt", "columns": ["time", "bitrate"], "values": [[1764950400, 7_000_000]]}
    ]
    t = obj("target", 100)
    resp = admin_client.get(f"/objects/{t.id}/stats.json?range=6h")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["metrics"][0]["values"] == [7_000_000]
    assert body["to"] - body["from"] == 6 * 3600
    params = zen.stats_params[-1]
    assert params["from"].endswith(".000Z") and params["to"].endswith(".000Z")

    # Cached: a second look within 30 s doesn't call ZEN Master again.
    admin_client.get(f"/objects/{t.id}/stats.json?range=6h")
    assert len(zen.stats_params) == 1


def test_stats_json_errors(admin_client, account, zen):
    s = obj("source", 1)
    assert admin_client.get(f"/objects/{s.id}/stats.json?range=2y").status_code == 400
    resp = admin_client.get(f"/objects/{s.id}/stats.json")
    assert resp.status_code == 502 and resp.get_json()["error"] == "No stats"
    c = obj("channel", 10)
    assert admin_client.get(f"/objects/{c.id}/stats.json").status_code == 404


def test_stats_json_needs_access(client, account, make_user):
    from tests.conftest import login

    make_user()
    login(client, "op@example.com", "operator-pass-1")
    s = obj("source", 1)
    assert client.get(f"/objects/{s.id}/stats.json").status_code == 404


def test_detail_page_has_stats_for_sources_and_targets_only(admin_client, account):
    for kind, zen_id, expected in (
        ("source", 1, True),
        ("target", 100, True),
        ("channel", 10, False),
    ):
        html = admin_client.get(f"/objects/{obj(kind, zen_id).id}").get_data(as_text=True)
        assert ('id="stats"' in html) is expected, kind
        assert ("js/stats.js" in html) is expected, kind
