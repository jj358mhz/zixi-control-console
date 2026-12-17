"""Access tags from the workbook's Tags sheet (#55): plan, apply first, swap in real ids."""

from __future__ import annotations

import pytest

from app.zen import apply as ap
from app.zen import importer as imp
from app.zen import workbook as wbk
from tests.test_apply import DEFAULTS, apply, posts
from tests.test_infra_apply import NEW_CLUSTER, state, upload


@pytest.fixture(autouse=True)
def inline(app):
    app.config["APPLY_INLINE"] = True


def book(tags=(), clusters=(), paths=(), defaults=(DEFAULTS,)):
    return wbk.build(
        {
            "Tags": list(tags),
            "Clusters": list(clusters),
            "Paths": list(paths),
            "Defaults": list(defaults),
        }
    )


def plan(data, zen_state=None):
    return imp.make_plan(imp.read_workbook(data), zen_state or state(), "acct")


def tag_steps(p):
    return {x.path: x.steps[0] for x in p.infra if x.sheet == "Tags"}


PATH = {"path": "p1", "cluster": "us-east", "source": "S1", "source_port": 40001}


def test_new_tags_plan_as_creates_and_existing_ones_as_unchanged():
    p = plan(book([{"name": "ops"}, {"name": "east", "vip": "Yes"}]))
    steps = tag_steps(p)
    assert steps["ops"].action == "unchanged" and steps["ops"].zen_id == 3
    assert steps["east"].action == "create"
    assert steps["east"].body == {"name": "east", "vip": True}
    assert p.ok and p.new_tags == {-1: "east"}
    assert p.counts()["tag"]["create"] == 1


def test_priority_change_plans_an_update():
    zs = state()
    zs.tags = [{"id": 3, "name": "ops", "vip": 0}]
    step = tag_steps(plan(book([{"name": "ops", "vip": "Yes"}]), zs))["ops"]
    assert step.action == "update" and step.body == {"vip": True}
    assert [(c.field, c.old, c.new) for c in step.changes] == [("Priority", "No", "Yes")]


def test_tag_row_errors():
    p = plan(book([{"name": "a"}, {"name": "a"}, {"name": "b, c"}]))
    errors = " ".join(e for x in p.infra for e in x.errors)
    assert "repeats row 3" in errors and "can't hold a comma" in errors
    assert not p.ok


def test_unknown_tags_point_at_the_tags_sheet():
    p = plan(book([], [], [PATH], [{**DEFAULTS, "tags": "nope"}]))
    assert "isn't in ZEN or on the Tags sheet" in " ".join(p.problems)


def test_rows_can_use_new_tags_and_only_new_tags_are_flagged():
    cluster = {**NEW_CLUSTER, "tags": "east"}  # only a new tag: no role will see it
    d = {**DEFAULTS, "tags": "ops, east"}  # with the role's tag too: fine
    p = plan(book([{"name": "east"}], [cluster], [PATH], [d]))
    assert p.ok
    c = next(x for x in p.infra if x.sheet == "Clusters").steps[0]
    assert c.body["resource_tag_ids"] == [-1]
    assert imp.ONLY_NEW_TAGS in c.messages
    src = p.paths[0].steps[0]
    assert src.body["resource_tag_ids"] == [-1, 3]
    assert imp.ONLY_NEW_TAGS not in src.messages


def test_body_swaps_placeholders_for_real_ids():
    step = imp.Step("source", "S1", body={"resource_tag_ids": [-1, 3, -2]})
    assert ap._body(step, None, {-1: 41, -2: 42})["resource_tag_ids"] == [3, 41, 42]
    # A dry run has no real ids yet: placeholders are dropped, never sent.
    assert ap._body(step, None, {-1: None, -2: None})["resource_tag_ids"] == [3]


def test_apply_creates_tags_first_and_uses_their_ids(admin_client, account, zen):
    d = {**DEFAULTS, "tags": "ops, east"}
    html = upload(admin_client, account, book([{"name": "east"}], [], [PATH], [d]))
    flat = " ".join(html.split())
    assert "no <strong>admin key</strong>" in flat and "in order: tags, clusters" in flat
    assert "· create 1 tag<" in flat and "· create 1 source<" in flat
    run = apply(admin_client, html)
    assert run.status == "done" and run.counts == {"created": 2}
    sent = posts(zen)
    assert [p for p, _ in sent] == ["/tags", "/sources/srtPushListener"]
    tag_id = next(i.zen_id for i in run.items if i.kind == "tag")
    assert sorted(sent[1][1]["resource_tag_ids"]) == sorted([3, tag_id])
    # Planning again: the tag exists and the source is unchanged.
    flat = " ".join(
        upload(admin_client, account, book([{"name": "east"}], [], [PATH], [d])).split()
    )
    assert "Write on Tags" not in flat and "Everything in the workbook already matches" in flat


def test_a_refused_tag_skips_what_uses_it(admin_client, account, zen):
    zen.fail[("POST", "/tags")] = (500, "Unauthorized")
    d = {**DEFAULTS, "tags": "ops, east"}
    html = upload(admin_client, account, book([{"name": "east"}], [], [PATH], [d]))
    run = apply(admin_client, html)
    by = {i.kind: i for i in run.items}
    assert by["tag"].outcome == "failed" and "Unauthorized" in by["tag"].message
    assert by["source"].outcome == "skipped" and "tag east failed" in by["source"].message
    assert [p for p, _ in posts(zen)] == ["/tags"]


def test_dry_run_sends_nothing(admin_client, account, zen):
    d = {**DEFAULTS, "tags": "ops, east"}
    html = upload(admin_client, account, book([{"name": "east"}], [], [PATH], [d]))
    run = apply(admin_client, html, dry_run=True)
    assert run.status == "done" and run.counts == {"would_create": 2}
    assert posts(zen) == []


def test_export_and_template_have_a_tags_sheet():
    res = wbk.export_rows(
        [],
        {"delivery": []},
        {},
        {"tags": [{"id": 4, "name": "csl"}, {"id": 3, "name": "ops", "vip": 1}]},
    )
    assert res.sheets["Tags"] == [
        {"name": "csl", "vip": None, "id": 4},
        {"name": "ops", "vip": "Yes", "id": 3},
    ]
    parsed = imp.read_workbook(wbk.example())
    assert [r.values["name"] for r in parsed.rows["Tags"]][:2] == ["customer", "east"]
    # A workbook from before the Tags sheet still plans.
    assert "Tags" in imp.OPTIONAL_SHEETS
