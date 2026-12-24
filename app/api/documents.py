"""Document (NEWS/PUSH) API: versions, review workflow, collaborators, change requests."""
from __future__ import annotations

import difflib
import hashlib

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import func, or_, select

from app.api.common import json_body, page_args, paginated, text_field
from app.audit import write_audit
from app.errors import ApiError
from app.events_bus import publish_event
from app.extensions import db
from app.models import (
    DOC_STATUSES,
    DOC_TYPES,
    Activity,
    ChangeRequest,
    Document,
    DocumentCollaborator,
    DocumentReview,
    DocumentVersion,
    User,
    utcnow,
)
from app.permissions import (
    can_manage_document,
    can_submit_document,
    can_view_document,
    collab_role,
    document_authors,
    document_subscribers,
    has_fault,
    require_roles,
    users_who_can_view_document,
)
from app.serializers import (
    change_request_json,
    collaborator_json,
    document_detail_json,
    document_summary_json,
    document_version_json,
)

documents_bp = Blueprint("documents_api", __name__, url_prefix="/api")


# --------------------------------------------------------------------------- helpers
def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _max_chars() -> int:
    return int(current_app.config["MAX_DOCUMENT_CHARS"])


def _get_doc(doc_id: int) -> Document:
    doc = db.session.get(Document, doc_id)
    if doc is None:
        raise ApiError(404, "NOT_FOUND", "文档不存在")
    return doc


def _lock_doc(doc_id: int) -> Document:
    doc = db.session.execute(
        select(Document).where(Document.id == doc_id).with_for_update()
    ).scalar_one_or_none()
    if doc is None:
        raise ApiError(404, "NOT_FOUND", "文档不存在")
    return doc


def _current_version(doc: Document) -> DocumentVersion | None:
    for v in doc.versions:
        if v.version_no == doc.current_version_no:
            return v
    return None


def _edit_role_ok(user: User, doc: Document) -> bool:
    if has_fault("permission_bypass"):
        return True
    if user.role == "director" or doc.owner_id == user.id:
        return True
    if doc.doc_type != "PUSH":
        return False
    return collab_role(doc.id, user.id) in ("EDITOR", "CONTRIBUTOR")


def _ensure_view(user: User, doc: Document) -> None:
    if not can_view_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "无权查看该文档")


