"""Clusters and MUX inspect pages (v0.0.31): read-only views of ZEN Master."""

from __future__ import annotations

import pytest

from app.models import ZenObject, db
from app.zen import clusters as zc
from app.zen import mux
from tests.conftest import login

CLUSTERS = [
    {
        "id": 7,
        "name": "EDGE",
        "generalStatus": "good",
        "region": "",
        "api_password": "s3cret-api",
        "auth_param": "s3cret-auth",
        "activation_key": "s3cret-key",
    },
    {
        "id": 8,
        "name": "AWS-EAST",
        "generalStatus": "warning",
        "aws_account_id": 3,
        "region": "us-east-1",
        "bx_input_bw_limit": 900,
    },
]
BROADCASTERS = [
    {
        "id": 70,
        "name": "bx-1",
        "broadcaster_cluster_id": 7,
        "generalStatus": "good",
        "streaming_ip": "203.0.113.10",
        "private_ip": "10.0.0.10",
        "is_backup": 0,
        "api_password": "s3cret-bx",
        "status": {"cpu": 37.4, "ram": 61, "inputs": [{}, {}], "outputs": []},
    },
    {
        "id": 71,
        "name": "bx-2",
        "broadcaster_cluster_id": 7,
        "generalStatus": "error",
        "is_backup": 1,
        "maintenance": 1,
    },
]


def srt(id, name, port, bx=70, cluster=7, **kw):
    return {
        "id": id,
        "name": name,
        "type": "srt",
        "srt_mode": "push",
        "listening_port": port,
        "target_broadcaster_id": bx,
        "broadcaster_cluster_id": cluster,
        **kw,
    }


def udp(id, name, port, group=None, bx=70):
    return {
        "id": id,
        "name": name,
        "type": "udp",
        "protocol": "udp",
        "listening_port": port,
        "multicast_address": group,
        "target_broadcaster_id": bx,
        "broadcaster_cluster_id": 7,
    }


def build(sources, channels=(), targets=()):
    return zc.build(
        CLUSTERS, BROADCASTERS, list(sources), {"delivery": list(channels)}, {"srt": list(targets)}
    )


def test_clusters_broadcasters_and_where():
    page = build([])
    edge, aws = sorted(page.clusters, key=lambda c: c.name, reverse=True)
    assert (edge.name, edge.where, aws.where) == ("EDGE", "Manual", "AWS · us-east-1")
    assert aws.input_limit == 900
    b1, b2 = edge.broadcasters
    assert (b1.cpu, b1.ram, b1.inputs, b1.outputs) == (37.4, 61, 2, 0) and not b1.backup
    assert b2.status == "bad" and b2.backup and b2.maintenance and b2.cpu is None


def test_ports_per_broadcaster_with_multicast_and_clashes():
    page = build(
        [
            srt(1, "ABC-IN", 40005),
            udp(2, "CBS-IN", 40005),  # unicast UDP on the same port: clash
            udp(3, "NBC-A", 5000, "239.1.1.1"),
            udp(4, "NBC-B", 5000, "239.1.1.2"),  # same port, other group: fine
            srt(5, "FOX-IN", 40005, bx=71),  # other broadcaster: fine
            {
                "id": 6,
                "name": "PULL",
                "type": "srt",
                "srt_mode": "pull",
                "remote_port": 9000,
                "broadcaster_cluster_id": 7,
                "target_broadcaster_id": -1,
            },
        ]
    )
    edge = next(c for c in page.clusters if c.name == "EDGE")
    b1, b2 = edge.broadcasters
    assert [(p.port, p.group, p.what, p.clash) for p in b1.ports] == [
        (5000, "239.1.1.1", "UDP", False),
        (5000, "239.1.1.2", "UDP", False),
        (40005, None, "SRT listener", True),
        (40005, None, "UDP", True),
    ]
    assert [p.ref.name for p in b2.ports] == ["FOX-IN"] and edge.clashes == 2 and edge.bx_ports == 5


def test_feeds_and_cluster_wide_target_ports():
    sources = [srt(1, "ABC-IN", 40005), srt(2, "CBS-IN", 40010), srt(3, "SPARE", 40015)]
    channels = [
        {"id": 10, "name": "ABC-CH", "broadcaster_cluster_id": 7, "sources": [{"source_id": 1}]},
        {"id": 11, "name": "CBS-CH", "broadcaster_cluster_id": 7, "sources": [{"source_id": 2}]},
    ]
    targets = [
        {"id": 100, "name": "SLICER1", "pull_mode": 1, "port": 45005, "passthrough_channel_id": 10},
        {"id": 101, "name": "SLICER2", "pull_mode": 1, "port": 45005, "passthrough_channel_id": 11},
        {"id": 102, "name": "PUSHER", "pull_mode": 0, "port": 9, "passthrough_channel_id": 10},
    ]
    edge = next(c for c in build(sources, channels, targets).clusters if c.name == "EDGE")
    feeds = {f.channel.name: f for f in edge.feeds}
    assert [s.name for s in feeds["ABC-CH"].sources] == ["ABC-IN"]
    assert [t.name for t in feeds["ABC-CH"].targets] == ["PUSHER", "SLICER1"]
    assert feeds["CBS-CH"].targets[0].name == "SLICER2"
    assert [(p.port, p.ref.name, p.clash) for p in edge.target_ports] == [
        (45005, "SLICER1", True),
        (45005, "SLICER2", True),
    ]
    assert [s.name for s in edge.loose_sources] == ["SPARE"]


