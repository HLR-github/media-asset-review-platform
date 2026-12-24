"""Dashboard, global search, review inbox, notifications and SSE endpoints."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import func, select

from app.api.backup import get_summary as get_backup_summary
from app.api.common import json_body
from app.errors import ApiError
from app.events_bus import sse_response
from app.extensions import db
from app.models import (
    ASSET_STATUSES,
    DOC_STATUSES,
    Activity,
    Asset,
    AssetVersion,
    AuditLog,
    Document,
    DocumentVersion,
    Task,
    iso,
)
from app.permissions import (
    can_access_activity,
    can_view_asset,
    can_view_document,
    ensure_authenticated,
    require_roles,
)
from app.serializers import (
    activity_json,
    asset_summary_json,
    document_summary_json,
    task_json,
)

logger = logging.getLogger("app.misc_api")
bp = Blueprint("misc_api", __name__, url_prefix="/api")


# --------------------------------------------------------------------- helpers
def _visible_assets(user) -> list[Asset]:
    rows = db.session.execute(select(Asset).order_by(Asset.updated_at.desc())).scalars().all()
    return [a for a in rows if can_view_asset(user, a)]


def _visible_documents(user) -> list[Document]:
    rows = db.session.execute(select(Document).order_by(Document.updated_at.desc())).scalars().all()
    return [d for d in rows if can_view_document(user, d)]


def _visible_activities(user) -> list[Activity]:
    rows = db.session.execute(select(Activity).order_by(Activity.created_at.desc())).scalars().all()
    return [a for a in rows if can_access_activity(user, a)]


def _notif_redis():
    return current_app.extensions["redis"]


def _last_read(user_id: int) -> int:
    try:
        raw = _notif_redis().get(f"notif:read:{user_id}")
        return int(raw) if raw else 0
    except Exception:
        return 0


# ------------------------------------------------------------------- dashboard
@bp.get("/dashboard/summary")
def dashboard_summary():
    user = ensure_authenticated()
    assets = _visible_assets(user)
    documents = _visible_documents(user)
    activities = _visible_activities(user)
    asset_status = {s: 0 for s in ASSET_STATUSES}
    for a in assets:
        asset_status[a.status] = asset_status.get(a.status, 0) + 1
    doc_status = {s: 0 for s in DOC_STATUSES}
    for d in documents:
        doc_status[d.status] = doc_status.get(d.status, 0) + 1
    my_tasks_total = db.session.scalar(select(func.count(Task.id)).where(Task.assignee_id == user.id)) or 0
    my_tasks_open = db.session.scalar(
        select(func.count(Task.id)).where(Task.assignee_id == user.id, Task.status != "DONE")
    ) or 0
    my_tasks = db.session.execute(
        select(Task).where(Task.assignee_id == user.id).order_by(Task.id.desc()).limit(5)
    ).scalars().all()
    return jsonify({
        "user": {"id": user.id, "name": user.name, "role": user.role},
        "counts": {
            "activities": len(activities),
            "assets": len(assets),
            "documents": len(documents),
            "pending_review": asset_status.get("SUBMITTED", 0) + doc_status.get("SUBMITTED", 0),
            "backup_failed": sum(1 for a in assets if a.backup_status == "FAILED"),
            "my_tasks": int(my_tasks_total),
            "my_tasks_open": int(my_tasks_open),
        },
        "asset_status": asset_status,
        "document_status": doc_status,
        "recent_assets": [asset_summary_json(a) for a in assets[:5]],
        "recent_documents": [document_summary_json(d) for d in documents[:5]],
        "recent_activities": [activity_json(a) for a in activities[:5]],
        "my_tasks": [task_json(t) for t in my_tasks],
    })


# ---------------------------------------------------------------------- search
@bp.get("/search")
def search():
    user = ensure_authenticated()
    q = (request.args.get("q") or "").strip().lower()
    if not q:
        return jsonify({"assets": [], "documents": [], "activities": [], "q": ""})
    limit = 10
    assets = [
        a for a in _visible_assets(user)
        if q in (a.title or "").lower() or q in (a.description or "").lower()
        or any(q in str(t).lower() for t in (a.tags or []))
    ][:limit]
    documents = [
        d for d in _visible_documents(user)
        if q in (d.title or "").lower()
    ][:limit]
    activities = [
        a for a in _visible_activities(user)
        if q in (a.title or "").lower() or q in (a.description or "").lower()
        or q in (a.term or "").lower() or q in (a.category or "").lower()
    ][:limit]
    return jsonify({
        "q": q,
        "assets": [asset_summary_json(a) for a in assets],
        "documents": [document_summary_json(d) for d in documents],
        "activities": [activity_json(a) for a in activities],
    })


# ----------------------------------------------------------------- review inbox
@bp.get("/review-inbox")
def review_inbox():
    user = require_roles("director", "editor")
    kind = (request.args.get("kind") or "").strip()
    items = []
    if kind in ("", "asset"):
        rows = db.session.execute(
            select(Asset).where(Asset.status == "SUBMITTED").order_by(Asset.updated_at.desc())
        ).scalars().all()
        for a in rows:
            items.append({
                "kind": "asset", "id": a.id, "title": a.title,
                "activity_id": a.activity_id, "activity_title": a.activity.title if a.activity else None,
                "owner_name": a.uploader.name if a.uploader else None,
                "status": a.status, "version_no": a.submitted_version_no or a.current_version,
                "updated_at": iso(a.updated_at), "url": f"/assets/{a.id}",
            })
    if kind in ("", "document"):
        rows = db.session.execute(
            select(Document).where(Document.status == "SUBMITTED").order_by(Document.updated_at.desc())
        ).scalars().all()
        for d in rows:
            items.append({
                "kind": "document", "id": d.id, "title": d.title,
                "doc_type": d.doc_type, "activity_id": d.activity_id,
                "activity_title": d.activity.title if d.activity else None,
                "owner_name": d.owner.name if d.owner else None,
                "status": d.status, "version_no": d.current_version_no,
                "updated_at": iso(d.submitted_at or d.updated_at), "url": f"/documents/{d.id}",
            })
    items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    return jsonify({"items": items, "total": len(items), "can_review": user.role == "director"})


# ------------------------------------------------------------------ notifications
@bp.get("/notifications")
def notifications():
    user = ensure_authenticated()
    try:
        limit = max(1, min(int(request.args.get("limit", 50)), 200))
    except (TypeError, ValueError):
        raise ApiError(422, "VALIDATION_ERROR", "limit 必须是整数")  from None
    items = []
    try:
        raw_items = _notif_redis().lrange(f"sse:recent:{user.id}", 0, -1)
    except Exception:
        logger.warning("notification store unavailable", exc_info=True)
        raw_items = []
    last_read = _last_read(user.id)
    unread = 0
    for raw in raw_items:
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        try:
            eid = int(payload.get("event_id", 0))
        except (TypeError, ValueError):
            eid = 0
        read = eid <= last_read
        if not read:
            unread += 1
        items.append({
            "event_id": str(payload.get("event_id", "")),
            "type": payload.get("type") or "notification",
            "entity_id": payload.get("entity_id"),
            "occurred_at": payload.get("occurred_at"),
            "data": payload.get("data") or {},
            "read": read,
        })
    return jsonify({"items": items[:limit], "unread": unread, "last_read_event_id": last_read or None})


@bp.post("/notifications/read")
def notifications_read():
    user = ensure_authenticated()
    data = json_body()
    raw = data.get("last_event_id")
    if raw in (None, ""):
        try:
            raw = _notif_redis().get("events:seq") or 0
        except Exception:
            raw = 0
    try:
        target = int(raw)
    except (TypeError, ValueError):
        raise ApiError(422, "VALIDATION_ERROR", "last_event_id 必须是整数")  from None
    current = _last_read(user.id)
    new = max(current, target)
    try:
        _notif_redis().set(f"notif:read:{user.id}", str(new))
    except Exception:
        logger.warning("notification read marker store unavailable", exc_info=True)
    return jsonify({"ok": True, "last_read_event_id": new})


# ---------------------------------------------------------------------- SSE stream
@bp.get("/events/stream")
def events_stream():
    user = ensure_authenticated()
    last_event_id = request.headers.get("Last-Event-ID") or request.args.get("last_event_id")
    return sse_response(user.id, last_event_id)


# ------------------------------------------------------------------- quality KPIs
@bp.get("/quality/summary")
def quality_summary():
    """Read-only P1 quality metrics for the /quality page."""
    require_roles("director", "editor")
    backup = get_backup_summary()
    success = backup.get("SUCCESS", 0)
    total_jobs = max(1, backup.get("total", 0))
    assets_total = db.session.scalar(select(func.count(Asset.id))) or 0
    assets_success = db.session.scalar(select(func.count(Asset.id)).where(Asset.backup_status == "SUCCESS")) or 0
    assets_failed = db.session.scalar(select(func.count(Asset.id)).where(Asset.backup_status == "FAILED")) or 0
    versions_total = db.session.scalar(select(func.count(AssetVersion.id))) or 0
    docs_total = db.session.scalar(select(func.count(Document.id))) or 0
    versions_docs = db.session.scalar(select(func.count(DocumentVersion.id))) or 0
    audit_total = db.session.scalar(select(func.count(AuditLog.id))) or 0
    duplicate_groups = db.session.execute(
        select(Asset.sha256, func.count(Asset.id).label("n")).group_by(Asset.sha256).having(func.count(Asset.id) > 1)
    ).all()
    orphan_assets = db.session.scalar(
        select(func.count(Asset.id)).outerjoin(AssetVersion, AssetVersion.asset_id == Asset.id)
        .where(AssetVersion.id.is_(None))
    ) or 0
    pending_asset_review = db.session.scalar(select(func.count(Asset.id)).where(Asset.status == "SUBMITTED")) or 0
    pending_doc_review = db.session.scalar(select(func.count(Document.id)).where(Document.status == "SUBMITTED")) or 0
    checks = [
        {"name": "备份成功率", "status": "ok" if backup.get("FAILED", 0) == 0 else "warn",
         "detail": f"{success}/{backup.get('total', 0)} 个备份任务成功"},
        {"name": "素材备份覆盖", "status": "ok" if assets_failed == 0 else "warn",
         "detail": f"{assets_success}/{assets_total} 个素材已备份成功；{assets_failed} 个失败"},
        {"name": "数据完整性", "status": "ok" if orphan_assets == 0 else "warn",
         "detail": f"{orphan_assets} 个素材缺少版本记录；{len(duplicate_groups)} 组重复 sha256 (按活动/素材去重策略)"},
        {"name": "待审核队列", "status": "ok",
         "detail": f"素材 {pending_asset_review} 条，稿件 {pending_doc_review} 条待审核"},
    ]
    return jsonify({
        "backup": backup,
        "backup_success_rate": round(100.0 * success / total_jobs, 1),
        "asset_backup_success_rate": round(100.0 * assets_success / max(1, assets_total), 1),
        "assets_total": assets_total,
        "assets_backed_up": assets_success,
        "assets_failed": assets_failed,
        "asset_versions": versions_total,
        "documents_total": docs_total,
        "document_versions": versions_docs,
        "audit_entries": audit_total,
        "duplicate_checksum_groups": len(duplicate_groups),
        "assets_without_version": orphan_assets,
        "pending_asset_review": pending_asset_review,
        "pending_document_review": pending_doc_review,
        "checks": checks,
    })


@bp.get("/quality/agent-report")
def quality_agent_report():
    """Latest offline Quality Agent report, read-only and director-only."""
    require_roles("director")
    reports_dir = Path(current_app.root_path).parent / "reports" / "quality_agent"
    report_path = reports_dir / "latest_report.json"
    evaluation_path = reports_dir / "evaluation_summary.json"
    if not report_path.exists():
        return jsonify({
            "available": False,
            "message": "尚无质量巡检报告。请先运行 scripts/evaluate_quality_agent.py。",
        })
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        evaluation = (
            json.loads(evaluation_path.read_text(encoding="utf-8"))
            if evaluation_path.exists()
            else None
        )
    except (OSError, ValueError):
        logger.exception("cannot read Quality Agent report")
        return jsonify({"available": False, "message": "质量巡检报告文件不可读。"})
    return jsonify({
        "available": True,
        "report": report,
        "evaluation": evaluation,
    })
