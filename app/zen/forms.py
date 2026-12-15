"""Create and edit forms generated from ZEN Master's API spec.

form_schemas.json (built by scripts/build_form_schemas.py) lists, per create
and update endpoint, every body field with its type, whether it's required,
enum, default, range, constant value, special values and help text. This
module turns submitted form values into a request body, computes what an
edit changes, and masks secrets for the audit log.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from app.zen.catalog import SOURCE, subtype_label

SCHEMA_FILE = Path(__file__).with_name("form_schemas.json")
FIELD_PREFIX = "f:"
MASK = "••••••"

# Fields whose values come from a list: field name → lookup key.
LOOKUP_FIELDS = {
    "broadcaster_cluster_id": "clusters",
    "target_broadcaster_id": "broadcasters",
    "broadcaster_id": "broadcasters",
    "resource_tag_ids": "tags",
    "alerting_profile_id": "event_profiles",
    "transcode_profile_id": "transcoding_profiles",
    "transcoding_profile_id": "transcoding_profiles",
    "aws_account_id": "aws_accounts",
    "pid_mapping_profile_id": "pid_mapping_profiles",
    "pass_through_pid_map_profile_id": "pid_mapping_profiles",
    "source_id": "sources",
    "transcode_source_id": "sources",
    "transcoded_source_id": "sources",
}
# Lookup key → ZEN Master list path ("sources" comes from the console's copy).
LOOKUP_PATHS = {
    "clusters": "/clusters",
    "broadcasters": "/broadcasters",
    "tags": "/tags",
    "event_profiles": "/events/profiles",
    "transcoding_profiles": "/transcoding_profiles",
    "aws_accounts": "/aws_accounts",
    "pid_mapping_profiles": "/pid_mapping",
    # A broadcaster's remote_access_key_id is one of these SSH tunnel keys
    # (ZEN Master: Configuration → SSH Security & Keys), not a Remote Access
    # profile (/remote_access).
    "ssh_keys": "/access_keys",
}
LOOKUP_TTL_SECONDS = 60

# A pass-through channel's sources, picked as one primary source.
SOURCE_PICK = "source_pick"

# Words shown in capitals in generated labels.
_UPPER = {
    "id",
    "ids",
    "srt",
    "rist",
    "rtmp",
    "udp",
    "rtp",
    "ndi",
    "hls",
    "url",
    "ip",
    "tls",
    "aws",
    "arn",
    "scte",
    "pid",
    "ttl",
    "fec",
    "tr101",
    "cdi",
    "vpc",
    "jpegxs",
    "zec",
    "dtls",
}


class FormError(ValueError):
    """Submitted values can't make a valid request; .errors maps field → message."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


@cache
def schemas() -> dict[str, Any]:
    return json.loads(SCHEMA_FILE.read_text())


def label(name: str) -> str:
    """'max_bitrate' → 'Max bitrate', 'resource_tag_ids' → 'Resource tag IDs'."""
    words = [w for w in name.replace("-", "_").split("_") if w]
    text = " ".join(
        "IDs" if w.lower() == "ids" else w.upper() if w.lower() in _UPPER else w for w in words
    )
    return text[:1].upper() + text[1:]


def type_label(kind: str, type_key: str) -> str:
    """'srtPushListener' → 'SRT Push Listener'; targets and channels use the catalog."""
    if kind != SOURCE:
        return subtype_label(kind, type_key)
    out, word = [], ""
    for ch in type_key:
        if ch.isupper() and word:
            out.append(word)
            word = ch
        else:
            word += ch
    out.append(word)
    return " ".join(w.upper() if w.lower() in _UPPER else w.capitalize() for w in out)


@dataclass
class FormSpec:
    kind: str
    type_key: str  # "srtPushListener"; for updates the subtype ("" for sources)
    path: str
    fields: list[dict[str, Any]]
    mode: str  # "create" | "update"

    @property
    def title(self) -> str:
        return type_label(self.kind, self.type_key) if self.type_key else self.kind.title()


def create_types(kind: str) -> list[tuple[str, str]]:
    """(type key, label) for every create form of a kind, by label."""
    out = [
        (key.split(":", 1)[1], type_label(kind, key.split(":", 1)[1]))
        for key in schemas()["create"]
        if key.startswith(f"{kind}:")
    ]
    return sorted(out, key=lambda t: t[1].lower())


