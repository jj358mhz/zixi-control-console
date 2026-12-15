"""Small time helpers shared by models and templates."""

from __future__ import annotations

from datetime import UTC, datetime


def as_utc(ts: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; they were written as UTC."""
    if ts is None:
        return None
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def fmt_ago(ts: datetime | None, now: datetime | None = None) -> str:
    """'12s ago', '4m ago', '3h ago', '2d ago', or 'never'."""
    ts = as_utc(ts)
    if ts is None:
        return "never"
    seconds = max(0, int(((now or datetime.now(UTC)) - ts).total_seconds()))
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def fmt_age(value: object, now: datetime | None = None) -> str:
    """How long ago an ISO timestamp (or datetime) was: '45s', '4m', '3h', '2d'; '' if none."""
    ts = as_utc(value) if isinstance(value, datetime) else parse_iso(value)
    if ts is None:
        return ""
    return fmt_ago(ts, now).removesuffix(" ago")


def fmt_until(ts: datetime | None, now: datetime | None = None) -> str:
    """'in 45s', 'in 12m', 'in 3h', 'in 2d', or 'any moment' once it has passed."""
    ts = as_utc(ts)
    if ts is None:
        return ""
    seconds = int((ts - (now or datetime.now(UTC))).total_seconds())
    if seconds <= 0:
        return "any moment"
    if seconds < 60:
        return f"in {seconds}s"
    if seconds < 3600:
        return f"in {seconds // 60}m"
    if seconds < 86400:
        hours, minutes = divmod(seconds // 60, 60)
        return f"in {hours}h {minutes}m" if minutes else f"in {hours}h"
    return f"in {seconds // 86400}d"


def parse_iso(value: object) -> datetime | None:
    """An ISO 8601 timestamp as aware UTC; None for empty or unreadable values.

    Naive timestamps are taken as UTC, which is what ZEN Master sends.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        return as_utc(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))
    except ValueError:
        return None


def zen_timestamp(ts: datetime) -> str:
    """The UTC ISO form ZEN Master takes: 2026-12-05T15:30:00.000Z."""
    return as_utc(ts).strftime("%Y-%m-%dT%H:%M:%S.000Z")
