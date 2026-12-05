"""SCTE-35: the message builder and checker, the send route, the log."""

from __future__ import annotations

import base64

import pytest

from app.models import AuditEvent, ZenObject, db
from app.zen import scte35

# Published splice_insert example (ANSI/SCTE 35, sample 14.2): a cue-out,
# event 0x4800008F, 60.293 s break with auto-return, and an avail descriptor.
SAMPLE = "/DAvAAAAAAAA///wFAVIAACPf+/+c2nALv4AUsz1AAAAAAAKAAhDVUVJAAABNWLbowo="


def obj(kind, zen_id):
    return db.session.query(ZenObject).filter_by(kind=kind, zen_id=zen_id).one()


# ---- builder and checker ------------------------------------------------------


def test_crc_of_a_published_section_leaves_no_residue():
    assert scte35.crc32_mpeg2(base64.b64decode(SAMPLE)) == 0


def test_published_sample_reads_correctly():
    s = scte35.check(base64.b64decode(SAMPLE))
    assert s.command == "splice_insert"
    assert s.event_id == 0x4800008F
    assert s.out_of_network and s.auto_return and s.immediate is False
    assert s.duration_seconds == pytest.approx(60.2936, abs=1e-3)


def test_cue_out_round_trips():
    data = scte35.splice_insert(1234, out_of_network=True, duration_seconds=30)
    assert scte35.to_base64(data) == "/DAgAAAAAAAAAP/wDwUAAATSf//+ACky4AABAAAAAE3XJ6Q="
    s = scte35.check(data)
    assert (s.event_id, s.out_of_network, s.immediate) == (1234, True, True)
    assert s.duration_seconds == 30 and s.auto_return
    assert s.describe() == "cue-out, event 1234, 30s break, auto-return"


def test_cue_in_has_no_duration():
    s = scte35.check(scte35.splice_insert(7, out_of_network=False))
    assert s.describe() == "cue-in, event 7"
    assert s.duration_seconds is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"event_id": -1, "out_of_network": True},
        {"event_id": 2**32, "out_of_network": True},
        {"event_id": 1, "out_of_network": True, "duration_seconds": 0},
        {"event_id": 1, "out_of_network": True, "duration_seconds": 86401},
    ],
)
def test_builder_refuses_out_of_range_values(kwargs):
    event_id = kwargs.pop("event_id")
    with pytest.raises(scte35.Scte35Error):
        scte35.splice_insert(event_id, **kwargs)


def test_pasted_text_as_base64_hex_or_0x_hex():
    raw = base64.b64decode(SAMPLE)
    assert scte35.decode_text(SAMPLE) == raw
    assert scte35.decode_text(raw.hex()) == raw
    assert scte35.decode_text("0x" + raw.hex().upper()) == raw
    assert scte35.decode_text(f"  {SAMPLE[:20]}\n{SAMPLE[20:]} ") == raw


@pytest.mark.parametrize(
    "data, message",
    [
        (b"\x00" * 20, "table_id 0xFC"),
        (base64.b64decode(SAMPLE)[:-1], "Length mismatch"),
        (base64.b64decode(SAMPLE)[:-1] + b"\x00", "CRC-32"),
    ],
)
def test_checker_refuses_bad_sections(data, message):
    with pytest.raises(scte35.Scte35Error, match=message):
        scte35.check(data)


def test_garbage_text_is_refused():
    for text in ("", "not base64 at all!", "abc"):
        with pytest.raises(scte35.Scte35Error):
            scte35.decode_text(text)


# ---- send route ---------------------------------------------------------------


def test_cue_out_is_posted_and_audited(admin_client, account, zen):
    s = obj("source", 1)
    resp = admin_client.post(
        f"/objects/{s.id}/scte35",
        data={"mode": "cue_out", "event_id": "1234", "duration": "30", "auto_return": "1"},
    )
    assert resp.status_code == 200
    expected = "/DAgAAAAAAAAAP/wDwUAAATSf//+ACky4AABAAAAAE3XJ6Q="
    assert zen.calls[-1] == ("POST", "/sources/1/scte35", {"scte35": expected})
    html = resp.get_data(as_text=True)
    assert "Sent cue-out, event 1234, 30s break, auto-return." in html
    assert expected in html
    assert resp.headers["HX-Trigger"] == "scte35-sent"
    event = db.session.query(AuditEvent).one()
    assert event.action.startswith("scte35 cue-out, event 1234") and event.status_code == 200


def test_cue_in_without_auto_return_field(admin_client, account, zen):
    s = obj("source", 1)
    admin_client.post(
        f"/objects/{s.id}/scte35", data={"mode": "cue_in", "event_id": "1234", "duration": "30"}
    )
    sent = base64.b64decode(zen.calls[-1][2]["scte35"])
    assert scte35.check(sent).describe() == "cue-in, event 1234"


