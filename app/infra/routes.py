"""Infrastructure pages: clusters and broadcasters (with a create and edit form
for manual clusters), and what's inside a source's transport stream (MUX
inspect)."""

from __future__ import annotations

import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.admin.routes import admin_required
from app.infra import service
from app.manage.routes import _replay
from app.models import ZenAccount, ZenObject, db
from app.objects.service import AccessDenied, can_access, visible_accounts
from app.zen import broadcaster_config as bc
from app.zen import cluster_config as cc
from app.zen import clusters as zc
from app.zen import forms, mux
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
        "infra/raw.html", account=account, heading=f"Broadcaster #{bx_id}", replies=replies
    )


def _account_or_404(account_id: int) -> ZenAccount:
    account = db.session.get(ZenAccount, account_id)
    if account is None or not can_access(current_user, account):
        abort(404)
    return account


def _cluster_row(account: ZenAccount, cluster_id: int) -> dict:
    """GET /clusters/{id}, unwrapped. Raises ZenAPIError."""
    row = client_for(account).get(f"/clusters/{cluster_id}")
    if not isinstance(row, dict):
        raise ZenAPIError(f"Cluster #{cluster_id}: ZEN Master's reply had no cluster in it.")
    return row


def _names(client, account_id: int, key: str) -> dict[int, str]:
    """Ids to bare names from a lookup list ("ops (#3)" → "ops")."""
    opts = forms.lookup_options(client, account_id, {key}, []).get(key)
    if isinstance(opts, str):
        return {}
    return {v: label.rsplit(" (#", 1)[0] for v, label in opts}


@bp.route("/clusters/<int:account_id>/<int:cluster_id>/setup")
@login_required
def cluster_setup(account_id: int, cluster_id: int):
    """One cluster's settings, read from ZEN Master now (loaded into the Clusters page)."""
    account = _account_or_404(account_id)
    client = client_for(account)
    try:
        row = _cluster_row(account, cluster_id)
    except ZenAPIError as e:
        return render_template(
            "infra/_cluster_setup.html", sections=None, error=str(e), what="cluster"
        )
    sections = cc.setup(
        row,
        tag_names=_names(client, account.id, "tags"),
        cluster_names=_names(client, account.id, "clusters"),
    )
    return render_template(
        "infra/_cluster_setup.html", sections=sections, error=None, what="cluster"
    )


@bp.route("/clusters/<int:account_id>/broadcasters/<int:bx_id>/setup")
@login_required
def broadcaster_setup(account_id: int, bx_id: int):
    """One broadcaster's settings, read from ZEN Master now (opened from the Clusters page)."""
    account = _account_or_404(account_id)
    client = client_for(account)
    try:
        row = _bx_row(account, bx_id)
    except ZenAPIError as e:
        return render_template(
            "infra/_cluster_setup.html", sections=None, error=str(e), what="broadcaster"
        )
    sections = bc.setup(
        row,
        cluster_names=_names(client, account.id, "clusters"),
        key_names=_names(client, account.id, "ssh_keys"),
    )
    return render_template(
        "infra/_cluster_setup.html", sections=sections, error=None, what="broadcaster"
    )


@bp.route("/clusters/<int:account_id>/broadcasters/<int:bx_id>/events")
@login_required
def broadcaster_events(account_id: int, bx_id: int):
    """One broadcaster's events from ZEN Master's log (opened from the Clusters page)."""
    from types import SimpleNamespace

    from app.objects.service import broadcaster_events as read_events
    from app.zen import events as zen_events

    account = _account_or_404(account_id)
    range_key = request.args.get("range", zen_events.DEFAULT_RANGE)
    if range_key not in zen_events.RANGES:
        range_key = zen_events.DEFAULT_RANGE
    try:
        log, error = read_events(account, bx_id, range_key), None
    except ZenAPIError as e:
        log, error = None, str(e)
    link = None
    try:
        rows = zc.broadcaster_rows(client_for(account), account.id)
        link = next((b.get("object_link") for b in rows if b.get("id") == bx_id), None)
    except ZenAPIError:
        pass  # only the "open it in ZEN Master" link is lost
    bx = SimpleNamespace(
        kind="broadcaster", kind_label="Broadcaster", subtype_label="", object_link=link
    )
    return render_template(
        "objects/_events.html",
        obj=bx,
        log=log,
        error=error,
        range_key=range_key,
        ranges=zen_events.RANGES,
        type_labels=zen_events.TYPE_LABELS,
        type_status=zen_events.TYPE_STATUS,
        events_key=bool(account.events_key_encrypted),
        events_url=url_for("infra.broadcaster_events", account_id=account.id, bx_id=bx_id),
        events_target=f"#bx-events-body-{account.id}-{bx_id}",
    )


@bp.route("/clusters/<int:account_id>/<int:cluster_id>/raw")
@admin_required
def cluster_raw(account_id: int, cluster_id: int):
    """A cluster exactly as ZEN Master returns it, secrets masked."""
    account = _account_or_404(account_id)
    label = f"GET /clusters/{cluster_id}"
    try:
        text = json.dumps(masked_data(_cluster_row(account, cluster_id)), indent=2, sort_keys=True)
        replies = [(label, text, None)]
    except ZenAPIError as e:
        replies = [(label, "", str(e))]
    return render_template(
        "infra/raw.html", account=account, heading=f"Cluster #{cluster_id}", replies=replies
    )


