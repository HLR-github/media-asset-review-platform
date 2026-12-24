"""User management API (director-managed; editors may read the user directory)."""
from flask import Blueprint, jsonify, request
from sqlalchemy import func, or_, select

from app.api.common import json_body, page_args, paginated, text_field
from app.audit import write_audit
from app.errors import ApiError
from app.extensions import db
from app.models import ROLES, User
from app.permissions import ensure_authenticated, require_roles
from app.security import hash_password, is_email, validate_password
from app.serializers import user_json

bp = Blueprint("users_api", __name__, url_prefix="/api/users")


@bp.get("")
def list_users():
    user = ensure_authenticated()
    if user.role not in ("director", "editor"):
        return jsonify({"items": [user_json(user)], "total": 1, "page": 1, "per_page": 20, "pages": 1})
    page, per_page = page_args(default_per_page=100, max_per_page=200)
    stmt = select(User)
    q = (request.args.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(User.name.like(like), User.email.like(like)))
    role = (request.args.get("role") or "").strip()
    if role:
        if role not in ROLES:
            raise ApiError(422, "VALIDATION_ERROR", "角色不合法")
        stmt = stmt.where(User.role == role)
    if request.args.get("include_inactive") not in ("1", "true", "yes"):
        stmt = stmt.where(User.is_active.is_(True))
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.execute(
        stmt.order_by(User.id.asc()).offset((page - 1) * per_page).limit(per_page)
    ).scalars().all()
    return jsonify(paginated([user_json(u) for u in rows], total, page, per_page))


@bp.post("")
def create_user():
    require_roles("director")
    data = json_body()
    name = text_field(data, "name", 120, required=True)
    email = text_field(data, "email", 255, required=True).lower()
    if not is_email(email):
        raise ApiError(422, "VALIDATION_ERROR", "邮箱格式不正确", {"fields": ["email"]})
    role = str(data.get("role") or "")
    if role not in ROLES:
        raise ApiError(422, "VALIDATION_ERROR", "角色不合法", {"fields": ["role"]})
    password = str(data.get("password") or "")
    if not validate_password(password):
        raise ApiError(422, "VALIDATION_ERROR", "密码长度需为 8-128 位", {"fields": ["password"]})
    if db.session.execute(select(User).where(User.email == email)).scalar_one_or_none():
        raise ApiError(409, "EMAIL_EXISTS", "该邮箱已被使用", {"fields": ["email"]})
    user = User(name=name, email=email, role=role, password_hash=hash_password(password), is_active=True)
    db.session.add(user)
    db.session.flush()
    write_audit("user_created", "user", user.id, {"email": email, "role": role})
    db.session.commit()
    return jsonify({"user": user_json(user)}), 201


@bp.patch("/<int:user_id>")
def update_user(user_id: int):
    actor = require_roles("director")
    user = db.session.get(User, user_id)
    if user is None:
        raise ApiError(404, "NOT_FOUND", "用户不存在")
    data = json_body()
    changes = []
    if "name" in data:
        user.name = text_field(data, "name", 120, required=True)
        changes.append("name")
    if "role" in data:
        role = str(data.get("role") or "")
        if role not in ROLES:
            raise ApiError(422, "VALIDATION_ERROR", "角色不合法", {"fields": ["role"]})
        if user.id == actor.id and role != "director":
            raise ApiError(409, "INVALID_STATE", "不能修改自己的导演角色")
        user.role = role
        changes.append("role")
    if "is_active" in data:
        if not isinstance(data.get("is_active"), bool):
            raise ApiError(422, "VALIDATION_ERROR", "is_active 必须是布尔值", {"fields": ["is_active"]})
        if user.id == actor.id and not data["is_active"]:
            raise ApiError(409, "INVALID_STATE", "不能停用当前登录账号")
        user.is_active = data["is_active"]
        changes.append("is_active")
    if data.get("password"):
        password = str(data["password"])
        if not validate_password(password):
            raise ApiError(422, "VALIDATION_ERROR", "密码长度需为 8-128 位", {"fields": ["password"]})
        user.password_hash = hash_password(password)
        changes.append("password")
    write_audit("user_updated", "user", user.id, {"changed": changes})
    db.session.commit()
    return jsonify({"user": user_json(user)})


@bp.get("/me")
def me():
    return jsonify({"user": user_json(ensure_authenticated())})
