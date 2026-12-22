"""The commissioning workbook: an .xlsx describing ZEN objects (issue #32).

One row on the **Paths** sheet is one signal path: an SRT source, the
pass-through channel it feeds, and the SRT target that channel sends to.
**Defaults** holds the settings shared by a cluster's paths, so path rows
only carry what differs. **Clusters** and **Broadcasters** list where paths
run. A hidden **Lists** sheet feeds the dropdowns.

Rows start on row 3: row 1 holds the column names the importer reads, row 2
a note on each column. A blank cell always means "use the default" (or, for
an existing object, "leave it as it is"), never "clear it". Passphrases are
never exported.

This module builds the template, the example and an account's export. The
importer (plan and apply) comes in later releases and reads the same COLUMNS.
"""

from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

FORMAT_VERSION = 1
FIRST_ROW = 3  # 1: column names, 2: notes
MAX_ROWS = 5000  # how far down dropdowns reach

# ---- dropdown values -------------------------------------------------------------

# Each label is the SRT role on Zixi's side / ZEN's push or pull. PUSH: the side that has
# the stream opens the connection; PULL: the side that wants it does.
SOURCE_LISTENER = "Listener / PUSH"
SOURCE_CALLER = "Caller / PULL"
SOURCE_UDP = "UDP / PUSH"
SOURCE_RTP = "RTP / PUSH"
SOURCE_ZIXI_PULL = "Zixi pull / PULL"
SOURCE_ZIXI_PUSH = "Zixi push / PUSH"
TARGET_LISTENER = "Listener / PULL"
TARGET_CALLER = "Caller / PUSH"
# Labels older workbooks carry; read as today's.
LEGACY_MODE_LABELS = {
    "SourceModes": {
        "Listener (sender calls in)": SOURCE_LISTENER,
        "Caller (Zixi pulls)": SOURCE_CALLER,
        "UDP (sender sends in)": SOURCE_UDP,
        "RTP (sender sends in)": SOURCE_RTP,
        "Zixi pull (Zixi pulls)": SOURCE_ZIXI_PULL,
    },
    "TargetModes": {
        "Listener (receiver pulls)": TARGET_LISTENER,
        "Caller (Zixi pushes)": TARGET_CALLER,
    },
}

# Each list's values, and how they map onto the API.
# srt_mode for SRT; the protocol for an IP (udpRtp) or Zixi pull source.
SOURCE_MODES = {
    SOURCE_LISTENER: "push",
    SOURCE_CALLER: "pull",
    SOURCE_UDP: "udp",
    SOURCE_RTP: "rtp",
    SOURCE_ZIXI_PULL: "zixi_pull",
    SOURCE_ZIXI_PUSH: "zixi_push",
}
IP_MODES = ("udp", "rtp")
ZIXI_PULL = "zixi_pull"
# A source another ZEN broadcaster pushes in (POST /sources/broadcasterPush): ZEN sets up
# the push on the sending broadcaster, which opens the connection. Encrypted with DTLS.
ZIXI_PUSH = "zixi_push"
ZIXI_PUSH_ENCRYPTION = "auto"
ZIXI_DEFAULT_PORT = 2088  # a Zixi broadcaster's port when the row leaves it blank
# Modes whose source listens on a port of its named broadcaster.
LISTENING_MODES = ("push", *IP_MODES)
TARGET_MODES = {TARGET_LISTENER: True, TARGET_CALLER: False}  # pull_mode
ENCRYPTIONS = ["none", "aes128", "aes192", "aes256"]
YES_NO = ["Yes", "No"]
# How ZEN Master runs a cluster's broadcasters: launched in a cloud account,
# or installed and run by you (on-prem or your own cloud machines).
CLUSTER_TYPES = ["AWS", "GCP", "Azure", "Linode", "Manual"]
_CLOUD_ACCOUNT_KEYS = (
    ("aws_account_id", "AWS"),
    ("gcp_account_id", "GCP"),
    ("azure_account_id", "Azure"),
    ("linode_account_id", "Linode"),
)
# A source's broadcaster: a broadcaster's name, or one of these.
SOURCE_BROADCASTER_CHOICES = {
    "Prefer primary": -1,
    "Primary only": -2,
    "Backup only": -3,
    "Prefer backup": -4,
}
CHANNEL_BROADCASTER_CHOICES = {"Any": 0, "Primary only": -2, "Backup only": -3}

# Manual clusters: how broadcasters authorise connections, and DTLS (POST /clusters/manual).
AUTH_MODES = {
    "ZEN Master": "zen",
    "Global password": "password",
    "Free for all": "ffa",
    "Manual": "custom",
}
DTLS_MODES = {"Clear only": 0, "Dual mode": 1, "DTLS only": 2}
BROADCASTER_ROLES = {"Primary": False, "Backup": True}  # is_backup
DEFAULT_HTTP_PORT = 7777

LISTS: dict[str, list[str]] = {
    "SourceModes": list(SOURCE_MODES),
    "TargetModes": list(TARGET_MODES),
    "Encryptions": ENCRYPTIONS,
    "YesNo": YES_NO,
    "ClusterTypes": CLUSTER_TYPES,
    "SourceBroadcasters": list(SOURCE_BROADCASTER_CHOICES),
    "ChannelBroadcasters": list(CHANNEL_BROADCASTER_CHOICES),
    "AuthModes": list(AUTH_MODES),
    "DtlsModes": list(DTLS_MODES),
    "BroadcasterRoles": list(BROADCASTER_ROLES),
}


# ---- columns ---------------------------------------------------------------------


@dataclass(frozen=True)
class Column:
    key: str
    header: str
    note: str
    required: bool = False
    choices: str | None = None  # a LISTS name
    strict: bool = True  # False: the dropdown suggests, other values allowed
    kind: str = "text"  # text, int, number, secret, zen_id
    width: int = 18


