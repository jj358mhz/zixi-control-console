"""The router page: destinations (pass-through channels) and their sources."""

from __future__ import annotations

from flask import Blueprint, abort, render_template, request
from flask_login import current_user, login_required

from app.models import ZenAccount, ZenObject, db
from app.objects.service import AccessDenied, can_access, visible_accounts
from app.router import service
from app.zen.catalog import CHANNEL, SOURCE, TARGET
from app.zen.sync import sync_account, sync_if_stale

bp = Blueprint("router", __name__)


def _channel(object_id: int) -> ZenObject:
    obj = db.session.get(ZenObject, object_id)
    if obj is None or obj.kind != CHANNEL or not can_access(current_user, obj.account):
        abort(404)
    return obj


def _row_response(channel: ZenObject, outcome=None):
    dest = service.destination(current_user, channel)
    return render_template("router/_oob_row.html", dests=[dest], outcomes={dest.id: outcome})


@bp.route("/router")
@login_required
def index():
    accounts = visible_accounts(current_user)
    for account in accounts:
        if account.last_synced_at is None:
            sync_account(account)
    dests = service.build_destinations(current_user)
    by_account = {a.id: [] for a in accounts}
    for d in dests:
        by_account.setdefault(d.channel.account_id, []).append(d)
    return render_template(
        "router/index.html",
        accounts=accounts,
        by_account=by_account,
        sources=service.sources_for(current_user),
        outcomes={},
        total=len(dests),
    )


@bp.route("/router/<int:channel_id>/take", methods=["POST"])
@login_required
def take(channel_id: int):
    channel = _channel(channel_id)
    source = db.session.get(ZenObject, request.form.get("source_id", type=int) or 0)
    if source is None or source.kind != SOURCE or not can_access(current_user, source.account):
        abort(400)
    try:
        outcome = service.take(
            current_user, channel, source, dry_run=request.form.get("dry_run") == "1"
        )
    except AccessDenied:
        abort(403)
    return _row_response(channel, outcome)


@bp.route("/router/<int:channel_id>/lock", methods=["POST"])
@login_required
def lock(channel_id: int):
    channel = _channel(channel_id)
    if request.form.get("unlock") == "1":
        outcome = service.unlock(current_user, channel)
    else:
        outcome = service.lock(current_user, channel)
    return _row_response(channel, outcome)


@bp.route("/router/poll/<int:account_id>")
@login_required
def poll(account_id: int):
    """Sync if due, then fresh tally, current source and lock cells. Presets stay put."""
    account = db.session.get(ZenAccount, account_id)
    if account is None or not can_access(current_user, account):
        abort(404)
    sync_if_stale(account)
    dests = service.build_destinations(current_user, account.id)
    return render_template("router/_oob_row.html", dests=dests, outcomes={})


# ---- by target: slicers moved between feed channels --------------------------------


def _target(object_id: int) -> ZenObject:
    obj = db.session.get(ZenObject, object_id)
    if obj is None or obj.kind != TARGET or not can_access(current_user, obj.account):
        abort(404)
    return obj


def _output_response(target: ZenObject, outcome=None):
    out = service.output(current_user, target)
    return render_template("router/_out_oob.html", outs=[out], outcomes={out.id: outcome})


@bp.route("/router/targets")
@login_required
def targets_index():
    accounts = visible_accounts(current_user)
    for account in accounts:
        if account.last_synced_at is None:
            sync_account(account)
    outs = service.build_outputs(current_user)
    by_account = {a.id: [] for a in accounts}
    for o in outs:
        by_account.setdefault(o.target.account_id, []).append(o)
    return render_template(
        "router/targets.html",
        accounts=accounts,
        by_account=by_account,
        feeds=service.feeds_for(current_user),
        outcomes={},
    )


@bp.route("/router/targets/<int:target_id>/take", methods=["POST"])
@login_required
def take_target(target_id: int):
    target = _target(target_id)
    channel = db.session.get(ZenObject, request.form.get("channel_id", type=int) or 0)
    if channel is None or channel.kind != CHANNEL or not can_access(current_user, channel.account):
        abort(400)
    try:
        outcome = service.take_output(
            current_user, target, channel, dry_run=request.form.get("dry_run") == "1"
        )
    except AccessDenied:
        abort(403)
    return _output_response(target, outcome)


@bp.route("/router/targets/<int:target_id>/lock", methods=["POST"])
@login_required
def lock_target(target_id: int):
    target = _target(target_id)
    if request.form.get("unlock") == "1":
        outcome = service.unlock(current_user, target)
    else:
        outcome = service.lock(current_user, target)
    return _output_response(target, outcome)


@bp.route("/router/targets/poll/<int:account_id>")
@login_required
def poll_targets(account_id: int):
    """Sync if due, then fresh tally, current feed and lock cells. Presets stay put."""
    account = db.session.get(ZenAccount, account_id)
    if account is None or not can_access(current_user, account):
        abort(404)
    sync_if_stale(account)
    outs = service.build_outputs(current_user, account.id)
    return render_template("router/_out_oob.html", outs=outs, outcomes={})
