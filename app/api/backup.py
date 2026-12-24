"""Backup job visibility and manual retry API."""
from datetime import timedelta

from flask import Blueprint, jsonify, request
from sqlalchemy import func, select

from app.api.common import page_args, paginated
from app.audit import write_audit
from app.errors import ApiError
from app.extensions import db
from app.metrics import refresh_backup_queue_metrics
from app.models import BACKUP_STATUSES, Asset, BackupJob, iso, utcnow
from app.permissions import require_roles

bp = Blueprint("backup_api", __name__, url_prefix="/api/backup-jobs")


def job_json(job) -> dict:
    return {
        "id": job.id,
        "asset_id": job.asset_id,
        "asset_title": job.asset.title if job.asset else None,
        "version_no": job.version_no,
        "target": job.target,
        "status": job.status,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "remote_key": job.remote_key,
        "remote_sha256": job.remote_sha256,
        "last_error": job.last_error,
        "next_attempt_at": iso(job.next_attempt_at),
        "created_at": iso(job.created_at),
        "updated_at": iso(job.updated_at),
        "completed_at": iso(job.completed_at),
    }


@bp.get("")
def list_jobs():
    require_roles("director", "editor")
    page, per_page = page_args()
    stmt = select(BackupJob)
    status = (request.args.get("status") or "").strip()
    if status:
        if status not in BACKUP_STATUSES:
            raise ApiError(422, "VALIDATION_ERROR", "备份状态不合法")
        stmt = stmt.where(BackupJob.status == status)
    if request.args.get("asset_id"):
        try:
            stmt = stmt.where(BackupJob.asset_id == int(request.args["asset_id"]))
        except ValueError:
            raise ApiError(422, "VALIDATION_ERROR", "asset_id 必须是整数")  from None
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.execute(
        stmt.order_by(BackupJob.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).scalars().all()
    result = paginated([job_json(j) for j in rows], total, page, per_page)
    result["summary"] = get_summary()
    return jsonify(result)


def get_summary() -> dict:
    rows = db.session.execute(
        select(BackupJob.status, func.count()).group_by(BackupJob.status)
    ).all()
    summary = {s: 0 for s in BACKUP_STATUSES}
    summary.update({s: int(n) for s, n in rows})
    summary["total"] = sum(summary[s] for s in BACKUP_STATUSES)
    return summary


@bp.get("/summary")
def summary_endpoint():
    require_roles("director", "editor")
    return jsonify(get_summary())


@bp.post("/<int:job_id>/retry")
def retry_job(job_id: int):
    require_roles("director")
    job = db.session.get(BackupJob, job_id)
    if job is None:
        raise ApiError(404, "NOT_FOUND", "备份任务不存在")
    if job.status != "FAILED":
        raise ApiError(409, "INVALID_STATE", f"备份任务状态 {job.status} 不允许重试", {"status": job.status})
    job.status = "PENDING"
    job.attempts = 0
    job.last_error = None
    job.next_attempt_at = utcnow() - timedelta(seconds=1)
    job.completed_at = None
    asset = db.session.get(Asset, job.asset_id)
    if asset is not None and job.version_no == asset.current_version:
        asset.backup_status = "PENDING"
        asset.backup_updated_at = utcnow()
    write_audit("backup_retry_requested", "backup_job", job.id, {"asset_id": job.asset_id, "version_no": job.version_no})
    db.session.commit()
    refresh_backup_queue_metrics()
    return jsonify({"job": job_json(job)})