SHEETS: dict[str, list[Column]] = {
    "Defaults": [
        Column("cluster", "Cluster", "Cluster name, as on the Clusters sheet.", True, width=20),
        Column(
            "tags",
            "Access tags",
            "Tag names, comma-separated. ZEN requires at least one.",
            True,
            width=22,
        ),
        Column(
            "source_mode",
            "Source SRT mode",
            "PUSH: the sender calls Zixi (Listener), sends to it (UDP, RTP), or is another ZEN broadcaster (Zixi push). PULL: Zixi calls out.",
            True,
            "SourceModes",
            width=26,
        ),
        Column(
            "source_broadcaster",
            "Source broadcaster",
            "A broadcaster's name, or Prefer primary / Primary only / Backup only / Prefer "
            "backup. A Listener source needs a broadcaster's name.",
            choices="SourceBroadcasters",
            strict=False,
            width=20,
        ),
        Column(
            "source_latency",
            "Source latency (ms)",
            "SRT latency, ms. Needed if the cluster has SRT sources.",
            kind="int",
        ),
        Column(
            "source_max_bitrate",
            "Source max bitrate (Mb/s)",
            "Highest bitrate expected, Mb/s.",
            True,
            kind="number",
        ),
        Column(
            "channel_broadcaster",
            "Channel broadcaster",
            "Which broadcasters the channel may use. Blank: Any.",
            choices="ChannelBroadcasters",
        ),
        Column(
            "target_mode",
            "Target SRT mode",
            "PULL: the receiver calls Zixi. PUSH: Zixi calls the receiver.",
            True,
            "TargetModes",
            width=26,
        ),
        Column("target_latency", "Target latency (ms)", "SRT latency, ms.", True, kind="int"),
        Column("target_encryption", "Target encryption", "Blank: none.", choices="Encryptions"),
        Column(
            "alerting_profile", "Alerting profile", "Profile name. Blank: ZEN's default.", width=20
        ),
        Column(
            "target_pid_mapping",
            "Target PID mapping profile",
            "PID mapping profile name for the cluster's targets. Blank: none.",
            width=24,
        ),
        Column(
            "reassignment_protection",
            "Reassignment protection",
            "Yes: the target can't be moved to another channel.",
            choices="YesNo",
        ),
        Column(
            "termination_protection",
            "Termination protection",
            "Yes: the target can't be deleted.",
            choices="YesNo",
        ),
        Column("enabled", "Enabled", "Blank: Yes.", choices="YesNo", width=10),
    ],
    "Paths": [
        Column("path", "Path ID", "Your name for the path; unique on this sheet.", True, width=24),
        Column(
            "cluster",
            "Cluster",
            "Cluster name. Its Defaults row fills blank cells.",
            True,
            width=20,
        ),
        Column("source", "Source name", "Unique among sources.", True, width=24),
        Column(
            "source_mode",
            "Source SRT mode",
            "PUSH: the sender calls Zixi (Listener), sends to it (UDP, RTP), or is another ZEN broadcaster (Zixi push). PULL: Zixi calls out. Blank: the cluster's default.",
            choices="SourceModes",
            width=26,
        ),
        Column(
            "source_port",
            "Source port",
            "Listener, UDP, RTP: the port the source listens on. Caller: the remote port it "
            "pulls from. Zixi pull: the remote broadcaster's port; blank: 2088.",
            True,
            kind="int",
            width=12,
        ),
        Column(
            "source_host",
            "Source remote host",
            "Caller and Zixi pull: the host or IP to pull from.",
            width=22,
        ),
        Column(
            "source_passphrase",
            "Source passphrase",
            "Blank: none for a new source, unchanged for an existing one.",
            kind="secret",
        ),
        Column(
            "source_broadcaster",
            "Source broadcaster",
            "Blank: the cluster's default.",
            choices="SourceBroadcasters",
            strict=False,
            width=20,
        ),
        Column(
            "source_latency", "Source latency (ms)", "Blank: the cluster's default.", kind="int"
        ),
        Column(
            "source_max_bitrate",
            "Source max bitrate (Mb/s)",
            "Blank: the cluster's default.",
            kind="number",
        ),
        Column(
            "channel",
            "Channel name",
            "Pass-through channel. Unique among channels. Blank: the row is a source only "
            "(Target name blank too).",
            width=24,
        ),
        Column(
            "target",
            "Target name",
            "Unique among targets. Blank: the source and channel wait for a target, e.g. a "
            "feed that targets are moved onto.",
            width=24,
        ),
        Column(
            "target_mode",
            "Target SRT mode",
            "PULL: the receiver calls Zixi. PUSH: Zixi calls the receiver. Blank: the cluster's default.",
            choices="TargetModes",
            width=26,
        ),
        Column("target_host", "Target host", "Caller only: the receiver's host or IP.", width=30),
        Column(
            "target_port",
            "Target port",
            "Listener: the port Zixi listens on. Caller: the receiver's port. "
            "Needed when the row has a target.",
            kind="int",
            width=12,
        ),
        Column(
            "target_passphrase",
            "Target passphrase",
            "Blank: none for a new target, unchanged for an existing one.",
            kind="secret",
        ),
        Column("target_stream_id", "Target stream ID", "Caller only: SRT stream ID, if any."),
        Column(
            "target_latency", "Target latency (ms)", "Blank: the cluster's default.", kind="int"
        ),
        Column(
            "target_encryption",
            "Target encryption",
            "Blank: the cluster's default.",
            choices="Encryptions",
        ),
        Column(
            "tags",
            "Access tags",
            "Tag names, comma-separated. Replaces the cluster's tags for this path's "
            "source, channel and target. Blank: the cluster's tags.",
            width=22,
        ),
        Column(
            "target_pid_mapping",
            "Target PID mapping profile",
            "PID mapping profile name. Blank: the cluster's default.",
            width=24,
        ),
        Column(
            "target_scte35_pid",
            "Target SCTE-35 PID",
            "PID that carries SCTE-35 cues, 16–8190. Blank: not set.",
            kind="int",
            width=12,
        ),
        Column(
            "source_multicast",
            "Source multicast group",
            "UDP/RTP only: the group the sender sends to, 224.0.0.0–239.255.255.255. "
            "Blank: unicast to the broadcaster.",
            width=18,
        ),
        Column(
            "source_nic",
            "Source input NIC",
            "IP of the broadcaster's NIC to receive on. Blank: any.",
            width=16,
        ),
        Column(
            "source_fec", "Source FEC", "RTP only: Yes if the sender adds FEC.", choices="YesNo"
        ),
        Column(
            "source_pid_mapping",
            "Source PID mapping profile",
            "PID mapping profile name, e.g. to pick one program from an MPTS. Blank: none.",
            width=24,
        ),
        Column(
            "source_demux",
            "Demux from",
            "The MPTS source (on another row, or in ZEN) this source takes one program from. "
            "Leave Source SRT mode, port, host, multicast and NIC blank. Blank: not a demux source.",
            width=24,
        ),
        Column(
            "source_program",
            "Demux program",
            "Demux sources: the MPTS program number to take, 1–65535.",
            kind="int",
            width=12,
        ),
        Column(
            "source_stream",
            "Source stream ID",
            "Zixi pull only: the stream's ID on the broadcaster it pulls from.",
            width=24,
        ),
        Column(
            "source_push_from",
            "Push from",
            "Zixi push only: the source, on another cluster, whose broadcaster pushes it here. "
            "It must be in ZEN first: plan again after the apply that creates it.",
            width=26,
        ),
        Column("notes", "Notes", "Free text; the console ignores it.", width=30),
        Column(
            "source_id", "ZEN source ID", "Filled by export. Don't edit.", kind="zen_id", width=12
        ),
        Column(
            "channel_id", "ZEN channel ID", "Filled by export. Don't edit.", kind="zen_id", width=12
        ),
        Column(
            "target_id", "ZEN target ID", "Filled by export. Don't edit.", kind="zen_id", width=12
        ),
    ],
    "Clusters": [
        Column("name", "Cluster", "Cluster name in ZEN.", True, width=22),
        Column(
            "type",
            "Type",
            "AWS, GCP, Azure, Linode: ZEN launches the broadcasters in that cloud account. "
            "Manual: you install and run them (on-prem or your own cloud machines).",
            True,
            "ClusterTypes",
            width=10,
        ),
        Column(
            "region",
            "AWS region",
            "AWS: the region, e.g. us-east-1. Required for a new AWS cluster.",
            width=14,
        ),
        Column(
            "tags",
            "Access tags",
            "New clusters (Manual or AWS): tag names, comma-separated (at least one).",
            width=20,
        ),
        Column(
            "dns_prefix",
            "DNS prefix",
            "New clusters: unique name ZEN uses for the cluster's address. Blank: from the "
            "cluster name, e.g. mxc-ingest-001.",
            width=18,
        ),
        Column(
            "auth_mode",
            "Auth mode",
            "New clusters: how broadcasters authorise connections. Blank: ZEN Master.",
            choices="AuthModes",
            width=16,
        ),
        Column(
            "auth_password",
            "Global password",
            "Auth mode Global password only. Never exported.",
            kind="secret",
        ),
        Column(
            "dtls",
            "DTLS",
            "New clusters: required. Clear only, Dual mode or DTLS only (broadcasters 12.2+).",
            choices="DtlsModes",
            width=12,
        ),
        Column(
            "http_port",
            "HTTP streaming port",
            f"New clusters: must match the broadcasters. Blank: {DEFAULT_HTTP_PORT}.",
            kind="int",
            width=12,
        ),
        Column(
            "log_scte",
            "Log SCTE-35",
            "Yes: ZEN logs the SCTE-35 messages the broadcasters report (broadcasters "
            "13.1.40262+). Blank: No for a new cluster, unchanged for an existing one.",
            choices="YesNo",
            width=10,
        ),
        Column(
            "alerting_profile",
            "Alerting profile",
            "Events profile name: the cluster's own, which its broadcasters' events use. "
            "Blank: ZEN's default for a new cluster, unchanged for an existing one.",
            width=20,
        ),
        # AWS clusters the console creates (POST /clusters/aws). Creating one
        # launches nothing: ZEN starts EC2 instances when broadcasters are
        # added to it, which is done in ZEN Master.
        Column(
            "aws_account",
            "AWS account",
            "New AWS clusters: the AWS account's name in ZEN Master (Settings → AWS Accounts).",
            width=18,
        ),
        Column("vpc", "AWS VPC", "New AWS clusters: the VPC id, e.g. vpc-0abc….", width=16),
        Column(
            "subnet",
            "AWS subnets",
            "New AWS clusters: one or more subnet ids, comma-separated.",
            width=18,
        ),
        Column(
            "security_group",
            "AWS security groups",
            "New AWS clusters: one or more security group ids, comma-separated.",
            width=18,
        ),
        Column("key_pair", "AWS key pair", "New AWS clusters: the EC2 key pair name.", width=14),
        Column(
            "instance_type",
            "AWS instance type",
            "New AWS clusters: e.g. c5.xlarge.",
            width=14,
        ),
        Column(
            "root_disk",
            "AWS root disk (GB)",
            "New AWS clusters: root disk size in GB.",
            kind="int",
            width=12,
        ),
        Column(
            "ami_id", "AWS AMI", "New AWS clusters, optional: an AMI id. Blank: ZEN's.", width=16
        ),
        Column(
            "eips",
            "AWS elastic IPs",
            "New AWS clusters, optional: elastic IP allocation ids, comma-separated.",
            width=18,
        ),
        Column(
            "require_eip",
            "Require elastic IP",
            "New AWS clusters, optional: Yes launches a machine only when an elastic IP is free.",
            choices="YesNo",
            width=10,
        ),
        Column(
            "bx_version",
            "Broadcaster version",
            "New AWS clusters: Zixi Broadcaster version to install, e.g. 18.13 (ZEN picks the "
            "latest match).",
            width=14,
        ),
        Column(
            "bx_api_user",
            "Broadcaster API user",
            "New AWS clusters: the local admin user ZEN creates and logs in with.",
            width=14,
        ),
        Column(
            "bx_api_password",
            "Broadcaster API password",
            "New AWS clusters: that user's password. Never exported.",
            kind="secret",
        ),
        Column(
            "activation_key",
            "Activation key",
            "New AWS clusters: the Zixi Broadcaster licence activation key. Never exported.",
            kind="secret",
        ),
        Column("notes", "Notes", "Free text.", width=30),
        Column("id", "ZEN cluster ID", "Filled by export. Don't edit.", kind="zen_id", width=12),
    ],
    "Broadcasters": [
        Column("cluster", "Cluster", "The cluster it belongs to.", True, width=22),
        Column("name", "Broadcaster", "Broadcaster name in ZEN.", True, width=22),
        Column("public_ip", "Public IP / host", "Where senders and receivers reach it.", width=20),
        Column("private_ip", "Private IP", "Inside the VPC or LAN.", width=16),
        Column(
            "role",
            "Role",
            "Primary takes streams; Backup takes them only when primaries can't. Blank: Primary.",
            choices="BroadcasterRoles",
            width=10,
        ),
        Column(
            "api_user",
            "API user",
            "Manual clusters: the broadcaster's local admin user ZEN logs in with.",
            width=14,
        ),
        Column(
            "api_password",
            "API password",
            "That user's password. Blank: unchanged for an existing broadcaster. Never exported.",
            kind="secret",
        ),
        Column(
            "remote_access",
            "Remote access key",
            "Name of the SSH key for the broadcaster's tunnel to ZEN "
            "(ZEN Master: Configuration → SSH Security & Keys).",
            width=18,
        ),
        Column("notes", "Notes", "Free text.", width=30),
        Column(
            "id", "ZEN broadcaster ID", "Filled by export. Don't edit.", kind="zen_id", width=12
        ),
    ],
    "Tags": [
        Column(
            "name",
            "Access tag",
            "Tag name in ZEN. A new one is created before anything that uses it.",
            True,
            width=22,
        ),
        Column(
            "vip",
            "Priority",
            "Yes: a priority tag, so its objects are quick to find in lists. Blank: No.",
            choices="YesNo",
            width=10,
        ),
        Column("notes", "Notes", "Free text.", width=30),
        Column("id", "ZEN tag ID", "Filled by export. Don't edit.", kind="zen_id", width=12),
    ],
}


