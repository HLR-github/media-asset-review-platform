"""Central permission checks (server side is the single source of truth)."""
from flask import g
from sqlalchemy import select

from app.errors import ApiError
from app.extensions import db
from app.faults import has_fault
from app.models import Document, DocumentCollaborator


def current_user():
    return getattr(g, "user", None)


def ensure_authenticated():
    user = current_user()
    if user is None:
        raise ApiError(401, "UNAUTHENTICATED", "请先登录")
    return user


def require_roles(*roles: str, allow_permission_fault: bool = False):
    user = ensure_authenticated()
    if user.role not in roles and not has_fault("permission_bypass"):
        raise ApiError(403, "FORBIDDEN", "当前账号无权执行该操作", {"required_roles": list(roles)})
    return user


def collab_role(document_id: int, user_id: int) -> str | None:
    row = db.session.execute(
        select(DocumentCollaborator.role).where(
            DocumentCollaborator.document_id == document_id,
            DocumentCollaborator.user_id == user_id,
        )
    ).scalar_one_or_none()
    return row


def contributor_has_document_in_activity(activity_id: int, user_id: int) -> bool:
    stmt = (
        select(DocumentCollaborator.id)
        .join(Document, Document.id == DocumentCollaborator.document_id)
        .where(Document.activity_id == activity_id, DocumentCollaborator.user_id == user_id)
        .limit(1)
    )
    return db.session.execute(stmt).first() is not None


def can_access_activity(user, activity) -> bool:
    if user.role == "contributor":
        return contributor_has_document_in_activity(activity.id, user.id)
    return True


def can_view_asset(user, asset) -> bool:
    if has_fault("permission_bypass"):
        return True
    if user.role == "director":
        return True
    if user.role == "editor":
        return True
    if user.role == "viewer":
        return asset.status in ("PUBLISHED", "ARCHIVED")
    if user.role == "photographer":
        if asset.uploader_id == user.id:
            return True
        return bool(asset.task is not None and asset.task.assignee_id == user.id)
    if user.role == "contributor":
        return contributor_has_document_in_activity(asset.activity_id, user.id)
    return False


def can_edit_asset_metadata(user, asset) -> bool:
    if has_fault("permission_bypass"):
        return True
    if asset.status not in ("DRAFT", "REJECTED"):
        return False
    if user.role in ("director", "editor"):
        return True
    return user.role == "photographer" and asset.uploader_id == user.id


def can_upload_new_version(user, asset) -> bool:
    if has_fault("permission_bypass"):
        return True
    if asset.status not in ("DRAFT", "REJECTED"):
        return False
    if user.role in ("director", "editor"):
        return True
    return user.role == "photographer" and asset.uploader_id == user.id


def can_submit_asset(user, asset) -> bool:
    if has_fault("permission_bypass"):
        return True
    if user.role in ("director", "editor"):
        return True
    return user.role == "photographer" and asset.uploader_id == user.id


def can_upload_asset_to_activity(user, activity, task=None) -> bool:
    if has_fault("permission_bypass"):
        return True
    if activity.status != "OPEN":
        return False
    if user.role in ("director", "editor"):
        return True
    if user.role == "photographer":
        if task is None:
            return True
        return task.assignee_id == user.id
    return False


def can_view_document(user, document) -> bool:
    if has_fault("permission_bypass"):
        return True
    if user.role == "director":
        return True
    if user.role == "viewer":
        return document.status in ("PUBLISHED", "ARCHIVED")
    if user.role == "contributor":
        # Contributors only see specially assigned PUSH drafts; never news.
        return document.doc_type == "PUSH" and collab_role(document.id, user.id) is not None
    if document.owner_id == user.id:
        return True
    return collab_role(document.id, user.id) is not None


def can_edit_document(user, document) -> bool:
    if has_fault("permission_bypass"):
        return True
    if document.status not in ("DRAFT", "RETURNED"):
        return False
    if user.role == "director" or document.owner_id == user.id:
        return True
    if document.doc_type != "PUSH":
        return False
    return collab_role(document.id, user.id) in ("EDITOR", "CONTRIBUTOR")


def can_submit_document(user, document) -> bool:
    if has_fault("permission_bypass"):
        return True
    return user.role == "director" or document.owner_id == user.id


def can_manage_document(user, document) -> bool:
    if has_fault("permission_bypass"):
        return True
    return user.role == "director" or document.owner_id == user.id


def can_review(user) -> bool:
    if has_fault("permission_bypass"):
        return True
    return user.role == "director"


def active_users():
    from app.models import User

    return db.session.execute(select(User).where(User.is_active.is_(True))).scalars().all()


def users_who_can_view_asset(asset) -> list[int]:
    return [u.id for u in active_users() if can_view_asset(u, asset)]


def users_who_can_view_document(document) -> list[int]:
    return [u.id for u in active_users() if can_view_document(u, document)]


def document_subscribers(document) -> list[int]:
    """Owner, collaborators and every active director (not viewers / unrelated users)."""
    ids = {document.owner_id}
    ids.update(c.user_id for c in document.collaborators if c.user and c.user.is_active)
    for user in active_users():
        if user.role == "director":
            ids.add(user.id)
    return sorted(i for i in ids if i)


def document_authors(document) -> list[int]:
    """Owner and collaborators only (new-draft events must not leak to other directors)."""
    ids = {document.owner_id}
    ids.update(c.user_id for c in document.collaborators if c.user and c.user.is_active)
    return sorted(i for i in ids if i)
