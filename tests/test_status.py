"""A source's live status panel, and the extra statistics (v0.0.17)."""

from __future__ import annotations

from app.models import ZenObject, db
from app.zen import stats as zs
from app.zen import status as zst
from tests.conftest import login

# Trimmed from a real GET /sources/{id} reply (2026-12-06).
STATUS = {
    "active_broadcaster": {
        "id": 20885,
        "name": "zixi005-mse",
        "private_ip": "10.7.49.83",
        "streaming_ip": "54.158.82.172",
        "streaming_port": 2077,
    },
    "app": "Broadcaster",
    "arq_recv_dropped": 0,
    "arq_recv_packets": 12,
    "bitrate": 30523.625,
    "build": 46943,
    "change_time": "2026-Dec-05 23:53:57",
    "device": "Linux 64bit",
    "dtls": False,
    "encrypted": False,
    "encryption_description": "",
    "fec_recv_packets": 0,
    "maxbitrate": 58686224,
    "net_recv_packets": 81981374,
    "online": True,
    "source_ip": "File",
    "up_time": 29486,
    "vbr_stream": True,
    "tr101": {
        "bitrate": 30523625,
        "status": {"p1_ok": True, "p2_ok": False, "tr101_error_string": "None"},
        "errors": [
            {"count": 0, "name": "TS_sync_loss", "pid": -1, "type": "p1"},
            {"count": 3, "name": "PCR_accuracy_error", "pid": 256, "type": "p2"},
            {"count": 0, "name": "Frozen_video", "pid": -1, "type": "ca"},
        ],
        "programs": [
            {
                "general": {"name": "Big Buck Bunny", "provider": "FFmpeg"},
                "epids": [
                    {
                        "type": "MPEG2_VIDEO",
                        "pid": 256,
                        "width": 1920,
                        "height": 1080,
                        "FPS": 60,
                        "interlaced": False,
                        "chroma": "4:2:0",
                        "bit_depth_luma": 8,
                        "gop_structure": "IPPPPPPPPPPPPPPP",
                        "average_bitrate": 38250157,
                        "CC_errors": 0,
                        "lost_frames": 2,
                    },
                    {
                        "type": "MPEG1_AUDIO",
                        "pid": 257,
                        "actual_channels": 2,
                        "actual_sample_rate": 48000,
                        "lang": "und",
                        "levels": [-57, -59],
                        "average_bitrate": 336626,
                    },
                ],
            }
        ],
    },
}


def src(zen_id=1):
    return db.session.query(ZenObject).filter_by(kind="source", zen_id=zen_id).one()


# ---- summarize ------------------------------------------------------------------


def test_summarize_a_real_status():
    st = zst.summarize({"generalStatus": "good", "status": STATUS})
    assert st.online is True and st.up_for == "8 h 11 min"
    assert st.bitrate == "30.5 Mb/s" and st.max_bitrate == "58.7 Mb/s" and st.vbr is True
    assert st.broadcaster == "zixi005-mse"
    assert st.broadcaster_address == "54.158.82.172:2077 · private 10.7.49.83"
    assert st.input == "File" and st.software == "Broadcaster · Linux 64bit · build 46943"
    assert st.encryption == "Not encrypted"
    assert ("Recovered by ARQ", "12") in st.packets and (
        "Packets received",
        "81,981,374",
    ) in st.packets
    assert st.p1_ok is True and st.p2_ok is False and st.tr101_note is None
    assert st.checks_run == 3
    assert [(c.name, c.kind, c.count, c.pid) for c in st.failing] == [
        ("PCR accuracy error", "Priority 2", 3, 256)
    ]
    assert st.program == "Big Buck Bunny (FFmpeg)"
    video, audio = st.tracks
    assert video.codec == "MPEG-2 video" and video.bitrate == "38.3 Mb/s"
    assert video.detail == "1920×1080 · 60p · 4:2:0 8-bit · GOP IPPPPPPPPPPP…"
    assert video.problems == ["2 lost frames"]
    assert audio.detail == "2 ch · 48 kHz · levels -57 / -59 dB" and audio.problems == []


def test_summarize_falls_back_and_tolerates_junk():
    st = zst.summarize({"status": {"online": False, "bitrate": 1500, "up_time": 99}})
    assert st.online is False and st.up_for is None and st.bitrate == "1.50 Mb/s"
    assert not st.tr101 and st.tracks == []
    assert zst.summarize({}).empty
    assert zst.summarize({"status": "weird", "generalStatus": None}).empty
    odd = zst.summarize({"status": {"tr101": {"errors": "x", "programs": [None, {"epids": [1]}]}}})
    assert odd.tr101 and odd.checks_run == 0 and odd.tracks == []