def _with_widgets(kind: str, type_key: str, fields: list[dict]) -> list[dict]:
    out = []
    for f in fields:
        f = dict(f)
        f["label"] = label(f["name"])
        if kind == "channel" and type_key == "passthrough" and f["name"] == "sources":
            f["type"] = SOURCE_PICK
            f["label"] = "Source"
        f["lookup"] = LOOKUP_FIELDS.get(f["name"])
        out.append(f)
    return out


def create_spec(kind: str, type_key: str) -> FormSpec | None:
    entry = schemas()["create"].get(f"{kind}:{type_key}")
    if entry is None:
        return None
    return FormSpec(
        kind, type_key, entry["path"], _with_widgets(kind, type_key, entry["fields"]), "create"
    )


def update_spec(kind: str, subtype: str) -> FormSpec | None:
    key = "source" if kind == SOURCE else f"{kind}:{subtype}"
    entry = schemas()["update"].get(key)
    if entry is None:
        return None
    return FormSpec(
        kind, subtype, entry["path"], _with_widgets(kind, subtype, entry["fields"]), "update"
    )


# ---- lookups ------------------------------------------------------------------------

_LOOKUP_CACHE: dict[tuple[int, str], tuple[list[tuple[Any, str]], float]] = {}


def _options(rows: Any) -> list[tuple[Any, str]]:
    if isinstance(rows, dict):  # grouped or wrapped replies
        rows = next((v for v in rows.values() if isinstance(v, list)), [])
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and r.get("id") is not None:
            name = r.get("name") or r.get("label") or r.get("value") or f"#{r['id']}"
            out.append((r["id"], f"{name} (#{r['id']})"))
    return sorted(out, key=lambda o: o[1].lower())


def lookup_options(client, account_id: int, keys: set[str], sources: list) -> dict[str, Any]:
    """Options per lookup key; a key whose list can't be read maps to an error string."""
    out: dict[str, Any] = {}
    for key in keys:
        if key == "sources":
            out[key] = [(s.zen_id, f"{s.name} (#{s.zen_id})") for s in sources]
            continue
        cached = _LOOKUP_CACHE.get((account_id, key))
        if cached and time.monotonic() - cached[1] < LOOKUP_TTL_SECONDS:
            out[key] = cached[0]
            continue
        try:
            options = _options(client.get(LOOKUP_PATHS[key]))
        except Exception as e:  # noqa: BLE001 - shown next to the field, form still usable
            out[key] = f"Couldn't load the list: {e}"
            continue
        _LOOKUP_CACHE[(account_id, key)] = (options, time.monotonic())
        out[key] = options
    return out


def lookups_needed(spec: FormSpec) -> set[str]:
    keys = {f["lookup"] for f in spec.fields if f.get("lookup")}
    if any(f["type"] == SOURCE_PICK for f in spec.fields):
        keys.add("sources")
    return keys


# ---- values ------------------------------------------------------------------------


