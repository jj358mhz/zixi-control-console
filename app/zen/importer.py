"""Read a commissioning workbook and plan it against ZEN Master (issue #32).

Plan only: nothing here writes to ZEN. `read_workbook` turns the uploaded
.xlsx into rows keyed by the column keys in `workbook.SHEETS`, tolerating
what Excel does to values. `make_plan` resolves each path against the
cluster's defaults and ZEN's current objects, and says per object whether it
would be created, updated (and how), left unchanged, or can't be done.

Rows match ZEN objects by name: sources among all sources, channels among
pass-through channels, targets among SRT targets. A blank cell never clears
anything.
"""

from __future__ import annotations

import io
import ipaddress
import zipfile
from dataclasses import dataclass, field
from typing import Any

from openpyxl import load_workbook

from app.zen.workbook import (
    CHANNEL_BROADCASTER_CHOICES,
    DEFAULTED,
    FIRST_ROW,
    IP_MODES,
    LEGACY_MODE_LABELS,
    LISTENING_MODES,
    SHEETS,
    SOURCE_BROADCASTER_CHOICES,
    SOURCE_MODES,
    TARGET_MODES,
    ZIXI_DEFAULT_PORT,
    ZIXI_PULL,
    ZIXI_PUSH,
    ZIXI_PUSH_ENCRYPTION,
    Column,
    source_family,
)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PATHS = 5000
# User PIDs: 0x0010–0x1FFE (lower ones are reserved, 0x1FFF is null packets).
SCTE35_PID_MIN, SCTE35_PID_MAX = 16, 8190
PLANNED_SHEETS = ("Defaults", "Paths", "Targets", "Clusters", "Broadcasters", "Tags")
# A workbook without these still plans.
OPTIONAL_SHEETS = ("Targets", "Clusters", "Broadcasters", "Tags")

CREATE, UPDATE, UNCHANGED, ERROR = "create", "update", "unchanged", "error"
WAITS = "waits"  # a path on a cluster or broadcaster this workbook creates: plan again after
ACTION_ORDER = {ERROR: 0, CREATE: 1, UPDATE: 2, UNCHANGED: 3, WAITS: 4}
KINDS = ("tag", "cluster", "broadcaster", "source", "channel", "target")  # apply order
ONLY_NEW_TAGS = (
    "Only tags this workbook creates: a ZEN role has one tag and none uses these yet, so no "
    "role (this console's included) will see it. Add an existing role's tag too, or point a "
    "role at one of the new tags in ZEN Master."
)


class WorkbookError(ValueError):
    """The upload can't be read as a workbook at all."""


# ---- reading ---------------------------------------------------------------------


class Problem(str):
    """A plan-level problem, with the part of the workbook it stops (None: all of it).

    Parts are the sheets Apply can take one at a time: Tags, Clusters, Broadcasters,
    Paths, Targets. A broken Defaults row stops nothing itself (part "Defaults"): every path
    on its cluster is an error row already.
    """

    part: str | None

    def __new__(cls, text: str, part: str | None = None) -> Problem:
        obj = super().__new__(cls, text)
        obj.part = part
        return obj


PARTS = ("Tags", "Clusters", "Broadcasters", "Paths", "Targets")
ROW_SHEETS = ("Paths", "Targets")  # their rows are Plan.paths; the rest are Plan.infra


def _sheet_part(sheet: str) -> str:
    return "Paths" if sheet == "Defaults" else sheet


@dataclass
class Row:
    sheet: str
    number: int  # the Excel row number
    values: dict[str, Any]
    problems: list[str] = field(default_factory=list)  # cell-level, found while reading

    def where(self) -> str:
        return f"{self.sheet} row {self.number}"


@dataclass
class Parsed:
    rows: dict[str, list[Row]]
    problems: list[str]  # workbook-level


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        raise ValueError
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise ValueError
    text = str(value).replace(",", "").strip()
    if text.endswith(".0"):
        text = text[:-2]
    return int(text)