def _paths_col(key: str, **changes: Any) -> Column:
    col = next(c for c in SHEETS["Paths"] if c.key == key)
    return replace(col, **changes) if changes else col


# Targets: one row per output (a slicer's or multiviewer's input), each starting on a
# channel. The router moves targets between channels afterwards, so an existing
# target's channel is left alone.
SHEETS["Targets"] = [
    Column("target", "Target name", "Unique among targets, here and on Paths.", True, width=24),
    Column(
        "cluster", "Cluster", "Cluster name. Its Defaults row fills blank cells.", True, width=20
    ),
    Column(
        "channel",
        "Starting channel",
        "The pass-through channel a new target starts on: one on the Paths sheet or already "
        "in ZEN, on this cluster. An existing target stays on whatever channel it's on.",
        True,
        width=26,
    ),
    _paths_col("target_mode"),
    _paths_col("target_host"),
    _paths_col(
        "target_port",
        required=True,
        note="Listener: the port Zixi listens on, unique in the cluster. Caller: the "
        "receiver's port.",
    ),
    _paths_col("target_passphrase"),
    _paths_col("target_stream_id"),
    _paths_col("target_latency"),
    _paths_col("target_encryption"),
    _paths_col("tags", note="Tag names, comma-separated. Blank: the cluster's tags (Defaults)."),
    _paths_col("target_pid_mapping"),
    _paths_col("target_scte35_pid"),
    Column("notes", "Notes", "Free text; the console ignores it.", width=30),
    _paths_col("target_id"),
]
SHEETS = {
    name: SHEETS[name]
    for name in ("Defaults", "Paths", "Targets", "Clusters", "Broadcasters", "Tags")
}

