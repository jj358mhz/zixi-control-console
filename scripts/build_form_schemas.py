"""Build app/zen/form_schemas.json from the ZEN Master OpenAPI spec.

    uv run python scripts/build_form_schemas.py path/to/ZenAPI.json
    uv run --with pyyaml python scripts/build_form_schemas.py path/to/ZEN-Master-API.yaml

The console's create and edit forms are generated from this file: one entry
per create endpoint (POST /sources/{type}, /targets/{type}, /channels/{type})
and per update endpoint (PUT /sources/{id}, /targets/{type}/{id},
/channels/{type}/{id}). Each field keeps its type, whether it's required, its
enum, default and range, a constant value when the spec says "set value to
`x`", special values listed in its description (e.g. `-1` - Prefer primary
Broadcasters), and the description as help text. Re-run it when ZEN Master
publishes a new spec version.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "app" / "zen" / "form_schemas.json"

SECRET_WORDS = ("password", "passphrase", "secret", "token", "private_key", "api_key", "access_key")
# "set value to `srt`", "value is `file`", but not "Default value is `false`".
CONST_RE = re.compile(r"(?:set value tos?|(?<![Dd]efault )value is) `([^`]+)`")
CHOICE_RE = re.compile(r"^\s*-\s*`([^`]+)`\s*[-–:]\s*(.+?)\s*$", re.M)
SKIP_CREATE = {"/sources", "/sources/{sourceId}/scte35"}


def main(spec_path: str) -> None:
    text = Path(spec_path).read_text()
    if spec_path.endswith((".yaml", ".yml")):
        import yaml  # only for YAML specs: uv run --with pyyaml

        spec = yaml.safe_load(text)
    else:
        spec = json.loads(text)

    def res(x):
        while isinstance(x, dict) and "$ref" in x:
            node = spec
            for part in x["$ref"].split("/")[1:]:
                node = node[part]
            x = node
        return x

    def flat(schema):
        schema = res(schema)
        props: dict = {}
        required: set = set(schema.get("required", []))
        for part in schema.get("allOf", []):
            p, r = flat(part)
            props.update(p)
            required |= r
        props.update(schema.get("properties", {}))
        return props, required

    def field(name, raw, required):
        raw = res(raw)
        desc = (raw.get("description") or "").strip()
        t = raw.get("type")
        if "enum" in raw and t != "integer":
            ftype = "enum"
        elif "enum" in raw and set(raw["enum"]) <= {0, 1}:
            ftype = "boolean"  # 0/1 integer flags
        elif t in ("string", "integer", "number", "boolean"):
            ftype = t
        elif t == "array":
            item = res(raw.get("items", {}))
            it = item.get("type")
            ftype = {"integer": "int_list", "string": "str_list"}.get(it, "json")
        else:
            ftype = "json"
        out = {"name": name, "type": ftype, "required": name in required}
        if ftype == "enum":
            out["enum"] = raw["enum"]
        for key in ("default", "minimum", "maximum"):
            if key in raw:
                out[{"minimum": "min", "maximum": "max"}.get(key, key)] = raw[key]
        m = CONST_RE.search(desc)
        if m:
            out["const"] = m.group(1)
        choices = [[v, label.rstrip(".")] for v, label in CHOICE_RE.findall(desc)]
        if choices and ftype in ("integer", "string"):
            out["choices"] = choices
        if any(w in name.lower() for w in SECRET_WORDS):
            out["secret"] = True
        if desc:
            out["help"] = re.sub(r"\s+", " ", desc.replace("**", ""))[:400]
        return out

    def body_fields(op):
        rb = op.get("requestBody")
        if not rb:
            return None
        schema = res(rb).get("content", {}).get("application/json", {}).get("schema")
        if not schema:
            return None
        props, required = flat(schema)
        fields = [field(n, p, required) for n, p in props.items()]
        # Required first, then the rest, each alphabetically.
        fields.sort(key=lambda f: (not f["required"], f["name"]))
        return fields

    create: dict = {}
    update: dict = {}
    for path, ops in spec["paths"].items():
        parts = path.strip("/").split("/")
        kind = {"sources": "source", "targets": "target", "channels": "channel"}.get(parts[0])
        if kind is None:
            continue
        if "post" in ops and len(parts) == 2 and path not in SKIP_CREATE and "{" not in path:
            fields = body_fields(ops["post"])
            if fields:
                create[f"{kind}:{parts[1]}"] = {
                    "path": path,
                    "summary": ops["post"].get("summary", ""),
                    "fields": fields,
                }
        if "put" in ops:
            if kind == "source" and parts == ["sources", "{sourceId}"]:
                key = "source"
            elif kind != "source" and len(parts) == 3 and parts[2].startswith("{"):
                key = f"{kind}:{parts[1]}"
            else:
                continue
            fields = body_fields(ops["put"])
            if fields:
                update[key] = {"path": path, "fields": fields}

    version = spec.get("info", {}).get("version", "")
    OUT.write_text(
        json.dumps(
            {"spec_version": version, "create": create, "update": update},
            indent=1,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"{OUT}: {len(create)} create forms, {len(update)} update forms (spec {version})")


if __name__ == "__main__":
    main(sys.argv[1])
