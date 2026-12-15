"""ZEN Master's events log (GET /events), narrowed to one object.

GET /events filters by object for some types only (source, pass-through
channel, Zixi Pull/Push target, ...). For the rest, SRT targets among them,
the console reads every event in the window and keeps the object's own,
matched on the event's object_type and object_id.
"""

from __future__ import annotations

from datetime import timedelta

from app.zen.catalog import CHANNEL, SOURCE, TARGET

# (kind, subtype) → (GET /events filter parameter or None, event object_type).
_EVENT_KEYS: dict[tuple[str, str], tuple[str | None, str]] = {
    (SOURCE, ""): ("source", "source"),
    (CHANNEL, "passthrough"): ("passthrough_channel", "passthrough_channel"),
    (CHANNEL, "adaptive"): ("adaptive_channel", "adaptive_channel"),
    (CHANNEL, "transcoded"): ("adaptive_channel", "adaptive_channel"),
    (TARGET, "pull"): ("pull_target", "pull_target"),
    (TARGET, "push"): ("push_target", "push_target"),
    (TARGET, "rtmp"): ("rtmp_target", "rtmp_target"),
    (TARGET, "udp_rtp"): ("udp_rtp", "udp_rtp"),
    (TARGET, "http"): ("http_target", "http_target"),
    (TARGET, "srt"): (None, "srt_target"),
}

# GET /events?broadcaster=<id>; its events carry object_type "broadcaster".
BROADCASTER_KEYS: tuple[str | None, str] = ("broadcaster", "broadcaster")

RANGES: dict[str, tuple[str, timedelta]] = {
    "6h": ("6 hours", timedelta(hours=6)),
    "24h": ("24 hours", timedelta(hours=24)),
    "7d": ("7 days", timedelta(days=7)),
}
DEFAULT_RANGE = "24h"

# ZEN Master sends 1000 events a page. Requests made at most (see
# ZenClient.events): few when it filters for us, more when the console has to
# scan the whole account.
PAGE_SIZE = 1000
MAX_PAGES_FILTERED = 5
MAX_PAGES_SCAN = 10

# Rows shown at most, newest first.
MAX_ROWS = 200

TYPE_LABELS = {
    "error": "Error",
    "warning": "Warning",
    "success": "Success",
    "info": "Info",
    "user_action": "User action",
}
# event_type → status pill colour, reusing the object status pills.
TYPE_STATUS = {"error": "bad", "warning": "warning", "success": "good"}


def event_keys(kind: str, subtype: str) -> tuple[str | None, str] | None:
    """(filter parameter, object_type) for an object, or None if it has no events."""
    return _EVENT_KEYS.get((kind, subtype if kind != SOURCE else ""))


def has_events(kind: str, subtype: str) -> bool:
    return event_keys(kind, subtype) is not None
