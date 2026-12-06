"""Pages for creating, editing, cloning and deleting objects.

Create and edit are two steps: the form, then a review of exactly what will
be sent (secrets masked), then Confirm. Delete is admin-only and asks for the
object's name to be typed.
"""

from __future__ import annotations

import contextlib

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.manage import service
from app.models import ZenAccount, ZenObject, db
from app.objects.service import AccessDenied, can_access, objects_query, visible_accounts
from app.zen import forms
from app.zen.catalog import KIND_LABELS, SOURCE
from app.zen.client import ZenAPIError
from app.zen.sync import client_for

bp = Blueprint("manage", __name__)

# Fields shown first on an edit form when the type has them.
COMMON_FIELDS = (
    "name", "latency", "max_bitrate", "input_id", "url", "host", "port", "target",
    "stream_id", "stream_name", "listening_port", "remote_host", "remote_port",
)  # fmt: skip


def _object(object_id: int) -> ZenObject:
    obj = db.session.get(ZenObject, object_id)
    if obj is None or not obj.is_active or not can_access(current_user, obj.account):
        abort(404)
    return obj


def _account(account_id: int | None) -> ZenAccount:
    accounts = visible_accounts(current_user)
    if not accounts:
        abort(404)
    if account_id is None:
        return accounts[0]
    account = next((a for a in accounts if a.id == account_id), None)
    if account is None:
        abort(404)
    return account


def _render_form(
    spec, account, values, *, errors=None, obj=None, clone_of=None, copied_secrets=(), status=200
):
    sources = objects_query(current_user, SOURCE).filter(ZenObject.account_id == account.id)
    lookups = forms.lookup_options(
        client_for(account),
        account.id,
        forms.lookups_needed(spec),
        sorted(sources, key=lambda s: s.name.lower()),
    )
    if spec.mode == "update":
        common = [f for n in COMMON_FIELDS for f in spec.fields if f["name"] == n]
        rest = [f for f in spec.fields if f not in common]
    else:
        common = [f for f in spec.fields if f["required"]]
        rest = [f for f in spec.fields if not f["required"]]
    return (
        render_template(
            "manage/form.html",
            spec=spec,
            account=account,
            accounts=visible_accounts(current_user),
            values=values,
            errors=errors or {},
            lookups=lookups,
            common=common,
            rest=rest,
            obj=obj,
            clone_of=clone_of,
            copied_secrets=list(copied_secrets),
            types=forms.create_types(spec.kind) if spec.mode == "create" else [],
            spec_version=forms.schemas()["spec_version"],
        ),
        status,
    )


def _replay(form) -> list[tuple[str, str]]:
    """Submitted fields to carry from the review page to Confirm."""
    skip = {"step", "csrf_token"}
    return [(k, v) for k in form for v in form.getlist(k) if k not in skip]


# ---- create -------------------------------------------------------------------------


@bp.route("/new")
@login_required
def choose():
    kind = request.args.get("kind", SOURCE)
    if kind not in KIND_LABELS:
        abort(404)
    return render_template(
        "manage/choose.html",
        kind=kind,
        kinds=KIND_LABELS,
        types=forms.create_types(kind),
        accounts=visible_accounts(current_user),
        account_id=request.args.get("account", type=int),
        clone=request.args.get("clone", type=int),
    )


