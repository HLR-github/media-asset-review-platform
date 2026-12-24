"""Integration tests for misc APIs, server-rendered pages and the Redis event bus.

These tests talk to the real MySQL/Redis/RustFS services configured through the
TEST_* environment variables (see tests/conftest.py); they never touch the
default database.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from sqlalchemy import update

from app.extensions import db
from app.models import (
    ASSET_STATUSES,
    DOC_STATUSES,
    Asset,
    AssetVersion,
    AuditLog,
    BackupJob,
    Document,
    DocumentCollaborator,
    DocumentVersion,
    utcnow,
)

ASSET_SUMMARY_KEYS = {
    "id", "activity_id", "activity_title", "task_id", "task_title", "uploader_id",
    "uploader_name", "title", "description", "tags", "original_filename", "mime",
    "size", "sha256", "current_version", "status", "submitted_version_no",
    "backup_status", "backup_updated_at", "created_at", "updated_at",
}
DOCUMENT_SUMMARY_KEYS = {
    "id", "activity_id", "activity_title", "doc_type", "title", "owner_id",
    "owner_name", "status", "current_version_no", "submitted_version_id",
    "approved_version_id", "published_version_id", "submitted_by_id",
    "submitted_by_name", "submitted_at", "last_returned_version_no",
    "source_news_id", "created_at", "updated_at",
}
ACTIVITY_KEYS = {
    "id", "title", "description", "term", "category", "owner_id", "owner_name",
    "deadline_at", "status", "created_at", "updated_at",
}
TASK_KEYS = {
    "id", "activity_id", "activity_title", "title", "description", "assignee_id",
    "assignee_name", "due_at", "status", "created_at", "updated_at",
}
INBOX_ASSET_KEYS = {
    "kind", "id", "title", "activity_id", "activity_title", "owner_name",
    "status", "version_no", "updated_at", "url",
}
INBOX_DOCUMENT_KEYS = INBOX_ASSET_KEYS | {"doc_type"}
NOTIFICATION_KEYS = {"event_id", "type", "entity_id", "occurred_at", "data", "read"}


@pytest.fixture
def make_asset(app, seeded):
    """Insert an Asset (+ v1 AssetVersion) directly and return a small handle."""
    counter = {"n": 0}

    def _make(
        activity_id,
        *,
        title="测试素材",
        status="DRAFT",
        backup_status="PENDING",
        uploader="director",
        tags=None,
        description=None,
        sha256=None,
        updated_at=None,
        task_id=None,
        submitted_version_no=None,
        with_version=True,
    ):
        counter["n"] += 1
        n = counter["n"]
        with app.app_context():
            asset = Asset(
                activity_id=activity_id,
                task_id=task_id,
                uploader_id=seeded[uploader]["id"],
                title=title,
                description=description,
                tags=tags or [],
                original_filename=f"asset-{n}.png",
                mime="image/png",
                size=1000 + n,
                sha256=sha256 or f"{n:064x}",
                status=status,
                backup_status=backup_status,
                submitted_version_no=submitted_version_no,
            )
            if updated_at is not None:
                asset.created_at = updated_at
                asset.updated_at = updated_at
            db.session.add(asset)
            db.session.flush()
            if with_version:
                db.session.add(
                    AssetVersion(
                        asset_id=asset.id,
                        version_no=1,
                        storage_key=f"tests-misc/{n}-{asset.id}.png",
                        original_filename=asset.original_filename,
                        mime=asset.mime,
                        size=asset.size,
                        sha256=asset.sha256,
                        created_by=seeded["director"]["id"],
                    )
                )
            db.session.commit()
            return {"id": asset.id, "title": asset.title, "sha256": asset.sha256}

    return _make


@pytest.fixture
def make_doc(app, seeded):
    """Insert a Document (+ v1 DocumentVersion) directly."""
    counter = {"n": 0}

    def _make(
        activity_id,
        *,
        title="测试稿件",
        doc_type="NEWS",
        owner="director",
        status="DRAFT",
        content="初稿正文",
        updated_at=None,
        submitted_at=None,
        with_version=True,
    ):
        counter["n"] += 1
        n = counter["n"]
        with app.app_context():
            doc = Document(
                activity_id=activity_id,
                doc_type=doc_type,
                title=title,
                owner_id=seeded[owner]["id"],
                status=status,
            )
            if updated_at is not None:
                doc.created_at = updated_at
                doc.updated_at = updated_at
            if status != "DRAFT":
                doc.submitted_by_id = seeded[owner]["id"]
                doc.submitted_at = submitted_at or updated_at or utcnow()
            db.session.add(doc)
            db.session.flush()
            if with_version:
                version = DocumentVersion(
                    document_id=doc.id,
                    version_no=1,
                    content=content,
                    content_hash=hashlib.sha256(content.encode()).hexdigest(),
                    author_id=seeded[owner]["id"],
                    change_summary="初始版本",
                )
                db.session.add(version)
                db.session.flush()
                doc.current_version_no = 1
                if status != "DRAFT":
                    doc.submitted_version_id = version.id
            db.session.commit()
            if updated_at is not None:
                # the version-pointer UPDATE above triggers the model's
                # onupdate=utcnow, so restore the explicit ordering value with
                # a Core UPDATE that names the column explicitly.
                db.session.execute(
                    update(Document)
                    .where(Document.id == doc.id)
                    .values(updated_at=updated_at)
                )
                db.session.commit()
            return {"id": doc.id, "title": doc.title, "n": n}

    return _make


# ---------------------------------------------------------------------------
# /api/dashboard/summary
# ---------------------------------------------------------------------------
def test_dashboard_summary_counts_ordering_and_role_visibility(
    app, seeded, login, anon, activity, make_asset, make_doc, task_factory
):
    base = datetime(2026, 1, 1, 12, 0, 0)

    photo_task = task_factory(
        activity["id"], assignee="photographer", status="DOING", title="摄影任务"
    )
    director_task_ids = []
    for i, status in enumerate(["TODO", "DOING", "DONE", "TODO", "DOING", "DONE"]):
        task = task_factory(
            activity["id"], assignee="director", status=status, title=f"主任任务{i}"
        )
        director_task_ids.append(task["id"])

    a1 = make_asset(
        activity["id"], title="素材1", status="SUBMITTED", backup_status="FAILED",
        uploader="photographer", updated_at=base + timedelta(days=1),
    )
    a2 = make_asset(
        activity["id"], title="素材2", status="PUBLISHED", backup_status="SUCCESS",
        uploader="editor", updated_at=base + timedelta(days=2),
    )
    a3 = make_asset(
        activity["id"], title="素材3", status="DRAFT", backup_status="PENDING",
        uploader="director", updated_at=base + timedelta(days=3),
    )
    a4 = make_asset(
        activity["id"], title="素材4", status="ARCHIVED", backup_status="SUCCESS",
        uploader="director", updated_at=base + timedelta(days=4),
    )
    a5 = make_asset(
        activity["id"], title="素材5", status="APPROVED", backup_status="SUCCESS",
        uploader="editor", task_id=photo_task["id"],
        updated_at=base + timedelta(days=5),
    )
    a6 = make_asset(
        activity["id"], title="素材6", status="REJECTED", backup_status="FAILED",
        uploader="photographer", updated_at=base + timedelta(days=6),
    )

    doc_statuses = ["DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "PUBLISHED", "ARCHIVED"]
    docs = [
        make_doc(
            activity["id"], title=f"稿件{i}", status=status, owner="editor",
            updated_at=base + timedelta(days=i + 1),
        )
        for i, status in enumerate(doc_statuses)
    ]

    # --- director: every item in the isolated DB is visible -----------------
    director = login("director")
    body = director.get("/api/dashboard/summary").get_json()
    assert body["user"] == {
        "id": seeded["director"]["id"],
        "name": seeded["director"]["name"],
        "role": "director",
    }
    assert body["counts"] == {
        "activities": 1,
        "assets": 6,
        "documents": 6,
        "pending_review": 2,
        "backup_failed": 2,
        "my_tasks": 6,
        "my_tasks_open": 4,
    }
    assert set(body["asset_status"]) == set(ASSET_STATUSES)
    assert set(body["document_status"]) == set(DOC_STATUSES)
    assert body["asset_status"] == {s: 1 for s in ASSET_STATUSES}
    expected_doc_status = {s: 0 for s in DOC_STATUSES}
    for s in doc_statuses:
        expected_doc_status[s] = 1
    assert body["document_status"] == expected_doc_status

    assert [a["id"] for a in body["recent_assets"]] == [
        a6["id"], a5["id"], a4["id"], a3["id"], a2["id"],
    ]
    assert [d["id"] for d in body["recent_documents"]] == [
        docs[5]["id"], docs[4]["id"], docs[3]["id"], docs[2]["id"], docs[1]["id"],
    ]
    assert [a["id"] for a in body["recent_activities"]] == [activity["id"]]
    assert [t["id"] for t in body["my_tasks"]] == sorted(director_task_ids, reverse=True)[:5]
    assert all(t["assignee_id"] == seeded["director"]["id"] for t in body["my_tasks"])
    assert set(body["recent_assets"][0]) == ASSET_SUMMARY_KEYS
    assert set(body["recent_documents"][0]) == DOCUMENT_SUMMARY_KEYS
    assert set(body["recent_activities"][0]) == ACTIVITY_KEYS
    assert set(body["my_tasks"][0]) == TASK_KEYS

    # --- viewer: only PUBLISHED / ARCHIVED assets and documents --------------
    viewer = login("viewer")
    viewer_body = viewer.get("/api/dashboard/summary").get_json()
    assert viewer_body["counts"] == {
        "activities": 1,
        "assets": 2,
        "documents": 2,
        "pending_review": 0,
        "backup_failed": 0,
        "my_tasks": 0,
        "my_tasks_open": 0,
    }
    assert [a["id"] for a in viewer_body["recent_assets"]] == [a4["id"], a2["id"]]
    assert [d["id"] for d in viewer_body["recent_documents"]] == [
        docs[5]["id"], docs[4]["id"],
    ]
    assert viewer_body["asset_status"]["PUBLISHED"] == 1
    assert viewer_body["asset_status"]["ARCHIVED"] == 1
    assert viewer_body["asset_status"]["DRAFT"] == 0
    assert viewer_body["document_status"]["PUBLISHED"] == 1
    assert viewer_body["document_status"]["ARCHIVED"] == 1
    assert viewer_body["document_status"]["DRAFT"] == 0
    assert viewer_body["my_tasks"] == []

    # --- photographer: own uploads + assets of a task assigned to them ------
    photographer = login("photographer")
    photo_body = photographer.get("/api/dashboard/summary").get_json()
    assert photo_body["counts"]["assets"] == 3
    assert photo_body["counts"]["documents"] == 0
    assert photo_body["counts"]["pending_review"] == 1
    assert photo_body["counts"]["backup_failed"] == 2
    assert photo_body["counts"]["my_tasks"] == 1
    assert photo_body["counts"]["my_tasks_open"] == 1
    assert [a["id"] for a in photo_body["recent_assets"]] == [
        a6["id"], a5["id"], a1["id"],
    ]
    assert [t["id"] for t in photo_body["my_tasks"]] == [photo_task["id"]]
    assert photo_body["asset_status"]["SUBMITTED"] == 1
    assert photo_body["asset_status"]["APPROVED"] == 1
    assert photo_body["asset_status"]["REJECTED"] == 1
    assert photo_body["asset_status"]["PUBLISHED"] == 0
    assert all(v == 0 for v in photo_body["document_status"].values())
    assert photo_body["recent_documents"] == []

    # --- contributor with no collaborated document sees nothing -------------
    contributor = login("contributor")
    contrib_body = contributor.get("/api/dashboard/summary").get_json()
    assert contrib_body["counts"] == {
        "activities": 0,
        "assets": 0,
        "documents": 0,
        "pending_review": 0,
        "backup_failed": 0,
        "my_tasks": 0,
        "my_tasks_open": 0,
    }
    assert contrib_body["recent_assets"] == []
    assert contrib_body["recent_documents"] == []
    assert contrib_body["recent_activities"] == []
    assert contrib_body["my_tasks"] == []

    # --- editor sees all content but has no personal tasks -------------------
    editor = login("editor")
    editor_body = editor.get("/api/dashboard/summary").get_json()
    assert editor_body["counts"]["assets"] == 6
    assert editor_body["counts"]["documents"] == 6
    assert editor_body["counts"]["pending_review"] == 2
    assert editor_body["counts"]["my_tasks"] == 0
    assert editor_body["my_tasks"] == []

    assert anon.get("/api/dashboard/summary").status_code == 401
    assert anon.get("/api/dashboard/summary").get_json()["error"]["code"] == "UNAUTHENTICATED"


# ---------------------------------------------------------------------------
# /api/search
# ---------------------------------------------------------------------------
def test_search_result_types_visibility_and_limit(
    app, seeded, login, anon, activity, activity_factory, make_asset, make_doc,
    task_factory, expect_error,
):
    needle_activity = activity_factory(title="NEEDLE 标题活动")
    desc_activity = activity_factory(title="普通活动甲", description="这里 NEEDLE 描述")
    term_activity = activity_factory(title="普通活动乙", term="Needle 期")
    cat_activity = activity_factory(title="普通活动丙", category="needle 栏目")
    other_activity = activity_factory(title="无关活动", description="nothing")
    assert other_activity["id"]

    photo_task = task_factory(
        activity["id"], assignee="photographer", status="TODO", title="拍摄任务"
    )
    a_title = make_asset(activity["id"], title="NEEDLE 素材标题", uploader="photographer")
    a_desc = make_asset(activity["id"], title="普通素材", description="contains needle text")
    a_tag = make_asset(
        activity["id"], title="标签素材", tags=["x", "NEEDLE-tag"],
        uploader="editor", task_id=photo_task["id"],
    )
    a_draft = make_asset(activity["id"], title="needle 草稿素材", status="DRAFT")
    a_pub = make_asset(
        activity["id"], title="needle 已发布素材", status="PUBLISHED",
        uploader="photographer",
    )

    d_title = make_doc(activity["id"], title="NEEDLE 稿件", doc_type="NEWS", owner="director")
    d_content = make_doc(
        activity["id"], title="内容稿件", content="只在正文 needle", owner="director"
    )
    d_pub = make_doc(
        activity["id"], title="needle 已发布稿件", doc_type="NEWS", owner="editor",
        status="PUBLISHED",
    )
    d_draft = make_doc(
        activity["id"], title="needle 草稿稿件", doc_type="NEWS", owner="editor"
    )
    d_collab = make_doc(
        activity["id"], title="needle 协作推送稿", doc_type="PUSH", owner="director",
        content="推送正文",
    )
    with app.app_context():
        db.session.add(
            DocumentCollaborator(
                document_id=d_collab["id"],
                user_id=seeded["contributor"]["id"],
                role="CONTRIBUTOR",
            )
        )
        db.session.commit()

    # --- auth + empty query --------------------------------------------------
    unauth = anon.get("/api/search?q=needle")
    expect_error(unauth, 401, "UNAUTHENTICATED")
    for client in (login("director"), login("viewer")):
        assert client.get("/api/search").get_json() == {
            "assets": [], "documents": [], "activities": [], "q": "",
        }
        assert client.get("/api/search?q=%20%20").get_json()["q"] == ""
        assert client.get("/api/search?q=").get_json()["assets"] == []

    # --- director: all three result types, normalized q ---------------------
    director = login("director")
    body = director.get("/api/search?q=%20NEEDLE%20").get_json()
    assert body["q"] == "needle"
    assert {a["id"] for a in body["assets"]} == {
        a_title["id"], a_desc["id"], a_tag["id"], a_draft["id"], a_pub["id"],
    }
    assert {d["id"] for d in body["documents"]} == {
        d_title["id"], d_pub["id"], d_draft["id"], d_collab["id"],
    }
    assert {a["id"] for a in body["activities"]} == {
        needle_activity["id"], desc_activity["id"], term_activity["id"],
        cat_activity["id"],
    }
    assert all(set(a) == ASSET_SUMMARY_KEYS for a in body["assets"])
    assert all(set(d) == DOCUMENT_SUMMARY_KEYS for d in body["documents"])
    assert all(set(a) == ACTIVITY_KEYS for a in body["activities"])
    assert all("content" not in d for d in body["documents"])
    assert all(isinstance(a["tags"], list) for a in body["assets"])

    # document body is not part of the search index ---------------------------
    content_body = director.get("/api/search?q=只在正文").get_json()
    assert content_body["documents"] == []

    # --- viewer: only PUBLISHED / ARCHIVED records ---------------------------
    viewer = login("viewer")
    viewer_body = viewer.get("/api/search?q=needle").get_json()
    assert [a["id"] for a in viewer_body["assets"]] == [a_pub["id"]]
    assert [d["id"] for d in viewer_body["documents"]] == [d_pub["id"]]
    assert {a["id"] for a in viewer_body["activities"]} == {
        needle_activity["id"], desc_activity["id"], term_activity["id"],
        cat_activity["id"],
    }

    # --- contributor: only the collaborated document and assets of its activity
    contributor = login("contributor")
    contrib_body = contributor.get("/api/search?q=needle").get_json()
    assert {a["id"] for a in contrib_body["assets"]} == {
        a_title["id"], a_desc["id"], a_tag["id"], a_draft["id"], a_pub["id"],
    }
    assert {d["id"] for d in contrib_body["documents"]} == {d_collab["id"]}
    assert contrib_body["activities"] == []
    assert d_content["id"] not in {d["id"] for d in contrib_body["documents"]}
    contrib_activities = contributor.get("/api/search?q=活动").get_json()
    assert {a["id"] for a in contrib_activities["activities"]} == {activity["id"]}

    # --- photographer: own uploads plus the task-assigned asset --------------
    photographer = login("photographer")
    photo_body = photographer.get("/api/search?q=needle").get_json()
    assert {a["id"] for a in photo_body["assets"]} == {
        a_title["id"], a_tag["id"], a_pub["id"],
    }
    assert photo_body["documents"] == []

    # --- editor: sees only documents it owns ---------------------------------
    editor_body = login("editor").get("/api/search?q=needle").get_json()
    assert {d["id"] for d in editor_body["documents"]} == {d_pub["id"], d_draft["id"]}

    # --- result cap is 10 per type -------------------------------------------
    filler_activity = activity_factory(title="容量活动")
    for i in range(12):
        make_asset(
            filler_activity["id"], title=f"needle 批量素材 {i}", status="DRAFT"
        )
        make_doc(
            filler_activity["id"], title=f"needle 批量文档 {i}", status="DRAFT"
        )
        activity_factory(title=f"needle 批量活动 {i}")
    limit_body = director.get("/api/search?q=needle").get_json()
    assert len(limit_body["assets"]) == 10
    assert len(limit_body["documents"]) == 10
    assert len(limit_body["activities"]) == 10


# ---------------------------------------------------------------------------
# /api/review-inbox
# ---------------------------------------------------------------------------
def test_review_inbox_roles_kinds_and_sorting(
    app, seeded, login, anon, activity, make_asset, make_doc, expect_error
):
    base = datetime(2026, 2, 1, 0, 0, 0)
    asset_old = make_asset(
        activity["id"], title="待审素材-旧", status="SUBMITTED",
        uploader="photographer", submitted_version_no=1,
        updated_at=base + timedelta(hours=2),
    )
    asset_new = make_asset(
        activity["id"], title="待审素材-新", status="SUBMITTED",
        uploader="editor", updated_at=base + timedelta(hours=4),
    )
    make_asset(
        activity["id"], title="已通过素材", status="APPROVED",
        updated_at=base + timedelta(hours=9),
    )
    doc_old = make_doc(
        activity["id"], title="待审稿件-旧", doc_type="PUSH", owner="editor",
        status="SUBMITTED", updated_at=base + timedelta(hours=3),
    )
    doc_new = make_doc(
        activity["id"], title="待审稿件-新", doc_type="NEWS", owner="director",
        status="SUBMITTED", updated_at=base + timedelta(hours=5),
    )
    make_doc(
        activity["id"], title="草稿稿件", status="DRAFT",
        updated_at=base + timedelta(hours=8),
    )

    director = login("director")
    body = director.get("/api/review-inbox").get_json()
    assert body["can_review"] is True
    assert body["total"] == 4
    assert [(i["kind"], i["id"]) for i in body["items"]] == [
        ("document", doc_new["id"]),
        ("asset", asset_new["id"]),
        ("document", doc_old["id"]),
        ("asset", asset_old["id"]),
    ]
    assert [i["updated_at"] for i in body["items"]] == sorted(
        [i["updated_at"] for i in body["items"]], reverse=True
    )

    newest_doc = body["items"][0]
    assert set(newest_doc) == INBOX_DOCUMENT_KEYS
    assert newest_doc["title"] == "待审稿件-新"
    assert newest_doc["doc_type"] == "NEWS"
    assert newest_doc["version_no"] == 1
    assert newest_doc["activity_id"] == activity["id"]
    assert newest_doc["activity_title"] == activity["title"]
    assert newest_doc["owner_name"] == seeded["director"]["name"]
    assert newest_doc["status"] == "SUBMITTED"
    assert newest_doc["url"] == f"/documents/{doc_new['id']}"
    assert newest_doc["updated_at"] == "2026-02-01T05:00:00Z"

    newest_asset = body["items"][1]
    assert set(newest_asset) == INBOX_ASSET_KEYS
    assert newest_asset["title"] == "待审素材-新"
    assert newest_asset["owner_name"] == seeded["editor"]["name"]
    assert newest_asset["version_no"] == 1
    assert newest_asset["url"] == f"/assets/{asset_new['id']}"
    assert newest_asset["updated_at"] == "2026-02-01T04:00:00Z"

    oldest_doc = body["items"][2]
    assert oldest_doc["doc_type"] == "PUSH"
    assert oldest_doc["owner_name"] == seeded["editor"]["name"]
    assert oldest_doc["updated_at"] == "2026-02-01T03:00:00Z"
    oldest_asset = body["items"][3]
    assert oldest_asset["owner_name"] == seeded["photographer"]["name"]
    assert oldest_asset["version_no"] == 1
    assert oldest_asset["updated_at"] == "2026-02-01T02:00:00Z"

    # kind filters ------------------------------------------------------------
    assets_only = director.get("/api/review-inbox?kind=asset").get_json()
    assert [i["id"] for i in assets_only["items"]] == [asset_new["id"], asset_old["id"]]
    assert all(i["kind"] == "asset" for i in assets_only["items"])
    docs_only = director.get("/api/review-inbox?kind=document").get_json()
    assert [i["id"] for i in docs_only["items"]] == [doc_new["id"], doc_old["id"]]
    assert all(i["kind"] == "document" for i in docs_only["items"])
    assert director.get("/api/review-inbox?kind=unknown").get_json() == {
        "items": [], "total": 0, "can_review": True,
    }
    assert director.get("/api/review-inbox?kind=%20").get_json()["total"] == 4

    # editor may review, but the payload tells the UI whether the user is a director
    editor_body = login("editor").get("/api/review-inbox").get_json()
    assert editor_body["can_review"] is False
    assert editor_body["total"] == 4

    # RBAC --------------------------------------------------------------------
    for role in ("viewer", "contributor", "photographer"):
        error = expect_error(login(role).get("/api/review-inbox"), 403, "FORBIDDEN")
        assert error["error"]["details"]["required_roles"] == ["director", "editor"]
    expect_error(anon.get("/api/review-inbox"), 401, "UNAUTHENTICATED")


# ---------------------------------------------------------------------------
# /api/notifications + /api/notifications/read
# ---------------------------------------------------------------------------
def test_notifications_from_actions_mark_read_and_validation(
    app, seeded, login, activity, upload_asset, expect_error
):
    director = login("director")
    editor = login("editor")
    photographer = login("photographer")

    created = director.post(
        "/api/documents",
        json={
            "activity_id": activity["id"],
            "doc_type": "NEWS",
            "title": "通知测试稿件",
            "content": "正文内容",
        },
    )
    assert created.status_code == 201
    doc = created.get_json()["document"]

    asset = upload_asset(photographer, activity_id=activity["id"])
    submit = photographer.post(f"/api/assets/{asset['id']}/submit")
    assert submit.status_code == 200

    # action events land in the recipient inbox: 4 for director, 1 for the others
    body = director.get("/api/notifications").get_json()
    assert set(body) == {"items", "unread", "last_read_event_id"}
    assert body["unread"] == 4
    assert body["last_read_event_id"] is None
    assert [i["event_id"] for i in body["items"]] == ["4", "3", "2", "1"]
    assert [i["type"] for i in body["items"]] == [
        "asset.submitted", "asset.uploaded", "document.version_created", "document.created",
    ]
    assert all(set(i) == NOTIFICATION_KEYS for i in body["items"])
    assert all(i["read"] is False for i in body["items"])
    assert all(isinstance(i["data"], dict) and i["occurred_at"] for i in body["items"])
    assert body["items"][0]["entity_id"] == asset["id"]
    assert body["items"][0]["data"]["asset_id"] == asset["id"]
    assert body["items"][0]["data"]["status"] == "SUBMITTED"
    assert body["items"][3]["entity_id"] == doc["id"]

    editor_body = editor.get("/api/notifications").get_json()
    assert [i["event_id"] for i in editor_body["items"]] == ["3"]
    assert editor_body["items"][0]["type"] == "asset.uploaded"
    assert editor_body["unread"] == 1

    photo_body = photographer.get("/api/notifications").get_json()
    assert [i["event_id"] for i in photo_body["items"]] == ["3"]
    assert photo_body["unread"] == 1

    viewer_body = login("viewer").get("/api/notifications").get_json()
    assert viewer_body == {"items": [], "unread": 0, "last_read_event_id": None}

    # limit is clamped to 1..200 and validated --------------------------------
    limited = director.get("/api/notifications?limit=2").get_json()
    assert [i["event_id"] for i in limited["items"]] == ["4", "3"]
    assert len(director.get("/api/notifications?limit=0").get_json()["items"]) == 1
    assert len(director.get("/api/notifications?limit=-5").get_json()["items"]) == 1
    assert len(director.get("/api/notifications?limit=999").get_json()["items"]) == 4
    expect_error(director.get("/api/notifications?limit=abc"), 422, "VALIDATION_ERROR")
    expect_error(director.get("/api/notifications?limit="), 422, "VALIDATION_ERROR")

    # mark read: monotonic, accepts numeric strings, checks the last-read flag -
    resp = director.post("/api/notifications/read", json={"last_event_id": 3})
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "last_read_event_id": 3}
    body = director.get("/api/notifications").get_json()
    assert body["last_read_event_id"] == 3
    assert body["unread"] == 1
    assert [i["read"] for i in body["items"]] == [False, True, True, True]

    # older marker never moves the pointer backwards
    resp = director.post("/api/notifications/read", json={"last_event_id": 1})
    assert resp.get_json()["last_read_event_id"] == 3
    assert director.get("/api/notifications").get_json()["last_read_event_id"] == 3

    resp = director.post("/api/notifications/read", json={"last_event_id": "4"})
    assert resp.get_json()["last_read_event_id"] == 4
    body = director.get("/api/notifications").get_json()
    assert body["unread"] == 0 and all(i["read"] for i in body["items"])

    # invalid values and malformed bodies -------------------------------------
    expect_error(
        director.post("/api/notifications/read", json={"last_event_id": "abc"}),
        422, "VALIDATION_ERROR",
    )
    expect_error(
        director.post(
            "/api/notifications/read", data="{not json", content_type="application/json"
        ),
        400, "INVALID_JSON",
    )
    expect_error(
        director.post("/api/notifications/read", json=["not", "an", "object"]),
        400, "INVALID_JSON",
    )

    # missing / empty last_event_id defaults to the global latest event seq ---
    from app.events_bus import publish_event

    with app.app_context():
        payload = publish_event("test.manual", 99, [director.user_id], {"n": 5})
        assert payload["event_id"] == "5"
    resp = director.post("/api/notifications/read", json={})
    assert resp.get_json()["last_read_event_id"] == 5
    director.post("/api/notifications/read", json={"last_event_id": 4})
    assert director.get("/api/notifications").get_json()["last_read_event_id"] == 5
    director.post("/api/notifications/read", json={"last_event_id": 0})
    assert director.get("/api/notifications").get_json()["last_read_event_id"] == 5

    # no new event id: empty body falls back to the current seq
    with app.app_context():
        publish_event("test.manual", 99, [director.user_id])
    resp = director.post("/api/notifications/read")
    assert resp.status_code == 200
    assert resp.get_json()["last_read_event_id"] == 6

    # any role can persist its own marker
    viewer = login("viewer")
    assert viewer.post("/api/notifications/read", json={"last_event_id": 6}).get_json() == {
        "ok": True, "last_read_event_id": 6,
    }
    assert viewer.get("/api/notifications").get_json()["last_read_event_id"] == 6
    assert viewer.get("/api/notifications").get_json()["items"] == []

    # malformed entries in the Redis list are skipped, partial payloads degrade
    redis = app.extensions["redis"]
    key = f"sse:recent:{director.user_id}"
    redis.lpush(key, "not-json")
    redis.lpush(key, json.dumps({"type": "custom.partial"}))
    redis.lpush(key, json.dumps({"event_id": "definitely-not-int", "type": "weird"}))
    degraded = director.get("/api/notifications").get_json()
    assert [i["type"] for i in degraded["items"][:2]] == ["weird", "custom.partial"]
    assert degraded["items"][0]["event_id"] == "definitely-not-int"
    assert degraded["items"][1]["event_id"] == ""
    assert degraded["items"][1]["entity_id"] is None
    assert degraded["items"][1]["occurred_at"] is None
    assert degraded["items"][1]["data"] == {}
    assert all(i["read"] for i in degraded["items"])
    assert degraded["unread"] == 0
    assert len(degraded["items"]) == 8


def test_notifications_and_publish_degrade_when_redis_is_down(app, seeded, login):
    director = login("director")

    class BrokenRedis:
        def lrange(self, *args, **kwargs):
            raise RuntimeError("redis down")

        def get(self, *args, **kwargs):
            raise RuntimeError("redis down")

        def set(self, *args, **kwargs):
            raise RuntimeError("redis down")

        def incr(self, *args, **kwargs):
            raise RuntimeError("redis down")

    original = app.extensions["redis"]
    app.extensions["redis"] = BrokenRedis()
    try:
        body = director.get("/api/notifications").get_json()
        assert body == {"items": [], "unread": 0, "last_read_event_id": None}

        resp = director.post("/api/notifications/read", json={"last_event_id": 3})
        assert resp.status_code == 200
        assert resp.get_json() == {"ok": True, "last_read_event_id": 3}

        # without a last_event_id the degraded read of events:seq falls back to 0
        resp = director.post("/api/notifications/read")
        assert resp.status_code == 200
        assert resp.get_json()["last_read_event_id"] == 0

        from app.events_bus import publish_event
        from app.metrics import EVENT_PUBLISH_FAILURES

        before = EVENT_PUBLISH_FAILURES._value.get()
        with app.app_context():
            assert publish_event("test.fail", 1, [director.user_id]) is None
        assert EVENT_PUBLISH_FAILURES._value.get() == before + 1
    finally:
        app.extensions["redis"] = original

    # after restoring the real client the endpoints work again
    assert director.get("/api/notifications").status_code == 200


# ---------------------------------------------------------------------------
# events_bus.publish_event
# ---------------------------------------------------------------------------
def test_publish_event_dedupes_recipients_trims_history_and_isolates_users(
    app, seeded, monkeypatch
):
    from app.events_bus import publish_event

    redis = app.extensions["redis"]
    director_id = seeded["director"]["id"]
    editor_id = seeded["editor"]["id"]
    viewer_id = seeded["viewer"]["id"]

    with app.app_context():
        payload = publish_event(
            "asset.uploaded", 42,
            [director_id, director_id, editor_id, 0, None, str(editor_id)],
            {"title": "x", "when": datetime(2026, 1, 1, 12, 0)},
        )

    assert payload is not None
    assert payload["event_id"] == "1"
    assert payload["type"] == "asset.uploaded"
    assert payload["entity_id"] == 42
    assert payload["occurred_at"].endswith("Z")
    assert payload["data"]["title"] == "x"
    assert isinstance(payload["data"]["when"], datetime)
    assert set(payload) == {"event_id", "type", "entity_id", "occurred_at", "data"}
    assert redis.get("events:seq") == "1"

    director_key = f"sse:recent:{director_id}"
    editor_key = f"sse:recent:{editor_id}"
    assert redis.llen(director_key) == 1
    assert redis.llen(editor_key) == 1
    assert redis.llen(f"sse:recent:{viewer_id}") == 0
    stored = json.loads(redis.lindex(director_key, 0))
    assert stored["event_id"] == "1"
    # json.dumps(default=str) turns non-JSON values into their string form
    assert stored["data"]["when"] == "2026-01-01 12:00:00"
    ttl = redis.ttl(director_key)
    assert 0 < ttl <= 7 * 24 * 3600

    # recipients that are falsy or empty do not produce events
    with app.app_context():
        assert publish_event("noop", 1, []) is None
        assert publish_event("noop", 1, [0, None, ""]) is None
    assert redis.get("events:seq") == "1"

    # per-user inboxes are independent
    with app.app_context():
        second = publish_event("asset.approved", 43, [editor_id], {"status": "APPROVED"})
    assert second["event_id"] == "2"
    assert redis.llen(director_key) == 1
    assert redis.llen(editor_key) == 2
    assert json.loads(redis.lindex(editor_key, 0))["event_id"] == "2"
    assert redis.llen(f"sse:recent:{viewer_id}") == 0

    # history trimming keeps only the newest EVENTS_HISTORY_SIZE entries
    monkeypatch.setitem(app.config, "EVENTS_HISTORY_SIZE", 3)
    with app.app_context():
        for i in range(5):
            assert publish_event("test.trim", i, [director_id]) is not None
    assert redis.llen(director_key) == 3
    ids = [json.loads(raw)["event_id"] for raw in redis.lrange(director_key, 0, -1)]
    assert ids == ["7", "6", "5"]


# ---------------------------------------------------------------------------
# /api/events/stream (SSE)
# ---------------------------------------------------------------------------
def _chunk_text(chunk):
    return chunk.decode() if isinstance(chunk, (bytes, bytearray)) else chunk


def _read_chunk(response):
    return _chunk_text(next(response.response))


def _parse_sse(chunk):
    event_id = None
    data = None
    for line in chunk.splitlines():
        if line.startswith("id:"):
            event_id = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data = json.loads(line.split(":", 1)[1].strip())
    return event_id, data


def test_sse_replay_headers_last_event_id_and_malformed_history(
    app, seeded, login, anon, expect_error
):
    from app.events_bus import publish_event
    from app.metrics import SSE_CONNECTIONS

    director = login("director")
    for n in (1, 2, 3):
        with app.app_context():
            publish_event("test.event", 100 + n, [director.user_id], {"n": n})
    with app.app_context():
        app.extensions["redis"].lpush(
            f"sse:recent:{director.user_id}", "not-json"
        )

    # anonymous gets the JSON 401 envelope, not an HTML redirect
    expect_error(anon.get("/api/events/stream"), 401, "UNAUTHENTICATED")

    # Last-Event-ID header replays only newer events ---------------------------
    response = director.get("/api/events/stream", headers={"Last-Event-ID": "1"})
    try:
        assert response.status_code == 200
        assert response.headers["Content-Type"].startswith("text/event-stream")
        assert response.headers["Cache-Control"] == "no-cache, no-transform"
        assert response.headers["X-Accel-Buffering"] == "no"
        assert response.headers["Connection"] == "keep-alive"
        assert _read_chunk(response) == "retry: 2000\n: connected\n\n"
        assert SSE_CONNECTIONS._value.get() == 1
        first = _read_chunk(response)
        second = _read_chunk(response)
        assert _parse_sse(first)[0] == "2"
        assert _parse_sse(first)[1]["event_id"] == "2"
        assert _parse_sse(first)[1]["type"] == "test.event"
        assert _parse_sse(first)[1]["entity_id"] == 102
        assert _parse_sse(first)[1]["data"] == {"n": 2}
        assert _parse_sse(second)[0] == "3"
        assert _parse_sse(second)[1]["data"] == {"n": 3}
    finally:
        response.close()
    assert SSE_CONNECTIONS._value.get() == 0

    # query parameter works with the same semantics ----------------------------
    response = director.get("/api/events/stream?last_event_id=2")
    try:
        assert _read_chunk(response) == "retry: 2000\n: connected\n\n"
        chunk = _read_chunk(response)
        assert _parse_sse(chunk)[0] == "3"
    finally:
        response.close()

    # invalid header value -> no skip, replay everything in ascending order ----
    response = director.get("/api/events/stream", headers={"Last-Event-ID": "abc"})
    try:
        assert _read_chunk(response) == "retry: 2000\n: connected\n\n"
        ids = [_parse_sse(_read_chunk(response))[0] for _ in range(3)]
        assert ids == ["1", "2", "3"]
    finally:
        response.close()

    # no Last-Event-ID at all -> full replay -----------------------------------
    response = director.get("/api/events/stream")
    try:
        assert _read_chunk(response) == "retry: 2000\n: connected\n\n"
        ids = [_parse_sse(_read_chunk(response))[0] for _ in range(3)]
        assert ids == ["1", "2", "3"]
    finally:
        response.close()

    # header takes precedence over the query string -----------------------------
    response = director.get(
        "/api/events/stream?last_event_id=0", headers={"Last-Event-ID": "2"}
    )
    try:
        assert _read_chunk(response) == "retry: 2000\n: connected\n\n"
        assert _parse_sse(_read_chunk(response))[0] == "3"
    finally:
        response.close()
    assert SSE_CONNECTIONS._value.get() == 0


def test_sse_live_message_and_heartbeat(app, seeded, login):
    from app.events_bus import publish_event
    from app.metrics import SSE_CONNECTIONS

    director = login("director")
    original_heartbeat = app.config["SSE_HEARTBEAT_SECONDS"]
    original_poll = app.config.get("SSE_POLL_TIMEOUT")
    app.config["SSE_HEARTBEAT_SECONDS"] = 0.05
    app.config["SSE_POLL_TIMEOUT"] = 0.05
    response = director.get("/api/events/stream")
    try:
        assert _read_chunk(response) == "retry: 2000\n: connected\n\n"
        assert SSE_CONNECTIONS._value.get() == 1
        # Advance past the replay phase with one keepalive before publishing:
        # otherwise the event is already in the history list when replay runs
        # and is (correctly by design) replayed plus delivered live.
        assert _read_chunk(response) == ": heartbeat\n\n"
        with app.app_context():
            payload = publish_event(
                "live.event", 77, [director.user_id], {"live": True}
            )
        assert payload["event_id"] == "1"
        chunk = _read_chunk(response)
        event_id, data = _parse_sse(chunk)
        assert event_id == "1"
        assert data["type"] == "live.event"
        assert data["entity_id"] == 77
        assert data["data"] == {"live": True}
        # idle stream emits keepalive comments until the client disconnects
        assert _read_chunk(response) == ": heartbeat\n\n"
    finally:
        response.close()
        app.config["SSE_HEARTBEAT_SECONDS"] = original_heartbeat
        if original_poll is None:
            app.config.pop("SSE_POLL_TIMEOUT", None)
        else:
            app.config["SSE_POLL_TIMEOUT"] = original_poll
    assert SSE_CONNECTIONS._value.get() == 0


# ---------------------------------------------------------------------------
# Server-rendered pages
# ---------------------------------------------------------------------------
def test_anonymous_pages_redirect_to_login_with_next(anon):
    paths = [
        "/", "/activities", "/activities/1", "/tasks", "/assets", "/assets/1",
        "/documents", "/documents/1", "/review-inbox", "/backup", "/quality",
        "/audit", "/users", "/api-docs",
    ]
    for path in paths:
        response = anon.get(path)
        assert response.status_code == 302, path
        location = urlsplit(response.headers["Location"])
        assert location.path == "/login", path
        assert parse_qs(location.query)["next"] == [path], path

    # the full path including the query string is preserved
    response = anon.get("/activities?status=OPEN&page=2")
    assert response.status_code == 302
    assert parse_qs(urlsplit(response.headers["Location"]).query)["next"] == [
        "/activities?status=OPEN&page=2"
    ]

    login_page = anon.get("/login")
    assert login_page.status_code == 200
    html = login_page.get_data(as_text=True)
    assert 'data-page="login"' in html
    assert 'id="login-form"' in html

    next_page = anon.get("/login?next=/activities")
    assert next_page.status_code == 200
    assert 'data-next="/activities"' in next_page.get_data(as_text=True)


def test_login_page_redirects_authenticated_users_safely(login):
    director = login("director")

    for target in ("/activities", "/assets?activity_id=1&upload=1"):
        response = director.get("/login?next=" + quote(target, safe=""))
        assert response.status_code == 302
        assert response.headers["Location"] == target

    assert director.get("/login").headers["Location"] == "/"
    for evil in (
        "https://evil.example/x",
        "//evil.example/x",
        "relative/path",
        "javascript:alert(1)",
    ):
        response = director.get("/login?next=" + quote(evil, safe=""))
        assert response.status_code == 302, evil
        assert response.headers["Location"] == "/", evil


def test_authenticated_pages_role_matrix_and_section_visibility(
    app, seeded, login, activity, make_asset, make_doc, task_factory
):
    make_asset(activity["id"], title="页面素材")
    make_doc(activity["id"], title="页面稿件")
    task_factory(activity["id"], assignee="director", title="页面任务")

    section_pages = {
        "review-inbox": "/review-inbox",
        "backup": "/backup",
        "quality": "/quality",
        "audit": "/audit",
        "users": "/users",
    }
    allowed_sections = {
        "director": {"review-inbox", "backup", "quality", "audit", "users"},
        "editor": {"review-inbox", "backup", "quality"},
        "photographer": set(),
        "viewer": set(),
        "contributor": set(),
    }

    for role in ("director", "editor", "photographer", "viewer", "contributor"):
        client = login(role)
        dashboard = client.get("/")
        assert dashboard.status_code == 200
        html = dashboard.get_data(as_text=True)
        assert 'data-page="dashboard"' in html
        assert f'data-role="{role}"' in html
        assert f'data-user-id="{seeded[role]["id"]}"' in html
        assert "工作台" in html

        for path in ("/activities", "/tasks", "/assets", "/documents"):
            response = client.get(path)
            assert response.status_code == 200, (role, path)
            assert f'data-role="{role}"' in response.get_data(as_text=True)

        for page, path in section_pages.items():
            response = client.get(path)
            if page in allowed_sections[role]:
                assert response.status_code == 200, (role, path)
                marker = "review_inbox" if page == "review-inbox" else page
                assert f'data-page="{marker}"' in response.get_data(as_text=True)
            else:
                assert response.status_code == 403, (role, path)
                body = response.get_data(as_text=True)
                assert 'data-page="error"' in body
                assert "没有访问权限" in body

        # navigation entries are only rendered for the roles allowed to use them
        if role == "director":
            assert "质量看板" in html
            assert "审计日志" in html
            assert "用户管理" in html
        elif role == "editor":
            assert "质量看板" in html
            assert "审计日志" not in html
            assert "用户管理" not in html
        else:
            assert "质量看板" not in html
            assert "审计日志" not in html
            assert "用户管理" not in html


def test_page_detail_rendering_and_not_found(
    app, seeded, login, activity, activity_factory, make_asset, make_doc
):
    deadline_activity = activity_factory(
        title="带截止时间活动", deadline_at=datetime(2026, 3, 1, 0, 0, 0)
    )
    asset = make_asset(activity["id"], title="详情素材标题")
    doc = make_doc(activity["id"], title="详情稿件标题")
    director = login("director")

    detail = director.get(f"/activities/{deadline_activity['id']}")
    html = detail.get_data(as_text=True)
    assert detail.status_code == 200
    assert 'data-page="activity"' in html
    assert f'data-id="{deadline_activity["id"]}"' in html
    assert "带截止时间活动" in html
    # naive UTC deadline is rendered in Asia/Shanghai local time
    assert "2026-03-01 08:00" in html

    no_deadline = director.get(f"/activities/{activity['id']}")
    assert no_deadline.status_code == 200
    assert activity["title"] in no_deadline.get_data(as_text=True)

    asset_page = director.get(f"/assets/{asset['id']}")
    html = asset_page.get_data(as_text=True)
    assert asset_page.status_code == 200
    assert 'data-page="asset"' in html
    assert f'data-id="{asset["id"]}"' in html
    assert "详情素材标题" in html

    doc_page = director.get(f"/documents/{doc['id']}")
    html = doc_page.get_data(as_text=True)
    assert doc_page.status_code == 200
    assert 'data-page="document"' in html
    assert f'data-id="{doc["id"]}"' in html
    assert "详情稿件标题" in html

    missing = [
        ("/activities/999999", "活动不存在", "该活动可能已被删除。"),
        ("/assets/999999", "素材不存在", "该素材可能已被删除。"),
        ("/documents/999999", "文稿不存在", "该文稿可能已被删除。"),
    ]
    for path, title, message in missing:
        response = director.get(path)
        body = response.get_data(as_text=True)
        assert response.status_code == 404, path
        assert 'data-page="error"' in body, path
        assert title in body, path
        assert message in body, path


def test_contributor_activity_listing_only_shows_collaborated_activities(
    app, seeded, login, activity, activity_factory, make_doc
):
    collaborated = activity
    other = activity_factory(title="未协作的活动")
    doc = make_doc(collaborated["id"], title="协作推送稿", doc_type="PUSH", owner="director")
    with app.app_context():
        db.session.add(
            DocumentCollaborator(
                document_id=doc["id"],
                user_id=seeded["contributor"]["id"],
                role="CONTRIBUTOR",
            )
        )
        db.session.commit()

    contributor = login("contributor")
    response = contributor.get("/activities")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert collaborated["title"] in html
    assert other["title"] not in html
    assert "1 个活动" in html

    detail = contributor.get(f"/activities/{collaborated['id']}")
    assert detail.status_code == 200
    assert collaborated["title"] in detail.get_data(as_text=True)

    viewer_html = login("viewer").get("/activities").get_data(as_text=True)
    assert collaborated["title"] in viewer_html
    assert other["title"] in viewer_html
    assert "2 个活动" in viewer_html


def test_api_docs_lists_sorted_endpoints_and_methods(login):
    viewer = login("viewer")
    response = viewer.get("/api-docs")
    assert response.status_code == 200
    body = response.get_json()
    assert list(body) == ["endpoints"]
    endpoints = body["endpoints"]
    rules = [entry["rule"] for entry in endpoints]
    assert rules == sorted(rules)
    assert len(rules) > 10
    assert all(set(entry) == {"rule", "methods"} for entry in endpoints)
    assert all(entry["methods"] for entry in endpoints)
    assert all(
        "HEAD" not in entry["methods"] and "OPTIONS" not in entry["methods"]
        for entry in endpoints
    )
    assert all(
        rule.startswith("/api/") or rule in ("/healthz", "/readyz", "/metrics")
        for rule in rules
    )

    by_rule = {entry["rule"]: entry["methods"] for entry in endpoints}
    for rule in (
        "/api/dashboard/summary", "/api/quality/summary", "/api/review-inbox",
        "/api/search", "/api/notifications", "/api/notifications/read",
        "/api/events/stream", "/healthz", "/readyz", "/metrics",
    ):
        assert rule in by_rule, rule
    assert by_rule["/api/dashboard/summary"] == ["GET"]
    assert by_rule["/api/notifications/read"] == ["POST"]
    assert by_rule["/api/events/stream"] == ["GET"]


# ---------------------------------------------------------------------------
# /api/quality/summary
# ---------------------------------------------------------------------------
def test_quality_summary_metrics_checks_and_role_gate(
    app, seeded, login, activity, make_asset, make_doc, expect_error
):
    anon = app.test_client()
    expect_error(anon.get("/api/quality/summary"), 401, "UNAUTHENTICATED")
    for role in ("viewer", "contributor", "photographer"):
        expect_error(login(role).get("/api/quality/summary"), 403, "FORBIDDEN")

    editor = login("editor")
    empty = editor.get("/api/quality/summary").get_json()
    assert empty["backup"] == {
        "PENDING": 0, "RUNNING": 0, "SUCCESS": 0, "FAILED": 0, "total": 0,
    }
    assert empty["backup_success_rate"] == 0.0
    assert empty["asset_backup_success_rate"] == 0.0
    assert empty["assets_total"] == 0
    assert empty["assets_backed_up"] == 0
    assert empty["assets_failed"] == 0
    assert empty["asset_versions"] == 0
    assert empty["documents_total"] == 0
    assert empty["document_versions"] == 0
    # login itself appends audit rows, so only the delta below is deterministic
    audit_before = empty["audit_entries"]
    assert empty["duplicate_checksum_groups"] == 0
    assert empty["assets_without_version"] == 0
    assert empty["pending_asset_review"] == 0
    assert empty["pending_document_review"] == 0
    assert empty["checks"] == [
        {"name": "备份成功率", "status": "ok", "detail": "0/0 个备份任务成功"},
        {
            "name": "素材备份覆盖", "status": "ok",
            "detail": "0/0 个素材已备份成功；0 个失败",
        },
        {
            "name": "数据完整性", "status": "ok",
            "detail": "0 个素材缺少版本记录；0 组重复 sha256 (按活动/素材去重策略)",
        },
        {
            "name": "待审核队列", "status": "ok",
            "detail": "素材 0 条，稿件 0 条待审核",
        },
    ]

    asset_success = make_asset(
        activity["id"], title="成功素材", status="SUBMITTED", backup_status="SUCCESS",
        sha256="a" * 64,
    )
    asset_failed = make_asset(
        activity["id"], title="失败素材", backup_status="FAILED", sha256="a" * 64
    )
    asset_orphan = make_asset(
        activity["id"], title="无版本素材", backup_status="PENDING",
        sha256="b" * 64, with_version=False,
    )
    make_asset(
        activity["id"], title="成功素材2", backup_status="SUCCESS", sha256="c" * 64
    )
    doc_submitted = make_doc(activity["id"], title="待审稿件", status="SUBMITTED")
    make_doc(activity["id"], title="草稿稿件")
    make_doc(activity["id"], title="无版本稿件", status="DRAFT", with_version=False)

    with app.app_context():
        db.session.add_all(
            [
                BackupJob(asset_id=asset_success["id"], version_no=1, status="SUCCESS"),
                BackupJob(asset_id=asset_failed["id"], version_no=1, status="FAILED"),
                BackupJob(asset_id=asset_orphan["id"], version_no=1, status="PENDING"),
                AuditLog(
                    actor_id=seeded["director"]["id"], action="test.one",
                    entity_type="asset", entity_id=asset_success["id"],
                    request_id="req-1",
                ),
                AuditLog(
                    actor_id=seeded["editor"]["id"], action="test.two",
                    entity_type="document", entity_id=doc_submitted["id"],
                    request_id="req-2",
                ),
            ]
        )
        db.session.commit()

    body = editor.get("/api/quality/summary").get_json()
    assert body["backup"]["total"] == 3
    assert body["backup"]["SUCCESS"] == 1
    assert body["backup"]["FAILED"] == 1
    assert body["backup"]["PENDING"] == 1
    assert body["backup"]["RUNNING"] == 0
    assert body["backup_success_rate"] == 33.3
    assert body["asset_backup_success_rate"] == 50.0
    assert body["assets_total"] == 4
    assert body["assets_backed_up"] == 2
    assert body["assets_failed"] == 1
    assert body["asset_versions"] == 3
    assert body["documents_total"] == 3
    assert body["document_versions"] == 2
    assert body["audit_entries"] == audit_before + 2
    assert body["duplicate_checksum_groups"] == 1
    assert body["assets_without_version"] == 1
    assert body["pending_asset_review"] == 1
    assert body["pending_document_review"] == 1

    checks = {check["name"]: check for check in body["checks"]}
    assert len(body["checks"]) == 4
    assert checks["备份成功率"] == {
        "name": "备份成功率", "status": "warn", "detail": "1/3 个备份任务成功",
    }
    assert checks["素材备份覆盖"] == {
        "name": "素材备份覆盖", "status": "warn",
        "detail": "2/4 个素材已备份成功；1 个失败",
    }
    assert checks["数据完整性"] == {
        "name": "数据完整性", "status": "warn",
        "detail": "1 个素材缺少版本记录；1 组重复 sha256 (按活动/素材去重策略)",
    }
    assert checks["待审核队列"] == {
        "name": "待审核队列", "status": "ok", "detail": "素材 1 条，稿件 1 条待审核",
    }

    assert login("director").get("/api/quality/summary").status_code == 200
