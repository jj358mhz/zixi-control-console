"""A broadcaster's settings, shown read-only on the Clusters page, and a create
and edit form for broadcasters in manual clusters.

Built from `GET /broadcasters/{id}`. Field names come from a live reply, not
the API spec. The reply carries secrets: `api_password` in plain text, the
licence, host id and a signed token in `status.version`, and the cluster's own
secrets in `broadcaster_cluster`. Only whitelisted fields are shown, and the
API password only as Set or Not set.
"""

from __future__ import annotations

import ipaddress
from typing import Any

from app.zen.cluster_config import Item, Section, _f, _secret, _when, _yes
from app.zen.clusters import _location, _version
from app.zen.forms import FormSpec, Plan

CREATE_PATH = "/broadcasters"

# POST /broadcasters and PUT /broadcasters/{id}. Required by ZEN on create:
# name, broadcaster_cluster_id (from the page the form is opened on),
# api_user, api_password, remote_access_key_id. The cluster can't be changed.
FIELDS = [
    _f("name", "Name", required=True),
    _f(
        "is_backup",
        "Backup",
        "boolean",
        required=True,
        help="No: a primary, an active member of the cluster. Yes: used only when primaries can't be.",
    ),
    _f(
        "streaming_ip",
        "Public IP",
        help="Where senders and receivers reach it.",
    ),
    _f("private_ip", "Private IP", help="Inside the VPC or LAN."),
    _f(
        "api_user",
        "API user",
        required=True,
        help="The broadcaster's local admin user that ZEN Master logs in with.",
    ),
    _f("api_password", "API password", required=True, secret=True),
    _f(
        "remote_access_key_id",
        "SSH key",
        "integer",
        required=True,
        lookup="ssh_keys",
        help="For the broadcaster's tunnel to ZEN Master (Configuration → SSH Security & Keys).",
    ),
    _f("is_enabled", "Enabled", "boolean"),
    _f(
        "maintenance",
        "Maintenance",
        "boolean",
        help="Yes: no new streams are assigned to it.",
    ),
]


def spec(mode: str, zen_id: int | None = None) -> FormSpec:
    """The broadcaster form: mode "create", or "update" for broadcaster `zen_id`.

    On update nothing is required: a blank field is left as it is.
    """
    fields = [dict(f) for f in FIELDS]
    if mode == "create":
        return FormSpec("broadcaster", "", CREATE_PATH, fields, mode)
    return FormSpec("broadcaster", "", f"{CREATE_PATH}/{zen_id}", fields, mode)


def defaults(form: FormSpec) -> dict[str, Any]:
    out = {f["name"]: "" for f in form.fields}
    out.update(is_backup="0", api_user="admin")
    return out


def check(
    plan: Plan,
    *,
    broadcasters: list[dict[str, Any]],
    current: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Rules the form fields can't express. Returns errors by field name."""
    body, errors = plan.body, {}
    if "name" in body:
        others = [b for b in broadcasters if current is None or b.get("id") != current.get("id")]
        if str(body["name"]).lower() in {str(b.get("name") or "").lower() for b in others}:
            errors["name"] = "another broadcaster has this name"
    for key in ("streaming_ip", "private_ip"):
        if body.get(key):
            body[key] = str(body[key]).strip()
            try:
                ipaddress.ip_address(body[key])
            except ValueError:
                errors[key] = "not an IP address"
    return errors


def label_changes(plan: Plan, key_names: dict[int, str], cluster_name: str | None) -> None:
    """Show the SSH key by name and the role as Primary/Backup on the review page."""

    def role(v: Any) -> Any:
        return v if v is None else ("Backup" if v else "Primary")

    for c in plan.changes:
        if c.name == "remote_access_key_id":
            c.before = key_names.get(c.before, c.before)
            c.after = key_names.get(c.after, c.after)
        elif c.name == "is_backup":
            c.label = "Role"
            c.before, c.after = role(c.before), role(c.after)
        elif c.name == "broadcaster_cluster_id" and cluster_name:
            c.after = cluster_name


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
        value = str(n["value"])
        out.append(value if name in ("", value) else f"{name} {value}")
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
