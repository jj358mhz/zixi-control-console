"""Actions on ZEN objects: access checks, the API call, the audit record."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from flask import current_app
from sqlalchemy.orm import Query

from app.models import AuditEvent, User, ZenAccount, ZenObject, db
from app.zen.catalog import ASSIGNABLE_TARGET_SUBTYPES, CHANNEL, SOURCE, TARGET
from app.zen.client import ZenAPIError
from app.zen.sync import apply_row, client_for


@dataclass(frozen=True)
class Action:
    name: str
    label: str
    changes: dict[str, Any]
    # Changes what viewers see, so the UI asks first.
    confirm: bool
    verb: str  # for the confirm prompt and result line


ACTIONS: dict[str, Action] = {
    "enable": Action("enable", "Enable", {"is_enabled": True}, True, "enabled"),
    "disable": Action("disable", "Disable", {"is_enabled": False}, True, "disabled"),
    "mute": Action("mute", "Mute", {"muted": True}, False, "muted"),
    "unmute": Action("unmute", "Unmute", {"muted": False}, False, "unmuted"),
}


class AccessDenied(Exception):
    pass


@dataclass
class Outcome:
    ok: bool
    action: str
    message: str
    status_code: int | None = None
    dry_run: bool = False


# ---- access -----------------------------------------------------------------


def visible_accounts(user: User) -> list[ZenAccount]:
    """Accounts the user works with, paused ones left out, by label."""
    if user.is_admin:
        accounts = db.session.query(ZenAccount).order_by(ZenAccount.label).all()
    else:
        accounts = sorted(user.accounts, key=lambda a: a.label)
    return [a for a in accounts if not a.is_paused]


def can_access(user: User, account: ZenAccount) -> bool:
    return user.is_admin or any(a.id == account.id for a in user.accounts)


def objects_query(user: User, kind: str | None = None) -> Query:
    """Active objects in the user's unpaused accounts."""
    ids = [a.id for a in visible_accounts(user)]
    q = db.session.query(ZenObject).filter(
        ZenObject.is_active.is_(True), ZenObject.account_id.in_(ids)
    )
    if kind:
        q = q.filter(ZenObject.kind == kind)
    return q


# ---- related objects --------------------------------------------------------


def related_index(objects: list[ZenObject]) -> dict[tuple[int, str, int], list[ZenObject]]:
    """{(account_id, kind, zen_id): [objects]} for resolving links between objects."""
    index: dict[tuple[int, str, int], list[ZenObject]] = {}
    for o in objects:
        index.setdefault((o.account_id, o.kind, o.zen_id), []).append(o)
    return index


def channel_of(target: ZenObject, index) -> ZenObject | None:
    ref = target.relations.get("channel")
    if not ref:
        return None
    for o in index.get((target.account_id, CHANNEL, ref["id"]), []):
        if o.subtype in ref["subtypes"]:
            return o
    return None


def sources_of(channel: ZenObject, index) -> list[ZenObject]:
    out = []
    for zen_id in channel.relations.get("source_ids", []):
        out.extend(index.get((channel.account_id, SOURCE, zen_id), []))
    return out


def targets_of(channel: ZenObject, all_targets: list[ZenObject], index) -> list[ZenObject]:
    return [t for t in all_targets if channel_of(t, index) is channel]


def channels_using(source: ZenObject, all_channels: list[ZenObject]) -> list[ZenObject]:
    return [
        c
        for c in all_channels
        if c.account_id == source.account_id and source.zen_id in c.relations.get("source_ids", [])
    ]


# ---- actions ----------------------------------------------------------------


