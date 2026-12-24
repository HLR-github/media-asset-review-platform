"""Read-only audit log API (director only)."""
from flask import Blueprint, jsonify, request
from sqlalchemy import func, or_, select

from app.api.common import page_args, paginated
from app.errors import ApiError
from app.extensions import db
from app.models import AuditLog
from app.permissions import require_roles
from app.serializers import audit_json

bp = Blueprint("audit_api", __name__, url_prefix="/api/audit-logs")


@bp.get("")
def list_audit_logs():
    require_roles("director")
    page, per_page = page_args()
    stmt = select(AuditLog)
    q = (request.args.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(AuditLog.action.like(like), AuditLog.entity_type.like(like)))
    for param in ("action", "entity_type"):
        value = (request.args.get(param) or "").strip()
        if value:
            stmt = stmt.where(getattr(AuditLog, param) == value)
    for param in ("entity_id", "actor_id"):
        value = request.args.get(param)
        if value:
            try:
                stmt = stmt.where(getattr(AuditLog, param) == int(value))
            except ValueError:
                raise ApiError(422, "VALIDATION_ERROR", f"{param} 必须是整数")  from None
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.execute(
        stmt.order_by(AuditLog.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).scalars().all()
    return jsonify(paginated([audit_json(r) for r in rows], total, page, per_page))
