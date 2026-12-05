"""What the console knows about ZEN Master's object types.

ZEN Master files channels and targets under one path per type
(/channels/passthrough/{id}, /targets/srt/{id}), but lists them grouped
under different keys (GET /channels returns {"delivery": [...]} for
pass-through channels; GET /targets returns {"publishing_target": [...]}
for HTTP targets). These tables translate between the two.
"""

from __future__ import annotations

SOURCE = "source"
CHANNEL = "channel"
TARGET = "target"
KINDS = (SOURCE, CHANNEL, TARGET)

KIND_LABELS = {
    SOURCE: {"one": "Source", "many": "Sources"},
    CHANNEL: {"one": "Channel", "many": "Channels"},
    TARGET: {"one": "Target", "many": "Targets"},
}

# GET /channels key → path subtype. "adaptive" lists both adaptive and
# transcoded channels; is_transcoding tells them apart.
CHANNEL_LIST_KEYS = {
    "adaptive": "adaptive",
    "delivery": "passthrough",
    "failover": "failover",
    "mediaconnect": "mediaconnect",
    "medialive": "medialive",
}

# GET /targets key → path subtype.
TARGET_LIST_KEYS = {
    "rist": "rist",
    "rtmp": "rtmp",
    "srt": "srt",
    "udp_rtp": "udp_rtp",
    "pull": "pull",
    "push": "push",
    "publishing_target": "http",
    "ndi": "ndi",
    "jpegxs": "jpegxs",
    "entitlement": "entitlement",
    "cdi": "cdi",
    "medialive_http": "medialive_http",
}

SUBTYPE_LABELS = {
    CHANNEL: {
        "passthrough": "Pass-Through",
        "adaptive": "Adaptive",
        "transcoded": "Transcoded",
        "failover": "Failover",
        "mediaconnect": "MediaConnect",
        "medialive": "MediaLive",
    },
    TARGET: {
        "rist": "RIST",
        "rtmp": "RTMP",
        "srt": "SRT",
        "udp_rtp": "UDP/RTP",
        "pull": "Zixi Pull",
        "push": "Zixi Push",
        "http": "HTTP Publishing",
        "ndi": "NDI",
        "jpegxs": "JPEG XS",
        "entitlement": "Entitlement",
        "cdi": "CDI",
        "medialive_http": "MediaLive HTTP",
    },
}

# Targets PUT /targets/assignToChannel can move to a pass-through channel,
# with the body key each type goes under.
ASSIGNABLE_TARGET_SUBTYPES = {
    "rist": "rist",
    "rtmp": "rtmp_push",
    "srt": "srt_targets",
    "udp_rtp": "udp_rtp",
    "pull": "zixi_pull",
    "push": "zixi_push",
}

# Fields on a target that point at its channel, with the channel subtypes
# each can mean (adaptive_channel_id covers transcoded channels too).
TARGET_CHANNEL_FIELDS = {
    "passthrough_channel_id": ("passthrough",),
    "adaptive_channel_id": ("adaptive", "transcoded"),
    "medialive_channel_id": ("medialive",),
}

# generalStatus values, worst first, so lists can sort by severity.
STATUSES = ("bad", "warning", "pending", "good", "disabled", "unknown")
STATUS_LABELS = {
    "bad": "Bad",
    "warning": "Warning",
    "pending": "Pending",
    "good": "Good",
    "disabled": "Disabled",
    "unknown": "Unknown",
}
PROBLEM_STATUSES = ("bad", "warning")

# Words shown in capitals in source type labels ("srt_push" → "SRT Push").
ACRONYMS = {
    "srt",
    "rist",
    "rtmp",
    "rtp",
    "udp",
    "ndi",
    "hls",
    "cdi",
    "http",
    "ts",
    "spts",
    "aws",
    "scte",
}


def subtype_label(kind: str, subtype: str) -> str:
    if kind == SOURCE:
        words = subtype.replace("_", " ").replace("-", " ").split()
        return (
            " ".join(w.upper() if w.lower() in ACRONYMS else w.title() for w in words) or "Source"
        )
    return SUBTYPE_LABELS.get(kind, {}).get(subtype, subtype)


def object_path(kind: str, subtype: str, zen_id: int) -> str:
    """The API path that reads and updates one object."""
    if kind == SOURCE:
        return f"/sources/{zen_id}"
    if kind == CHANNEL:
        return f"/channels/{subtype}/{zen_id}"
    if kind == TARGET:
        return f"/targets/{subtype}/{zen_id}"
    raise ValueError(f"unknown kind {kind!r}")


def normalize_status(general_status: object, is_enabled: bool) -> str:
    """generalStatus as one of STATUSES. A disabled object is 'disabled'."""
    if not is_enabled:
        return "disabled"
    value = str(general_status or "").strip().lower()
    if value == "error":
        return "bad"
    return value if value in STATUSES else "unknown"
