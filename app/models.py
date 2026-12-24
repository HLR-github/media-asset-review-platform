"""SQLAlchemy models.  All timestamps are naive UTC; the UI formats Asia/Shanghai."""
from datetime import datetime, timezone

from sqlalchemy import event
from sqlalchemy.dialects.mysql import LONGTEXT

from app.extensions import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat() + "Z" if dt is not None else None


ROLES = ("director", "editor", "photographer", "viewer", "contributor")
ASSET_STATUSES = ("DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "PUBLISHED", "ARCHIVED")
DOC_TYPES = ("NEWS", "PUSH")
DOC_STATUSES = ("DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "RETURNED", "PUBLISHED", "ARCHIVED")
BACKUP_STATUSES = ("PENDING", "RUNNING", "SUCCESS", "FAILED")
TASK_STATUSES = ("TODO", "DOING", "DONE")
ACTIVITY_STATUSES = ("OPEN", "CLOSED")
COLLAB_ROLES = ("OWNER", "EDITOR", "CONTRIBUTOR")
CHANGE_REQUEST_STATUSES = ("OPEN", "ACCEPTED", "REJECTED", "WITHDRAWN")


def _in(column: str, values: tuple[str, ...]) -> str:
    joined = ",".join(f"'{v}'" for v in values)
    return f"{column} IN ({joined})"


class User(db.Model):
    __tablename__ = "users"
    __table_args__ = (db.CheckConstraint(_in("role", ROLES), name="ck_users_role"),)

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), nullable=False, unique=True, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="viewer")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class Activity(db.Model):
    __tablename__ = "activities"
    __table_args__ = (db.CheckConstraint(_in("status", ACTIVITY_STATUSES), name="ck_activities_status"),)

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    term = db.Column(db.String(80), index=True)
    category = db.Column(db.String(80), index=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    deadline_at = db.Column(db.DateTime)
    status = db.Column(db.String(20), nullable=False, default="OPEN")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    owner = db.relationship("User", foreign_keys=[owner_id])
    tasks = db.relationship("Task", back_populates="activity", order_by="Task.id")
    assets = db.relationship("Asset", back_populates="activity")
    documents = db.relationship("Document", back_populates="activity")


class Task(db.Model):
    __tablename__ = "tasks"
    __table_args__ = (db.CheckConstraint(_in("status", TASK_STATUSES), name="ck_tasks_status"),)

    id = db.Column(db.Integer, primary_key=True)
    activity_id = db.Column(
        db.Integer, db.ForeignKey("activities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    assignee_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), index=True)
    due_at = db.Column(db.DateTime)
    status = db.Column(db.String(20), nullable=False, default="TODO")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    activity = db.relationship("Activity", back_populates="tasks")
    assignee = db.relationship("User", foreign_keys=[assignee_id])


class Asset(db.Model):
    __tablename__ = "assets"
    __table_args__ = (
        db.CheckConstraint(_in("status", ASSET_STATUSES), name="ck_assets_status"),
        db.CheckConstraint(_in("backup_status", BACKUP_STATUSES), name="ck_assets_backup_status"),
        db.UniqueConstraint("activity_id", "active_key", name="uq_asset_active_sha_per_activity"),
    )

    id = db.Column(db.Integer, primary_key=True)
    activity_id = db.Column(db.Integer, db.ForeignKey("activities.id"), nullable=False, index=True)
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    uploader_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    tags = db.Column(db.JSON, nullable=False, default=list)
    original_filename = db.Column(db.String(255), nullable=False)
    mime = db.Column(db.String(80), nullable=False)
    size = db.Column(db.BigInteger, nullable=False)
    sha256 = db.Column(db.String(64), nullable=False, index=True)
    current_version = db.Column(db.Integer, nullable=False, default=1)
    status = db.Column(db.String(20), nullable=False, default="DRAFT", index=True)
    submitted_version_no = db.Column(db.Integer)
    backup_status = db.Column(db.String(20), nullable=False, default="PENDING", index=True)
    backup_updated_at = db.Column(db.DateTime)
    active_key = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    activity = db.relationship("Activity", back_populates="assets")
    task = db.relationship("Task", foreign_keys=[task_id])
    uploader = db.relationship("User", foreign_keys=[uploader_id])
    versions = db.relationship(
        "AssetVersion",
        back_populates="asset",
        order_by="AssetVersion.version_no",
        cascade="all, delete-orphan",
    )
    reviews = db.relationship("ReviewRecord", back_populates="asset", order_by="ReviewRecord.id")


class AssetVersion(db.Model):
    __tablename__ = "asset_versions"
    __table_args__ = (db.UniqueConstraint("asset_id", "version_no", name="uq_asset_version_no"),)

    id = db.Column(db.Integer, primary_key=True)
    asset_id = db.Column(
        db.Integer, db.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_no = db.Column(db.Integer, nullable=False)
    storage_key = db.Column(db.String(500), nullable=False, unique=True)
    original_filename = db.Column(db.String(255), nullable=False)
    mime = db.Column(db.String(80), nullable=False)
    size = db.Column(db.BigInteger, nullable=False)
    sha256 = db.Column(db.String(64), nullable=False)
    note = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    asset = db.relationship("Asset", back_populates="versions")
    creator = db.relationship("User", foreign_keys=[created_by])


class ReviewRecord(db.Model):
    __tablename__ = "review_records"
    # Duplicate reviews are prevented in application code (and can be deliberately
    # bypassed only by the duplicate_review fault-injection drill), not by a DB
    # unique constraint: the drill must be able to observe the resulting dirty rows.
    __table_args__ = (
        db.CheckConstraint("decision IN ('APPROVED','REJECTED')", name="ck_review_decision"),
    )

    id = db.Column(db.Integer, primary_key=True)
    asset_id = db.Column(
        db.Integer, db.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_no = db.Column(db.Integer, nullable=False)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    decision = db.Column(db.String(20), nullable=False)
    comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    asset = db.relationship("Asset", back_populates="reviews")
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])


class AuditLog(db.Model):
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), index=True)
    action = db.Column(db.String(100), nullable=False, index=True)
    entity_type = db.Column(db.String(50), nullable=False, index=True)
    entity_id = db.Column(db.Integer, index=True)
    request_id = db.Column(db.String(64))
    detail = db.Column(db.JSON, nullable=False, default=dict)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    actor = db.relationship("User", foreign_keys=[actor_id])


class IdempotencyKey(db.Model):
    __tablename__ = "idempotency_keys"
    __table_args__ = (db.UniqueConstraint("user_id", "key", "endpoint", name="uq_idem_user_key_endpoint"),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    key = db.Column(db.String(200), nullable=False)
    endpoint = db.Column(db.String(255), nullable=False)
    request_hash = db.Column(db.String(64))
    status_code = db.Column(db.Integer)
    response_json = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    completed_at = db.Column(db.DateTime)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)


class Document(db.Model):
    __tablename__ = "documents"
    __table_args__ = (
        db.CheckConstraint(_in("doc_type", DOC_TYPES), name="ck_documents_doc_type"),
        db.CheckConstraint(_in("status", DOC_STATUSES), name="ck_documents_status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    activity_id = db.Column(db.Integer, db.ForeignKey("activities.id"), nullable=False, index=True)
    doc_type = db.Column(db.String(20), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default="DRAFT", index=True)
    current_version_no = db.Column(db.Integer, nullable=False, default=0)
    submitted_version_id = db.Column(db.Integer)
    approved_version_id = db.Column(db.Integer)
    published_version_id = db.Column(db.Integer)
    submitted_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    submitted_at = db.Column(db.DateTime)
    last_returned_version_no = db.Column(db.Integer)
    source_news_id = db.Column(db.Integer, db.ForeignKey("documents.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    activity = db.relationship("Activity", back_populates="documents")
    owner = db.relationship("User", foreign_keys=[owner_id])
    submitted_by = db.relationship("User", foreign_keys=[submitted_by_id])
    versions = db.relationship(
        "DocumentVersion",
        back_populates="document",
        order_by="DocumentVersion.version_no",
        cascade="all, delete-orphan",
    )
    collaborators = db.relationship(
        "DocumentCollaborator",
        back_populates="document",
        order_by="DocumentCollaborator.id",
        cascade="all, delete-orphan",
    )
    reviews = db.relationship(
        "DocumentReview",
        back_populates="document",
        order_by="DocumentReview.id",
        cascade="all, delete-orphan",
    )


class DocumentVersion(db.Model):
    __tablename__ = "document_versions"
    __table_args__ = (db.UniqueConstraint("document_id", "version_no", name="uq_document_version_no"),)

    id = db.Column(db.Integer, primary_key=True)
    document_id = db.Column(
        db.Integer, db.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_no = db.Column(db.Integer, nullable=False)
    content = db.Column(LONGTEXT, nullable=False)
    content_hash = db.Column(db.String(64), nullable=False)
    base_version_no = db.Column(db.Integer)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    change_summary = db.Column(db.String(500))
    source_change_request_id = db.Column(db.Integer, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    document = db.relationship("Document", back_populates="versions")
    author = db.relationship("User", foreign_keys=[author_id])


class DocumentReview(db.Model):
    __tablename__ = "document_reviews"
    __table_args__ = (
        db.CheckConstraint("decision IN ('APPROVED','REJECTED')", name="ck_document_review_decision"),
    )

    id = db.Column(db.Integer, primary_key=True)
    document_id = db.Column(
        db.Integer, db.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_id = db.Column(
        db.Integer, db.ForeignKey("document_versions.id", ondelete="CASCADE"), nullable=False
    )
    reviewer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    decision = db.Column(db.String(20), nullable=False)
    comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    document = db.relationship("Document", back_populates="reviews")
    version = db.relationship("DocumentVersion", foreign_keys=[version_id])
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])


class DocumentCollaborator(db.Model):
    __tablename__ = "document_collaborators"
    __table_args__ = (
        db.UniqueConstraint("document_id", "user_id", name="uq_document_collaborator"),
        db.CheckConstraint(_in("role", COLLAB_ROLES), name="ck_collab_role"),
    )

    id = db.Column(db.Integer, primary_key=True)
    document_id = db.Column(
        db.Integer, db.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False, default="CONTRIBUTOR")
    assigned_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    document = db.relationship("Document", back_populates="collaborators")
    user = db.relationship("User", foreign_keys=[user_id])


class ChangeRequest(db.Model):
    __tablename__ = "change_requests"
    __table_args__ = (
        db.CheckConstraint(_in("status", CHANGE_REQUEST_STATUSES), name="ck_change_request_status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    document_id = db.Column(
        db.Integer, db.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    base_version_id = db.Column(db.Integer, db.ForeignKey("document_versions.id"), nullable=False)
    proposer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    proposed_content = db.Column(LONGTEXT, nullable=False)
    change_summary = db.Column(db.String(500))
    status = db.Column(db.String(20), nullable=False, default="OPEN", index=True)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    review_comment = db.Column(db.Text)
    resolved_at = db.Column(db.DateTime)
    resolved_version_id = db.Column(
        db.Integer, db.ForeignKey("document_versions.id", ondelete="SET NULL")
    )
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    document = db.relationship("Document", foreign_keys=[document_id])
    base_version = db.relationship("DocumentVersion", foreign_keys=[base_version_id])
    proposer = db.relationship("User", foreign_keys=[proposer_id])
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])
    resolved_version = db.relationship("DocumentVersion", foreign_keys=[resolved_version_id])


class BackupJob(db.Model):
    __tablename__ = "backup_jobs"
    __table_args__ = (
        db.CheckConstraint(_in("status", BACKUP_STATUSES), name="ck_backup_jobs_status"),
        db.Index("ix_backup_jobs_status_next", "status", "next_attempt_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    asset_id = db.Column(
        db.Integer, db.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_no = db.Column(db.Integer, nullable=False)
    target = db.Column(db.String(50), nullable=False, default="SECONDARY_MINIO")
    status = db.Column(db.String(20), nullable=False, default="PENDING", index=True)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    max_attempts = db.Column(db.Integer, nullable=False, default=4)
    remote_key = db.Column(db.String(500))
    remote_sha256 = db.Column(db.String(64))
    last_error = db.Column(db.Text)
    next_attempt_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    completed_at = db.Column(db.DateTime)

    asset = db.relationship("Asset", foreign_keys=[asset_id])


# --- Append-only audit guard ------------------------------------------------
@event.listens_for(AuditLog, "before_update")
def _audit_no_update(mapper, connection, target):  # pragma: no cover - guard only
    raise RuntimeError("audit_logs is append-only: updates are not allowed")


@event.listens_for(AuditLog, "before_delete")
def _audit_no_delete(mapper, connection, target):  # pragma: no cover - guard only
    raise RuntimeError("audit_logs is append-only: deletes are not allowed")
