"""Actions on ZEN objects: access checks, the API call, the audit record."""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from flask import current_app
from sqlalchemy.orm import Query

from app.models import AuditEvent, User, ZenAccount, ZenObject, db
from app.timefmt import parse_iso, zen_timestamp
from app.zen import events as zen_events
from app.zen import scte35
from app.zen.catalog import ASSIGNABLE_TARGET_SUBTYPES, CHANNEL, SOURCE, TARGET
from app.zen.client import ZenAPIError
from app.zen.forms import masked_data, masked_text
from app.zen.status import SourceStatus
from app.zen.status import summarize as summarize_status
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


# Timed mutes offered in the UI: minutes → label.
MUTE_DURATIONS: dict[int, str] = {
    15: "15 minutes",
    60: "1 hour",
    240: "4 hours",
    1440: "24 hours",
}
# A longer mute is more likely a typo than a plan; mute indefinitely instead.
MAX_MUTE = timedelta(days=30)


class AccessDenied(Exception):
    pass


class BadMuteTime(ValueError):
    """A timed mute's end is missing, unreadable, past, or too far off."""


@dataclass(frozen=True)
class MuteWindow:
    until: datetime  # aware UTC
    label: str  # "for 1 hour" or "until 2026-12-05 15:30 UTC"


def mute_window(
    minutes: str | None, until: str | None, now: datetime | None = None
) -> MuteWindow | None:
    """The end of a timed mute from form values; None for an indefinite mute.

    `minutes` is one of MUTE_DURATIONS; `until` is an ISO timestamp (the
    browser sends the picked local time converted to UTC).
    """
    now = now or datetime.now(UTC)
    if minutes:
        try:
            n = int(minutes)
        except ValueError:
            raise BadMuteTime("Pick one of the listed mute times.") from None
        if n not in MUTE_DURATIONS:
            raise BadMuteTime("Pick one of the listed mute times.")
        return MuteWindow(now + timedelta(minutes=n), f"for {MUTE_DURATIONS[n]}")
    if until:
        end = parse_iso(until)
        if end is None:
            raise BadMuteTime("Couldn't read that date and time.")
        if end <= now + timedelta(minutes=1):
            raise BadMuteTime("Pick a time in the future.")
        if end - now > MAX_MUTE:
            raise BadMuteTime("Mute for 30 days at most, or mute without an end time.")
        return MuteWindow(end, f"until {end:%Y-%m-%d %H:%M} UTC")
    return None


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
    """An audit-log copy of a reply: secrets and play tokens masked, then cut short."""
    text = masked_text(text)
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


def perform_action(
    user: User,
    obj: ZenObject,
    action_name: str,
    *,
    dry_run: bool,
    window: MuteWindow | None = None,
) -> Outcome:
    """Run one ACTIONS entry against one object. Commits.

    A `window` makes a mute timed: ZEN Master unmutes the object at its end.
    """
    action = ACTIONS[action_name]
    if not can_access(user, obj.account):
        raise AccessDenied

    changes = dict(action.changes)
    audit_name = action.name
    when = ""  # " for 1 hour", " until ... UTC"
    if window is not None and action.name == "mute":
        changes["muted_until"] = zen_timestamp(window.until)
        audit_name = f"mute until {window.until:%Y-%m-%d %H:%M}Z"
        when = f" {window.label}"

    if dry_run:
        _audit(user, obj, audit_name, None, json.dumps(changes), True)
        db.session.commit()
        return Outcome(
            True, action.name, f"Dry run: would have {action.verb} it{when}.", dry_run=True
        )

    try:
        resp = client_for(obj.account).update_object(obj.kind, obj.subtype, obj.zen_id, changes)
    except ZenAPIError as e:
        _audit(user, obj, audit_name, e.status_code, e.body or str(e), False)
        db.session.commit()
        current_app.logger.warning("%s %s failed: %s", audit_name, obj, e)
        return Outcome(False, action.name, str(e), status_code=e.status_code)

    if isinstance(resp.result, dict) and resp.result.get("id") is not None:
        apply_row(obj, obj.kind, resp.result)
    else:
        _apply_changes_locally(obj, changes)
    _audit(user, obj, audit_name, resp.status_code, resp.text, False)
    db.session.commit()
    return Outcome(
        True, action.name, f"{action.verb.capitalize()}{when}.", status_code=resp.status_code
    )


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
        obj.muted_until = parse_iso(changes.get("muted_until")) if obj.muted else None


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


def raw_object(obj: ZenObject) -> dict[str, Any]:
    """The object as ZEN Master returns it now, secrets masked. Refreshes the
    console's copy on the way. Raises ZenAPIError."""
    row = client_for(obj.account).get_object(obj.kind, obj.subtype, obj.zen_id)
    apply_row(obj, obj.kind, row)
    db.session.commit()
    return masked_data(row)


