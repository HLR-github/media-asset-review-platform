"""Password hashing, CSRF token handling and small input helpers."""
import hmac
import re
import secrets

from flask import request, session
from werkzeug.security import check_password_hash, generate_password_hash

from app.errors import ApiError

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
CSRF_EXEMPT_PATHS = {"/api/auth/login", "/login"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def hash_password(password: str) -> str:
    return generate_password_hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    return check_password_hash(password_hash, password)


def ensure_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def csrf_token_valid() -> bool:
    expected = session.get("csrf_token")
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("_csrf_token")
    return bool(expected and supplied and hmac.compare_digest(str(expected), str(supplied)))


def is_email(value: str) -> bool:
    return bool(value and EMAIL_RE.match(value))


def validate_password(password: str) -> bool:
    return isinstance(password, str) and 8 <= len(password) <= 128


def require_fields(body: dict, *fields: str):
    missing = [f for f in fields if body.get(f) in (None, "")]
    if missing:
        raise ApiError(422, "VALIDATION_ERROR", f"缺少必填字段: {', '.join(missing)}", {"fields": missing})
