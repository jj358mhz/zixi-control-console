"""Read-only infrastructure pages: clusters and broadcasters, and what's inside
a source's transport stream (MUX inspect)."""

from __future__ import annotations

from flask import Blueprint, abort, render_template, request
from flask_login import current_user, login_required

from app.models import ZenObject, db
from app.objects.service import can_access, visible_accounts
from app.zen import clusters as zc
from app.zen import mux
from app.zen.catalog import SOURCE
from app.zen.client import ZenAPIError
from app.zen.sync import apply_row, client_for, sync_account

bp = Blueprint("infra", __name__)


def _objects(account_id: int) -> dict[tuple[str, int], ZenObject]:
    rows = (
        db.session.query(ZenObject)
        .filter(ZenObject.account_id == account_id, ZenObject.is_active.is_(True))
        .all()
    )
    return {(o.kind, o.zen_id): o for o in rows}


@bp.route("/clusters")
@login_required
def clusters():
    refresh = request.args.get("refresh") == "1"
    sections = []
    for account in visible_accounts(current_user):
        try:
            page = zc.for_account(
                client_for(account), account.id, _objects(account.id), refresh=refresh
            )
            sections.append((account, page, None))
        except ZenAPIError as e:
            sections.append((account, None, str(e)))
    return render_template("infra/clusters.html", sections=sections, cache=zc.CACHE_SECONDS)


@bp.route("/mux")
@login_required
def mux_index():
    accounts = visible_accounts(current_user)
    for account in accounts:
        if account.last_synced_at is None:
            sync_account(account)
    ids = [a.id for a in accounts]
    sources = (
        db.session.query(ZenObject)
        .filter(
            ZenObject.account_id.in_(ids),
            ZenObject.kind == SOURCE,
            ZenObject.is_active.is_(True),
        )
        .order_by(ZenObject.name)
        .all()
        if ids
        else []
    )
    by_account = {a.id: [] for a in accounts}
    for s in sources:
        by_account[s.account_id].append(s)
    selected = request.args.get("source", type=int)
    return render_template(
        "infra/mux.html", accounts=accounts, by_account=by_account, selected=selected
    )


@bp.route("/mux/<int:object_id>")
@login_required
def mux_inspect(object_id: int):
    """One source's programs and PIDs, read from ZEN Master now."""
    obj = db.session.get(ZenObject, object_id)
    if obj is None or obj.kind != SOURCE or not can_access(current_user, obj.account):
        abort(404)
    try:
        row = client_for(obj.account).get_object(obj.kind, obj.subtype, obj.zen_id)
        apply_row(obj, obj.kind, row)
        db.session.commit()
        view, error = mux.inspect(row), None
    except ZenAPIError as e:
        view, error = None, str(e)
    return render_template("infra/_programs.html", obj=obj, view=view, error=error)
