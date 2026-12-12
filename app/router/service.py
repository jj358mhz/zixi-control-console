"""The router, two ways.

By channel: sources are inputs, pass-through channels are destinations. A
take sets which source feeds a channel (PUT /channels/passthrough/{id} with
one primary source); the channel's targets stay put.

By target (one channel per feed, as Zixi recommends): each feed has its own
pass-through channel, named after it, and targets such as slicers are the
outputs. A take moves a target to a feed's channel
(PUT /targets/assignToChannel); the channels' sources stay put.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from flask import current_app

from app.models import RouteLock, User, ZenObject, db
from app.objects.service import (
    AccessDenied,
    Outcome,
    _audit,
    assign_targets_to_channel,
    can_access,
    channel_of,
    objects_query,
    related_index,
    sources_of,
    targets_of,
)
from app.zen.catalog import ASSIGNABLE_TARGET_SUBTYPES, CHANNEL, SOURCE, TARGET
from app.zen.client import ZenAPIError
from app.zen.sync import apply_row, client_for

ROUTABLE_SUBTYPE = "passthrough"


@dataclass
class Destination:
    channel: ZenObject
    source: ZenObject | None  # what's on air now
    source_count: int
    targets: list[ZenObject]
    lock: RouteLock | None

    @property
    def id(self) -> int:
        return self.channel.id

    @property
    def label(self) -> str:
        """The fixed outputs this destination feeds, e.g. 'csl-3, csl-3-backup'."""
        return ", ".join(t.name for t in self.targets)

    @property
    def multi_source(self) -> bool:
        """Several sources (primary + backups): left to ZEN Master, a take would drop them."""
        return self.source_count > 1

    @property
    def on_air(self) -> bool:
        return self.channel.is_enabled and self.channel.status in ("good", "warning")


def _locks(object_ids: list[int]) -> dict[int, RouteLock]:
    """Locks by console object id: a channel's (by channel) or a target's (by target)."""
    if not object_ids:
        return {}
    rows = db.session.query(RouteLock).filter(RouteLock.channel_id.in_(object_ids))
    return {lock.channel_id: lock for lock in rows}


def build_destinations(user: User, account_id: int | None = None) -> list[Destination]:
    """Every routable destination the user can see, by account then name."""
    everything = objects_query(user).all()
    if account_id is not None:
        everything = [o for o in everything if o.account_id == account_id]
    index = related_index(everything)
    targets = [o for o in everything if o.kind == TARGET]
    channels = sorted(
        (o for o in everything if o.kind == CHANNEL and o.subtype == ROUTABLE_SUBTYPE),
        key=lambda c: (c.account.label, c.name.lower()),
    )
    locks = _locks([c.id for c in channels])
    out = []
    for c in channels:
        rel = c.relations
        primary = rel.get("primary_source_id")
        source = None
        if primary is not None:
            found = index.get((c.account_id, SOURCE, primary), [])
            source = found[0] if found else None
        out.append(
            Destination(
                channel=c,
                source=source,
                source_count=len(rel.get("source_ids", [])),
                targets=sorted(targets_of(c, targets, index), key=lambda t: t.name.lower()),
                lock=locks.get(c.id),
            )
        )
    return out


def sources_for(user: User) -> dict[int, list[ZenObject]]:
    """Router inputs by account id, by name."""
    by_account: dict[int, list[ZenObject]] = {}
    for s in sorted(objects_query(user, SOURCE).all(), key=lambda s: s.name.lower()):
        by_account.setdefault(s.account_id, []).append(s)
    return by_account


def destination(user: User, channel: ZenObject) -> Destination:
    return next(d for d in build_destinations(user, channel.account_id) if d.id == channel.id)


# ---- take -------------------------------------------------------------------------


def take(user: User, channel: ZenObject, source: ZenObject, *, dry_run: bool) -> Outcome:
    """Route a source to a pass-through channel. Commits."""
    if not can_access(user, channel.account):
        raise AccessDenied
    if channel.kind != CHANNEL or channel.subtype != ROUTABLE_SUBTYPE:
        return Outcome(False, "take", "Only pass-through channels can be routed.")
    if source.kind != SOURCE or not source.is_active or source.account_id != channel.account_id:
        return Outcome(False, "take", "Pick a source from the same ZEN account.")
    dest = destination(user, channel)
    if dest.lock is not None:
        return Outcome(False, "take", f"Locked by {dest.lock.user_email}.")
    if dest.multi_source:
        return Outcome(False, "take", "This channel has several sources; change it in ZEN Master.")
    if dest.source is not None and dest.source.id == source.id:
        return Outcome(True, "take", f"Already on {source.name}.")

    action = f"route {channel.name} ← {source.name}"[:50]
    changes = {"sources": [{"source_id": source.zen_id, "primary": True}]}
    if dry_run:
        _audit(user, channel, action, None, json.dumps(changes), True)
        db.session.commit()
        return Outcome(True, "take", f"Dry run: would have routed {source.name}.", dry_run=True)

    try:
        resp = client_for(channel.account).update_object(
            CHANNEL, ROUTABLE_SUBTYPE, channel.zen_id, changes
        )
    except ZenAPIError as e:
        _audit(user, channel, action, e.status_code, e.body or str(e), False)
        db.session.commit()
        current_app.logger.warning("take %s ← %s failed: %s", channel, source, e)
        return Outcome(False, "take", str(e), status_code=e.status_code)

    if isinstance(resp.result, dict) and resp.result.get("id") is not None:
        apply_row(channel, CHANNEL, resp.result)
    else:
        rel = channel.relations
        rel["source_ids"] = [source.zen_id]
        rel["primary_source_id"] = source.zen_id
        channel.relations_json = json.dumps(rel)
    _audit(user, channel, action, resp.status_code, resp.text, False)
    db.session.commit()

    # Trust what ZEN Master says the channel is on now, not what we asked for.
    now_on = channel.relations.get("primary_source_id")
    if now_on != source.zen_id:
        return Outcome(
            False,
            "take",
            f"ZEN Master answered, but the channel shows source #{now_on}. Check it in ZEN Master.",
            status_code=resp.status_code,
        )
    return Outcome(True, "take", f"Routed {source.name}.", status_code=resp.status_code)


# ---- locks ------------------------------------------------------------------------


def lock(user: User, channel: ZenObject) -> Outcome:
    if not can_access(user, channel.account):
        raise AccessDenied
    if db.session.query(RouteLock).filter_by(channel_id=channel.id).first():
        return Outcome(False, "lock", "Already locked.")
    db.session.add(RouteLock(channel_id=channel.id, user_id=user.id, user_email=user.email))
    _audit(user, channel, "route lock", None, "", False)
    db.session.commit()
    return Outcome(True, "lock", "Locked.")


def unlock(user: User, channel: ZenObject) -> Outcome:
    if not can_access(user, channel.account):
        raise AccessDenied
    existing = db.session.query(RouteLock).filter_by(channel_id=channel.id).first()
    if existing is None:
        return Outcome(True, "unlock", "Not locked.")
    if not user.is_admin and existing.user_id != user.id:
        return Outcome(False, "unlock", f"Only {existing.user_email} or an admin can unlock.")
    db.session.delete(existing)
    _audit(user, channel, "route unlock", None, "", False)
    db.session.commit()
    return Outcome(True, "unlock", "Unlocked.")


# ---- by target: outputs moved between feed channels --------------------------------


@dataclass
class Output:
    target: ZenObject
    channel: ZenObject | None  # the feed it's on now
    source: ZenObject | None  # that channel's primary source
    lock: RouteLock | None

    @property
    def id(self) -> int:
        return self.target.id

    @property
    def on_air(self) -> bool:
        return self.target.is_enabled and self.target.status in ("good", "warning")


@dataclass
class Feed:
    channel: ZenObject
    source: ZenObject | None

    @property
    def label(self) -> str:
        return f"{self.channel.name} ← {self.source.name}" if self.source else self.channel.name


def _primary(channel: ZenObject, index) -> ZenObject | None:
    primary = channel.relations.get("primary_source_id")
    found = index.get((channel.account_id, SOURCE, primary), []) if primary is not None else []
    return found[0] if found else (sources_of(channel, index) or [None])[0]


def build_outputs(user: User, account_id: int | None = None) -> list[Output]:
    """Every target that can move between pass-through channels, by account then name."""
    everything = objects_query(user).all()
    if account_id is not None:
        everything = [o for o in everything if o.account_id == account_id]
    index = related_index(everything)
    targets = sorted(
        (o for o in everything if o.kind == TARGET and o.subtype in ASSIGNABLE_TARGET_SUBTYPES),
        key=lambda t: (t.account.label, t.name.lower()),
    )
    locks = _locks([t.id for t in targets])
    out = []
    for t in targets:
        ch = channel_of(t, index)
        if ch is not None and ch.subtype != ROUTABLE_SUBTYPE:
            continue  # on an adaptive or other channel: not this router's business
        out.append(Output(t, ch, _primary(ch, index) if ch else None, locks.get(t.id)))
    return out


def feeds_for(user: User) -> dict[int, list[Feed]]:
    """Router inputs by account id: pass-through channels with their source, by name."""
    everything = objects_query(user).all()
    index = related_index(everything)
    by_account: dict[int, list[Feed]] = {}
    channels = (o for o in everything if o.kind == CHANNEL and o.subtype == ROUTABLE_SUBTYPE)
    for c in sorted(channels, key=lambda c: c.name.lower()):
        by_account.setdefault(c.account_id, []).append(Feed(c, _primary(c, index)))
    return by_account


def output(user: User, target: ZenObject) -> Output:
    return next(o for o in build_outputs(user, target.account_id) if o.id == target.id)


def take_output(user: User, target: ZenObject, channel: ZenObject, *, dry_run: bool) -> Outcome:
    """Move a target to a feed's pass-through channel. Commits."""
    if not can_access(user, target.account):
        raise AccessDenied
    if target.kind != TARGET or target.subtype not in ASSIGNABLE_TARGET_SUBTYPES:
        return Outcome(False, "take", "This target can't be moved between channels.")
    if (
        channel.kind != CHANNEL
        or channel.subtype != ROUTABLE_SUBTYPE
        or not channel.is_active
        or channel.account_id != target.account_id
    ):
        return Outcome(False, "take", "Pick a pass-through channel from the same ZEN account.")
    out = output(user, target)
    if out.lock is not None:
        return Outcome(False, "take", f"Locked by {out.lock.user_email}.")
    if out.channel is not None and out.channel.id == channel.id:
        return Outcome(True, "take", f"Already on {channel.name}.")
    result = assign_targets_to_channel(user, [target], channel, dry_run=dry_run)
    if result.ok and not result.dry_run:
        return Outcome(True, "take", f"On {channel.name}.", status_code=result.status_code)
    return Outcome(
        result.ok, "take", result.message, status_code=result.status_code, dry_run=result.dry_run
    )