def _validate_content(data: dict, required: bool = False) -> str:
    value = data.get("content", "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ApiError(422, "VALIDATION_ERROR", "content 必须是字符串", {"fields": ["content"]})
    if required and value.strip() == "":
        raise ApiError(422, "EMPTY_CONTENT", "正文不能为空")
    if len(value) > _max_chars():
        raise ApiError(422, "VALIDATION_ERROR", f"正文超过最大长度 {_max_chars()} 字符", {"fields": ["content"]})
    return value


def _int_field(data: dict, name: str, required: bool = False):
    value = data.get(name)
    if value is None or value == "":
        if required:
            raise ApiError(422, "VALIDATION_ERROR", f"缺少必填字段: {name}", {"fields": [name]})
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            if isinstance(value, str):
                value = int(value)
            else:
                raise ValueError
        except (TypeError, ValueError):
            raise ApiError(422, "VALIDATION_ERROR", f"{name} 必须是整数", {"fields": [name]})  from None
    return value


def _visible_doc_stmt(user: User):
    stmt = select(Document)
    if user.role == "director":
        return stmt
    if user.role == "viewer":
        return stmt.where(Document.status.in_(("PUBLISHED", "ARCHIVED")))
    collab_ids = select(DocumentCollaborator.document_id).where(DocumentCollaborator.user_id == user.id)
    if user.role == "contributor":
        return stmt.where(Document.doc_type == "PUSH", Document.id.in_(collab_ids))
    return stmt.where(or_(Document.owner_id == user.id, Document.id.in_(collab_ids)))


def _doc_event_data(doc: Document, **extra) -> dict:
    data = {
        "document_id": doc.id,
        "title": doc.title,
        "doc_type": doc.doc_type,
        "status": doc.status,
        "version_no": doc.current_version_no,
    }
    data.update(extra)
    return data


def _get_activity_for_document(data: dict) -> Activity:
    activity_id = _int_field(data, "activity_id", required=True)
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        raise ApiError(422, "VALIDATION_ERROR", "活动不存在", {"fields": ["activity_id"]})
    return activity


# --------------------------------------------------------------------------- documents CRUD
@documents_bp.get("/documents")
def list_documents():
    user = g.user
    stmt = _visible_doc_stmt(user)
    q = (request.args.get("q") or "").strip()
    if q:
        stmt = stmt.where(Document.title.like(f"%{q[:200]}%"))
    doc_type = (request.args.get("doc_type") or "").strip()
    if doc_type:
        if doc_type not in DOC_TYPES:
            raise ApiError(422, "VALIDATION_ERROR", "doc_type 不合法")
        stmt = stmt.where(Document.doc_type == doc_type)
    status = (request.args.get("status") or "").strip()
    if status:
        if status not in DOC_STATUSES:
            raise ApiError(422, "VALIDATION_ERROR", "status 不合法")
        stmt = stmt.where(Document.status == status)
    activity_id = request.args.get("activity_id")
    if activity_id:
        try:
            stmt = stmt.where(Document.activity_id == int(activity_id))
        except ValueError:
            raise ApiError(422, "VALIDATION_ERROR", "activity_id 必须是整数")  from None
    if request.args.get("mine") in ("1", "true", "yes"):
        stmt = stmt.where(Document.owner_id == user.id)
    total = db.session.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    page, per_page = page_args()
    rows = db.session.execute(
        stmt.order_by(Document.updated_at.desc(), Document.id.desc())
        .limit(per_page)
        .offset((page - 1) * per_page)
    ).scalars().all()
    return jsonify(paginated([document_summary_json(d) for d in rows], total, page, per_page))


@documents_bp.post("/documents")
def create_document():
    return _create_document_impl(json_body())


@documents_bp.post("/activities/<int:activity_id>/documents")
def create_activity_document(activity_id: int):
    data = json_body()
    data["activity_id"] = activity_id
    return _create_document_impl(data)


def _create_document_impl(data: dict):
    user = g.user
    require_roles("director", "editor")
    doc_type = str(data.get("doc_type") or "").strip().upper()
    if doc_type not in DOC_TYPES:
        raise ApiError(422, "VALIDATION_ERROR", "doc_type 必须是 NEWS 或 PUSH", {"fields": ["doc_type"]})
    if doc_type == "PUSH" and user.role not in ("director", "editor") and not has_fault("permission_bypass"):
        raise ApiError(403, "FORBIDDEN", "推送稿只能由导演或编辑创建")
    activity = _get_activity_for_document(data)
    if activity.status == "CLOSED":
        raise ApiError(409, "ACTIVITY_CLOSED", "活动已关闭，不能新建文档")
    title = text_field(data, "title", 200, required=True)
    content = _validate_content(data)
    doc = Document(
        activity_id=activity.id,
        doc_type=doc_type,
        title=title,
        owner_id=user.id,
        status="DRAFT",
        current_version_no=1,
    )
    db.session.add(doc)
    db.session.flush()
    version = DocumentVersion(
        document_id=doc.id,
        version_no=1,
        content=content,
        content_hash=_content_hash(content),
        base_version_no=None,
        author_id=user.id,
        change_summary=text_field(data, "change_summary", 500) or "初始版本",
    )
    db.session.add(version)
    write_audit("document_created", "document", doc.id, {"doc_type": doc_type, "activity_id": activity.id})
    db.session.commit()
    publish_event("document.created", doc.id, document_authors(doc), _doc_event_data(doc))
    publish_event(
        "document.version_created", doc.id, document_authors(doc),
        _doc_event_data(doc, version_no=1, base_version_no=None, author_id=user.id,
                        author_name=user.name, author_role=user.role,
                        change_summary=version.change_summary, diff_summary="初始版本"),
    )
    return jsonify({"document": document_detail_json(doc)}), 201


@documents_bp.get("/documents/<int:doc_id>")
def get_document(doc_id: int):
    doc = _get_doc(doc_id)
    _ensure_view(g.user, doc)
    return jsonify({"document": document_detail_json(doc)})


def _diff_summary(old: str, new: str) -> str:
    chunks = list(
        difflib.unified_diff(
            old.splitlines(), new.splitlines(),
            fromfile="base", tofile="new", lineterm="", n=2,
        )
    )
    text = "\n".join(chunks)
    return text[:2000] if text else "(无文本差异)"


def _apply_draft_save(doc: Document, user: User, data: dict, *, require_content: bool):
    """Validate base_version_no and optionally append a new content version.

    Returns (title_changed, version_made, version, base_no, old_content, new_content, diff).
    """
    base_no = _int_field(data, "base_version_no", required=True)
    current = _current_version(doc)
    if current is None:
        raise ApiError(409, "VERSION_MISMATCH", "当前版本不存在，请联系管理员")
    if base_no != doc.current_version_no:
        raise ApiError(
            409, "VERSION_MISMATCH", "文档已被其他编辑更新，请刷新后基于最新版本重试",
            {
                "base_version_no": base_no,
                "current_version_no": doc.current_version_no,
                "latest": document_version_json(current, include_content=False),
                "latest_change_summary": current.change_summary,
            },
        )
    title_changed = False
    if "title" in data:
        new_title = text_field(data, "title", 200, required=True)
        if new_title != doc.title:
            doc.title = new_title
            title_changed = True
    version_made = False
    version = None
    diff = None
    if "content" in data or require_content:
        content = _validate_content(data, required=True)
        if content != current.content:
            old_content = current.content
            next_no = doc.current_version_no + 1
            version = DocumentVersion(
                document_id=doc.id,
                version_no=next_no,
                content=content,
                content_hash=_content_hash(content),
                base_version_no=doc.current_version_no,
                author_id=user.id,
                change_summary=text_field(data, "change_summary", 500) or "编辑更新正文",
            )
            db.session.add(version)
            doc.current_version_no = next_no
            # Editing a returned document continues the draft from the returned version.
            doc.status = "DRAFT"
            doc.submitted_version_id = None
            doc.submitted_by_id = None
            doc.submitted_at = None
            doc.approved_version_id = None
            doc.published_version_id = None
            diff = _diff_summary(old_content, content)
            version_made = True
    return title_changed, version_made, version, base_no, diff


def _emit_draft_events(doc: Document, user: User, version_made: bool, version, title_changed: bool,
                       base_no: int | None, diff: str | None):
    if title_changed:
        publish_event("document.updated", doc.id, document_subscribers(doc),
                      _doc_event_data(doc))
    if version_made and version is not None:
        publish_event(
            "document.version_created",
            doc.id,
            document_authors(doc),
            _doc_event_data(doc, version_no=version.version_no, base_version_no=base_no,
                            author_id=user.id, author_name=user.name, author_role=user.role,
                            change_summary=version.change_summary, diff_summary=diff),
        )


@documents_bp.patch("/documents/<int:doc_id>")
def update_document(doc_id: int):
    user = g.user
    doc = _lock_doc(doc_id)
    if not _edit_role_ok(user, doc):
        raise ApiError(403, "FORBIDDEN", "无权编辑该文档")
    if doc.status != "DRAFT" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "只有草稿可以编辑")
    data = json_body()
    if "content" in data:
        title_changed, version_made, version, base_no, diff = _apply_draft_save(doc, user, data, require_content=False)
    else:
        title_changed = False
        if "title" in data:
            new_title = text_field(data, "title", 200, required=True)
            if new_title != doc.title:
                doc.title = new_title
                title_changed = True
        version_made, version, base_no, diff = False, None, None, None
    if not title_changed and not version_made:
        db.session.rollback()
        return jsonify({"document": document_detail_json(doc)})
    audit_detail = {}
    if title_changed:
        audit_detail["fields"] = ["title"]
    if version_made:
        audit_detail["version_no"] = version.version_no
        audit_detail["base_version_no"] = base_no
    write_audit("document_updated" if not version_made else "document_version_saved",
                "document", doc.id, audit_detail)
    db.session.commit()
    _emit_draft_events(doc, user, version_made, version, title_changed, base_no, diff)
    return jsonify({"document": document_detail_json(doc)})


