"""Flask application factory for the media asset & review collaboration platform."""
from __future__ import annotations

import logging
import os
import time
import uuid

from flask import Flask, Response, g, jsonify, request, session
from sqlalchemy import text

from app.config import BASE_DIR, Config
from app.errors import ApiError, register_error_handlers
from app.extensions import db, migrate
from app.models import User
from app.security import WRITE_METHODS, csrf_token_valid, ensure_csrf_token


def create_app(config_object=None) -> Flask:
    try:
        from dotenv import load_dotenv

        load_dotenv(BASE_DIR / ".env")
    except Exception:
        pass

    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app.config.from_object(Config)
    if config_object is not None:
        if isinstance(config_object, dict):
            app.config.update(config_object)
        else:
            app.config.from_object(config_object)

    if app.config.get("APP_ENV") == "production":
        if not os.getenv("SECRET_KEY") or app.config["SECRET_KEY"] == "dev-insecure-secret-change-me":
            raise RuntimeError("生产环境必须通过环境变量设置安全的 SECRET_KEY")
    if app.config.get("APP_ENV") == "production" and app.config.get("FAULT_INJECTION_MODE"):
        raise RuntimeError("生产环境禁止启用 FAULT_INJECTION_MODE")

    app.config.setdefault("JSON_AS_ASCII", False)
    app.json.ensure_ascii = False
    app.config["MAX_CONTENT_LENGTH"] = int(app.config["MAX_UPLOAD_MB"]) * 1024 * 1024 + 2 * 1024 * 1024
    app.config.setdefault("SQLALCHEMY_ENGINE_OPTIONS", Config.SQLALCHEMY_ENGINE_OPTIONS)

    logging.basicConfig(
        level=getattr(logging, str(app.config.get("LOG_LEVEL", "INFO")).upper(), logging.INFO),
        force=not app.config.get("TESTING", False),
    )
    from app.logging_setup import JsonFormatter

    for _handler in logging.getLogger().handlers:
        _handler.setFormatter(JsonFormatter())

    db.init_app(app)
    migrate.init_app(app, db)

    # Redis client: constructed lazily (no network I/O at import time); features
    # that depend on Redis degrade gracefully just like the SSE bus does.
    import redis as redis_lib

    app.extensions["redis"] = redis_lib.Redis.from_url(
        app.config["REDIS_URL"], decode_responses=True,
        socket_connect_timeout=1, socket_timeout=2, health_check_interval=30,
    )
    try:
        from app.storage import ObjectStorage

        app.extensions["storage"] = ObjectStorage(app.config)
    except Exception:  # make import errors visible during app boot for local diagnostics
        app.logger.exception("failed to initialise storage")
        raise

    # --- blueprints ------------------------------------------------------
    from app.api.activities import bp as activities_bp
    from app.api.assets import assets_nested_bp
    from app.api.assets import bp as assets_bp
    from app.api.audit_logs import bp as audit_bp
    from app.api.auth import auth_bp
    from app.api.backup import bp as backup_bp
    from app.api.documents import documents_bp
    from app.api.misc import bp as misc_bp
    from app.api.tasks import bp as tasks_bp
    from app.api.tasks import tasks_nested_bp
    from app.api.users import bp as users_bp
    from app.pages import pages_bp

    for blueprint in (
        auth_bp, activities_bp, tasks_bp, tasks_nested_bp, assets_bp, assets_nested_bp,
        documents_bp, users_bp, audit_bp, backup_bp, misc_bp, pages_bp,
    ):
        app.register_blueprint(blueprint)

    register_error_handlers(app)

    # --- request lifecycle ------------------------------------------------
    @app.before_request
    def _before_request():
        g.request_id = (request.headers.get("X-Request-Id") or uuid.uuid4().hex[:16])[:64]
        g._started_at = time.monotonic()
        g.user = None
        g.user_id = None
        uid = session.get("user_id")
        if uid is not None:
            try:
                user = db.session.get(User, int(uid))
            except (TypeError, ValueError):
                user = None
            if user is not None and user.is_active:
                g.user = user
                g.user_id = user.id
            else:
                session.pop("user_id", None)
        if request.method in WRITE_METHODS and g.user is not None and request.path not in {
            "/api/auth/login", "/login",
        } and not csrf_token_valid():
            raise ApiError(403, "CSRF_FAILED", "CSRF 令牌缺失或无效，请刷新页面后重试")

    @app.after_request
    def _after_request(response):
        response.headers.setdefault("X-Request-Id", getattr(g, "request_id", ""))
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        try:
            from app.metrics import HTTP_DURATION, HTTP_REQUESTS

            rule = request.url_rule.rule if request.url_rule is not None else "unmatched"
            status = str(response.status_code)
            HTTP_REQUESTS.labels(request.method, rule, status).inc()
            started = getattr(g, "_started_at", None)
            if started is not None:
                HTTP_DURATION.labels(request.method, rule).observe(time.monotonic() - started)
            latency_ms = round((time.monotonic() - started) * 1000, 2) if started else 0
            app.logger.info(
                "request method=%s path=%s status=%s request_id=%s user_id=%s latency_ms=%.1f",
                request.method, request.path, response.status_code,
                getattr(g, "request_id", "-"), getattr(g, "user_id", "-"), latency_ms,
                extra={
                    "request_id": getattr(g, "request_id", "-"),
                    "user_id": getattr(g, "user_id", "-"),
                    "method": request.method,
                    "path": request.path,
                    "status": response.status_code,
                    "latency_ms": latency_ms,
                },
            )
        except Exception:  # pragma: no cover - metrics must never break a response
            app.logger.exception("failed to record request metrics")
        return response

    @app.context_processor
    def _inject_globals():
        return {
            "csrf_token": ensure_csrf_token,
            "current_user": getattr(g, "user", None),
        }

    # --- operational endpoints -------------------------------------------
    @app.get("/healthz")
    def healthz():
        return jsonify({"status": "ok", "service": "media-asset-review-platform"})

    @app.get("/readyz")
    def readyz():
        checks = {}
        ok = True
        try:
            db.session.execute(text("SELECT 1"))
            checks["mysql"] = "ok"
        except Exception as exc:  # noqa: BLE001 - diagnostic endpoint must not raise
            ok = False
            checks["mysql"] = "error"
            app.logger.warning("readiness mysql failed: %s", type(exc).__name__)
        try:
            app.extensions["redis"].ping()
            checks["redis"] = "ok"
        except Exception as exc:  # noqa: BLE001
            ok = False
            checks["redis"] = "error"
            app.logger.warning("readiness redis failed: %s", type(exc).__name__)
        try:
            app.extensions["storage"].check()
            checks["storage"] = "ok"
        except Exception as exc:  # noqa: BLE001
            ok = False
            checks["storage"] = "error"
            app.logger.warning("readiness storage failed: %s", type(exc).__name__)
        if not ok:
            db.session.rollback()
        return jsonify({"status": "ok" if ok else "degraded", "checks": checks}), (200 if ok else 503)

    @app.get("/metrics")
    def metrics():
        token = app.config.get("METRICS_TOKEN") or ""
        if token:
            supplied = request.headers.get("X-Metrics-Token", "")
            auth = request.headers.get("Authorization", "")
            if supplied != token and auth != f"Bearer {token}":
                raise ApiError(403, "FORBIDDEN", "metrics token 无效")
        from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

        return Response(generate_latest(), status=200, content_type=CONTENT_TYPE_LATEST)

    # convenience in templates / tests: expose app version
    app.config.setdefault("APP_VERSION", "0.1.0-p0p1")

    with app.app_context():
        # register model tables for Flask-Migrate autogeneration
        from app import models  # noqa: F401

    return app
