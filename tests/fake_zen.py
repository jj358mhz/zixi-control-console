"""An in-memory ZEN Master, served through a fake requests.Session."""

from __future__ import annotations

import json as jsonlib
import re
from copy import deepcopy
from typing import Any
from urllib.parse import urlparse

from app.zen.catalog import ASSIGNABLE_TARGET_SUBTYPES, TARGET_LIST_KEYS

API_BASE = "https://zen.test/v2"
API_KEY = "test-api-key"
ADMIN_KEY = "test-admin-key"  # an administrator key with write, for workbooks


class FakeResponse:
    def __init__(
        self,
        status_code: int,
        body: Any = None,
        content: bytes | None = None,
        headers: dict | None = None,
    ) -> None:
        self.status_code = status_code
        if content is not None:
            self.content = content
            self.text = ""
        else:
            self.text = jsonlib.dumps(body) if body is not None else ""
            self.content = self.text.encode()
        self.headers = headers or {"Content-Type": "application/json"}

    def json(self) -> Any:
        return jsonlib.loads(self.text)


def source(id: int, name: str, status: str = "good", enabled: int = 1, **extra) -> dict:
    return {
        "id": id,
        "name": name,
        "type": "srt",
        "generalStatus": status,
        "is_enabled": enabled,
        "muted": 0,
        "activeStates": [],
        "object_link": f"https://zen.test/sources/{id}",
        **extra,
    }


def channel(
    id: int, name: str, source_id: int | None = None, status: str = "good", **extra
) -> dict:
    return {
        "id": id,
        "name": name,
        "generalStatus": status,
        "is_enabled": 1,
        "muted": 0,
        "source_id": source_id,
        "activeStates": [],
        **extra,
    }


def target(
    id: int, name: str, channel_id: int | None = None, status: str = "good", **extra
) -> dict:
    return {
        "id": id,
        "name": name,
        "generalStatus": status,
        "is_enabled": 1,
        "muted": 0,
        "passthrough_channel_id": channel_id,
        "activeStates": [],
        **extra,
    }