@documents_bp.put("/documents/<int:doc_id>/draft")
def save_document_draft(doc_id: int):
    user = g.user
    doc = _lock_doc(doc_id)
    if not _edit_role_ok(user, doc):
        raise ApiError(403, "FORBIDDEN", "无权编辑该文档")
    if doc.status != "DRAFT" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "只有草稿可以保存，已提交文档请先由主任退回")
    data = json_body()
    title_changed, version_made, version, base_no, diff = _apply_draft_save(doc, user, data, require_content=True)
    if not title_changed and not version_made:
        db.session.rollback()
        return jsonify({"document": document_detail_json(doc)})
    write_audit("document_version_saved" if version_made else "document_updated", "document", doc.id,
                {"base_version_no": base_no, **({"version_no": version.version_no} if version_made else {"fields": ["title"]})})
    db.session.commit()
    _emit_draft_events(doc, user, version_made, version, title_changed, base_no, diff)
    return jsonify({"document": document_detail_json(doc)})


@documents_bp.post("/documents/<int:doc_id>/copy-to-push")
def copy_news_to_push(doc_id: int):
    user = g.user
    require_roles("director", "editor")
    source = _get_doc(doc_id)
    _ensure_view(user, source)
    if source.doc_type != "NEWS":
        raise ApiError(409, "INVALID_STATE", "只有新闻稿可以复制为推送稿")
    if source.status != "PUBLISHED":
        raise ApiError(409, "INVALID_STATE", "只有已发布的新闻稿可以生成推送稿")
    src_version = _current_version(source)
    if src_version is None:
        raise ApiError(409, "VERSION_MISMATCH", "来源新闻稿没有正文版本")
    data = json_body()
    title = text_field(data, "title", 200) or f"{source.title}（推送稿）"
    content = src_version.content
    doc = Document(
        activity_id=source.activity_id,
        doc_type="PUSH",
        title=title,
        owner_id=user.id,
        status="DRAFT",
        current_version_no=1,
        source_news_id=source.id,
    )
    db.session.add(doc)
    db.session.flush()
    db.session.add(
        DocumentVersion(
            document_id=doc.id,
            version_no=1,
            content=content,
            content_hash=_content_hash(content),
            base_version_no=None,
            author_id=user.id,
            change_summary=f"复制自新闻稿 #{source.id} v{src_version.version_no}",
        )
    )
    write_audit(
        "document_copied_to_push",
        "document",
        doc.id,
        {"source_news_id": source.id, "source_version_no": src_version.version_no},
    )
    db.session.commit()
    publish_event("document.created", doc.id, document_authors(doc), _doc_event_data(doc, source_news_id=source.id))
    return jsonify({"document": document_detail_json(doc)}), 201