def live_status(obj: ZenObject) -> SourceStatus:
    """A source's status as ZEN Master reports it now, shaped for the page.
    Refreshes the console's copy on the way. Raises ZenAPIError."""
    row = client_for(obj.account).get_object(obj.kind, obj.subtype, obj.zen_id)
    apply_row(obj, obj.kind, row)
    db.session.commit()
    return summarize_status(row)


class NoPlayLink(Exception):
    """ZEN Master gave no play link for the source."""


def play_link(user: User, obj: ZenObject, *, private: bool = False) -> str:
    """ZEN Master's signed zixi:// play link for a source, read live. Audited
    without its token. Raises NoPlayLink or ZenAPIError."""
    if obj.kind != SOURCE:
        raise NoPlayLink("Only sources have a play link.")
    row = client_for(obj.account).get_object(obj.kind, obj.subtype, obj.zen_id)
    apply_row(obj, obj.kind, row)
    url = row.get("view_url_private" if private else "view_url")
    if not isinstance(url, str) or not url.startswith("zixi://"):
        db.session.commit()
        raise NoPlayLink("ZEN Master has no play link for this source right now.")
    action = "play link (private IP)" if private else "play link"
    _audit(user, obj, action, 200, url, False)
    db.session.commit()
    return url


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

    # ZEN Master answers 200 with a result per target, some of which may have
    # failed. Read those, then re-read each target: what ZEN Master now says
    # is the channel, not what we asked for.
    refused = _assign_refusals(resp.result)
    client = client_for(channel.account)
    done: list[ZenObject] = []
    failed: list[tuple[ZenObject, str]] = []
    for t in targets:
        error = refused.get(t.zen_id)
        try:
            apply_row(t, TARGET, client.get_object(TARGET, t.subtype, t.zen_id))
            on_channel = _is_on(t, channel)
        except ZenAPIError:
            on_channel = error is None  # couldn't check; trust the reply
            if on_channel:
                rel = t.relations
                rel["channel"] = {"subtypes": ["passthrough"], "id": channel.zen_id}
                t.relations_json = json.dumps(rel)
        if on_channel:
            done.append(t)
            _audit(user, t, action, resp.status_code, resp.text, False)
        else:
            reason = error or "ZEN Master accepted the request but the target isn't on the channel."
            failed.append((t, reason))
            _audit(user, t, action, None, f"ZEN Master: {reason}\n{resp.text}", False)
    db.session.commit()

    if not failed:
        return Outcome(
            True,
            "assign",
            f"Assigned {len(done)} target(s) to {channel.name}.",
            status_code=resp.status_code,
        )
    reasons = "; ".join(f"{t.name}: {reason}" for t, reason in failed[:5])
    head = f"Assigned {len(done)} of {len(targets)} to {channel.name}." if done else "Not assigned."
    return Outcome(False, "assign", f"{head} {reasons}", status_code=resp.status_code)


def _assign_refusals(result: Any) -> dict[int, str]:
    """{target id: error} for the targets ZEN Master's assign reply says failed."""
    out: dict[int, str] = {}
    if not isinstance(result, dict):
        return out
    for rows in result.values():
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("success") is False and row.get("id") is not None:
                out[int(row["id"])] = str(row.get("error") or "refused, no reason given")
    return out


def _is_on(target: ZenObject, channel: ZenObject) -> bool:
    ref = target.relations.get("channel") or {}
    return ref.get("id") == channel.zen_id and channel.subtype in ref.get("subtypes", [])


# ---- SCTE-35 ------------------------------------------------------------------


@dataclass
class Scte35Outcome(Outcome):
    message_b64: str = ""
    summary: str = ""


def scte35_from_form(form) -> tuple[bytes, scte35.Summary]:
    """The message a SCTE-35 form asks for, built or decoded, then checked.

    Raises scte35.Scte35Error with a message for the user.
    """
    mode = form.get("mode", "cue_out")
    if mode == "raw":
        data = scte35.decode_text(form.get("raw", ""))
    elif mode in ("cue_out", "cue_in"):
        try:
            event_id = int(form.get("event_id", ""))
        except ValueError:
            raise scte35.Scte35Error("Splice event ID must be a whole number.") from None
        duration = None
        if mode == "cue_out" and form.get("duration", "").strip():
            try:
                duration = float(form["duration"])
            except ValueError:
                raise scte35.Scte35Error("Break duration must be a number of seconds.") from None
        data = scte35.splice_insert(
            event_id,
            out_of_network=mode == "cue_out",
            duration_seconds=duration,
            auto_return=form.get("auto_return") == "1",
        )
    else:
        raise scte35.Scte35Error("Pick Cue-out, Cue-in or Paste a message.")
    return data, scte35.check(data)