# Path columns that, left blank, take the cluster's value from Defaults.
DEFAULTED = [
    "source_mode",
    "source_broadcaster",
    "source_latency",
    "source_max_bitrate",
    "target_mode",
    "target_latency",
    "target_encryption",
    "tags",
    "target_pid_mapping",
]

# ---- styling ---------------------------------------------------------------------

_HEAD = Font(bold=True, color="FFFFFF")
_FILL_HEAD = PatternFill("solid", fgColor="3B2A5C")
_FILL_REQUIRED = PatternFill("solid", fgColor="8B1ECF")
_FILL_ZEN = PatternFill("solid", fgColor="5A5A66")
_NOTE = Font(italic=True, color="555555", size=9)
_FILL_NOTE = PatternFill("solid", fgColor="F1ECF7")
_FILL_READONLY = PatternFill("solid", fgColor="EEEEEE")
_WRAP = Alignment(wrap_text=True, vertical="top")

GUIDE = [
    ("Zixi Control Console workbook", "title"),
    (f"Format version {FORMAT_VERSION}. Import and export: ZEN Accounts → Workbook.", "dim"),
    ("", None),
    ("What each sheet is", "h"),
    ("Paths — one row per signal path: source → pass-through channel → SRT target.", None),
    (
        "A Paths row may stop early. Target name blank: the source and its channel, waiting "
        "for targets to be moved onto it (one channel per feed). Channel name blank too: the "
        "source only.",
        None,
    ),
    (
        "Targets — one row per output (a slicer's or multiviewer's input): its port, "
        "passphrase and the channel it starts on, from Paths or already in ZEN. Many targets "
        "can start on one channel, and the source is never repeated. Once a target exists, "
        "the router moves it between channels and the workbook leaves its channel alone.",
        None,
    ),
    (
        "Defaults — one row per cluster: settings its paths and targets share. A blank cell "
        "in Paths or Targets takes the cluster's value from here.",
        None,
    ),
    (
        "Clusters, Broadcasters — where paths run. New manual and AWS clusters, and new "
        "broadcasters in manual clusters, are created; paths on them plan once they exist.",
        None,
    ),
    (
        "Tags — the access tags used on the other sheets. New ones are created first. A ZEN "
        "role has one tag, so an object carrying only new tags is seen by no role until one "
        "uses them.",
        None,
    ),
    ("", None),
    ("Rules", "h"),
    (
        "Row 1 holds the column names the console reads; don't rename them. Row 2 is a note. "
        "Data starts on row 3.",
        None,
    ),
    ("Purple headers are required. Grey headers are ZEN ids filled by export; leave them.", None),
    ("A blank cell never clears anything: it means the default, or 'leave as it is'.", None),
    ("Names are how rows match ZEN objects, so a renamed row looks like a new object.", None),
    ("Passphrases are never exported. Treat a filled-in workbook as a secret.", None),
    ("Other columns and sheets are allowed: the console ignores them.", None),
    ("", None),
    ("Source and target modes", "h"),
    (
        "PUSH: the side that has the stream opens the connection. PULL: the side that wants "
        "it does. SRT itself only has Caller and Listener; set the far device to the other "
        "role from Zixi's (a Listener row means the device is the Caller).",
        None,
    ),
    (
        f"Source: '{SOURCE_LISTENER}' = ZEN listens on Source port. "
        f"'{SOURCE_CALLER}' = ZEN calls Source remote host : Source port.",
        None,
    ),
    (
        f"'{SOURCE_UDP}' / '{SOURCE_RTP}' = an IP source (e.g. an IRD) sends to the broadcaster on "
        "Source port, unicast or to Source multicast group. No latency or passphrase.",
        None,
    ),
    (
        "Demux: an MPTS (e.g. an IRD's) carries several programs. Put the MPTS on its own "
        "source-only row, then give each program a row of its own with Demux from (the MPTS "
        "source's name) and Demux program (its program number), and leave that row's Source "
        "SRT mode, port, host, multicast and NIC blank. Each program becomes a source that can "
        "have its own channel. Source latency is its pull latency.",
        None,
    ),
    (
        f"'{SOURCE_ZIXI_PUSH}' = another ZEN broadcaster pushes the source named in Push from "
        "(on a different cluster) to this cluster, encrypted with DTLS. The sending broadcaster "
        "opens the connection. No port, host or passphrase. Push from must already be in ZEN, "
        "so plan again after the apply that creates it.",
        None,
    ),
    (
        f"Target: '{TARGET_LISTENER}' = ZEN listens on Target port and the receiver pulls. "
        f"'{TARGET_CALLER}' = ZEN calls Target host : Target port.",
        None,
    ),
    ("", None),
    ("Linking to a planning sheet you already have", "h"),
    (
        "Copy these sheets into your own workbook and fill Paths with formulas that point at "
        "your sheet, e.g. Source name in C3:  =YourSheet!Q2  then fill down. Your sheet stays "
        "the master; save and upload the whole workbook. The console reads the saved values.",
        None,
    ),
    ("Keep any number that isn't a quantity (PID lists, IDs with leading zeros) as text.", None),
]


