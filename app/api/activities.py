"""Activities API: list/create/detail/patch and per-activity analytics."""
from flask import Blueprint, jsonify, request
from sqlalchemy import func, or_, select

from app.api.common import json_body, page_args, paginated, parse_datetime, text_field
from app.audit import write_audit
from app.errors import ApiError
from app.events_bus import publish_event
from app.extensions import db
from app.models import (
    ACTIVITY_STATUSES,
    ASSET_STATUSES,
    DOC_STATUSES,
    Activity,
    Asset,
    Document,
    DocumentCollaborator,
    Task,
)
from app.permissions import active_users, can_access_activity, ensure_authenticated, require_roles
from app.serializers import activity_json

bp = Blueprint("activities_api", __name__, url_prefix="/api/activities")


def activity_recipients(activity) -> list[int]:
    """Users allowed to see this activity (contributors need a doc collab)."""
    return [u.id for u in active_users() if can_access_activity(u, activity)]


def _contributor_activity_ids(user_id: int):
    return (
        select(Document.activity_id)
        .join(DocumentCollaborator, DocumentCollaborator.document_id == Document.id)
        .where(DocumentCollaborator.user_id == user_id)
    )


def _get_accessible_activity(activity_id: int, user=None):
    user = user or ensure_authenticated()
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        raise ApiError(404, "NOT_FOUND", "活动不存在")
    if not can_access_activity(user, activity):
        raise ApiError(403, "FORBIDDEN", "当前账号无权访问该活动")
    return activity


@bp.get("")
def list_activities():
    user = ensure_authenticated()
    page, per_page = page_args()
    stmt = select(Activity)
    if user.role == "contributor":
        stmt = stmt.where(Activity.id.in_(_contributor_activity_ids(user.id)))
    q = (request.args.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Activity.title.like(like), Activity.description.like(like)))
    for field in ("status", "term", "category"):
        value = (request.args.get(field) or "").strip()
        if value:
            stmt = stmt.where(getattr(Activity, field) == value)
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.execute(
        stmt.order_by(Activity.created_at.desc(), Activity.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).scalars().all()
    return jsonify(paginated([activity_json(a) for a in rows], total, page, per_page))


@bp.post("")
def create_activity():
    user = require_roles("director")
    data = json_body()
    title = text_field(data, "title", 200, required=True)
    description = text_field(data, "description", 5000)
    term = text_field(data, "term", 80)
    category = text_field(data, "category", 80)
    deadline = parse_datetime(data.get("deadline_at"), "deadline_at")
    activity = Activity(
        title=title,
        description=description,
        term=term,
        category=category,
        owner_id=user.id,
        deadline_at=deadline,
        status="OPEN",
    )
    db.session.add(activity)
    db.session.flush()
    write_audit("activity_created", "activity", activity.id, {"title": title})
    db.session.commit()
    publish_event("activity.created", activity.id, activity_recipients(activity), {"title": title})
    return jsonify({"activity": activity_json(activity)}), 201


@bp.get("/<int:activity_id>")
def get_activity(activity_id: int):
    user = ensure_authenticated()
    activity = _get_accessible_activity(activity_id, user)
    stats = {
        "assets": db.session.scalar(select(func.count(Asset.id)).where(Asset.activity_id == activity.id)) or 0,
        "documents": db.session.scalar(select(func.count(Document.id)).where(Document.activity_id == activity.id)) or 0,
        "tasks": db.session.scalar(select(func.count(Task.id)).where(Task.activity_id == activity.id)) or 0,
    }
    return jsonify({"activity": activity_json(activity), "stats": stats})


@bp.patch("/<int:activity_id>")
def update_activity(activity_id: int):
    require_roles("director")
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        raise ApiError(404, "NOT_FOUND", "活动不存在")
    data = json_body()
    changed = []
    for field, max_len in (("title", 200), ("description", 5000), ("term", 80), ("category", 80)):
        if field in data:
            value = text_field(data, field, max_len, required=(field == "title"))
            setattr(activity, field, value)
            changed.append(field)
    if "deadline_at" in data:
        activity.deadline_at = parse_datetime(data.get("deadline_at"), "deadline_at")
        changed.append("deadline_at")
    if "status" in data:
        status = str(data.get("status") or "")
        if status not in ACTIVITY_STATUSES:
            raise ApiError(422, "VALIDATION_ERROR", "活动状态不合法", {"fields": ["status"]})
        activity.status = status
        changed.append("status")
    write_audit("activity_updated", "activity", activity.id, {"changed": changed})
    db.session.commit()
    publish_event(
        "activity.updated", activity.id, activity_recipients(activity),
        {"changed": changed, "title": activity.title, "status": activity.status},
    )
    return jsonify({"activity": activity_json(activity)})


def _status_counts(model, activity_id: int) -> dict:
    rows = db.session.execute(
        select(model.status, func.count()).where(model.activity_id == activity_id).group_by(model.status)
    ).all()
    return {status: int(count) for status, count in rows}


@bp.get("/<int:activity_id>/analytics")
def activity_analytics(activity_id: int):
    user = ensure_authenticated()
    activity = _get_accessible_activity(activity_id, user)
    asset_counts = {s: 0 for s in ASSET_STATUSES}
    asset_counts.update(_status_counts(Asset, activity.id))
    doc_counts = {s: 0 for s in DOC_STATUSES}
    doc_counts.update(_status_counts(Document, activity.id))
    task_counts = dict(
        db.session.execute(
            select(Task.status, func.count()).where(Task.activity_id == activity.id).group_by(Task.status)
        ).all()
    )
    reviewed = sum(asset_counts[s] for s in ("SUBMITTED", "APPROVED", "REJECTED", "PUBLISHED", "ARCHIVED"))
    asset_approved = asset_counts["APPROVED"] + asset_counts["PUBLISHED"] + asset_counts["ARCHIVED"]
    submitted_docs = doc_counts["SUBMITTED"] + doc_counts["APPROVED"] + doc_counts["PUBLISHED"] + doc_counts["ARCHIVED"]
    doc_published = doc_counts["PUBLISHED"] + doc_counts["ARCHIVED"]
    return jsonify(
        {
            "activity": activity_json(activity),
            "assets": asset_counts,
            "documents": doc_counts,
            "tasks": {
                "TODO": int(task_counts.get("TODO", 0)),
                "DOING": int(task_counts.get("DOING", 0)),
                "DONE": int(task_counts.get("DONE", 0)),
                "total": int(sum(task_counts.values())),
                "completion_rate": round(
                    100.0 * int(task_counts.get("DONE", 0)) / max(1, int(sum(task_counts.values()))), 1
                ),
            },
            "asset_approval_rate": round(100.0 * asset_approved / max(1, reviewed), 1),
            "document_publish_rate": round(100.0 * doc_published / max(1, submitted_docs), 1),
        }
    )