def _cluster_form(form, account, values, *, errors=None, cluster=None, status=200):
    client = client_for(account)
    lookups = forms.lookup_options(
        client,
        account.id,
        {f["lookup"] for f in form.fields if f["lookup"]} - set(cc.STATIC_LOOKUPS),
        [],
    )
    lookups.update(cc.STATIC_LOOKUPS)
    if cluster is not None and isinstance(lookups.get("clusters"), list):
        # A cluster can't be its own alternate.
        lookups["clusters"] = [o for o in lookups["clusters"] if o[0] != cluster["id"]]
    required = [
        f for f in form.fields if f["required"] or f["name"] in ("dns_prefix", "auth_param")
    ]
    return (
        render_template(
            "infra/cluster_form.html",
            spec=form,
            account=account,
            accounts=visible_accounts(current_user),
            values=values,
            errors=errors or {},
            lookups=lookups,
            common=required,
            rest=[f for f in form.fields if f not in required],
            cluster=cluster,
        ),
        status,
    )


def _all_clusters(account: ZenAccount) -> list[dict]:
    return zc._rows(client_for(account).get("/clusters"))


def _save(form, account, values, *, cluster=None):
    """Review, then on confirm send: the POST half of create and edit."""
    current = forms.current_values(form, cluster) if cluster else None
    try:
        plan = forms.build_body(form, values, current)
    except forms.FormError as e:
        return _cluster_form(form, account, values, errors=e.errors, cluster=cluster, status=422)
    try:
        errors = cc.check(form, plan, clusters=_all_clusters(account), current=cluster)
    except ZenAPIError as e:
        errors = {"_": f"Couldn't read the cluster list to check names: {e}"}
    if errors:
        return _cluster_form(form, account, values, errors=errors, cluster=cluster, status=422)

    name = str(plan.body.get("name") or (cluster or {}).get("name") or "unnamed")
    dry_run = request.form.get("dry_run") == "1"
    action_url = (
        url_for("infra.cluster_edit", account_id=account.id, cluster_id=cluster["id"])
        if cluster
        else url_for("infra.cluster_new")
    )
    if request.form.get("step") != "confirm":
        client = client_for(account)
        cc.label_changes(
            plan, _names(client, account.id, "tags"), _names(client, account.id, "clusters")
        )
        return render_template(
            "manage/review.html",
            spec=form,
            account=account,
            plan=plan,
            replay=_replay(request.form),
            dry_run=dry_run,
            action_url=action_url,
            heading=f"Edit cluster {cluster['name']}"
            if cluster
            else f"Create manual cluster {name}",
        )
    try:
        outcome, zen_id = service.save(
            current_user, account, form, plan, name=name, dry_run=dry_run
        )
    except AccessDenied:
        abort(403)
    flash(outcome.message, "success" if outcome.ok else "error")
    if outcome.ok:
        anchor = f"#cluster-{account.id}-{zen_id}" if zen_id else f"#section-{account.id}"
        return redirect(url_for("infra.clusters", refresh=1) + anchor)
    return _cluster_form(
        form, account, values, errors={"_": outcome.message}, cluster=cluster, status=502
    )


@bp.route("/clusters/new", methods=["GET", "POST"])
@admin_required
def cluster_new():
    """Create a manual cluster: form, review, then POST /clusters/manual."""
    accounts = visible_accounts(current_user)
    if not accounts:
        abort(404)
    account_id = request.values.get("account", type=int)
    account = next((a for a in accounts if a.id == account_id), accounts[0])
    form = cc.spec("create")
    if request.method == "GET":
        return _cluster_form(form, account, cc.defaults(form))
    return _save(form, account, forms.submitted(request.form, form))


@bp.route("/clusters/<int:account_id>/<int:cluster_id>/edit", methods=["GET", "POST"])
@admin_required
def cluster_edit(account_id: int, cluster_id: int):
    """Edit a manual cluster: only changed fields are sent (PUT /clusters/manual/{id})."""
    account = _account_or_404(account_id)
    try:
        row = _cluster_row(account, cluster_id)
    except ZenAPIError as e:
        flash(f"Couldn't read cluster #{cluster_id}: {e}", "error")
        return redirect(url_for("infra.clusters"))
    if not cc.is_manual(row):
        flash("Cloud clusters are edited in ZEN Master.", "error")
        return redirect(url_for("infra.clusters"))
    form = cc.spec("update", cluster_id)
    if request.method == "GET":
        return _cluster_form(form, account, forms.current_values(form, row), cluster=row)
    return _save(form, account, forms.submitted(request.form, form), cluster=row)


def _bx_row(account: ZenAccount, bx_id: int) -> dict:
    """GET /broadcasters/{id}, unwrapped. Raises ZenAPIError."""
    row = client_for(account).get(f"/broadcasters/{bx_id}")
    if not isinstance(row, dict):
        raise ZenAPIError(f"Broadcaster #{bx_id}: ZEN Master's reply had no broadcaster in it.")
    return row