# --------------------------------------------------------------------------- workflow
@documents_bp.post("/documents/<int:doc_id>/submit")
def submit_document(doc_id: int):
    user = g.user
    doc = _lock_doc(doc_id)
    if not can_submit_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "只有文档所有者或导演可以提交审核")
    if doc.status != "DRAFT" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "当前状态不能提交审核")
    current = _current_version(doc)
    if current is None or current.content.strip() == "":
        raise ApiError(422, "EMPTY_CONTENT", "正文为空，不能提交审核")
    doc.status = "SUBMITTED"
    doc.submitted_version_id = current.id
    doc.submitted_by_id = user.id
    doc.submitted_at = utcnow()
    write_audit("document.submitted", "document", doc.id, {"version_no": current.version_no})
    db.session.commit()
    publish_event("document.submitted", doc.id, document_subscribers(doc), _doc_event_data(doc, version_no=current.version_no))
    return jsonify({"document": document_detail_json(doc)})


@documents_bp.post("/documents/<int:doc_id>/review")
def review_document(doc_id: int):
    return _review_document_impl(doc_id)


@documents_bp.post("/documents/<int:doc_id>/approve")
def approve_document(doc_id: int):
    return _review_document_impl(doc_id, "APPROVED")


@documents_bp.post("/documents/<int:doc_id>/return")
def return_document(doc_id: int):
    return _review_document_impl(doc_id, "REJECTED")


def _review_document_impl(doc_id: int, forced: str | None = None):
    user = g.user
    require_roles("director")
    doc = _lock_doc(doc_id)
    if doc.status != "SUBMITTED" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "只有待审核的文档可以审核")
    data = json_body()
    if forced:
        decision = forced
    else:
        raw_decision = str(data.get("decision") or "").strip().upper()
        if raw_decision in ("APPROVED", "APPROVE"):
            decision = "APPROVED"
        elif raw_decision in ("REJECTED", "REJECT"):
            decision = "REJECTED"
        else:
            raise ApiError(422, "VALIDATION_ERROR", "decision 必须是 APPROVED 或 REJECTED", {"fields": ["decision"]})
    comment = text_field(data, "comment", 4000) or text_field(data, "reason", 4000)
    if decision == "REJECTED" and not comment:
        raise ApiError(422, "VALIDATION_ERROR", "驳回时必须填写审核意见", {"fields": ["comment"]})
    target = db.session.get(DocumentVersion, doc.submitted_version_id) if doc.submitted_version_id else None
    if target is None:
        if has_fault("illegal_state_transition"):
            target = _current_version(doc)
        if target is None:
            raise ApiError(409, "VERSION_MISMATCH", "提交审核的版本不存在")
    requested = _int_field(data, "version_no")
    if requested is not None and requested != target.version_no:
        if has_fault("version_mismatch"):
            alt = db.session.execute(
                select(DocumentVersion).where(
                    DocumentVersion.document_id == doc.id, DocumentVersion.version_no == requested
                )
            ).scalar_one_or_none()
            if alt is not None:
                target = alt
        else:
            raise ApiError(409, "VERSION_MISMATCH", "审核版本与提交版本不一致，请基于最新提交版本审核")
    existing_review = db.session.execute(
        select(DocumentReview).where(DocumentReview.document_id == doc.id, DocumentReview.version_id == target.id)
    ).scalars().first()
    if existing_review is not None and not has_fault("duplicate_review"):
        raise ApiError(409, "ALREADY_REVIEWED", "该版本已审核，不能重复审核", {"version_no": target.version_no})
    db.session.add(
        DocumentReview(
            document_id=doc.id,
            version_id=target.id,
            reviewer_id=user.id,
            decision=decision,
            comment=comment or None,
        )
    )
    if decision == "APPROVED":
        doc.status = "APPROVED"
        doc.approved_version_id = target.id
        doc.published_version_id = None
        audit_action = "document_approved"
    else:
        doc.status = "DRAFT"
        doc.approved_version_id = None
        doc.published_version_id = None
        doc.last_returned_version_no = target.version_no
        audit_action = "document_returned"
    write_audit(audit_action, "document", doc.id, {"version_no": target.version_no, "comment": comment})
    db.session.commit()
    publish_event(
        "document.approved" if decision == "APPROVED" else "document.returned",
        doc.id,
        document_subscribers(doc),
        _doc_event_data(doc, version_no=target.version_no, decision=decision, comment=comment),
    )
    return jsonify({"document": document_detail_json(doc)})


