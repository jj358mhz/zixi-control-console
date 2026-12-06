"""Create, edit and delete ZEN Master objects; every attempt is audited.

Request bodies go into the audit log with secret fields masked.
"""

from __future__ import annotations

import json
from typing import Any

from flask import current_app

from app.models import AuditEvent, User, ZenAccount, ZenObject, db
from app.objects.service import AccessDenied, Outcome, _audit, _snippet, can_access
from app.zen.catalog import KIND_LABELS, object_path
from app.zen.client import ZenAPIError
from app.zen.forms import FormSpec, Plan, masked, masked_text
from app.zen.sync import apply_row, client_for, sync_account


def _truthy(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in {"1", "true", "yes"}
    return bool(v)


def _body_text(spec: FormSpec, body: dict[str, Any]) -> str:
    return json.dumps(masked(spec, body), sort_keys=True, ensure_ascii=False)


def _audit_new(
    user: User,
    account: ZenAccount,
    label: str,
    action: str,
    status_code: int | None,
    response: str,
    dry_run: bool,
) -> AuditEvent:
    event = AuditEvent(
        user_id=user.id,
        zen_object_id=None,
        object_label=label[:300],
        account_label=account.label,
        action=action[:50],
        status_code=status_code,
        response_snippet=_snippet(response),
        dry_run=dry_run,
    )
    db.session.add(event)
    return event


def create(
    user: User, account: ZenAccount, spec: FormSpec, plan: Plan, *, dry_run: bool
) -> tuple[Outcome, ZenObject | None]:
    """POST a new object. Commits; on success syncs and returns the new object."""
    if not can_access(user, account):
        raise AccessDenied
    name = str(plan.body.get("name") or "unnamed")
    label = f"{KIND_LABELS[spec.kind]['one']} {name} ({spec.title}, new)"
    action = f"create {spec.title}"
    sent = _body_text(spec, plan.body)
    if dry_run:
        _audit_new(user, account, label, action, None, sent, True)
        db.session.commit()
        return Outcome(True, "create", f"Dry run: would have created {name}.", dry_run=True), None
    try:
        resp = client_for(account).request("POST", spec.path, json=plan.body)
    except ZenAPIError as e:
        _audit_new(
            user,
            account,
            label,
            action,
            e.status_code,
            f"{sent}\n{masked_text(e.body or str(e))}",
            False,
        )
        db.session.commit()
        current_app.logger.warning("create %s failed: %s", spec.path, e)
        return Outcome(False, "create", str(e), status_code=e.status_code), None

    event = _audit_new(
        user, account, label, action, resp.status_code, f"{sent}\n{masked_text(resp.text)}", False
    )
    db.session.commit()
    new_id = resp.result.get("id") if isinstance(resp.result, dict) else None
    sync_account(account)
    obj = None
    if new_id is not None:
        candidates = (
            db.session.query(ZenObject)
            .filter_by(account_id=account.id, kind=spec.kind, zen_id=int(new_id))
            .all()
        )
        obj = next((o for o in candidates if o.subtype in (spec.type_key, "")), None) or (
            candidates[0] if candidates else None
        )
        if obj is not None:
            event.zen_object_id = obj.id
            db.session.commit()
    return Outcome(True, "create", f"Created {name}.", status_code=resp.status_code), obj


def edit(user: User, obj: ZenObject, spec: FormSpec, plan: Plan, *, dry_run: bool) -> Outcome:
    """PUT only the changed fields. Commits."""
    if not can_access(user, obj.account):
        raise AccessDenied
    if not plan.body:
        return Outcome(True, "edit", "Nothing changed.")
    names = ", ".join(c.label for c in plan.changes)
    action = f"edit {', '.join(plan.body)}"
    sent = _body_text(spec, plan.body)
    if dry_run:
        _audit(user, obj, action, None, sent, True)
        db.session.commit()
        return Outcome(True, "edit", f"Dry run: would have changed {names}.", dry_run=True)
    try:
        resp = client_for(obj.account).update_object(obj.kind, obj.subtype, obj.zen_id, plan.body)
    except ZenAPIError as e:
        _audit(user, obj, action, e.status_code, f"{sent}\n{masked_text(e.body or str(e))}", False)
        db.session.commit()
        return Outcome(False, "edit", str(e), status_code=e.status_code)
    if isinstance(resp.result, dict) and resp.result.get("id") is not None:
        apply_row(obj, obj.kind, resp.result)
    _audit(user, obj, action, resp.status_code, f"{sent}\n{masked_text(resp.text)}", False)
    db.session.commit()
    return Outcome(True, "edit", f"Saved: {names}.", status_code=resp.status_code)


def delete(user: User, obj: ZenObject, typed_name: str, *, dry_run: bool) -> Outcome:
    """DELETE an object. Admins only, the name typed back, termination protection honoured."""
    if not user.is_admin:
        raise AccessDenied
    if typed_name.strip() != obj.name:
        return Outcome(False, "delete", "Type the name exactly to confirm.")
    client = client_for(obj.account)
    try:
        row = client.get_object(obj.kind, obj.subtype, obj.zen_id)
    except ZenAPIError as e:
        if e.status_code != 404:
            return Outcome(
                False, "delete", f"Couldn't check it first: {e}", status_code=e.status_code
            )
        row = {}
    if _truthy(row.get("termination_protection")):
        return Outcome(
            False,
            "delete",
            "Termination protection is on in ZEN Master; turn it off there to delete this.",
        )
    if dry_run:
        _audit(user, obj, "delete", None, "", True)
        db.session.commit()
        return Outcome(True, "delete", f"Dry run: would have deleted {obj.name}.", dry_run=True)
    try:
        resp = client.request("DELETE", object_path(obj.kind, obj.subtype, obj.zen_id))
        status, text = resp.status_code, resp.text
    except ZenAPIError as e:
        if e.status_code != 404:
            _audit(user, obj, "delete", e.status_code, e.body or str(e), False)
            db.session.commit()
            return Outcome(False, "delete", str(e), status_code=e.status_code)
        status, text = 404, "already gone"
    obj.is_active = False
    _audit(user, obj, "delete", status if status != 404 else 200, text, False)
    db.session.commit()
    return Outcome(True, "delete", f"Deleted {obj.name}.", status_code=status)
