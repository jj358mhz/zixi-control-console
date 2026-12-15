"""A cluster's settings: shown read-only for any cluster, and a create and edit
form for manual clusters.

`GET /clusters/{id}` carries the whole setup, secrets included (the API
password, activation key, global password, billing passwords, external auth
credentials). The setup view whitelists fields and shows a secret only as
"Set" or "Not set".

The form is built by hand rather than generated from the API spec (as source,
channel and target forms are): only manual clusters are created here, from a
short list of fields, and auth mode, DTLS and tags are picked from labelled
lists. Cloud clusters (AWS, Azure, GCP, Linode) are created in ZEN Master,
which launches their instances.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.zen.forms import Change, FormSpec, Plan
from app.zen.importer import dns_slug
from app.zen.workbook import AUTH_MODES, DEFAULT_HTTP_PORT, DTLS_MODES, cluster_type

CREATE_PATH = "/clusters/manual"
NOT_SET, SET = "Not set", "Set"

# Static choice lists for the form's selects: lookup key → (value, label).
AUTH_CHOICES = [(v, k) for k, v in AUTH_MODES.items()]
DTLS_CHOICES = [(v, k) for k, v in DTLS_MODES.items()]
STATIC_LOOKUPS = {"cl_auth": AUTH_CHOICES, "cl_dtls": DTLS_CHOICES}


def _f(name, label, type_="string", *, required=False, help=None, lookup=None, **extra):
    return {
        "name": name,
        "label": label,
        "type": type_,
        "required": required,
        "help": help,
        "lookup": lookup,
        **extra,
    }


# POST /clusters/manual and PUT /clusters/manual/{id}. Required by ZEN on
# create: name, dns_prefix, resource_tag_ids, auth_mode, dtls,
# http_streaming_port. dns_prefix is filled from the name when left blank,
# and can't be changed later.
FIELDS = [
    _f("name", "Name", required=True),
    _f(
        "dns_prefix",
        "DNS prefix",
        help="Unique across the account; can't be changed later. Blank: made from the name.",
    ),
    _f(
        "resource_tag_ids",
        "Access tags",
        "int_list",
        required=True,
        lookup="tags",
        help="Roles with these tags can see the cluster. Include the console key's role tag.",
    ),
    _f(
        "auth_mode",
        "Auth mode",
        required=True,
        lookup="cl_auth",
        help="How ZEN Master authorises sources, channels and targets on the broadcasters.",
    ),
    _f(
        "auth_param",
        "Global password",
        secret=True,
        help="Needed when Auth mode is Global password.",
    ),
    _f(
        "dtls",
        "DTLS",
        "integer",
        required=True,
        lookup="cl_dtls",
        help="Broadcasters 12.2 and newer.",
    ),
    _f(
        "http_streaming_port",
        "HTTP streaming port",
        "integer",
        required=True,
        min=1,
        max=65535,
        default=DEFAULT_HTTP_PORT,
        help="Must match the broadcasters' configuration.",
    ),
    _f("rtmp_input_port", "RTMP input port", "integer", min=1, max=65535),
    _f(
        "bx_input_bw_limit",
        "Broadcaster input limit (Mb/s)",
        "integer",
        min=0,
    ),
    _f(
        "bx_output_bw_limit",
        "Broadcaster output limit (Mb/s)",
        "integer",
        min=0,
    ),
    _f(
        "alt_cluster_id",
        "Alternate cluster",
        "integer",
        lookup="clusters",
        help="For disaster recovery.",
    ),
    _f("alerting_profile_id", "Event profile", "integer", lookup="event_profiles"),
    _f(
        "allow_unmanaged_inputs",
        "Allow unmanaged inputs",
        "boolean",
        help="Accept push inputs that aren't configured in ZEN Master.",
    ),
    _f(
        "allow_unmanaged_outputs",
        "Allow unmanaged outputs",
        "boolean",
        help="Allow pull outputs that aren't configured in ZEN Master.",
    ),
    _f(
        "load_balance",
        "Load balance pull targets",
        "boolean",
        help="Yes: spread them evenly. No: use as few broadcasters as possible.",
    ),
    _f(
        "configure_scte_reports",
        "Log SCTE-35 reports",
        "boolean",
        help="Broadcasters 13.1.40262 and newer.",
    ),
    _f("auto_agentz", "Install AgentZ automatically", "boolean"),
    _f(
        "termination_protection",
        "Termination protection",
        "boolean",
        help="Prevents deleting the cluster.",
    ),
]
_CREATE_ONLY = {"dns_prefix"}


def spec(mode: str, zen_id: int | None = None) -> FormSpec:
    """The manual-cluster form: mode "create", or "update" for cluster `zen_id`."""
    if mode == "create":
        fields = [dict(f) for f in FIELDS]
        path = CREATE_PATH
    else:
        fields = [dict(f) for f in FIELDS if f["name"] not in _CREATE_ONLY]
        path = f"{CREATE_PATH}/{zen_id}"
    return FormSpec("cluster", "manual", path, fields, mode)


def defaults(form: FormSpec) -> dict[str, Any]:
    out = {f["name"]: "" for f in form.fields}
    out.update(http_streaming_port=str(DEFAULT_HTTP_PORT), auth_mode="zen")
    return out


def check(
    form: FormSpec,
    plan: Plan,
    *,
    clusters: list[dict[str, Any]],
    current: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Rules the form fields can't express. Fills dns_prefix on create.

    Returns errors by field name.
    """
    body, errors = plan.body, {}
    if "auth_mode" in body and body["auth_mode"] not in AUTH_MODES.values():
        errors["auth_mode"] = "pick one of the listed modes"
    if "dtls" in body and body["dtls"] not in DTLS_MODES.values():
        errors["dtls"] = "pick one of the listed modes"
    mode = body.get("auth_mode", (current or {}).get("auth_mode"))
    has_password = bool(body.get("auth_param") or (current or {}).get("auth_param"))
    if mode == "password" and not has_password:
        errors["auth_param"] = "required when Auth mode is Global password"
    others = [c for c in clusters if current is None or c.get("id") != current.get("id")]
    if "name" in body:
        taken = {str(c.get("name") or "").lower() for c in others}
        if str(body["name"]).lower() in taken:
            errors["name"] = "another cluster has this name"
    if form.mode == "create":
        prefix = dns_slug(str(body.get("dns_prefix") or body.get("name") or ""))
        if not prefix:
            errors["dns_prefix"] = "letters, digits and hyphens only"
        elif prefix in {str(c.get("dns_prefix") or "").lower() for c in others}:
            errors["dns_prefix"] = f"“{prefix}” is already used by another cluster"
        else:
            body["dns_prefix"] = prefix
            plan.changes = [c for c in plan.changes if c.name != "dns_prefix"]
            plan.changes.insert(1, Change("dns_prefix", "DNS prefix", None, prefix))
    return errors