@documents_bp.get("/documents/<int:doc_id>/versions")
def list_document_versions(doc_id: int):
    doc = _get_doc(doc_id)
    _ensure_view(g.user, doc)
    versions = sorted(doc.versions, key=lambda v: v.version_no)
    return jsonify({"items": [document_version_json(v) for v in versions], "current_version_no": doc.current_version_no})


@documents_bp.get("/documents/<int:doc_id>/diff")
def document_diff(doc_id: int):
    doc = _get_doc(doc_id)
    _ensure_view(g.user, doc)
    args = {"from": request.args.get("from"), "to": request.args.get("to")}
    from_no = _int_field(args, "from", required=True)
    to_no = _int_field(args, "to", required=True)
    by_no = {v.version_no: v for v in doc.versions}
    v1, v2 = by_no.get(from_no), by_no.get(to_no)
    if v1 is None or v2 is None:
        raise ApiError(404, "NOT_FOUND", "指定版本不存在")
    diff = "\n".join(difflib.unified_diff(v1.content.splitlines(), v2.content.splitlines(),
                                          fromfile=f"v{from_no}", tofile=f"v{to_no}", lineterm=""))
    return jsonify({"document_id": doc.id, "from": from_no, "to": to_no,
                    "from_hash": v1.content_hash, "to_hash": v2.content_hash, "diff": diff})


@documents_bp.post("/documents/<int:doc_id>/publish")
def publish_document(doc_id: int):
    user = g.user
    doc = _lock_doc(doc_id)
    if not can_manage_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "只有文档所有者或导演可以发布")
    if doc.status != "APPROVED" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "只有审核通过的文档可以发布")
    target = db.session.get(DocumentVersion, doc.approved_version_id) if doc.approved_version_id else None
    if target is None:
        if has_fault("illegal_state_transition"):
            target = _current_version(doc)
        if target is None:
            raise ApiError(409, "INVALID_STATE", "文档尚未审核通过，不能发布")
        doc.approved_version_id = target.id
    doc.published_version_id = target.id
    doc.status = "PUBLISHED"
    write_audit("document.published", "document", doc.id, {"version_no": target.version_no})
    db.session.commit()
    recipients = users_who_can_view_document(doc)
    publish_event(
        "document.published",
        doc.id,
        recipients,
        _doc_event_data(doc, version_no=target.version_no),
    )
    return jsonify({"document": document_detail_json(doc)})


@documents_bp.post("/documents/<int:doc_id>/unpublish")
def unpublish_document(doc_id: int):
    user = g.user
    doc = _lock_doc(doc_id)
    if not can_manage_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "只有文档所有者或导演可以取消发布")
    if doc.status != "PUBLISHED" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "只有已发布的文档可以取消发布")
    recipients = users_who_can_view_document(doc)
    doc.status = "APPROVED"
    doc.published_version_id = None
    write_audit("document.unpublished", "document", doc.id, {})
    db.session.commit()
    publish_event("document.unpublished", doc.id, recipients, _doc_event_data(doc))
    return jsonify({"document": document_detail_json(doc)})