# ---- MUX inspect ---------------------------------------------------------------------

MPTS = {
    "status": {
        "online": True,
        "tr101": {
            "bitrate": 38_000_000,
            "programs": [
                {
                    "general": {
                        "number": 2,
                        "name": "FOX East",
                        "provider": "FOX",
                        "pmt_pid": 200,
                        "pcr_pid": 201,
                    },
                    "epids": [
                        {"pid": 202, "type": "MPEG1_AUDIO", "average_bitrate": 192_000},
                        {
                            "pid": 201,
                            "type": "H264_VIDEO",
                            "average_bitrate": 12_000_000,
                            "width": 1920,
                            "height": 1080,
                        },
                    ],
                },
                {
                    "general": {"number": 1, "name": "FOX West", "pmt_pid": 100, "pcr_pid": 101},
                    "epids": [
                        {
                            "pid": 101,
                            "type": "H264_VIDEO",
                            "average_bitrate": 11_000_000,
                            "scrambled": True,
                        }
                    ],
                },
            ],
        },
    }
}


def test_inspect_groups_programs_and_pids():
    view = mux.inspect(MPTS)
    assert view.online and view.analysed and view.kind == "MPTS · 2 programs"
    one, two = view.programs
    assert (one.number, one.name, one.pmt_pid, one.scrambled) == (1, "FOX West", 100, True)
    assert one.tracks[0].problems[0] == "scrambled"
    assert (two.number, two.provider, two.pcr_pid) == (2, "FOX", 201)
    assert [t.pid for t in two.tracks] == [201, 202]  # by PID
    assert two.bps == 12_192_000


def test_inspect_without_analysis():
    assert not mux.inspect({}).analysed and mux.inspect({}).kind == "—"
    odd = mux.inspect({"status": {"tr101": {"programs": [None, {"general": "x", "epids": [1]}]}}})
    assert odd.analysed and len(odd.programs) == 1 and odd.programs[0].tracks == []


# ---- pages -------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_cache():
    zc._CACHE.clear()


def test_clusters_page_never_shows_secrets(admin_client, account, zen):
    zen.lookups["/clusters"] = CLUSTERS
    zen.lookups["/broadcasters"] = BROADCASTERS
    html = admin_client.get("/clusters").get_data(as_text=True)
    assert "EDGE" in html and "bx-1" in html and "203.0.113.10" in html and "37%" in html
    assert "s3cret" not in html
    # Cached: a second view doesn't call ZEN again; Refresh does.
    calls = len(zen.calls)
    admin_client.get("/clusters")
    assert len(zen.calls) == calls
    admin_client.get("/clusters?refresh=1")
    assert len(zen.calls) > calls


def test_clusters_page_shows_errors(admin_client, account, zen):
    zen.fail[("GET", "/clusters")] = (500, "Boom")
    assert "Boom" in admin_client.get("/clusters").get_data(as_text=True)


def test_mux_page_and_inspect(admin_client, account, zen):
    zen.sources[0].update(status=MPTS["status"])
    src = db.session.query(ZenObject).filter_by(kind="source", zen_id=1).one()
    page = admin_client.get(f"/mux?source={src.id}").get_data(as_text=True)
    assert "cam-1" in page and f"/mux/{src.id}" in page
    html = admin_client.get(f"/mux/{src.id}").get_data(as_text=True)
    assert "MPTS · 2 programs" in html and "FOX West" in html and "PMT PID 100" in html
    assert "Scrambled" in html
    detail = admin_client.get(f"/objects/{src.id}").get_data(as_text=True)
    assert f"/mux?source={src.id}" in detail


def test_mux_inspect_is_limited_to_the_users_accounts(client, account, zen, make_user):
    src = db.session.query(ZenObject).filter_by(kind="source", zen_id=1).one()
    make_user("op@example.com", "operator-pass-1", accounts=[])
    login(client, "op@example.com", "operator-pass-1")
    assert client.get(f"/mux/{src.id}").status_code == 404
    assert "cam-1" not in client.get("/mux").get_data(as_text=True)
    chan = db.session.query(ZenObject).filter_by(kind="channel").first()
    login(client)
    assert client.get(f"/mux/{chan.id}").status_code == 404


