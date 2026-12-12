"""Create, edit, copy and delete: the generated forms and the pages."""

from __future__ import annotations

import json

import pytest
from werkzeug.datastructures import MultiDict

from app.models import AuditEvent, ZenObject, db
from app.zen import forms


def obj(kind, zen_id):
    return db.session.query(ZenObject).filter_by(kind=kind, zen_id=zen_id).one()


def form_data(values: dict, **extra) -> MultiDict:
    data = MultiDict(extra)
    for k, v in values.items():
        for item in v if isinstance(v, list) else [v]:
            data.add(f"f:{k}", item)
    return data


FILE_SOURCE = {
    "name": "broadview-csl-1",
    "broadcaster_cluster_id": "7",
    "target_broadcaster_id": "70",
    "input_id": "loop.ts",
    "resource_tag_ids": ["3", "4"],
}


# ---- form engine --------------------------------------------------------------------


def test_schema_covers_the_main_types():
    assert forms.schemas()["spec_version"]
    for kind, key in [("source", "srtPushListener"), ("source", "fileLocal"),
                      ("target", "srt"), ("channel", "passthrough")]:  # fmt: skip
        assert forms.create_spec(kind, key) is not None
    assert forms.update_spec("source", "") is not None
    assert forms.update_spec("target", "srt") is not None


def test_constants_and_labels():
    spec = forms.create_spec("source", "srtPushListener")
    by = {f["name"]: f for f in spec.fields}
    assert by["protocol"]["const"] == "srt" and by["srt_mode"]["const"] == "push"
    assert by["resource_tag_ids"]["label"] == "Resource tag IDs"
    assert by["broadcaster_cluster_id"]["lookup"] == "clusters"
    assert forms.type_label("source", "srtPushListener") == "SRT Push Listener"


def test_create_body_has_constants_and_typed_values():
    spec = forms.create_spec("source", "fileLocal")
    values = {f["name"]: "" for f in spec.fields} | FILE_SOURCE
    body = forms.build_body(spec, values).body
    assert body["protocol"] == "file" and body["type"] == "file"
    assert body["broadcaster_cluster_id"] == 7 and body["resource_tag_ids"] == [3, 4]
    assert "latency" not in body  # blank optional fields aren't sent


def test_create_reports_every_bad_field():
    spec = forms.create_spec("source", "srtPushListener")
    with pytest.raises(forms.FormError) as e:
        forms.build_body(spec, {"latency": "soon", "name": ""})
    assert e.value.errors["latency"]
    assert e.value.errors["name"] == "required"
    assert e.value.errors["listening_port"] == "required"
    assert "protocol" not in e.value.errors  # constants fill themselves


def test_field_parsing_rules():
    spec = forms.FormSpec("target", "x", "/x", [], "create")
    cases = [
        ({"name": "b", "type": "boolean", "required": False}, "0", False),
        ({"name": "e", "type": "enum", "enum": ["a", "b"], "required": False}, "b", "b"),
        ({"name": "j", "type": "json", "required": False}, '[{"a": 1}]', [{"a": 1}]),
        ({"name": "s", "type": "str_list", "required": False}, "a, b\nc", ["a", "b", "c"]),
        ({"name": "n", "type": "number", "required": False}, "2.5", 2.5),
    ]
    for f, raw, expected in cases:
        spec.fields = [{**f, "label": f["name"]}]
        assert forms.build_body(spec, {f["name"]: raw}).body == {f["name"]: expected}
    for f, raw in [
        ({"name": "e", "type": "enum", "enum": ["a"], "required": False}, "z"),
        ({"name": "j", "type": "json", "required": False}, "{nope"),
        ({"name": "i", "type": "integer", "min": 1, "max": 5, "required": False}, "9"),
    ]:
        spec.fields = [{**f, "label": f["name"]}]
        with pytest.raises(forms.FormError):
            forms.build_body(spec, {f["name"]: raw})


