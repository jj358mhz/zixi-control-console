"""Apply a workbook plan to ZEN Master (issue #32).

Runs the plan's steps in dependency order: new tags, clusters and
broadcasters first, then every source, then every channel
(pointing at its source's id, new or existing), then every target (pointing
at its channel's id). Each phase runs a few requests at a time. A step whose
source or channel failed is skipped, and the rest carry on; running the same
workbook again picks up where it stopped, since what now exists plans as
unchanged.

Never deletes, never clears a field (bodies only carry what the workbook
gives), and an update sends only the fields ZEN Master's update endpoint takes.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from app.zen.client import ZenAPIError
from app.zen.forms import masked_text
from app.zen.importer import CREATE, ERROR, KINDS, UNCHANGED, UPDATE, Plan, Step

WORKERS = 4
PATH_KINDS = ("source", "channel", "target")

# Outcomes, as stored on ApplyItem.
CREATED, UPDATED, SAME, SKIPPED, FAILED = "created", "updated", "unchanged", "skipped", "failed"
WOULD_CREATE, WOULD_UPDATE = "would_create", "would_update"

_SCHEMAS = Path(__file__).with_name("form_schemas.json")
_UPDATE_SCHEMA = {"source": "source", "channel": "channel:passthrough", "target": "target:srt"}


# PUT /tags/{id}, /clusters/manual/{id} and /broadcasters/{id} (no form schema for these).
_INFRA_UPDATE = {
    "tag": frozenset({"name", "vip"}),
    "cluster": frozenset(
        {
            "name",
            "resource_tag_ids",
            "auth_mode",
            "auth_param",
            "dtls",
            "http_streaming_port",
            "configure_scte_reports",
            "alerting_profile_id",
        }
    ),
    "broadcaster": frozenset(
        {
            "name",
            "is_backup",
            "api_user",
            "api_password",
            "remote_access_key_id",
            "private_ip",
            "streaming_ip",
        }
    ),
}


@cache
def _update_fields(kind: str) -> frozenset[str]:
    if kind in _INFRA_UPDATE:
        return _INFRA_UPDATE[kind]
    spec = json.loads(_SCHEMAS.read_text())["update"][_UPDATE_SCHEMA[kind]]
    return frozenset(f["name"] for f in spec["fields"])


def zen_reason(err: ZenAPIError) -> str:
    """ZEN Master's own words for a refused request: its error and each schema issue."""
    try:
        reply = json.loads(err.body or "")
    except ValueError:
        return str(err)
    if not isinstance(reply, dict):
        return str(err)
    bits = [str(reply.get("error") or reply.get("message") or "")]
    for issue in reply.get("schemaIssues") or []:
        if isinstance(issue, dict) and issue.get("message"):
            where = ".".join(str(p) for p in issue.get("path") or [] if p != "body")
            bits.append(f"{where}: {issue['message']}" if where else str(issue["message"]))
    text = "; ".join(b for b in bits if b)
    code = f" (HTTP {err.status_code})" if err.status_code else ""
    return masked_text(text) + code if text else str(err)


def create_path(step: Step) -> str:
    if step.kind == "tag":
        return "/tags"
    if step.kind == "cluster":
        return "/clusters/aws" if step.subtype == "aws" else "/clusters/manual"
    if step.kind == "broadcaster":
        return "/broadcasters"
    if step.kind == "channel":
        return "/channels/passthrough"
    if step.kind == "target":
        return "/targets/srt"
    proto, mode = step.body.get("protocol"), step.body.get("srt_mode")
    if proto == "demux":
        return "/sources/demux"
    if proto in ("udp", "rtp"):
        return "/sources/udpRtp"
    if proto == "zixi_pull":
        return "/sources/broadcasterPull"
    if proto == "zixi_push":
        return "/sources/broadcasterPush"
    return "/sources/srtPushListener" if mode == "push" else "/sources/srtPullCaller"


def update_path(step: Step) -> str:
    return {
        "tag": f"/tags/{step.zen_id}",
        "cluster": f"/clusters/manual/{step.zen_id}",
        "broadcaster": f"/broadcasters/{step.zen_id}",
        "source": f"/sources/{step.zen_id}",
        "channel": f"/channels/passthrough/{step.zen_id}",
        "target": f"/targets/srt/{step.zen_id}",
    }[step.kind]


@dataclass
class Result:
    kind: str
    name: str
    row: int | None
    outcome: str
    zen_id: int | None = None
    message: str | None = None


