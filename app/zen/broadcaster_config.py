"""A broadcaster's settings, shown read-only on the Clusters page.

Built from `GET /broadcasters/{id}`. Field names come from a live reply, not
the API spec. The reply carries secrets: `api_password` in plain text, the
licence, host id and a signed token in `status.version`, and the cluster's own
secrets in `broadcaster_cluster`. Only whitelisted fields are shown, and the
API password only as Set or Not set.
"""

from __future__ import annotations

from typing import Any

from app.zen.cluster_config import Item, Section, _secret, _when, _yes
from app.zen.clusters import _location, _version


def _d(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _ports(zp: dict[str, Any], kind: str) -> str | None:
    """ "2077, 2088 public · 2088 private" from status.zixi_ports[kind]."""
    side = _d(zp.get(kind))
    bits = []
    for where in ("public", "private"):
        ports = side.get(where)
        if isinstance(ports, list) and ports:
            bits.append(f"{', '.join(str(p) for p in ports)} {where}")
    return " · ".join(bits) or None


def _nics(nics: Any) -> str | None:
    if not isinstance(nics, list):
        return None
    out = []
    for n in nics:
        if not isinstance(n, dict) or not n.get("value"):
            continue  # "Any"
        name = str(n.get("nic") or n.get("name") or "")
        out.append(f"{name} {n['value']}".strip())
    return ", ".join(out) or None


def _limit(v: Any) -> str | None:
    return f"{v} Mb/s" if isinstance(v, int | float) and v > 0 else None


def _cert(st: dict[str, Any]) -> list[tuple]:
    dtls = _d(st.get("dtls"))
    details = _d(dtls.get("details"))
    if not dtls:
        return []
    problem = details.get("error_desc") if details.get("error_code") else None
    return [
        ("DTLS certificate", "Installed" if dtls.get("ssl_cert_exists") else "None"),
        ("Issued to", details.get("issued_to"), True),
        ("Issued by", details.get("issued_by")),
        ("Valid until", details.get("valid_until")),
        ("Certificate problem", problem),
    ]


def setup(
    row: dict[str, Any],
    *,
    cluster_names: dict[int, str] | None = None,
    key_names: dict[int, str] | None = None,
) -> list[Section]:
    """A broadcaster's settings, grouped; empty values and empty sections left out."""
    cluster_names, key_names = cluster_names or {}, key_names or {}
    st = _d(row.get("status"))
    about = _d(st.get("about"))
    zp = _d(st.get("zixi_ports"))
    tunnel = _d(row.get("tunnel"))
    profile = _d(row.get("alertingProfile"))
    cid = row.get("broadcaster_cluster_id")
    key = row.get("remote_access_key_id")

    general = [
        ("Cluster", cluster_names.get(cid, f"#{cid}") if cid else None),
        ("Role", "Backup" if _yes(row.get("is_backup")) == "Yes" else "Primary"),
        ("State", row.get("state")),
        ("Enabled", _yes(row.get("is_enabled"))),
        ("Maintenance", _yes(row.get("maintenance"))),
        ("Muted", _yes(row.get("active_mute") or row.get("muted"))),
        ("Event profile", profile.get("name")),
        ("Created", _when(row.get("created_at"))),
        ("Updated", _when(row.get("updated_at"))),
    ]
    network = [
        ("Public IP", row.get("streaming_ip") or st.get("ip"), True),
        ("Private IP", row.get("private_ip") or st.get("private_ip"), True),
        ("Hostname", row.get("hostname"), True),
        ("Location", _location(row)),
        ("NICs", _nics(st.get("nics")), True),
        ("Zixi ports", _ports(zp, "regular")),
        ("DTLS ports", _ports(zp, "dtls")),
        ("Input limit", _limit(row.get("input_bw_limit"))),
        ("Output limit", _limit(row.get("output_bw_limit"))),
    ]
    tunnel_state = None
    if tunnel:
        online = "online" if _yes(tunnel.get("online")) == "Yes" else "offline"
        port = f" · port {tunnel['port']}" if tunnel.get("port") else ""
        tunnel_state = f"{online.capitalize()}{port}"
    access = [
        ("API user", row.get("api_user"), True),
        ("API password", _secret(row.get("api_password"))),
        ("SSH key", key_names.get(key, f"#{key}") if key else None),
        ("SSH tunnel", tunnel_state),
        ("Tunnel host", row.get("tunnel_hostname"), True),
        ("Tunnel user", row.get("tunnel_username"), True),
    ]
    software = [
        ("Version", _version(st)),
        ("OS", st.get("os")),
        ("Platform", about.get("platform")),
        ("Can transcode", _yes(st.get("can_transcode"))),
        ("AgentZ", _yes(row.get("agentz_installed"))),
        ("AgentZ last report", _when(row.get("agentz_last_report"))),
        *_cert(st),
    ]
    cloud = [
        ("Instance type", row.get("instance_type"), True),
        ("Image", row.get("image_id"), True),
        ("Cloud id", row.get("cloud_id"), True),
        ("Elastic IP allocation", row.get("eip_allocation_id"), True),
    ]

    out = []
    for title, rows in (
        ("General", general),
        ("Network", network),
        ("Access", access),
        ("Software", software),
        ("Cloud", cloud),
    ):
        items = [
            Item(r[0], str(r[1]), len(r) > 2 and r[2])
            for r in rows
            if r[1] is not None and r[1] != ""
        ]
        if items:
            out.append(Section(title, items))
    return out
