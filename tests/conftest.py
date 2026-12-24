"""Shared fixtures for the integration/unit test suite.

Tests run against real MySQL, Redis (db 15) and the RustFS S3-compatible
service using dedicated ``*-test`` buckets. Every test starts from empty tables
and flushed Redis. No SQLite mocking is used anywhere in this suite.
"""
from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Activity, Task, User  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.storage import ObjectStorage  # noqa: E402

TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "mysql+pymysql://media:media_pass@127.0.0.1:3306/media_review_test?charset=utf8mb4",
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
TEST_PRIMARY_BUCKET = os.environ.get("TEST_PRIMARY_BUCKET", "media-primary-test")
TEST_BACKUP_BUCKET = os.environ.get("TEST_BACKUP_BUCKET", "media-backup-test")
PASSWORD = "Test@12345"

# Minimal valid-enough PNG (signature + IHDR bytes); upload validation sniffs
# the magic header and does not need a decodable image for business tests.
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x00IEND\xaeB`\x82"
)
PNG_BYTES_2 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x02\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\xf3\x86_\x07\x00\x00\x00\x00IEND\xaeB`\x82"
)

_TEST_USERS = [
    ("director", "director@test.local", "测试主任"),
    ("editor", "editor@test.local", "测试编辑"),
    ("photographer", "photographer@test.local", "测试摄影"),
    ("viewer", "viewer@test.local", "测试访客"),
    ("contributor", "contributor@test.local", "测试撰稿"),
]


@pytest.fixture(scope="session")
def app():
    application = create_app(
        {
            "APP_ENV": "testing",
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-not-for-production",
            "DATABASE_URL": TEST_DB_URL,
            "SQLALCHEMY_DATABASE_URI": TEST_DB_URL,
            "REDIS_URL": TEST_REDIS_URL,
            "PRIMARY_BUCKET": TEST_PRIMARY_BUCKET,
            "BACKUP_BUCKET": TEST_BACKUP_BUCKET,
            "MAX_UPLOAD_MB": 5,
            "LOGIN_MAX_ATTEMPTS": 5,
            "LOGIN_WINDOW_SECONDS": 60,
            "CACHE_TTL_SECONDS": 1,
            "EVENTS_HISTORY_SIZE": 50,
            "MAX_DOCUMENT_CHARS": 20000,
            "METRICS_TOKEN": "metrics-test-token",
            # Fault benchmark subprocesses set FAULT_BENCHMARK_MODE to inject one
            # production-disabled fault; normal test runs leave this unset.
            "FAULT_INJECTION_MODE": os.environ.get("FAULT_BENCHMARK_MODE", ""),
            "RATELIMIT_ENABLED": False,
        }
    )
    with application.app_context():
        storage: ObjectStorage = application.extensions["storage"]
        storage.ensure_buckets()
        db.drop_all()
        db.create_all()
    yield application
    with application.app_context():
        storage = application.extensions["storage"]
        for side in ("primary", "backup"):
            for key in storage.list_keys(side):
                storage.remove_object(side, key)
        db.session.remove()
        db.drop_all()


@pytest.fixture(autouse=True)
def clean_state(app):
    """Drop/recreate all business tables and flush the test Redis db."""
    with app.app_context():
        db.session.remove()
        db.drop_all()
        db.create_all()
        app.extensions["redis"].flushdb()
        storage = app.extensions["storage"]
        for side in ("primary", "backup"):
            for key in storage.list_keys(side):
                storage.remove_object(side, key)
        # Reset cached metrics / event counters that live only in process.
        from app.metrics import reset_metrics_for_tests

        reset_metrics_for_tests()
    yield
    with app.app_context():
        db.session.remove()


@pytest.fixture
def seeded(app):
    """Create one active account per role plus one disabled user."""
    out = {}
    with app.app_context():
        pw = hash_password(PASSWORD)
        for role, email, name in _TEST_USERS:
            user = User(name=name, email=email, role=role, password_hash=pw, is_active=True)
            db.session.add(user)
            db.session.flush()
            out[role] = {"id": user.id, "email": email, "name": name}
        disabled = User(
            name="测试停用用户", email="inactive@test.local", role="viewer",
            password_hash=pw, is_active=False,
        )
        db.session.add(disabled)
        db.session.commit()
        out["inactive"] = {"id": disabled.id, "email": disabled.email, "name": disabled.name}
    return out


