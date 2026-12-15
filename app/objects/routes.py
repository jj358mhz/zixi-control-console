"""Sources, channels and targets: list pages, detail pages, HTMX actions."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from itertools import groupby

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from app.models import ZenAccount, ZenObject, db
from app.objects.service import (
    ACTIONS,
    AccessDenied,
    BadMuteTime,
    NoPlayLink,
    Outcome,
    assign_targets_to_channel,
    can_access,
    channel_of,
    channels_using,
    live_status,
    mute_window,
    object_events,
    objects_query,
    perform_action,
    play_link,
    raw_object,
    refresh_object,
    related_index,
    scte35_from_form,
    scte35_log,
    send_scte35,
    sources_of,
    targets_of,
    visible_accounts,
)
from app.zen import events as zen_events
from app.zen import stats as zen_stats
from app.zen.catalog import CHANNEL, KIND_LABELS, SOURCE, STATUSES, TARGET
from app.zen.client import ZenAPIError
from app.zen.scte35 import Scte35Error
from app.zen.sync import client_for, sync_account, sync_if_stale

bp = Blueprint("objects", __name__)

# Thumbnail cache per worker: {object id: (content, content_type, fetched_at)}.
# Collapses repeat fetches when several viewers load the same source.
_PREVIEW_CACHE: dict[int, tuple[bytes, str, float]] = {}
_PREVIEW_TTL_SECONDS = 10

# Stats cache per worker: {(object id, range): (payload, fetched_at)}.
_STATS_CACHE: dict[tuple[int, str], tuple[dict, float]] = {}
_STATS_TTL_SECONDS = 30

_STATUS_RANK = {s: i for i, s in enumerate(STATUSES)}


def _sort_key(o: ZenObject):
    return (_STATUS_RANK.get(o.status, 99), o.name.lower(), o.zen_id)


def section_sig(objects: list[ZenObject]) -> str:
    """Changes when an object joins or leaves a section, so polls can say so."""
    ids = ",".join(str(i) for i in sorted(o.id for o in objects))
    return hashlib.md5(ids.encode()).hexdigest()[:12]


def _get_object(object_id: int) -> ZenObject:
    obj = db.session.get(ZenObject, object_id)
    if obj is None or not can_access(current_user, obj.account):
        abort(404)
    return obj


def _context_for(objects: list[ZenObject]) -> dict:
    """Everything the row templates need to resolve links between objects."""
    everything = objects_query(current_user).all()
    index = related_index(everything)
    channels = [o for o in everything if o.kind == CHANNEL]
    targets = [o for o in everything if o.kind == TARGET]
    rel: dict[int, dict] = {}
    for o in objects:
        if o.kind == SOURCE:
            rel[o.id] = {"channels": channels_using(o, channels)}
        elif o.kind == CHANNEL:
            rel[o.id] = {
                "sources": sources_of(o, index),
                "targets": targets_of(o, targets, index),
            }
        else:
            rel[o.id] = {"channel": channel_of(o, index)}
    return {"rel": rel}


def _sync_never_synced(accounts: list[ZenAccount]) -> None:
    """First visit after adding an account: fetch before rendering."""
    for account in accounts:
        if account.last_synced_at is None:
            sync_account(account)


def _list_page(kind: str):
    accounts = visible_accounts(current_user)
    _sync_never_synced(accounts)
    objects = sorted(
        objects_query(current_user, kind).all(),
        key=lambda o: (o.account.label, *_sort_key(o)),
    )
    groups = [
        (account, list(items)) for account, items in groupby(objects, key=lambda o: o.account)
    ]
    # Accounts with nothing of this kind still get a section, so the poll
    # can announce objects that appear later.
    present = {a.id for a, _ in groups}
    groups += [(a, []) for a in accounts if a.id not in present]
    groups.sort(key=lambda g: g[0].label)

    counts = {s: 0 for s in STATUSES}
    for o in objects:
        counts[o.status] = counts.get(o.status, 0) + 1

    passthrough_channels = []
    if kind == TARGET:
        passthrough_channels = sorted(
            objects_query(current_user, CHANNEL).filter(ZenObject.subtype == "passthrough"),
            key=lambda c: (c.account.label, c.name.lower()),
        )

    return render_template(
        "objects/list.html",
        kind=kind,
        groups=groups,
        sigs={a.id: section_sig(items) for a, items in groups},
        total=len(objects),
        counts=counts,
        actions=ACTIONS,
        passthrough_channels=passthrough_channels,
        query=request.args.get("q", ""),
        status_filter=request.args.get("status", ""),
        **_context_for(objects),
    )


@bp.route("/sources")
@login_required
def sources():
    return _list_page(SOURCE)


@bp.route("/channels")
@login_required
def channels():
    return _list_page(CHANNEL)


@bp.route("/targets")
@login_required
def targets():
    return _list_page(TARGET)


@bp.route("/objects/<int:object_id>")
@login_required
def detail(object_id: int):
    obj = _get_object(object_id)
    everything = objects_query(current_user).all()
    index = related_index(everything)
    channels = [o for o in everything if o.kind == CHANNEL]
    targets_all = [o for o in everything if o.kind == TARGET]

    related: list[tuple[str, list[ZenObject]]] = []
    if obj.kind == SOURCE:
        related.append(("Channels using this source", channels_using(obj, channels)))
    elif obj.kind == CHANNEL:
        related.append(("Sources", sources_of(obj, index)))
        related.append(("Targets", sorted(targets_of(obj, targets_all, index), key=_sort_key)))
    else:
        ch = channel_of(obj, index)
        related.append(("Channel", [ch] if ch else []))
        if ch is not None:
            related.append(("Channel sources", sources_of(ch, index)))

    shown = [obj] + [o for _, items in related for o in items]
    return render_template(
        "objects/detail.html",
        obj=obj,
        related=related,
        actions=ACTIONS,
        has_stats=zen_stats.has_stats(obj.kind, obj.subtype),
        has_events=zen_events.has_events(obj.kind, obj.subtype),
        scte35_event_id=secrets.randbelow(2**31 - 1) + 1,
        stats_ranges=zen_stats.RANGES,
        default_range=zen_stats.DEFAULT_RANGE,
        **_context_for(shown),
    )


# ---- HTMX endpoints -----------------------------------------------------------


def _cells_response(objects: list[ZenObject], outcomes: dict | None = None):
    return render_template(
        "objects/_oob_cells.html",
        objects=objects,
        outcomes=outcomes or {},
        actions=ACTIONS,
        **_context_for(objects),
    )


@bp.route("/objects/<int:object_id>/action", methods=["POST"])
@login_required
def action(object_id: int):
    obj = _get_object(object_id)
    name = request.form.get("action", "")
    if name not in ACTIONS:
        abort(400)
    dry_run = request.form.get("dry_run") == "1"
    window = None
    if name == "mute":
        try:
            window = mute_window(request.form.get("minutes"), request.form.get("until"))
        except BadMuteTime as e:
            return _cells_response([obj], {obj.id: Outcome(False, name, str(e))})
    try:
        outcome = perform_action(current_user, obj, name, dry_run=dry_run, window=window)
    except AccessDenied:
        abort(403)
    return _cells_response([obj], {obj.id: outcome})


@bp.route("/objects/<int:object_id>/refresh", methods=["POST"])
@login_required
def refresh(object_id: int):
    obj = _get_object(object_id)
    try:
        outcome = refresh_object(current_user, obj)
    except AccessDenied:
        abort(403)
    return _cells_response([obj], {obj.id: outcome})


@bp.route("/objects/poll/<kind>/<int:account_id>")
@login_required
def poll(kind: str, account_id: int):
    """Sync the account if it's due, then send fresh cells for its rows."""
    if kind not in KIND_LABELS:
        abort(404)
    account = db.session.get(ZenAccount, account_id)
    if account is None or not can_access(current_user, account):
        abort(404)
    sync_if_stale(account)
    objects = objects_query(current_user, kind).filter(ZenObject.account_id == account.id).all()
    changed = request.args.get("sig") not in (None, section_sig(objects))
    return render_template(
        "objects/_poll.html",
        objects=objects,
        outcomes={},
        actions=ACTIONS,
        account=account,
        kind=kind,
        changed=changed,
        **_context_for(objects),
    )