def test_clusters_hidden_from_the_key_are_shown_by_id():
    sources = [
        srt(1, "ABC-IN", 40005, bx=999, cluster=4328),
        srt(2, "B", 40005, bx=999, cluster=4328),
    ]
    channels = [
        {"id": 10, "name": "ABC-CH", "broadcaster_cluster_id": 4328, "sources": [{"source_id": 1}]}
    ]
    page = zc.build([], [], sources, {"delivery": channels}, {"srt": []})
    (c,) = page.clusters
    assert page.hidden and c.hidden and c.name == "#4328"
    (b,) = c.broadcasters
    assert b.name == "#999" and [p.clash for p in b.ports] == [True, True]
    assert c.feeds[0].channel.name == "ABC-CH"


def test_clusters_page_explains_hidden_clusters(admin_client, account, zen):
    zen.sources[0].update(
        srt_mode="push",
        listening_port=40005,
        broadcaster_cluster_id=4328,
        target_broadcaster_id=999,
    )
    html = admin_client.get("/clusters?refresh=1").get_data(as_text=True)
    assert "#4328" in html and "didn't list some clusters" in html


def test_broadcaster_raw_view_masks_secrets(admin_client, account, zen):
    zen.lookups["/clusters"] = CLUSTERS
    zen.lookups["/broadcasters"] = [
        {**BROADCASTERS[0], "activation_key": "s3cret-act", "tunnel": {"port": 22}}
    ]
    zen.lookups["/broadcasters/70"] = {
        **BROADCASTERS[0],
        "status": {"cpu": 7.5, "disk": 78.4},
        "api_password": "s3cret-bx2",
    }
    page = admin_client.get("/clusters?refresh=1").get_data(as_text=True)
    assert f"/clusters/{account.id}/broadcasters/70/raw" in page
    html = admin_client.get(f"/clusters/{account.id}/broadcasters/70/raw").get_data(as_text=True)
    assert "GET /broadcasters/70" in html and "78.4" in html and "203.0.113.10" in html
    assert "s3cret" not in html


def test_broadcaster_raw_view_is_admin_only(client, account, make_user):
    make_user("op@example.com", "operator-pass-1", accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    assert client.get(f"/clusters/{account.id}/broadcasters/70/raw").status_code == 403


# ---- live broadcaster fields (v0.0.36) --------------------------------------------------

LIVE_BX = {
    "id": 20885,
    "name": "zixi005-mse",
    "broadcaster_cluster_id": 7,
    "generalStatus": "good",
    "state": "active",
    "private_ip": "10.7.49.83",
    "object_link": "https://zen.example/clusters/x/broadcaster",
    "hostname": "msi-ops.example",
    "agentz_installed": 1,
    "location": {
        "ip": {"display_name": "Ashburn, Virginia, United States", "isp": "amazon.com Inc."}
    },
    "status": {
        "ip": "54.158.82.172",
        "cpu": 7.5,
        "ram": 16.4,
        "disk_space": 78.4,
        "input_kbps": 32006,
        "output_kbps": 185364,
        "inputs": [{}] * 8,
        "inputs_count": 8,
        "outputs": [],
        "outputs_count": 8,
        "up_time_seconds": 12212210,
        "about": {"version": "1.18.13.46943"},
        "version": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl",
        "license": {"lics": [{"name": "pro"}]},
        "hostid": "5e64548d5f1b48",
    },
}


def test_live_broadcaster_fields_are_read_from_where_zen_puts_them():
    page = zc.build(CLUSTERS, [LIVE_BX], [], {"delivery": []}, {})
    (b,) = next(c for c in page.clusters if c.name == "EDGE").broadcasters
    assert b.public_ip == "54.158.82.172" and b.private_ip == "10.7.49.83"
    assert (b.inputs, b.outputs) == (8, 8)  # counts, not the empty outputs list
    assert (b.disk, b.in_bps, b.out_bps) == (78.4, 32_006_000, 185_364_000)
    assert b.version == "18.13.46943" and b.agentz is True and b.up_seconds == 12212210
    assert b.location == "Ashburn, Virginia, United States · amazon.com Inc."
    assert b.link.startswith("https://zen.example/")


def test_clusters_page_shows_live_fields(admin_client, account, zen):
    zen.lookups["/clusters"] = CLUSTERS
    zen.lookups["/broadcasters"] = [LIVE_BX]
    html = admin_client.get("/clusters?refresh=1").get_data(as_text=True)
    for text in (
        "54.158.82.172",
        "78%",
        "32.0 Mb/s",
        "185 Mb/s",
        "8 · 8",
        "18.13.46943",
        "AgentZ",
        "Ashburn",
        "https://zen.example/clusters/x/broadcaster",
    ):
        assert text in html, text


def test_raw_view_masks_tokens_licence_and_host_id(admin_client, account, zen):
    zen.lookups["/broadcasters"] = [LIVE_BX]
    zen.lookups["/broadcasters/20885"] = LIVE_BX
    html = admin_client.get(f"/clusters/{account.id}/broadcasters/20885/raw").get_data(as_text=True)
    assert "eyJhbGci" not in html and "5e64548d5f1b48" not in html and '"pro"' not in html
    assert "1.18.13.46943" in html and "54.158.82.172" in html
