"""Flask application factory."""

from __future__ import annotations

import logging
import os

from flask import Flask
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect

from app.bootstrap import bootstrap_admin
from app.config import Config
from app.models import User, db

APP_VERSION = os.getenv("APP_VERSION", "dev")

login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = "Please sign in to access that page."
login_manager.login_message_category = "info"

csrf = CSRFProtect()


@login_manager.user_loader
def load_user(user_id: str) -> User | None:
    return db.session.get(User, int(user_id))


def create_app(config: Config | None = None) -> Flask:
    """Create and configure the Flask application."""
    app = Flask(__name__, instance_relative_config=False)
    app.config.from_object(config or Config())

    _configure_logging(app)

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    from app.admin import bp as admin_bp
    from app.auth import bp as auth_bp
    from app.infra import bp as infra_bp
    from app.main import bp as main_bp
    from app.manage import bp as manage_bp
    from app.objects import bp as objects_bp
    from app.router import bp as router_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(objects_bp)
    app.register_blueprint(router_bp)
    app.register_blueprint(infra_bp)
    app.register_blueprint(manage_bp)

    from app.auth.sso import sign_in_from_gate

    app.before_request(sign_in_from_gate)

    from app.objects.service import MUTE_DURATIONS
    from app.zen.catalog import KIND_LABELS, STATUS_LABELS

    @app.url_defaults
    def version_static_urls(endpoint: str, values: dict) -> None:
        """?v=<version> on static URLs, so a deploy can't leave old CSS/JS cached."""
        if endpoint == "static" and "v" not in values:
            values["v"] = APP_VERSION

    @app.context_processor
    def inject_key_warnings() -> dict:
        """ZEN accounts whose API key expires soon or has expired, for admins."""
        from flask_login import current_user

        from app.models import ZenAccount, db

        if not (current_user.is_authenticated and current_user.is_admin):
            return {"key_warnings": []}
        accounts = db.session.query(ZenAccount).filter(ZenAccount.api_key_expires_on.isnot(None))
        return {"key_warnings": [a for a in accounts if a.key_expiry_state]}

    @app.context_processor
    def inject_globals() -> dict:
        return {
            "app_version": APP_VERSION,
            "kind_labels": KIND_LABELS,
            "status_labels": STATUS_LABELS,
            "mute_durations": MUTE_DURATIONS,
        }

    from app.timefmt import fmt_age, fmt_ago, fmt_until

    app.add_template_filter(fmt_ago, "ago")
    app.add_template_filter(fmt_age, "age")
    app.add_template_filter(fmt_until, "until")

    from app.zen.status import fmt_bps, fmt_duration

    app.add_template_filter(fmt_bps, "bps")
    app.add_template_filter(fmt_duration, "duration")

    # First-run bootstrap (idempotent — skips if users already exist)
    bootstrap_admin(app)

    app.logger.info("zixi-control-console started (env=%s)", app.config.get("ENV", "?"))
    return app


def _configure_logging(app: Flask) -> None:
    """Send Flask logs to stdout at the configured level."""
    level_name = os.getenv("LOG_LEVEL", "info").upper()
    level = getattr(logging, level_name, logging.INFO)

    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s in %(name)s: %(message)s"))
    app.logger.handlers.clear()
    app.logger.addHandler(handler)
    app.logger.setLevel(level)