def _bx_form(form, account, cluster, values, *, errors=None, bx=None, status=200):
    lookups = forms.lookup_options(client_for(account), account.id, {"ssh_keys"}, [])
    required = [f for f in form.fields if f["required"]]
    return (
        render_template(
            "infra/broadcaster_form.html",
            spec=form,
            account=account,
            cluster=cluster,
            values=values,
            errors=errors or {},
            lookups=lookups,
            common=required,
            rest=[f for f in form.fields if f not in required],
            bx=bx,
        ),
        status,
    )


def _bx_save(form, account, cluster, values, *, bx=None):
    """Review, then on confirm send: the POST half of broadcaster create and edit."""
    current = forms.current_values(form, bx) if bx else None
    try:
        plan = forms.build_body(form, values, current)
    except forms.FormError as e:
        return _bx_form(form, account, cluster, values, errors=e.errors, bx=bx, status=422)
    try:
        rows = zc._rows(client_for(account).get("/broadcasters"))
        errors = bc.check(plan, broadcasters=rows, current=bx)
    except ZenAPIError as e:
        errors = {"_": f"Couldn't read the broadcaster list to check names: {e}"}
    if errors:
        return _bx_form(form, account, cluster, values, errors=errors, bx=bx, status=422)
    if bx is None:
        plan.body["broadcaster_cluster_id"] = cluster["id"]
        plan.changes.insert(
            1, forms.Change("broadcaster_cluster_id", "Cluster", None, cluster["id"])
        )

    name = str(plan.body.get("name") or (bx or {}).get("name") or "unnamed")
    dry_run = request.form.get("dry_run") == "1"
    action_url = (
        url_for("infra.broadcaster_edit", account_id=account.id, bx_id=bx["id"])
        if bx
        else url_for("infra.broadcaster_new", account_id=account.id, cluster_id=cluster["id"])
    )
    if request.form.get("step") != "confirm":
        keys = _names(client_for(account), account.id, "ssh_keys")
        bc.label_changes(plan, keys, cluster.get("name"))
        return render_template(
            "manage/review.html",
            spec=form,
            account=account,
            plan=plan,
            replay=_replay(request.form),
            dry_run=dry_run,
            action_url=action_url,
            heading=f"Edit broadcaster {bx['name']}"
            if bx
            else f"Add broadcaster {name} to {cluster['name']}",
        )
    try:
        outcome, _ = service.save(current_user, account, form, plan, name=name, dry_run=dry_run)
    except AccessDenied:
        abort(403)
    flash(outcome.message, "success" if outcome.ok else "error")
    if outcome.ok:
        return redirect(
            url_for("infra.clusters", refresh=1) + f"#cluster-{account.id}-{cluster['id']}"
        )
    return _bx_form(
        form, account, cluster, values, errors={"_": outcome.message}, bx=bx, status=502
    )


def _manual_cluster_or_redirect(account: ZenAccount, cluster_id: int):
    """The cluster's row, or a redirect with the reason it can't take broadcaster changes."""
    try:
        row = _cluster_row(account, cluster_id)
    except ZenAPIError as e:
        flash(f"Couldn't read cluster #{cluster_id}: {e}", "error")
        return None, redirect(url_for("infra.clusters"))
    if not cc.is_manual(row):
        flash("Broadcasters in cloud clusters are managed in ZEN Master.", "error")
        return None, redirect(url_for("infra.clusters"))
    return row, None


@bp.route("/clusters/<int:account_id>/<int:cluster_id>/broadcasters/new", methods=["GET", "POST"])
@admin_required
def broadcaster_new(account_id: int, cluster_id: int):
    """Add a broadcaster to a manual cluster: form, review, then POST /broadcasters."""
    account = _account_or_404(account_id)
    cluster, bounce = _manual_cluster_or_redirect(account, cluster_id)
    if bounce:
        return bounce
    form = bc.spec("create")
    if request.method == "GET":
        return _bx_form(form, account, cluster, bc.defaults(form))
    return _bx_save(form, account, cluster, forms.submitted(request.form, form))


@bp.route("/clusters/<int:account_id>/broadcasters/<int:bx_id>/edit", methods=["GET", "POST"])
@admin_required
def broadcaster_edit(account_id: int, bx_id: int):
    """Edit a broadcaster in a manual cluster: only changed fields are sent."""
    account = _account_or_404(account_id)
    try:
        bx = _bx_row(account, bx_id)
    except ZenAPIError as e:
        flash(f"Couldn't read broadcaster #{bx_id}: {e}", "error")
        return redirect(url_for("infra.clusters"))
    cluster, bounce = _manual_cluster_or_redirect(account, bx.get("broadcaster_cluster_id") or 0)
    if bounce:
        return bounce
    form = bc.spec("update", bx_id)
    if request.method == "GET":
        return _bx_form(form, account, cluster, forms.current_values(form, bx), bx=bx)
    return _bx_save(form, account, cluster, forms.submitted(request.form, form), bx=bx)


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