@pytest.fixture
def login(app, seeded):
    """Return a logged-in test client with the CSRF header pre-set.

    Call as ``client = login("director")``; the client also exposes
    ``user`` (profile JSON), ``user_id``, ``csrf_token`` and ``role``.
    """

    def _login(role: str):
        email = seeded[role]["email"]
        client = app.test_client()
        resp = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
        assert resp.status_code == 200, resp.get_json()
        payload = resp.get_json()
        client.environ_base["HTTP_X_CSRF_TOKEN"] = payload["csrf_token"]
        client.csrf_token = payload["csrf_token"]
        client.user = payload["user"]
        client.user_id = payload["user"]["id"]
        client.role = role
        return client

    return _login


@pytest.fixture
def anon(app):
    return app.test_client()


@pytest.fixture
def activity(app, seeded):
    with app.app_context():
        a = Activity(
            title="测试活动 A", description="用于集成测试的活动", term="2026年12月",
            category="测试栏目", owner_id=seeded["director"]["id"], status="OPEN",
        )
        db.session.add(a)
        db.session.commit()
        return {"id": a.id, "title": a.title}


@pytest.fixture
def activity_factory(app, seeded):
    def _make(title="测试活动", status="OPEN", **kw):
        with app.app_context():
            a = Activity(
                title=title, description=kw.pop("description", "测试活动"),
                term=kw.pop("term", "2026年12月"), category=kw.pop("category", "测试栏目"),
                owner_id=seeded["director"]["id"], status=status, **kw,
            )
            db.session.add(a)
            db.session.commit()
            return {"id": a.id, "title": a.title, "status": a.status}

    return _make


@pytest.fixture
def task_factory(app, seeded):
    def _make(activity_id, assignee=None, status="TODO", title="测试任务"):
        with app.app_context():
            t = Task(
                activity_id=activity_id, title=title,
                assignee_id=seeded[assignee]["id"] if assignee else None,
                status=status, description="任务描述",
            )
            db.session.add(t)
            db.session.commit()
            return {"id": t.id, "title": t.title, "status": t.status}

    return _make


@pytest.fixture
def upload_asset(app):
    """Upload through the real API (multipart) with a logged-in client."""

    def _upload(client, activity_id=None, content=PNG_BYTES, filename="测试素材.png", **extra):
        data = {
            "file": (io.BytesIO(content), filename),
            "activity_id": str(activity_id),
            **{k: str(v) for k, v in extra.items()},
        }
        resp = client.post("/api/assets", data=data, content_type="multipart/form-data")
        assert resp.status_code == 201, resp.get_json()
        return resp.get_json()["asset"]

    return _upload


@pytest.fixture
def expect_error():
    """Assert the unified error envelope and return its JSON body."""

    def _expect(resp, status, code=None):
        assert resp.status_code == status, resp.get_data(as_text=True)
        body = resp.get_json()
        assert body is not None
        assert "error" in body
        assert body["error"]["request_id"]
        if code is not None:
            assert body["error"]["code"] == code, body
        return body

    return _expect


@pytest.fixture
def make_document():
    """Create a document (with v1) directly in the DB; returns ids."""

    def _make(maker_app, seeded, activity_id, doc_type="NEWS", owner="director", title="测试稿件", content="初稿正文", status="DRAFT"):
        import hashlib

        from app.models import Document, DocumentVersion, utcnow

        with maker_app.app_context():
            doc = Document(
                activity_id=activity_id, doc_type=doc_type, title=title,
                owner_id=seeded[owner]["id"], status=status,
            )
            db.session.add(doc)
            db.session.flush()
            v = DocumentVersion(
                document_id=doc.id, version_no=1, content=content,
                content_hash=hashlib.sha256(content.encode()).hexdigest(),
                author_id=seeded[owner]["id"], change_summary="初始版本",
            )
            db.session.add(v)
            db.session.flush()
            doc.current_version_no = 1
            if status == "SUBMITTED":
                doc.submitted_version_id = v.id
                doc.submitted_by_id = seeded[owner]["id"]
                doc.submitted_at = utcnow()
            elif status == "APPROVED":
                doc.submitted_version_id = v.id
                doc.approved_version_id = v.id
                doc.submitted_by_id = seeded[owner]["id"]
            elif status == "PUBLISHED":
                doc.submitted_version_id = v.id
                doc.approved_version_id = v.id
                doc.published_version_id = v.id
                doc.submitted_by_id = seeded[owner]["id"]
            db.session.commit()
            return {"id": doc.id, "version_id": v.id, "title": doc.title, "content": content}

    return _make
