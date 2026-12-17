"""Copy an account's sources, channels and targets from ZEN Master into the DB."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from flask import current_app
from sqlalchemy.exc import IntegrityError

from app.crypto import decrypt
from app.models import AuditEvent, ZenAccount, ZenObject, db
from app.timefmt import as_utc, parse_iso
from app.zen.catalog import (
    CHANNEL,
    CHANNEL_LIST_KEYS,
    KINDS,
    SOURCE,
    TARGET,
    TARGET_CHANNEL_FIELDS,
    TARGET_LIST_KEYS,
    normalize_status,
)
from app.zen.client import ZenAPIError, ZenClient
from app.zen.status import live_numbers


def workbook_key(account: ZenAccount) -> str:
    """The encrypted key workbook plan and apply use: the admin key, if the account
    has one, else the main key."""
    return account.admin_key_encrypted or account.api_key_encrypted


def client_for(account: ZenAccount, *, events: bool = False, admin: bool = False) -> ZenClient:
    """A client for the account. `events=True`: with its events key, if it has one.
    `admin=True`: with its admin key, if it has one (workbook plan and apply only)."""
    key = account.events_key_encrypted if events and account.events_key_encrypted else None
    if admin:
        key = workbook_key(account)
    return ZenClient(
        account.api_base,
        decrypt(key or account.api_key_encrypted),
        timeout=current_app.config["ZEN_TIMEOUT"],
    )


# ---- normalizing API rows ----------------------------------------------------


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def _alerts(row: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for state in row.get("activeStates") or []:
        if not isinstance(state, dict):
            continue
        out.append(
            {
                "type": str(state.get("type") or "warning"),
                "code": str(state.get("code") or ""),
                "short_message": str(state.get("short_message") or state.get("message") or ""),
                "message": str(state.get("message") or ""),
                "since": str(state.get("created_at") or ""),  # when it started
            }
        )
    # Errors before warnings.
    out.sort(key=lambda a: a["type"] != "error")
    return out


def channel_subtype(list_key: str, row: dict[str, Any]) -> str:
    subtype = CHANNEL_LIST_KEYS[list_key]
    if subtype == "adaptive" and _truthy(row.get("is_transcoding")):
        return "transcoded"
    return subtype


def _relations(kind: str, row: dict[str, Any]) -> dict[str, Any]:
    if kind == CHANNEL:
        ids: list[int] = []
        for key in ("source_id", "alt_source_id"):
            v = _int_or_none(row.get(key))
            if v is not None and v not in ids:
                ids.append(v)
        primary: int | None = None
        for entry in row.get("sources") or row.get("failoverSources") or []:
            if isinstance(entry, dict):
                v = _int_or_none(entry.get("source_id") or entry.get("id"))
                if v is not None and v not in ids:
                    ids.append(v)
                if v is not None and primary is None and _truthy(entry.get("primary")):
                    primary = v
        rel: dict[str, Any] = {"source_ids": ids}
        # The source on air: the one flagged primary, else source_id, else the first.
        primary = primary or _int_or_none(row.get("source_id")) or (ids[0] if ids else None)
        if primary is not None:
            rel["primary_source_id"] = primary
        summary = row.get("targetsSummary")
        if isinstance(summary, dict):
            rel["targets_summary"] = {
                k: int(v) for k, v in summary.items() if isinstance(v, int | float)
            }
        return rel
    if kind == TARGET:
        rel = {}
        for fieldname, subtypes in TARGET_CHANNEL_FIELDS.items():
            channel_id = _int_or_none(row.get(fieldname))
            if channel_id:
                rel["channel"] = {"subtypes": list(subtypes), "id": channel_id}
                break
        preferred = _int_or_none(row.get("preferred_source"))
        if preferred and preferred > 0:
            rel["preferred_source_id"] = preferred
        return rel
    return {}


def apply_row(obj: ZenObject, kind: str, row: dict[str, Any]) -> None:
    """Copy one API row onto a ZenObject."""
    is_enabled = _truthy(row.get("is_enabled", True))
    obj.name = str(row.get("name") or f"#{row.get('id')}")[:255]
    obj.is_enabled = is_enabled
    obj.muted = _truthy(row.get("active_mute", row.get("muted")))
    obj.muted_until = parse_iso(row.get("muted_until")) if obj.muted else None
    obj.status = normalize_status(row.get("generalStatus"), is_enabled)
    alerts = _alerts(row)
    obj.alerts_json = json.dumps(alerts) if alerts else None
    rel = _relations(kind, row)
    obj.relations_json = json.dumps(rel) if rel else None
    obj.object_link = row.get("object_link") or None
    if kind == SOURCE:
        obj.type_label = str(row["type"])[:64] if row.get("type") else None
        flag = row.get("enable_scte35_insertion")
        obj.scte35_insertion = None if flag is None else _truthy(flag)
    if kind in (SOURCE, TARGET):
        online, bps, up = live_numbers(row, kind)
        obj.live_online, obj.live_bitrate = online, bps
        obj.live_up_since = (
            datetime.now(UTC) - timedelta(seconds=up) if online and up is not None else None
        )
    obj.zen_updated_at = str(row.get("updated_at") or "")[:40] or None
    obj.is_active = True
    obj.last_seen_at = datetime.now(UTC)


# ---- syncing ----------------------------------------------------------------


@dataclass
class SyncResult:
    account: str
    counts: dict[str, int] = field(default_factory=dict)
    added: int = 0
    removed: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def summary(self) -> str:
        if self.error:
            return f"{self.account}: sync failed — {self.error}"
        counts = ", ".join(f"{n} {k}s" for k, n in self.counts.items())
        extra = []
        if self.added:
            extra.append(f"{self.added} new")
        if self.removed:
            extra.append(f"{self.removed} gone")
        tail = f" ({', '.join(extra)})" if extra else ""
        return f"{self.account}: {counts}{tail}"


# GET /targets leaves out each target's live status, so a sync reads it with
# one GET per enabled target, this many at a time, for at most this many.
TARGET_STATUS_WORKERS = 4
TARGET_STATUS_LIMIT = 100


def add_target_status(client: ZenClient, targets: list[tuple[str, dict[str, Any]]]) -> None:
    """Copy `status` from each enabled target's own GET onto its list row.

    A target whose GET fails just goes without; the sync carries on.
    """
    wanted = [
        (subtype, row)
        for subtype, row in targets
        if "status" not in row
        and _truthy(row.get("is_enabled", True))
        and _int_or_none(row.get("id")) is not None
    ][:TARGET_STATUS_LIMIT]

    def one(item: tuple[str, dict[str, Any]]) -> None:
        subtype, row = item
        try:
            full = client.get_object(TARGET, subtype, int(row["id"]))
        except ZenAPIError:
            return
        if isinstance(full.get("status"), dict):
            row["status"] = full["status"]

    if wanted:
        with ThreadPoolExecutor(max_workers=TARGET_STATUS_WORKERS) as pool:
            list(pool.map(one, wanted))


def fetch_rows(client: ZenClient) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """Every source, channel and target as {kind: [(subtype, row), ...]}."""
    out: dict[str, list[tuple[str, dict[str, Any]]]] = {k: [] for k in KINDS}
    out[SOURCE] = [("", row) for row in client.list_sources()]
    for key, rows in client.list_channels().items():
        out[CHANNEL].extend((channel_subtype(key, row), row) for row in rows)
    for key, rows in client.list_targets().items():
        out[TARGET].extend((TARGET_LIST_KEYS[key], row) for row in rows)
    add_target_status(client, out[TARGET])
    return out


# ZEN Master keeps listing an object for a little while after it's deleted. A
# sync in that window mustn't bring the console's copy back; after it, an
# object ZEN still lists wasn't really deleted, and comes back.
DELETE_GRACE_SECONDS = 300


def _recently_deleted(objects: list[ZenObject]) -> set[int]:
    """Console ids of inactive objects deleted from the console within the grace window."""
    ids = [o.id for o in objects if not o.is_active and o.id is not None]
    if not ids:
        return set()
    cutoff = datetime.now(UTC) - timedelta(seconds=DELETE_GRACE_SECONDS)
    rows = db.session.query(AuditEvent.zen_object_id).filter(
        AuditEvent.zen_object_id.in_(ids),
        AuditEvent.action == "delete",
        AuditEvent.dry_run.is_(False),
        AuditEvent.status_code >= 200,
        AuditEvent.status_code < 300,
        AuditEvent.timestamp >= cutoff,
    )
    return {r[0] for r in rows}


def sync_account(account: ZenAccount) -> SyncResult:
    """Fetch everything for one account and upsert it. Commits."""
    result = SyncResult(account=account.label)
    try:
        fetched = fetch_rows(client_for(account))
    except ZenAPIError as e:
        result.error = str(e)
        account.last_sync_error = result.error[:1000]
        account.last_synced_at = datetime.now(UTC)
        db.session.commit()
        return result

    existing = {
        (o.kind, o.subtype, o.zen_id): o
        for o in db.session.query(ZenObject).filter_by(account_id=account.id)
    }
    seen: set[tuple[str, str, int]] = set()
    just_deleted = _recently_deleted(list(existing.values()))
    for kind, rows in fetched.items():
        result.counts[kind] = len(rows)
        for subtype, row in rows:
            zen_id = _int_or_none(row.get("id"))
            if zen_id is None:
                continue
            key = (kind, subtype, zen_id)
            if key in seen:
                continue
            seen.add(key)
            obj = existing.get(key)
            if obj is not None and obj.id in just_deleted:
                continue  # deleted moments ago; ZEN's list hasn't caught up
            if obj is None:
                obj = ZenObject(account_id=account.id, kind=kind, subtype=subtype, zen_id=zen_id)
                db.session.add(obj)
                result.added += 1
            elif not obj.is_active:
                result.added += 1
            apply_row(obj, kind, row)

    for key, obj in existing.items():
        if key not in seen and obj.is_active:
            obj.is_active = False
            result.removed += 1

    account.last_synced_at = datetime.now(UTC)
    account.last_sync_error = None
    try:
        db.session.commit()
    except IntegrityError:
        # Another worker synced the same account at the same moment and
        # inserted the same new objects first. Its copy is just as fresh.
        db.session.rollback()
    return result


def sync_if_stale(account: ZenAccount, max_age_seconds: int | None = None) -> SyncResult | None:
    """Sync the account unless it synced within max_age_seconds (or is paused)."""
    if account.is_paused:
        return None
    if max_age_seconds is None:
        max_age_seconds = current_app.config["ZEN_SYNC_INTERVAL"]
    last = as_utc(account.last_synced_at)
    if last is not None and datetime.now(UTC) - last < timedelta(seconds=max_age_seconds):
        return None
    return sync_account(account)