def test_pasted_message_is_sent_as_base64(admin_client, account, zen):
    s = obj("source", 1)
    hex_text = base64.b64decode(SAMPLE).hex()
    admin_client.post(f"/objects/{s.id}/scte35", data={"mode": "raw", "raw": hex_text})
    assert zen.calls[-1][2] == {"scte35": SAMPLE}


def test_bad_input_sends_nothing(admin_client, account, zen):
    s = obj("source", 1)
    before = len(zen.calls)
    cases = [
        ({"mode": "raw", "raw": "/DAvAAAA"}, ""),
        ({"mode": "cue_out", "event_id": "x"}, "whole number"),
        ({"mode": "cue_out", "event_id": "1", "duration": "soon"}, "number of seconds"),
        ({"mode": "nope"}, "Pick Cue-out"),
    ]
    for data, message in cases:
        resp = admin_client.post(f"/objects/{s.id}/scte35", data=data)
        html = resp.get_data(as_text=True)
        assert "obj-result--error" in html and message in html
        assert "HX-Trigger" not in resp.headers
    assert len(zen.calls) == before
    assert db.session.query(AuditEvent).count() == 0


def test_dry_run_sends_nothing(admin_client, account, zen):
    s = obj("source", 1)
    before = len(zen.calls)
    resp = admin_client.post(
        f"/objects/{s.id}/scte35", data={"mode": "cue_in", "event_id": "5", "dry_run": "1"}
    )
    assert len(zen.calls) == before
    assert "Dry run: would have sent cue-in, event 5." in resp.get_data(as_text=True)
    assert "HX-Trigger" not in resp.headers
    assert db.session.query(AuditEvent).one().dry_run


def test_zen_error_is_shown_and_audited(admin_client, account, zen):
    s = obj("source", 1)
    zen.fail[("POST", "/sources/1/scte35")] = (400, "SCTE-35 insertion is not enabled")
    resp = admin_client.post(f"/objects/{s.id}/scte35", data={"mode": "cue_in", "event_id": "5"})
    html = resp.get_data(as_text=True)
    assert "SCTE-35 insertion is not enabled" in html and "HTTP 400" in html
    assert db.session.query(AuditEvent).one().status_code == 400


def test_only_sources_take_scte35(admin_client, account):
    t = obj("target", 100)
    data = {"mode": "cue_in", "event_id": "5"}
    assert admin_client.post(f"/objects/{t.id}/scte35", data=data).status_code == 404
    assert admin_client.get(f"/objects/{t.id}/scte35/log").status_code == 404


def test_needs_account_access(client, account, make_user, zen):
    from tests.conftest import login

    make_user()
    login(client, "op@example.com", "operator-pass-1")
    s = obj("source", 1)
    resp = client.post(f"/objects/{s.id}/scte35", data={"mode": "cue_in", "event_id": "5"})
    assert resp.status_code == 404
    assert not any(c[1].endswith("/scte35") for c in zen.calls)


# ---- log and page -------------------------------------------------------------


def test_log_lists_newest_first_over_six_hours(admin_client, account, zen):
    zen.scte35_log = [
        {
            "created_at": "2026-12-05T10:00:00.000Z",
            "message": "older",
            "pid": 500,
            "splice_command_type": 5,
            "scte_hex": "fc30",
        },
        {
            "created_at": "2026-12-05T11:00:00.000Z",
            "message": "newer",
            "pid": 500,
            "seg_type": "Provider Placement Opportunity Start",
            "scte_hex": "fc31",
        },
    ]
    s = obj("source", 1)
    html = admin_client.get(f"/objects/{s.id}/scte35/log").get_data(as_text=True)
    assert html.index("newer") < html.index("older")
    assert "Provider Placement Opportunity Start" in html and "splice_insert" in html
    params = zen.scte35_params[-1]
    assert params["source_id"] == 1
    assert params["from"].endswith("Z") and params["to"].endswith("Z")


def test_log_empty_and_error(admin_client, account, zen):
    s = obj("source", 1)
    html = admin_client.get(f"/objects/{s.id}/scte35/log").get_data(as_text=True)
    assert "No SCTE-35 messages" in html
    zen.fail[("GET", "/scte35")] = (500, "Log unavailable")
    html = admin_client.get(f"/objects/{s.id}/scte35/log").get_data(as_text=True)
    assert "Log unavailable" in html


def test_source_page_has_the_form_and_warns_when_insertion_is_off(admin_client, account, zen):
    from app.zen.sync import sync_account

    s = obj("source", 1)
    html = admin_client.get(f"/objects/{s.id}").get_data(as_text=True)
    assert 'id="scte35"' in html and "data-confirm=" in html
    assert "insertion is off" not in html  # unknown: no warning

    zen.sources[0]["enable_scte35_insertion"] = 0
    sync_account(account)
    html = admin_client.get(f"/objects/{s.id}").get_data(as_text=True)
    assert "insertion is off" in html

    t = obj("target", 100)
    assert 'id="scte35"' not in admin_client.get(f"/objects/{t.id}").get_data(as_text=True)