@documents_bp.post("/documents/<int:doc_id>/archive")
def archive_document(doc_id: int):
    user = g.user
    doc = _lock_doc(doc_id)
    if not can_manage_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "只有文档所有者或导演可以归档")
    if doc.status != "PUBLISHED" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "只有已发布的文档可以归档")
    doc.status = "ARCHIVED"
    write_audit("document_archived", "document", doc.id, {"version_no": doc.current_version_no})
    db.session.commit()
    publish_event("document.archived", doc.id, users_who_can_view_document(doc), _doc_event_data(doc))
    return jsonify({"document": document_detail_json(doc)})


# --------------------------------------------------------------------------- collaborators
@documents_bp.get("/documents/<int:doc_id>/collaborators")
def list_collaborators(doc_id: int):
    doc = _get_doc(doc_id)
    _ensure_view(g.user, doc)
    return jsonify({"items": [collaborator_json(c) for c in doc.collaborators]})


@documents_bp.post("/documents/<int:doc_id>/collaborators")
def add_collaborator(doc_id: int):
    user = g.user
    doc = _lock_doc(doc_id)
    if not can_manage_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "只有文档所有者或导演可以管理协作者")
    data = json_body()
    role = str(data.get("role") or "CONTRIBUTOR").strip().upper()
    if role not in ("EDITOR", "CONTRIBUTOR"):
        raise ApiError(422, "VALIDATION_ERROR", "role 只能是 EDITOR 或 CONTRIBUTOR", {"fields": ["role"]})
    target = None
    if data.get("user_id") not in (None, ""):
        try:
            target = db.session.get(User, int(data["user_id"]))
        except (TypeError, ValueError):
            raise ApiError(422, "VALIDATION_ERROR", "user_id 必须是整数", {"fields": ["user_id"]})  from None
    elif data.get("email"):
        email = str(data["email"]).strip().lower()
        target = db.session.execute(select(User).where(User.email == email)).scalar_one_or_none()
    else:
        raise ApiError(422, "VALIDATION_ERROR", "请提供 user_id 或 email", {"fields": ["user_id"]})
    if target is None or not target.is_active:
        raise ApiError(422, "VALIDATION_ERROR", "协作者不存在或已停用", {"fields": ["user_id"]})
    if target.role not in ("editor", "contributor"):
        raise ApiError(422, "VALIDATION_ERROR", "只有编辑或记者/通讯员账号可以作为协作者")
    if target.id == doc.owner_id:
        raise ApiError(409, "ALREADY_COLLABORATOR", "文档所有者无需添加为协作者")
    existing = db.session.execute(
        select(DocumentCollaborator).where(
            DocumentCollaborator.document_id == doc.id, DocumentCollaborator.user_id == target.id
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ApiError(409, "ALREADY_COLLABORATOR", "该用户已是协作者")
    collab = DocumentCollaborator(
        document_id=doc.id, user_id=target.id, role=role, assigned_by=user.id
    )
    db.session.add(collab)
    write_audit("document.collaborator_added", "document", doc.id, {"user_id": target.id, "role": role})
    db.session.commit()
    publish_event(
        "document.collaborator_added",
        doc.id,
        document_subscribers(doc),
        _doc_event_data(doc, collaborator_user_id=target.id, role=role),
    )
    return jsonify({"collaborator": collaborator_json(collab)}), 201


@documents_bp.delete("/documents/<int:doc_id>/collaborators/<int:user_id>")
def remove_collaborator(doc_id: int, user_id: int):
    user = g.user
    doc = _lock_doc(doc_id)
    if not can_manage_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "只有文档所有者或导演可以管理协作者")
    collab = db.session.execute(
        select(DocumentCollaborator).where(
            DocumentCollaborator.document_id == doc.id, DocumentCollaborator.user_id == user_id
        )
    ).scalar_one_or_none()
    if collab is None:
        raise ApiError(404, "NOT_FOUND", "协作者不存在")
    db.session.delete(collab)
    write_audit("document.collaborator_removed", "document", doc.id, {"user_id": user_id})
    db.session.commit()
    publish_event("document.collaborator_removed", doc.id, document_subscribers(doc), _doc_event_data(doc, collaborator_user_id=user_id))
    return jsonify({"ok": True})


# --------------------------------------------------------------------------- change requests
@documents_bp.get("/documents/<int:doc_id>/change-requests")
def list_change_requests(doc_id: int):
    doc = _get_doc(doc_id)
    _ensure_view(g.user, doc)
    rows = db.session.execute(
        select(ChangeRequest).where(ChangeRequest.document_id == doc.id).order_by(ChangeRequest.id.desc())
    ).scalars().all()
    return jsonify({"items": [change_request_json(cr) for cr in rows]})


@documents_bp.post("/documents/<int:doc_id>/change-requests")
def create_change_request(doc_id: int):
    user = g.user
    doc = _get_doc(doc_id)
    if not can_view_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "无权对该文档提交变更请求")
    if user.role == "viewer" and not has_fault("permission_bypass"):
        raise ApiError(403, "FORBIDDEN", "查看者不能提交变更请求")
    if doc.status not in ("SUBMITTED", "APPROVED", "PUBLISHED") and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "草稿阶段可直接编辑；送审后可提出变更请求")
    data = json_body()
    base_version_id = _int_field(data, "base_version_id", required=True)
    base_version = db.session.get(DocumentVersion, base_version_id)
    if base_version is None or base_version.document_id != doc.id:
        raise ApiError(422, "VALIDATION_ERROR", "base_version_id 不属于该文档", {"fields": ["base_version_id"]})
    proposed = data.get("proposed_content")
    if not isinstance(proposed, str):
        raise ApiError(422, "VALIDATION_ERROR", "proposed_content 必须是字符串", {"fields": ["proposed_content"]})
    if proposed == base_version.content:
        raise ApiError(422, "VALIDATION_ERROR", "变更内容与基准版本完全相同", {"fields": ["proposed_content"]})
    if len(proposed) > _max_chars():
        raise ApiError(422, "VALIDATION_ERROR", f"正文超过最大长度 {_max_chars()} 字符", {"fields": ["proposed_content"]})
    summary = text_field(data, "change_summary", 500, required=True)
    cr = ChangeRequest(
        document_id=doc.id,
        base_version_id=base_version.id,
        proposer_id=user.id,
        proposed_content=proposed,
        change_summary=summary,
        status="OPEN",
    )
    db.session.add(cr)
    db.session.flush()
    write_audit(
        "change_request_created",
        "change_request",
        cr.id,
        {"document_id": doc.id, "base_version_id": base_version.id, "base_version_no": base_version.version_no},
    )
    db.session.commit()
    publish_event(
        "push.change_requested",
        doc.id,
        document_subscribers(doc),
        _doc_event_data(doc, change_request_id=cr.id, base_version_no=base_version.version_no,
                        change_summary=summary, proposed_by=user.id),
    )
    return jsonify({"change_request": change_request_json(cr)}), 201