def label_changes(plan: Plan, tag_names: dict[int, str], cluster_names: dict[int, str]) -> None:
    """Show auth mode, DTLS, tags and the alternate cluster by name on the review page.

    Only the displayed values change; the body sent to ZEN keeps its ids.
    """
    auth = {v: k for k, v in AUTH_MODES.items()}
    dtls = {v: k for k, v in DTLS_MODES.items()}

    def tags(ids):
        return ", ".join(tag_names.get(i, f"#{i}") for i in ids or []) or "none"

    for c in plan.changes:
        if c.name == "auth_mode":
            c.before, c.after = auth.get(c.before, c.before), auth.get(c.after, c.after)
        elif c.name == "dtls":
            c.before, c.after = dtls.get(c.before, c.before), dtls.get(c.after, c.after)
        elif c.name == "resource_tag_ids":
            c.before = tags(c.before) if c.before is not None else None
            c.after = tags(c.after)
        elif c.name == "alt_cluster_id":
            c.before = cluster_names.get(c.before, c.before)
            c.after = cluster_names.get(c.after, c.after)


# ---- the setup view ---------------------------------------------------------------


@dataclass
class Item:
    label: str
    value: str
    mono: bool = False


@dataclass
class Section:
    title: str
    items: list[Item]


def _yes(v: Any) -> str | None:
    if v is None or v == "":
        return None
    return "Yes" if v in (True, 1, "1", "true") else "No"


def _secret(v: Any) -> str:
    return SET if v not in (None, "") else NOT_SET


def _when(v: Any) -> str | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return str(v)


def _pct(v: Any) -> str | None:
    return f"{v}%" if v not in (None, "") else None


def _names(rows: Any) -> str | None:
    if not isinstance(rows, list) or not rows:
        return None
    out = []
    for r in rows:
        if isinstance(r, dict):
            out.append(str(r.get("name") or r.get("ip") or r.get("id") or ""))
        else:
            out.append(str(r))
    return ", ".join(o for o in out if o) or None


def is_manual(row: dict[str, Any]) -> bool:
    return cluster_type(row) == "Manual"


