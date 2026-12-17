"""SQLAlchemy models."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.timefmt import as_utc
from app.zen.catalog import (
    ASSIGNABLE_TARGET_SUBTYPES,
    KIND_LABELS,
    PROBLEM_STATUSES,
    subtype_label,
)

# Warn admins this many days before a ZEN API key expires.
KEY_WARN_DAYS = 30


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


db = SQLAlchemy(model_class=Base)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    # Flask-Login interface
    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def is_anonymous(self) -> bool:
        return False

    def get_id(self) -> str:
        return str(self.id)

    accounts: Mapped[list[ZenAccount]] = relationship(
        secondary="user_accounts", back_populates="users"
    )
    audit_events: Mapped[list[AuditEvent]] = relationship(back_populates="user")

    def __repr__(self) -> str:
        return f"<User {self.email}>"


class ZenAccount(Base):
    """A ZEN Master account, reached with one API key."""

    __tablename__ = "zen_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    api_base: Mapped[str] = mapped_column(String(255), nullable=False)
    api_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)

    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Last sync failure, shown on the accounts page; cleared on success.
    last_sync_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A paused account isn't synced, and its objects are left out of lists.
    is_paused: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # When the account's ZEN API key expires, as entered by an admin (ZEN
    # Master's API doesn't report it). Drives the warning banner.
    api_key_expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # A second key used only to read the events log. ZEN Master shows events
    # only to administrator keys, so this one is Read only + Administrator,
    # while the main key stays limited by its role. None: use the main key.
    events_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    events_key_expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # A third key, Administrator with write, used only by workbook plan and apply.
    # A role-limited key sees only its role's tag, so it can't find or create the
    # other access tags a workbook uses. None: workbooks use the main key.
    admin_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    admin_key_expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    objects: Mapped[list[ZenObject]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )
    users: Mapped[list[User]] = relationship(secondary="user_accounts", back_populates="accounts")

    @property
    def key_days_left(self) -> int | None:
        """Days until the API key expires (negative once it has), if known."""
        if self.api_key_expires_on is None:
            return None
        return (self.api_key_expires_on - datetime.now(UTC).date()).days

    @property
    def key_expiry_state(self) -> str | None:
        """'expired', 'soon' (within KEY_WARN_DAYS) or None."""
        return _expiry_state(self.key_days_left)

    @property
    def events_key_days_left(self) -> int | None:
        if self.events_key_expires_on is None:
            return None
        return (self.events_key_expires_on - datetime.now(UTC).date()).days

    @property
    def events_key_expiry_state(self) -> str | None:
        return _expiry_state(self.events_key_days_left)

    @property
    def admin_key_days_left(self) -> int | None:
        if self.admin_key_expires_on is None:
            return None
        return (self.admin_key_expires_on - datetime.now(UTC).date()).days

    @property
    def admin_key_expiry_state(self) -> str | None:
        return _expiry_state(self.admin_key_days_left)

    def __repr__(self) -> str:
        return f"<ZenAccount {self.label}>"


def _expiry_state(days: int | None) -> str | None:
    """'expired', 'soon' (within KEY_WARN_DAYS) or None."""
    if days is None:
        return None
    if days < 0:
        return "expired"
    return "soon" if days <= KEY_WARN_DAYS else None


class UserAccount(Base):
    """Association table: which users can work with which ZEN accounts."""

    __tablename__ = "user_accounts"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("zen_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class ZenObject(Base):
    """A source, channel or target as last seen in ZEN Master.

    The console's copy of the object: refreshed by each sync and after each
    action, so pages render from here without waiting on the API.
    """

    __tablename__ = "zen_objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("zen_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # "source" | "channel" | "target"
    kind: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    # The path segment ZEN Master files the object under: "srt" for
    # /targets/srt/{id}, "passthrough" for /channels/passthrough/{id}.
    # Empty for sources, which share /sources/{id}.
    subtype: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    zen_id: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Free-form type shown in lists (a source's "type" field, e.g. "srt").
    type_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Normalized generalStatus: good / warning / bad / pending / disabled / unknown.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    muted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # When a timed mute ends (ZEN Master's muted_until). None while unmuted or
    # muted indefinitely.
    muted_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A source's enable_scte35_insertion; None when ZEN Master doesn't say.
    scte35_insertion: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # A source's live state at its last sync (status.online, the stream's
    # bitrate in bps, and when it came up); None when ZEN Master doesn't say.
    live_online: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    live_bitrate: Mapped[float | None] = mapped_column(Float, nullable=True)
    live_up_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # activeStates as [{type, code, short_message, message}].
    alerts_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Links to other objects, e.g. {"channel": {"subtypes": [...], "id": 12}}
    # on a target, {"source_ids": [3, 4]} on a channel.
    relations_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    object_link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # False once a sync no longer finds the object in ZEN Master.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    zen_updated_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("account_id", "kind", "subtype", "zen_id", name="uq_account_object"),
    )

    account: Mapped[ZenAccount] = relationship(back_populates="objects")
    audit_events: Mapped[list[AuditEvent]] = relationship(back_populates="zen_object")

    @property
    def alerts(self) -> list[dict[str, Any]]:
        return json.loads(self.alerts_json) if self.alerts_json else []

    @property
    def relations(self) -> dict[str, Any]:
        return json.loads(self.relations_json) if self.relations_json else {}

    @property
    def muted_until_utc(self) -> datetime | None:
        """muted_until as an aware UTC datetime, only while muted."""
        return as_utc(self.muted_until) if self.muted else None

    @property
    def live_up_seconds(self) -> float | None:
        """How long the source or target has been up, if it's online."""
        since = as_utc(self.live_up_since)
        if not self.live_online or since is None:
            return None
        return max(0.0, (datetime.now(UTC) - since).total_seconds())

    @property
    def kind_label(self) -> str:
        return KIND_LABELS[self.kind]["one"]

    @property
    def subtype_label(self) -> str:
        if self.kind == "source":
            return subtype_label("source", self.type_label or "")
        return subtype_label(self.kind, self.subtype)

    @property
    def display_name(self) -> str:
        return f"{self.kind_label} {self.name}"

    @property
    def is_problem(self) -> bool:
        return self.status in PROBLEM_STATUSES

    @property
    def can_assign_channel(self) -> bool:
        return self.kind == "target" and self.subtype in ASSIGNABLE_TARGET_SUBTYPES

    @property
    def search_text(self) -> str:
        parts = [self.name, self.subtype_label, self.status, str(self.zen_id)]
        if self.muted:
            parts.append("muted")
        parts.extend(a.get("short_message") or "" for a in self.alerts)
        return " ".join(p for p in parts if p).lower()

    def __repr__(self) -> str:
        return f"<ZenObject {self.kind}/{self.subtype}/{self.zen_id} {self.name}>"