@dataclass
class Outcome:
    results: list[Result] = field(default_factory=list)
    rows: dict[int, list[int | None]] = field(default_factory=dict)  # Paths row → 3 ids
    targets: dict[int, int | None] = field(default_factory=dict)  # Targets row → its id

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.results:
            out[r.outcome] = out.get(r.outcome, 0) + 1
        return out


def _unique_steps(plan: Plan):
    """Each object once (its first row), with what it depends on, by kind."""
    steps: dict[str, dict[str, tuple[Step, int]]] = {k: {} for k in KINDS}
    needs: dict[tuple[str, str], tuple[str, str]] = {}
    for p in plan.infra:
        for s in p.steps:
            steps[s.kind].setdefault(s.name, (s, p.row))
            if s.kind == "broadcaster" and s.body.get("broadcaster_cluster_id") is None:
                needs[("broadcaster", s.name)] = ("cluster", p.cluster)
    for p in plan.paths:
        by_kind = {s.kind: s for s in p.steps}
        for s in p.steps:
            if s.shared_with is None and s.name not in steps[s.kind]:
                steps[s.kind][s.name] = (s, p.row)
        if "channel" in by_kind:
            needs[("channel", by_kind["channel"].name)] = ("source", by_kind["source"].name)
        if "target" in by_kind and "channel" in by_kind:
            needs[("target", by_kind["target"].name)] = ("channel", by_kind["channel"].name)
    # A demux source waits for its MPTS source only when the sheet plans that one too;
    # otherwise the plan already holds its ZEN id.
    for name, (s, _) in steps["source"].items():
        if s.after is not None and s.after in steps["source"]:
            needs[("source", name)] = ("source", s.after)
    # A Targets-sheet target starting on a channel this workbook creates waits for it.
    for name, (s, _) in steps["target"].items():
        if s.after is not None:
            needs[("target", name)] = ("channel", s.after)
    return steps, needs


def _why(dep: tuple[str, str], steps: dict[str, dict[str, tuple[Step, int]]]) -> str:
    """Why a step was skipped: what it needs failed, or isn't in this apply at all
    (its part wasn't chosen, or its row has errors)."""
    if dep[1] in steps.get(dep[0], {}):
        return f"its {dep[0]} {dep[1]} failed"
    return f"its {dep[0]} {dep[1]} isn't in this apply"


def _new_tags(step: Step, plan: Plan) -> list[str]:
    """Names of the tags this workbook creates that `step` carries."""
    ids = step.body.get("resource_tag_ids") or []
    return [plan.new_tags[i] for i in ids if i in plan.new_tags]


def _body(
    step: Step, dep_id: int | None, tag_ids: dict[int, int | None] | None = None
) -> dict[str, Any]:
    """The request body. `tag_ids` maps each placeholder id the plan gave a new tag
    (negative) to the tag's real id, None in a dry run."""
    body = dict(step.body)
    if isinstance(body.get("resource_tag_ids"), list):
        real = [(tag_ids or {}).get(i) if i < 0 else i for i in body["resource_tag_ids"]]
        body["resource_tag_ids"] = sorted({i for i in real if i is not None})
    if step.kind == "broadcaster" and dep_id is not None:
        body["broadcaster_cluster_id"] = dep_id
    if (
        step.kind == "source"
        and step.after is not None
        and dep_id is not None
        and body.get("protocol") == "demux"
    ):
        body["source_id"] = dep_id  # the MPTS source, new or existing
    if step.kind == "channel":
        body["sources"] = [{"source_id": dep_id, "primary": True}]
    elif step.kind == "target" and dep_id is not None:
        body["passthrough_channel_id"] = dep_id
    if step.kind == "source" and body.get("protocol") == "zixi_push":
        del body["protocol"]  # only routes the request; /sources/broadcasterPush has none
    if step.action == UPDATE:
        allowed = _update_fields(step.kind)
        body = {k: v for k, v in body.items() if k in allowed}
    return {k: v for k, v in body.items() if v is not None}