@bp.route("/objects/<int:object_id>/preview.jpg")
@login_required
def preview(object_id: int):
    obj = _get_object(object_id)
    if obj.kind != SOURCE:
        abort(404)
    cached = _PREVIEW_CACHE.get(obj.id)
    if cached and time.monotonic() - cached[2] < _PREVIEW_TTL_SECONDS:
        content, content_type = cached[0], cached[1]
    else:
        try:
            content, content_type = client_for(obj.account).source_preview(obj.zen_id)
        except ZenAPIError:
            abort(404)
        _PREVIEW_CACHE[obj.id] = (content, content_type, time.monotonic())
    resp = Response(content, mimetype=content_type)
    resp.headers["Cache-Control"] = f"private, max-age={_PREVIEW_TTL_SECONDS}"
    return resp


@bp.route("/objects/<int:object_id>/stats.json")
@login_required
def stats(object_id: int):
    """Chart data for a source or target over ?range= (1h, 6h, 24h, 7d)."""
    obj = _get_object(object_id)
    if not zen_stats.has_stats(obj.kind, obj.subtype):
        abort(404)
    range_key = request.args.get("range", zen_stats.DEFAULT_RANGE)
    if range_key not in zen_stats.RANGES:
        abort(400)
    cached = _STATS_CACHE.get((obj.id, range_key))
    if cached and time.monotonic() - cached[1] < _STATS_TTL_SECONDS:
        return jsonify(cached[0])
    start, end = zen_stats.window(range_key)
    try:
        result = client_for(obj.account).stats(obj.kind, obj.subtype, obj.zen_id, start, end)
    except ZenAPIError as e:
        return jsonify({"error": str(e), "t": [], "metrics": []}), 502
    payload = {
        **zen_stats.shape(obj.kind, obj.subtype, result),
        "from": start.timestamp(),
        "to": end.timestamp(),
    }
    _STATS_CACHE[(obj.id, range_key)] = (payload, time.monotonic())
    return jsonify(payload)