def test_formatters():
    assert zst.fmt_duration(45) == "45 s" and zst.fmt_duration(720) == "12 min"
    assert zst.fmt_duration(3 * 86400 + 4 * 3600) == "3 d 4 h" and zst.fmt_duration(None) == "—"
    assert zst.fmt_bps(999) == "999 b/s" and zst.fmt_bps(2_500) == "2.50 kb/s"


# ---- the panel -----------------------------------------------------------------


def test_status_panel_is_live(admin_client, account, zen):
    zen.sources[0].update(status=STATUS)
    s = src()
    page = admin_client.get(f"/objects/{s.id}").get_data(as_text=True)
    assert f"/objects/{s.id}/status" in page and 'id="live-status"' in page

    html = admin_client.get(f"/objects/{s.id}/status").get_data(as_text=True)
    assert "Online" in html and "8 h 11 min" in html and "zixi005-mse" in html
    assert "PCR accuracy error" in html and "Priority 2 errors" in html
    assert "MPEG-2 video" in html and "Big Buck Bunny" in html


def test_status_panel_without_status_or_with_errors(admin_client, account, zen):
    s = src()
    assert "reports no status" in admin_client.get(f"/objects/{s.id}/status").get_data(as_text=True)
    zen.fail[("GET", "/sources/1")] = (500, "Boom")
    assert "Boom" in admin_client.get(f"/objects/{s.id}/status").get_data(as_text=True)


def test_status_panel_is_for_sources_only(admin_client, account):
    t = db.session.query(ZenObject).filter_by(kind="target").first()
    assert admin_client.get(f"/objects/{t.id}/status").status_code == 404
    page = admin_client.get(f"/objects/{t.id}").get_data(as_text=True)
    assert 'id="live-status"' not in page


def test_status_panel_needs_access(client, account, make_user):
    s = src()
    make_user("viewer@example.com", "pw-123456789")
    login(client, "viewer@example.com", "pw-123456789")
    assert client.get(f"/objects/{s.id}/status").status_code == 404


# ---- statistics ----------------------------------------------------------------


def _series(columns, values):
    return [{"name": "source", "columns": ["time", *columns], "values": values}]


def test_new_source_metrics_are_charted():
    out = zs.shape(
        "source",
        "",
        _series(
            ["bitrate", "recovered", "reconnections", "packets"],
            [[1, 10, 4, 0, 100], [2, 12, 0, 1, 100]],
        ),
    )
    keys = [m["key"] for m in out["metrics"]]
    assert keys == ["bitrate", "recovered", "reconnections"]  # packets isn't charted


def test_availability_from_per_interval_values():
    # 60 s of uptime in each minute, then 30 s up and 30 s down.
    vals = [[t, 60, 0] for t in range(1, 10)] + [[10, 30, 30]]
    out = zs.shape("source", "", _series(["total_uptime", "total_downtime"], vals))
    assert out["availability"] == {"percent": round(100 * 570 / 600, 2), "downtime_s": 30}


def test_availability_from_running_totals():
    # Uptime climbs a minute a step; downtime grows by 120 s once; then a reset
    # (the reset's own values count as a fresh start).
    vals = [
        [1, 1000, 50],
        [2, 1060, 50],
        [3, 1120, 170],
        [4, 1180, 170],
        [5, 1240, 170],
        [6, 1300, 170],
        [7, 60, 0],
    ]
    out = zs.shape("source", "", _series(["total_uptime", "total_downtime"], vals))
    up, down = 5 * 60 + 60, 120
    assert out["availability"] == {"percent": round(100 * up / (up + down), 2), "downtime_s": down}


def test_availability_is_left_out_when_unknown():
    assert "availability" not in zs.shape("source", "", _series(["bitrate"], [[1, 5]]))
    zeros = _series(["total_uptime", "total_downtime"], [[1, 0, 0], [2, 0, 0]])
    assert "availability" not in zs.shape("source", "", zeros)
    target = [
        {
            "name": "target",
            "columns": ["time", "total_uptime", "total_downtime"],
            "values": [[1, 5, 5]],
        }
    ]
    assert "availability" not in zs.shape("target", "srt", target)
