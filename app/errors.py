"""Error envelope: {"error": {"code", "message", "request_id"}}."""
import logging

from flask import g, jsonify, request
from werkzeug.exceptions import HTTPException

from app.extensions import db

logger = logging.getLogger("app.error")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def error_body(code: str, message: str, details: dict | None = None) -> dict:
    error = {
        "code": code,
        "message": message,
        "request_id": getattr(g, "request_id", None),
    }
    body = {"error": error}
    if details:
        error["details"] = details
        # Convenience top-level mirrors for conflict/state fields (documented).
        for key, value in details.items():
            body.setdefault(key, value)
    return body


def _wants_json() -> bool:
    return request.path.startswith("/api/") or request.path.rstrip("/") in {
        "/healthz",
        "/readyz",
        "/metrics",
    }


def register_error_handlers(app):
    @app.errorhandler(ApiError)
    def handle_api_error(exc: ApiError):
        db.session.rollback()
        return jsonify(error_body(exc.code, exc.message, exc.details)), exc.status

    @app.errorhandler(HTTPException)
    def handle_http_exception(exc: HTTPException):
        db.session.rollback()
        if _wants_json():
            code = (exc.name or "HTTP_ERROR").upper().replace(" ", "_")
            message = exc.description or code
            if exc.code == 413:
                message = "上传内容超过服务器允许的大小上限"
            return jsonify(error_body(code, message)), exc.code or 500
        return exc

    @app.errorhandler(Exception)
    def handle_unexpected(exc: Exception):
        db.session.rollback()
        logger.exception(
            "unhandled exception",
            extra={
                "request_id": getattr(g, "request_id", None),
                "user_id": getattr(g, "user_id", None),
                "method": request.method,
                "path": request.path,
            },
        )
        if _wants_json():
            # Never leak stack traces, SQL or credentials in API responses.
            return jsonify(error_body("INTERNAL_ERROR", "服务器内部错误，请稍后重试")), 500
        return "服务器内部错误", 500
