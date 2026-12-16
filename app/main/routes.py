"""Overview, history and health check."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from flask import jsonify, render_template, request, url_for
from flask_login import current_user, login_required

from app.main import bp
from app.models import AuditEvent, ZenAccount, db
from app.objects.service import (
    EventLog,
    account_events,
    label_events,
    objects_query,
    visible_accounts,
)
from app.zen import clusters as zc
from app.zen import events as zen_events
from app.zen.catalog import KINDS, PROBLEM_STATUSES, STATUSES
from app.zen.client import ZenAPIError
from app.zen.forms import lookup_options
from app.zen.sync import client_for, sync_account, sync_if_stale


def _broadcasters(account, problems: list, muted: dict) -> tuple[dict[str, int] | None, str | None]:
    """An account's broadcaster status counts (or the error), adding those in trouble
    to `problems` and the muted count to `muted`."""
    client = client_for(account)
    try:
        rows = zc.broadcaster_rows(client, account.id)
    except ZenAPIError as e:
        return None, str(e)
    muted["broadcaster"] = sum(
        1 for b in rows if zc._truthy(b.get("active_mute") or b.get("muted"))
    )
    opts = lookup_options(client, account.id, {"clusters"}, []).get("clusters")
    names = {v: label.rsplit(" (#", 1)[0] for v, label in opts} if isinstance(opts, list) else {}
    counts, trouble = zc.broadcaster_summary(rows, names)
    for t in trouble:
        cid = t["row"].get("broadcaster_cluster_id")
        problems.append(
            zc.BxProblem(
                account=account,
                name=str(t["row"].get("name") or f"#{t['row'].get('id')}"),
                status=t["status"],
                muted=t["muted"],
                alerts=t["alerts"],
                cluster=t["cluster"] or (f"cluster #{cid}" if cid else ""),
                url=url_for("infra.clusters") + (f"#cluster-{account.id}-{cid}" if cid else ""),
            )
        )
    return counts, None


def _overview_context() -> dict:
    accounts = visible_accounts(current_user)
    objects = objects_query(current_user).all()
    # {account id: {kind: {status: n}}}
    counts: dict[int, dict[str, dict[str, int]]] = {
        a.id: {k: {s: 0 for s in STATUSES} for k in KINDS} for a in accounts
    }
    # {account id: {kind: muted n}}, broadcasters included
    muted: dict[int, dict[str, int]] = {a.id: dict.fromkeys(KINDS, 0) for a in accounts}
    for o in objects:
        counts[o.account_id][o.kind][o.status] += 1
        if o.muted:
            muted[o.account_id][o.kind] += 1
    problems: list = [o for o in objects if o.status in PROBLEM_STATUSES]
    broadcasters = {a.id: _broadcasters(a, problems, muted[a.id]) for a in accounts}
    problems.sort(
        key=lambda o: (o.muted, o.status != "bad", o.account.label, o.kind, o.name.lower())
    )
    return {
        "accounts": accounts,
        "counts": counts,
        "problems": problems,
        "broadcasters": broadcasters,
        "muted": muted,
        "count_order": ["bad", "warning", "pending", "good", "disabled", "unknown"],
    }


@bp.route("/")
@login_required
def index():
    for account in visible_accounts(current_user):
        if account.last_synced_at is None:
            sync_account(account)
    return render_template("main/index.html", **_overview_context())


@bp.route("/overview/poll")
@login_required
def overview_poll():
    """Sync accounts that are due, then re-render the overview body."""
    for account in visible_accounts(current_user):
        sync_if_stale(account)
    return render_template("main/_overview.html", **_overview_context())


# ---- events across accounts ---------------------------------------------------


@dataclass
class AccountEvents:
    """One account's part of the Events page or the Overview panel."""

    account: ZenAccount
    # Its events, labelled; None when it has no events key or ZEN refused.
    log: EventLog | None = None
    error: str | None = None


