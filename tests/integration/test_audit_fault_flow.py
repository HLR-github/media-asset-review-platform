"""Normal and fault-mode coverage for the append-only audit writer."""

from sqlalchemy import func, select

from app.audit import write_audit
from app.extensions import db
from app.models import AuditLog


def test_audit_missing_fault_suppresses_audit(app, monkeypatch):
    with app.app_context():
        write_audit("normal_write", "asset", 1, {"ok": True})
        db.session.commit()
        assert db.session.scalar(select(func.count()).select_from(AuditLog)) == 1

        monkeypatch.setitem(app.config, "FAULT_INJECTION_MODE", "audit_missing")
        write_audit("injected_missing", "asset", 2, {"fault": "audit_missing"})
        db.session.commit()
        assert db.session.scalar(select(func.count()).select_from(AuditLog)) == 1

        monkeypatch.setitem(app.config, "FAULT_INJECTION_MODE", "")
        write_audit("after_recovery", "asset", 3, {})
        db.session.commit()
        assert db.session.scalar(select(func.count()).select_from(AuditLog)) == 2
