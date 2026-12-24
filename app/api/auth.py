"""Authentication API: login with failure limiting, logout, current user."""
import logging

from flask import Blueprint, current_app, g, jsonify, request, session
from sqlalchemy import select

from app.api.common import json_body
from app.audit import write_audit
from app.errors import ApiError
from app.extensions import db
from app.models import User
from app.security import ensure_csrf_token, verify_password
from app.serializers import user_json

logger = logging.getLogger("app.auth_api")
auth_bp = Blueprint("auth_api", __name__, url_prefix="/api/auth")


def _client_ip() -> str:
    return request.remote_addr or "unknown"


def _rate_key(email: str) -> str:
    return f"login:fail:{_client_ip()}:{email}"


def _check_rate_limit(email: str) -> None:
    try:
        raw = current_app.extensions["redis"].get(_rate_key(email))
        if raw is not None and int(raw) >= int(current_app.config["LOGIN_MAX_ATTEMPTS"]):
            ttl = current_app.extensions["redis"].ttl(_rate_key(email))
            retry = max(1, int(ttl)) if ttl and int(ttl) > 0 else int(current_app.config["LOGIN_WINDOW_SECONDS"])
            raise ApiError(429, "RATE_LIMITED", f"登录失败次数过多，请 {retry} 秒后再试", {"retry_after": retry})
    except ApiError:
        raise
    except Exception:
        logger.warning("login rate limit store unavailable; continuing without limiting", exc_info=True)


def _record_failure(email: str) -> None:
    try:
        r = current_app.extensions["redis"]
        key = _rate_key(email)
        pipe = r.pipeline()
        pipe.incr(key)
        pipe.expire(key, int(current_app.config["LOGIN_WINDOW_SECONDS"]), nx=True)
        pipe.execute()
    except Exception:
        logger.warning("failed to record login failure in redis", exc_info=True)


def attempt_login(email: str, password: str) -> User:
    email = (email or "").strip().lower()
    if not email or not password:
        raise ApiError(422, "VALIDATION_ERROR", "请输入邮箱和密码")
    _check_rate_limit(email)
    user = db.session.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if user is None or not verify_password(user.password_hash, password):
        _record_failure(email)
        # Make an audit record for failed attempts without revealing which part failed.
        g.user_id = None
        if user is None:
            write_audit("login_failed", "user", None, {"email": email, "ip": _client_ip()})
        else:
            write_audit("login_failed", "user", user.id, {"email": email, "ip": _client_ip()})
        db.session.commit()
        raise ApiError(401, "INVALID_CREDENTIALS", "邮箱或密码不正确")
    if not user.is_active:
        raise ApiError(403, "USER_DISABLED", "账号已被停用，请联系导演")

    session.clear()
    session["user_id"] = user.id
    session.permanent = True
    token = ensure_csrf_token()
    g.user = user
    g.user_id = user.id
    write_audit("login", "user", user.id, {"email": user.email, "ip": _client_ip()})
    db.session.commit()
    logger.info("login success user_id=%s ip=%s", user.id, _client_ip())
    return user, token


@auth_bp.post("/login")
def login():
    data = json_body()
    user, token = attempt_login(str(data.get("email") or ""), str(data.get("password") or ""))
    return jsonify({"user": user_json(user), "csrf_token": token})


@auth_bp.post("/logout")
def logout():
    if g.get("user") is not None:
        write_audit("logout", "user", g.user.id, {})
        db.session.commit()
    session.clear()
    return jsonify({"ok": True})


@auth_bp.get("/me")
def me():
    if g.get("user") is None:
        raise ApiError(401, "UNAUTHENTICATED", "请先登录")
    return jsonify({"user": user_json(g.user), "csrf_token": ensure_csrf_token()})


@auth_bp.post("/change-password")
def change_password():
    if g.get("user") is None:
        raise ApiError(401, "UNAUTHENTICATED", "请先登录")
    data = json_body()
    current = str(data.get("current_password") or "")
    new = str(data.get("new_password") or "")
    if not verify_password(g.user.password_hash, current):
        raise ApiError(422, "INVALID_PASSWORD", "当前密码不正确")
    if not (8 <= len(new) <= 128):
        raise ApiError(422, "VALIDATION_ERROR", "新密码长度需为 8-128 位", {"fields": ["new_password"]})
    from app.security import hash_password

    g.user.password_hash = hash_password(new)
    write_audit("change_password", "user", g.user.id, {})
    db.session.commit()
    return jsonify({"ok": True})
