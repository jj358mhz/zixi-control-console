"""Shared pytest fixtures."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from tests.fake_zen import API_BASE, API_KEY, FakeSession, FakeZen, channel, source, target


@pytest.fixture
def app(monkeypatch, tmp_path):
    """A Flask app on a temp SQLite DB, with the bootstrap admin."""
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("FERNET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "test@example.com")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "test-password-123")
    monkeypatch.setenv("WTF_CSRF_ENABLED", "false")

    from app import create_app
    from app.bootstrap import bootstrap_admin
    from app.models import db
    from app.objects import routes as object_routes

    # Per-worker caches outlive an app; start each test empty.
    object_routes._PREVIEW_CACHE.clear()
    object_routes._STATS_CACHE.clear()
    from app.zen import forms as zen_forms

    zen_forms._LOOKUP_CACHE.clear()
    from app.zen import clusters as zen_clusters

    zen_clusters._CACHE.clear()
    zen_clusters._BX_CACHE.clear()
    from app.objects import service as object_service

    object_service._ACCOUNT_EVENTS_CACHE.clear()

    flask_app = create_app()
    with flask_app.app_context():
        db.create_all()
        bootstrap_admin(flask_app)
        yield flask_app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def zen(monkeypatch):
    """A fake ZEN Master with one source → pass-through channel → two targets."""
    fake = FakeZen()
    fake.sources = [
        source(1, "cam-1"),
        source(
            2,
            "cam-2",
            status="bad",
            activeStates=[{"type": "error", "code": "TS", "short_message": "No input"}],
        ),
    ]
    fake.channels = {
        "delivery": [channel(10, "main-out", source_id=1)],
        "adaptive": [channel(11, "abr", source_id=2, is_transcoding=1)],
    }
    fake.targets = {
        "srt": [target(100, "srt-cdn", channel_id=10)],
        "push": [target(101, "push-partner", channel_id=10, status="warning")],
        "publishing_target": [
            {
                "id": 102,
                "name": "hls-out",
                "generalStatus": "good",
                "is_enabled": 1,
                "adaptive_channel_id": 11,
            }
        ],
    }
    import app.zen.client as client_mod

    monkeypatch.setattr(client_mod.requests, "Session", lambda: FakeSession(fake))
    return fake


@pytest.fixture
def account(app, zen):
    """A ZEN account pointing at the fake, synced once."""
    from app.crypto import encrypt
    from app.models import ZenAccount, db
    from app.zen.sync import sync_account

    acct = ZenAccount(label="Prod", api_base=API_BASE, api_key_encrypted=encrypt(API_KEY))
    db.session.add(acct)
    db.session.commit()
    sync_account(acct)
    return acct


def login(client, email="test@example.com", password="test-password-123"):
    return client.post("/auth/login", data={"email": email, "password": password})


@pytest.fixture
def admin_client(client):
    login(client)
    return client


@pytest.fixture
def make_user(app):
    from app.auth.passwords import hash_password
    from app.models import User, db

    def _make(email="op@example.com", password="operator-pass-1", is_admin=False, accounts=()):
        user = User(
            email=email, password_hash=hash_password(password), is_admin=is_admin, is_active=True
        )
        user.accounts = list(accounts)
        db.session.add(user)
        db.session.commit()
        return user

    return _make
