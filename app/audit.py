"""Append-only audit trail writer (called inside the business transaction)."""
import json

from flask import g

from app.faults import has_fault


def write_audit(action: str, entity_type: str, entity_id: int | None = None, detail: dict | None = None):
    """Add an AuditLog row to the current session (the caller commits it with its business write)."""
    from app.extensions import db
    from app.models import AuditLog

    if has_fault("audit_missing"):
        return None
    detail = detail or {}
    # Make sure any exotic value is JSON serialisable before it reaches MySQL.
    json.dumps(detail, ensure_ascii=False, default=str)
    log = AuditLog(
        actor_id=getattr(g, "user_id", None),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        request_id=getattr(g, "request_id", None),
        detail=detail,
    )
    db.session.add(log)
    return log
