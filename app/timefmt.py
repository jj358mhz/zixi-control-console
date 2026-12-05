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
