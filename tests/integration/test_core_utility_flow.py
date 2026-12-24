"""Core utility coverage: envelope, cache, idempotency, CSRF, storage, permissions.

These are new tests only; no app code is changed.  Run with the isolated
``*_test_s`` DATABASE/REDIS/bucket environment described in the task.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import datetime, timedelta, timezone

import pytest
from flask import g

from app.api.common import bool_field, json_body, page_args, paginated, parse_datetime, text_field
from app.api.documents import _int_field
from app.cache import (
    asset_cache_key,
    get_cached_asset_detail,
    invalidate_asset_cache,
    set_cached_asset_detail,
)
from app.errors import ApiError
from app.extensions import db
from app.models import (
    Activity,
    Asset,
    Document,
    DocumentCollaborator,
    IdempotencyKey,
    Task,
    User,
    utcnow,
)
from app.permissions import (
    can_access_activity,
    can_edit_asset_metadata,
    can_edit_document,
    can_manage_document,
    can_review,
    can_submit_asset,
    can_submit_document,
    can_upload_asset_to_activity,
    can_upload_new_version,
    can_view_asset,
    can_view_document,
    document_authors,
    document_subscribers,
    ensure_authenticated,
    require_roles,
    users_who_can_view_asset,
    users_who_can_view_document,
)
from app.storage import ObjectStorage, StorageError
from tests.conftest import PASSWORD, PNG_BYTES, PNG_BYTES_2

WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")


def _sample_url(rule) -> str:
    """Turn a Werkzeug rule into a concrete URL that still matches it."""
    return re.sub(r"<[^>]+>", "1", rule.rule)


def _users(seeded):
    return {role: db.session.get(User, seeded[role]["id"])
            for role in ("director", "editor", "photographer", "viewer", "contributor")}


# --------------------------------------------------------------------- error envelope
def test_error_envelope_404_405_and_request_id(app, anon, expect_error):
    resp = anon.get("/api/core-no-such-endpoint", headers={"X-Request-Id": "core-req-404"})
    assert resp.status_code == 404
    assert resp.headers["X-Request-Id"] == "core-req-404"
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    body = resp.get_json()
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["error"]["message"]
    assert body["error"]["request_id"] == "core-req-404"

    resp = anon.post("/api/auth/me", headers={"X-Request-Id": "core-req-405"})
    assert resp.status_code == 405
    assert resp.headers["X-Request-Id"] == "core-req-405"
    body = resp.get_json()
    assert body["error"]["code"] == "METHOD_NOT_ALLOWED"
    assert body["error"]["request_id"] == "core-req-405"

    # Request id headers are capped at 64 chars and echoed in the envelope.
    truncated = anon.get("/api/core-no-such-endpoint", headers={"X-Request-Id": "z" * 100})
    assert truncated.status_code == 404
    assert truncated.headers["X-Request-Id"] == "z" * 64
    assert truncated.get_json()["error"]["request_id"] == "z" * 64

    # A generated id is non-empty and consistent between envelope and header.
    generated = anon.get("/api/core-no-such-endpoint")
    rid = generated.get_json()["error"]["request_id"]
    assert rid and len(rid) == 16
    assert rid == generated.headers["X-Request-Id"]

    # Non-API paths keep Flask's HTML 404/405 response, not the JSON envelope.
    html = anon.get("/core-no-such-page")
    assert html.status_code == 404
    assert html.mimetype == "text/html"
    assert html.get_json(silent=True) is None

    # An ApiError carries optional details plus top-level convenience mirrors.
    with app.test_request_context("/api/core"):
        g.request_id = "core-detail-id"
        from app.errors import error_body

        payload = error_body("VALIDATION_ERROR", "校验失败", {"fields": ["title"], "status": "DRAFT"})
        assert payload["error"]["details"] == {"fields": ["title"], "status": "DRAFT"}
        assert payload["fields"] == ["title"] and payload["status"] == "DRAFT"
        assert payload["error"]["request_id"] == "core-detail-id"
        plain = error_body("NOT_FOUND", "不存在")
        assert "details" not in plain["error"]


def test_413_error_envelope(app, login):
    client = login("photographer")
    original = app.config["MAX_CONTENT_LENGTH"]
    app.config["MAX_CONTENT_LENGTH"] = 2048
    try:
        resp = client.post(
            "/api/assets",
            data={"activity_id": "1", "file": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 4096), "big.png")},
            content_type="multipart/form-data",
            headers={"X-Request-Id": "core-req-413"},
        )
    finally:
        app.config["MAX_CONTENT_LENGTH"] = original
    assert resp.status_code == 413
    body = resp.get_json()
    assert body["error"]["code"] == "REQUEST_ENTITY_TOO_LARGE"
    assert body["error"]["message"] == "上传内容超过服务器允许的大小上限"
    assert body["error"]["request_id"] == "core-req-413"
    assert resp.headers["X-Request-Id"] == "core-req-413"


def test_500_error_envelope_rolls_back(app, login):
    def boom_api():
        db.session.add(Activity(title="core-rollback-probe", owner_id=g.user_id or 1))
        db.session.flush()
        raise RuntimeError("core-test-boom-api")

    def boom_page():
        raise RuntimeError("core-test-boom-page")

    # Routes cannot be added after the first request; temporarily swap the view
    # functions behind two real GET routes instead.
    api_endpoint, page_endpoint = "misc_api.notifications", "pages.dashboard"
    original_api = app.view_functions[api_endpoint]
    original_page = app.view_functions[page_endpoint]
    client = login("director")
    app.view_functions[api_endpoint] = boom_api
    app.view_functions[page_endpoint] = boom_page
    try:
        resp = client.get("/api/notifications", headers={"X-Request-Id": "core-req-500"})
        assert resp.status_code == 500
        body = resp.get_json()
        assert body["error"]["code"] == "INTERNAL_ERROR"
        assert body["error"]["message"] == "服务器内部错误，请稍后重试"
        assert body["error"]["request_id"] == "core-req-500"
        assert resp.headers["X-Request-Id"] == "core-req-500"
        text = resp.get_data(as_text=True)
        assert "core-test-boom-api" not in text
        assert "Traceback" not in text
        assert "RuntimeError" not in text

        # The failed request's flushed insert was rolled back and the session is usable.
        with app.app_context():
            assert db.session.query(Activity).filter_by(title="core-rollback-probe").count() == 0
            assert db.session.query(User).count() == 6

        # A non-API 500 is plain text and does not leak the exception either.
        page = client.get("/")
        assert page.status_code == 500
        assert page.mimetype.startswith("text/")
        assert "服务器内部错误" in page.get_data(as_text=True)
        assert "core-test-boom-page" not in page.get_data(as_text=True)
    finally:
        app.view_functions[api_endpoint] = original_api
        app.view_functions[page_endpoint] = original_page


# --------------------------------------------------------------------- CSRF
def test_csrf_guard_blocks_every_api_write_route(app, login, anon, seeded):
    client = login("director")
    token = client.csrf_token
    # The login helper pre-sets the header on environ_base; remove it so requests
    # genuinely arrive without a CSRF token.
    client.environ_base.pop("HTTP_X_CSRF_TOKEN", None)

    candidates = []
    for rule in app.url_map.iter_rules():
        methods = sorted(set(rule.methods or ()) & set(WRITE_METHODS))
        if rule.rule.startswith("/api/") and methods:
            candidates.append((rule, methods))
    assert len(candidates) >= 30
    assert [r.rule for r, _ in candidates if r.rule == "/api/auth/login"] == ["/api/auth/login"]

    checked = 0
    for rule, methods in candidates:
        if rule.rule == "/api/auth/login":
            continue  # explicitly exempt from the CSRF guard
        url = _sample_url(rule)
        for method in methods:
            resp = getattr(client, method.lower())(url)
            assert resp.status_code == 403, (method, rule.rule, resp.get_data(as_text=True)[:200])
            body = resp.get_json()
            assert body["error"]["code"] == "CSRF_FAILED", (method, rule.rule, body)
            assert body["error"]["request_id"]
            checked += 1
    assert checked >= 30

    # A mismatched token is rejected for an authenticated unsafe method.
    wrong = client.post("/api/auth/logout", headers={"X-CSRF-Token": "not-the-token"})
    assert wrong.status_code == 403
    assert wrong.get_json()["error"]["code"] == "CSRF_FAILED"
    assert client.get("/api/auth/me").status_code == 200  # still logged in

    # The matching token succeeds on an otherwise harmless write.
    client.environ_base["HTTP_X_CSRF_TOKEN"] = token
    ok = client.post("/api/notifications/read", json={})
    assert ok.status_code == 200
    assert ok.get_json()["ok"] is True

    # Login remains exempt: an anonymous client posts it with no CSRF header.
    assert "HTTP_X_CSRF_TOKEN" not in anon.environ_base
    login_resp = anon.post(
        "/api/auth/login",
        json={"email": seeded["editor"]["email"], "password": PASSWORD},
    )
    assert login_resp.status_code == 200
    assert login_resp.get_json()["csrf_token"]


def test_login_exempt_and_csrf_token_rotates(anon, seeded):
    first = anon.post(
        "/api/auth/login",
        json={"email": seeded["director"]["email"], "password": PASSWORD},
    )
    assert first.status_code == 200
    token1 = first.get_json()["csrf_token"]
    assert token1
    assert anon.get("/api/auth/me").get_json()["csrf_token"] == token1

    # Re-login on the same client clears the session and rotates the CSRF token.
    second = anon.post(
        "/api/auth/login",
        json={"email": seeded["director"]["email"], "password": PASSWORD},
    )
    assert second.status_code == 200
    token2 = second.get_json()["csrf_token"]
    assert token2 and token2 != token1
    assert anon.get("/api/auth/me").get_json()["csrf_token"] == token2

    anon.environ_base["HTTP_X_CSRF_TOKEN"] = token1
    stale = anon.post("/api/auth/logout")
    assert stale.status_code == 403
    assert stale.get_json()["error"]["code"] == "CSRF_FAILED"
    assert anon.get("/api/auth/me").status_code == 200

    anon.environ_base["HTTP_X_CSRF_TOKEN"] = token2
    fresh = anon.post("/api/auth/logout")
    assert fresh.status_code == 200
    assert anon.get("/api/auth/me").status_code == 401

    # The token may also be supplied as the hidden form field on form posts.
    third = anon.post(
        "/api/auth/login",
        json={"email": seeded["director"]["email"], "password": PASSWORD},
    )
    token3 = third.get_json()["csrf_token"]
    anon.environ_base.pop("HTTP_X_CSRF_TOKEN", None)
    form_ok = anon.post("/api/auth/logout", data={"_csrf_token": token3})
    assert form_ok.status_code == 200
    assert form_ok.get_json() == {"ok": True}


# --------------------------------------------------------------------- cache
def test_cache_json_roundtrip_ttl_and_invalidation(app):
    with app.app_context():
        redis = app.extensions["redis"]
        key = asset_cache_key(424242)
        assert key == "asset:detail:424242"
        redis.delete(key)
        assert get_cached_asset_detail(424242) is None

        payload = {"id": 424242, "title": "缓存素材", "tags": ["中文", "图"]}
        original_ttl = app.config["CACHE_TTL_SECONDS"]
        app.config["CACHE_TTL_SECONDS"] = 60
        try:
            set_cached_asset_detail(424242, payload)
            assert get_cached_asset_detail(424242) == payload
            raw = redis.get(key)
            assert json.loads(raw) == payload
            assert 0 < redis.ttl(key) <= 60
        finally:
            app.config["CACHE_TTL_SECONDS"] = original_ttl

        invalidate_asset_cache(424242)
        assert get_cached_asset_detail(424242) is None
        assert redis.exists(key) == 0


def test_cache_degrades_gracefully(app, monkeypatch):
    with app.app_context():
        redis = app.extensions["redis"]
        redis.set(asset_cache_key(11), "{not valid json")
        assert get_cached_asset_detail(11) is None

        class BrokenRedis:
            def get(self, *a, **k):
                raise RuntimeError("redis unavailable")

            def setex(self, *a, **k):
                raise RuntimeError("redis unavailable")

            def delete(self, *a, **k):
                raise RuntimeError("redis unavailable")

        monkeypatch.setitem(app.extensions, "redis", BrokenRedis())
        assert get_cached_asset_detail(11) is None
        set_cached_asset_detail(11, {"id": 11})  # must not raise
        invalidate_asset_cache(11)  # must not raise


def test_cache_fault_injection_skips_invalidation(app):
    with app.app_context():
        redis = app.extensions["redis"]
        original_ttl = app.config["CACHE_TTL_SECONDS"]
        app.config["CACHE_TTL_SECONDS"] = 60
        app.config["FAULT_INJECTION_MODE"] = ""
        try:
            set_cached_asset_detail(77, {"id": 77, "title": "保留"})
            app.config["FAULT_INJECTION_MODE"] = "cache_stale"
            invalidate_asset_cache(77)
            assert get_cached_asset_detail(77) == {"id": 77, "title": "保留"}
        finally:
            app.config["FAULT_INJECTION_MODE"] = ""
            app.config["CACHE_TTL_SECONDS"] = original_ttl
            invalidate_asset_cache(77)
        assert redis.exists(asset_cache_key(77)) == 0


def test_asset_detail_cache_hit_and_write_invalidation(app, login, activity, upload_asset):
    photo = login("photographer")
    editor = login("editor")
    asset = upload_asset(photo, activity_id=activity["id"], title="缓存原文")
    aid = asset["id"]
    url = f"/api/assets/{aid}"
    original_ttl = app.config["CACHE_TTL_SECONDS"]
    app.config["CACHE_TTL_SECONDS"] = 60
    try:
        redis = app.extensions["redis"]
        redis.delete(asset_cache_key(aid))

        first = editor.get(url)
        assert first.status_code == 200
        assert first.get_json()["title"] == "缓存原文"
        raw = redis.get(asset_cache_key(aid))
        assert raw is not None
        assert json.loads(raw)["id"] == aid

        # Prove the read went through Redis: poison the cached payload.
        poisoned = json.loads(raw)
        poisoned["title"] = "STALE-FROM-CACHE"
        redis.set(asset_cache_key(aid), json.dumps(poisoned, ensure_ascii=False))
        cached = editor.get(url)
        assert cached.status_code == 200
        assert cached.get_json()["title"] == "STALE-FROM-CACHE"

        # A write must drop the stale entry so the next read rebuilds from MySQL.
        patched = photo.patch(url, json={"title": "新标题"})
        assert patched.status_code == 200
        assert redis.exists(asset_cache_key(aid)) == 0
        fresh = editor.get(url)
        assert fresh.get_json()["title"] == "新标题"
        assert json.loads(redis.get(asset_cache_key(aid)))["title"] == "新标题"
    finally:
        app.config["CACHE_TTL_SECONDS"] = original_ttl


# --------------------------------------------------------------------- idempotency
def test_idempotency_replays_identical_response(login, activity, upload_asset, app):
    photo = login("photographer")
    asset = upload_asset(photo, activity_id=activity["id"], title="幂等原文")
    url = f"/api/assets/{asset['id']}"
    headers = {"Idempotency-Key": "core-idem-same"}
    body = {"title": "幂等标题"}

    first = photo.patch(url, json=body, headers=headers)
    assert first.status_code == 200
    first_json = first.get_json()
    assert first_json["asset"]["title"] == "幂等标题"

    replay = photo.patch(url, json=body, headers=headers)
    assert replay.status_code == 200
    assert replay.get_json() == first_json

    with app.app_context():
        rows = db.session.query(IdempotencyKey).all()
        assert len(rows) == 1
        rec = rows[0]
        assert rec.user_id == photo.user_id
        assert rec.key == "core-idem-same"
        assert rec.endpoint == url
        assert rec.status_code == 200
        expected_hash = hashlib.sha256(
            json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        assert rec.request_hash == expected_hash
        assert rec.expires_at > utcnow()


def test_idempotency_different_body_should_conflict(login, activity, upload_asset):
    photo = login("photographer")
    asset = upload_asset(photo, activity_id=activity["id"], title="冲突素材")
    url = f"/api/assets/{asset['id']}"
    headers = {"Idempotency-Key": "core-idem-conflict"}

    first = photo.patch(url, json={"title": "第一次"}, headers=headers)
    assert first.status_code == 200
    second = photo.patch(url, json={"title": "完全不同的内容"}, headers=headers)
    assert second.status_code == 409
    assert second.get_json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_idempotency_scoped_by_user_and_path(login, activity, upload_asset, app):
    photo = login("photographer")
    editor = login("editor")
    a = upload_asset(photo, activity_id=activity["id"], title="素材A")
    # Different bytes: uploads of identical content in one activity are deduplicated.
    b = upload_asset(photo, activity_id=activity["id"], title="素材B", content=PNG_BYTES_2)
    key = "core-idem-scope"
    headers = {"Idempotency-Key": key}

    first = photo.patch(f"/api/assets/{a['id']}", json={"title": "photo-a"}, headers=headers)
    assert first.status_code == 200

    # Same user + key, different path: separate reservation, no replay.
    other_path = photo.patch(f"/api/assets/{b['id']}", json={"title": "photo-b"}, headers=headers)
    assert other_path.status_code == 200
    assert other_path.get_json()["asset"]["title"] == "photo-b"

    # Different user + same key + same path: separate reservation, no replay.
    other_user = editor.patch(f"/api/assets/{a['id']}", json={"title": "editor-a"}, headers=headers)
    assert other_user.status_code == 200
    assert other_user.get_json()["asset"]["title"] == "editor-a"

    with app.app_context():
        rows = db.session.query(IdempotencyKey).all()
        combos = {(r.user_id, r.key, r.endpoint) for r in rows}
        assert len(combos) == 3
        assert (photo.user_id, key, f"/api/assets/{a['id']}") in combos
        assert (photo.user_id, key, f"/api/assets/{b['id']}") in combos
        assert (editor.user_id, key, f"/api/assets/{a['id']}") in combos


def test_idempotency_expired_record_is_replaced(login, activity, upload_asset, app):
    photo = login("photographer")
    asset = upload_asset(photo, activity_id=activity["id"], title="过期素材")
    url = f"/api/assets/{asset['id']}"
    headers = {"Idempotency-Key": "core-idem-expiry"}

    first = photo.patch(url, json={"title": "过期前"}, headers=headers)
    assert first.status_code == 200
    with app.app_context():
        rec = db.session.query(IdempotencyKey).filter_by(key="core-idem-expiry").one()
        rec.expires_at = utcnow() - timedelta(seconds=1)
        db.session.commit()
        stale_created = rec.created_at

    second = photo.patch(url, json={"title": "过期后"}, headers=headers)
    assert second.status_code == 200
    assert second.get_json()["asset"]["title"] == "过期后"
    assert photo.get(url).get_json()["title"] == "过期后"

    with app.app_context():
        rows = db.session.query(IdempotencyKey).all()
        assert len(rows) == 1
        rec = rows[0]
        assert rec.status_code == 200
        assert rec.expires_at > utcnow()
        assert rec.created_at >= stale_created


def test_idempotency_in_progress_and_key_validation(login, activity, upload_asset, app):
    photo = login("photographer")
    asset = upload_asset(photo, activity_id=activity["id"], title="处理中")
    url = f"/api/assets/{asset['id']}"
    key = "core-idem-progress"

    with app.app_context():
        db.session.add(IdempotencyKey(
            user_id=photo.user_id, key=key, endpoint=url,
            expires_at=utcnow() + timedelta(hours=1),
        ))
        db.session.commit()

    busy = photo.patch(url, json={"title": "不该生效"}, headers={"Idempotency-Key": key})
    assert busy.status_code == 409
    assert busy.get_json()["error"]["code"] == "IDEMPOTENCY_IN_PROGRESS"
    assert photo.get(url).get_json()["title"] == "处理中"

    # A whitespace-only key is ignored and reserves nothing.
    no_key = photo.patch(url, json={"title": "空白键"}, headers={"Idempotency-Key": "   "})
    assert no_key.status_code == 200
    too_long = photo.patch(url, json={"title": "超长键"}, headers={"Idempotency-Key": "k" * 201})
    assert too_long.status_code == 422
    assert too_long.get_json()["error"]["code"] == "INVALID_IDEMPOTENCY_KEY"

    with app.app_context():
        assert db.session.query(IdempotencyKey).filter_by(key="   ").count() == 0
        assert db.session.query(IdempotencyKey).filter_by(key="k" * 201).count() == 0


def test_idempotency_failed_request_releases_key(login, activity, upload_asset, app):
    photo = login("photographer")
    director = login("director")
    asset = upload_asset(photo, activity_id=activity["id"], title="失败重试")
    url = f"/api/assets/{asset['id']}/submit"
    headers = {"Idempotency-Key": "core-idem-retry"}

    assert photo.post(url).status_code == 200  # SUBMITTED
    failed = photo.post(url, headers=headers)  # invalid state -> 409
    assert failed.status_code == 409
    assert failed.get_json()["error"]["code"] == "INVALID_STATE"
    with app.app_context():
        assert db.session.query(IdempotencyKey).filter_by(key="core-idem-retry").count() == 0

    rejected = director.post(f"/api/assets/{asset['id']}/reject", json={"comment": "请重做"})
    assert rejected.status_code == 200
    assert rejected.get_json()["asset"]["status"] == "REJECTED"

    retry = photo.post(url, headers=headers)
    assert retry.status_code == 200
    assert retry.get_json()["asset"]["status"] == "SUBMITTED"
    with app.app_context():
        assert db.session.query(IdempotencyKey).filter_by(key="core-idem-retry").count() == 1


# --------------------------------------------------------------------- storage
def test_storage_roundtrip_for_both_sides(app):
    with app.app_context():
        storage = app.extensions["storage"]
        key = "core-tests/objects/blob.bin"
        data = b"\x00core-storage-payload-\x89PNG\r\n\x1a\n" + b"x" * 64

        storage.ensure_buckets()
        storage.check()
        assert storage.stat_object("primary", key) is None

        storage.put_object("primary", key, io.BytesIO(data), len(data), "application/octet-stream")
        assert storage.get_object_bytes("primary", key) == data
        assert storage.get_object_bytes("primary", key, offset=3, length=5) == data[3:8]
        meta = storage.stat_object("primary", key)
        assert meta is not None and meta["size"] == len(data)
        assert meta["etag"]
        assert key in storage.list_keys("primary", prefix="core-tests/")

        # Replicate to backup via read+put (storage has no server-side copy helper).
        storage.put_object("backup", key, io.BytesIO(data), len(data), "application/octet-stream")
        assert storage.get_object_bytes("backup", key) == data
        assert storage.stat_object("backup", key)["size"] == len(data)

        storage.remove_object("primary", key)
        assert storage.stat_object("primary", key) is None
        with pytest.raises(StorageError, match="object not found"):
            storage.get_object_bytes("primary", key)
        storage.remove_object("primary", key)  # idempotent delete
        storage.remove_object("backup", key)
        assert storage.stat_object("backup", key) is None

        for call in (
            lambda: storage.put_object("nope", key, io.BytesIO(b"x"), 1),
            lambda: storage.get_object_bytes("nope", key),
            lambda: storage.stat_object("nope", key),
            lambda: storage.list_keys("nope"),
            lambda: storage.remove_object("nope", key),
        ):
            with pytest.raises(StorageError, match="unknown storage side"):
                call()

        # A missing bucket is reported by check().
        keys = (
            "PRIMARY_ENDPOINT", "PRIMARY_ACCESS_KEY", "PRIMARY_SECRET_KEY", "PRIMARY_BUCKET",
            "BACKUP_ENDPOINT", "BACKUP_ACCESS_KEY", "BACKUP_SECRET_KEY", "BACKUP_BUCKET",
        )
        config = {k: app.config[k] for k in keys}
        config["PRIMARY_BUCKET"] = "core-missing-bucket-does-not-exist"
        broken = ObjectStorage(config)
        with pytest.raises(StorageError, match="primary bucket missing"):
            broken.check()


def test_asset_content_endpoint_full_range_and_download(login, activity, upload_asset, expect_error):
    photo = login("photographer")
    asset = upload_asset(photo, activity_id=activity["id"], title="内容测试")
    aid = asset["id"]
    url = f"/api/assets/{aid}/versions/1/content"

    full = photo.get(url)
    assert full.status_code == 200
    assert full.mimetype == "image/png"
    assert full.data == PNG_BYTES
    assert "attachment" not in full.headers.get("Content-Disposition", "")

    download = photo.get(url + "?download=1")
    assert download.status_code == 200
    assert "attachment" in download.headers["Content-Disposition"]

    ranged = photo.get(url, headers={"Range": "bytes=2-5"})
    assert ranged.status_code == 206
    assert ranged.data == PNG_BYTES[2:6]
    assert ranged.headers["Content-Range"] == f"bytes 2-5/{len(PNG_BYTES)}"
    assert ranged.headers["Accept-Ranges"] == "bytes"

    too_far = photo.get(url, headers={"Range": "bytes=99999-"})
    assert too_far.status_code == 416

    expect_error(photo.get(f"/api/assets/{aid}/versions/99/content"), 404, "NOT_FOUND")

    # Version 2 has its own bytes.
    v2 = photo.post(
        f"/api/assets/{aid}/versions",
        data={"file": (io.BytesIO(PNG_BYTES_2), "新版.png"), "note": "第二版"},
        content_type="multipart/form-data",
    )
    assert v2.status_code == 201
    assert photo.get(f"/api/assets/{aid}/versions/2/content").data == PNG_BYTES_2
    assert photo.get(url).data == PNG_BYTES


# --------------------------------------------------------------------- common helpers
def test_common_page_args_and_paginated(app):
    with app.test_request_context("/api/core"):
        assert page_args() == (1, 20)
    with app.test_request_context("/api/core?page=3&per_page=7"):
        assert page_args() == (3, 7)
    with app.test_request_context("/api/core?page=0&per_page=0"):
        assert page_args() == (1, 1)
    with app.test_request_context("/api/core?page=-5&per_page=1000"):
        assert page_args() == (1, 100)
    with app.test_request_context("/api/core?per_page=90"):
        assert page_args(default_per_page=10, max_per_page=50) == (1, 50)
    with app.test_request_context("/api/core?page=abc"):
        with pytest.raises(ApiError) as exc:
            page_args()
        assert exc.value.status == 422 and exc.value.code == "VALIDATION_ERROR"
    with app.test_request_context("/api/core?per_page=1.5"):
        with pytest.raises(ApiError) as exc:
            page_args()
        assert exc.value.status == 422

    empty = paginated([], 0, 1, 20)
    assert empty == {"items": [], "total": 0, "page": 1, "per_page": 20, "pages": 1}
    full = paginated(list(range(5)), 45, 2, 20)
    assert full["total"] == 45 and full["pages"] == 3 and full["items"] == list(range(5))
    assert paginated([], 40, 1, 20)["pages"] == 2
    assert paginated([], 41, 1, 20)["pages"] == 3


def test_common_text_bool_datetime_and_int_helpers(app):
    assert text_field({"name": "  hello  "}, "name", 10) == "hello"
    assert text_field({}, "name", 10) == ""
    assert text_field({"name": None}, "name", 10) == ""
    assert text_field({}, "name", 10, default="abc") == "abc"
    assert text_field({"name": " a "}, "name", 10, required=True) == "a"
    for body, kwargs, field in (
        ({}, {"required": True}, "name"),
        ({"name": "   "}, {"required": True}, "name"),
        ({"name": "x" * 11}, {}, "name"),
    ):
        with pytest.raises(ApiError) as exc:
            text_field(body, "name", 10, **kwargs)
        assert exc.value.status == 422
        assert exc.value.code == "VALIDATION_ERROR"
        assert exc.value.details["fields"] == [field]
    with pytest.raises(ApiError) as exc:
        text_field({"name": 123}, "name", 10)
    assert exc.value.status == 422 and exc.value.details["fields"] == ["name"]
    with pytest.raises(ApiError):
        text_field({"name": ["x"]}, "name", 10)

    assert bool_field(True) is True and bool_field(False) is False
    for raw in ("1", "true", "TRUE", " yes ", "On"):
        assert bool_field(raw) is True
    for raw in ("0", "false", "no", "off", ""):
        assert bool_field(raw) is False
    assert bool_field(None, True) is True
    # Non-empty unknown strings are false, not the default; non-string non-bool uses default.
    assert bool_field("maybe", True) is False
    assert bool_field(1) is False
    assert bool_field(1, True) is True

    naive = datetime(2026, 1, 2, 3, 4, 5)
    assert parse_datetime(None) is None and parse_datetime("") is None
    assert parse_datetime(naive) == naive
    assert parse_datetime("2026-01-02T03:04:05Z") == naive
    assert parse_datetime(" 2026-01-02T11:04:05+08:00 ") == naive
    assert parse_datetime("2026-01-02 03:04:05") == naive
    aware = datetime(2026, 1, 2, 11, 4, 5, tzinfo=timezone(timedelta(hours=8)))
    parsed = parse_datetime(aware)
    assert parsed == naive and parsed.tzinfo is None
    with pytest.raises(ApiError) as exc:
        parse_datetime("not-a-date", "start_at")
    assert exc.value.status == 422 and exc.value.code == "VALIDATION_ERROR"
    assert exc.value.details["fields"] == ["start_at"]

    assert _int_field({}, "x") is None
    assert _int_field({"x": None}, "x") is None
    assert _int_field({"x": ""}, "x") is None
    assert _int_field({"x": "5"}, "x") == 5
    assert _int_field({"x": 7}, "x") == 7
    assert _int_field({"x": "-3"}, "x") == -3
    with pytest.raises(ApiError) as exc:
        _int_field({}, "x", required=True)
    assert exc.value.status == 422 and exc.value.details["fields"] == ["x"]
    assert "x" in exc.value.message
    with pytest.raises(ApiError):
        _int_field({"x": ""}, "x", required=True)
    for bad in (True, "abc", 1.5, [1], {"a": 1}):
        with pytest.raises(ApiError) as exc:
            _int_field({"x": bad}, "x")
        assert exc.value.status == 422 and exc.value.details["fields"] == ["x"]


def test_common_json_body_validation(app):
    with app.test_request_context("/api/core", method="POST"):
        assert json_body() == {}
    with app.test_request_context("/api/core", method="POST", data="", content_type="application/json"):
        assert json_body() == {}
    with app.test_request_context("/api/core", method="POST", data=b"{not json", content_type="application/json"):
        with pytest.raises(ApiError) as exc:
            json_body()
        assert exc.value.status == 400 and exc.value.code == "INVALID_JSON"
    with app.test_request_context("/api/core", method="POST", data="[1, 2]", content_type="application/json"):
        with pytest.raises(ApiError) as exc:
            json_body()
        assert exc.value.status == 400 and exc.value.code == "INVALID_JSON"
        assert "JSON" in exc.value.message
    with app.test_request_context("/api/core", method="POST", data="plain text", content_type="text/plain"):
        with pytest.raises(ApiError) as exc:
            json_body()
        assert exc.value.status == 400 and exc.value.code == "INVALID_JSON"
    with app.test_request_context(
        "/api/core", method="POST", data=json.dumps({"a": 1, "b": [2]}), content_type="application/json"
    ):
        assert json_body() == {"a": 1, "b": [2]}


# --------------------------------------------------------------------- permissions
def test_permission_asset_truth_table(app, seeded, activity):
    with app.test_request_context("/"):
        users = _users(seeded)
        director, editor = users["director"], users["editor"]
        photographer, viewer, contributor = users["photographer"], users["viewer"], users["contributor"]
        act = db.session.get(Activity, activity["id"])
        task_for_photo = Task(activity_id=act.id, title="摄影任务", assignee_id=photographer.id, status="TODO")
        task_for_director = Task(activity_id=act.id, title="主任任务", assignee_id=director.id, status="TODO")
        db.session.add_all([task_for_photo, task_for_director])
        db.session.flush()

        def make_asset(uploader, status="DRAFT", task=None, title="权限素材"):
            a = Asset(
                activity_id=act.id, uploader_id=uploader.id, task_id=task.id if task else None,
                title=title, original_filename="core.png", mime="image/png", size=1,
                sha256="0" * 64, status=status,
            )
            db.session.add(a)
            db.session.commit()
            return a

        uploaded = make_asset(photographer)
        other = make_asset(director)
        task_asset = make_asset(director, task=task_for_photo)
        other_task_asset = make_asset(director, task=task_for_director)

        # can_access_activity: only contributors are filtered, by collaboration.
        assert can_access_activity(director, act) is True
        assert can_access_activity(editor, act) is True
        assert can_access_activity(viewer, act) is True
        assert can_access_activity(contributor, act) is False

        # can_view_asset truth table.
        for user in (director, editor):
            assert all(can_view_asset(user, a) for a in (uploaded, other, task_asset))
        assert can_view_asset(viewer, uploaded) is False
        uploaded.status = "PUBLISHED"
        assert can_view_asset(viewer, uploaded) is True
        uploaded.status = "ARCHIVED"
        assert can_view_asset(viewer, uploaded) is True
        uploaded.status = "SUBMITTED"
        assert can_view_asset(viewer, uploaded) is False
        uploaded.status = "DRAFT"
        assert can_view_asset(photographer, uploaded) is True      # uploader
        assert can_view_asset(photographer, other) is False        # other uploader, no task
        assert can_view_asset(photographer, task_asset) is True    # task assignee
        assert can_view_asset(photographer, other_task_asset) is False
        assert can_view_asset(contributor, uploaded) is False      # no document in activity

        # A collaborator row on any document unlocks the whole activity's assets.
        doc = Document(activity_id=act.id, doc_type="PUSH", title="协作文稿", owner_id=director.id, status="DRAFT")
        db.session.add(doc)
        db.session.flush()
        db.session.add(DocumentCollaborator(document_id=doc.id, user_id=contributor.id, role="CONTRIBUTOR"))
        db.session.commit()
        assert can_access_activity(contributor, act) is True
        assert can_view_asset(contributor, uploaded) is True
        assert can_view_asset(contributor, other) is True

        other_act = Activity(title="另一个活动", owner_id=director.id, status="OPEN")
        db.session.add(other_act)
        db.session.flush()
        other_asset = Asset(
            activity_id=other_act.id, uploader_id=director.id, title="其他活动素材",
            original_filename="o.png", mime="image/png", size=1, sha256="1" * 64, status="PUBLISHED",
        )
        db.session.add(other_asset)
        db.session.commit()
        assert can_view_asset(contributor, other_asset) is False  # collab is activity-scoped

        for helper in (can_edit_asset_metadata, can_upload_new_version):
            assert helper(director, uploaded) and helper(editor, uploaded)
            assert helper(photographer, uploaded) is True   # uploader
            assert helper(photographer, other) is False     # not uploader
            assert helper(viewer, uploaded) is False
            assert helper(contributor, uploaded) is False   # collab does not grant asset edits
            uploaded.status = "PUBLISHED"
            assert helper(director, uploaded) is False
            assert helper(editor, uploaded) is False
            assert helper(photographer, uploaded) is False
            uploaded.status = "REJECTED"
            assert helper(director, uploaded) is True
            assert helper(photographer, uploaded) is True
            uploaded.status = "DRAFT"

        assert can_submit_asset(director, uploaded) and can_submit_asset(editor, uploaded)
        assert can_submit_asset(photographer, uploaded) is True
        assert can_submit_asset(photographer, other) is False
        assert can_submit_asset(viewer, uploaded) is False
        assert can_submit_asset(contributor, uploaded) is False

        assert can_upload_asset_to_activity(director, act) is True
        assert can_upload_asset_to_activity(editor, act) is True
        assert can_upload_asset_to_activity(photographer, act) is True
        assert can_upload_asset_to_activity(photographer, act, task_for_photo) is True
        assert can_upload_asset_to_activity(photographer, act, task_for_director) is False
        assert can_upload_asset_to_activity(viewer, act) is False
        assert can_upload_asset_to_activity(contributor, act) is False
        act.status = "CLOSED"
        assert can_upload_asset_to_activity(director, act) is False
        assert can_upload_asset_to_activity(editor, act) is False
        assert can_upload_asset_to_activity(photographer, act) is False
        act.status = "OPEN"

        # permission_bypass short-circuits the asset helpers too.
        app.config["FAULT_INJECTION_MODE"] = "permission_bypass"
        try:
            assert can_view_asset(viewer, uploaded) is True
            assert can_edit_asset_metadata(viewer, uploaded) is True
            assert can_submit_asset(viewer, uploaded) is True
            # can_access_activity deliberately has no bypass: it is only a filter helper.
            assert can_access_activity(contributor, other_act) is False
            assert can_upload_asset_to_activity(viewer, act) is True
        finally:
            app.config["FAULT_INJECTION_MODE"] = ""


def test_permission_document_truth_table(app, seeded, activity):
    with app.test_request_context("/"):
        users = _users(seeded)
        director, editor = users["director"], users["editor"]
        photographer, viewer, contributor = users["photographer"], users["viewer"], users["contributor"]

        def make_doc(owner, doc_type="NEWS", status="DRAFT", title="文稿"):
            d = Document(
                activity_id=activity["id"], doc_type=doc_type, title=title,
                owner_id=owner.id, status=status,
            )
            db.session.add(d)
            db.session.commit()
            return d

        def collab(doc, user, role):
            db.session.add(DocumentCollaborator(
                document_id=doc.id, user_id=user.id, role=role, assigned_by=director.id,
            ))
            db.session.commit()

        news_draft = make_doc(director, "NEWS", "DRAFT", "新闻草稿")
        push_draft = make_doc(director, "PUSH", "DRAFT", "推送草稿")
        news_pub = make_doc(director, "NEWS", "PUBLISHED", "已发布新闻")
        push_owner = make_doc(director, "PUSH", "DRAFT", "OWNER协作者")
        editor_owned = make_doc(editor, "NEWS", "DRAFT", "编辑自有稿")

        collab(news_draft, editor, "EDITOR")
        collab(news_draft, contributor, "EDITOR")
        collab(news_draft, viewer, "EDITOR")
        collab(news_draft, photographer, "EDITOR")
        collab(push_draft, editor, "EDITOR")
        collab(push_draft, contributor, "CONTRIBUTOR")
        collab(push_draft, photographer, "EDITOR")
        collab(push_owner, editor, "OWNER")

        # Director sees everything and can edit every editable-status document.
        assert all(can_view_document(director, d) for d in
                   (news_draft, push_draft, news_pub, push_owner, editor_owned))
        assert can_edit_document(director, news_draft) is True
        assert can_edit_document(director, push_draft) is True
        assert can_edit_document(director, news_pub) is False
        assert can_edit_document(director, editor_owned) is True
        assert all(can_submit_document(director, d) for d in (news_draft, push_draft, news_pub))
        assert all(can_manage_document(director, d) for d in (news_draft, push_draft, news_pub))
        assert can_review(director) is True

        # Viewer: only published/archived; collaboration without publication is ignored.
        assert can_view_document(viewer, news_draft) is False
        assert can_view_document(viewer, push_draft) is False
        assert can_view_document(viewer, news_pub) is True
        assert can_edit_document(viewer, news_draft) is False
        assert can_edit_document(viewer, news_pub) is False
        assert can_submit_document(viewer, news_draft) is False
        assert can_manage_document(viewer, news_draft) is False
        assert can_review(viewer) is False

        # Editor: view requires ownership or collaboration; direct editing only on PUSH.
        assert can_view_document(editor, news_draft) is True       # collab EDITOR
        assert can_view_document(editor, push_draft) is True
        assert can_view_document(editor, news_pub) is False        # no ownership/collab
        assert can_view_document(editor, push_owner) is True       # collab OWNER
        assert can_view_document(editor, editor_owned) is True     # owner
        assert can_edit_document(editor, news_draft) is False      # NEWS is not collab-editable
        assert can_edit_document(editor, push_draft) is True       # PUSH + collab EDITOR
        assert can_edit_document(editor, push_owner) is False      # collab OWNER is not EDITOR/CONTRIBUTOR
        assert can_edit_document(editor, editor_owned) is True     # owner
        assert can_edit_document(editor, news_pub) is False        # status
        assert can_submit_document(editor, push_draft) is False
        assert can_manage_document(editor, push_draft) is False
        assert can_submit_document(editor, editor_owned) is True
        assert can_manage_document(editor, editor_owned) is True
        assert can_review(editor) is False

        # Contributor: only specially assigned PUSH drafts, never NEWS.
        assert can_view_document(contributor, push_draft) is True
        assert can_view_document(contributor, news_draft) is False  # even with a collab row
        assert can_view_document(contributor, news_pub) is False
        assert can_view_document(contributor, editor_owned) is False
        assert can_edit_document(contributor, push_draft) is True   # PUSH + collab CONTRIBUTOR
        assert can_edit_document(contributor, news_draft) is False
        assert can_submit_document(contributor, push_draft) is False
        assert can_manage_document(contributor, push_draft) is False
        assert can_review(contributor) is False

        # Photographer: can view through collab; PUSH collab EDITOR grants editing.
        assert can_view_document(photographer, news_draft) is True
        assert can_view_document(photographer, push_draft) is True
        assert can_edit_document(photographer, news_draft) is False
        assert can_edit_document(photographer, push_draft) is True

        # DRAFT/RETURNED gate; SUBMITTED disables edit but not submit/manage helpers.
        push_draft.status = "SUBMITTED"
        assert can_edit_document(director, push_draft) is False
        assert can_edit_document(editor, push_draft) is False
        assert can_edit_document(contributor, push_draft) is False
        assert can_submit_document(director, push_draft) is True
        push_draft.status = "RETURNED"
        assert can_edit_document(editor, push_draft) is True
        push_draft.status = "DRAFT"


def test_permission_subscribers_and_visibility_lists(app, seeded, activity):
    with app.test_request_context("/"):
        users = _users(seeded)
        director, editor, viewer = users["director"], users["editor"], users["viewer"]
        photographer, contributor = users["photographer"], users["contributor"]

        inactive = db.session.get(User, seeded["inactive"]["id"])
        second_director = User(
            name="第二主任", email="director2@core.test", role="director",
            password_hash="not-used", is_active=True,
        )
        db.session.add(second_director)
        db.session.flush()

        doc = Document(
            activity_id=activity["id"], doc_type="PUSH", title="订阅文稿",
            owner_id=director.id, status="DRAFT",
        )
        db.session.add(doc)
        db.session.flush()
        for user, role in ((editor, "EDITOR"), (contributor, "CONTRIBUTOR"), (inactive, "EDITOR")):
            db.session.add(DocumentCollaborator(
                document_id=doc.id, user_id=user.id, role=role, assigned_by=director.id,
            ))
        db.session.commit()

        subscribers = set(document_subscribers(doc))
        authors = set(document_authors(doc))
        assert subscribers == {director.id, editor.id, contributor.id, second_director.id}
        assert authors == {director.id, editor.id, contributor.id}
        assert inactive.id not in subscribers and inactive.id not in authors
        assert document_subscribers(doc) == sorted(subscribers)
        assert document_authors(doc) == sorted(authors)

        # Published document, no collaborators: only director + viewer can view.
        public_doc = Document(
            activity_id=activity["id"], doc_type="NEWS", title="公开稿",
            owner_id=director.id, status="PUBLISHED",
        )
        db.session.add(public_doc)
        db.session.commit()
        assert set(users_who_can_view_document(public_doc)) == {
            director.id, second_director.id, viewer.id,
        }
        assert inactive.id not in users_who_can_view_document(public_doc)

        # Published asset uploaded by the photographer: director/editor/viewer/uploader.
        # The contributor has a document collaboration in this activity, which grants
        # activity-wide asset visibility, so they are included too.
        asset = Asset(
            activity_id=activity["id"], uploader_id=photographer.id, title="公开素材",
            original_filename="p.png", mime="image/png", size=1, sha256="2" * 64, status="PUBLISHED",
        )
        db.session.add(asset)
        db.session.commit()
        viewers = set(users_who_can_view_asset(asset))
        assert viewers == {
            director.id, second_director.id, editor.id, viewer.id, photographer.id,
            contributor.id,
        }
        assert inactive.id not in viewers
        assert can_view_asset(contributor, asset) is True


def test_permission_guards_anonymous_and_roles(app, seeded):
    with app.test_request_context("/"):
        users = _users(seeded)
        director, viewer = users["director"], users["viewer"]

        g.user = None
        with pytest.raises(ApiError) as exc:
            ensure_authenticated()
        assert exc.value.status == 401 and exc.value.code == "UNAUTHENTICATED"
        with pytest.raises(ApiError) as exc:
            require_roles("director")
        assert exc.value.status == 401 and exc.value.code == "UNAUTHENTICATED"

        g.user = viewer
        assert ensure_authenticated() is viewer
        assert require_roles("viewer", "director") is viewer
        with pytest.raises(ApiError) as exc:
            require_roles("director", "editor")
        assert exc.value.status == 403 and exc.value.code == "FORBIDDEN"
        assert exc.value.details["required_roles"] == ["director", "editor"]

        g.user = director
        assert require_roles("director") is director

        g.user = viewer
        app.config["FAULT_INJECTION_MODE"] = "permission_bypass"
        try:
            assert require_roles("director") is viewer
            assert can_review(viewer) is True
            assert can_edit_document(viewer, None) is True  # short-circuits before attribute access
        finally:
            app.config["FAULT_INJECTION_MODE"] = ""
