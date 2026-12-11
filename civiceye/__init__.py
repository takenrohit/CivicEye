"""CivicEye application factory."""
from __future__ import annotations

import logging
import os
from datetime import timezone
from zoneinfo import ZoneInfo

from flask import Flask, render_template
from flask_login import current_user

from .config import Config
from .extensions import csrf, db, limiter, login_manager, migrate


def create_app(config_object=None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_object or Config)

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("CIVICEYE_SECRET_KEY is not set. Copy .env.example to .env and set a random value.")

    os.makedirs(app.instance_path, exist_ok=True)
    os.makedirs(app.config["UPLOAD_DIR"], exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=True)
    _enable_sqlite_foreign_keys(app)
    csrf.init_app(app)
    limiter.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message_category = "info"
    login_manager.session_protection = "strong"

    from .models import User

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    from .blueprints import api, auth, citizen, media, map as map_bp, public, reports, staff, traffic
    app.register_blueprint(public.bp)
    app.register_blueprint(auth.bp)
    app.register_blueprint(citizen.bp)
    app.register_blueprint(staff.bp)
    app.register_blueprint(media.bp)
    app.register_blueprint(api.bp)
    app.register_blueprint(map_bp.bp)
    app.register_blueprint(reports.bp)
    app.register_blueprint(traffic.bp)

    # Load road graph for Phase 4 routing (if present and not under unit tests)
    from pathlib import Path
    graph_path = Path(app.instance_path) / "graph" / "study_area.graphml"
    if not app.config.get("TESTING") and graph_path.exists():
        from .services.routing.graph import load_road_graph
        try:
            with app.app_context():
                load_road_graph(str(graph_path))
            app.logger.info(f"Road graph loaded: {graph_path}")
        except Exception as exc:  # pragma: no cover - runtime
            app.logger.warning(f"Failed to load road graph: {exc}")

    from . import cli
    cli.register(app)

    _register_template_helpers(app)
    _register_errors(app)
    _security_headers(app)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return app


def _enable_sqlite_foreign_keys(app: Flask) -> None:
    """SQLite ignores foreign keys unless enabled per connection."""
    if not app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
        return
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    if event.contains(Engine, "connect", _fk_pragma):
        return
    event.listen(Engine, "connect", _fk_pragma)


def _fk_pragma(dbapi_conn, _record):
    if dbapi_conn.__class__.__module__.startswith("sqlite3"):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


def _register_template_helpers(app: Flask) -> None:
    from .categories import CATEGORIES, label
    from .services.workflow import STATUS_LABELS

    tz = ZoneInfo(app.config["DISPLAY_TZ"])

    @app.template_filter("local")
    def local_time(dt, fmt="%d %b %Y, %I:%M %p"):
        if dt is None:
            return "—"
        return dt.replace(tzinfo=timezone.utc).astimezone(tz).strftime(fmt) + " IST"

    @app.context_processor
    def inject():
        unread = 0
        if current_user.is_authenticated:
            from .models import Notification
            unread = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
        return {"CATEGORIES": CATEGORIES, "category_label": label, "STATUS_LABELS": STATUS_LABELS,
                "unread_notifications": unread}


def _register_errors(app: Flask) -> None:
    for code in (400, 403, 404, 413, 429, 500):
        def handler(e, code=code):
            if code == 500:
                db.session.rollback()  # the page itself queries the DB (notification badge)
            return render_template("error.html", code=code, error=e), code
        app.register_error_handler(code, handler)


def _security_headers(app: Flask) -> None:
    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        # Cross-origin requests get only the origin (no path, so complaint IDs in
        # URLs are not leaked). The OSM tile servers block requests with no Referer.
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(), microphone=()")
        # Content Security Policy: allow our own origin, Bootstrap/Leaflet/Chart.js
        # CDNs (with SRI hashes where possible), and OSM tile servers. Inline
        # scripts/styles are needed for the map/navigate page code; consider
        # moving them to static files and adding hashes in hardening.
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' "
            "https://cdn.jsdelivr.net https://unpkg.com; "
            "style-src 'self' 'unsafe-inline' "
            "https://cdn.jsdelivr.net https://unpkg.com; "
            "img-src 'self' data: https://tile.openstreetmap.org https://*.tile.openstreetmap.org https://cdn.jsdelivr.net https://unpkg.com; "
            "connect-src 'self' https://tile.openstreetmap.org https://*.tile.openstreetmap.org; "
            "frame-ancestors 'none';",
        )
        return resp
