"""Asset API: upload (multipart), metadata, versions, submit, review, content."""
import hashlib
import io
import json
import logging
import re
import uuid
from datetime import timedelta

from flask import Blueprint, current_app, jsonify, request, send_file
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.api.common import json_body, page_args, paginated, text_field
from app.audit import write_audit
from app.cache import get_cached_asset_detail, invalidate_asset_cache, set_cached_asset_detail
from app.errors import ApiError
from app.events_bus import publish_event
from app.extensions import db
from app.faults import has_fault
from app.idempotency import idempotent
from app.metrics import UPLOAD_FAILURES, refresh_backup_queue_metrics
from app.models import (
    ASSET_STATUSES,
    Activity,
    Asset,
    AssetVersion,
    BackupJob,
    Document,
    DocumentCollaborator,
    ReviewRecord,
    Task,
    User,
    iso,
    utcnow,
)
from app.permissions import (
    can_submit_asset,
    can_upload_asset_to_activity,
    can_view_asset,
    ensure_authenticated,
    require_roles,
    users_who_can_view_asset,
)
from app.serializers import asset_detail_json, asset_summary_json, asset_version_json
from app.storage import StorageError, validate_upload

logger = logging.getLogger("app.assets_api")
bp = Blueprint("assets_api", __name__, url_prefix="/api/assets")