def setup(
    row: dict[str, Any],
    *,
    tag_names: dict[int, str] | None = None,
    cluster_names: dict[int, str] | None = None,
) -> list[Section]:
    """A cluster's settings from `GET /clusters/{id}`, grouped, secrets as Set/Not set.

    Empty values are left out, and so is a section with nothing in it.
    """
    tag_names, cluster_names = tag_names or {}, cluster_names or {}
    auth = {v: k for k, v in AUTH_MODES.items()}
    dtls = {v: k for k, v in DTLS_MODES.items()}
    kind = cluster_type(row)

    tags = row.get("resourceTags") or row.get("resource_tags")
    if isinstance(tags, list):
        tag_text = ", ".join(
            str(t.get("name") or tag_names.get(t.get("id"), f"#{t.get('id')}"))
            for t in tags
            if isinstance(t, dict)
        )
    elif isinstance(row.get("resource_tag_ids"), list):
        tag_text = ", ".join(tag_names.get(i, f"#{i}") for i in row["resource_tag_ids"])
    else:
        tag_text = None
    alt = row.get("alt_cluster_id")
    profile = row.get("alertingProfile") if isinstance(row.get("alertingProfile"), dict) else {}

    general = [
        ("Type", kind),
        ("Region", row.get("region")),
        ("DNS prefix", row.get("dns_prefix"), True),
        ("Access tags", tag_text or "none"),
        ("Alternate cluster", cluster_names.get(alt, f"#{alt}") if alt else None),
        ("Event profile", profile.get("name")),
        ("Termination protection", _yes(row.get("termination_protection"))),
        ("Muted", _yes(row.get("active_mute") or row.get("muted"))),
        ("Created", _when(row.get("created_at"))),
        ("Updated", _when(row.get("updated_at"))),
    ]
    access = [
        ("Auth mode", auth.get(row.get("auth_mode"), row.get("auth_mode"))),
        (
            "Global password",
            _secret(row.get("auth_param")) if row.get("auth_mode") == "password" else None,
        ),
        ("DTLS", dtls.get(row.get("dtls"), row.get("dtls"))),
        ("Ignore DTLS certificate", _yes(row.get("allow_ignore_dtls_cert"))),
        ("Unmanaged inputs", _yes(row.get("allow_unmanaged_inputs"))),
        ("Unmanaged outputs", _yes(row.get("allow_unmanaged_outputs"))),
        ("External auth URL", row.get("external_auth_url"), True),
        ("External auth type", row.get("external_auth_type")),
        (
            "External auth credentials",
            _secret(row.get("external_auth_credentials")) if row.get("external_auth_url") else None,
        ),
    ]
    ports = [
        ("HTTP streaming", row.get("http_streaming_port")),
        ("RTMP input", row.get("rtmp_input_port")),
        ("Inputs", row.get("inputs_port")),
        ("Outputs", row.get("outputs_port")),
    ]
    load = [
        ("Broadcaster input limit", _mbps(row.get("bx_input_bw_limit"))),
        ("Broadcaster output limit", _mbps(row.get("bx_output_bw_limit"))),
        ("Load balance pull targets", _yes(row.get("load_balance"))),
        ("Real-time broadcaster priority", _yes(row.get("realtime_bx_priority"))),
        ("Transcode CPU", _pct(row.get("transcode_cpu_limit"))),
        ("Transcode memory", _pct(row.get("transcode_mem_limit"))),
        ("Transcode GPU", _pct(row.get("transcode_gpu_limit"))),
        ("Transcode GPU memory", _pct(row.get("transcode_gpu_mem_limit"))),
        ("Transcode GPU decoder", _pct(row.get("transcode_gpu_dec_limit"))),
        ("Transcode GPU encoder", _pct(row.get("transcode_gpu_enc_limit"))),
        ("Log SCTE-35 reports", _yes(row.get("configure_scte_reports"))),
        ("Install AgentZ automatically", _yes(row.get("auto_agentz"))),
    ]
    billing = []
    for side in ("inputs", "outputs"):
        code = row.get(f"{side}_billing_code")
        if code:
            billing.append((f"{side.title()} billing code", code, True))
            billing.append(
                (f"{side.title()} billing password", _secret(row.get(f"{side}_billing_password")))
            )
    cloud = []
    if kind != "Manual":
        account = next(
            (
                row.get(k)
                for k in (
                    "aws_account_id",
                    "azure_account_id",
                    "gcp_account_id",
                    "linode_account_id",
                )
                if row.get(k)
            ),
            None,
        )
        cloud = [
            (f"{kind} account", f"#{account}" if account else None),
            ("Broadcaster version", row.get("broadcaster_version")),
            ("Instance type", row.get("instance_type"), True),
            ("Root disk", f"{row['root_device_size']} GB" if row.get("root_device_size") else None),
            ("GPU type", row.get("gcp_gpu_type")),
            ("Image", row.get("ami_id") or row.get("linode_image_id"), True),
            ("VPC", row.get("vpc"), True),
            ("Subnet", row.get("subnet"), True),
            ("Security group", row.get("security_group"), True),
            ("Key pair", row.get("key_pair"), True),
            ("Zones", _names(row.get("zones"))),
            ("Elastic IPs required", _yes(row.get("require_eip"))),
            ("Elastic IPs", _names(row.get("eips")), True),
            ("Private IPs only", _yes(row.get("private_ips_only"))),
            ("Detailed monitoring", _yes(row.get("detailed_monitoring"))),
            ("DPDK", _yes(row.get("dpdk"))),
            ("API user", row.get("api_user"), True),
            ("API password", _secret(row.get("api_password"))),
            ("Activation key", _secret(row.get("activation_key"))),
        ]

    out = []
    for title, rows in (
        ("General", general),
        ("Access and security", access),
        ("Ports", ports),
        ("Load and limits", load),
        ("Billing", billing),
        (f"{kind} settings", cloud),
    ):
        items = [
            Item(r[0], str(r[1]), len(r) > 2 and r[2])
            for r in rows
            if r[1] is not None and r[1] != ""
        ]
        if items:
            out.append(Section(title, items))
    return out


def _mbps(v: Any) -> str | None:
    return f"{v} Mb/s" if v not in (None, "", 0) else None
