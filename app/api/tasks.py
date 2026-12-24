"""Task API: director assigns photographers, assignee updates status."""
from flask import Blueprint, jsonify, request
from sqlalchemy import func, select

from app.api.common import json_body, page_args, paginated, parse_datetime, text_field
from app.audit import write_audit
from app.errors import ApiError
from app.events_bus import publish_event
from app.extensions import db
from app.models import TASK_STATUSES, Activity, Task, User
from app.serializers import task_json

bp = Blueprint("tasks_api", __name__, url_prefix="/api/tasks")


@bp.get("")
def list_tasks():
    from app.permissions import ensure_authenticated

    user = ensure_authenticated()
    page, per_page = page_args()
    stmt = select(Task)
    if request.args.get("mine") in ("1", "true", "yes"):
        stmt = stmt.where(Task.assignee_id == user.id)
    elif request.args.get("assignee_id"):
        try:
            assignee_id = int(request.args["assignee_id"])
        except ValueError:
            raise ApiError(422, "VALIDATION_ERROR", "assignee_id 必须是整数")  from None
        if assignee_id != user.id and user.role != "director":
            raise ApiError(403, "FORBIDDEN", "只能查看自己的任务")
        stmt = stmt.where(Task.assignee_id == assignee_id)
    if request.args.get("activity_id"):
        try:
            stmt = stmt.where(Task.activity_id == int(request.args["activity_id"]))
        except ValueError:
            raise ApiError(422, "VALIDATION_ERROR", "activity_id 必须是整数")  from None
    status = request.args.get("status")
    if status:
        if status not in TASK_STATUSES:
            raise ApiError(422, "VALIDATION_ERROR", "任务状态不合法")
        stmt = stmt.where(Task.status == status)
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.execute(
        stmt.order_by(Task.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).scalars().all()
    return jsonify(paginated([task_json(t) for t in rows], total, page, per_page))


@bp.post("")
def create_task():
    from app.permissions import require_roles

    require_roles("director")
    data = json_body()
    try:
        activity_id = int(data.get("activity_id"))
    except (TypeError, ValueError):
        raise ApiError(422, "VALIDATION_ERROR", "activity_id 必须是整数", {"fields": ["activity_id"]})  from None
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        raise ApiError(404, "NOT_FOUND", "活动不存在")
    title = text_field(data, "title", 200, required=True)
    description = text_field(data, "description", 5000)
    due_at = parse_datetime(data.get("due_at"), "due_at")
    assignee_id = data.get("assignee_id")
    if assignee_id in (None, ""):
        assignee = None
    else:
        try:
            assignee = db.session.get(User, int(assignee_id))
        except (TypeError, ValueError):
            raise ApiError(422, "VALIDATION_ERROR", "assignee_id 必须是整数", {"fields": ["assignee_id"]})  from None
        if assignee is None or not assignee.is_active:
            raise ApiError(422, "VALIDATION_ERROR", "指派对象不存在或已停用", {"fields": ["assignee_id"]})
        if assignee.role != "photographer":
            raise ApiError(422, "VALIDATION_ERROR", "任务只能指派给摄影师", {"fields": ["assignee_id"]})
    task = Task(
        activity_id=activity_id,
        title=title,
        description=description,
        assignee_id=assignee.id if assignee else None,
        due_at=due_at,
        status="TODO",
    )
    db.session.add(task)
    db.session.flush()
    write_audit("task_created", "task", task.id, {"activity_id": activity_id, "assignee_id": assignee.id if assignee else None})
    db.session.commit()
    from app.api.activities import activity_recipients

    recipients = set(activity_recipients(activity))
    if assignee:
        recipients.add(assignee.id)
    publish_event(
        "task.assigned", task.id, recipients,
        {"activity_id": activity_id, "title": task.title, "assignee_id": task.assignee_id},
    )
    return jsonify({"task": task_json(task)}), 201


@bp.patch("/<int:task_id>")
def update_task(task_id: int):
    from app.permissions import ensure_authenticated

    user = ensure_authenticated()
    task = db.session.get(Task, task_id)
    if task is None:
        raise ApiError(404, "NOT_FOUND", "任务不存在")
    is_director = user.role == "director"
    if not is_director and task.assignee_id != user.id:
        raise ApiError(403, "FORBIDDEN", "只能更新指派给自己的任务")
    data = json_body()
    if is_director:
        if "title" in data:
            task.title = text_field(data, "title", 200, required=True)
        if "description" in data:
            task.description = text_field(data, "description", 5000)
        if "due_at" in data:
            task.due_at = parse_datetime(data.get("due_at"), "due_at")
        if "assignee_id" in data:
            if data.get("assignee_id") in (None, ""):
                task.assignee_id = None
            else:
                try:
                    assignee = db.session.get(User, int(data["assignee_id"]))
                except (TypeError, ValueError):
                    raise ApiError(422, "VALIDATION_ERROR", "assignee_id 必须是整数")  from None
                if assignee is None or not assignee.is_active or assignee.role != "photographer":
                    raise ApiError(422, "VALIDATION_ERROR", "任务只能指派给有效摄影师")
                task.assignee_id = assignee.id
    if "status" in data:
        status = str(data.get("status") or "")
        if status not in TASK_STATUSES:
            raise ApiError(422, "VALIDATION_ERROR", "任务状态不合法", {"fields": ["status"]})
        task.status = status
    write_audit("task_updated", "task", task.id, {"status": task.status})
    db.session.commit()
    from app.api.activities import activity_recipients

    activity = db.session.get(Activity, task.activity_id)
    recipients = set(activity_recipients(activity)) if activity else set()
    if task.assignee:
        recipients.add(task.assignee.id)
    publish_event(
        "task.updated", task.id, recipients,
        {"activity_id": task.activity_id, "status": task.status, "title": task.title},
    )
    return jsonify({"task": task_json(task)})


# Nested alias: GET /api/activities/<activity_id>/tasks
from flask import Blueprint as _Blueprint

from app.permissions import can_access_activity

tasks_nested_bp = _Blueprint("tasks_nested_api", __name__, url_prefix="/api/activities")


@tasks_nested_bp.get("/<int:activity_id>/tasks")
def list_activity_tasks(activity_id: int):
    from app.permissions import ensure_authenticated

    user = ensure_authenticated()
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        raise ApiError(404, "NOT_FOUND", "活动不存在")
    if not can_access_activity(user, activity):
        raise ApiError(403, "FORBIDDEN", "当前账号无权访问该活动")
    page, per_page = page_args()
    stmt = select(Task).where(Task.activity_id == activity_id)
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.execute(
        stmt.order_by(Task.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).scalars().all()
    return jsonify(paginated([task_json(t) for t in rows], total, page, per_page))