# ---- building ------------------------------------------------------------------------


def _add_lists(wb: Workbook) -> None:
    ws = wb.create_sheet("Lists")
    ws.sheet_state = "hidden"
    ws["A1"], ws["B1"] = "format", FORMAT_VERSION
    for i, (name, values) in enumerate(LISTS.items(), start=3):
        col = get_column_letter(i)
        ws[f"{col}1"] = name
        for r, v in enumerate(values, start=2):
            ws[f"{col}{r}"] = v
        ref = f"Lists!${col}$2:${col}${len(values) + 1}"
        wb.defined_names[name] = DefinedName(name, attr_text=ref)


def _add_guide(wb: Workbook) -> None:
    ws = wb.active
    ws.title = "Guide"
    ws.column_dimensions["A"].width = 120
    for r, (text, style) in enumerate(GUIDE, start=1):
        cell = ws.cell(row=r, column=1, value=text)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        if style == "title":
            cell.font = Font(bold=True, size=16)
        elif style == "h":
            cell.font = Font(bold=True, size=12, color="8B1ECF")
        elif style == "dim":
            cell.font = Font(italic=True, color="666666")


def _add_sheet(wb: Workbook, name: str) -> Worksheet:
    ws = wb.create_sheet(name)
    cols = SHEETS[name]
    for i, c in enumerate(cols, start=1):
        letter = get_column_letter(i)
        head = ws.cell(row=1, column=i, value=c.header)
        head.font = _HEAD
        head.fill = (
            _FILL_ZEN if c.kind == "zen_id" else (_FILL_REQUIRED if c.required else _FILL_HEAD)
        )
        head.alignment = _WRAP
        note = ws.cell(row=2, column=i, value=c.note)
        note.font, note.fill, note.alignment = _NOTE, _FILL_NOTE, _WRAP
        if c.required:
            head.comment = Comment("Required", "Zixi Control Console")
        ws.column_dimensions[letter].width = c.width
        rng = f"{letter}{FIRST_ROW}:{letter}{MAX_ROWS}"
        if c.choices:
            dv = DataValidation(
                type="list",
                formula1=c.choices,
                allow_blank=True,
                showErrorMessage=c.strict,
                errorTitle=c.header,
                error="Pick a value from the list.",
            )
            dv.add(rng)
            ws.add_data_validation(dv)
        elif c.kind in ("int", "zen_id"):
            dv = DataValidation(
                type="whole",
                operator="greaterThanOrEqual",
                formula1="0",
                allow_blank=True,
                showErrorMessage=True,
                errorTitle=c.header,
                error="A whole number.",
            )
            dv.add(rng)
            ws.add_data_validation(dv)
        elif c.kind == "number":
            dv = DataValidation(
                type="decimal",
                operator="greaterThanOrEqual",
                formula1="0",
                allow_blank=True,
                showErrorMessage=True,
                errorTitle=c.header,
                error="A number.",
            )
            dv.add(rng)
            ws.add_data_validation(dv)
        if c.kind in ("text", "secret"):
            for r in range(FIRST_ROW, FIRST_ROW + 200):
                ws.cell(row=r, column=i).number_format = "@"
    ws.row_dimensions[2].height = 42
    ws.freeze_panes = f"{'B' if name in ('Paths', 'Targets') else 'A'}{FIRST_ROW}"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}1"
    return ws


def _fill(ws: Worksheet, name: str, rows: list[dict[str, Any]]) -> None:
    cols = SHEETS[name]
    for r, row in enumerate(rows, start=FIRST_ROW):
        for i, c in enumerate(cols, start=1):
            value = row.get(c.key)
            if value is None or value == "":
                continue
            cell = ws.cell(row=r, column=i, value=value)
            if c.kind == "zen_id":
                cell.fill = _FILL_READONLY


def build(
    sheets: dict[str, list[dict[str, Any]]] | None = None,
    *,
    title: str = "",
    skipped: list[str] | None = None,
) -> bytes:
    """The workbook as .xlsx bytes, with rows for any sheet named in `sheets`."""
    wb = Workbook()
    _add_guide(wb)
    if title:
        wb["Guide"]["A2"] = f"{title}. {wb['Guide']['A2'].value}"
    for name in SHEETS:
        ws = _add_sheet(wb, name)
        _fill(ws, name, (sheets or {}).get(name, []))
    if skipped:
        ws = wb.create_sheet("Not exported")
        ws.column_dimensions["A"].width = 100
        head = ws.cell(row=1, column=1, value="Objects this format can't hold yet")
        head.font, head.fill = _HEAD, _FILL_HEAD
        for r, line in enumerate(skipped, start=2):
            ws.cell(row=r, column=1, value=line)
    _add_lists(wb)
    wb.active = 1 if sheets else 0
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def template() -> bytes:
    return build()


EXAMPLE: dict[str, list[dict[str, Any]]] = {
    "Tags": [
        {"name": "customer", "vip": "Yes"},
        {"name": "east"},
        {"name": "plant"},
        {"name": "venue", "notes": "New: created before the paths that use it"},
    ],
    "Clusters": [
        {"name": "EAST-INGEST", "type": "AWS", "region": "us-east-1"},
        {"name": "PLANT-INGEST", "type": "Manual", "notes": "Backup plant"},
    ],
    "Broadcasters": [
        {
            "cluster": "PLANT-INGEST",
            "name": "PLANT-BX-01",
            "public_ip": "203.0.113.10",
            "private_ip": "10.20.0.10",
        },
    ],
    "Defaults": [
        {
            "cluster": "EAST-INGEST",
            "tags": "customer, east",
            "source_mode": SOURCE_LISTENER,
            "source_broadcaster": "Prefer primary",
            "source_latency": 1000,
            "source_max_bitrate": 25,
            "channel_broadcaster": "Any",
            "target_mode": TARGET_LISTENER,
            "target_latency": 1000,
            "target_encryption": "aes256",
            "reassignment_protection": "Yes",
        },
        {
            "cluster": "PLANT-INGEST",
            "tags": "customer, plant",
            "source_mode": SOURCE_LISTENER,
            "source_broadcaster": "PLANT-BX-01",
            "source_latency": 500,
            "source_max_bitrate": 25,
            "target_mode": TARGET_CALLER,
            "target_latency": 500,
            "target_encryption": "aes256",
        },
    ],
    "Paths": [
        *[
            {
                "path": f"east_{n:03}",
                "cluster": "EAST-INGEST",
                "source": f"EAST-SRC-{n:03}",
                "source_port": 40000 + 5 * n,
                "channel": f"EAST-SRC-{n:03}",
                "target": f"EAST-OUT-{n:03}",
                "target_port": 40000 + 5 * n,
            }
            for n in (1, 2, 3)
        ],
        {
            "path": "east_004",
            "cluster": "EAST-INGEST",
            "tags": "customer, east, venue",
            "source": "EAST-SRC-004",
            "source_mode": SOURCE_CALLER,
            "source_host": "198.51.100.7",
            "source_port": 9001,
            "channel": "EAST-SRC-004",
            "target": "EAST-OUT-004",
            "target_port": 40020,
            "target_scte35_pid": 500,
            "notes": "Pulled from the venue's encoder",
        },
        {
            "path": "plant_001",
            "cluster": "PLANT-INGEST",
            "source": "PLANT-SRC-001",
            "source_port": 41005,
            "channel": "PLANT-SRC-001",
            "target": "PLANT-OUT-001",
            "target_host": "receiver.example.net",
            "target_port": 41005,
        },
    ],
    # Slicer inputs that all start on EAST-SRC-001's channel, without repeating its source.
    "Targets": [
        {
            "target": f"EAST-SLICER-{n:02}",
            "cluster": "EAST-INGEST",
            "channel": "EAST-SRC-001",
            "target_port": 45000 + 5 * n,
        }
        for n in (1, 2, 3)
    ],
}


