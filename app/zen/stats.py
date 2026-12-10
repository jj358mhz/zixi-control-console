"""Statistics from ZEN Master's /stats endpoints, shaped for the charts.

GET /sources/{id}/stats and GET /targets/{type}/{id}/stats take `from` and
`to` (UTC ISO) and answer with InfluxDB-style series:
[{"name": "source", "columns": ["time", "bitrate", ...], "values": [[...]]}].
A source also sends per-PID series ("source_pids"); the charts use the
object's own series only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.zen.catalog import SOURCE, TARGET

# Target types with a /stats endpoint. Channels have none.
STATS_TARGET_SUBTYPES = frozenset({"srt", "rist", "udp_rtp", "pull", "push", "rtmp", "http"})

# The spec gives Zixi Pull and Push target bitrate in kbps, every other
# object in bps. Charts show bits per second throughout.
KBPS_TARGET_SUBTYPES = frozenset({"pull", "push"})

RANGES: dict[str, tuple[str, timedelta]] = {
    "1h": ("1 hour", timedelta(hours=1)),
    "6h": ("6 hours", timedelta(hours=6)),
    "24h": ("24 hours", timedelta(hours=24)),
    "7d": ("7 days", timedelta(days=7)),
}
DEFAULT_RANGE = "1h"

# Enough points for a chart a screen wide; longer series are averaged down.
MAX_POINTS = 400


@dataclass(frozen=True)
class Metric:
    key: str  # column name in ZEN Master's reply
    label: str
    unit: str  # "bps", "ms", "count"


# Charted metrics per kind, in the order the page shows them. Only those the
# reply carries with at least one value are drawn.
METRICS: dict[str, tuple[Metric, ...]] = {
    SOURCE: (
        Metric("bitrate", "Bitrate", "bps"),
        Metric("rtt", "Round-trip time", "ms"),
        Metric("jitter", "Jitter", "ms"),
        Metric("recovered", "Packets recovered", "count"),
        Metric("not_recovered", "Packets not recovered", "count"),
        Metric("reconnections", "Reconnections", "count"),
        Metric("tr101_cc_errors", "TR 101 290 CC errors", "count"),
    ),
    TARGET: (
        Metric("bitrate", "Bitrate", "bps"),
        Metric("not_recovered", "Packets not recovered", "count"),
        Metric("send_errors", "Send errors", "count"),
        Metric("failed_uploads", "Failed uploads", "count"),
    ),
}


def has_stats(kind: str, subtype: str) -> bool:
    return kind == SOURCE or (kind == TARGET and subtype in STATS_TARGET_SUBTYPES)


def window(range_key: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or datetime.now(UTC)
    return now - RANGES[range_key][1], now


def _epoch_seconds(value: Any) -> float | None:
    """ZEN sends Unix time; accept milliseconds or an ISO string too."""
    if isinstance(value, int | float):
        return value / 1000 if value > 1e11 else float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _main_series(result: Any) -> dict[str, Any] | None:
    if isinstance(result, dict):
        result = [result]
    if not isinstance(result, list):
        return None
    for series in result:
        if (
            isinstance(series, dict)
            and series.get("name") != "source_pids"
            and isinstance(series.get("columns"), list)
            and isinstance(series.get("values"), list)
        ):
            return series
    return None


def _downsample(times: list[float], columns: dict[str, list[float | None]]):
    """Average into at most MAX_POINTS buckets; gaps (None) stay out of the mean."""
    n = len(times)
    if n <= MAX_POINTS:
        return times, columns
    size = -(-n // MAX_POINTS)  # ceil
    out_t = [times[i] for i in range(0, n, size)]
    out_c: dict[str, list[float | None]] = {}
    for key, values in columns.items():
        buckets = []
        for i in range(0, n, size):
            chunk = [v for v in values[i : i + size] if v is not None]
            buckets.append(sum(chunk) / len(chunk) if chunk else None)
        out_c[key] = buckets
    return out_t, out_c


def _mostly_rising(values: list[float]) -> bool:
    """True for a running total: it rises on most steps (a per-interval
    figure stays flat, such as 60 s of uptime in every minute)."""
    steps = list(zip(values, values[1:], strict=False))
    return len(steps) >= 2 and sum(b > a for a, b in steps) >= 0.8 * len(steps)


def _increase(values: list[float]) -> float:
    """How much a running total grew, counting a reset as a fresh start."""
    return sum(b - a if b >= a else b for a, b in zip(values, values[1:], strict=False))


def availability(cols: list[str], rows: list[list[Any]]) -> dict[str, float] | None:
    """Share of the window a source was up, from total_uptime/total_downtime.

    The spec only says these are durations in seconds. If uptime reads as a
    running total, both are taken as running totals and their growth is
    used; otherwise each point is taken as that interval's share.
    """
    if "total_uptime" not in cols or "total_downtime" not in cols:
        return None
    ui, di = cols.index("total_uptime"), cols.index("total_downtime")
    pairs = [
        (_number(r[ui]), _number(r[di]))
        for r in rows
        if isinstance(r, list) and len(r) > max(ui, di)
    ]
    pairs = [(u, d) for u, d in pairs if u is not None and d is not None]
    if not pairs:
        return None
    ups, downs = [u for u, _ in pairs], [d for _, d in pairs]
    if _mostly_rising(ups):
        up, down = _increase(ups), _increase(downs)
    else:
        up, down = sum(ups), sum(downs)
    if up + down <= 0:
        return None
    return {"percent": round(100 * up / (up + down), 2), "downtime_s": round(down)}


def shape(kind: str, subtype: str, result: Any) -> dict[str, Any]:
    """ZEN Master's reply as {"t": [epoch s], "metrics": [{key, label, unit, values}]}."""
    series = _main_series(result)
    if series is None:
        return {"t": [], "metrics": []}
    cols = [str(c) for c in series["columns"]]
    if "time" not in cols:
        return {"t": [], "metrics": []}
    ti = cols.index("time")
    wanted = [m for m in METRICS.get(kind, ()) if m.key in cols]

    rows = []
    for row in series["values"]:
        if not isinstance(row, list) or len(row) <= ti:
            continue
        t = _epoch_seconds(row[ti])
        if t is not None:
            rows.append((t, row))
    rows.sort(key=lambda r: r[0])

    times = [t for t, _ in rows]
    columns: dict[str, list[float | None]] = {}
    scale = 1000 if kind == TARGET and subtype in KBPS_TARGET_SUBTYPES else 1
    for m in wanted:
        i = cols.index(m.key)
        values = [_number(r[i]) if i < len(r) else None for _, r in rows]
        if m.key == "bitrate" and scale != 1:
            values = [v * scale if v is not None else None for v in values]
        columns[m.key] = values

    summary = availability(cols, [r for _, r in rows]) if kind == SOURCE else None
    times, columns = _downsample(times, columns)
    metrics = [
        {"key": m.key, "label": m.label, "unit": m.unit, "values": columns[m.key]}
        for m in wanted
        if any(v is not None for v in columns[m.key])
    ]
    out: dict[str, Any] = {"t": times, "metrics": metrics}
    if summary:
        out["availability"] = summary
    return out