@documents_bp.patch("/change-requests/<int:cr_id>")
def update_change_request(cr_id: int):
    user = g.user
    cr = db.session.get(ChangeRequest, cr_id)
    if cr is None:
        raise ApiError(404, "NOT_FOUND", "变更请求不存在")
    if cr.proposer_id != user.id and not has_fault("permission_bypass"):
        raise ApiError(403, "FORBIDDEN", "只有变更请求的提出者可以修改")
    if cr.status != "OPEN":
        raise ApiError(409, "INVALID_STATE", "只有待处理的变更请求可以修改")
    data = json_body()
    if "proposed_content" in data:
        proposed = data.get("proposed_content")
        if not isinstance(proposed, str):
            raise ApiError(422, "VALIDATION_ERROR", "proposed_content 必须是字符串", {"fields": ["proposed_content"]})
        if proposed == cr.base_version.content:
            raise ApiError(422, "VALIDATION_ERROR", "变更内容与基准版本完全相同", {"fields": ["proposed_content"]})
        if len(proposed) > _max_chars():
            raise ApiError(422, "VALIDATION_ERROR", f"正文超过最大长度 {_max_chars()} 字符", {"fields": ["proposed_content"]})
        cr.proposed_content = proposed
    if "change_summary" in data:
        cr.change_summary = text_field(data, "change_summary", 500, required=True)
    write_audit("change_request_updated", "change_request", cr.id, {"document_id": cr.document_id})
    db.session.commit()
    return jsonify({"change_request": change_request_json(cr)})


@documents_bp.post("/change-requests/<int:cr_id>/withdraw")
def withdraw_change_request(cr_id: int):
    user = g.user
    cr = db.session.get(ChangeRequest, cr_id)
    if cr is None:
        raise ApiError(404, "NOT_FOUND", "变更请求不存在")
    if cr.proposer_id != user.id and not has_fault("permission_bypass"):
        raise ApiError(403, "FORBIDDEN", "只有变更请求的提出者可以撤回")
    if cr.status != "OPEN":
        raise ApiError(409, "INVALID_STATE", "只有待处理的变更请求可以撤回")
    cr.status = "WITHDRAWN"
    cr.resolved_at = utcnow()
    write_audit("change_request_withdrawn", "change_request", cr.id, {"document_id": cr.document_id})
    db.session.commit()
    doc = db.session.get(Document, cr.document_id)
    if doc is not None:
        publish_event(
            "push.change_request_resolved",
            doc.id,
            document_subscribers(doc),
            _doc_event_data(doc, change_request_id=cr.id, decision="WITHDRAWN"),
        )
    return jsonify({"change_request": change_request_json(cr)})