def _as_number(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError
    return float(str(value).replace(",", "").strip()) if isinstance(value, str) else float(value)


_YES = {"yes", "y", "true", "1", "on"}
_NO = {"no", "n", "false", "0", "off"}


def _as_yes_no(value: Any) -> bool:
    text = str(value).strip().lower()
    if isinstance(value, float) and value.is_integer():
        text = str(int(value))
    if text in _YES:
        return True
    if text in _NO:
        return False
    raise ValueError


def _as_text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # a port or ID typed into a text cell
    return str(value)


def convert(col: Column, raw: Any) -> tuple[Any, str | None]:
    """A cell's value as Python, or a problem to report."""
    value = _clean(raw)
    if value is None:
        return None, None
    try:
        if col.kind in ("int", "zen_id"):
            v = _as_int(value)
            if v < 0:
                raise ValueError
            return v, None
        if col.kind == "number":
            v = _as_number(value)
            if v < 0:
                raise ValueError
            return v, None
        if col.choices == "YesNo":
            return _as_yes_no(value), None
        if col.choices in LEGACY_MODE_LABELS:
            text = _as_text(value)
            return LEGACY_MODE_LABELS[col.choices].get(text, text), None
    except (TypeError, ValueError):
        what = {"number": "a number", "int": "a whole number", "zen_id": "a whole number"}
        return None, f"{col.header}: “{value}” isn't {what.get(col.kind, 'Yes or No')}"
    return _as_text(value), None


def _header_map(ws_rows: list[tuple], cols: list[Column]) -> tuple[dict[str, int], list[str]]:
    by_header = {c.header.strip().lower(): c for c in cols}
    found: dict[str, int] = {}
    for i, cell in enumerate(ws_rows[0] if ws_rows else ()):
        c = by_header.get(str(cell).strip().lower()) if cell is not None else None
        if c and c.key not in found:
            found[c.key] = i
    missing = [c.header for c in cols if c.required and c.key not in found]
    return found, missing


def read_workbook(data: bytes) -> Parsed:
    if len(data) > MAX_UPLOAD_BYTES:
        raise WorkbookError(f"The file is over {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise WorkbookError("That isn't an .xlsx workbook. Save it from Excel as .xlsx.")
    try:
        values = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        formulas = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception as e:  # noqa: BLE001 - any parse failure is the file's fault
        raise WorkbookError(f"The workbook couldn't be read: {e}") from e

    names = {n.strip().lower(): n for n in values.sheetnames}
    problems: list[str] = []
    rows: dict[str, list[Row]] = {}
    for sheet in PLANNED_SHEETS:
        actual = names.get(sheet.lower())
        if actual is None:
            if sheet not in OPTIONAL_SHEETS:
                problems.append(
                    Problem(
                        f"No “{sheet}” sheet. Start from the console's template.",
                        _sheet_part(sheet),
                    )
                )
            rows[sheet] = []
            continue
        cols = SHEETS[sheet]
        grid = list(values[actual].iter_rows(values_only=True))
        fgrid = list(formulas[actual].iter_rows(values_only=True))
        index, missing = _header_map(grid, cols)
        if missing:
            problems.append(
                Problem(f"{sheet}: no column named {', '.join(missing)}.", _sheet_part(sheet))
            )
            rows[sheet] = []
            continue
        # Row 2 holds notes in the console's template; a sheet without them starts on row 2.
        start = FIRST_ROW
        if len(grid) > 1:
            second = grid[1]
            is_notes = any(
                i < len(second) and second[i] is not None and str(second[i]).strip() == c.note
                for c in cols
                if (i := index.get(c.key)) is not None
            )
            if not is_notes:
                start = 2
        unsaved = 0
        out: list[Row] = []
        for r in range(start - 1, len(grid)):
            line = grid[r]
            flines = fgrid[r] if r < len(fgrid) else ()
            vals: dict[str, Any] = {}
            cell_problems: list[str] = []
            for c in cols:
                i = index.get(c.key)
                if i is None or i >= len(line):
                    continue
                raw = line[i]
                f = flines[i] if i < len(flines) else None
                if raw is None and isinstance(f, str) and f.startswith("="):
                    unsaved += 1
                v, problem = convert(c, raw)
                if problem:
                    cell_problems.append(problem)
                if v is not None:
                    vals[c.key] = v
            if vals or cell_problems:
                out.append(Row(sheet, r + 1, vals, cell_problems))
        if unsaved:
            problems.append(
                Problem(
                    f"{sheet}: {unsaved} formula cells have no saved value. Open the workbook "
                    "in Excel, let it calculate, save, and upload it again.",
                    _sheet_part(sheet),
                )
            )
        if sheet == "Paths" and len(out) > MAX_PATHS:
            problems.append(
                Problem(f"Paths: {len(out)} rows; at most {MAX_PATHS} can be planned.", "Paths")
            )
            out = out[:MAX_PATHS]
        rows[sheet] = out
    values.close()
    formulas.close()
    return Parsed(rows, problems)


# ---- ZEN Master's current state --------------------------------------------------------


@dataclass
class ZenState:
    sources: list[dict[str, Any]]
    channel_groups: dict[str, list[dict[str, Any]]]
    target_groups: dict[str, list[dict[str, Any]]]
    clusters: list[dict[str, Any]]
    broadcasters: list[dict[str, Any]]
    tags: list[dict[str, Any]]
    profiles: list[dict[str, Any]]
    lookup_errors: list[str] = field(default_factory=list)
    pid_profiles: list[dict[str, Any]] = field(default_factory=list)
    remote_access: list[dict[str, Any]] = field(default_factory=list)
    remote_access_error: str | None = None  # only a problem when a new broadcaster needs a key
    aws_accounts: list[dict[str, Any]] = field(default_factory=list)
    aws_accounts_error: str | None = None  # only a problem when a new AWS cluster needs one


def _rows(reply: Any) -> list[dict[str, Any]]:
    if isinstance(reply, dict):
        reply = next((v for v in reply.values() if isinstance(v, list)), [])
    return [r for r in reply if isinstance(r, dict)] if isinstance(reply, list) else []


def read_zen(client: Any) -> ZenState:
    """Everything a plan compares against. Raises ZenAPIError for the object lists."""
    from app.zen.forms import LOOKUP_PATHS

    lookups: dict[str, list[dict[str, Any]]] = {}
    errors = []
    for key in ("clusters", "broadcasters", "tags", "event_profiles", "pid_mapping_profiles"):
        try:
            lookups[key] = _rows(client.get(LOOKUP_PATHS[key]))
        except Exception as e:  # noqa: BLE001 - reported on the plan
            lookups[key] = []
            errors.append(f"Couldn't read ZEN's {key.replace('_', ' ')}: {e}")
    remote, remote_error = [], None
    try:
        remote = _rows(client.get(LOOKUP_PATHS["ssh_keys"]))
    except Exception as e:  # noqa: BLE001 - only matters for new broadcasters
        remote_error = f"Couldn't read ZEN's SSH keys (Configuration → SSH Security & Keys): {e}"
    aws, aws_error = [], None
    try:
        aws = _rows(client.get(LOOKUP_PATHS["aws_accounts"]))
    except Exception as e:  # noqa: BLE001 - only matters for new AWS clusters
        aws_error = f"Couldn't read ZEN's AWS accounts: {e}"
    return ZenState(
        aws_accounts=aws,
        aws_accounts_error=aws_error,
        remote_access=remote,
        remote_access_error=remote_error,
        sources=client.list_sources(),
        channel_groups=client.list_channels(),
        target_groups=client.list_targets(),
        clusters=lookups["clusters"],
        broadcasters=lookups["broadcasters"],
        tags=lookups["tags"],
        profiles=lookups["event_profiles"],
        lookup_errors=errors,
        pid_profiles=lookups["pid_mapping_profiles"],
    )


# ---- planning ------------------------------------------------------------------------------


@dataclass
class Change:
    field: str
    old: str
    new: str


@dataclass
class Step:
    kind: str  # source, channel, target
    name: str
    action: str = CREATE
    zen_id: int | None = None
    changes: list[Change] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)  # errors when action is ERROR, else notes
    body: dict[str, Any] = field(default_factory=dict)  # for apply; may hold secrets
    shared_with: int | None = None  # an earlier row that plans the same object
    subtype: str = ""  # a new cluster's: "manual" or "aws" (its create path)
    # A demux source: its MPTS source's name, which apply makes or finds first. A
    # Targets-sheet target: its starting channel, when this workbook creates it.
    after: str | None = None

    def fail(self, message: str) -> None:
        self.action = ERROR
        self.messages.append(message)


@dataclass
class PathPlan:
    path: str
    row: int
    cluster: str
    steps: list[Step] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # about the row itself
    waits: str | None = None  # why it can't be planned until this workbook's clusters exist
    sheet: str = "Paths"

    @property
    def action(self) -> str:
        if self.errors:
            return ERROR
        if self.waits:
            return WAITS
        actions = [s.action for s in self.steps]
        return min(actions, key=lambda a: ACTION_ORDER[a]) if actions else ERROR


@dataclass
class Plan:
    account: str
    paths: list[PathPlan]
    problems: list[str]  # workbook-level and Defaults rows
    not_in_sheet: list[tuple[str, str, int]]  # (kind, name, zen id)
    infra: list[PathPlan] = field(default_factory=list)  # Tags, Clusters, Broadcasters rows
    # Placeholder ids (negative) standing in for tags this workbook creates, by name.
    new_tags: dict[int, str] = field(default_factory=dict)

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {k: dict.fromkeys(ACTION_ORDER, 0) for k in KINDS}
        for p in [*self.infra, *self.paths]:
            for s in p.steps:
                if s.shared_with is None:
                    out[s.kind][ERROR if p.errors else s.action] += 1
        return out

    def path_counts(self) -> dict[str, int]:
        out = dict.fromkeys(ACTION_ORDER, 0)
        for p in self.paths:
            out[p.action] += 1
        return out

    def row_counts(self) -> dict[str, int]:
        """Like path_counts, over every planned row: Clusters, Broadcasters and Paths."""
        out = dict.fromkeys(ACTION_ORDER, 0)
        for p in [*self.infra, *self.paths]:
            out[p.action] += 1
        return out

    @property
    def ok(self) -> bool:
        return not self.problems and all(p.action != ERROR for p in [*self.infra, *self.paths])

    @property
    def waiting(self) -> int:
        return sum(1 for p in self.paths if p.action == WAITS)

    def rows_of(self, part: str) -> list[PathPlan]:
        rows = self.paths if part in ROW_SHEETS else self.infra
        return [p for p in rows if p.sheet == part]

    def blocking(self, part: str) -> list[str]:
        """Problems that stop `part` being applied: its own and the whole workbook's."""
        return [p for p in self.problems if getattr(p, "part", None) in (None, part)]

    def parts(self) -> list[dict[str, Any]]:
        """Each part with rows: what applying it would do, its error rows, and whether
        it can be applied (nothing blocks it and it has something to do)."""
        out = []
        for part in PARTS:
            rows = self.rows_of(part)
            if not rows:
                continue
            tally: dict[tuple[str, str], int] = {}
            for p in rows:
                if p.errors or p.action == WAITS:
                    continue
                for s in p.steps:
                    if s.shared_with is None and s.action in (CREATE, UPDATE):
                        tally[(s.action, s.kind)] = tally.get((s.action, s.kind), 0) + 1
            # (action, kind, count): create before update, kinds in apply order.
            todo = [
                (a, k, tally[(a, k)]) for a in (CREATE, UPDATE) for k in KINDS if (a, k) in tally
            ]
            blocked = self.blocking(part)
            out.append(
                {
                    "name": part,
                    "rows": len(rows),
                    "todo": todo,
                    "errors": sum(1 for p in rows if p.action == ERROR),
                    "waits": sum(1 for p in rows if p.action == WAITS),
                    "blocked": blocked,
                    "ready": bool(todo) and not blocked,
                }
            )
        return out

    def select(self, parts: set[str] | list[str]) -> Plan:
        """Only the rows of `parts` that have no errors, for Apply. Raises ValueError
        if a chosen part is blocked. What the rows left out depend on (a new cluster
        or tag in a part not chosen) is skipped at apply, with the reason."""
        chosen = [p for p in PARTS if p in set(parts)]
        if not chosen:
            raise ValueError("Tick at least one part to apply.")
        for part in chosen:
            if self.blocking(part):
                raise ValueError(f"{part} can't be applied until its problems are fixed.")
        keep = [p for part in chosen for p in self.rows_of(part) if p.action != ERROR]
        return Plan(
            self.account,
            paths=[p for p in keep if p.sheet in ROW_SHEETS],
            problems=[],
            not_in_sheet=self.not_in_sheet,
            infra=[p for p in keep if p.sheet not in ROW_SHEETS],
            new_tags=self.new_tags,
        )


def _by_name(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r.get("name") is not None:
            out.setdefault(str(r["name"]), r)
    return out


def _ids_by_name(rows: list[dict[str, Any]]) -> dict[str, int]:
    return {str(r["name"]): r["id"] for r in rows if r.get("name") and r.get("id") is not None}


def _names_by_id(rows: list[dict[str, Any]]) -> dict[int, str]:
    return {r["id"]: str(r.get("name")) for r in rows if r.get("id") is not None}


def _bool(value: Any) -> bool | None:
    if value is None:
        return None
    return value in (True, 1, "1", "true", "True")


def _primary_source(channel: dict[str, Any]) -> int | None:
    sources = [s for s in channel.get("sources") or [] if isinstance(s, dict)]
    primary = next((s for s in sources if s.get("primary")), sources[0] if sources else None)
    if primary and primary.get("source_id") is not None:
        return primary["source_id"]
    return channel.get("source_id")


def _tag_ids(row: dict[str, Any]) -> set[int]:
    tags = row.get("resourceTags") or row.get("resource_tags") or []
    out = {t["id"] for t in tags if isinstance(t, dict) and t.get("id") is not None}
    if not out and isinstance(row.get("resource_tag_ids"), list):
        out = set(row["resource_tag_ids"])
    return out


class _Resolver:
    """Names → ZEN ids for the plan, with the errors it hit."""

    def __init__(self, zen: ZenState) -> None:
        self.cluster_ids = _ids_by_name(zen.clusters)
        self.cluster_names = _names_by_id(zen.clusters)
        self.bx_rows = {str(b.get("name")): b for b in zen.broadcasters if b.get("name")}
        self.bx_names = _names_by_id(zen.broadcasters)
        self.tag_ids = _ids_by_name(zen.tags)
        self.tag_names = _names_by_id(zen.tags)
        self.new_tags: dict[int, str] = {}  # placeholder id → name, see _plan_tags
        self.profile_ids = _ids_by_name(zen.profiles)
        self.profile_names = _names_by_id(zen.profiles)
        self.pid_ids = _ids_by_name(zen.pid_profiles)
        self.pid_names = _names_by_id(zen.pid_profiles)
        self.source_names = _names_by_id(zen.sources)

    def profile_label(self, profile_id: Any) -> str:
        return self.profile_names.get(profile_id, f"#{profile_id}")

    def tags(self, text: str, errors: list[str]) -> list[int]:
        out = []
        for name in (n.strip() for n in str(text).split(",")):
            if not name:
                continue
            if name in self.tag_ids:
                out.append(self.tag_ids[name])
            else:
                errors.append(f"Access tag “{name}” isn't in ZEN or on the Tags sheet")
        return sorted(set(out))

    def broadcaster(self, value: str, cluster_id: int | None, errors: list[str]) -> int | None:
        if value in SOURCE_BROADCASTER_CHOICES:
            return SOURCE_BROADCASTER_CHOICES[value]
        b = self.bx_rows.get(value)
        if b is None:
            errors.append(f"Broadcaster “{value}” isn't in ZEN")
            return None
        if cluster_id is not None and b.get("broadcaster_cluster_id") not in (None, cluster_id):
            errors.append(f"Broadcaster “{value}” isn't in this path's cluster")
        return b.get("id")

    def tag_label(self, ids: set[int] | list[int]) -> str:
        return ", ".join(sorted(self.tag_names.get(i, f"#{i}") for i in ids)) or "—"


def _plan_defaults(
    parsed: Parsed, res: _Resolver, problems: list[str], creating: set[str] = frozenset()
) -> dict[str, dict]:
    """Each cluster's resolved defaults, by cluster name."""
    out: dict[str, dict] = {}
    for row in parsed.rows["Defaults"]:
        v = row.values
        errs = list(row.problems)
        name = v.get("cluster")
        if not name:
            if v:
                problems.append(Problem(f"{row.where()}: no cluster named.", "Paths"))
            continue
        if name in out:
            problems.append(
                Problem(f"{row.where()}: cluster “{name}” already has a Defaults row.", "Paths")
            )
            continue
        for c in SHEETS["Defaults"]:
            if c.required and v.get(c.key) is None:
                errs.append(f"{c.header} is required")
        d = dict(v)
        d["cluster_id"] = res.cluster_ids.get(name)
        if name in creating:
            d["waits"] = True  # its paths are planned once the cluster exists
        elif d["cluster_id"] is None:
            errs.append(
                f"cluster “{name}” isn't in ZEN; add it to the Clusters sheet as Manual, "
                "or create it in ZEN Master"
            )
        if v.get("tags"):
            d["tag_ids"] = res.tags(v["tags"], errs)
        if v.get("alerting_profile"):
            d["profile_id"] = res.profile_ids.get(v["alerting_profile"])
            if d["profile_id"] is None:
                errs.append(f"alerting profile “{v['alerting_profile']}” isn't in ZEN")
        if v.get("target_pid_mapping") and v["target_pid_mapping"] not in res.pid_ids:
            errs.append(f"PID mapping profile “{v['target_pid_mapping']}” isn't in ZEN")
        for key, allowed in (
            ("source_mode", SOURCE_MODES),
            ("target_mode", TARGET_MODES),
            ("channel_broadcaster", CHANNEL_BROADCASTER_CHOICES),
        ):
            if v.get(key) is not None and v[key] not in allowed:
                errs.append(f"{key.replace('_', ' ')} “{v[key]}” isn't one of the choices")
        if v.get("target_encryption") not in (None, "none", "aes128", "aes192", "aes256"):
            errs.append(f"target encryption “{v['target_encryption']}” isn't one of the choices")
        if errs:
            problems.append(
                Problem(f"{row.where()} ({name}): " + "; ".join(errs) + ".", "Defaults")
            )
            d["broken"] = True
        out[name] = d
    return out


def _cmp(step: Step, label: str, old: Any, new: Any, show=lambda v: v) -> None:
    """Record a change when the workbook gives a value that differs from ZEN's."""
    if new is None:
        return
    if old != new:
        step.changes.append(
            Change(label, "—" if old in (None, "") else str(show(old)), str(show(new)))
        )


def _ip(value: Any) -> ipaddress.IPv4Address | None:
    try:
        return ipaddress.IPv4Address(str(value).strip())
    except ValueError:
        return None


def _family_label(family: str | None, current: dict) -> str:
    """How a source family reads in a sentence: SRT, UDP, Zixi pull, or ZEN's own type."""
    if family == ZIXI_PULL:
        return "Zixi pull"
    if family == ZIXI_PUSH:
        return "Zixi push"
    return family.upper() if family else str(current.get("type") or "different")


def _plan_source(eff: dict, current: dict | None, res: _Resolver, errs: list[str]) -> Step:
    step = Step("source", eff["source"])
    mode = SOURCE_MODES.get(eff.get("source_mode"))
    ip = mode in IP_MODES
    zixi = mode == ZIXI_PULL
    pushed = mode == ZIXI_PUSH
    listening = mode in LISTENING_MODES
    label = {
        "push": "a Listener",
        "pull": "a Caller",
        "udp": "a UDP",
        "rtp": "an RTP",
        ZIXI_PULL: "a Zixi pull",
        ZIXI_PUSH: "a Zixi push",
    }[mode]
    bx = eff.get("source_broadcaster")
    bx_id = res.broadcaster(bx, eff.get("cluster_id"), errs) if bx else None
    if listening and bx_id is not None and bx_id < 0:
        errs.append(f"{label} source needs a broadcaster's name, not a preference")
    if listening and bx is None:
        errs.append(f"{label} source needs a broadcaster")
    if not listening and bx is None:
        bx_id = -1  # Prefer primary
    if mode in ("pull", ZIXI_PULL) and not eff.get("source_host"):
        errs.append(f"{label} source needs Source remote host")
    if zixi and not eff.get("source_stream"):
        errs.append("a Zixi pull source needs Source stream ID")
    if not zixi and eff.get("source_stream"):
        errs.append("Source stream ID is for Zixi pull sources")
    if not pushed and eff.get("source_push_from"):
        errs.append("Push from is for Zixi push sources")
    if not ip and eff.get("source_latency") is None:
        errs.append(f"{label if zixi or pushed else 'an SRT'} source needs Source latency")
    if ip and eff.get("source_passphrase"):
        errs.append(f"{label} source has no passphrase; clear Source passphrase")
    group = eff.get("source_multicast")
    if group is not None:
        addr = _ip(group)
        if not ip:
            errs.append("Source multicast group is for UDP and RTP sources")
        elif addr is None or not addr.is_multicast:
            errs.append(f"multicast group “{group}” isn't 224.0.0.0–239.255.255.255")
    nic = eff.get("source_nic")
    if nic is not None and _ip(nic) is None:
        errs.append(f"Source input NIC “{nic}” isn't an IPv4 address")
    if eff.get("source_fec") and mode != "rtp":
        errs.append("Source FEC is for RTP sources")
    pid_id = None
    if eff.get("source_pid_mapping"):
        pid_id = res.pid_ids.get(eff["source_pid_mapping"])
        if pid_id is None:
            errs.append(f"PID mapping profile “{eff['source_pid_mapping']}” isn't in ZEN")

    mbps = eff.get("source_max_bitrate")
    body: dict[str, Any] = {
        "name": eff["source"],
        "protocol": mode if ip or zixi or pushed else "srt",
        "broadcaster_cluster_id": eff.get("cluster_id"),
        "target_broadcaster_id": bx_id,
        "max_bitrate": int(round(mbps * 1_000_000)) if mbps is not None else None,
        "resource_tag_ids": eff.get("tag_ids"),
    }
    if ip:
        body["listening_port"] = eff.get("source_port")
        if group is not None:
            body["multicast_address"] = str(group).strip()
        if mode == "rtp" and eff.get("source_fec") is not None:
            body["use_fec"] = eff["source_fec"]
    elif zixi:
        # POST /sources/broadcasterPull has no max_bitrate.
        del body["max_bitrate"]
        body["latency"] = eff.get("source_latency")
        body["remote_host"] = eff.get("source_host")
        body["remote_port"] = eff.get("source_port") or ZIXI_DEFAULT_PORT
        body["input_id"] = eff.get("source_stream")
    elif pushed:
        # POST /sources/broadcasterPush: ZEN sets up the push on the sending broadcaster.
        del body["max_bitrate"]
        body["latency"] = eff.get("source_latency")
        body["broadcaster_id"] = eff.get("push_broadcaster_id")
        body["input_id"] = eff.get("push_input_id")
        body["encryption"] = ZIXI_PUSH_ENCRYPTION
    else:
        body["srt_mode"] = mode
        body["latency"] = eff.get("source_latency")
        if listening:
            body["listening_port"] = eff.get("source_port")
        else:
            body["remote_host"] = eff.get("source_host")
            body["remote_port"] = eff.get("source_port")
    for key, value in (
        ("input_nic", str(nic).strip() if nic is not None else None),
        ("pid_mapping_profile_id", pid_id),
        ("password", None if ip or pushed else eff.get("source_passphrase")),
        ("alerting_profile_id", eff.get("profile_id")),
        ("is_enabled", eff.get("enabled")),
    ):
        if value is not None:
            body[key] = value
    step.body = body
    if current is None:
        return step

    step.zen_id = current.get("id")
    step.action = UPDATE
    family = source_family(current)
    wanted = mode if ip or zixi or pushed else "srt"
    if family != wanted:
        have = _family_label(family, current)
        article = "an" if have[:1] in "AEIOSaeiou" else "a"  # an SRT, a UDP, a file
        step.fail(
            f"a source with this name exists in ZEN as {article} {have} source, not "
            f"{_family_label(wanted, current)}; use another name, or remove the old source first"
        )
        return step
    cl = res.cluster_names
    _cmp(
        step,
        "Cluster",
        current.get("broadcaster_cluster_id"),
        body["broadcaster_cluster_id"],
        lambda i: cl.get(i, f"#{i}"),
    )
    if "srt_mode" in body and current.get("srt_mode") != body["srt_mode"]:
        _cmp(
            step,
            "SRT mode",
            current.get("srt_mode"),
            body["srt_mode"],
            lambda m: "Listener" if m == "push" else "Caller",
        )
        step.messages.append("ZEN may refuse an SRT mode change; copying the source may be needed")
    bxn = res.bx_names
    _cmp(
        step,
        "Broadcaster",
        current.get("target_broadcaster_id"),
        bx_id,
        lambda i: (
            next((k for k, v in SOURCE_BROADCASTER_CHOICES.items() if v == i), None)
            or bxn.get(i, f"#{i}")
        ),
    )
    if not ip:
        _cmp(step, "Latency (ms)", current.get("latency"), body["latency"])
    _cmp(
        step,
        "Max bitrate (Mb/s)",
        current.get("max_bitrate"),
        body.get("max_bitrate"),
        lambda b: f"{b / 1e6:g}",
    )
    if "listening_port" in body:
        _cmp(step, "Listening port", current.get("listening_port"), body["listening_port"])
    elif pushed:
        _cmp(
            step,
            "Pushed by",
            current.get("broadcaster_id"),
            body["broadcaster_id"],
            lambda i: bxn.get(i, f"#{i}"),
        )
    else:
        _cmp(step, "Remote host", current.get("remote_host"), body["remote_host"])
        _cmp(step, "Remote port", current.get("remote_port"), body["remote_port"])
    if "input_id" in body:
        _cmp(step, "Stream ID", current.get("input_id"), body["input_id"])
    _cmp(
        step,
        "Multicast group",
        current.get("multicast_address") or None,
        body.get("multicast_address"),
    )
    _cmp(step, "Input NIC", current.get("input_nic") or None, body.get("input_nic"))
    if "use_fec" in body:
        _cmp(
            step,
            "FEC",
            _bool(current.get("use_fec")) or False,
            body["use_fec"],
            lambda b: "Yes" if b else "No",
        )
    _cmp(
        step,
        "PID mapping profile",
        current.get("pid_mapping_profile_id"),
        body.get("pid_mapping_profile_id"),
        lambda i: res.pid_names.get(i, f"#{i}"),
    )
    if body["resource_tag_ids"] is not None and set(body["resource_tag_ids"]) != _tag_ids(current):
        step.changes.append(
            Change(
                "Access tags",
                res.tag_label(_tag_ids(current)),
                res.tag_label(body["resource_tag_ids"]),
            )
        )
    _plan_common(step, current, body, res)
    if not step.changes and step.action == UPDATE:
        step.action = UNCHANGED
    return step


# Cells a demux source's own row must leave blank: it has no input of its own.
_NOT_FOR_DEMUX = (
    "source_mode",
    "source_port",
    "source_host",
    "source_passphrase",
    "source_multicast",
    "source_nic",
    "source_fec",
    "source_pid_mapping",
    "source_stream",
    "source_push_from",
)
# Cells a Zixi push row leaves blank: the sending broadcaster and ZEN decide them.
_NOT_FOR_PUSH = (
    "source_port",
    "source_host",
    "source_passphrase",
    "source_multicast",
    "source_nic",
    "source_fec",
    "source_stream",
)
DEMUX_PROGRAM_MAX = 65535


def _plan_demux_source(
    eff: dict, current: dict | None, mpts: str, mpts_id: int | None, res: _Resolver, errs: list[str]
) -> Step:
    """A source that takes one program of the MPTS source `mpts` (POST /sources/demux).

    `mpts_id` is its ZEN id, None while this workbook still creates it: apply
    fills it in then.
    """
    step = Step("source", eff["source"], after=mpts)
    bx = eff.get("source_broadcaster")
    bx_id = res.broadcaster(bx, eff.get("cluster_id"), errs) if bx else -1
    mbps = eff.get("source_max_bitrate")
    body: dict[str, Any] = {
        "name": eff["source"],
        "protocol": "demux",
        "source_id": mpts_id,
        "demux_program_number": eff.get("source_program"),
        "broadcaster_cluster_id": eff.get("cluster_id"),
        "target_broadcaster_id": bx_id,
        "max_bitrate": int(round(mbps * 1_000_000)) if mbps is not None else None,
        "autopull_latency": eff.get("source_latency"),
        "resource_tag_ids": eff.get("tag_ids"),
    }
    for key, value in (
        ("alerting_profile_id", eff.get("profile_id")),
        ("is_enabled", eff.get("enabled")),
    ):
        if value is not None:
            body[key] = value
    step.body = body
    if current is None:
        step.messages.append(f"demux of program {body['demux_program_number']} from {mpts}")
        return step

    step.zen_id = current.get("id")
    step.action = UPDATE
    family = source_family(current)
    if family != "demux":
        have = _family_label(family, current)
        article = "an" if have[:1] in "AEIOSaeiou" else "a"  # an SRT, a UDP
        step.fail(
            f"a source with this name exists in ZEN as {article} {have} source, not a demux "
            "source; "
            "use another name, or remove the old source first"
        )
        return step
    cl = res.cluster_names
    _cmp(
        step,
        "Cluster",
        current.get("broadcaster_cluster_id"),
        body["broadcaster_cluster_id"],
        lambda i: cl.get(i, f"#{i}"),
    )
    if mpts_id is None or current.get("source_id") != mpts_id:
        step.changes.append(
            Change("Demux from", res.source_names.get(current.get("source_id"), "—"), mpts)
        )
    _cmp(
        step,
        "Demux program",
        current.get("demux_program_number"),
        body["demux_program_number"],
    )
    bxn = res.bx_names
    _cmp(
        step,
        "Broadcaster",
        current.get("target_broadcaster_id"),
        bx_id,
        lambda i: (
            next((k for k, v in SOURCE_BROADCASTER_CHOICES.items() if v == i), None)
            or bxn.get(i, f"#{i}")
        ),
    )
    _cmp(step, "Latency (ms)", current.get("autopull_latency"), body["autopull_latency"])
    _cmp(
        step,
        "Max bitrate (Mb/s)",
        current.get("max_bitrate"),
        body.get("max_bitrate"),
        lambda b: f"{b / 1e6:g}",
    )
    if body["resource_tag_ids"] is not None and set(body["resource_tag_ids"]) != _tag_ids(current):
        step.changes.append(
            Change(
                "Access tags",
                res.tag_label(_tag_ids(current)),
                res.tag_label(body["resource_tag_ids"]),
            )
        )
    _plan_common(step, current, body, res)
    if not step.changes and step.action == UPDATE:
        step.action = UNCHANGED
    return step


def _plan_common(step: Step, current: dict, body: dict, res: _Resolver) -> None:
    if "password" in body and body["password"] != current.get("password"):
        step.changes.append(Change("Passphrase", "•••", "new value"))
    pn = res.profile_names
    _cmp(
        step,
        "Alerting profile",
        current.get("alerting_profile_id"),
        body.get("alerting_profile_id"),
        lambda i: pn.get(i, f"#{i}"),
    )
    if body.get("is_enabled") is not None:
        _cmp(
            step,
            "Enabled",
            _bool(current.get("is_enabled")),
            body["is_enabled"],
            lambda b: "Yes" if b else "No",
        )


def _plan_channel(eff: dict, current: dict | None, source_step: Step, res: _Resolver) -> Step:
    step = Step("channel", eff["channel"])
    ch_bx = CHANNEL_BROADCASTER_CHOICES.get(eff.get("channel_broadcaster") or "Any", 0)
    body: dict[str, Any] = {
        "name": eff["channel"],
        "broadcaster_cluster_id": eff.get("cluster_id"),
        "target_broadcaster_id": ch_bx,
        "resource_tag_ids": eff.get("tag_ids"),
        "sources": [{"source_id": source_step.zen_id, "primary": True}],
    }
    for key, value in (
        ("alerting_profile_id", eff.get("profile_id")),
        ("is_enabled", eff.get("enabled")),
    ):
        if value is not None:
            body[key] = value
    step.body = body
    if current is None:
        return step
    step.zen_id = current.get("id")
    step.action = UPDATE
    cl = res.cluster_names
    _cmp(
        step,
        "Cluster",
        current.get("broadcaster_cluster_id"),
        body["broadcaster_cluster_id"],
        lambda i: cl.get(i, f"#{i}"),
    )
    old_src = _primary_source(current)
    if source_step.zen_id is None:
        step.changes.append(
            Change("Source", f"#{old_src}" if old_src else "—", f"{source_step.name} (new)")
        )
    elif old_src != source_step.zen_id:
        step.changes.append(Change("Source", f"#{old_src}" if old_src else "—", source_step.name))
    if current.get("target_broadcaster_id") is not None or eff.get("channel_broadcaster"):
        _cmp(
            step,
            "Broadcasters",
            current.get("target_broadcaster_id"),
            ch_bx,
            lambda i: next((k for k, v in CHANNEL_BROADCASTER_CHOICES.items() if v == i), f"#{i}"),
        )
    if body["resource_tag_ids"] is not None and set(body["resource_tag_ids"]) != _tag_ids(current):
        step.changes.append(
            Change(
                "Access tags",
                res.tag_label(_tag_ids(current)),
                res.tag_label(body["resource_tag_ids"]),
            )
        )
    _plan_common(step, current, body, res)
    if not step.changes:
        step.action = UNCHANGED
    return step


def _plan_target(
    eff: dict,
    current: dict | None,
    channel_step: Step,
    channels_by_id: dict[int, dict],
    res: _Resolver,
    errs: list[str],
    *,
    starting: bool = False,
) -> Step:
    """An SRT target on `channel_step`'s channel. `starting` (a Targets-sheet row): the
    channel is only where a new target starts; an existing one stays where it is."""
    step = Step("target", eff["target"])
    pull = TARGET_MODES.get(eff.get("target_mode"), True)
    if not pull and not eff.get("target_host"):
        errs.append("a Caller target needs Target host")
    encryption = eff.get("target_encryption") or "none"
    body: dict[str, Any] = {
        "name": eff["target"],
        "pull_mode": pull,
        "port": eff.get("target_port"),
        "latency": eff.get("target_latency"),
        "resource_tag_ids": eff.get("tag_ids"),
        "passthrough_channel_id": channel_step.zen_id,
    }
    # ZEN Master takes only aes128/aes192/aes256; an unencrypted target leaves it out
    # (a live create with "none" was refused: invalid_enum_value).
    if encryption != "none":
        body["encryption"] = encryption
    if not pull:
        body["host"] = eff.get("target_host")
        if eff.get("target_stream_id"):
            body["srt_stream_id"] = eff["target_stream_id"]
    for key, value in (
        ("password", eff.get("target_passphrase")),
        ("alerting_profile_id", eff.get("profile_id")),
        ("pid_mapping_profile_id", eff.get("pid_profile_id")),
        ("scte35_pid", eff.get("target_scte35_pid")),
        ("is_enabled", eff.get("enabled")),
        ("reassignment_protection", eff.get("reassignment_protection")),
        ("termination_protection", eff.get("termination_protection")),
    ):
        if value is not None:
            body[key] = value
    if encryption != "none" and not eff.get("target_passphrase") and current is None:
        errs.append("encryption needs a Target passphrase")
    step.body = body
    if current is None:
        return step
    if starting:
        del body["passthrough_channel_id"]
    step.zen_id = current.get("id")
    step.action = UPDATE
    _cmp(
        step,
        "SRT mode",
        _bool(current.get("pull_mode")),
        pull,
        lambda p: "Listener" if p else "Caller",
    )
    _cmp(step, "Port", current.get("port"), body["port"])
    if not pull:
        _cmp(step, "Host", current.get("host"), body["host"])
        _cmp(step, "Stream ID", current.get("srt_stream_id"), body.get("srt_stream_id"))
    _cmp(step, "Latency (ms)", current.get("latency"), body["latency"])
    old_encryption = current.get("encryption") or "none"
    _cmp(step, "Encryption", old_encryption, encryption)
    if old_encryption != "none" and encryption == "none":
        step.fail(
            "ZEN Master's API can't turn a target's encryption off; do that in ZEN Master, "
            f"or set Target encryption to {old_encryption}"
        )
    _cmp(
        step,
        "PID mapping profile",
        current.get("pid_mapping_profile_id"),
        body.get("pid_mapping_profile_id"),
        lambda i: res.pid_names.get(i, f"#{i}"),
    )
    _cmp(step, "SCTE-35 PID", current.get("scte35_pid"), body.get("scte35_pid"))
    old_ch = current.get("passthrough_channel_id")
    ch_name = channels_by_id.get(old_ch, {}).get("name") if old_ch else None
    if not starting and (channel_step.zen_id is None or old_ch != channel_step.zen_id):
        new = channel_step.name + (" (new)" if channel_step.zen_id is None else "")
        step.changes.append(Change("Channel", ch_name or (f"#{old_ch}" if old_ch else "none"), new))
        if (
            old_ch
            and _bool(current.get("reassignment_protection"))
            and body.get("reassignment_protection") is not False
        ):
            step.fail("reassignment protection is on, so it can't move to another channel")
    if body["resource_tag_ids"] is not None and set(body["resource_tag_ids"]) != _tag_ids(current):
        step.changes.append(
            Change(
                "Access tags",
                res.tag_label(_tag_ids(current)),
                res.tag_label(body["resource_tag_ids"]),
            )
        )
    for key, label in (
        ("reassignment_protection", "Reassignment protection"),
        ("termination_protection", "Termination protection"),
    ):
        if key in body:
            _cmp(
                step,
                label,
                _bool(current.get(key)) or False,
                body[key],
                lambda b: "Yes" if b else "No",
            )
    _plan_common(step, current, body, res)
    if not step.changes and step.action == UPDATE:
        step.action = UNCHANGED
    return step


# Values a source or channel row must agree on when several paths share it.
_SHARED_KEYS = {
    "source": [
        "cluster",
        "source_mode",
        "source_port",
        "source_host",
        "source_broadcaster",
        "source_latency",
        "source_max_bitrate",
        "source_passphrase",
        "source_multicast",
        "source_nic",
        "source_fec",
        "source_pid_mapping",
        "source_demux",
        "source_program",
        "source_stream",
        "source_push_from",
        "tags",
    ],
    "channel": ["cluster", "source", "channel_broadcaster", "tags"],
}


# ---- clusters and broadcasters ----------------------------------------------------------

_CLUSTER_UPDATE = (
    "resource_tag_ids",
    "auth_mode",
    "dtls",
    "http_streaming_port",
    "auth_param",
    "configure_scte_reports",
    "alerting_profile_id",
)


def _knows_profile(cluster: dict[str, Any]) -> bool:
    """Whether a cluster reply says which events profile it has."""
    return "alertingProfile" in cluster or "alerting_profile_id" in cluster


def dns_slug(name: str) -> str:
    """A DNS-safe prefix from a cluster name: MXC-INGEST-001 → mxc-ingest-001."""
    import re

    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:63]


# Clusters sheet columns for a new AWS cluster → POST /clusters/aws fields.
_AWS_REQUIRED = (
    ("region", "region", "AWS region"),
    ("vpc", "vpc", "AWS VPC"),
    ("subnet", "subnet", "AWS subnets"),
    ("security_group", "security_group", "AWS security groups"),
    ("key_pair", "key_pair", "AWS key pair"),
    ("instance_type", "instance_type", "AWS instance type"),
    ("root_disk", "root_device_size", "AWS root disk (GB)"),
    ("bx_version", "broadcaster_version", "Broadcaster version"),
    ("bx_api_user", "api_user", "Broadcaster API user"),
    ("bx_api_password", "api_password", "Broadcaster API password"),
    ("activation_key", "activation_key", "Activation key"),
)
_AWS_OPTIONAL = (("ami_id", "ami_id"), ("eips", "eips"))


def _aws_cluster_body(v: dict[str, Any], zen: ZenState, errs: list[str]) -> dict[str, Any]:
    """The AWS part of a new AWS cluster's body, from its Clusters row."""
    body: dict[str, Any] = {}
    account = v.get("aws_account")
    if not account:
        errs.append("AWS account is required for a new AWS cluster")
    else:
        account_id = _ids_by_name(zen.aws_accounts).get(account)
        if account_id is None:
            errs.append(zen.aws_accounts_error or f"AWS account “{account}” isn't in ZEN")
        body["aws_account_id"] = account_id
    for col, key, label in _AWS_REQUIRED:
        value = v.get(col)
        if value is None or value == "":
            errs.append(f"{label} is required for a new AWS cluster")
            continue
        body[key] = value.strip() if isinstance(value, str) else value
    for col, key in _AWS_OPTIONAL:
        if v.get(col):
            body[key] = str(v[col]).strip()
    if v.get("require_eip") is not None:
        body["require_eip"] = bool(v["require_eip"])
    return body


def _plan_tags(parsed: Parsed, zen: ZenState, res: _Resolver, problems: list[str]):
    """Plans for the Tags rows. A new tag gets a placeholder id (-1, -2, …) in `res`, so
    the rows after can use it; apply swaps in the real id once the tag exists."""
    plans: list[PathPlan] = []
    tags = _by_name(zen.tags)
    seen: dict[str, int] = {}
    for row in parsed.rows.get("Tags", []):
        v, errs = row.values, list(row.problems)
        name = v.get("name")
        if not name:
            if v:
                problems.append(Problem(f"{row.where()}: no tag name.", "Tags"))
            continue
        name = str(name)
        plan = PathPlan(name, row.number, "—", errors=errs, sheet="Tags")
        plans.append(plan)
        if "," in name:
            errs.append("one tag per row: a tag name can't hold a comma")
        if name in seen:
            errs.append(f"tag “{name}” repeats row {seen[name]}")
        seen.setdefault(name, row.number)
        if errs:
            continue
        step = Step("tag", name)
        body: dict[str, Any] = {"name": name}
        if v.get("vip") is not None:
            body["vip"] = bool(v["vip"])
        current = tags.get(name)
        plan.steps = [step]
        if current is None:
            step.body = body
            placeholder = -(len(res.new_tags) + 1)
            res.new_tags[placeholder] = name
            res.tag_ids[name] = placeholder
            res.tag_names[placeholder] = name
            continue
        step.zen_id, step.action = current.get("id"), UNCHANGED
        if "vip" in body and body["vip"] != (_bool(current.get("vip")) or False):
            _cmp(step, "Priority", _bool(current.get("vip")) or False, body["vip"], _yes)
            step.body, step.action = {"vip": body["vip"]}, UPDATE
    return plans


def _yes(b: Any) -> str:
    return "Yes" if b else "No"


def _plan_infra(parsed: Parsed, zen: ZenState, res: _Resolver, problems: list[str]):
    """Plans for the Clusters and Broadcasters rows, and the names this workbook creates."""
    from app.zen.workbook import (
        AUTH_MODES,
        BROADCASTER_ROLES,
        DEFAULT_HTTP_PORT,
        DTLS_MODES,
        cluster_profile_id,
        cluster_type,
    )

    plans: list[PathPlan] = []
    clusters = _by_name(zen.clusters)
    bxs = _by_name(zen.broadcasters)
    prefixes = {str(c.get("dns_prefix") or "").lower() for c in zen.clusters} - {""}
    new_clusters: dict[str, Step] = {}
    on_sheet: set[str] = set()  # every cluster named on the Clusters sheet
    new_bx: set[str] = set()
    remote = _ids_by_name(zen.remote_access)

    for row in parsed.rows.get("Clusters", []):
        v, errs = row.values, list(row.problems)
        name = v.get("name")
        if not name:
            if v:
                problems.append(Problem(f"{row.where()}: no cluster name.", "Clusters"))
            continue
        plan = PathPlan(str(name), row.number, str(name), errors=errs, sheet="Clusters")
        plans.append(plan)
        on_sheet.add(str(name))
        kind = v.get("type")
        step = Step("cluster", str(name))
        current = clusters.get(name)
        manual = kind == "Manual"
        body: dict[str, Any] = {"name": name}
        if v.get("tags"):
            body["resource_tag_ids"] = res.tags(v["tags"], errs)
        if v.get("auth_mode") is not None:
            if v["auth_mode"] not in AUTH_MODES:
                errs.append(f"Auth mode “{v['auth_mode']}” isn't one of the choices")
            body["auth_mode"] = AUTH_MODES.get(v["auth_mode"])
        if v.get("dtls") is not None:
            if v["dtls"] not in DTLS_MODES:
                errs.append(f"DTLS “{v['dtls']}” isn't one of the choices")
            body["dtls"] = DTLS_MODES.get(v["dtls"])
        if v.get("http_port") is not None:
            body["http_streaming_port"] = v["http_port"]
        if v.get("auth_password"):
            body["auth_param"] = v["auth_password"]
        if v.get("log_scte") is not None:
            body["configure_scte_reports"] = bool(v["log_scte"])
        if v.get("alerting_profile"):
            body["alerting_profile_id"] = res.profile_ids.get(v["alerting_profile"])
            if body["alerting_profile_id"] is None:
                errs.append(f"alerting profile “{v['alerting_profile']}” isn't in ZEN")
        if current is not None:
            step.zen_id, step.action = current.get("id"), UNCHANGED
            if cluster_type(current) != "Manual" or not manual:
                plan.steps = [step]  # cloud clusters are only checked to exist
                continue
            step.body = {k: body[k] for k in _CLUSTER_UPDATE if body.get(k) is not None}
            if "resource_tag_ids" in step.body and set(step.body["resource_tag_ids"]) != _tag_ids(
                current
            ):
                step.changes.append(
                    Change(
                        "Access tags",
                        res.tag_label(_tag_ids(current)),
                        res.tag_label(step.body["resource_tag_ids"]),
                    )
                )
            for key, label in (("auth_mode", "Auth mode"), ("dtls", "DTLS")):
                _cmp(step, label, current.get(key), step.body.get(key))
            _cmp(
                step,
                "HTTP port",
                current.get("http_streaming_port"),
                step.body.get("http_streaming_port"),
            )
            if "configure_scte_reports" in current:
                _cmp(
                    step,
                    "Log SCTE-35",
                    _bool(current["configure_scte_reports"]) or False,
                    step.body.get("configure_scte_reports"),
                    _yes,
                )
            else:  # not in this reply: unknown, so never a change (and never re-sent)
                step.body.pop("configure_scte_reports", None)
            if _knows_profile(current):
                _cmp(
                    step,
                    "Alerting profile",
                    cluster_profile_id(current),
                    step.body.get("alerting_profile_id"),
                    res.profile_label,
                )
            else:  # not in this reply: unknown, so never a change (and never re-sent)
                step.body.pop("alerting_profile_id", None)
            if "auth_param" in step.body and step.body["auth_param"] != current.get("auth_param"):
                step.changes.append(Change("Global password", "•••", "new value"))
            if step.changes:
                step.action = UPDATE
            else:
                step.body = {}
            plan.steps = [step]
            continue
        aws = kind == "AWS"
        if not manual and not aws:
            errs.append(
                f"{kind or 'this'} clusters are created in ZEN Master (cloud settings); "
                "create it there, then plan again"
            )
            continue
        if aws:
            body.update(_aws_cluster_body(v, zen, errs))
            step.subtype = "aws"
        else:
            step.subtype = "manual"
        if not body.get("resource_tag_ids"):
            errs.append("Access tags: a new cluster needs at least one tag")
        if body.get("dtls") is None:
            errs.append("DTLS is required for a new cluster")
        body.setdefault("auth_mode", "zen")
        if body["auth_mode"] == "password" and not body.get("auth_param"):
            errs.append("Auth mode Global password needs a Global password")
        body.setdefault("http_streaming_port", DEFAULT_HTTP_PORT)
        prefix = dns_slug(str(v.get("dns_prefix") or name))
        if not prefix:
            errs.append("DNS prefix is empty")
        elif prefix in prefixes:
            errs.append(f"DNS prefix “{prefix}” is already used by another cluster")
        prefixes.add(prefix)
        body["dns_prefix"] = prefix
        step.body = body
        plan.steps = [step]
        if not errs:
            new_clusters[str(name)] = step

    for row in parsed.rows.get("Broadcasters", []):
        v, errs = row.values, list(row.problems)
        name = v.get("name")
        if not name:
            if v:
                problems.append(Problem(f"{row.where()}: no broadcaster name.", "Broadcasters"))
            continue
        plan = PathPlan(
            str(name), row.number, str(v.get("cluster") or "—"), errors=errs, sheet="Broadcasters"
        )
        plans.append(plan)
        step = Step("broadcaster", str(name))
        cluster = v.get("cluster")
        cluster_id = res.cluster_ids.get(cluster)
        if cluster_id is None and cluster not in new_clusters:
            errs.append(
                f"cluster “{cluster}” has errors on the Clusters sheet"
                if cluster in on_sheet
                else f"cluster “{cluster}” isn't in ZEN or on the Clusters sheet"
            )
            continue
        # ZEN launches a cloud cluster's broadcasters itself (EC2 instances and
        # the like, billed to the cloud account): never from a workbook row.
        cloud = (
            cluster_type(clusters[cluster]) != "Manual"
            if cluster in clusters
            else new_clusters[cluster].subtype != "manual"
        )
        if cloud:
            errs.append(
                f"cluster “{cluster}” is a cloud cluster: ZEN Master launches its broadcasters "
                "(add them there, not from the workbook)"
            )
            continue
        role = v.get("role") or "Primary"
        if role not in BROADCASTER_ROLES:
            errs.append(f"Role “{role}” isn't one of the choices")
        body = {
            "name": name,
            "broadcaster_cluster_id": cluster_id,
            "is_backup": BROADCASTER_ROLES.get(role, False),
        }
        for key, col in (("streaming_ip", "public_ip"), ("private_ip", "private_ip")):
            if v.get(col):
                body[key] = str(v[col]).strip()
        if v.get("api_user"):
            body["api_user"] = v["api_user"]
        if v.get("api_password"):
            body["api_password"] = v["api_password"]
        if v.get("remote_access"):
            key_id = remote.get(v["remote_access"])
            if key_id is None:
                errs.append(
                    zen.remote_access_error
                    or f"SSH key “{v['remote_access']}” isn't in ZEN (Configuration → SSH Security & Keys)"
                )
            body["remote_access_key_id"] = key_id
        current = bxs.get(name)
        step.body = body
        plan.steps = [step]
        if current is None:
            for col, label in (
                ("api_user", "API user"),
                ("api_password", "API password"),
                ("remote_access", "Remote access key"),
            ):
                if not v.get(col):
                    errs.append(f"{label} is required for a new broadcaster")
            if not errs:
                new_bx.add(str(name))
            continue
        step.zen_id, step.action = current.get("id"), UPDATE
        if current.get("broadcaster_cluster_id") != cluster_id:
            step.fail("it's in another cluster in ZEN; ZEN can't move a broadcaster")
            continue
        st = current.get("status") if isinstance(current.get("status"), dict) else {}
        _cmp(
            step, "Public IP", current.get("streaming_ip") or st.get("ip"), body.get("streaming_ip")
        )
        _cmp(step, "Private IP", current.get("private_ip"), body.get("private_ip"))
        _cmp(
            step,
            "Role",
            _bool(current.get("is_backup")) or False,
            body["is_backup"],
            lambda b: "Backup" if b else "Primary",
        )
        _cmp(step, "API user", current.get("api_user"), body.get("api_user"))
        if "api_password" in body and body["api_password"] != current.get("api_password"):
            step.changes.append(Change("API password", "•••", "new value"))
        if "remote_access_key_id" in body:
            _cmp(
                step,
                "Remote access key",
                current.get("remote_access_key_id"),
                body["remote_access_key_id"],
            )
        if not step.changes:
            step.action, step.body = UNCHANGED, {}
    return plans, set(new_clusters), new_bx


def make_plan(parsed: Parsed, zen: ZenState, account: str) -> Plan:
    problems = list(parsed.problems) + list(zen.lookup_errors)
    res = _Resolver(zen)
    tag_rows = _plan_tags(parsed, zen, res, problems)
    infra, creating, new_bx = _plan_infra(parsed, zen, res, problems)
    infra = tag_rows + infra
    defaults = _plan_defaults(parsed, res, problems, creating)

    sources = _by_name(zen.sources)
    channels = _by_name(zen.channel_groups.get("delivery", []))
    channels_by_id = {c["id"]: c for c in zen.channel_groups.get("delivery", []) if c.get("id")}
    targets = _by_name(zen.target_groups.get("srt", []))
    other_channels = {
        str(c.get("name")): k
        for k, rows in zen.channel_groups.items()
        if k != "delivery"
        for c in rows
    }
    other_targets = {
        str(t.get("name")): k for k, rows in zen.target_groups.items() if k != "srt" for t in rows
    }

    # Every source the sheet names, and whether its row demuxes: a demux source's
    # MPTS source may sit on a later row.
    sheet_sources: dict[str, bool] = {}
    sheet_clusters: dict[str, str | None] = {}  # each source's cluster, for Push from
    for row in parsed.rows["Paths"]:
        name = row.values.get("source")
        if name is not None:
            sheet_clusters.setdefault(name, row.values.get("cluster"))
            sheet_sources[name] = sheet_sources.get(name, False) or bool(
                row.values.get("source_demux")
            )

    seen_path: dict[str, int] = {}
    seen: dict[str, dict[str, tuple[int, dict, Step]]] = {"source": {}, "channel": {}}
    seen_target: dict[str, int] = {}
    listeners: list[_Listener] = []
    paths: list[PathPlan] = []

    for row in parsed.rows["Paths"]:
        v = row.values
        plan = PathPlan(
            str(v.get("path") or f"row {row.number}"), row.number, str(v.get("cluster") or "—")
        )
        paths.append(plan)
        errs = plan.errors
        errs.extend(row.problems)
        is_demux = v.get("source_demux") is not None or v.get("source_program") is not None
        # A Zixi pull's port defaults to the broadcaster's own (2088); a Zixi push has none.
        zixi_row = SOURCE_MODES.get(v.get("source_mode")) in (ZIXI_PULL, ZIXI_PUSH)
        for c in SHEETS["Paths"]:
            if c.required and v.get(c.key) is None:
                if (is_demux and c.key in _NOT_FOR_DEMUX) or (zixi_row and c.key == "source_port"):
                    continue
                errs.append(f"{c.header} is required")
        # A row is a source, a source and its channel, or a whole path.
        has_channel = v.get("channel") is not None
        has_target = has_channel and v.get("target") is not None
        if v.get("target") is not None and not has_channel:
            errs.append("a target needs a Channel name")
        elif has_target and v.get("target_port") is None:
            errs.append("Target port is required")
        if v.get("path"):
            if v["path"] in seen_path:
                errs.append(f"Path ID repeats row {seen_path[v['path']]}")
            seen_path.setdefault(v["path"], row.number)
        d = defaults.get(v.get("cluster"))
        if v.get("cluster") and d is None:
            errs.append(f"cluster “{v['cluster']}” has no Defaults row")
        elif d and d.get("broken"):
            errs.append(f"cluster “{v['cluster']}”'s Defaults row has errors (see above)")
        if v.get("source") is None or d is None or errs:
            continue
        if d.get("waits"):
            plan.waits = f"cluster {v['cluster']} is created by this workbook"
            continue

        eff = dict(v)
        for key in DEFAULTED:
            if eff.get(key) is None:
                eff[key] = d.get(key)
        if eff.get("source_broadcaster") in new_bx:
            plan.waits = f"broadcaster {eff['source_broadcaster']} is created by this workbook"
            continue
        if v.get("tags"):
            eff["tag_ids"] = res.tags(v["tags"], errs)
            if not eff["tag_ids"] and not errs:
                errs.append("Access tags has no tag names")
        else:
            eff["tag_ids"] = d.get("tag_ids")
        for key in (
            "cluster_id",
            "profile_id",
            "channel_broadcaster",
            "reassignment_protection",
            "termination_protection",
            "enabled",
        ):
            eff[key] = d.get(key)
        mpts = v.get("source_demux")
        demux = mpts is not None or v.get("source_program") is not None
        if demux:
            _check_demux(v, sheet_sources, sources, errs)
        for key, allowed in (("source_mode", SOURCE_MODES), ("target_mode", TARGET_MODES)):
            if (key == "target_mode" and not has_target) or (key == "source_mode" and demux):
                continue
            if eff.get(key) not in allowed:
                errs.append(f"{key.replace('_', ' ')} “{eff.get(key)}” isn't one of the choices")
        if eff.get("target_encryption") not in (None, "none", "aes128", "aes192", "aes256"):
            errs.append(f"target encryption “{eff['target_encryption']}” isn't one of the choices")
        if eff.get("target_pid_mapping") and has_target:
            eff["pid_profile_id"] = res.pid_ids.get(eff["target_pid_mapping"])
            if eff["pid_profile_id"] is None:
                errs.append(f"PID mapping profile “{eff['target_pid_mapping']}” isn't in ZEN")
        pid = eff.get("target_scte35_pid")
        if pid is not None and not SCTE35_PID_MIN <= pid <= SCTE35_PID_MAX:
            errs.append(f"SCTE-35 PID must be {SCTE35_PID_MIN}–{SCTE35_PID_MAX}")
        if not demux and SOURCE_MODES.get(eff.get("source_mode")) == ZIXI_PUSH and not errs:
            _check_push(v, eff, sheet_clusters, sources, res, errs)
            if not errs and eff.get("push_broadcaster_id") is None:
                plan.waits = (
                    f"its Push from source {v['source_push_from']} is created by this "
                    "workbook; plan again after applying it"
                )
                continue
        if errs:
            continue

        # Source and channel: several rows may share one, if they agree.
        step_errs: list[str] = []
        shared: dict[str, Step] = {}
        for kind in ("source", "channel") if has_channel else ("source",):
            name = eff[kind]
            prior = seen[kind].get(name)
            if prior:
                first_row, first_eff, first_step = prior
                diff = [k for k in _SHARED_KEYS[kind] if first_eff.get(k) != eff.get(k)]
                if diff:
                    errs.append(
                        f"{kind} “{name}” also on row {first_row} with different "
                        + ", ".join(k.replace("_", " ") for k in diff)
                    )
                else:
                    shared[kind] = first_step
        if errs:
            continue
        if "source" in shared:
            src = Step(
                "source",
                eff["source"],
                shared["source"].action,
                shared["source"].zen_id,
                shared_with=seen["source"][eff["source"]][0],
            )
            src_real = shared["source"]
        elif demux:
            mpts_id = (sources.get(mpts) or {}).get("id")
            current = sources.get(eff["source"])
            src = src_real = _plan_demux_source(eff, current, mpts, mpts_id, res, step_errs)
            seen["source"][eff["source"]] = (row.number, eff, src)
        else:
            src = src_real = _plan_source(eff, sources.get(eff["source"]), res, step_errs)
            seen["source"][eff["source"]] = (row.number, eff, src)
        source_mode = None if demux else SOURCE_MODES[eff["source_mode"]]
        if "source" not in shared and source_mode in LISTENING_MODES:
            bx = src.body.get("target_broadcaster_id")
            listeners.append(
                _Listener(
                    "source",
                    eff["source"],
                    eff["cluster"],
                    bx if isinstance(bx, int) and bx > 0 else None,
                    eff["source_port"],
                    src,
                    src.body.get("multicast_address"),
                )
            )
        if not has_channel:
            plan.steps = [src]
            errs.extend(step_errs)
            continue
        if "channel" in shared:
            ch = Step(
                "channel",
                eff["channel"],
                shared["channel"].action,
                shared["channel"].zen_id,
                shared_with=seen["channel"][eff["channel"]][0],
            )
            ch_real = shared["channel"]
        else:
            if eff["channel"] in other_channels:
                ch = ch_real = Step("channel", eff["channel"])
                ch.fail(
                    f"a channel with this name exists as a {other_channels[eff['channel']]} channel"
                )
            else:
                ch = ch_real = _plan_channel(eff, channels.get(eff["channel"]), src_real, res)
            seen["channel"][eff["channel"]] = (row.number, eff, ch)
        if not has_target:
            plan.steps = [src, ch]
            errs.extend(step_errs)
            continue
        if eff["target"] in seen_target:
            tg = Step("target", eff["target"])
            tg.fail(f"target name repeats row {seen_target[eff['target']]}")
        elif eff["target"] in other_targets:
            tg = Step("target", eff["target"])
            tg.fail(f"a target with this name exists as a {other_targets[eff['target']]} target")
        else:
            tg = _plan_target(
                eff, targets.get(eff["target"]), ch_real, channels_by_id, res, step_errs
            )
        seen_target.setdefault(eff["target"], row.number)
        if TARGET_MODES[eff["target_mode"]] and tg.action != ERROR:
            listeners.append(
                _Listener("target", eff["target"], eff["cluster"], None, eff["target_port"], tg)
            )
        plan.steps = [src, ch, tg]
        errs.extend(step_errs)

    _hold_demux_of_broken_mpts(parsed, paths, sources, listeners)
    _hold_push_of_broken_sources(parsed, paths)
    paths.extend(
        _plan_targets_sheet(
            parsed,
            defaults,
            res,
            channels,
            channels_by_id,
            targets,
            other_targets,
            paths,
            seen,
            seen_target,
            listeners,
        )
    )
    _check_ports(listeners, zen, res)
    named = {
        "source": set(seen["source"]),
        "channel": set(seen["channel"]),
        "target": set(seen_target),
    }
    not_in_sheet = sorted(
        [
            ("source", str(s.get("name")), s.get("id"))
            for s in zen.sources
            if source_family(s) and str(s.get("name")) not in named["source"]
        ]
        + [
            ("channel", str(c.get("name")), c.get("id"))
            for c in zen.channel_groups.get("delivery", [])
            if str(c.get("name")) not in named["channel"]
        ]
        + [
            ("target", str(t.get("name")), t.get("id"))
            for t in zen.target_groups.get("srt", [])
            if str(t.get("name")) not in named["target"]
        ],
        key=lambda x: (x[0], x[1].lower()),
    )
    paths.sort(key=lambda p: (ACTION_ORDER[p.action], p.row))
    infra.sort(key=lambda p: (_SHEET_ORDER.get(p.sheet, 9), p.row))
    if res.new_tags:
        for p in [*infra, *paths]:
            for st in p.steps:
                ids = st.body.get("resource_tag_ids")
                if st.action != ERROR and ids and all(i in res.new_tags for i in ids):
                    st.messages.append(ONLY_NEW_TAGS)
                    break  # once per row
    return Plan(account, paths, problems, not_in_sheet, infra, new_tags=dict(res.new_tags))


def _hold_demux_of_broken_mpts(
    parsed: Parsed, paths: list[PathPlan], sources: dict[str, dict], listeners: list[_Listener]
) -> None:
    """A demux row whose MPTS source is only on this sheet, on rows that all have errors,
    can't be created: apply would send it without the MPTS. Mark it, and every row that
    shares its source, so the plan says so instead of apply failing."""
    values = {row.number: row.values for row in parsed.rows["Paths"]}
    by_source: dict[str, list[PathPlan]] = {}
    for plan in paths:
        name = values.get(plan.row, {}).get("source")
        if name is not None:
            by_source.setdefault(name, []).append(plan)
    broken = {
        name: rows[0].row
        for name, rows in by_source.items()
        if name not in sources and all(p.errors for p in rows)
    }
    held: set[int] = set()
    for plan in paths:
        v = values.get(plan.row, {})
        mpts = v.get("source_demux")
        if plan.errors or mpts not in broken:
            continue
        for other in by_source.get(v.get("source"), [plan]):
            if other.errors:
                continue
            other.errors.append(f"its MPTS source “{mpts}” has errors on Paths row {broken[mpts]}")
            held.update(id(st) for st in other.steps)
            other.steps = []
    listeners[:] = [item for item in listeners if id(item.step) not in held]


def _plan_targets_sheet(
    parsed: Parsed,
    defaults: dict[str, dict],
    res: _Resolver,
    channels: dict[str, dict],
    channels_by_id: dict[int, dict],
    targets: dict[str, dict],
    other_targets: dict[str, str],
    path_plans: list[PathPlan],
    seen: dict[str, dict[str, tuple[int, dict, Step]]],
    seen_target: dict[str, int],
    listeners: list[_Listener],
) -> list[PathPlan]:
    """The Targets sheet: one target per row, starting on a channel from Paths or ZEN."""
    by_row = {p.row: p for p in path_plans}
    channel_row: dict[str, int] = {}  # a channel's first Paths row
    for row in parsed.rows["Paths"]:
        name = row.values.get("channel")
        if name is not None:
            channel_row.setdefault(name, row.number)
    on_sheet: dict[str, int] = {}
    out: list[PathPlan] = []
    for row in parsed.rows.get("Targets", []):
        v = row.values
        plan = PathPlan(
            str(v.get("target") or f"row {row.number}"),
            row.number,
            str(v.get("cluster") or "—"),
            sheet="Targets",
        )
        out.append(plan)
        errs = plan.errors
        errs.extend(row.problems)
        for c in SHEETS["Targets"]:
            if c.required and v.get(c.key) is None:
                errs.append(f"{c.header} is required")
        d = defaults.get(v.get("cluster"))
        if v.get("cluster") and d is None:
            errs.append(f"cluster “{v['cluster']}” has no Defaults row")
        elif d and d.get("broken"):
            errs.append(f"cluster “{v['cluster']}”'s Defaults row has errors (see above)")
        if d is None or errs:
            continue
        if d.get("waits"):
            plan.waits = f"cluster {v['cluster']} is created by this workbook"
            continue

        eff = dict(v)
        for key in DEFAULTED:
            if eff.get(key) is None:
                eff[key] = d.get(key)
        if v.get("tags"):
            eff["tag_ids"] = res.tags(v["tags"], errs)
            if not eff["tag_ids"] and not errs:
                errs.append("Access tags has no tag names")
        else:
            eff["tag_ids"] = d.get("tag_ids")
        for key in (
            "cluster_id",
            "profile_id",
            "reassignment_protection",
            "termination_protection",
            "enabled",
        ):
            eff[key] = d.get(key)
        if eff.get("target_mode") not in TARGET_MODES:
            errs.append(f"target mode “{eff.get('target_mode')}” isn't one of the choices")
        if eff.get("target_encryption") not in (None, "none", "aes128", "aes192", "aes256"):
            errs.append(f"target encryption “{eff['target_encryption']}” isn't one of the choices")
        if eff.get("target_pid_mapping"):
            eff["pid_profile_id"] = res.pid_ids.get(eff["target_pid_mapping"])
            if eff["pid_profile_id"] is None:
                errs.append(f"PID mapping profile “{eff['target_pid_mapping']}” isn't in ZEN")
        pid = eff.get("target_scte35_pid")
        if pid is not None and not SCTE35_PID_MIN <= pid <= SCTE35_PID_MAX:
            errs.append(f"SCTE-35 PID must be {SCTE35_PID_MIN}–{SCTE35_PID_MAX}")

        # The starting channel: planned on Paths, or already in ZEN.
        ch_name, cluster = v["channel"], v["cluster"]
        ch_step: Step | None = None
        prow = channel_row.get(ch_name)
        if prow is not None:
            first = seen["channel"].get(ch_name)
            if by_row[prow].waits:
                plan.waits = f"its channel {ch_name} waits (Paths row {prow})"
                continue
            if by_row[prow].errors or first is None:
                errs.append(f"its channel “{ch_name}” has errors on Paths row {prow}")
            elif first[1].get("cluster") != cluster:
                errs.append(f"channel “{ch_name}” is on cluster {first[1].get('cluster')}")
            elif first[2].action == ERROR:
                errs.append(f"its channel “{ch_name}” has errors on Paths row {first[0]}")
            else:
                ch_step = first[2]
        elif ch_name in channels:
            have = channels[ch_name]
            on = res.cluster_names.get(have.get("broadcaster_cluster_id"))
            if on != cluster:
                errs.append(f"channel “{ch_name}” is on cluster {on or '?'} in ZEN")
            else:
                ch_step = Step("channel", ch_name, UNCHANGED, have.get("id"))
        else:
            errs.append(f"channel “{ch_name}” isn't on the Paths sheet or in ZEN")
        if errs or ch_step is None:
            continue

        name = v["target"]
        step_errs: list[str] = []
        if name in seen_target:
            tg = Step("target", name)
            tg.fail(f"target name is also on Paths row {seen_target[name]}")
        elif name in on_sheet:
            tg = Step("target", name)
            tg.fail(f"target name repeats Targets row {on_sheet[name]}")
        elif name in other_targets:
            tg = Step("target", name)
            tg.fail(f"a target with this name exists as a {other_targets[name]} target")
        else:
            tg = _plan_target(
                eff, targets.get(name), ch_step, channels_by_id, res, step_errs, starting=True
            )
            if tg.action == CREATE and ch_step.zen_id is None:
                tg.after = ch_name  # apply creates the channel first
            if tg.action == CREATE:
                tg.messages.append(f"starts on {ch_name}")
        on_sheet.setdefault(name, row.number)
        if TARGET_MODES[eff["target_mode"]] and tg.action != ERROR:
            listeners.append(_Listener("target", name, cluster, None, eff["target_port"], tg))
        plan.steps = [tg]
        errs.extend(step_errs)
    # Every target the workbook names, for "in ZEN but not in the workbook".
    for name, r in on_sheet.items():
        seen_target.setdefault(name, r)
    return out


def _check_push(
    v: dict[str, Any],
    eff: dict[str, Any],
    sheet_clusters: dict[str, str | None],
    zen_sources: dict[str, dict],
    res: _Resolver,
    errs: list[str],
) -> None:
    """A Zixi push row: the source it carries is on another cluster and, once in ZEN,
    pinned to one broadcaster with a stream ID. Sets eff["push_broadcaster_id"] and
    eff["push_input_id"]; leaves them None while this workbook still creates the source."""
    eff["push_broadcaster_id"] = eff["push_input_id"] = None
    given = [c.header for c in SHEETS["Paths"] if c.key in _NOT_FOR_PUSH and v.get(c.key)]
    if given:
        errs.append("a Zixi push source takes no " + ", ".join(given) + "; leave them blank")
    origin = v.get("source_push_from")
    if origin is None:
        errs.append("a Zixi push source needs Push from: the source it carries")
        return
    if origin == v.get("source"):
        errs.append("a source can't push itself")
        return
    have = zen_sources.get(origin)
    if have is None:
        if origin not in sheet_clusters:
            errs.append(f"Push from “{origin}” isn't a source on this sheet or in ZEN")
        elif sheet_clusters[origin] == v.get("cluster"):
            errs.append(f"Push from “{origin}” is on this row's cluster; a push crosses clusters")
        return  # on the sheet only: the row waits for it
    if have.get("broadcaster_cluster_id") == eff.get("cluster_id"):
        errs.append(f"Push from “{origin}” is on this row's cluster; a push crosses clusters")
    bx = have.get("target_broadcaster_id")
    if not isinstance(bx, int) or bx <= 0:
        errs.append(
            f"Push from “{origin}” isn't on one named broadcaster in ZEN; "
            "a push needs the broadcaster that sends it"
        )
    stream = have.get("stream_id") or have.get("input_id")
    if not stream:
        errs.append(f"Push from “{origin}” has no stream ID in ZEN yet")
    if not errs:
        eff["push_broadcaster_id"], eff["push_input_id"] = bx, str(stream)


def _hold_push_of_broken_sources(parsed: Parsed, paths: list[PathPlan]) -> None:
    """A Zixi push row waiting for a source that this sheet can't create (every row
    naming it has errors) would wait forever: make it an error instead."""
    values = {row.number: row.values for row in parsed.rows["Paths"]}
    broken: dict[str, int] = {}
    fine: set[str] = set()
    for plan in paths:
        name = values.get(plan.row, {}).get("source")
        if name is None:
            continue
        if plan.errors:
            broken.setdefault(name, plan.row)
        else:
            fine.add(name)
    for plan in paths:
        origin = values.get(plan.row, {}).get("source_push_from")
        if plan.waits and origin in broken and origin not in fine:
            plan.errors.append(
                f"its Push from source “{origin}” has errors on Paths row {broken[origin]}"
            )


def _check_demux(
    v: dict[str, Any], sheet_sources: dict[str, bool], zen_sources: dict[str, dict], errs: list[str]
) -> None:
    """A demux row's own cells: its MPTS source exists and isn't a demux, a program
    number, and nothing that only an input source has."""
    mpts, program = v.get("source_demux"), v.get("source_program")
    if mpts is None:
        errs.append("Demux program needs Demux from: the MPTS source's name")
    elif mpts == v.get("source"):
        errs.append("a source can't demux itself")
    elif mpts in sheet_sources:
        if sheet_sources[mpts]:
            errs.append(f"Demux from “{mpts}” is a demux source itself; name the MPTS source")
    elif mpts in zen_sources:
        if source_family(zen_sources[mpts]) == "demux":
            errs.append(f"Demux from “{mpts}” is a demux source itself; name the MPTS source")
    else:
        errs.append(f"Demux from “{mpts}” isn't a source on this sheet or in ZEN")
    if program is None:
        if mpts is not None:
            errs.append("a demux source needs Demux program")
    elif not 1 <= program <= DEMUX_PROGRAM_MAX:
        errs.append(f"Demux program must be 1–{DEMUX_PROGRAM_MAX}")
    given = [c.header for c in SHEETS["Paths"] if c.key in _NOT_FOR_DEMUX and v.get(c.key)]
    if given:
        errs.append("a demux source takes no " + ", ".join(given) + "; leave them blank")


_SHEET_ORDER = {"Tags": 0, "Clusters": 1, "Broadcasters": 2}


@dataclass
class _Listener:
    kind: str  # source or target
    name: str
    cluster: str | None
    broadcaster: int | None  # a source's named broadcaster
    port: int | None
    step: Step | None = None  # None: already in ZEN and not in the sheet
    group: str | None = None  # a UDP/RTP source's multicast group; None: unicast


def _check_ports(listeners: list[_Listener], zen: ZenState, res: _Resolver) -> None:
    """Listener port clashes.

    A Listener, UDP or RTP source listens on its named broadcaster, so two
    on one broadcaster can't share a port, unless they're on different
    multicast groups. A Listener target listens wherever its
    channel runs, which can be any broadcaster in the cluster, so targets
    need ports unique across the cluster. A source and a target on the same
    port in one cluster clash only if they land on the same broadcaster, so
    that is a warning, not an error.
    """
    in_sheet = {(item.kind, item.name) for item in listeners}
    existing: list[_Listener] = []
    for s in zen.sources:
        family = source_family(s)
        listens = family in IP_MODES or (family == "srt" and s.get("srt_mode") == "push")
        if not listens or ("source", str(s.get("name"))) in in_sheet:
            continue
        bx = s.get("target_broadcaster_id")
        existing.append(
            _Listener(
                "source",
                str(s.get("name")),
                res.cluster_names.get(s.get("broadcaster_cluster_id")),
                bx if isinstance(bx, int) and bx > 0 else None,
                s.get("listening_port"),
                group=(s.get("multicast_address") or None) if family in IP_MODES else None,
            )
        )
    ch_cluster = {
        c.get("id"): res.cluster_names.get(c.get("broadcaster_cluster_id"))
        for c in zen.channel_groups.get("delivery", [])
    }
    for t in zen.target_groups.get("srt", []):
        if not _bool(t.get("pull_mode")) or ("target", str(t.get("name"))) in in_sheet:
            continue
        existing.append(
            _Listener(
                "target",
                str(t.get("name")),
                ch_cluster.get(t.get("passthrough_channel_id")),
                None,
                t.get("port"),
            )
        )
    everyone = [x for x in listeners + existing if x.port and x.cluster]

    def bx_name(i: int) -> str:
        return res.bx_names.get(i, f"#{i}")

    for item in listeners:
        if item.step is None or not item.port:
            continue
        if item.kind == "source":
            if item.broadcaster is None:
                continue
            others = [
                x.name
                for x in everyone
                if x is not item
                and x.kind == "source"
                and x.broadcaster == item.broadcaster
                and x.port == item.port
                and x.group == item.group
            ]
            if others:
                item.step.fail(
                    f"listening port {item.port} on broadcaster {bx_name(item.broadcaster)} is "
                    "also used by " + ", ".join(sorted(set(others)))
                )
        else:
            others = [
                x.name
                for x in everyone
                if x is not item
                and x.kind == "target"
                and x.cluster == item.cluster
                and x.port == item.port
            ]
            if others:
                item.step.fail(
                    f"listening port {item.port} in cluster {item.cluster} is also used by "
                    + ", ".join(sorted(set(others)))
                )
                continue
            sources = [
                x
                for x in everyone
                if x.kind == "source"
                and x.cluster == item.cluster
                and x.port == item.port
                and x.group is None
            ]
            if sources:
                where = sorted(
                    {
                        f"{x.name}" + (f" on {bx_name(x.broadcaster)}" if x.broadcaster else "")
                        for x in sources
                    }
                )
                item.step.messages.append(
                    f"Warning: source {', '.join(where)} also listens on port {item.port}. "
                    "If this target's channel runs on that broadcaster, one of them can't "
                    "use the port."
                )
