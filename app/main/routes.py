"""Overview, history and health check."""

from __future__ import annotations

from flask import jsonify, render_template, request, url_for
from flask_login import current_user, login_required

from app.main import bp
from app.models import AuditEvent, db
from app.objects.service import objects_query, visible_accounts
from app.zen import clusters as zc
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