def _snippet(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _audit(
    user: User,
    obj: ZenObject,
    action: str,
    status_code: int | None,
    response: str,
    dry_run: bool,
) -> None:
    db.session.add(
        AuditEvent(
            user_id=user.id,
            zen_object_id=obj.id,
            object_label=f"{obj.kind_label} {obj.name} ({obj.subtype_label} #{obj.zen_id})"[:300],
            account_label=obj.account.label,
            action=action,
            status_code=status_code,
            response_snippet=_snippet(response),
            dry_run=dry_run,
        )
    )


def perform_action(user: User, obj: ZenObject, action_name: str, *, dry_run: bool) -> Outcome:
    """Run one ACTIONS entry against one object. Commits."""
    action = ACTIONS[action_name]
    if not can_access(user, obj.account):
        raise AccessDenied

    if dry_run:
        _audit(user, obj, action.name, None, json.dumps(action.changes), True)
        db.session.commit()
        return Outcome(True, action.name, f"Dry run: would have {action.verb} it.", dry_run=True)

    try:
        resp = client_for(obj.account).update_object(
            obj.kind, obj.subtype, obj.zen_id, action.changes
        )
    except ZenAPIError as e:
        _audit(user, obj, action.name, e.status_code, e.body or str(e), False)
        db.session.commit()
        current_app.logger.warning("%s %s failed: %s", action.name, obj, e)
        return Outcome(False, action.name, str(e), status_code=e.status_code)

    if isinstance(resp.result, dict) and resp.result.get("id") is not None:
        apply_row(obj, obj.kind, resp.result)
    else:
        _apply_changes_locally(obj, action.changes)
    _audit(user, obj, action.name, resp.status_code, resp.text, False)
    db.session.commit()
    return Outcome(True, action.name, f"{action.verb.capitalize()}.", status_code=resp.status_code)


def _apply_changes_locally(obj: ZenObject, changes: dict[str, Any]) -> None:
    """Reflect a change when ZEN Master didn't send the object back."""
    if "is_enabled" in changes:
        obj.is_enabled = bool(changes["is_enabled"])
        if not obj.is_enabled:
            obj.status = "disabled"
        elif obj.status == "disabled":
            obj.status = "pending"
    if "muted" in changes:
        obj.muted = bool(changes["muted"])


def refresh_object(user: User, obj: ZenObject) -> Outcome:
    """Re-read one object from ZEN Master. Commits."""
    if not can_access(user, obj.account):
        raise AccessDenied
    try:
        row = client_for(obj.account).get_object(obj.kind, obj.subtype, obj.zen_id)
    except ZenAPIError as e:
        if e.status_code == 404:
            obj.is_active = False
            db.session.commit()
            return Outcome(False, "refresh", "No longer in ZEN Master.", status_code=404)
        return Outcome(False, "refresh", str(e), status_code=e.status_code)
    apply_row(obj, obj.kind, row)
    db.session.commit()
    return Outcome(True, "refresh", "Refreshed.", status_code=200)


def assign_targets_to_channel(
    user: User, targets: list[ZenObject], channel: ZenObject, *, dry_run: bool
) -> Outcome:
    """Move targets to a pass-through channel in one call. Commits.

    All targets and the channel must be in the same account.
    """
    if channel.kind != CHANNEL or channel.subtype != "passthrough":
        return Outcome(False, "assign", "Targets can only be assigned to a Pass-Through channel.")
    if not can_access(user, channel.account):
        raise AccessDenied
    bad = [t for t in targets if t.kind != TARGET or t.subtype not in ASSIGNABLE_TARGET_SUBTYPES]
    if bad:
        names = ", ".join(t.name for t in bad[:5])
        return Outcome(False, "assign", f"These targets can't be assigned to a channel: {names}")
    if any(t.account_id != channel.account_id for t in targets):
        return Outcome(False, "assign", "Targets and channel must be in the same ZEN account.")

    by_subtype: dict[str, list[int]] = {}
    for t in targets:
        by_subtype.setdefault(t.subtype, []).append(t.zen_id)
    action = f"assign → {channel.name}"[:50]

    if dry_run:
        for t in targets:
            _audit(user, t, action, None, json.dumps({"channel": channel.zen_id}), True)
        db.session.commit()
        return Outcome(
            True,
            "assign",
            f"Dry run: would have assigned {len(targets)} target(s) to {channel.name}.",
            dry_run=True,
        )

    try:
        resp = client_for(channel.account).assign_targets(channel.zen_id, by_subtype)
    except ZenAPIError as e:
        for t in targets:
            _audit(user, t, action, e.status_code, e.body or str(e), False)
        db.session.commit()
        return Outcome(False, "assign", str(e), status_code=e.status_code)

    for t in targets:
        rel = t.relations
        rel["channel"] = {"subtypes": ["passthrough"], "id": channel.zen_id}
        t.relations_json = json.dumps(rel)
        _audit(user, t, action, resp.status_code, resp.text, False)
    db.session.commit()
    return Outcome(
        True,
        "assign",
        f"Assigned {len(targets)} target(s) to {channel.name}.",
        status_code=resp.status_code,
    )