def example() -> bytes:
    return build(EXAMPLE, title="Example with made-up names")


# ---- export ----------------------------------------------------------------------------


def _rows(reply: Any) -> list[dict[str, Any]]:
    if isinstance(reply, dict):
        reply = next((v for v in reply.values() if isinstance(v, list)), [])
    return [r for r in reply or [] if isinstance(r, dict)] if isinstance(reply, list) else []


def _names(rows: list[dict[str, Any]]) -> dict[int, str]:
    return {r["id"]: str(r.get("name") or f"#{r['id']}") for r in rows if r.get("id") is not None}


def _yes_no(value: Any) -> str | None:
    if value is None:
        return None
    return "Yes" if value in (True, 1, "1", "true", "True") else "No"


def _primary_source_id(channel: dict[str, Any]) -> int | None:
    sources = [s for s in channel.get("sources") or [] if isinstance(s, dict)]
    primary = next((s for s in sources if s.get("primary")), sources[0] if sources else None)
    if primary and primary.get("source_id") is not None:
        return primary["source_id"]
    return channel.get("source_id")


def _tag_names(row: dict[str, Any]) -> str:
    tags = row.get("resourceTags") or row.get("resource_tags") or []
    return ", ".join(sorted(str(t.get("name")) for t in tags if isinstance(t, dict)))


@dataclass
class Export:
    sheets: dict[str, list[dict[str, Any]]]
    skipped: list[str]  # objects that aren't SRT paths, as "kind name: why"

    @property
    def paths(self) -> int:
        return len(self.sheets["Paths"])

    @property
    def targets(self) -> int:
        return len(self.sheets.get("Targets", []))


def _most_common(values: list[Any]) -> Any:
    values = [v for v in values if v not in (None, "")]
    return Counter(values).most_common(1)[0][0] if values else None


def cluster_profile_id(c: dict[str, Any]) -> int | None:
    """A cluster's events profile id. Live replies nest it (alertingProfile: {id, name});
    the API spec names a flat alerting_profile_id, which create and update bodies use."""
    nested = c.get("alertingProfile")
    if isinstance(nested, dict) and nested.get("id") is not None:
        return nested["id"]
    return c.get("alerting_profile_id")


def cluster_type(c: dict[str, Any]) -> str:
    """A ZEN cluster row's Type: the cloud ZEN launches it in, or Manual."""
    return next((label for key, label in _CLOUD_ACCOUNT_KEYS if c.get(key)), "Manual")


def source_family(src: dict[str, Any]) -> str | None:
    """srt, udp, rtp, demux, zixi_pull or zixi_push for a source the workbook can hold;
    None otherwise."""
    t, proto = str(src.get("type") or ""), str(src.get("protocol") or "")
    if "demux" in (t, proto):
        return "demux"
    if ZIXI_PULL in (t, proto):
        return ZIXI_PULL
    # Pushed by a ZEN broadcaster (not a feeder or ZEC, which the workbook doesn't hold).
    if src.get("broadcaster_id") and {t, proto} & {ZIXI_PUSH, "zixi-push"}:
        return ZIXI_PUSH
    if "srt" in (t, proto):
        return "srt"
    for v in (proto, t):
        if v in IP_MODES:
            return v
    if t == "udp_rtp":
        return "rtp" if proto == "rtp" else "udp"
    return None