def _truthy(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in {"1", "true", "yes", "on"}
    return bool(v)


def display_value(f: dict, value: Any) -> Any:
    """A value from ZEN Master as the form shows it."""
    if value is None:
        return ""
    t = f["type"]
    if t == "boolean":
        return "1" if _truthy(value) else "0"
    if t == "int_list":
        return [str(v) for v in value] if isinstance(value, list) else []
    if t == "str_list":
        return "\n".join(str(v) for v in value) if isinstance(value, list) else str(value)
    if t == SOURCE_PICK:
        if isinstance(value, list):
            primary = next(
                (e for e in value if isinstance(e, dict) and _truthy(e.get("primary"))), None
            )
            entry = primary or (value[0] if value else None)
            return str(entry.get("source_id")) if isinstance(entry, dict) else ""
        return ""
    if t == "json":
        return json.dumps(value, indent=1)
    return str(value)


def current_values(spec: FormSpec, row: dict[str, Any]) -> dict[str, Any]:
    """Form values from an object as ZEN Master returns it."""
    values = {}
    for f in spec.fields:
        name = f["name"]
        value = row.get(name)
        if name == "resource_tag_ids" and value is None:
            tags = row.get("resourceTags") or row.get("resource_tags") or []
            value = [t["id"] for t in tags if isinstance(t, dict) and "id" in t]
        if f["type"] == SOURCE_PICK and value is None and row.get("source_id"):
            value = [{"source_id": row["source_id"], "primary": 1}]
        if f.get("secret"):
            values[name] = ""  # never shown; blank means unchanged
        else:
            values[name] = display_value(f, value)
    return values


def _parse_one(f: dict, raw: Any) -> tuple[bool, Any]:
    """(present, value) for one field's submitted value. Raises ValueError."""
    t = f["type"]
    if f.get("const") is not None:
        return True, f["const"]
    if t == "int_list":
        items = raw if isinstance(raw, list) else [raw]
        vals = []
        for item in items:
            for part in str(item).replace(",", " ").split():
                vals.append(int(part))
        return bool(vals), vals
    raw = "" if raw is None else str(raw)
    if raw.strip() == "":
        return False, None
    if t == "boolean":
        return True, _truthy(raw)
    if t == "integer":
        v = int(raw.strip())
    elif t == "number":
        v = float(raw.strip())
    elif t == "str_list":
        return True, [p.strip() for p in raw.replace(",", "\n").splitlines() if p.strip()]
    elif t == "json":
        return True, json.loads(raw)
    elif t == SOURCE_PICK:
        return True, [{"source_id": int(raw), "primary": True}]
    elif t == "enum":
        if raw not in [str(e) for e in f.get("enum", [])]:
            raise ValueError("pick one of the listed values")
        return True, next(e for e in f["enum"] if str(e) == raw)
    else:
        return True, raw
    if "min" in f and v < f["min"]:
        raise ValueError(f"must be at least {f['min']}")
    if "max" in f and v > f["max"]:
        raise ValueError(f"must be at most {f['max']}")
    return True, v


def submitted(form, spec: FormSpec) -> dict[str, Any]:
    """Raw submitted values by field name (lists for multi-selects)."""
    out = {}
    for f in spec.fields:
        key = FIELD_PREFIX + f["name"]
        out[f["name"]] = form.getlist(key) if f["type"] == "int_list" else form.get(key, "")
    return out


@dataclass
class Change:
    name: str
    label: str
    before: Any
    after: Any
    secret: bool = False


@dataclass
class Plan:
    body: dict[str, Any]
    changes: list[Change] = field(default_factory=list)


def build_body(spec: FormSpec, values: dict[str, Any], current: dict | None = None) -> Plan:
    """The request body for submitted values. Raises FormError.

    Create: every filled field, constants, and required fields must be there.
    Update: only fields whose value differs from `current` (the object's
    form values); a blank field means unchanged.
    """
    errors: dict[str, str] = {}
    body: dict[str, Any] = {}
    changes: list[Change] = []
    for f in spec.fields:
        name = f["name"]
        if spec.mode == "update" and f.get("const") is not None:
            continue  # constants are part of creating, not editing
        try:
            present, value = _parse_one(f, values.get(name))
        except (ValueError, json.JSONDecodeError) as e:
            errors[name] = str(e) or "invalid value"
            continue
        if spec.mode == "create":
            if not present:
                if f["required"]:
                    errors[name] = "required"
                continue
            body[name] = value
            changes.append(Change(name, f["label"], None, value, bool(f.get("secret"))))
        else:
            if not present:
                continue
            before_display = (current or {}).get(name, "")
            try:
                _, before = _parse_one(f, before_display)
            except (ValueError, json.JSONDecodeError):
                before = before_display
            if not f.get("secret") and before == value:
                continue
            if f["type"] == "int_list" and sorted(before or []) == sorted(value):
                continue
            body[name] = value
            changes.append(Change(name, f["label"], before, value, bool(f.get("secret"))))
    if errors:
        raise FormError(errors)
    return Plan(body, changes)


SECRET_WORDS = (
    "password",
    "passphrase",
    "secret",
    "token",
    "private_key",
    "rsa_private",
    "encryption_key",
    "api_key",
    "access_key",
    # Cluster and broadcaster records (the Clusters page's Raw view).
    "activation_key",
    "auth_param",
    "credentials",
    "user_data",  # a cloud cluster's start-up script
)


def _is_secret_key(key: str) -> bool:
    k = key.lower()
    if k.endswith("_key_id"):  # an id that points at a key, e.g. remote_access_key_id
        return False
    return any(w in k for w in SECRET_WORDS)


# The signed token in a zixi:// play link (view_url): zixi://__s:<token>@host...
PLAY_TOKEN_RE = re.compile(r"(__s:)[^@\s\"']+@")


# A signed token (JWT: three base64url parts, the first a JSON header). ZEN's
# broadcaster status carries one in `status.version`.
JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]+")