def send_scte35(
    user: User, obj: ZenObject, data: bytes, summary: scte35.Summary, *, dry_run: bool
) -> Scte35Outcome:
    """POST one SCTE-35 message into a source's stream. Commits."""
    if obj.kind != SOURCE:
        return Scte35Outcome(False, "scte35", "SCTE-35 goes into sources only.")
    if not can_access(user, obj.account):
        raise AccessDenied
    b64 = scte35.to_base64(data)
    what = summary.describe()
    audit_name = f"scte35 {what}"[:50]

    if dry_run:
        _audit(user, obj, audit_name, None, b64, True)
        db.session.commit()
        return Scte35Outcome(
            True,
            "scte35",
            f"Dry run: would have sent {what}.",
            dry_run=True,
            message_b64=b64,
            summary=what,
        )
    try:
        resp = client_for(obj.account).insert_scte35(obj.zen_id, b64)
    except ZenAPIError as e:
        _audit(user, obj, audit_name, e.status_code, e.body or str(e), False)
        db.session.commit()
        current_app.logger.warning("SCTE-35 into %s failed: %s", obj, e)
        return Scte35Outcome(
            False, "scte35", str(e), status_code=e.status_code, message_b64=b64, summary=what
        )
    _audit(user, obj, audit_name, resp.status_code, f"{b64}\n{resp.text}", False)
    db.session.commit()
    return Scte35Outcome(
        True,
        "scte35",
        f"Sent {what}.",
        status_code=resp.status_code,
        message_b64=b64,
        summary=what,
    )


def scte35_log(obj: ZenObject, hours: int = 6) -> list[dict[str, Any]]:
    """Messages ZEN Master logged on a source, newest first. Raises ZenAPIError."""
    end = datetime.now(UTC)
    rows = client_for(obj.account).scte35_log(obj.zen_id, end - timedelta(hours=hours), end)
    for row in rows:
        row["logged_at"] = parse_iso(row.get("created_at"))
    rows.sort(key=lambda r: r["logged_at"] or datetime.min.replace(tzinfo=UTC), reverse=True)
    return rows


# ---- events log ---------------------------------------------------------------


@dataclass
class EventLog:
    rows: list[dict[str, Any]]
    # Events ZEN Master sent, before the console kept this object's own.
    scanned: int
    # False when the page limit ran out, so older events may be missing.
    complete: bool
    # True when ZEN Master can't filter for this type and the console
    # scanned the whole account.
    scanned_account: bool


def object_events(obj: ZenObject, range_key: str) -> EventLog:
    """ZEN Master's events for one object, newest first. Raises ZenAPIError."""
    keys = zen_events.event_keys(obj.kind, obj.subtype)
    if keys is None:
        raise ZenAPIError(f"ZEN Master keeps no events for {obj.subtype_label} {obj.kind}s")
    return events_for(obj.account, keys, obj.zen_id, range_key)


def broadcaster_events(account: ZenAccount, bx_id: int, range_key: str) -> EventLog:
    """ZEN Master's events for one broadcaster, newest first. Raises ZenAPIError."""
    return events_for(account, zen_events.BROADCASTER_KEYS, bx_id, range_key)


def events_for(
    account: ZenAccount, keys: tuple[str | None, str], zen_id: int, range_key: str
) -> EventLog:
    """Events for the object `zen_id`, by its (filter parameter, object_type)."""
    param, object_type = keys
    _, span = zen_events.RANGES.get(range_key, zen_events.RANGES[zen_events.DEFAULT_RANGE])
    end = datetime.now(UTC)
    client = client_for(account, events=True)
    if param:
        rows, complete = client.events(
            end - span,
            end,
            max_pages=zen_events.MAX_PAGES_FILTERED,
            page_size=zen_events.PAGE_SIZE,
            **{param: zen_id},
        )
        mine = rows
    else:
        rows, complete = client.events(
            end - span,
            end,
            max_pages=zen_events.MAX_PAGES_SCAN,
            page_size=zen_events.PAGE_SIZE,
        )
        mine = [
            r
            for r in rows
            if r.get("object_type") == object_type and str(r.get("object_id")) == str(zen_id)
        ]
    for row in mine:
        row["at"] = parse_iso(row.get("event_date"))
    mine.sort(key=lambda r: r["at"] or datetime.min.replace(tzinfo=UTC), reverse=True)
    return EventLog(
        rows=mine[: zen_events.MAX_ROWS],
        scanned=len(rows),
        complete=complete,
        scanned_account=param is None,
    )