def test_update_sends_only_changes_and_secrets_when_typed():
    spec = forms.update_spec("target", "srt")
    row = {
        "name": "srt-cdn",
        "latency": 200,
        "port": 9000,
        "password": "old",
        "resourceTags": [{"id": 4}, {"id": 3}],
    }
    current = forms.current_values(spec, row)
    assert current["password"] == "" and current["resource_tag_ids"] == ["4", "3"]
    values = dict(current) | {"latency": "400", "resource_tag_ids": ["3", "4"]}
    plan = forms.build_body(spec, values, current)
    assert plan.body == {"latency": 400}
    assert [(c.before, c.after) for c in plan.changes] == [(200, 400)]

    plan = forms.build_body(spec, dict(current) | {"password": "new-pass"}, current)
    assert plan.body == {"password": "new-pass"}
    assert forms.masked(spec, plan.body) == {"password": forms.MASK}


def test_guess_create_type():
    assert forms.guess_create_type("source", "", {"protocol": "file"}) == "fileLocal"
    assert (
        forms.guess_create_type("source", "", {"protocol": "srt", "srt_mode": "pull"})
        == "srtPullCaller"
    )
    assert forms.guess_create_type("source", "", {"protocol": "mystery"}) is None
    assert forms.guess_create_type("target", "srt", {}) == "srt"


# ---- create ------------------------------------------------------------------------


def test_new_page_lists_types(admin_client, account):
    html = admin_client.get("/new?kind=target").get_data(as_text=True)
    assert "/new/target/srt" in html and "SRT" in html
    assert 'href="/new?kind=source' in admin_client.get("/sources").get_data(as_text=True)


def test_create_form_shows_required_fields_with_pickers(admin_client, account, zen):
    html = admin_client.get(f"/new/source/fileLocal?account={account.id}").get_data(as_text=True)
    assert 'name="f:input_id"' in html and 'name="f:name"' in html
    assert "us-east (#7)" in html and "bx-1 (#70)" in html  # lookups from ZEN Master
    assert "ops (#3)" in html
    assert "fixed for this type" in html  # protocol=file


def test_lookup_failure_falls_back_to_ids(admin_client, account, zen):
    zen.fail[("GET", "/clusters")] = (500, "boom")
    html = admin_client.get(f"/new/source/fileLocal?account={account.id}").get_data(as_text=True)
    assert "Couldn&#39;t load the list" in html and "Enter the ID instead." in html


def test_create_review_then_confirm(admin_client, account, zen):
    data = form_data(FILE_SOURCE | {"outputs_password": "s3cret"}, account=str(account.id))
    review = admin_client.post("/new/source/fileLocal", data=data).get_data(as_text=True)
    assert "broadview-csl-1" in review and "loop.ts" in review
    assert "s3cret" not in review.split("<form")[0]  # masked in the table
    assert not any(c[0] == "POST" and c[1] == "/sources/fileLocal" for c in zen.calls)

    data["step"] = "confirm"
    resp = admin_client.post("/new/source/fileLocal", data=data)
    method, path, body = zen.calls[[c[1] for c in zen.calls].index("/sources/fileLocal")]
    assert body["name"] == "broadview-csl-1" and body["protocol"] == "file"
    assert body["outputs_password"] == "s3cret" and body["resource_tag_ids"] == [3, 4]
    new = obj("source", 501)
    assert resp.status_code == 302 and resp.headers["Location"].endswith(f"/objects/{new.id}")
    event = db.session.query(AuditEvent).one()
    assert event.action == "create File Local" and event.zen_object_id == new.id
    assert "s3cret" not in event.response_snippet and forms.MASK in event.response_snippet


def test_create_with_errors_rerenders(admin_client, account, zen):
    resp = admin_client.post(
        "/new/source/fileLocal", data=form_data({"name": "x"}, account=str(account.id))
    )
    assert resp.status_code == 422
    assert "Check the highlighted fields." in resp.get_data(as_text=True)


def test_create_dry_run_and_zen_error(admin_client, account, zen):
    data = form_data(FILE_SOURCE, account=str(account.id), step="confirm", dry_run="1")
    admin_client.post("/new/source/fileLocal", data=data)
    assert not any(c[1] == "/sources/fileLocal" for c in zen.calls)
    assert db.session.query(AuditEvent).one().dry_run

    zen.fail[("POST", "/sources/fileLocal")] = (400, "Name already in use")
    data = form_data(FILE_SOURCE, account=str(account.id), step="confirm")
    resp = admin_client.post("/new/source/fileLocal", data=data)
    assert resp.status_code == 502 and "Name already in use" in resp.get_data(as_text=True)


