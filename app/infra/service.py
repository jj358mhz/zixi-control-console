"""Creating and editing manual clusters; every attempt is audited, secrets masked."""

from __future__ import annotations

import json
from typing import Any

from flask import current_app

from app.manage.service import _audit_new
from app.models import User, ZenAccount, db
from app.objects.service import AccessDenied, Outcome, can_access
from app.zen import clusters as zc
from app.zen import forms
from app.zen.apply import zen_reason
from app.zen.client import ZenAPIError
from app.zen.forms import FormSpec, Plan, masked, masked_text
from app.zen.sync import client_for


def forget(account_id: int) -> None:
    """Drop cached cluster lists so the next page shows the change."""
    zc._CACHE.pop(account_id, None)
    forms._LOOKUP_CACHE.pop((account_id, "clusters"), None)


def save_cluster(
    user: User,
    account: ZenAccount,
    spec: FormSpec,
    plan: Plan,
    *,
    name: str,
    dry_run: bool,
) -> tuple[Outcome, int | None]:
    """POST a new manual cluster, or PUT the changed fields of one. Commits.

    Returns the outcome and the cluster's ZEN id (None for a dry run or a failure).
    """
    if not can_access(user, account):
        raise AccessDenied
    creating = spec.mode == "create"
    verb = "create" if creating else "edit"
    zen_id = None if creating else int(spec.path.rsplit("/", 1)[1])
    label = f"Cluster {name} (Manual, {'new' if creating else f'#{zen_id}'})"
    action = f"{verb} manual cluster"
    sent = json.dumps(masked(spec, plan.body), sort_keys=True, ensure_ascii=False)
    done = "created" if creating else "saved"
    if dry_run:
        _audit_new(user, account, label, action, None, sent, True)
        db.session.commit()
        msg = f"Dry run: would have {done} cluster {name}."
        return Outcome(True, verb, msg, dry_run=True), None
    method = "POST" if creating else "PUT"
    try:
        resp = client_for(account).request(method, spec.path, json=plan.body)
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
        current_app.logger.warning("%s %s failed: %s", method, spec.path, e)
        return Outcome(False, verb, zen_reason(e), status_code=e.status_code), None
    result: Any = resp.result
    if creating and isinstance(result, dict) and result.get("id") is not None:
        zen_id = int(result["id"])
        label = f"Cluster {name} (Manual #{zen_id})"
    _audit_new(
        user, account, label, action, resp.status_code, f"{sent}\n{masked_text(resp.text)}", False
    )
    db.session.commit()
    forget(account.id)
    msg = f"Cluster {name} {done}."
    return Outcome(True, verb, msg, status_code=resp.status_code), zen_id
