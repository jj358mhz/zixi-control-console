"""Read-only infrastructure pages: clusters and broadcasters, and what's inside
a source's transport stream (MUX inspect)."""

from __future__ import annotations

import json

from flask import Blueprint, abort, render_template, request
from flask_login import current_user, login_required

from app.admin.routes import admin_required
from app.models import ZenAccount, ZenObject, db
from app.objects.service import can_access, visible_accounts
from app.zen import clusters as zc
from app.zen import mux
from app.zen.catalog import SOURCE
from app.zen.client import ZenAPIError
from app.zen.forms import MASK, masked_data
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
    return render_template(
        "infra/clusters.html", sections=sections, cache=zc.CACHE_SECONDS, hidden_state=zc.HIDDEN
    )


def _masked_bx(row):
    """A broadcaster reply masked for the page: secrets, tokens, its licence and host id."""
    data = masked_data(row)
    for holder in (data, data.get("result") if isinstance(data, dict) else None):
        st = holder.get("status") if isinstance(holder, dict) else None
        if isinstance(st, dict):
            for key in ("license", "hostid"):
                if st.get(key) not in (None, ""):
                    st[key] = MASK
    return data


@bp.route("/clusters/<int:account_id>/broadcasters/<int:bx_id>/raw")
@admin_required
def broadcaster_raw(account_id: int, bx_id: int):
    """A broadcaster exactly as ZEN Master returns it, from the list and on its own,
    secrets masked: to see which fields the live replies carry."""
    account = db.session.get(ZenAccount, account_id)
    if account is None:
        abort(404)
    client = client_for(account)
    replies: list[tuple[str, str, str | None]] = []  # (label, json text, error)
    try:
        rows = zc._rows(client.get("/broadcasters"))
        row = next((r for r in rows if r.get("id") == bx_id), None)
        text = json.dumps(_masked_bx(row), indent=2, sort_keys=True) if row else ""
        replies.append(
            (
                "GET /broadcasters (its row in the list)",
                text,
                None
                if row
                else f"Broadcaster #{bx_id} isn't in the list for this account's API key.",
            )
        )
    except ZenAPIError as e:
        replies.append(("GET /broadcasters (its row in the list)", "", str(e)))
    try:
        one = client.get(f"/broadcasters/{bx_id}")
        replies.append(
            (
                f"GET /broadcasters/{bx_id}",
                json.dumps(_masked_bx(one), indent=2, sort_keys=True),
                None,
            )
        )
    except ZenAPIError as e:
        replies.append((f"GET /broadcasters/{bx_id}", "", str(e)))
    return render_template(
        "infra/broadcaster_raw.html", account=account, bx_id=bx_id, replies=replies
    )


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