def run(
    plan: Plan,
    new_client: Callable[[], Any],
    *,
    dry_run: bool,
    audit: Callable[[Result, str, int | None, str], None] | None = None,
    progress: Callable[[Result], None] | None = None,
) -> Outcome:
    """Apply `plan`. `new_client()` gives a ZenClient per worker thread.

    `audit(result, action, status_code, text)` records each request sent;
    `progress(result)` hears about each object as it finishes. Both are
    called from this thread, not the workers.
    """
    if not plan.ok:
        raise ValueError("The plan has errors; fix them and plan again.")
    steps, needs = _unique_steps(plan)
    ids: dict[tuple[str, str], int | None] = {}
    good: set[tuple[str, str]] = set()  # done, or would be in a dry run
    out = Outcome()

    def finish(r: Result, action: str = "", status: int | None = None, text: str = "") -> None:
        out.results.append(r)
        if r.outcome not in (SKIPPED, FAILED):
            good.add((r.kind, r.name))
            ids[(r.kind, r.name)] = r.zen_id
        if audit and action:
            audit(r, action, status, text)
        if progress:
            progress(r)

    local = threading.local()  # one client (and HTTP session) per worker thread

    def call(step: Step, body: dict[str, Any]):
        client = getattr(local, "client", None)
        if client is None:
            client = local.client = new_client()
        try:
            if step.action == CREATE:
                return client.request("POST", create_path(step), json=body), None
            return client.request("PUT", update_path(step), json=body), None
        except ZenAPIError as e:
            return None, e

    # Demux sources wait for every other source: their MPTS source's id is needed.
    waves = [
        (
            kind,
            {
                n: v
                for n, v in steps[kind].items()
                if kind != "source" or (v[0].after is not None) == later
            },
        )
        for kind in KINDS
        for later in ((False, True) if kind == "source" else (False,))
    ]
    for kind, wave in waves:
        work = []
        for name, (step, row) in wave.items():
            dep = needs.get((kind, name))
            if step.action == ERROR:  # plan.ok rules this out; belt and braces
                finish(Result(kind, name, row, FAILED, message="; ".join(step.messages)))
                continue
            if dep is not None and dep not in good:
                finish(Result(kind, name, row, SKIPPED, message=_why(dep, steps)))
                continue
            failed = [t for t in _new_tags(step, plan) if ("tag", t) not in good]
            if failed:
                finish(Result(kind, name, row, SKIPPED, message=_why(("tag", failed[0]), steps)))
                continue
            if step.action == UNCHANGED:
                finish(Result(kind, name, row, SAME, step.zen_id))
                continue
            tag_ids = {i: ids.get(("tag", n)) for i, n in plan.new_tags.items()}
            body = _body(step, ids.get(dep) if dep else None, tag_ids)
            if dry_run:
                outcome = WOULD_CREATE if step.action == CREATE else WOULD_UPDATE
                finish(
                    Result(kind, name, row, outcome, step.zen_id),
                    f"{step.action} (workbook)",
                    None,
                    masked_text(json.dumps(body)),
                )
                continue
            work.append((step, row, body))
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futures = [(w, pool.submit(call, w[0], w[2])) for w in work]
            for (step, row, body), fut in futures:
                resp, err = fut.result()
                sent = masked_text(json.dumps(body))
                action = f"{step.action} (workbook)"
                if err is not None:
                    reply = masked_text(err.body or str(err))
                    finish(
                        Result(kind, step.name, row, FAILED, step.zen_id, zen_reason(err)),
                        action,
                        err.status_code,
                        f"{sent}\n{reply}",
                    )
                    continue
                new_id = resp.result.get("id") if isinstance(resp.result, dict) else None
                zen_id = step.zen_id if step.action == UPDATE else new_id
                if step.action == CREATE and zen_id is None:
                    finish(
                        Result(
                            kind,
                            step.name,
                            row,
                            FAILED,
                            message="ZEN Master answered but returned no id; check it there",
                        ),
                        action,
                        resp.status_code,
                        f"{sent}\n{masked_text(resp.text)}",
                    )
                    continue
                outcome = CREATED if step.action == CREATE else UPDATED
                finish(
                    Result(kind, step.name, row, outcome, int(zen_id)),
                    action,
                    resp.status_code,
                    f"{sent}\n{masked_text(resp.text)}",
                )

    for p in plan.paths:
        by_kind = {s.kind: s.name for s in p.steps}
        if p.sheet == "Targets":
            out.targets[p.row] = ids.get(("target", by_kind.get("target", "")))
            continue
        out.rows[p.row] = [ids.get((k, by_kind[k])) if k in by_kind else None for k in PATH_KINDS]
    return out


def fingerprint(plan: Plan) -> str:
    """What the plan would do, as a short hash: Apply checks ZEN hasn't changed since."""
    import hashlib

    shape = [
        (p.row, p.action, [(s.kind, s.name, s.action, s.zen_id) for s in p.steps])
        for p in [
            *sorted(plan.infra, key=lambda p: p.row),
            *sorted(plan.paths, key=lambda p: p.row),
        ]
    ]
    return hashlib.sha256(json.dumps([shape, plan.problems]).encode()).hexdigest()[:16]