def mask_play_tokens(text: str) -> str:
    """Text with the token in any zixi:// play link, and any JWT, replaced by the mask."""
    return JWT_RE.sub(MASK, PLAY_TOKEN_RE.sub(rf"\g<1>{MASK}@", text))


# A "secret-looking key": "value" pair in JSON-ish text that can't be parsed,
# such as a reply cut short. The value may lack its closing quote.
SECRET_PAIR_RE = re.compile(
    r'("[^"\\]*(?:' + "|".join(SECRET_WORDS) + r')[^"\\]*"\s*:\s*")((?:[^"\\]|\\.)+)',
    re.IGNORECASE,
)


def mask_secret_pairs(text: str) -> str:
    """Text with the value of every secret-looking "key": "value" pair masked."""
    return SECRET_PAIR_RE.sub(rf"\g<1>{MASK}", text)


def _mask_deep(value: Any) -> Any:
    if isinstance(value, str):
        return mask_play_tokens(value)
    if isinstance(value, dict):
        return {
            k: (MASK if _is_secret_key(k) and v not in (None, "") else _mask_deep(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_mask_deep(v) for v in value]
    return value


def masked_data(value: Any) -> Any:
    """A copy of decoded JSON with every secret-looking key masked, at any depth."""
    return _mask_deep(value)


def masked_text(text: str) -> str:
    """A ZEN Master reply with secret-looking keys masked, for the audit log.

    Replies echo the object, passwords included. Text that isn't valid JSON
    (a reply cut short, an error page) gets its play tokens and any
    secret-looking "key": "value" pairs masked in place.
    """
    try:
        return json.dumps(_mask_deep(json.loads(text)), sort_keys=True, ensure_ascii=False)
    except (ValueError, TypeError):
        return mask_secret_pairs(mask_play_tokens(text))


def masked(spec: FormSpec, body: dict[str, Any]) -> dict[str, Any]:
    """The body with secret fields hidden, for the audit log and previews."""
    secret = {f["name"] for f in spec.fields if f.get("secret")}
    return {k: (MASK if k in secret and v not in (None, "") else v) for k, v in body.items()}


# ---- cloning ----------------------------------------------------------------------

# A source's protocol (and mode) → the create form most likely used for it.
SOURCE_TYPE_GUESS = {
    "file": "fileLocal",
    "http_file": "fileUrl",
    "hls_pull": "hls",
    "udp": "udpRtp",
    "zixi_pull": "broadcasterPull",
    "ndi": "ndi",
    "demux": "demux",
    "multiplex": "multiplex",
    "rtmp": "rtmpPush",
    "rist": "ristPush",
}


def guess_create_type(kind: str, subtype: str, row: dict[str, Any]) -> str | None:
    if kind != SOURCE:
        return subtype if f"{kind}:{subtype}" in schemas()["create"] else None
    protocol = str(row.get("protocol") or row.get("type") or "").lower()
    if protocol == "srt":
        return "srtPullCaller" if str(row.get("srt_mode")).lower() == "pull" else "srtPushListener"
    return SOURCE_TYPE_GUESS.get(protocol)


def secrets_set(spec: FormSpec, row: dict[str, Any]) -> list[str]:
    """Secret fields the object has a value for: Copy leaves these blank."""
    return [
        f["name"] for f in spec.fields if f.get("secret") and row.get(f["name"]) not in (None, "")
    ]


def clone_values(spec: FormSpec, row: dict[str, Any]) -> dict[str, Any]:
    """Create-form values copied from an existing object; the name gets '-copy'."""
    values = current_values(spec, row)
    if row.get("name"):
        values["name"] = f"{row['name']}-copy"
    return values
