"""A thin client for the ZEN Master REST API.

Every call carries the account's key in `x-api-key`. Replies come wrapped as
{"success": true, "result": ...}; failures as {"success": false, "message": ...}
with a 4xx/5xx status. Callers get the unwrapped result or a ZenAPIError.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import requests

from app.timefmt import parse_iso, zen_timestamp
from app.zen.catalog import (
    ASSIGNABLE_TARGET_SUBTYPES,
    CHANNEL_LIST_KEYS,
    TARGET_LIST_KEYS,
    object_path,
)

# Rows asked for per page, and a ceiling on pages so a server that ignores
# paging can't loop us forever.
PAGE_SIZE = 200
MAX_PAGES = 50

log = logging.getLogger(__name__)


class ZenAPIError(RuntimeError):
    """A call to ZEN Master failed: HTTP error, bad JSON, or success=false."""

    def __init__(self, message: str, status_code: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


@dataclass
class ZenResponse:
    status_code: int
    result: Any
    text: str


class ZenClient:
    def __init__(
        self,
        api_base: str,
        api_key: str,
        timeout: float = 15,
        session: requests.Session | None = None,
    ) -> None:
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.session = session or requests.Session()

    # ---- transport --------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> ZenResponse:
        url = f"{self.api_base}{path}"
        try:
            resp = self.session.request(
                method,
                url,
                params=params,
                json=json,
                headers={"x-api-key": self.api_key, "Accept": "application/json"},
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise ZenAPIError(f"Could not reach ZEN Master: {e}") from e

        text = resp.text or ""
        try:
            body = resp.json() if text else None
        except ValueError:
            body = None

        if resp.status_code >= 400:
            message = body.get("message") if isinstance(body, dict) else None
            raise ZenAPIError(
                message or f"ZEN Master answered HTTP {resp.status_code}",
                status_code=resp.status_code,
                body=text,
            )
        if body is None:
            raise ZenAPIError(
                "ZEN Master answered with something that isn't JSON",
                status_code=resp.status_code,
                body=text,
            )
        if isinstance(body, dict) and body.get("success") is False:
            raise ZenAPIError(
                body.get("message") or "ZEN Master reported a failure",
                status_code=resp.status_code,
                body=text,
            )
        result = body.get("result", body) if isinstance(body, dict) else body
        return ZenResponse(status_code=resp.status_code, result=result, text=text)

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params=params or None).result

    # ---- listing ----------------------------------------------------------

    def _paged_list(self, path: str) -> list[dict[str, Any]]:
        """GET a list endpoint page by page until a short page comes back."""
        rows: list[dict[str, Any]] = []
        seen: set[Any] = set()
        for page in range(1, MAX_PAGES + 1):
            result = self.get(path, page=page, pageSize=PAGE_SIZE)
            if not isinstance(result, list):
                raise ZenAPIError(f"Expected a list from {path}")
            new = [r for r in result if isinstance(r, dict) and r.get("id") not in seen]
            seen.update(r.get("id") for r in new)
            rows.extend(new)
            # A short page is the last; a page of nothing new means the
            # server ignores paging and keeps sending the same rows.
            if len(result) < PAGE_SIZE or not new:
                break
        return rows

    def _grouped(self, path: str, keys: dict[str, str]) -> dict[str, list[dict[str, Any]]]:
        """GET a grouped list ({"srt": [...], "rist": [...]}) in one call.

        Sent without page/pageSize: the real ZEN Master returns every group
        empty when either is present, although the spec lists both (seen on
        GET /channels and GET /targets, 2026-12-05). Returns rows by list key;
        keys the console doesn't know are logged and dropped.
        """
        result = self.get(path)
        if not isinstance(result, dict):
            raise ZenAPIError(f"Expected grouped lists from {path}")
        unknown = sorted(k for k in result if k not in keys)
        if unknown:
            # A type ZEN Master added after this console was written: its
            # objects are skipped, so say so rather than drop them silently.
            log.warning("%s: skipping unknown groups %s", path, ", ".join(unknown))
        groups: dict[str, list[dict[str, Any]]] = {}
        for key, rows in result.items():
            if key not in keys or not isinstance(rows, list):
                continue
            seen: set[Any] = set()
            for row in rows:
                if isinstance(row, dict) and row.get("id") not in seen:
                    seen.add(row.get("id"))
                    groups.setdefault(key, []).append(row)
        return groups

    def list_sources(self) -> list[dict[str, Any]]:
        return self._paged_list("/sources")

    def list_channels(self) -> dict[str, list[dict[str, Any]]]:
        """Channels by list key (adaptive, delivery, failover, ...)."""
        return self._grouped("/channels", CHANNEL_LIST_KEYS)

    def list_targets(self) -> dict[str, list[dict[str, Any]]]:
        """Targets by list key (srt, rist, publishing_target, ...)."""
        return self._grouped("/targets", TARGET_LIST_KEYS)

    # ---- single objects ---------------------------------------------------

    def get_object(self, kind: str, subtype: str, zen_id: int) -> dict[str, Any]:
        result = self.get(object_path(kind, subtype, zen_id))
        if not isinstance(result, dict):
            raise ZenAPIError("Expected an object")
        return result

    def update_object(
        self, kind: str, subtype: str, zen_id: int, changes: dict[str, Any]
    ) -> ZenResponse:
        return self.request("PUT", object_path(kind, subtype, zen_id), json=changes)

    def assign_targets(
        self, channel_id: int, targets_by_subtype: dict[str, list[int]]
    ) -> ZenResponse:
        """PUT /targets/assignToChannel: move targets to a pass-through channel."""
        body: dict[str, Any] = {"passthrough_channel_id": channel_id}
        for subtype, ids in targets_by_subtype.items():
            key = ASSIGNABLE_TARGET_SUBTYPES.get(subtype)
            if key is None:
                raise ZenAPIError(f"{subtype} targets can't be assigned to a channel")
            body[key] = list(ids)
        return self.request("PUT", "/targets/assignToChannel", json=body)

    def stats(self, kind: str, subtype: str, zen_id: int, start: datetime, end: datetime) -> Any:
        """GET .../stats for one source or target between two UTC times."""
        return self.get(
            object_path(kind, subtype, zen_id) + "/stats",
            **{"from": zen_timestamp(start), "to": zen_timestamp(end)},
        )

    def insert_scte35(self, zen_id: int, message_b64: str) -> ZenResponse:
        """POST /sources/{id}/scte35 with one Base64 SCTE-35 message."""
        return self.request("POST", f"/sources/{zen_id}/scte35", json={"scte35": message_b64})

    def scte35_log(self, zen_id: int, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """GET /scte35: messages logged on a source (the window may be 6 h at most)."""
        result = self.get(
            "/scte35",
            source_id=zen_id,
            **{"from": zen_timestamp(start), "to": zen_timestamp(end)},
        )
        if not isinstance(result, list):
            raise ZenAPIError("Expected a list from /scte35")
        return [r for r in result if isinstance(r, dict)]

    def events(
        self,
        start: datetime,
        end: datetime,
        *,
        max_pages: int,
        page_size: int = 1000,
        **filters: Any,
    ) -> tuple[list[dict[str, Any]], bool]:
        """GET /events between two UTC times, newest first, in at most `max_pages` requests.

        ZEN Master sends at most `page_size` events a request. A live account
        sends them newest first; the docs suggest oldest first. Either way this
        reads the window from its end backwards, so when the limit runs out,
        what's missing is the oldest:
        - newest first: a full page is kept, and the next request ends at its
          oldest event;
        - oldest first: a full page is the slice's oldest, so it's dropped and
          a shorter, newer slice is asked for, sized from how far it reached.

        Returns (events, complete): complete is False when the limit ran out
        before `start`.
        """
        rows: dict[Any, dict[str, Any]] = {}
        hi, span = end, end - start
        for _ in range(max_pages):
            if hi <= start:
                break
            lo = max(start, hi - span)
            page = self.get(
                "/events", **{"from": zen_timestamp(lo), "to": zen_timestamp(hi)}, **filters
            )
            if not isinstance(page, list):
                raise ZenAPIError("Expected a list from /events")
            page = [r for r in page if isinstance(r, dict)]
            full = len(page) >= page_size
            dates = [d for d in (parse_iso(r.get("event_date")) for r in page) if d is not None]
            newest_first = len(dates) > 1 and dates[0] > dates[-1]
            if full and not newest_first and span > timedelta(seconds=2):
                reach = (dates[-1] if dates else lo) - lo
                span = min(span / 2, max(reach / 2, timedelta(seconds=1)))
                continue
            for r in page:  # ids dedupe the events on a slice boundary
                rows[r.get("id", id(r))] = r
            if full and newest_first:
                # Carry on from this page's oldest event (ZEN's `to` is in whole
                # seconds, so that second is asked for again; ids dedupe it).
                oldest = min(dates)
                hi = oldest if oldest < hi - timedelta(seconds=1) else hi - timedelta(seconds=1)
                continue
            hi = lo
            # Size the next slice for about half a page at this slice's rate.
            span *= min(8.0, max(1.0, page_size / (2 * max(len(page), 1))))
        return list(rows.values()), hi <= start

    def source_preview(self, zen_id: int) -> tuple[bytes, str]:
        """The source's preview thumbnail as (bytes, content type)."""
        url = f"{self.api_base}/sources/{zen_id}/preview.jpg"
        try:
            resp = self.session.get(url, headers={"x-api-key": self.api_key}, timeout=self.timeout)
        except requests.RequestException as e:
            raise ZenAPIError(f"Could not reach ZEN Master: {e}") from e
        if resp.status_code != 200 or not resp.content:
            raise ZenAPIError("No preview", status_code=resp.status_code)
        return resp.content, resp.headers.get("Content-Type", "image/jpeg")

    def ping(self) -> int:
        """Cheapest authenticated call; returns how many sources one page holds."""
        result = self.get("/sources", page=1, pageSize=1)
        return len(result) if isinstance(result, list) else 0