@bp.route("/objects/<int:object_id>/scte35", methods=["POST"])
@login_required
def scte35_send(object_id: int):
    """Build or check a SCTE-35 message and insert it into the source."""
    obj = _get_object(object_id)
    if obj.kind != SOURCE:
        abort(404)
    try:
        data, summary = scte35_from_form(request.form)
    except Scte35Error as e:
        return render_template(
            "objects/_scte35_result.html", outcome=Outcome(False, "scte35", str(e))
        )
    try:
        outcome = send_scte35(
            current_user, obj, data, summary, dry_run=request.form.get("dry_run") == "1"
        )
    except AccessDenied:
        abort(403)
    resp = Response(render_template("objects/_scte35_result.html", outcome=outcome))
    if outcome.ok and not outcome.dry_run:
        resp.headers["HX-Trigger"] = "scte35-sent"
    return resp


@bp.route("/objects/<int:object_id>/scte35/log")
@login_required
def scte35_log_view(object_id: int):
    """The source's SCTE-35 log for the last 6 hours (ZEN Master's limit)."""
    obj = _get_object(object_id)
    if obj.kind != SOURCE:
        abort(404)
    try:
        rows, error = scte35_log(obj)[:50], None
    except ZenAPIError as e:
        rows, error = [], str(e)
    return render_template("objects/_scte35_log.html", rows=rows, error=error)


@bp.route("/objects/<int:object_id>/events")
@login_required
def events_view(object_id: int):
    """ZEN Master's events log for one object, over a chosen window."""
    obj = _get_object(object_id)
    if not zen_events.has_events(obj.kind, obj.subtype):
        abort(404)
    range_key = request.args.get("range", zen_events.DEFAULT_RANGE)
    if range_key not in zen_events.RANGES:
        range_key = zen_events.DEFAULT_RANGE
    try:
        log, error = object_events(obj, range_key), None
    except ZenAPIError as e:
        log, error = None, str(e)
    return render_template(
        "objects/_events.html",
        obj=obj,
        log=log,
        error=error,
        range_key=range_key,
        ranges=zen_events.RANGES,
        type_labels=zen_events.TYPE_LABELS,
        type_status=zen_events.TYPE_STATUS,
        events_key=bool(obj.account.events_key_encrypted),
    )


@bp.route("/objects/<int:object_id>/status")
@login_required
def status_view(object_id: int):
    """A source's live status panel, read from ZEN Master now."""
    obj = _get_object(object_id)
    if obj.kind != "source":
        abort(404)
    try:
        st, error = live_status(obj), None
    except ZenAPIError as e:
        st, error = None, str(e)
    return render_template("objects/_status.html", obj=obj, st=st, error=error)


@bp.route("/objects/<int:object_id>/raw")
@login_required
def raw_view(object_id: int):
    """The object exactly as ZEN Master returns it now, secrets masked."""
    obj = _get_object(object_id)
    try:
        row, error = raw_object(obj), None
    except ZenAPIError as e:
        row, error = None, str(e)
    text = json.dumps(row, indent=2, sort_keys=True, ensure_ascii=False) if row else ""
    return render_template("objects/_raw.html", obj=obj, text=text, error=error)


@bp.route("/objects/<int:object_id>/play", methods=["POST"])
@login_required
def play(object_id: int):
    """A source's signed zixi:// play link, read live, as JSON for the page's
    Play and Copy buttons."""
    obj = _get_object(object_id)
    if obj.kind != SOURCE:
        abort(404)
    private = request.form.get("private") == "1"
    try:
        url = play_link(current_user, obj, private=private)
    except (NoPlayLink, ZenAPIError) as e:
        return jsonify(error=str(e)), 502
    return jsonify(url=url)


@bp.route("/targets/assign", methods=["POST"])
@login_required
def assign():
    """Assign the selected targets to a pass-through channel."""
    channel = _get_object(request.form.get("channel_id", type=int) or 0)
    ids = [int(i) for i in request.form.getlist("target_ids") if i.isdigit()]
    targets = [_get_object(i) for i in ids]
    back = request.form.get("next") or url_for("objects.targets")
    if not back.startswith("/"):
        back = url_for("objects.targets")
    if not targets:
        flash("Select at least one target.", "error")
        return redirect(back)
    try:
        outcome = assign_targets_to_channel(
            current_user, targets, channel, dry_run=request.form.get("dry_run") == "1"
        )
    except AccessDenied:
        abort(403)
    flash(outcome.message, "success" if outcome.ok else "error")
    return redirect(back)