class RouteLock(Base):
    """A router destination (pass-through channel) locked against takes.

    Kept in the console, not ZEN Master. Whoever locked it, or an admin,
    can unlock it.
    """

    __tablename__ = "route_locks"

    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(
        ForeignKey("zen_objects.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Kept so the lock still says who after the user is deleted.
    user_email: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    channel: Mapped[ZenObject] = relationship()

    def __repr__(self) -> str:
        return f"<RouteLock channel={self.channel_id} by {self.user_email}>"


class AuditEvent(Base):
    """Record of every action attempted on a ZEN object."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Nullable so we keep the record if a user/object is later deleted.
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    zen_object_id: Mapped[int | None] = mapped_column(
        ForeignKey("zen_objects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Snapshot of what was acted on, kept when the object row goes away.
    object_label: Mapped[str] = mapped_column(String(300), nullable=False)
    account_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )

    user: Mapped[User | None] = relationship(back_populates="audit_events")
    zen_object: Mapped[ZenObject | None] = relationship(back_populates="audit_events")

    @property
    def ok(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300

    def __repr__(self) -> str:
        return f"<AuditEvent {self.action} status={self.status_code}>"


class AdminEvent(Base):
    """Record of administrative actions — user CRUD, account CRUD, sync."""

    __tablename__ = "admin_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Broad category: 'user', 'zen_account', 'sync'
    category: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    # Specific action: 'create', 'update', 'delete', 'assign_accounts', 'sync', ...
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    target: Mapped[str | None] = mapped_column(String(255), nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )

    actor: Mapped[User | None] = relationship()

    def __repr__(self) -> str:
        return f"<AdminEvent {self.category}.{self.action} by {self.actor_id}>"


class WorkbookUpload(Base):
    """An uploaded workbook, kept between Plan and Apply (and for the results download).

    Encrypted at rest: workbooks hold passphrases. Removed after UPLOAD_KEEP_HOURS.
    """

    __tablename__ = "workbook_uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("zen_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    data_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )

    account: Mapped[ZenAccount] = relationship()


class ApplyRun(Base):
    """One Apply (or dry run) of a planned workbook, and how it went."""

    __tablename__ = "apply_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    upload_id: Mapped[int | None] = mapped_column(
        ForeignKey("workbook_uploads.id", ondelete="SET NULL"), nullable=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("zen_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    user_email: Mapped[str] = mapped_column(String(255), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # queued → running → done | failed
    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False)
    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # {"rows": {"<Paths row>": [source_id, channel_id, target_id]},
    #  "targets": {"<Targets row>": target_id}} for the download.
    rows_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    account: Mapped[ZenAccount] = relationship()
    upload: Mapped[WorkbookUpload | None] = relationship()
    items: Mapped[list[ApplyItem]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="ApplyItem.id"
    )

    @property
    def rows(self) -> dict[str, list[int | None]]:
        return json.loads(self.rows_json).get("rows", {}) if self.rows_json else {}

    @property
    def target_rows(self) -> dict[str, int | None]:
        return json.loads(self.rows_json).get("targets", {}) if self.rows_json else {}

    @property
    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in self.items:
            out[item.outcome] = out.get(item.outcome, 0) + 1
        return out

    @property
    def done(self) -> bool:
        return self.status in ("done", "failed")


class ApplyItem(Base):
    """What happened to one object in an ApplyRun."""

    __tablename__ = "apply_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("apply_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    row: Mapped[int | None] = mapped_column(Integer, nullable=True)  # first sheet row using it
    # created, updated, unchanged, skipped, failed, would_create, would_update
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    zen_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)

    run: Mapped[ApplyRun] = relationship(back_populates="items")
