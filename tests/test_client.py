"""ZenClient: envelopes, errors, paging."""

from __future__ import annotations

import pytest

from app.zen import client as client_mod
from app.zen.client import ZenAPIError, ZenClient
from tests.fake_zen import API_BASE, API_KEY, FakeSession, FakeZen, source


def make(zen: FakeZen, key: str = API_KEY) -> ZenClient:
    return ZenClient(API_BASE, key, session=FakeSession(zen))


def test_list_sources_unwraps_result():
    zen = FakeZen()
    zen.sources = [source(1, "a"), source(2, "b")]
    rows = make(zen).list_sources()
    assert [r["name"] for r in rows] == ["a", "b"]
    method, path, _ = zen.calls[0]
    assert (method, path) == ("GET", "/sources")


def test_list_sources_follows_pages(monkeypatch):
    monkeypatch.setattr(client_mod, "PAGE_SIZE", 2)
    zen = FakeZen()
    zen.sources = [source(i, f"s{i}") for i in range(1, 6)]
    rows = make(zen).list_sources()
    assert [r["id"] for r in rows] == [1, 2, 3, 4, 5]
    assert len(zen.calls) == 3


def test_server_that_ignores_paging_stops(monkeypatch):
    """Same full page twice → stop instead of looping to MAX_PAGES."""
    monkeypatch.setattr(client_mod, "PAGE_SIZE", 2)
    zen = FakeZen()
    zen.sources = [source(1, "a"), source(2, "b")]
    original = zen.handle

    def no_paging(method, url, params=None, json=None, headers=None):
        return original(method, url, params={}, json=json, headers=headers)

    zen.handle = no_paging
    rows = make(zen).list_sources()
    assert len(rows) == 2
    assert len(zen.calls) == 2


def test_bad_key_raises_with_message():
    with pytest.raises(ZenAPIError) as err:
        make(FakeZen(), key="wrong").list_sources()
    assert err.value.status_code == 403
    assert "Invalid API key" in str(err.value)


def test_success_false_raises():
    class Session:
        def request(self, *a, **kw):
            from tests.fake_zen import FakeResponse

            return FakeResponse(200, {"success": False, "message": "nope"})

    with pytest.raises(ZenAPIError, match="nope"):
        ZenClient(API_BASE, API_KEY, session=Session()).get("/sources")


def test_non_json_raises():
    class Session:
        def request(self, *a, **kw):
            from tests.fake_zen import FakeResponse

            r = FakeResponse(200, None)
            r.text = "<html>"
            return r

    with pytest.raises(ZenAPIError, match="isn't JSON"):
        ZenClient(API_BASE, API_KEY, session=Session()).get("/sources")


def test_network_error_raises():
    import requests

    class Session:
        def request(self, *a, **kw):
            raise requests.ConnectionError("boom")

    with pytest.raises(ZenAPIError, match="Could not reach"):
        ZenClient(API_BASE, API_KEY, session=Session()).get("/sources")


def test_assign_targets_maps_body_keys():
    zen = FakeZen()
    zen.targets = {"srt": [{"id": 5, "name": "t"}], "pull": [{"id": 6, "name": "p"}]}
    make(zen).assign_targets(9, {"srt": [5], "pull": [6]})
    _, path, body = zen.calls[-1]
    assert path == "/targets/assignToChannel"
    assert body == {"passthrough_channel_id": 9, "srt_targets": [5], "zixi_pull": [6]}


def test_assign_rejects_unassignable_type():
    with pytest.raises(ZenAPIError):
        make(FakeZen()).assign_targets(9, {"http": [1]})


def test_unknown_groups_are_logged(caplog):
    zen = FakeZen()
    zen.targets = {"srt": [{"id": 1, "name": "a"}], "hologram": [{"id": 2, "name": "b"}]}
    with caplog.at_level("WARNING", logger="app.zen.client"):
        groups = make(zen).list_targets()
    assert list(groups) == ["srt"]
    assert "skipping unknown groups hologram" in caplog.text


def test_grouped_lists_are_fetched_without_paging():
    """The real API empties every group when page/pageSize are sent."""
    zen = FakeZen()
    zen.targets = {"srt": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]}
    zen.channels = {"delivery": [{"id": 5, "name": "c"}]}
    client = make(zen)
    assert [r["id"] for r in client.list_targets()["srt"]] == [1, 2]
    assert [r["id"] for r in client.list_channels()["delivery"]] == [5]
    assert [(m, p) for m, p, _ in zen.calls] == [("GET", "/targets"), ("GET", "/channels")]


def test_fake_matches_real_paging_behaviour():
    """Guards the fake itself: paged grouped requests come back empty."""
    zen = FakeZen()
    zen.targets = {"srt": [{"id": 1, "name": "a"}]}
    result = make(zen).get("/targets", page=1, pageSize=200)
    assert result == {"srt": []}