def test_create_pass_through_channel_with_a_source(admin_client, account, zen):
    values = {"name": "csl-9-feed", "broadcaster_cluster_id": "7",
              "target_broadcaster_id": "70", "resource_tag_ids": ["3"], "sources": "2"}  # fmt: skip
    data = form_data(values, account=str(account.id), step="confirm")
    admin_client.post("/new/channel/passthrough", data=data)
    body = next(c[2] for c in zen.calls if c[:2] == ("POST", "/channels/passthrough"))
    assert body["sources"] == [{"source_id": 2, "primary": True}]


# ---- copy -------------------------------------------------------------------------


def test_copy_opens_a_prefilled_create_form(admin_client, account, zen):
    zen.sources[0].update(protocol="file", input_id="loop.ts", broadcaster_cluster_id=7)
    s = obj("source", 1)
    resp = admin_client.get(f"/objects/{s.id}/clone")
    assert "/new/source/fileLocal" in resp.headers["Location"]
    html = admin_client.get(resp.headers["Location"]).get_data(as_text=True)
    assert 'value="cam-1-copy"' in html and 'value="loop.ts"' in html
    assert "Copy of cam-1" in html


def test_copy_says_passwords_are_not_copied(admin_client, account, zen):
    zen.targets["srt"][0].update(password="hunter2", encryption="aes256", port=45499, latency=1000)
    t = obj("target", 100)
    resp = admin_client.get(f"/objects/{t.id}/clone")
    html = admin_client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "hunter2" not in html
    assert "Passwords aren't copied." in html and '<span class="mono">password</span>' in html
    assert "Set on the original, but passwords aren't copied." in html
    assert 'value="aes256"' in html or ">aes256<" in html

    zen.targets["srt"][0]["password"] = None
    html = admin_client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Passwords aren't copied." not in html


def test_copy_of_unknown_type_asks_for_one(admin_client, account, zen):
    zen.sources[0]["protocol"] = "mystery"
    s = obj("source", 1)
    resp = admin_client.get(f"/objects/{s.id}/clone")
    assert (
        "/new?kind=source" in resp.headers["Location"]
        and f"clone={s.id}" in resp.headers["Location"]
    )


# ---- edit -------------------------------------------------------------------------


def test_edit_reviews_and_sends_only_changes(admin_client, account, zen):
    zen.targets["srt"][0].update(latency=200, port=9000)
    t = obj("target", 100)
    html = admin_client.get(f"/objects/{t.id}/edit").get_data(as_text=True)
    assert 'name="f:latency"' in html and 'value="200"' in html

    spec = forms.update_spec("target", "srt")
    current = forms.current_values(spec, zen.targets["srt"][0])
    data = form_data(current | {"latency": "350"})
    review = admin_client.post(f"/objects/{t.id}/edit", data=data).get_data(as_text=True)
    assert "350" in review and "review-before" in review

    data["step"] = "confirm"
    resp = admin_client.post(f"/objects/{t.id}/edit", data=data)
    assert zen.calls[-1] == ("PUT", "/targets/srt/100", {"latency": 350})
    assert resp.status_code == 302
    assert db.session.query(AuditEvent).one().action == "edit latency"


def test_edit_with_no_changes(admin_client, account, zen):
    t = obj("target", 100)
    spec = forms.update_spec("target", "srt")
    current = forms.current_values(spec, zen.targets["srt"][0])
    html = admin_client.post(f"/objects/{t.id}/edit", data=form_data(current)).get_data(
        as_text=True
    )
    assert "Nothing changed" in html
    assert not any(c[0] == "PUT" for c in zen.calls)


def test_source_edit_explains_names_are_fixed(admin_client, account):
    s = obj("source", 1)
    html = admin_client.get(f"/objects/{s.id}/edit").get_data(as_text=True)
    assert "doesn't allow renaming a source" in html
    assert 'name="f:name"' not in html


# ---- delete -----------------------------------------------------------------------