def _source_cells(
    src: dict[str, Any],
    cluster_names: dict[int, str],
    bx_names: dict[int, str],
    pid_names: dict[int, str],
    source_names: dict[int, str] | None = None,
    stream_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """A source's Paths cells, whatever kind of path row it's on. `stream_names` maps
    each source's stream ID to its name, for a Zixi push source's Push from."""
    family = source_family(src)
    if family == "demux":
        return _demux_cells(src, cluster_names, bx_names, source_names or {})
    if family == ZIXI_PUSH:
        return _push_cells(src, cluster_names, bx_names, pid_names, stream_names or {})
    if family in IP_MODES:
        mode = SOURCE_UDP if family == "udp" else SOURCE_RTP
    elif family == ZIXI_PULL:
        mode = SOURCE_ZIXI_PULL
    else:
        mode = SOURCE_LISTENER if src.get("srt_mode") == "push" else SOURCE_CALLER
    listening = mode not in (SOURCE_CALLER, SOURCE_ZIXI_PULL)
    bx = src.get("target_broadcaster_id")
    max_bitrate = src.get("max_bitrate")
    pid = src.get("pid_mapping_profile_id")
    return {
        "cluster": cluster_names.get(
            src.get("broadcaster_cluster_id"), f"#{src.get('broadcaster_cluster_id')}"
        ),
        "source": src.get("name"),
        "source_mode": mode,
        "source_port": src.get("listening_port") if listening else src.get("remote_port"),
        "source_host": None if listening else src.get("remote_host"),
        "source_broadcaster": next(
            (k for k, v in SOURCE_BROADCASTER_CHOICES.items() if v == bx),
            bx_names.get(bx, f"#{bx}" if bx is not None else None),
        ),
        "source_latency": None if family in IP_MODES else src.get("latency"),
        "source_max_bitrate": round(max_bitrate / 1e6, 3) if max_bitrate else None,
        "source_multicast": src.get("multicast_address") or None,
        "source_nic": src.get("input_nic") or None,
        "source_fec": "Yes" if family == "rtp" and src.get("use_fec") in (True, 1, "1") else None,
        "source_pid_mapping": pid_names.get(pid, f"#{pid}") if pid else None,
        "source_stream": (src.get("input_id") or None) if family == ZIXI_PULL else None,
        "tags": _tag_names(src),
        "source_id": src.get("id"),
    }


def _push_cells(
    src: dict[str, Any],
    cluster_names: dict[int, str],
    bx_names: dict[int, str],
    pid_names: dict[int, str],
    stream_names: dict[str, str],
) -> dict[str, Any]:
    """A Zixi push source's Paths cells: where it comes from, no ports or host."""
    bx = src.get("target_broadcaster_id")
    pid = src.get("pid_mapping_profile_id")
    stream = src.get("input_id")
    return {
        "cluster": cluster_names.get(
            src.get("broadcaster_cluster_id"), f"#{src.get('broadcaster_cluster_id')}"
        ),
        "source": src.get("name"),
        "source_mode": SOURCE_ZIXI_PUSH,
        "source_broadcaster": next(
            (k for k, v in SOURCE_BROADCASTER_CHOICES.items() if v == bx),
            bx_names.get(bx, f"#{bx}" if bx is not None else None),
        ),
        "source_latency": src.get("latency"),
        "source_pid_mapping": pid_names.get(pid, f"#{pid}") if pid else None,
        "source_push_from": stream_names.get(str(stream), f"stream {stream}") if stream else None,
        "tags": _tag_names(src),
        "source_id": src.get("id"),
    }


def _demux_cells(
    src: dict[str, Any],
    cluster_names: dict[int, str],
    bx_names: dict[int, str],
    source_names: dict[int, str],
) -> dict[str, Any]:
    """A demux source's Paths cells: its MPTS source and program, no mode or ports."""
    bx = src.get("target_broadcaster_id")
    max_bitrate = src.get("max_bitrate")
    mpts = src.get("source_id")
    return {
        "cluster": cluster_names.get(
            src.get("broadcaster_cluster_id"), f"#{src.get('broadcaster_cluster_id')}"
        ),
        "source": src.get("name"),
        "source_broadcaster": next(
            (k for k, v in SOURCE_BROADCASTER_CHOICES.items() if v == bx),
            bx_names.get(bx, f"#{bx}" if bx is not None else None),
        ),
        "source_latency": src.get("autopull_latency"),
        "source_max_bitrate": round(max_bitrate / 1e6, 3) if max_bitrate else None,
        "source_demux": source_names.get(mpts, f"#{mpts}" if mpts is not None else None),
        "source_program": src.get("demux_program_number"),
        "tags": _tag_names(src),
        "source_id": src.get("id"),
    }


def export_rows(
    sources: list[dict[str, Any]],
    channel_groups: dict[str, list[dict[str, Any]]],
    targets: dict[str, list[dict[str, Any]]],
    lookups: dict[str, list[dict[str, Any]]],
) -> Export:
    """Shape an account's objects as workbook sheets.

    `channel_groups` and `targets` are keyed by ZEN's list keys (`delivery`
    holds pass-through channels; `srt` SRT targets). `lookups` holds the
    /clusters, /broadcasters, /events/profiles and /pid_mapping replies as rows.
    """
    channels = channel_groups.get("delivery", [])
    clusters = lookups.get("clusters", [])
    broadcasters = lookups.get("broadcasters", [])
    cluster_names = _names(clusters)
    bx_names = _names(broadcasters)
    profile_names = _names(lookups.get("event_profiles", []))
    pid_names = _names(lookups.get("pid_mapping_profiles", []))
    by_source = {s["id"]: s for s in sources if s.get("id") is not None}
    source_names = {i: str(s.get("name")) for i, s in by_source.items()}
    stream_names = {
        str(s["stream_id"]): str(s.get("name")) for s in by_source.values() if s.get("stream_id")
    }
    by_channel = {c["id"]: c for c in channels if c.get("id") is not None}

    paths: list[dict[str, Any]] = []
    skipped: list[str] = []
    used_sources: set[int] = set()
    full: list[dict[str, Any]] = []  # every path value, before defaults are taken out
    target_full: list[dict[str, Any]] = []  # every Targets row, likewise

    for list_key, rows in targets.items():
        for t in rows:
            name = t.get("name") or f"#{t.get('id')}"
            if list_key != "srt":
                skipped.append(f"Target {name}: {list_key} targets aren't paths yet")
                continue
            ch = by_channel.get(t.get("passthrough_channel_id"))
            if ch is None:
                skipped.append(f"Target {name}: not on a pass-through channel")
                continue
            src = by_source.get(_primary_source_id(ch))
            if src is None or source_family(src) is None:
                kind = (src or {}).get("type") or "no"
                skipped.append(f"Target {name}: its channel has {kind} source, not SRT or UDP/RTP")
                continue
            pull = t.get("pull_mode") in (True, 1, "1")
            cluster_id = ch.get("broadcaster_cluster_id") or src.get("broadcaster_cluster_id")
            # A Targets row: the target, starting (in a new workbook) on its channel now.
            target_full.append(
                {
                    "cluster": cluster_names.get(cluster_id, f"#{cluster_id}"),
                    "channel": ch.get("name"),
                    "target": name,
                    "target_mode": TARGET_LISTENER if pull else TARGET_CALLER,
                    "target_host": None if pull else t.get("host"),
                    "target_port": t.get("port"),
                    "target_stream_id": None if pull else t.get("srt_stream_id"),
                    "target_latency": t.get("latency"),
                    "target_encryption": t.get("encryption") or "none",
                    "target_pid_mapping": pid_names.get(
                        t.get("pid_mapping_profile_id"),
                        f"#{t['pid_mapping_profile_id']}"
                        if t.get("pid_mapping_profile_id")
                        else None,
                    ),
                    "target_scte35_pid": t.get("scte35_pid") or None,
                    "alerting_profile": profile_names.get(t.get("alerting_profile_id")),
                    "reassignment_protection": _yes_no(t.get("reassignment_protection")),
                    "termination_protection": _yes_no(t.get("termination_protection")),
                    "enabled": _yes_no(t.get("is_enabled")),
                    "tags": _tag_names(t) or None,
                    "target_id": t.get("id"),
                }
            )

    # Every channel: a source + channel row. Its targets are on the Targets sheet.
    for ch in channels:
        src = by_source.get(_primary_source_id(ch))
        if src is None or source_family(src) is None:
            kind = (src or {}).get("type") or "no"
            skipped.append(f"Channel {ch.get('name')}: no target, and {kind} source")
            continue
        used_sources.add(src["id"])
        notes = None
        if ch.get("broadcaster_cluster_id") not in (None, src.get("broadcaster_cluster_id")):
            cid = ch["broadcaster_cluster_id"]
            notes = f"channel on cluster {cluster_names.get(cid, f'#{cid}')}"
        full.append(
            {
                "path": ch.get("name"),
                "notes": notes,
                **_source_cells(
                    src, cluster_names, bx_names, pid_names, source_names, stream_names
                ),
                "channel": ch.get("name"),
                "channel_broadcaster": next(
                    (
                        k
                        for k, v in CHANNEL_BROADCASTER_CHOICES.items()
                        if v == ch.get("target_broadcaster_id")
                    ),
                    None,
                ),
                "channel_id": ch["id"],
            }
        )

    # Sources on no channel: source-only rows.
    for s in sources:
        if s.get("id") in used_sources:
            continue
        if source_family(s) is None:
            skipped.append(f"Source {s.get('name')}: {s.get('type')} sources aren't paths yet")
            continue
        used_sources.add(s["id"])
        full.append(
            {
                "path": s.get("name"),
                **_source_cells(s, cluster_names, bx_names, pid_names, source_names, stream_names),
            }
        )

    # Defaults: each cluster's most common value; paths keep only what differs.
    defaults: list[dict[str, Any]] = []
    per_cluster: dict[str, list[dict[str, Any]]] = {}
    for p in [*full, *target_full]:
        per_cluster.setdefault(p["cluster"], []).append(p)
    target_rows: list[dict[str, Any]] = []
    default_keys = [c.key for c in SHEETS["Defaults"] if c.key != "cluster"]
    for cluster, items in sorted(per_cluster.items()):
        d = {"cluster": cluster}
        for key in default_keys:
            d[key] = _most_common([p.get(key) for p in items])
        defaults.append(d)
        for p in items:
            sheet = "Targets" if "target" in p else "Paths"
            row = {c.key: p.get(c.key) for c in SHEETS[sheet]}
            for key in DEFAULTED:
                if row.get(key) == d.get(key):
                    row[key] = None
            for key in (
                "alerting_profile",
                "reassignment_protection",
                "termination_protection",
                "enabled",
                "channel_broadcaster",
            ):
                if p.get(key) not in (None, d.get(key)):
                    extra = f"{SHEETS_HEADER[key]}: {p[key]}"
                    row["notes"] = f"{row['notes']}; {extra}" if row.get("notes") else extra
            (target_rows if sheet == "Targets" else paths).append(row)
    paths.sort(key=lambda r: (r["cluster"], str(r["path"])))
    target_rows.sort(key=lambda r: (r["cluster"], str(r["target"])))

    for key, rows in channel_groups.items():
        if key != "delivery":
            skipped.extend(
                f"Channel {c.get('name')}: {key} channels aren't paths yet" for c in rows
            )

    def label(choices: dict[str, Any], value: Any) -> str | None:
        return next((k for k, v in choices.items() if v == value), None)

    remote_names = _names(lookups.get("ssh_keys", []))
    aws_names = _names(lookups.get("aws_accounts", []))
    cluster_rows = []
    for c in sorted(clusters, key=lambda c: str(c.get("name"))):
        kind = cluster_type(c)
        known = kind in ("Manual", "AWS")
        aws = kind == "AWS"
        cluster_rows.append(
            {
                "name": c.get("name"),
                "type": kind,
                "region": c.get("region") or None,
                "tags": _tag_names(c),
                "dns_prefix": c.get("dns_prefix") or None,
                "auth_mode": label(AUTH_MODES, c.get("auth_mode")) if known else None,
                "dtls": label(DTLS_MODES, c.get("dtls")) if known else None,
                "http_port": c.get("http_streaming_port") if known else None,
                "log_scte": _yes_no(c.get("configure_scte_reports")) if known else None,
                "alerting_profile": profile_names.get(cluster_profile_id(c)) if known else None,
                "aws_account": aws_names.get(c.get("aws_account_id")) if aws else None,
                "vpc": c.get("vpc") or None if aws else None,
                "subnet": c.get("subnet") or None if aws else None,
                "security_group": c.get("security_group") or None if aws else None,
                "key_pair": c.get("key_pair") or None if aws else None,
                "instance_type": c.get("instance_type") or None if aws else None,
                "root_disk": c.get("root_device_size") or None if aws else None,
                "ami_id": c.get("ami_id") or None if aws else None,
                "eips": c.get("eips") or None if aws else None,
                "require_eip": _yes_no(c.get("require_eip")) if aws else None,
                "bx_version": c.get("broadcaster_version") or None if aws else None,
                "bx_api_user": c.get("api_user") or None if aws else None,
                "id": c.get("id"),
            }
        )
    bx_rows = []
    for b in sorted(broadcasters, key=lambda b: str(b.get("name"))):
        st = b.get("status") if isinstance(b.get("status"), dict) else {}
        bx_rows.append(
            {
                "cluster": cluster_names.get(b.get("broadcaster_cluster_id")),
                "name": b.get("name"),
                "public_ip": b.get("streaming_ip") or st.get("ip") or None,
                "private_ip": b.get("private_ip") or None,
                "role": "Backup" if b.get("is_backup") in (True, 1, "1") else "Primary",
                "api_user": b.get("api_user") or None,
                "remote_access": remote_names.get(b.get("remote_access_key_id")),
                "id": b.get("id"),
            }
        )
    return Export(
        sheets={
            "Paths": paths,
            "Targets": target_rows,
            "Defaults": defaults,
            "Clusters": cluster_rows,
            "Broadcasters": bx_rows,
            "Tags": [
                {"name": t.get("name"), "vip": _yes_no(t.get("vip")), "id": t.get("id")}
                for t in sorted(lookups.get("tags", []), key=lambda t: str(t.get("name")))
                if t.get("name")
            ],
        },
        skipped=skipped,
    )


SHEETS_HEADER = {c.key: c.header for c in SHEETS["Defaults"]}


def export_account(client: Any, label: str) -> tuple[bytes, Export]:
    """Read an account from ZEN Master and build its workbook. Raises ZenAPIError."""
    from app.zen.forms import LOOKUP_PATHS

    lookups = {}
    for key in (
        "clusters",
        "broadcasters",
        "event_profiles",
        "pid_mapping_profiles",
        "ssh_keys",
        "aws_accounts",
        "tags",
    ):
        try:
            lookups[key] = _rows(client.get(LOOKUP_PATHS[key]))
        except Exception:  # noqa: BLE001 - ids show as #123 instead of names
            lookups[key] = []
    result = export_rows(
        client.list_sources(), client.list_channels(), client.list_targets(), lookups
    )
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    data = build(result.sheets, title=f"Export of {label}, {stamp}", skipped=result.skipped)
    return data, result
