"""JSON serializers shared by API and server-rendered pages."""
from app.models import iso


def user_json(u) -> dict:
    return {
        "id": u.id,
        "name": u.name,
        "email": u.email,
        "role": u.role,
        "is_active": u.is_active,
        "created_at": iso(u.created_at),
    }


def activity_json(a) -> dict:
    return {
        "id": a.id,
        "title": a.title,
        "description": a.description,
        "term": a.term,
        "category": a.category,
        "owner_id": a.owner_id,
        "owner_name": a.owner.name if a.owner else None,
        "deadline_at": iso(a.deadline_at),
        "status": a.status,
        "created_at": iso(a.created_at),
        "updated_at": iso(a.updated_at),
    }


def task_json(t) -> dict:
    return {
        "id": t.id,
        "activity_id": t.activity_id,
        "activity_title": t.activity.title if t.activity else None,
        "title": t.title,
        "description": t.description,
        "assignee_id": t.assignee_id,
        "assignee_name": t.assignee.name if t.assignee else None,
        "due_at": iso(t.due_at),
        "status": t.status,
        "created_at": iso(t.created_at),
        "updated_at": iso(t.updated_at),
    }


def asset_version_json(v, include_urls: bool = True) -> dict:
    data = {
        "id": v.id,
        "asset_id": v.asset_id,
        "version_no": v.version_no,
        "original_filename": v.original_filename,
        "mime": v.mime,
        "size": v.size,
        "sha256": v.sha256,
        "note": v.note,
        "created_by": v.created_by,
        "creator_name": v.creator.name if v.creator else None,
        "created_at": iso(v.created_at),
    }
    if include_urls:
        data["content_url"] = f"/api/assets/{v.asset_id}/versions/{v.version_no}/content"
    return data


def review_json(r) -> dict:
    return {
        "id": r.id,
        "asset_id": r.asset_id,
        "version_no": r.version_no,
        "reviewer_id": r.reviewer_id,
        "reviewer_name": r.reviewer.name if r.reviewer else None,
        "decision": r.decision,
        "comment": r.comment,
        "created_at": iso(r.created_at),
    }


def backup_job_json(j, include_error: bool = False) -> dict:
    data = {
        "id": j.id,
        "asset_id": j.asset_id,
        "version_no": j.version_no,
        "target": j.target,
        "status": j.status,
        "attempts": j.attempts,
        "max_attempts": j.max_attempts,
        "remote_key": j.remote_key,
        "remote_sha256": j.remote_sha256,
        "next_attempt_at": iso(j.next_attempt_at),
        "created_at": iso(j.created_at),
        "updated_at": iso(j.updated_at),
        "completed_at": iso(j.completed_at),
    }
    if include_error:
        data["last_error"] = j.last_error
    return data


def asset_summary_json(a) -> dict:
    return {
        "id": a.id,
        "activity_id": a.activity_id,
        "activity_title": a.activity.title if a.activity else None,
        "task_id": a.task_id,
        "task_title": a.task.title if a.task else None,
        "uploader_id": a.uploader_id,
        "uploader_name": a.uploader.name if a.uploader else None,
        "title": a.title,
        "description": a.description,
        "tags": a.tags or [],
        "original_filename": a.original_filename,
        "mime": a.mime,
        "size": a.size,
        "sha256": a.sha256,
        "current_version": a.current_version,
        "status": a.status,
        "submitted_version_no": a.submitted_version_no,
        "backup_status": a.backup_status,
        "backup_updated_at": iso(a.backup_updated_at),
        "created_at": iso(a.created_at),
        "updated_at": iso(a.updated_at),
    }


def asset_detail_json(a, include_error: bool = False) -> dict:
    data = asset_summary_json(a)
    data["versions"] = [asset_version_json(v) for v in a.versions]
    data["latest_review"] = review_json(a.reviews[-1]) if a.reviews else None
    latest_job = None
    if a.versions:
        jobs = getattr(a, "_latest_backup_jobs", None)
        if jobs is None:
            from app.extensions import db
            from app.models import BackupJob

            job_rows = (
                db.session.query(BackupJob)
                .filter(BackupJob.asset_id == a.id)
                .order_by(BackupJob.id.desc())
                .limit(10)
                .all()
            )
            by_version = {}
            for j in job_rows:
                by_version.setdefault(j.version_no, j)
            latest_job = by_version.get(a.current_version)
        else:
            latest_job = jobs.get(a.current_version)
    data["backup_job"] = backup_job_json(latest_job, include_error=include_error) if latest_job else None
    if include_error:
        data["backup_last_error"] = latest_job.last_error if latest_job else None
    return data