class FakeZen:
    """State plus a request log. Tests edit the lists directly."""

    def __init__(self) -> None:
        self.sources: list[dict] = []
        self.channels: dict[str, list[dict]] = {}
        self.targets: dict[str, list[dict]] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.fail: dict[tuple[str, str], tuple[int, str]] = {}
        self.preview = b"\xff\xd8fakejpeg"
        # GET .../stats replies by path, and the query each stats call sent.
        self.stats: dict[str, Any] = {}
        self.stats_params: list[dict] = []
        # SCTE-35: what GET /scte35 returns, and the query it was sent.
        self.scte35_log: list[dict] = []
        # Lists behind the form pickers, by path.
        self.lookups: dict[str, list[dict]] = {
            "/clusters": [{"id": 7, "name": "us-east"}],
            "/broadcasters": [{"id": 70, "name": "bx-1"}],
            "/tags": [{"id": 3, "name": "ops"}, {"id": 4, "name": "csl"}],
            "/events/profiles": [],
            "/transcoding_profiles": [],
            "/aws_accounts": [],
            "/pid_mapping": [],
            "/access_keys": [{"id": 5, "name": "bx-tunnel"}],
            # Remote Access profiles: not what a broadcaster's key id refers to.
            "/remote_access": [{"id": 6, "name": "bx-profile"}],
        }
        self.next_id = 500
        # Target id → error: assignToChannel reports these as failed (HTTP 200).
        self.assign_refuse: dict[int, str] = {}
        self.scte35_params: list[dict] = []
        # GET /events: every event, and the query each call sent. Pages hold
        # events_page_size rows; offset is the id of the previous page's last.
        self.events: list[dict] = []
        self.events_params: list[dict] = []
        self.events_page_size = 1000
        self.events_newest_first = False
        # Extra keys ZEN accepts, read-only (like an events key), and every key sent.
        self.events_only_keys: set[str] = set()
        self.keys_used: list[tuple[str, str | None]] = []
        # Like a live ZEN Master: when set, the main key is role-limited to this tag.
        # It lists only that tag and is refused tag creates; ADMIN_KEY sees them all.
        self.role_tag: str | None = None

    # -- helpers --
    def _nest_profile(self, cluster: dict) -> None:
        """Like a live reply: a cluster's events profile comes back nested, not as the
        alerting_profile_id its create and update bodies send."""
        if "alerting_profile_id" in cluster:
            pid = cluster.pop("alerting_profile_id")
            name = next(
                (p["name"] for p in self.lookups["/events/profiles"] if p["id"] == pid), None
            )
            cluster["alertingProfile"] = {"id": pid, "name": name, "default": 0}

    def _find(self, kind: str, subtype: str, zen_id: int) -> dict | None:
        if kind == "sources":
            rows = self.sources
        elif kind == "channels":
            key = {"passthrough": "delivery", "transcoded": "adaptive"}.get(subtype, subtype)
            rows = self.channels.get(key, [])
        else:
            key = {v: k for k, v in TARGET_LIST_KEYS.items()}.get(subtype, subtype)
            rows = self.targets.get(key, [])
        return next((r for r in rows if r["id"] == zen_id), None)

    def handle(self, method: str, url: str, params=None, json=None, headers=None) -> FakeResponse:
        path = urlparse(url).path.removeprefix(urlparse(API_BASE).path)
        self.calls.append((method, path, json))
        key = (headers or {}).get("x-api-key")
        self.keys_used.append((path, key))
        if key in self.events_only_keys:
            if path != "/events" and method != "GET":
                return FakeResponse(403, {"success": False, "message": "Read only key"})
        elif key not in (API_KEY, ADMIN_KEY):
            return FakeResponse(403, {"success": False, "message": "Invalid API key"})
        role_limited = key == API_KEY and self.role_tag is not None
        if role_limited and path == "/tags":
            if method == "GET":
                rows = [t for t in self.lookups["/tags"] if t["name"] == self.role_tag]
                return FakeResponse(200, {"success": True, "result": deepcopy(rows)})
            return FakeResponse(500, {"success": False, "message": "Unauthorized"})
        if (method, path) in self.fail:
            code, msg = self.fail[(method, path)]
            return FakeResponse(code, {"success": False, "message": msg})
        params = params or {}
        page = int(params.get("page", 1))
        size = int(params.get("pageSize", 10**6))

        if method == "GET" and path == "/sources":
            rows = self.sources[(page - 1) * size : page * size]
            return FakeResponse(200, {"success": True, "result": deepcopy(rows)})
        if method == "GET" and path in ("/channels", "/targets"):
            groups = self.channels if path == "/channels" else self.targets
            # Like the real ZEN Master: any paging parameter empties every group.
            paged = "page" in params or "pageSize" in params
            out = {k: [] if paged else deepcopy(v) for k, v in groups.items()}
            if path == "/targets":
                # Like the real ZEN Master: target rows in the list carry no
                # status; only GET /targets/{type}/{id} does.
                for rows in out.values():
                    for row in rows:
                        row.pop("status", None)
            return FakeResponse(200, {"success": True, "result": out})
        if method == "PUT" and path == "/targets/assignToChannel":
            ch = json["passthrough_channel_id"]
            result: dict[str, list] = {}
            for subtype, key in ASSIGNABLE_TARGET_SUBTYPES.items():
                for tid in json.get(key, []):
                    row = self._find("targets", subtype, tid)
                    if row is None:
                        return FakeResponse(404, {"success": False, "message": "No target"})
                    if tid in self.assign_refuse:
                        entry = {"id": tid, "success": False, "error": self.assign_refuse[tid]}
                    else:
                        row["passthrough_channel_id"] = ch
                        entry = {"id": tid, "success": True}
                    result.setdefault(key, []).append(entry)
            # Like ZEN Master: 200 even when some targets were refused.
            return FakeResponse(200, {"success": True, "result": result})
        if method == "GET" and path in self.lookups:
            return FakeResponse(200, {"success": True, "result": deepcopy(self.lookups[path])})
        m = re.fullmatch(r"/broadcasters/(\d+)", path)
        if m and method in ("GET", "PUT") and path not in self.lookups:
            bid = int(m.group(1))
            row = next((b for b in self.lookups["/broadcasters"] if b["id"] == bid), None)
            if row is None:
                return FakeResponse(404, {"success": False, "message": "Not found"})
            if method == "PUT":
                row.update(json)
            return FakeResponse(200, {"success": True, "result": deepcopy(row)})
        m = re.fullmatch(r"/clusters/(?:manual/)?(\d+)", path)
        if m and method in ("GET", "PUT"):
            row = next((c for c in self.lookups["/clusters"] if c["id"] == int(m.group(1))), None)
            if row is None:
                return FakeResponse(404, {"success": False, "message": "Not found"})
            if method == "PUT":
                if "/manual/" not in path:
                    return FakeResponse(404, {"success": False, "message": f"No route PUT {path}"})
                row.update(json)
                if "resource_tag_ids" in json:
                    row["resourceTags"] = [{"id": t} for t in json["resource_tag_ids"]]
                self._nest_profile(row)
            return FakeResponse(200, {"success": True, "result": deepcopy(row)})
        if method == "POST" and path == "/tags":
            self.next_id += 1
            row = {"id": self.next_id, **json}
            self.lookups["/tags"].append(row)
            return FakeResponse(200, {"success": True, "result": deepcopy(row)})
        m = re.fullmatch(r"/tags/(\d+)", path)
        if m and method == "PUT":
            row = next((t for t in self.lookups["/tags"] if t["id"] == int(m.group(1))), None)
            if row is None:
                return FakeResponse(404, {"success": False, "message": "Not found"})
            row.update(json)
            return FakeResponse(200, {"success": True, "result": deepcopy(row)})
        if method == "POST" and path in ("/clusters/manual", "/clusters/aws", "/broadcasters"):
            self.next_id += 1
            row = {"id": self.next_id, "generalStatus": "pending", **json}
            if path.startswith("/clusters/"):
                tags = json.get("resource_tag_ids") or []
                row["resourceTags"] = [{"id": t} for t in tags]
                self._nest_profile(row)
            self.lookups["/broadcasters" if path == "/broadcasters" else "/clusters"].append(row)
            return FakeResponse(200, {"success": True, "result": deepcopy(row)})
        m = re.fullmatch(r"/(sources|targets|channels)/([A-Za-z_]+)", path)
        if method == "POST" and m and m.group(2) != "assignToChannel":
            self.next_id += 1
            row = {
                "id": self.next_id,
                "generalStatus": "pending",
                "is_enabled": 1,
                "muted": 0,
                "activeStates": [],
                **json,
            }
            kind, typ = m.group(1), m.group(2)
            if kind == "sources":
                self.sources.append(row)
            elif kind == "targets":
                key = {v: k for k, v in TARGET_LIST_KEYS.items()}.get(typ, typ)
                self.targets.setdefault(key, []).append(row)
            else:
                key = {"passthrough": "delivery", "transcoded": "adaptive"}.get(typ, typ)
                if typ == "passthrough" and json.get("sources"):
                    row["source_id"] = json["sources"][0]["source_id"]
                self.channels.setdefault(key, []).append(row)
            return FakeResponse(200, {"success": True, "result": deepcopy(row)})
        m = re.fullmatch(r"/sources/(\d+)/scte35", path)
        if method == "POST" and m:
            if self._find("sources", "", int(m.group(1))) is None:
                return FakeResponse(404, {"success": False, "message": "Not found"})
            return FakeResponse(200, {"success": True, "result": {}})
        if method == "GET" and path == "/events":
            q = dict(params or {})
            self.events_params.append(q)
            rows = self.events
            for key in (
                "source",
                "passthrough_channel",
                "pull_target",
                "push_target",
                "broadcaster",
            ):
                if key in q:
                    rows = [
                        e
                        for e in rows
                        if e.get("object_type") == key and e.get("object_id") == int(q[key])
                    ]
            # Like ZEN Master: from and to bound event_date (inclusive), oldest first.
            if "from" in q:
                rows = [e for e in rows if q["from"] <= e.get("event_date", "")[:19] + ".000Z"]
            if "to" in q:
                rows = [e for e in rows if e.get("event_date", "")[:19] + ".000Z" <= q["to"]]
            if self.events_newest_first:  # like the live ZEN Master
                rows = sorted(rows, key=lambda e: e.get("event_date", ""), reverse=True)
            if "offset" in q:
                ids = [e["id"] for e in rows]
                rows = rows[ids.index(q["offset"]) + 1 :]
            page = rows[: self.events_page_size]
            return FakeResponse(200, {"success": True, "result": deepcopy(page)})
        if method == "GET" and path == "/scte35":
            self.scte35_params.append(dict(params))
            return FakeResponse(200, {"success": True, "result": deepcopy(self.scte35_log)})
        if method == "GET" and path.endswith("/stats"):
            self.stats_params.append(dict(params))
            if path not in self.stats:
                return FakeResponse(404, {"success": False, "message": "No stats"})
            return FakeResponse(200, {"success": True, "result": deepcopy(self.stats[path])})
        m = re.fullmatch(r"/sources/(\d+)/preview\.jpg", path)
        if m:
            return FakeResponse(200, content=self.preview, headers={"Content-Type": "image/jpeg"})
        m = re.fullmatch(r"/(sources)/(\d+)|/(channels|targets)/(\w+)/(\d+)", path)
        if m:
            if m.group(1):
                kind, subtype, zen_id = "sources", "", int(m.group(2))
            else:
                kind, subtype, zen_id = m.group(3), m.group(4), int(m.group(5))
            row = self._find(kind, subtype, zen_id)
            if row is None:
                return FakeResponse(404, {"success": False, "message": "Not found"})
            if method == "DELETE":
                if row.get("termination_protection"):
                    return FakeResponse(400, {"success": False, "message": "Protected"})
                for rows in [self.sources, *self.channels.values(), *self.targets.values()]:
                    if row in rows:
                        rows.remove(row)
                return FakeResponse(200, {"success": True, "result": {}})
            if method == "PUT":
                for k, v in json.items():
                    row[k] = int(v) if isinstance(v, bool) else v
                if "sources" in json:
                    # Like ZEN Master: the primary source becomes source_id.
                    primary = next((e for e in json["sources"] if e.get("primary")), None)
                    row["source_id"] = primary["source_id"] if primary else None
                    row["sources"] = [
                        {"source_id": e["source_id"], "primary": int(bool(e.get("primary")))}
                        for e in json["sources"]
                    ]
                if "is_enabled" in json:
                    row["generalStatus"] = "good" if json["is_enabled"] else "disabled"
                if "muted" in json:
                    row["active_mute"] = bool(json["muted"])
                    # A mute without an end, or an unmute, clears any old end.
                    if not json["muted"] or "muted_until" not in json:
                        row["muted_until"] = None
            return FakeResponse(200, {"success": True, "result": deepcopy(row)})
        return FakeResponse(404, {"success": False, "message": f"No route {method} {path}"})


class FakeSession:
    def __init__(self, zen: FakeZen) -> None:
        self.zen = zen

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        return self.zen.handle(method, url, params=params, json=json, headers=headers)

    def get(self, url, headers=None, timeout=None):
        return self.zen.handle("GET", url, headers=headers)
