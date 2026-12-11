"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()  # no-op in Docker; useful for local `flask run` outside container

DEFAULT_ZEN_API_BASE = "https://api.zen.zixi.com/v2"


def _require(name: str) -> str:
    """Read a required env var or raise a clear error."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set. Copy .env.example to .env and fill in real values.")
    return value


class Config:
    """Base config — instance attributes so env vars are read fresh at
    each instantiation, which makes testing with monkeypatch reliable."""

    def __init__(self) -> None:
        self.ENV = os.getenv("FLASK_ENV", "production")
        self.SECRET_KEY = _require("SECRET_KEY")
        self.FERNET_KEY = _require("FERNET_KEY")

        self.SQLALCHEMY_DATABASE_URI = os.getenv(
            "DATABASE_URL",
            "sqlite:////app/data/zixi-control-console.db",
        )
        self.SQLALCHEMY_TRACK_MODIFICATIONS = False

        self.BOOTSTRAP_ADMIN_EMAIL = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "admin@example.com")
        self.BOOTSTRAP_ADMIN_PASSWORD = os.getenv("BOOTSTRAP_ADMIN_PASSWORD")

        # Default for new accounts; each account stores its own base.
        self.ZEN_API_BASE = (
            os.getenv("ZEN_API_BASE", DEFAULT_ZEN_API_BASE).strip().rstrip("/")
            or DEFAULT_ZEN_API_BASE
        )
        # Minimum seconds between syncs of one account triggered by page polls.
        self.ZEN_SYNC_INTERVAL = int(os.getenv("ZEN_SYNC_INTERVAL", "30"))
        self.ZEN_TIMEOUT = float(os.getenv("ZEN_TIMEOUT", "15"))
        # Largest request body (workbook uploads are capped at 10 MB).
        self.MAX_CONTENT_LENGTH = 12 * 1024 * 1024

        # Shared with Caddy, which sends it in X-Authentik-Gate on requests Authentik
        # let through; only then is X-Authentik-Email trusted (empty = no single sign-on).
        self.AUTHENTIK_GATE_SECRET = os.getenv("AUTHENTIK_GATE_SECRET", "").strip()

        self.WTF_CSRF_ENABLED = os.getenv("WTF_CSRF_ENABLED", "true").lower() == "true"
