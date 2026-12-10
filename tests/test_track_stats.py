"""Per-track content charts from a source's "source_pids" series (v0.0.18)."""

from __future__ import annotations

from app.models import ZenObject, db
from app.zen import stats as zs

MAIN = {"name": "source", "columns": ["time", "bitrate"], "values": [[1, 5], [2, 6]]}


def pids(pid, kind, columns, values):
    return {
        "name": "source_pids",
        "tags": {"pid": pid, "type": kind},
        "columns": ["time", *columns],
        "values": values,
    }


VIDEO = pids(
    256,
    "video",
    ["bitrate", "avg_epsnr", "frozen_video", "blank_picture", "silent_audio", "stream_quality"],
    [[2, 5100, 37.9, 0, 0, 0, 0], [1, 5000, 38.2, 0, 0, 0, 1]],
)
AUDIO = pids(
    257,
    "audio",
    ["bitrate", "silent_audio", "audio_clipping", "frozen_video", "stream_quality"],
    [[1, 300, 0, 0, 0, 0], [2, 310, 2, 0, 0, 0]],
)


def test_tracks_sorted_by_pid_with_type_specific_checks():
    tracks = zs.shape("source", "", [MAIN, AUDIO, VIDEO])["tracks"]
    video, audio = tracks
    assert video["label"] == "PID 256 · Video" and video["t"] == [1.0, 2.0]
    assert [m["key"] for m in video["metrics"]] == ["bitrate", "avg_epsnr", "stream_quality"]
    assert video["metrics"][2]["values"] == [1.0, 0.0]  # sorted oldest first
    assert video["clear"] == ["Frozen video", "Blank picture"]  # silent audio isn't a video check
    assert [m["key"] for m in audio["metrics"]] == ["bitrate", "silent_audio"]
    assert audio["clear"] == ["Audio clipping", "Missing or corrupt frames"]


def test_unknown_track_type_gets_every_check():
    odd = pids(300, "data", ["frozen_video", "silent_audio"], [[1, 1, 0]])
    (tr,) = zs.shape("source", "", [MAIN, odd])["tracks"]
    assert tr["label"] == "PID 300 · Data"
    assert [m["key"] for m in tr["metrics"]] == ["frozen_video"] and tr["clear"] == ["Silent audio"]


def test_tracks_without_data_or_for_targets_are_left_out():
    empty = pids(258, "audio", ["silent_audio"], [[1, None]])
    assert "tracks" not in zs.shape("source", "", [MAIN, empty])
    assert "tracks" not in zs.shape("target", "srt", [MAIN, VIDEO])
    # Tracks come through even when the source's own series is missing.
    assert len(zs.shape("source", "", [VIDEO])["tracks"]) == 1


def test_tracks_are_downsampled():
    long = pids(256, "video", ["avg_epsnr"], [[i, 40.0] for i in range(1000)])
    (tr,) = zs.shape("source", "", [MAIN, long])["tracks"]
    assert len(tr["t"]) <= zs.MAX_POINTS and len(tr["metrics"][0]["values"]) == len(tr["t"])


def test_stats_json_carries_tracks(admin_client, account, zen):
    zen.stats["/sources/1/stats"] = [MAIN, VIDEO]
    s = db.session.query(ZenObject).filter_by(kind="source", zen_id=1).one()
    body = admin_client.get(f"/objects/{s.id}/stats.json?range=1h").get_json()
    assert body["tracks"][0]["pid"] == 256
    page = admin_client.get(f"/objects/{s.id}").get_data(as_text=True)
    assert 'class="stats__tracks"' in page