def test_delete_needs_admin_and_the_typed_name(client, admin_client, account, make_user, zen):
    from tests.conftest import login

    t = obj("target", 101)
    resp = admin_client.post(f"/objects/{t.id}/delete", data={"confirm_name": "nope"})
    assert resp.status_code == 302
    assert not any(c[0] == "DELETE" for c in zen.calls)

    zen.targets["push"][0]["termination_protection"] = 1
    admin_client.post(f"/objects/{t.id}/delete", data={"confirm_name": "push-partner"})
    assert not any(c[0] == "DELETE" for c in zen.calls)

    zen.targets["push"][0]["termination_protection"] = 0
    admin_client.post(
        f"/objects/{t.id}/delete", data={"confirm_name": "push-partner", "dry_run": "1"}
    )
    assert not any(c[0] == "DELETE" for c in zen.calls)

    resp = admin_client.post(f"/objects/{t.id}/delete", data={"confirm_name": "push-partner"})
    assert ("DELETE", "/targets/push/101", None) in zen.calls
    assert resp.headers["Location"].endswith("/targets")
    db.session.refresh(t)
    assert not t.is_active
    actions = [(e.action, e.dry_run) for e in db.session.query(AuditEvent).order_by(AuditEvent.id)]
    assert actions == [("delete", True), ("delete", False)]

    admin_client.post("/auth/logout")
    make_user(accounts=[account])
    login(client, "op@example.com", "operator-pass-1")
    s = obj("source", 1)
    assert client.post(f"/objects/{s.id}/delete", data={"confirm_name": "cam-1"}).status_code == 403
    assert "Delete this source" not in client.get(f"/objects/{s.id}").get_data(as_text=True)


def test_pages_need_account_access(client, account, make_user):
    from tests.conftest import login

    make_user()
    login(client, "op@example.com", "operator-pass-1")
    t = obj("target", 100)
    assert client.get(f"/objects/{t.id}/edit").status_code == 404
    assert client.get(f"/objects/{t.id}/clone").status_code == 404
    assert client.get(f"/new/source/fileLocal?account={account.id}").status_code == 404


def test_detail_page_has_edit_and_copy(admin_client, account):
    s = obj("source", 1)
    html = admin_client.get(f"/objects/{s.id}").get_data(as_text=True)
    assert f"/objects/{s.id}/edit" in html and f"/objects/{s.id}/clone" in html
    assert "Delete this source" in html


def test_schema_file_is_json_with_both_sections():
    data = json.loads(forms.SCHEMA_FILE.read_text())
    assert len(data["create"]) > 30 and len(data["update"]) > 10


def test_replies_are_masked_too():
    reply = '{"success": true, "result": {"name": "x", "password": "p", "nested": [{"srt_passphrase": "q"}]}}'
    out = forms.masked_text(reply)
    assert '"p"' not in out and '"q"' not in out and '"x"' in out
    assert forms.masked_text("not json") == "not json"


def test_a_sync_right_after_delete_does_not_bring_it_back(admin_client, account, zen):
    """ZEN Master keeps listing a deleted object briefly; the console's copy stays gone."""
    from copy import deepcopy
    from datetime import UTC, datetime, timedelta

    from app.models import AuditEvent, ZenObject
    from app.zen.sync import DELETE_GRACE_SECONDS, sync_account

    obj = db.session.query(ZenObject).filter_by(kind="target", zen_id=100).one()
    row = deepcopy(next(t for t in zen.targets["srt"] if t["id"] == 100))
    admin_client.post(f"/objects/{obj.id}/delete", data={"confirm_name": obj.name})
    zen.targets["srt"].append(row)  # ZEN still lists it for a moment
    sync_account(account)
    db.session.refresh(obj)
    assert obj.is_active is False

    # Past the grace window, an object ZEN still lists wasn't really deleted: it returns.
    ev = db.session.query(AuditEvent).filter_by(zen_object_id=obj.id, action="delete").one()
    ev.timestamp = datetime.now(UTC) - timedelta(seconds=DELETE_GRACE_SECONDS + 5)
    db.session.commit()
    sync_account(account)
    db.session.refresh(obj)
    assert obj.is_active is True
