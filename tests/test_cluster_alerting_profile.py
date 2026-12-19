"""A cluster's own events profile from the Clusters sheet (v0.0.61)."""

from __future__ import annotations

import pytest

from app.zen import apply as apply_mod
from app.zen import workbook as wbk
from tests.test_apply import DEFAULTS, apply, posts
from tests.test_infra_apply import NEW_CLUSTER, book, infra, plan, state, upload

PROFILES = [{"id": 11, "name": "Default"}, {"id": 12, "name": "ops-events"}]
CURRENT = {
    "id": 7,
    "name": "us-east",
    "dns_prefix": "us-east",
    "auth_mode": "zen",
    "dtls": 1,
    "http_streaming_port": 7777,
    "resourceTags": [{"id": 3, "name": "ops"}],
}
ROW = {"name": "us-east", "type": "Manual", "tags": "ops", "alerting_profile": "ops-events"}


@pytest.fixture(autouse=True)
def inline(app):
    app.config["APPLY_INLINE"] = True


def with_profiles(**kw):
    s = state(**kw)
    s.profiles = PROFILES
    return s


def test_column_sits_on_the_clusters_sheet():
    col = next(c for c in wbk.SHEETS["Clusters"] if c.key == "alerting_profile")
    assert col.header == "Alerting profile" and not col.required


def test_new_cluster_sends_the_profile_id():
    (c,) = plan(book([{**NEW_CLUSTER, "alerting_profile": "ops-events"}]), with_profiles()).infra
    assert c.action == "create" and c.steps[0].body["alerting_profile_id"] == 12
    (c,) = plan(book([NEW_CLUSTER]), with_profiles()).infra
    assert "alerting_profile_id" not in c.steps[0].body  # blank: ZEN's default


def test_unknown_profile_is_an_error():
    (c,) = plan(book([{**NEW_CLUSTER, "alerting_profile": "nope"}]), with_profiles()).infra
    assert "alerting profile “nope” isn't in ZEN" in " ".join(c.errors)


def test_existing_cluster_reads_the_nested_live_shape():
    live = {**CURRENT, "alertingProfile": {"id": 11, "name": "Default", "default": 1}}
    step = infra(plan(book([ROW]), with_profiles(clusters=[live])))["us-east"].steps[0]
    assert step.action == "update" and step.body == {
        "resource_tag_ids": [3],
        "alerting_profile_id": 12,
    }
    assert ("Alerting profile", "Default", "ops-events") in [
        (c.field, c.old, c.new) for c in step.changes
    ]
    same = {**CURRENT, "alertingProfile": {"id": 12, "name": "ops-events", "default": 0}}
    assert infra(plan(book([ROW]), with_profiles(clusters=[same])))["us-east"].action == (
        "unchanged"
    )
    flat = {**CURRENT, "alerting_profile_id": 12}  # the spec's shape works too
    assert infra(plan(book([ROW]), with_profiles(clusters=[flat])))["us-east"].action == (
        "unchanged"
    )


def test_reply_without_the_field_is_never_a_change():
    p = plan(book([ROW]), with_profiles(clusters=[CURRENT]))
    assert infra(p)["us-east"].action == "unchanged"
    assert "alerting_profile_id" in apply_mod._update_fields("cluster")


def test_apply_updates_an_existing_manual_cluster(admin_client, account, zen):
    zen.lookups["/events/profiles"] = list(PROFILES)
    zen.lookups["/clusters"] = [
        {**CURRENT, "alertingProfile": {"id": 11, "name": "Default", "default": 1}}
    ]
    d = {**DEFAULTS, "cluster": "us-east"}
    html = upload(admin_client, account, book([ROW], defaults=[d]))
    assert "Alerting profile" in html and "ops-events" in html
    run = apply(admin_client, html)
    assert run.status == "done" and run.counts == {"updated": 1}
    puts = [(p, b) for m, p, b in zen.calls if m == "PUT"]
    assert puts == [("/clusters/manual/7", {"resource_tag_ids": [3], "alerting_profile_id": 12})]
    assert zen.lookups["/clusters"][0]["alertingProfile"]["id"] == 12
    # Planning again: nothing left to change.
    again = " ".join(upload(admin_client, account, book([ROW], defaults=[d])).split())
    assert (
        '<tr class="plan__row" data-action="unchanged"> <td class="plan__path"><strong>us-east'
        in again
    )
    assert not posts(zen)


def test_export_writes_the_profile_name():
    res = wbk.export_rows(
        [],
        {"delivery": []},
        {},
        {
            "clusters": [
                {**CURRENT, "alertingProfile": {"id": 12, "name": "ops-events", "default": 0}}
            ],
            "event_profiles": PROFILES,
        },
    )
    (c,) = res.sheets["Clusters"]
    assert c["alerting_profile"] == "ops-events"