def _read_events(range_key: str) -> list[AccountEvents]:
    out = []
    for account in visible_accounts(current_user):
        part = AccountEvents(account)
        if account.events_key_encrypted:
            try:
                part.log = account_events(account, range_key)
            except ZenAPIError as e:
                part.error = str(e)
        out.append(part)
    return out


def _merged(parts: list[AccountEvents], keep, limit: int) -> list[dict]:
    """The rows `keep` accepts from every account, newest first, labelled, at most `limit`."""
    rows = []
    for p in parts:
        if p.log:
            for r in p.log.rows:
                if keep(r):
                    r["account"] = p.account
                    rows.append(r)
    rows.sort(key=lambda r: r["at"] or datetime.min.replace(tzinfo=UTC), reverse=True)
    rows = rows[:limit]
    for p in parts:
        label_events(p.account, [r for r in rows if r["account"] is p.account])
    return rows


def _events_context(**extra) -> dict:
    return {
        "type_labels": zen_events.TYPE_LABELS,
        "type_status": zen_events.TYPE_STATUS,
        "ranges": zen_events.RANGES,
        **extra,
    }


@bp.route("/overview/events")
@login_required
def overview_events():
    """The Overview's Recent Events: the newest errors and warnings of the last day."""
    parts = _read_events(zen_events.DEFAULT_RANGE)
    rows = _merged(
        parts,
        lambda r: r.get("event_type") in zen_events.RECENT_TYPES,
        zen_events.RECENT_ROWS,
    )
    return render_template("main/_recent_events.html", **_events_context(parts=parts, rows=rows))


def _event_filters() -> tuple[str, str, str]:
    range_key = request.args.get("range", zen_events.DEFAULT_RANGE)
    if range_key not in zen_events.RANGES:
        range_key = zen_events.DEFAULT_RANGE
    type_key = request.args.get("type", "")
    if type_key not in zen_events.TYPE_ORDER:
        type_key = ""
    return range_key, type_key, request.args.get("q", "").strip()


@bp.route("/events")
@login_required
def events():
    """Every account's events log. The table loads after the page (see events_log)."""
    range_key, type_key, q = _event_filters()
    return render_template(
        "main/events.html",
        **_events_context(range_key=range_key, type_key=type_key, q=q, query=request.args),
    )


@bp.route("/events/log")
@login_required
def events_log():
    range_key, type_key, q = _event_filters()
    parts = _read_events(range_key)
    needle = q.lower()
    # Counts per type before the type filter, for the filter buttons.
    counts = dict.fromkeys(zen_events.TYPE_ORDER, 0)
    total = 0
    for p in parts:
        for r in p.log.rows if p.log else []:
            total += 1
            if r.get("event_type") in counts:
                counts[r["event_type"]] += 1

    if needle:
        # Object names are searched too, so every row needs its label first.
        for p in parts:
            if p.log:
                label_events(p.account, p.log.rows)

    def keep(r: dict) -> bool:
        if type_key and r.get("event_type") != type_key:
            return False
        if not needle:
            return True
        fields = [str(r.get(f) or "") for f in ("short_message", "message", "error_code")]
        return needle in " ".join([*fields, r["object"].name]).lower()

    rows = _merged(parts, keep, zen_events.MAX_PAGE_ROWS)
    return render_template(
        "main/_events_log.html",
        **_events_context(
            parts=parts,
            rows=rows,
            counts=counts,
            total=total,
            range_key=range_key,
            type_key=type_key,
            q=q,
            type_order=zen_events.TYPE_ORDER,
            max_rows=zen_events.MAX_PAGE_ROWS,
            many=len(parts) > 1,
        ),
    )


@bp.route("/history")
@login_required
def history():
    events = (
        db.session.query(AuditEvent)
        .filter_by(user_id=current_user.id)
        .order_by(AuditEvent.timestamp.desc())
        .limit(200)
        .all()
    )
    return render_template("main/history.html", events=events, q=request.args.get("q", ""))


@bp.route("/health")
def health():
    return jsonify(status="ok")
