"""A broadcaster's setup on the Clusters page (read-only)."""

from __future__ import annotations

from app.zen import broadcaster_config as bc

BX = {
    "id": 70,
    "name": "bx-1",
    "broadcaster_cluster_id": 7,
    "is_backup": 0,
    "is_enabled": 1,
    "maintenance": 0,
    "state": "active",
    "api_user": "admin",
    "api_password": "s3cret-bx",
    "remote_access_key_id": 5,
    "private_ip": "10.0.0.10",
    "streaming_ip": None,
    "hostname": "us-east-abc12.example.io.zixi.com",
    "input_bw_limit": 0,
    "output_bw_limit": 500,
    "agentz_installed": 1,
    "agentz_last_report": "2026-12-15T07:15:56.000Z",
    "tunnel": {"id": 1, "online": 0, "port": 26573},
    "alertingProfile": {"id": 1, "name": "Default"},
    "broadcaster_cluster": {"api_password": "s3cret-cluster", "auth_param": "s3cret-auth"},
    "location": {"ip": {"display_name": "Ashburn, Virginia", "isp": "Example ISP"}},
    "status": {
        "ip": "203.0.113.10",
        "os": "Ubuntu 20.04",
        "license": "s3cret-licence",
        "hostid": "s3cret-host",
        "version": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.s3cretsig",
        "about": {"version": "1.18.13.46943", "platform": "Linux 64-bit"},
        "zixi_ports": {
            "regular": {"public": [2077, 2088], "private": [2088]},
            "dtls": {"public": [7077], "private": [7088]},
        },
        "nics": [{"name": "Any", "nic": "", "value": ""}, {"nic": "eth0", "value": "10.0.0.10"}],
        "dtls": {
            "ssl_cert_exists": True,
            "details": {
                "error_code": 2,
                "error_desc": "certificate is not valid",
                "issued_to": "example.io.zixi.com",
                "valid_until": "2027-07-20",
            },
        },
        "can_transcode": False,
    },
}


def _items(sections):
    return {s.title: {i.label: i.value for i in s.items} for s in sections}


def test_setup_groups_live_fields_and_hides_secrets():
    got = _items(bc.setup(BX, cluster_names={7: "us-east"}, key_names={5: "bx-tunnel"}))
    assert got["General"]["Cluster"] == "us-east" and got["General"]["Role"] == "Primary"
    assert got["General"]["Event profile"] == "Default"
    net = got["Network"]
    assert net["Public IP"] == "203.0.113.10"  # status.ip when streaming_ip is empty
    assert net["Zixi ports"] == "2077, 2088 public · 2088 private"
    assert net["DTLS ports"] == "7077 public · 7088 private"
    assert net["NICs"] == "eth0 10.0.0.10"
    assert net["Output limit"] == "500 Mb/s" and "Input limit" not in net
    assert net["Location"] == "Ashburn, Virginia · Example ISP"
    acc = got["Access"]
    assert acc["API password"] == "Set" and acc["SSH key"] == "bx-tunnel"
    assert acc["SSH tunnel"] == "Offline · port 26573"
    sw = got["Software"]
    assert (
        sw["Version"] == "18.13.46943" and sw["Certificate problem"] == "certificate is not valid"
    )
    assert "Cloud" not in got
    assert "s3cret" not in repr(got)


def test_setup_route(admin_client, account, zen):
    zen.lookups["/broadcasters/70"] = BX
    zen.lookups["/clusters"] = [{"id": 7, "name": "us-east"}]
    html = admin_client.get(f"/clusters/{account.id}/broadcasters/70/setup").get_data(as_text=True)
    assert "us-east" in html and "bx-tunnel" in html and "2077, 2088 public" in html
    assert "s3cret" not in html and "eyJ" not in html


def test_setup_route_errors_and_access(client, account, zen, make_user):
    from tests.conftest import login

    zen.fail[("GET", "/broadcasters/70")] = (500, "Boom")
    make_user(accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    resp = client.get(f"/clusters/{account.id}/broadcasters/70/setup")
    assert resp.status_code == 200 and "Boom" in resp.get_data(as_text=True)


def test_clusters_page_links_each_broadcasters_setup(admin_client, account, zen):
    zen.lookups["/clusters"] = [{"id": 7, "name": "us-east"}]
    zen.lookups["/broadcasters"] = [{"id": 70, "name": "bx-1", "broadcaster_cluster_id": 7}]
    page = admin_client.get("/clusters?refresh=1").get_data(as_text=True)
    assert f"/clusters/{account.id}/broadcasters/70/setup" in page
    assert f'id="bx-setup-{account.id}-70" hidden' in page
