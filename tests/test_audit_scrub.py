"""Masking secrets in audit entries: truncated replies, and the v0.0.16 migration."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from app.models import AuditEvent, User, db
from app.zen import forms

MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "migrations"
    / "versions"
    / "e1a7c3f5b902_mask_old_audit_snippets.py"
)


def _migration():
    spec = importlib.util.spec_from_file_location("mask_old_audit_snippets", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cut_short_replies_are_masked():
    reply = '{"result": {"name": "x", "Password": "p\\"w", "srt_passphrase": "q'
    out = forms.masked_text(reply)
    assert 'p\\"w' not in out and '"q' not in out and '"x"' in out
    assert out.count(forms.MASK) == 2


def test_cut_short_replies_lose_play_tokens():
    out = forms.masked_text('{"view_url": "zixi://__s:abc123@1.2.3.4:2077/s"')
    assert "abc123" not in out and "@1.2.3.4" in out


def test_harmless_text_is_untouched():
    assert forms.masked_text("not json") == "not json"
    assert forms.masked_text('{"name": "x", "tokens_used": 3') == '{"name": "x", "tokens_used": 3'


def test_migration_scrub():
    m = _migration()
    assert m.scrub('{"name": "x"}') is None
    assert m.scrub("plain") is None
    out = json.loads(m.scrub('{"result": {"password": "p", "view_url": "zixi://__s:t@h:2077/s"}}'))
    assert out["result"]["password"] == m.MASK
    assert out["result"]["view_url"] == f"zixi://__s:{m.MASK}@h:2077/s"
    assert "p2" not in m.scrub('{"a": 1, "srt_passphrase": "p2')
    # Already masked: nothing to do.
    assert m.scrub(json.dumps({"password": m.MASK})) is None


def test_migration_masks_existing_rows(app):
    admin = db.session.query(User).first()
    secret = json.dumps({"result": {"name": "s", "password": "hunter2"}})
    rows = [
        AuditEvent(user_id=admin.id, object_label="a", action="enable", response_snippet=secret),
        AuditEvent(
            user_id=admin.id,
            object_label="b",
            action="mute",
            response_snippet='{"view_url": "zixi://__s:tok@h:2077/s", "password": "x' + "…",
        ),
        AuditEvent(
            user_id=admin.id, object_label="c", action="refresh", response_snippet='{"ok": true}'
        ),
        AuditEvent(user_id=admin.id, object_label="d", action="disable", response_snippet=None),
    ]
    db.session.add_all(rows)
    db.session.commit()

    with db.engine.begin() as conn:
        changed = _migration().scrub_table(conn)

    assert changed == 2
    db.session.expire_all()
    snippets = {e.object_label: e.response_snippet for e in db.session.query(AuditEvent)}
    assert "hunter2" not in snippets["a"] and forms.MASK in snippets["a"]
    assert "tok" not in snippets["b"] and '"x' not in snippets["b"]
    assert snippets["c"] == '{"ok": true}'
    assert snippets["d"] is None