# ---- events across an account (Overview and the Events page) -------------------

# (account id, range key) → (EventLog, when read). Per worker, like the other caches.
_ACCOUNT_EVENTS_CACHE: dict[tuple[int, str], tuple[EventLog, float]] = {}


def account_events(account: ZenAccount, range_key: str) -> EventLog:
    """Every event in the account's window, newest first, cached for a minute.

    Raises ZenAPIError. Rows are copies, so callers may add to them.
    """
    if range_key not in zen_events.RANGES:
        range_key = zen_events.DEFAULT_RANGE
    key = (account.id, range_key)
    cached = _ACCOUNT_EVENTS_CACHE.get(key)
    if not cached or time.monotonic() - cached[1] >= zen_events.ACCOUNT_CACHE_SECONDS:
        _, span = zen_events.RANGES[range_key]
        end = datetime.now(UTC)
        rows, complete = client_for(account, events=True).events(
            end - span,
            end,
            max_pages=zen_events.MAX_PAGES_SCAN,
            page_size=zen_events.PAGE_SIZE,
        )
        for row in rows:
            row["at"] = parse_iso(row.get("event_date"))
        rows.sort(key=lambda r: r["at"] or datetime.min.replace(tzinfo=UTC), reverse=True)
        log = EventLog(rows=rows, scanned=len(rows), complete=complete, scanned_account=True)
        cached = (log, time.monotonic())
        _ACCOUNT_EVENTS_CACHE[key] = cached
    log = cached[0]
    return EventLog(
        rows=[dict(r) for r in log.rows],
        scanned=log.scanned,
        complete=log.complete,
        scanned_account=True,
    )


@dataclass
class EventObject:
    """What an event is about, for its Object column."""

    name: str
    kind_label: str
    # The console's page for it, if the console has one.
    url: str | None = None


def label_events(account: ZenAccount, rows: list[dict[str, Any]]) -> None:
    """Set row["object"] to an EventObject: the console's own object when it holds
    one, a broadcaster or cluster by its ZEN Master name, else the type and id."""
    from flask import url_for

    from app.zen import clusters as zc
    from app.zen.forms import lookup_options

    wanted = {r.get("object_type") for r in rows}
    objects: dict[tuple[str, str, int], ZenObject] = {}
    kinds = {zen_events.OBJECT_KINDS[t][0] for t in wanted if t in zen_events.OBJECT_KINDS}
    if kinds:
        q = db.session.query(ZenObject).filter(
            ZenObject.account_id == account.id, ZenObject.kind.in_(kinds)
        )
        for o in q:
            objects[(o.kind, "" if o.kind == SOURCE else o.subtype, o.zen_id)] = o

    bx: dict[int, dict[str, Any]] = {}
    clusters: dict[int, str] = {}
    client = client_for(account)
    if "broadcaster" in wanted:
        with contextlib.suppress(ZenAPIError):  # else they're named by id
            bx = {b["id"]: b for b in zc.broadcaster_rows(client, account.id) if "id" in b}
    if "cluster" in wanted:
        opts = lookup_options(client, account.id, {"clusters"}, []).get("clusters")
        if isinstance(opts, list):
            clusters = {v: label.rsplit(" (#", 1)[0] for v, label in opts}

    clusters_url = url_for("infra.clusters")
    for r in rows:
        object_type = str(r.get("object_type") or "")
        try:
            zen_id = int(r.get("object_id"))
        except (TypeError, ValueError):
            zen_id = None
        label = zen_events.OBJECT_LABELS.get(object_type, object_type.replace("_", " ").title())
        found: EventObject | None = None
        if zen_id is not None and object_type in zen_events.OBJECT_KINDS:
            kind, subtypes = zen_events.OBJECT_KINDS[object_type]
            for sub in subtypes:
                o = objects.get((kind, sub, zen_id))
                if o is not None:
                    found = EventObject(
                        name=o.name,
                        kind_label=label,
                        url=url_for("objects.detail", object_id=o.id),
                    )
                    break
        elif object_type == "broadcaster" and zen_id in bx:
            b = bx[zen_id]
            cid = b.get("broadcaster_cluster_id")
            found = EventObject(
                name=str(b.get("name") or f"#{zen_id}"),
                kind_label=label,
                url=clusters_url + (f"#cluster-{account.id}-{cid}" if cid else ""),
            )
        elif object_type == "cluster" and zen_id in clusters:
            found = EventObject(
                name=clusters[zen_id],
                kind_label=label,
                url=f"{clusters_url}#cluster-{account.id}-{zen_id}",
            )
        r["object"] = found or EventObject(
            name=f"#{zen_id}" if zen_id is not None else "—", kind_label=label
        )
