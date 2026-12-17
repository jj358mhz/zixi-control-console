"""Admin routes: ZEN accounts, users, audit log."""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime, timedelta
from functools import wraps

from flask import (
    Response,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from app.admin import bp
from app.admin.forms import UserAccountsForm, UserForm, ZenAccountForm
from app.auth.passwords import hash_password
from app.crypto import decrypt, encrypt, mask
from app.models import (
    AdminEvent,
    ApplyRun,
    AuditEvent,
    User,
    WorkbookUpload,
    ZenAccount,
    db,
)
from app.zen import apply as applier
from app.zen import importer, workbook
from app.zen.client import ZenAPIError
from app.zen.sync import client_for, sync_account


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def record(category: str, action: str, summary: str, target: str | None = None) -> None:
    db.session.add(
        AdminEvent(
            actor_id=current_user.id,
            category=category,
            action=action,
            summary=summary,
            target=target,
        )
    )


def _account_or_404(account_id: int) -> ZenAccount:
    account = db.session.get(ZenAccount, account_id)
    if account is None:
        abort(404)
    return account


def _safe_next(default: str) -> str:
    nxt = request.form.get("next") or ""
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else default


# ---- ZEN accounts -------------------------------------------------------------


@bp.route("/accounts")
@admin_required
def list_accounts():
    accounts = db.session.query(ZenAccount).order_by(ZenAccount.label).all()
    previews = {a.id: mask(decrypt(a.api_key_encrypted)) for a in accounts}
    event_previews = {
        a.id: mask(decrypt(a.events_key_encrypted)) for a in accounts if a.events_key_encrypted
    }
    admin_previews = {
        a.id: mask(decrypt(a.admin_key_encrypted)) for a in accounts if a.admin_key_encrypted
    }
    active = {
        a.id: {
            k: sum(1 for o in a.objects if o.is_active and o.kind == k)
            for k in ("source", "channel", "target")
        }
        for a in accounts
    }
    return render_template(
        "admin/accounts_list.html",
        accounts=accounts,
        previews=previews,
        event_previews=event_previews,
        admin_previews=admin_previews,
        active=active,
    )


@bp.route("/accounts/new", methods=["GET", "POST"])
@admin_required
def new_account():
    form = ZenAccountForm()
    if request.method == "GET":
        form.api_base.data = current_app.config["ZEN_API_BASE"]
    if form.validate_on_submit():
        label = form.label.data.strip()
        if not form.api_key.data:
            form.api_key.errors.append("An API key is required.")
        elif db.session.query(ZenAccount).filter_by(label=label).first():
            form.label.errors.append("Another account already uses this label.")
        else:
            account = ZenAccount(
                label=label,
                api_base=form.api_base.data.strip().rstrip("/"),
                api_key_encrypted=encrypt(form.api_key.data.strip()),
                api_key_expires_on=form.api_key_expires_on.data,
                events_key_encrypted=(
                    encrypt(form.events_key.data.strip()) if form.events_key.data else None
                ),
                events_key_expires_on=form.events_key_expires_on.data,
                admin_key_encrypted=(
                    encrypt(form.admin_key.data.strip()) if form.admin_key.data else None
                ),
                admin_key_expires_on=form.admin_key_expires_on.data,
            )
            db.session.add(account)
            record("zen_account", "create", f"Added ZEN account {label}", label)
            db.session.commit()
            result = sync_account(account)
            flash(result.summary(), "success" if result.ok else "error")
            return redirect(url_for("admin.list_accounts"))
    return render_template("admin/account_form.html", form=form, mode="new", account=None)


@bp.route("/accounts/<int:account_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_account(account_id: int):
    account = _account_or_404(account_id)
    form = ZenAccountForm(obj=account)
    if form.validate_on_submit():
        label = form.label.data.strip()
        clash = db.session.query(ZenAccount).filter_by(label=label).first()
        if clash and clash.id != account.id:
            form.label.errors.append("Another account already uses this label.")
        else:
            changed = []
            if label != account.label:
                changed.append("label")
                account.label = label
            base = form.api_base.data.strip().rstrip("/")
            if base != account.api_base:
                changed.append("API base")
                account.api_base = base
            if form.api_key.data:
                changed.append("API key")
                account.api_key_encrypted = encrypt(form.api_key.data.strip())
            if form.api_key_expires_on.data != account.api_key_expires_on:
                changed.append("key expiry")
                account.api_key_expires_on = form.api_key_expires_on.data
            if form.remove_events_key.data and account.events_key_encrypted:
                changed.append("events key removed")
                account.events_key_encrypted = None
                account.events_key_expires_on = None
            elif form.events_key.data:
                changed.append("events key")
                account.events_key_encrypted = encrypt(form.events_key.data.strip())
            if (
                not form.remove_events_key.data
                and form.events_key_expires_on.data != account.events_key_expires_on
            ):
                changed.append("events key expiry")
                account.events_key_expires_on = form.events_key_expires_on.data
            if form.remove_admin_key.data and account.admin_key_encrypted:
                changed.append("admin key removed")
                account.admin_key_encrypted = None
                account.admin_key_expires_on = None
            elif form.admin_key.data:
                changed.append("admin key")
                account.admin_key_encrypted = encrypt(form.admin_key.data.strip())
            if (
                not form.remove_admin_key.data
                and form.admin_key_expires_on.data != account.admin_key_expires_on
            ):
                changed.append("admin key expiry")
                account.admin_key_expires_on = form.admin_key_expires_on.data
            record(
                "zen_account",
                "update",
                f"Updated ZEN account {label}: {', '.join(changed) or 'no changes'}",
                label,
            )
            db.session.commit()
            flash(f"Saved {label}.", "success")
            return redirect(url_for("admin.list_accounts"))
    return render_template("admin/account_form.html", form=form, mode="edit", account=account)


@bp.route("/accounts/<int:account_id>/test", methods=["POST"])
@admin_required
def test_account(account_id: int):
    account = _account_or_404(account_id)
    try:
        client_for(account).ping()
    except ZenAPIError as e:
        flash(f"{account.label}: ZEN Master refused the key — {e}", "error")
    else:
        flash(f"{account.label}: connected to ZEN Master.", "success")
    if account.admin_key_encrypted:
        try:
            client_for(account, admin=True).ping()
        except ZenAPIError as e:
            flash(f"{account.label}: ZEN Master refused the admin key — {e}", "error")
        else:
            flash(f"{account.label}: admin key works.", "success")
    if account.events_key_encrypted:
        from datetime import UTC, datetime, timedelta

        end = datetime.now(UTC)
        try:
            rows, _ = client_for(account, events=True).events(
                end - timedelta(hours=24), end, max_pages=1
            )
        except ZenAPIError as e:
            flash(f"{account.label}: ZEN Master refused the events key — {e}", "error")
        else:
            flash(
                f"{account.label}: events key works ({len(rows)} events in the last 24 hours).",
                "success",
            )
    return redirect(url_for("admin.list_accounts"))


@bp.route("/accounts/<int:account_id>/sync", methods=["POST"])
@admin_required
def sync_account_route(account_id: int):
    account = _account_or_404(account_id)
    if account.is_paused:
        flash(f"{account.label} is paused; resume it to sync.", "error")
    else:
        result = sync_account(account)
        record("sync", "sync", result.summary(), account.label)
        db.session.commit()
        flash(result.summary(), "success" if result.ok else "error")
    return redirect(_safe_next(url_for("admin.list_accounts")))


@bp.route("/accounts/sync-all", methods=["POST"])
@admin_required
def sync_all():
    accounts = db.session.query(ZenAccount).filter_by(is_paused=False).all()
    for account in accounts:
        result = sync_account(account)
        record("sync", "sync", result.summary(), account.label)
        flash(result.summary(), "success" if result.ok else "error")
    db.session.commit()
    if not accounts:
        flash("No accounts to sync.", "info")
    return redirect(_safe_next(url_for("admin.list_accounts")))


@bp.route("/accounts/<int:account_id>/pause", methods=["POST"])
@admin_required
def pause_account(account_id: int):
    account = _account_or_404(account_id)
    account.is_paused = True
    record("zen_account", "pause", f"Paused ZEN account {account.label}", account.label)
    db.session.commit()
    flash(f"Paused {account.label}.", "info")
    return redirect(url_for("admin.list_accounts"))


@bp.route("/accounts/<int:account_id>/resume", methods=["POST"])
@admin_required
def resume_account(account_id: int):
    account = _account_or_404(account_id)
    account.is_paused = False
    record("zen_account", "resume", f"Resumed ZEN account {account.label}", account.label)
    db.session.commit()
    result = sync_account(account)
    flash(f"Resumed {account.label}. {result.summary()}", "success" if result.ok else "error")
    return redirect(url_for("admin.list_accounts"))


@bp.route("/accounts/<int:account_id>/delete", methods=["POST"])
@admin_required
def delete_account(account_id: int):
    account = _account_or_404(account_id)
    label = account.label
    db.session.delete(account)
    record("zen_account", "delete", f"Deleted ZEN account {label}", label)
    db.session.commit()
    flash(f"Deleted {label}. Nothing changed in ZEN Master.", "info")
    return redirect(url_for("admin.list_accounts"))


# ---- users ------------------------------------------------------------------


@bp.route("/users")
@admin_required
def list_users():
    users = db.session.query(User).order_by(User.email).all()
    return render_template("admin/users_list.html", users=users)


@bp.route("/users/new", methods=["GET", "POST"])
@admin_required
def new_user():
    form = UserForm()
    if form.validate_on_submit():
        email = form.email.data.lower().strip()
        if not form.password.data:
            form.password.errors.append("A password is required for a new user.")
        elif db.session.query(User).filter_by(email=email).first():
            form.email.errors.append("A user with this email already exists.")
        else:
            db.session.add(
                User(
                    email=email,
                    password_hash=hash_password(form.password.data),
                    is_admin=form.is_admin.data,
                    is_active=form.is_active.data,
                )
            )
            record("user", "create", f"Created user {email}", email)
            db.session.commit()
            flash(f"Created {email}.", "success")
            return redirect(url_for("admin.list_users"))
    return render_template("admin/user_form.html", form=form, mode="new", user=None)


@bp.route("/users/<int:user_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_user(user_id: int):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    form = UserForm(obj=user)
    if form.validate_on_submit():
        email = form.email.data.lower().strip()
        clash = db.session.query(User).filter_by(email=email).first()
        if clash and clash.id != user.id:
            form.email.errors.append("A user with this email already exists.")
        elif user.id == current_user.id and (not form.is_admin.data or not form.is_active.data):
            flash("You can't remove your own admin rights or deactivate yourself.", "error")
        else:
            user.email = email
            user.is_admin = form.is_admin.data
            user.is_active = form.is_active.data
            if form.password.data:
                user.password_hash = hash_password(form.password.data)
            record("user", "update", f"Updated user {email}", email)
            db.session.commit()
            flash(f"Saved {email}.", "success")
            return redirect(url_for("admin.list_users"))
    return render_template("admin/user_form.html", form=form, mode="edit", user=user)


@bp.route("/users/<int:user_id>/accounts", methods=["GET", "POST"])
@admin_required
def user_accounts(user_id: int):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    accounts = db.session.query(ZenAccount).order_by(ZenAccount.label).all()
    form = UserAccountsForm()
    form.account_ids.choices = [(a.id, a.label) for a in accounts]
    if request.method == "GET":
        form.account_ids.data = [a.id for a in user.accounts]
    if form.validate_on_submit():
        chosen = set(form.account_ids.data or [])
        user.accounts = [a for a in accounts if a.id in chosen]
        labels = ", ".join(a.label for a in user.accounts) or "none"
        record("user", "assign_accounts", f"{user.email} can use: {labels}", user.email)
        db.session.commit()
        flash(f"Saved account access for {user.email}.", "success")
        return redirect(url_for("admin.list_users"))
    return render_template("admin/user_accounts.html", form=form, user=user)


@bp.route("/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def delete_user(user_id: int):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    if user.id == current_user.id:
        flash("You can't delete yourself.", "error")
        return redirect(url_for("admin.list_users"))
    email = user.email
    db.session.delete(user)
    record("user", "delete", f"Deleted user {email}", email)
    db.session.commit()
    flash(f"Deleted {email}.", "info")
    return redirect(url_for("admin.list_users"))


# ---- audit log ----------------------------------------------------------------


@bp.route("/audit")
@admin_required
def audit_log():
    tab = request.args.get("tab", "control")
    q = request.args.get("q", "").strip()
    if tab == "admin":
        query = db.session.query(AdminEvent)
        if q:
            like = f"%{q}%"
            query = query.filter(AdminEvent.summary.ilike(like) | AdminEvent.target.ilike(like))
        events = query.order_by(AdminEvent.timestamp.desc()).limit(500).all()
    else:
        tab = "control"
        query = db.session.query(AuditEvent)
        if q:
            like = f"%{q}%"
            query = query.filter(
                AuditEvent.object_label.ilike(like)
                | AuditEvent.action.ilike(like)
                | AuditEvent.account_label.ilike(like)
            )
        events = query.order_by(AuditEvent.timestamp.desc()).limit(500).all()
    return render_template("admin/audit_log.html", tab=tab, events=events, q=q)


# ---- workbook (issue #32) -------------------------------------------------------

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx(data: bytes, filename: str) -> Response:
    return Response(
        data,
        mimetype=XLSX,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@bp.route("/workbook")
@admin_required
def workbook_page():
    accounts = db.session.query(ZenAccount).order_by(ZenAccount.label).all()
    runs = db.session.query(ApplyRun).order_by(ApplyRun.id.desc()).limit(10).all()
    return render_template(
        "admin/workbook.html",
        accounts=accounts,
        sheets=workbook.SHEETS,
        format_version=workbook.FORMAT_VERSION,
        runs=runs,
    )


@bp.route("/workbook/template.xlsx")
@admin_required
def workbook_template():
    return _xlsx(workbook.template(), "zixi-workbook-template.xlsx")


@bp.route("/workbook/example.xlsx")
@admin_required
def workbook_example():
    return _xlsx(workbook.example(), "zixi-workbook-example.xlsx")


@bp.route("/accounts/<int:account_id>/workbook.xlsx", methods=["POST"])
@admin_required
def workbook_export(account_id: int):
    account = _account_or_404(account_id)
    try:
        data, result = workbook.export_account(client_for(account, admin=True), account.label)
    except ZenAPIError as e:
        flash(f"Export of {account.label} failed: {e}", "error")
        return redirect(url_for("admin.workbook_page"))
    record(
        "zen_account",
        "export",
        f"Exported {account.label} to a workbook: {result.paths} paths, "
        f"{result.targets} targets, "
        f"{len(result.skipped)} objects not exported",
        target=account.label,
    )
    db.session.commit()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", account.label).strip("-") or "account"
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    return _xlsx(data, f"zixi-{slug}-{day}.xlsx")


@bp.route("/workbook/plan", methods=["POST"])
@admin_required
def workbook_plan():
    """Plan an uploaded workbook against an account. Writes nothing to ZEN."""
    account = _account_or_404(request.form.get("account_id", type=int) or 0)
    upload = request.files.get("workbook")
    if upload is None or not upload.filename:
        flash("Choose a workbook to upload.", "error")
        return redirect(url_for("admin.workbook_page"))
    data = upload.read(importer.MAX_UPLOAD_BYTES + 1)
    try:
        parsed = importer.read_workbook(data)
    except importer.WorkbookError as e:
        flash(f"{upload.filename}: {e}", "error")
        return redirect(url_for("admin.workbook_page"))
    try:
        zen = importer.read_zen(client_for(account, admin=True))
    except ZenAPIError as e:
        flash(f"Couldn't read {account.label} from ZEN Master: {e}", "error")
        return redirect(url_for("admin.workbook_page"))
    plan = importer.make_plan(parsed, zen, account.label)
    counts = plan.row_counts()
    upload_row = _keep_upload(account, upload.filename, data) if _applicable(plan) else None
    record(
        "zen_account",
        "plan",
        f"Planned workbook {upload.filename[:80]} against {account.label}: "
        + ", ".join(f"{n} {a}" for a, n in counts.items() if n),
        target=account.label,
    )
    db.session.commit()
    return _plan_page(plan, account, upload.filename, upload_row)


def _applicable(plan: importer.Plan) -> bool:
    """Whether any part of the plan can be applied."""
    return any(p["ready"] for p in plan.parts())


def _plan_page(plan: importer.Plan, account: ZenAccount, filename: str, upload_row, chosen=None):
    parts = plan.parts()
    return render_template(
        "admin/workbook_plan.html",
        plan=plan,
        account=account,
        filename=filename,
        counts=plan.counts(),
        path_counts=plan.path_counts(),
        row_counts=plan.row_counts(),
        parts=parts,
        # Ticked: what the person chose last time, else every part that can be applied.
        chosen=set(chosen) if chosen else {p["name"] for p in parts if p["ready"]},
        upload=upload_row,
        fingerprint=applier.fingerprint(plan),
    )


# ---- apply -----------------------------------------------------------------------

UPLOAD_KEEP_HOURS = 24


def _keep_upload(account: ZenAccount, filename: str, data: bytes) -> WorkbookUpload:
    """Store the workbook (encrypted) for Apply and the results download; drop old ones."""
    cutoff = datetime.now(UTC) - timedelta(hours=UPLOAD_KEEP_HOURS)
    for old in db.session.query(WorkbookUpload).filter(WorkbookUpload.created_at < cutoff):
        db.session.delete(old)
    row = WorkbookUpload(
        account_id=account.id,
        user_id=current_user.id,
        filename=filename[:255],
        data_encrypted=encrypt(base64.b64encode(data).decode()),
    )
    db.session.add(row)
    db.session.flush()
    return row


def _upload_data(row: WorkbookUpload) -> bytes:
    return base64.b64decode(decrypt(row.data_encrypted))


@bp.route("/workbook/apply", methods=["POST"])
@admin_required
def workbook_apply():
    """Re-plan the stored upload against ZEN now, then apply it (or dry-run it)."""
    row = db.session.get(WorkbookUpload, request.form.get("upload_id", type=int) or 0)
    if row is None:
        flash("That upload has expired. Upload the workbook and plan it again.", "error")
        return redirect(url_for("admin.workbook_page"))
    account = row.account
    dry_run = request.form.get("dry_run") == "1"
    try:
        parsed = importer.read_workbook(_upload_data(row))
        zen = importer.read_zen(client_for(account, admin=True))
    except (importer.WorkbookError, ZenAPIError) as e:
        flash(f"Couldn't apply {row.filename}: {e}", "error")
        return redirect(url_for("admin.workbook_page"))
    plan = importer.make_plan(parsed, zen, account.label)
    chosen = request.form.getlist("parts")
    upload_row = row if _applicable(plan) else None
    if applier.fingerprint(plan) != request.form.get("fingerprint"):
        flash(
            "ZEN Master changed since you planned, so nothing was applied. "
            "Here is the plan as it stands now: check it and apply again.",
            "error",
        )
        return _plan_page(plan, account, row.filename, upload_row, chosen)
    try:
        plan = plan.select(chosen)
    except ValueError as e:
        flash(f"Nothing was applied: {e}", "error")
        return _plan_page(plan, account, row.filename, upload_row, chosen)
    total = sum(1 for p in [*plan.infra, *plan.paths] for s in p.steps if s.shared_with is None)
    run = ApplyRun(
        upload_id=row.id,
        account_id=account.id,
        user_id=current_user.id,
        user_email=current_user.email,
        filename=row.filename,
        dry_run=dry_run,
        total=total,
    )
    db.session.add(run)
    db.session.commit()
    applier.start(current_app._get_current_object(), run.id, plan)
    return redirect(url_for("admin.workbook_run", run_id=run.id))


def _run_or_404(run_id: int) -> ApplyRun:
    run = db.session.get(ApplyRun, run_id)
    if run is None:
        abort(404)
    return run


@bp.route("/workbook/runs/<int:run_id>")
@admin_required
def workbook_run(run_id: int):
    return render_template("admin/workbook_run.html", run=_run_or_404(run_id))


@bp.route("/workbook/runs/<int:run_id>/progress")
@admin_required
def workbook_run_progress(run_id: int):
    db.session.expire_all()
    return render_template("admin/_workbook_run_body.html", run=_run_or_404(run_id))


@bp.route("/workbook/runs/<int:run_id>/workbook.xlsx")
@admin_required
def workbook_run_download(run_id: int):
    """The uploaded workbook with the run's ZEN ids filled in."""
    run = _run_or_404(run_id)
    if run.upload is None or run.dry_run or run.status != "done":
        abort(404)
    stem = re.sub(r"\.xlsx$", "", run.upload.filename, flags=re.I)
    stem = re.sub(r"[^\w.\- ]", "_", stem)[:100] or "workbook"
    return _xlsx(
        applier.with_ids(_upload_data(run.upload), run.rows, run.target_rows),
        f"{stem}-with-ids.xlsx",
    )