@bp.route("/new/<kind>/<type_key>", methods=["GET", "POST"])
@login_required
def create(kind: str, type_key: str):
    spec = forms.create_spec(kind, type_key)
    if spec is None:
        abort(404)
    account = _account(request.values.get("account", type=int))

    if request.method == "GET":
        values = {f["name"]: forms.display_value(f, f.get("default")) for f in spec.fields}
        clone_of = None
        copied_secrets: list[str] = []
        clone_id = request.args.get("clone", type=int)
        if clone_id:
            clone_of = _object(clone_id)
            try:
                row = client_for(clone_of.account).get_object(
                    clone_of.kind, clone_of.subtype, clone_of.zen_id
                )
            except ZenAPIError as e:
                flash(f"Couldn't read {clone_of.name} to copy it: {e}", "error")
                row = {}
            if row:
                values = forms.clone_values(spec, row)
                copied_secrets = forms.secrets_set(spec, row)
            account = clone_of.account
        return _render_form(spec, account, values, clone_of=clone_of, copied_secrets=copied_secrets)

    values = forms.submitted(request.form, spec)
    try:
        plan = forms.build_body(spec, values)
    except forms.FormError as e:
        return _render_form(spec, account, values, errors=e.errors, status=422)

    dry_run = request.form.get("dry_run") == "1"
    if request.form.get("step") != "confirm":
        return render_template(
            "manage/review.html",
            spec=spec,
            account=account,
            plan=plan,
            replay=_replay(request.form),
            dry_run=dry_run,
            action_url=url_for("manage.create", kind=kind, type_key=type_key),
            heading=f"Create {spec.title} {KIND_LABELS[kind]['one'].lower()}",
        )
    try:
        outcome, obj = service.create(current_user, account, spec, plan, dry_run=dry_run)
    except AccessDenied:
        abort(403)
    flash(outcome.message, "success" if outcome.ok else "error")
    if outcome.ok and obj is not None:
        return redirect(url_for("objects.detail", object_id=obj.id))
    if outcome.ok:
        return redirect(url_for(f"objects.{kind}s"))
    return _render_form(spec, account, values, errors={"_": outcome.message}, status=502)


# ---- clone, edit, delete ------------------------------------------------------------


@bp.route("/objects/<int:object_id>/clone")
@login_required
def clone(object_id: int):
    obj = _object(object_id)
    row = {}
    with contextlib.suppress(ZenAPIError):  # no row: pick the type by hand
        row = client_for(obj.account).get_object(obj.kind, obj.subtype, obj.zen_id)
    type_key = forms.guess_create_type(obj.kind, obj.subtype, row)
    if type_key is None:
        return redirect(
            url_for("manage.choose", kind=obj.kind, account=obj.account_id, clone=obj.id)
        )
    return redirect(
        url_for(
            "manage.create",
            kind=obj.kind,
            type_key=type_key,
            account=obj.account_id,
            clone=obj.id,
        )
    )


@bp.route("/objects/<int:object_id>/edit", methods=["GET", "POST"])
@login_required
def edit(object_id: int):
    obj = _object(object_id)
    spec = forms.update_spec(obj.kind, obj.subtype)
    if spec is None:
        abort(404)
    try:
        row = client_for(obj.account).get_object(obj.kind, obj.subtype, obj.zen_id)
    except ZenAPIError as e:
        flash(f"Couldn't read {obj.name} from ZEN Master: {e}", "error")
        return redirect(url_for("objects.detail", object_id=obj.id))
    current = forms.current_values(spec, row)

    if request.method == "GET":
        return _render_form(spec, obj.account, current, obj=obj)

    values = forms.submitted(request.form, spec)
    try:
        plan = forms.build_body(spec, values, current)
    except forms.FormError as e:
        return _render_form(spec, obj.account, values, errors=e.errors, obj=obj, status=422)

    dry_run = request.form.get("dry_run") == "1"
    if request.form.get("step") != "confirm":
        return render_template(
            "manage/review.html",
            spec=spec,
            account=obj.account,
            plan=plan,
            obj=obj,
            replay=_replay(request.form),
            dry_run=dry_run,
            action_url=url_for("manage.edit", object_id=obj.id),
            heading=f"Edit {obj.name}",
        )
    try:
        outcome = service.edit(current_user, obj, spec, plan, dry_run=dry_run)
    except AccessDenied:
        abort(403)
    flash(outcome.message, "success" if outcome.ok else "error")
    if outcome.ok:
        return redirect(url_for("objects.detail", object_id=obj.id))
    return _render_form(
        spec, obj.account, values, errors={"_": outcome.message}, obj=obj, status=502
    )


@bp.route("/objects/<int:object_id>/delete", methods=["POST"])
@login_required
def delete(object_id: int):
    obj = _object(object_id)
    if not current_user.is_admin:
        abort(403)
    outcome = service.delete(
        current_user,
        obj,
        request.form.get("confirm_name", ""),
        dry_run=request.form.get("dry_run") == "1",
    )
    flash(outcome.message, "success" if outcome.ok else "error")
    if outcome.ok and not outcome.dry_run:
        return redirect(url_for(f"objects.{obj.kind}s"))
    return redirect(url_for("objects.detail", object_id=obj.id))
