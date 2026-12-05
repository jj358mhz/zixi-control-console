"""Overview, history and health check."""

from __future__ import annotations

from flask import jsonify, render_template, request
from flask_login import current_user, login_required

from app.main import bp
from app.models import AuditEvent, db
from app.objects.service import objects_query, visible_accounts
from app.zen.catalog import KINDS, PROBLEM_STATUSES, STATUSES
from app.zen.sync import sync_account, sync_if_stale


def _overview_context() -> dict:
    accounts = visible_accounts(current_user)
    objects = objects_query(current_user).all()
    # {account id: {kind: {status: n}}}
    counts: dict[int, dict[str, dict[str, int]]] = {
        a.id: {k: {s: 0 for s in STATUSES} for k in KINDS} for a in accounts
    }
    for o in objects:
        counts[o.account_id][o.kind][o.status] += 1
    problems = sorted(
        (o for o in objects if o.status in PROBLEM_STATUSES),
        key=lambda o: (o.muted, o.status != "bad", o.account.label, o.kind, o.name.lower()),
    )
    return {"accounts": accounts, "counts": counts, "problems": problems}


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