@documents_bp.post("/change-requests/<int:cr_id>/accept")
def accept_change_request(cr_id: int):
    return _resolve_change_request_impl(cr_id, "ACCEPTED")


@documents_bp.post("/change-requests/<int:cr_id>/reject")
def reject_change_request(cr_id: int):
    return _resolve_change_request_impl(cr_id, "REJECTED")


@documents_bp.post("/change-requests/<int:cr_id>/resolve")
def resolve_change_request(cr_id: int):
    return _resolve_change_request_impl(cr_id)


def _resolve_change_request_impl(cr_id: int, forced: str | None = None):
    user = g.user
    cr = db.session.get(ChangeRequest, cr_id)
    if cr is None:
        raise ApiError(404, "NOT_FOUND", "变更请求不存在")
    doc = _lock_doc(cr.document_id)
    cr = db.session.execute(
        select(ChangeRequest).where(ChangeRequest.id == cr_id).with_for_update()
    ).scalar_one()
    if not can_manage_document(user, doc):
        raise ApiError(403, "FORBIDDEN", "只有文档所有者或导演可以处理变更请求")
    if cr.status != "OPEN":
        raise ApiError(409, "INVALID_STATE", "变更请求已处理")
    data = json_body()
    if forced:
        decision = forced
    else:
        raw = str(data.get("decision") or "").strip().upper()
        if raw in ("ACCEPTED", "ACCEPT", "APPROVED", "APPROVE"):
            decision = "ACCEPTED"
        elif raw in ("REJECTED", "REJECT"):
            decision = "REJECTED"
        else:
            raise ApiError(422, "VALIDATION_ERROR", "decision 必须是 ACCEPTED 或 REJECTED", {"fields": ["decision"]})
    comment = text_field(data, "comment", 4000) or text_field(data, "reason", 4000)
    if decision == "REJECTED" and not comment:
        raise ApiError(422, "VALIDATION_ERROR", "拒绝变更请求时必须填写意见", {"fields": ["comment"]})
    if decision == "ACCEPTED" and doc.status != "DRAFT" and not has_fault("illegal_state_transition"):
        raise ApiError(409, "INVALID_STATE", "稿件必须先回到草稿状态（例如由主任退回）才能接受变更请求")
    new_version = None
    if decision == "ACCEPTED":
        base = cr.base_version
        next_no = doc.current_version_no + 1
        new_version = DocumentVersion(
            document_id=doc.id,
            version_no=next_no,
            content=cr.proposed_content,
            content_hash=_content_hash(cr.proposed_content),
            base_version_no=base.version_no,
            author_id=cr.proposer_id,
            change_summary=cr.change_summary,
            source_change_request_id=cr.id,
        )
        db.session.add(new_version)
        db.session.flush()
        doc.current_version_no = next_no
        doc.status = "DRAFT"
        doc.submitted_version_id = None
        doc.submitted_by_id = None
        doc.submitted_at = None
        doc.approved_version_id = None
        doc.published_version_id = None
        cr.status = "ACCEPTED"
        cr.resolved_version_id = new_version.id
        cr.reviewer_id = user.id
        cr.review_comment = comment or None
        cr.resolved_at = utcnow()
        write_audit(
            "change_request_accepted",
            "change_request",
            cr.id,
            {
                "document_id": doc.id,
                "base_version_no": base.version_no,
                "version_no": new_version.version_no,
            },
        )
    else:
        cr.status = "REJECTED"
        cr.reviewer_id = user.id
        cr.review_comment = comment
        cr.resolved_at = utcnow()
        write_audit("change_request_rejected", "change_request", cr.id, {"document_id": doc.id})
    db.session.commit()
    publish_event(
        "push.change_request_resolved",
        doc.id,
        document_subscribers(doc),
        _doc_event_data(doc, change_request_id=cr.id, decision=decision,
                        resolved_version_no=new_version.version_no if new_version else None),
    )
    if new_version is not None:
        publish_event(
            "document.version_created", doc.id, document_authors(doc),
            _doc_event_data(doc, version_no=new_version.version_no, base_version_no=cr.base_version.version_no,
                            author_id=cr.proposer_id, change_summary=new_version.change_summary,
                            source_change_request_id=cr.id),
        )
    return jsonify(
        {
            "change_request": change_request_json(cr),
            "document": document_detail_json(doc),
        }
    )