def collaborator_json(c) -> dict:
    return {
        "id": c.id,
        "document_id": c.document_id,
        "user_id": c.user_id,
        "name": c.user.name if c.user else None,
        "email": c.user.email if c.user else None,
        "role": c.role,
        "assigned_by": c.assigned_by,
        "created_at": iso(c.created_at),
    }


def document_version_json(v, include_content: bool = True) -> dict:
    data = {
        "id": v.id,
        "document_id": v.document_id,
        "version_no": v.version_no,
        "content_hash": v.content_hash,
        "base_version_no": v.base_version_no,
        "author_id": v.author_id,
        "author_name": v.author.name if v.author else None,
        "change_summary": v.change_summary,
        "source_change_request_id": v.source_change_request_id,
        "created_at": iso(v.created_at),
    }
    if include_content:
        data["content"] = v.content
    return data


def document_review_json(r) -> dict:
    return {
        "id": r.id,
        "document_id": r.document_id,
        "version_id": r.version_id,
        "version_no": r.version.version_no if r.version else None,
        "reviewer_id": r.reviewer_id,
        "reviewer_name": r.reviewer.name if r.reviewer else None,
        "decision": r.decision,
        "comment": r.comment,
        "created_at": iso(r.created_at),
    }


def change_request_json(cr) -> dict:
    return {
        "id": cr.id,
        "document_id": cr.document_id,
        "base_version_id": cr.base_version_id,
        "base_version_no": cr.base_version.version_no if cr.base_version else None,
        "proposer_id": cr.proposer_id,
        "proposer_name": cr.proposer.name if cr.proposer else None,
        "proposed_content": cr.proposed_content,
        "change_summary": cr.change_summary,
        "status": cr.status,
        "reviewer_id": cr.reviewer_id,
        "reviewer_name": cr.reviewer.name if cr.reviewer else None,
        "review_comment": cr.review_comment,
        "resolved_at": iso(cr.resolved_at),
        "resolved_version_id": cr.resolved_version_id,
        "resolved_version_no": cr.resolved_version.version_no if cr.resolved_version else None,
        "created_at": iso(cr.created_at),
    }


def document_summary_json(d) -> dict:
    return {
        "id": d.id,
        "activity_id": d.activity_id,
        "activity_title": d.activity.title if d.activity else None,
        "doc_type": d.doc_type,
        "title": d.title,
        "owner_id": d.owner_id,
        "owner_name": d.owner.name if d.owner else None,
        "status": d.status,
        "current_version_no": d.current_version_no,
        "submitted_version_id": d.submitted_version_id,
        "approved_version_id": d.approved_version_id,
        "published_version_id": d.published_version_id,
        "submitted_by_id": d.submitted_by_id,
        "submitted_by_name": d.submitted_by.name if d.submitted_by else None,
        "submitted_at": iso(d.submitted_at),
        "last_returned_version_no": d.last_returned_version_no,
        "source_news_id": d.source_news_id,
        "created_at": iso(d.created_at),
        "updated_at": iso(d.updated_at),
    }


def document_detail_json(d, include_error: bool = False) -> dict:
    data = document_summary_json(d)
    versions = sorted(d.versions, key=lambda v: v.version_no)
    data["versions"] = [document_version_json(v, include_content=True) for v in versions]
    current = next((v for v in versions if v.version_no == d.current_version_no), None)
    data["current_version"] = document_version_json(current) if current else None
    data["collaborators"] = [collaborator_json(c) for c in d.collaborators]
    data["reviews"] = [document_review_json(r) for r in getattr(d, "reviews", [])]

    from sqlalchemy import select

    from app.extensions import db
    from app.models import ChangeRequest

    crs = (
        db.session.execute(
            select(ChangeRequest)
            .where(ChangeRequest.document_id == d.id)
            .order_by(ChangeRequest.id.desc())
        ).scalars().all()
    )
    data["change_requests"] = [change_request_json(cr) for cr in crs]
    data["open_change_requests"] = sum(1 for cr in crs if cr.status == "OPEN")
    return data


def audit_json(log) -> dict:
    return {
        "id": log.id,
        "actor_id": log.actor_id,
        "actor_name": log.actor.name if log.actor else None,
        "action": log.action,
        "entity_type": log.entity_type,
        "entity_id": log.entity_id,
        "request_id": log.request_id,
        "detail": log.detail or {},
        "created_at": iso(log.created_at),
    }