def _tags(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                raise ApiError(422, "VALIDATION_ERROR", "tags 不是合法的 JSON 数组", {"fields": ["tags"]})  from None
        else:
            value = re.split(r"[,，]", text)
    if not isinstance(value, list):
        raise ApiError(422, "VALIDATION_ERROR", "tags 必须是数组", {"fields": ["tags"]})
    result = []
    for item in value:
        if not isinstance(item, str):
            raise ApiError(422, "VALIDATION_ERROR", "tags 元素必须是字符串", {"fields": ["tags"]})
        item = item.strip()
        if item and item not in result:
            if len(item) > 50:
                raise ApiError(422, "VALIDATION_ERROR", "单个标签不能超过 50 字", {"fields": ["tags"]})
            result.append(item)
    if len(result) > 30:
        raise ApiError(422, "VALIDATION_ERROR", "标签不能超过 30 个", {"fields": ["tags"]})
    return result


def _visible_asset_stmt(user):
    stmt = select(Asset)
    if user.role in ("director", "editor"):
        return stmt
    if user.role == "viewer":
        return stmt.where(Asset.status.in_(("PUBLISHED", "ARCHIVED")))
    if user.role == "photographer":
        task_ids = select(Task.id).where(Task.assignee_id == user.id)
        return stmt.where(or_(Asset.uploader_id == user.id, Asset.task_id.in_(task_ids)))
    if user.role == "contributor":
        activity_ids = (
            select(Document.activity_id)
            .join(DocumentCollaborator, DocumentCollaborator.document_id == Document.id)
            .where(DocumentCollaborator.user_id == user.id)
        )
        return stmt.where(Asset.activity_id.in_(activity_ids))
    return stmt.where(db.false())


@bp.get("")
def list_assets():
    user = ensure_authenticated()
    page, per_page = page_args()
    stmt = _visible_asset_stmt(user)
    q = (request.args.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Asset.title.like(like), Asset.description.like(like), Asset.original_filename.like(like)))
    status = (request.args.get("status") or "").strip()
    if status:
        if status not in ASSET_STATUSES:
            raise ApiError(422, "VALIDATION_ERROR", "素材状态不合法")
        stmt = stmt.where(Asset.status == status)
    for param in ("activity_id", "uploader_id", "task_id"):
        value = request.args.get(param)
        if value:
            try:
                stmt = stmt.where(getattr(Asset, param) == int(value))
            except ValueError:
                raise ApiError(422, "VALIDATION_ERROR", f"{param} 必须是整数")  from None
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.execute(
        stmt.order_by(Asset.created_at.desc(), Asset.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).scalars().all()
    return jsonify(paginated([asset_summary_json(a) for a in rows], total, page, per_page))


def _load_asset(asset_id: int, user) -> Asset:
    asset = db.session.get(Asset, asset_id)
    if asset is None:
        raise ApiError(404, "NOT_FOUND", "素材不存在")
    if not can_view_asset(user, asset):
        raise ApiError(403, "FORBIDDEN", "当前账号无权查看该素材")
    return asset


def _locked_asset(asset_id: int) -> Asset:
    """Load an asset for a state-changing transaction.

    Two reviewers (or a reviewer and an editor) can race for the same version.
    InnoDB row locks make the second transaction observe the first transition
    after it commits instead of both reading stale state and double-writing.
    """
    asset = db.session.execute(
        select(Asset).where(Asset.id == asset_id).with_for_update()
    ).scalar_one_or_none()
    if asset is None:
        raise ApiError(404, "NOT_FOUND", "素材不存在")
    return asset


@bp.get("/<int:asset_id>")
def get_asset(asset_id: int):
    user = ensure_authenticated()
    asset = _load_asset(asset_id, user)
    if user.role != "director":
        cached = get_cached_asset_detail(asset_id)
        if cached is not None:
            return jsonify(cached)
        fresh = asset_detail_json(asset, include_error=False)
        set_cached_asset_detail(asset_id, fresh)
        return jsonify(fresh)
    return jsonify(asset_detail_json(asset, include_error=True))


def _read_upload() -> tuple[str, str, bytes, str]:
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise ApiError(422, "FILE_REQUIRED", "请选择要上传的文件", {"fields": ["file"]})
    head = upload.stream.read(32)
    upload.stream.seek(0)
    safe_name, mime = validate_upload(upload.filename, upload.mimetype, head)
    limit = int(current_app.config["MAX_UPLOAD_MB"]) * 1024 * 1024
    data = upload.stream.read(limit + 1)
    if len(data) > limit:
        UPLOAD_FAILURES.labels(reason="too_large").inc()
        raise ApiError(413, "FILE_TOO_LARGE", f"文件大小超过 {current_app.config['MAX_UPLOAD_MB']}MB 限制")
    if not data:
        UPLOAD_FAILURES.labels(reason="empty").inc()
        raise ApiError(422, "EMPTY_FILE", "上传的文件为空", {"fields": ["file"]})
    return safe_name, mime, data, hashlib.sha256(data).hexdigest()


def _ensure_can_edit(user, asset):
    role_ok = user.role in ("director", "editor") or (
        user.role == "photographer" and asset.uploader_id == user.id
    )
    if not role_ok and not has_fault("permission_bypass"):
        raise ApiError(403, "FORBIDDEN", "当前账号无权修改该素材")
    if asset.status not in ("DRAFT", "REJECTED") and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", f"素材当前状态 {asset.status} 不允许该操作", {"status": asset.status})


def _add_asset_version(asset: Asset, *, safe_name: str, mime: str, data: bytes, sha256: str, note: str, actor):
    """Add a NEW version to an asset; caller has already checked permission/state."""
    version_no = asset.current_version + 1
    ext = safe_name.rsplit(".", 1)[1].lower() if "." in safe_name else "bin"
    key = f"assets/{asset.id}/v{version_no}/{uuid.uuid4().hex}.{ext}"
    storage = current_app.extensions["storage"]
    wrote = False
    if not has_fault("orphan_file"):
        try:
            storage.put_object("primary", key, io.BytesIO(data), len(data), mime)
            wrote = True
        except StorageError:
            UPLOAD_FAILURES.labels(reason="storage_error").inc()
            raise ApiError(502, "STORAGE_ERROR", "对象存储写入失败，请稍后重试")  from None
    try:
        version = AssetVersion(
            asset_id=asset.id,
            version_no=version_no,
            storage_key=key,
            original_filename=safe_name,
            mime=mime,
            size=len(data),
            sha256=sha256,
            note=note,
            created_by=actor.id,
        )
        db.session.add(version)
        asset.current_version = version_no
        asset.original_filename = safe_name
        asset.mime = mime
        asset.size = len(data)
        asset.sha256 = sha256
        asset.status = "DRAFT"
        asset.submitted_version_no = None
        asset.backup_status = "PENDING"
        asset.backup_updated_at = utcnow()
        db.session.add(
            BackupJob(
                asset_id=asset.id,
                version_no=version_no,
                target="SECONDARY_MINIO",
                status="PENDING",
                attempts=0,
                max_attempts=int(current_app.config["BACKUP_MAX_ATTEMPTS"]),
                next_attempt_at=utcnow() - timedelta(seconds=1),
            )
        )
        write_audit(
            "asset_version_uploaded" if version_no > 1 else "asset_created",
            "asset",
            asset.id,
            {"version_no": version_no, "sha256": sha256, "size": len(data), "filename": safe_name},
        )
        db.session.commit()
        wrote = False  # ownership transferred to the committed record
    except SQLAlchemyError:
        db.session.rollback()
        if wrote:
            storage.remove_object("primary", key)
        raise
    except Exception:
        db.session.rollback()
        if wrote:
            storage.remove_object("primary", key)
        raise
    invalidate_asset_cache(asset.id)
    refresh_backup_queue_metrics()
    publish_event(
        "asset.uploaded" if version_no == 1 else "asset.version_created",
        asset.id,
        users_who_can_view_asset(asset),
        {"asset_id": asset.id, "title": asset.title, "version_no": version_no, "status": asset.status,
         "uploader_id": actor.id, "sha256": sha256},
    )
    return version


def _create_asset_impl(activity_id_override=None):
    user = ensure_authenticated()
    if activity_id_override is not None:
        activity_id = activity_id_override
    else:
        try:
            activity_id = int(request.form.get("activity_id", ""))
        except ValueError:
            raise ApiError(422, "VALIDATION_ERROR", "请选择所属活动", {"fields": ["activity_id"]})  from None
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        raise ApiError(404, "NOT_FOUND", "活动不存在")
    task = None
    if request.form.get("task_id"):
        try:
            task = db.session.get(Task, int(request.form["task_id"]))
        except ValueError:
            raise ApiError(422, "VALIDATION_ERROR", "task_id 必须是整数")  from None
        if task is None or task.activity_id != activity.id:
            raise ApiError(422, "VALIDATION_ERROR", "任务不存在或不属于该活动", {"fields": ["task_id"]})
    if not can_upload_asset_to_activity(user, activity, task):
        raise ApiError(403, "FORBIDDEN", "当前账号无权在该活动上传素材")
    safe_name, mime, data, sha256 = _read_upload()
    title = (request.form.get("title") or "").strip() or safe_name
    if len(title) > 200:
        raise ApiError(422, "VALIDATION_ERROR", "标题不能超过 200 字", {"fields": ["title"]})
    description = (request.form.get("description") or "").strip()
    note = (request.form.get("note") or "").strip()[:500]
    tags = _tags(request.form.get("tags"))

    if not has_fault("duplicate_upload"):
        existing = db.session.execute(
            select(Asset)
            .join(AssetVersion, AssetVersion.asset_id == Asset.id)
            .where(Asset.activity_id == activity.id, AssetVersion.sha256 == sha256)
            .order_by(Asset.id.asc())
            .limit(1)
        ).scalar_one_or_none()
        if existing is not None:
            return {"duplicate": True, "asset": asset_detail_json(existing)}, 200

    asset = Asset(
        activity_id=activity.id,
        task_id=task.id if task else None,
        uploader_id=user.id,
        title=title,
        description=description,
        tags=tags,
        original_filename=safe_name,
        mime=mime,
        size=len(data),
        sha256=sha256,
        current_version=1,
        status="DRAFT",
        backup_status="PENDING",
        backup_updated_at=utcnow(),
    )
    db.session.add(asset)
    db.session.flush()  # need asset.id for storage key
    try:
        storage = current_app.extensions["storage"]
        ext = safe_name.rsplit(".", 1)[1].lower() if "." in safe_name else "bin"
        key = f"assets/{asset.id}/v1/{uuid.uuid4().hex}.{ext}"
        wrote = False
        if not has_fault("orphan_file"):
            try:
                storage.put_object("primary", key, io.BytesIO(data), len(data), mime)
                wrote = True
            except StorageError:
                UPLOAD_FAILURES.labels(reason="storage_error").inc()
                raise ApiError(502, "STORAGE_ERROR", "对象存储写入失败，请稍后重试")  from None
        version = AssetVersion(
            asset_id=asset.id,
            version_no=1,
            storage_key=key,
            original_filename=safe_name,
            mime=mime,
            size=len(data),
            sha256=sha256,
            note=note,
            created_by=user.id,
        )
        db.session.add(version)
        db.session.add(
            BackupJob(
                asset_id=asset.id,
                version_no=1,
                target="SECONDARY_MINIO",
                status="PENDING",
                attempts=0,
                max_attempts=int(current_app.config["BACKUP_MAX_ATTEMPTS"]),
                next_attempt_at=utcnow() - timedelta(seconds=1),
            )
        )
        write_audit(
            "asset_created",
            "asset",
            asset.id,
            {"version_no": 1, "sha256": sha256, "size": len(data), "filename": safe_name, "activity_id": activity.id},
        )
        db.session.commit()
        wrote = False
    except ApiError:
        db.session.rollback()
        if "wrote" in locals() and wrote:
            storage.remove_object("primary", key)
        raise
    except Exception:
        db.session.rollback()
        if "wrote" in locals() and wrote:
            storage.remove_object("primary", key)
        raise
    invalidate_asset_cache(asset.id)
    refresh_backup_queue_metrics()
    publish_event(
        "asset.uploaded",
        asset.id,
        users_who_can_view_asset(asset),
        {"asset_id": asset.id, "title": asset.title, "version_no": 1, "status": "DRAFT",
         "uploader_id": user.id, "sha256": sha256},
    )
    return {"duplicate": False, "asset": asset_detail_json(asset)}, 201


@bp.patch("/<int:asset_id>")
@idempotent
def update_asset(asset_id: int):
    user = ensure_authenticated()
    asset = _locked_asset(asset_id)
    _ensure_can_edit(user, asset)
    data = json_body()
    if "title" in data:
        asset.title = text_field(data, "title", 200, required=True)
    if "description" in data:
        asset.description = text_field(data, "description", 5000)
    if "tags" in data:
        asset.tags = _tags(data.get("tags"))
    if "task_id" in data:
        if data.get("task_id") in (None, ""):
            asset.task_id = None
        else:
            try:
                task = db.session.get(Task, int(data["task_id"]))
            except (TypeError, ValueError):
                raise ApiError(422, "VALIDATION_ERROR", "task_id 必须是整数")  from None
            if task is None or task.activity_id != asset.activity_id:
                raise ApiError(422, "VALIDATION_ERROR", "任务不存在或不属于该活动")
            asset.task_id = task.id
    write_audit("asset_updated", "asset", asset.id, {"fields": sorted(k for k in data if k in ("title", "description", "tags", "task_id"))})
    db.session.commit()
    invalidate_asset_cache(asset.id)
    return {"asset": asset_detail_json(asset, include_error=(user.role == "director"))}


@bp.post("/<int:asset_id>/versions")
@idempotent
def upload_asset_version(asset_id: int):
    user = ensure_authenticated()
    asset = _locked_asset(asset_id)
    _ensure_can_edit(user, asset)
    safe_name, mime, data, sha256 = _read_upload()
    note = (request.form.get("note") or "").strip()[:500]
    _add_asset_version(asset, safe_name=safe_name, mime=mime, data=data, sha256=sha256, note=note, actor=user)
    return {"asset": asset_detail_json(asset, include_error=(user.role == "director"))}, 201


@bp.get("/<int:asset_id>/versions")
def list_asset_versions(asset_id: int):
    user = ensure_authenticated()
    asset = _load_asset(asset_id, user)
    return jsonify({"items": [asset_version_json(v) for v in asset.versions]})


@bp.get("/<int:asset_id>/versions/<int:version_no>/content")
def get_asset_content(asset_id: int, version_no: int):
    user = ensure_authenticated()
    asset = _load_asset(asset_id, user)
    version_obj = next((v for v in asset.versions if v.version_no == version_no), None)
    if version_obj is None:
        raise ApiError(404, "NOT_FOUND", "素材版本不存在")
    try:
        data = current_app.extensions["storage"].get_object_bytes("primary", version_obj.storage_key)
    except StorageError:
        raise ApiError(404, "FILE_MISSING", "对象存储中未找到该素材版本的文件内容")  from None
    # send_file(conditional=True) handles single-range Range requests with 206.
    return send_file(
        io.BytesIO(data),
        mimetype=version_obj.mime,
        download_name=version_obj.original_filename,
        as_attachment=request.args.get("download") == "1",
        conditional=True,
        max_age=0,
    )


@bp.post("/<int:asset_id>/submit")
@idempotent
def submit_asset(asset_id: int):
    user = ensure_authenticated()
    asset = _locked_asset(asset_id)
    if not can_submit_asset(user, asset):
        raise ApiError(403, "FORBIDDEN", "当前账号无权提交该素材")
    if asset.status not in ("DRAFT", "REJECTED") and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", f"素材当前状态 {asset.status} 不允许提交审核", {"status": asset.status})
    asset.status = "SUBMITTED"
    asset.submitted_version_no = asset.current_version
    write_audit("asset_submitted", "asset", asset.id, {"version_no": asset.current_version})
    db.session.commit()
    invalidate_asset_cache(asset.id)
    directors = [u.id for u in _active_users() if u.role == "director"]
    publish_event("asset.submitted", asset.id, directors, {"asset_id": asset.id, "title": asset.title, "version_no": asset.current_version, "status": "SUBMITTED"})
    return {"asset": asset_detail_json(asset, include_error=(user.role == "director"))}, 200


def _active_users():

    return db.session.execute(select(User).where(User.is_active.is_(True))).scalars().all()


def _review_asset_impl(asset_id: int, forced=None):
    user = require_roles("director")
    asset = _locked_asset(asset_id)
    data = json_body()
    decision = forced if forced is not None else str(data.get("decision") or "")
    if decision not in ("APPROVED", "REJECTED"):
        raise ApiError(422, "VALIDATION_ERROR", "decision 必须是 APPROVED 或 REJECTED", {"fields": ["decision"]})
    comment = text_field(data, "comment", 2000) or text_field(data, "reason", 2000)
    if decision == "REJECTED" and not comment:
        raise ApiError(422, "VALIDATION_ERROR", "驳回必须填写原因", {"fields": ["comment"]})

    version_no = asset.submitted_version_no or asset.current_version
    if data.get("version_no") is not None:
        try:
            requested = int(data["version_no"])
        except (TypeError, ValueError):
            raise ApiError(422, "VALIDATION_ERROR", "version_no 必须是整数", {"fields": ["version_no"]})  from None
        if requested != version_no and not has_fault("version_mismatch"):
            raise ApiError(409, "VERSION_MISMATCH", "提交审核的版本已变化，请刷新后重试", {"expected_version": version_no, "received_version": requested})
        version_no = requested
    existing = db.session.execute(
        select(ReviewRecord).where(ReviewRecord.asset_id == asset.id, ReviewRecord.version_no == version_no)
    ).scalars().first()
    state_ok = asset.status == "SUBMITTED"
    if existing is not None and has_fault("duplicate_review"):
        state_ok = True  # the duplicate_review fault deliberately re-opens an already reviewed version
    if not state_ok and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", f"素材当前状态 {asset.status} 不允许审核", {"status": asset.status})
    if asset.submitted_version_no != asset.current_version and not has_fault("version_mismatch") and not has_fault("illegal_state_transition") and version_no == asset.current_version:
        raise ApiError(409, "VERSION_MISMATCH", "提交的版本不是当前版本，请刷新后重试", {"expected_version": asset.submitted_version_no})
    if existing is not None and not has_fault("duplicate_review"):
        raise ApiError(409, "ALREADY_REVIEWED", "该版本已审核，不能重复审核", {"asset_id": asset.id, "version_no": version_no})
    record = ReviewRecord(asset_id=asset.id, version_no=version_no, reviewer_id=user.id, decision=decision, comment=comment or None)
    db.session.add(record)
    asset.status = decision
    write_audit("asset_reviewed", "asset", asset.id, {"decision": decision, "version_no": version_no, "comment": comment})
    db.session.commit()
    invalidate_asset_cache(asset.id)
    recipients = set(users_who_can_view_asset(asset)) | {asset.uploader_id}
    event_name = "asset.approved" if decision == "APPROVED" else "asset.rejected"
    publish_event(event_name, asset.id, recipients, {"asset_id": asset.id, "title": asset.title, "version_no": version_no, "status": decision, "decision": decision, "comment": comment})
    return {"asset": asset_detail_json(asset, include_error=(user.role == "director"))}, 200


@bp.post("/<int:asset_id>/review")
@idempotent
def review_asset(asset_id: int):
    return _review_asset_impl(asset_id, None)


@bp.post("/<int:asset_id>/approve")
@idempotent
def approve_asset(asset_id: int):
    return _review_asset_impl(asset_id, "APPROVED")


@bp.post("/<int:asset_id>/reject")
@idempotent
def reject_asset(asset_id: int):
    return _review_asset_impl(asset_id, "REJECTED")


@bp.get("/<int:asset_id>/reviews")
def asset_reviews(asset_id: int):
    user = ensure_authenticated()
    asset = _load_asset(asset_id, user)
    from app.serializers import review_json

    return jsonify({"items": [review_json(r) for r in asset.reviews]})


@bp.get("/<int:asset_id>/backup-status")
def asset_backup_status(asset_id: int):
    user = ensure_authenticated()
    asset = _load_asset(asset_id, user)
    jobs = db.session.execute(
        select(BackupJob).where(BackupJob.asset_id == asset.id).order_by(BackupJob.id.desc())
    ).scalars().all()
    return jsonify({
        "asset_id": asset.id,
        "backup_status": asset.backup_status,
        "backup_updated_at": iso(asset.backup_updated_at),
        "jobs": [{
            "id": j.id, "asset_id": j.asset_id, "version_no": j.version_no, "target": j.target,
            "status": j.status, "attempts": j.attempts, "max_attempts": j.max_attempts,
            "last_error": j.last_error, "next_attempt_at": iso(j.next_attempt_at),
            "completed_at": iso(j.completed_at), "created_at": iso(j.created_at), "updated_at": iso(j.updated_at),
        } for j in jobs],
    })


@bp.post("/<int:asset_id>/publish")
@idempotent
def publish_asset(asset_id: int):
    user = ensure_authenticated()
    asset = _locked_asset(asset_id)
    role_ok = user.role in ("director", "editor") or (user.role == "photographer" and asset.uploader_id == user.id)
    if not role_ok and not has_fault("permission_bypass"):
        raise ApiError(403, "FORBIDDEN", "当前账号无权发布该素材")
    if asset.status != "APPROVED" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", f"素材当前状态 {asset.status} 不允许发布", {"status": asset.status})
    asset.status = "PUBLISHED"
    write_audit("asset_published", "asset", asset.id, {"version_no": asset.current_version})
    db.session.commit()
    invalidate_asset_cache(asset.id)
    recipients = set(users_who_can_view_asset(asset)) | {asset.uploader_id}
    publish_event("asset.published", asset.id, recipients, {"asset_id": asset.id, "title": asset.title, "version_no": asset.current_version, "status": "PUBLISHED"})
    return {"asset": asset_detail_json(asset, include_error=(user.role == "director"))}, 200


@bp.post("/<int:asset_id>/archive")
@idempotent
def archive_asset(asset_id: int):
    user = require_roles("director")
    asset = _locked_asset(asset_id)
    data = json_body()
    override = text_field(data, "override_reason", 1000)
    if asset.status != "PUBLISHED" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", f"素材当前状态 {asset.status} 不允许归档", {"status": asset.status})
    if asset.backup_status != "SUCCESS" and not override:
        raise ApiError(409, "BACKUP_NOT_READY", "备份尚未成功，不能归档该素材", {"backup_status": asset.backup_status, "asset_id": asset.id})
    asset.status = "ARCHIVED"
    write_audit("asset_archived", "asset", asset.id, {"version_no": asset.current_version, "backup_status": asset.backup_status, "override_reason": override or None})
    db.session.commit()
    invalidate_asset_cache(asset.id)
    recipients = set(users_who_can_view_asset(asset)) | {asset.uploader_id}
    publish_event("asset.archived", asset.id, recipients, {"asset_id": asset.id, "title": asset.title, "version_no": asset.current_version, "status": "ARCHIVED"})
    return {"asset": asset_detail_json(asset, include_error=(user.role == "director"))}, 200


@bp.post("")
@idempotent
def create_asset():
    return _create_asset_impl()


# Nested alias: POST /api/activities/<activity_id>/assets (same semantics).
assets_nested_bp = Blueprint("assets_nested_api", __name__, url_prefix="/api/activities")


@assets_nested_bp.post("/<int:activity_id>/assets")
@idempotent
def create_activity_asset(activity_id: int):
    return _create_asset_impl(activity_id)
