"""Real two-connection races against MySQL row locks.

Each thread uses its own logged-in cookie jar, so the two requests exercise
independent transactions just like two browser sessions.
"""
from __future__ import annotations

import threading

from sqlalchemy import func, select

from app.extensions import db
from app.models import AuditLog, Document, DocumentVersion, ReviewRecord


def _race(call_a, call_b):
    barrier = threading.Barrier(2)
    results = [None, None]
    errors = []

    def worker(index, call):
        try:
            barrier.wait(timeout=10)
            results[index] = call()
        except Exception as exc:  # surfaced by the assertion below
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(0, call_a)),
        threading.Thread(target=worker, args=(1, call_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive(), "concurrent request did not finish"
    assert errors == [], errors
    return results


def test_concurrent_document_draft_uses_one_base_version(app, login, activity):
    first = login("editor")
    second = login("editor")
    created = first.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "NEWS", "title": "并发草稿",
        "content": "base", "change_summary": "base",
    })
    assert created.status_code == 201
    doc_id = created.get_json()["document"]["id"]

    responses = _race(
        lambda: first.put(f"/api/documents/{doc_id}/draft", json={
            "base_version_no": 1, "content": "editor A 的版本", "change_summary": "A",
        }),
        lambda: second.put(f"/api/documents/{doc_id}/draft", json={
            "base_version_no": 1, "content": "editor B 的版本", "change_summary": "B",
        }),
    )
    assert sorted(resp.status_code for resp in responses) == [200, 409]
    loser = next(resp for resp in responses if resp.status_code == 409)
    assert loser.get_json()["error"]["code"] == "VERSION_MISMATCH"
    assert loser.get_json()["error"]["details"]["current_version_no"] == 2

    with app.app_context():
        doc = db.session.get(Document, doc_id)
        assert doc.current_version_no == 2
        versions = db.session.scalars(
            select(DocumentVersion).where(DocumentVersion.document_id == doc_id).order_by(DocumentVersion.version_no)
        ).all()
        assert [v.version_no for v in versions] == [1, 2]
        winner = next(resp for resp in responses if resp.status_code == 200)
        assert versions[-1].content == winner.get_json()["document"]["current_version"]["content"]


def test_concurrent_asset_approve_and_publish_are_single_transition(app, login, activity, upload_asset):
    uploader = login("editor")
    first = login("director")
    second = login("director")
    asset = upload_asset(uploader, activity["id"])
    assert uploader.post(f"/api/assets/{asset['id']}/submit").status_code == 200

    reviews = _race(
        lambda: first.post(f"/api/assets/{asset['id']}/approve", json={"comment": "A"}),
        lambda: second.post(f"/api/assets/{asset['id']}/approve", json={"comment": "B"}),
    )
    assert sorted(resp.status_code for resp in reviews) == [200, 409]
    with app.app_context():
        assert db.session.scalar(
            select(func.count()).select_from(ReviewRecord).where(ReviewRecord.asset_id == asset["id"])
        ) == 1

    publishes = _race(
        lambda: first.post(f"/api/assets/{asset['id']}/publish"),
        lambda: second.post(f"/api/assets/{asset['id']}/publish"),
    )
    assert sorted(resp.status_code for resp in publishes) == [200, 409]
    with app.app_context():
        assert db.session.scalar(
            select(func.count()).select_from(AuditLog).where(
                AuditLog.action == "asset_published", AuditLog.entity_id == asset["id"]
            )
        ) == 1