def with_ids(
    data: bytes,
    rows: dict[str, list[int | None]],
    targets: dict[str, int | None] | None = None,
) -> bytes:
    """The uploaded workbook with each Paths and Targets row's ZEN ids filled in."""
    import io

    from openpyxl import load_workbook

    from app.zen.workbook import SHEETS

    wb = load_workbook(io.BytesIO(data))
    ws = wb["Paths"]
    headers = {str(c.value).strip().lower(): c.column for c in ws[1] if c.value}
    cols = [
        headers.get(next(c.header for c in SHEETS["Paths"] if c.key == key).lower())
        for key in ("source_id", "channel_id", "target_id")
    ]
    for row, ids in rows.items():
        for col, zen_id in zip(cols, ids, strict=False):
            if col and zen_id is not None:
                ws.cell(int(row), col).value = zen_id
    sheet = next((n for n in wb.sheetnames if n.strip().lower() == "targets"), None)
    if targets and sheet:
        ws = wb[sheet]
        headers = {str(c.value).strip().lower(): c.column for c in ws[1] if c.value}
        col = headers.get(next(c.header for c in SHEETS["Targets"] if c.key == "target_id").lower())
        for row, zen_id in targets.items():
            if col and zen_id is not None:
                ws.cell(int(row), col).value = zen_id
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---- running it in the background ----------------------------------------------------


def start(app: Any, run_id: int, plan: Plan) -> None:
    """Run an ApplyRun in a background thread (inline when APPLY_INLINE is set, as in tests)."""
    if app.config.get("APPLY_INLINE"):
        _execute(app, run_id, plan)
        return
    threading.Thread(target=_execute, args=(app, run_id, plan), daemon=True).start()


def _execute(app: Any, run_id: int, plan: Plan) -> None:
    from datetime import UTC, datetime

    from app.crypto import decrypt
    from app.manage.service import _audit_new
    from app.models import AdminEvent, ApplyItem, ApplyRun, User, db
    from app.zen.client import ZenClient
    from app.zen.sync import sync_account, workbook_key

    with app.app_context():
        run_row = db.session.get(ApplyRun, run_id)
        account, user = run_row.account, db.session.get(User, run_row.user_id)
        base, key = account.api_base, decrypt(workbook_key(account))
        timeout = app.config["ZEN_TIMEOUT"]
        run_row.status = "running"
        db.session.commit()

        def audit(r: Result, action: str, status: int | None, text: str) -> None:
            if user is not None:
                label = f"{r.kind.capitalize()} {r.name} (workbook{'' if r.zen_id else ', new'})"
                _audit_new(user, account, label, action, status, text, run_row.dry_run)

        def progress(r: Result) -> None:
            db.session.add(
                ApplyItem(
                    run_id=run_id,
                    kind=r.kind,
                    name=r.name[:255],
                    row=r.row,
                    outcome=r.outcome,
                    zen_id=r.zen_id,
                    message=r.message,
                )
            )
            db.session.commit()

        try:
            result = run(
                plan,
                lambda: ZenClient(base, key, timeout=timeout),
                dry_run=run_row.dry_run,
                audit=audit,
                progress=progress,
            )
            run_row.rows_json = json.dumps(
                {
                    "rows": {str(k): v for k, v in result.rows.items()},
                    "targets": {str(k): v for k, v in result.targets.items()},
                }
            )
            run_row.status = "done"
            counts = result.counts()
            summary = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(counts.items()))
        except Exception as e:  # noqa: BLE001 - recorded on the run, shown on its page
            db.session.rollback()
            run_row = db.session.get(ApplyRun, run_id)
            run_row.status, run_row.error = "failed", str(e)[:2000]
            summary = f"stopped: {e}"
            app.logger.exception("workbook apply %s failed", run_id)
        run_row.finished_at = datetime.now(UTC)
        db.session.add(
            AdminEvent(
                actor_id=run_row.user_id,
                category="zen_account",
                action="dry run" if run_row.dry_run else "apply",
                summary=(
                    f"{'Dry run of' if run_row.dry_run else 'Applied'} workbook "
                    f"{run_row.filename[:80]} to {account.label}: {summary}"
                )[:2000],
                target=account.label,
            )
        )
        db.session.commit()
        if not run_row.dry_run and run_row.status == "done":
            try:
                sync_account(account)
            except Exception:  # noqa: BLE001 - the next sync catches up
                app.logger.warning("sync after apply %s failed", run_id)
