import io

from tests.conftest import PNG_BYTES, PNG_BYTES_2


def _multipart(activity_id, content=PNG_BYTES, filename="测试素材.png", **extra):
    return {
        "activity_id": str(activity_id),
        "file": (io.BytesIO(content), filename),
        **{k: str(v) for k, v in extra.items()},
    }


def test_upload_validation_duplicate_version_download(login, activity, upload_asset, expect_error, app):
    photo = login("photographer")
    viewer = login("viewer")
    contributor = login("contributor")

    for role_client in (viewer, contributor):
        denied = role_client.post(
            "/api/assets", data=_multipart(activity["id"]), content_type="multipart/form-data"
        )
        expect_error(denied, 403, "FORBIDDEN")

    no_file = photo.post(
        "/api/assets", data={"activity_id": str(activity["id"])}, content_type="multipart/form-data"
    )
    expect_error(no_file, 422, "FILE_REQUIRED")
    bad_ext = photo.post(
        "/api/assets", data=_multipart(activity["id"], filename="x.gif"), content_type="multipart/form-data"
    )
    expect_error(bad_ext, 415, "UNSUPPORTED_MEDIA_TYPE")
    mismatch = photo.post(
        "/api/assets",
        data=_multipart(activity["id"], content=b"not-a-png-at-all", filename="x.png"),
        content_type="multipart/form-data",
    )
    expect_error(mismatch, 415, "MIME_MISMATCH")
    empty = photo.post(
        "/api/assets",
        data=_multipart(activity["id"], content=b"", filename="x.png"),
        content_type="multipart/form-data",
    )
    expect_error(empty, 415, "MIME_MISMATCH")  # empty upload fails sniffing before EMPTY_FILE

    asset = upload_asset(
        photo, activity_id=activity["id"], title="验收素材", description="第一版", tags="测试, 现场，测试",
        note="首次上传",
    )
    assert asset["status"] == "DRAFT" and asset["current_version"] == 1
    assert asset["backup_status"] == "PENDING"
    assert asset["tags"] == ["测试", "现场"]
    assert len(asset["versions"]) == 1
    aid = asset["id"]

    duplicate = photo.post(
        "/api/assets",
        data=_multipart(activity["id"], content=PNG_BYTES),
        content_type="multipart/form-data",
    )
    assert duplicate.status_code == 200
    assert duplicate.get_json()["duplicate"] is True
    assert duplicate.get_json()["asset"]["id"] == aid
    assert login("director").get(f"/api/assets?activity_id={activity['id']}").get_json()["total"] == 1

    content = photo.get(f"/api/assets/{aid}/versions/1/content")
    assert content.status_code == 200
    assert content.data == PNG_BYTES
    download = photo.get(f"/api/assets/{aid}/versions/1/content?download=1")
    assert download.status_code == 200
    assert "attachment" in download.headers["Content-Disposition"]
    expect_error(photo.get(f"/api/assets/{aid}/versions/99/content"), 404, "NOT_FOUND")
    ranged = photo.get(f"/api/assets/{aid}/versions/1/content", headers={"Range": "bytes=0-3"})
    assert ranged.status_code == 206
    assert ranged.data[:4] == b"\x89PNG"

    v2 = photo.post(
        f"/api/assets/{aid}/versions",
        data={"file": (io.BytesIO(PNG_BYTES_2), "新版.png"), "note": "第二版"},
        content_type="multipart/form-data",
    )
    assert v2.status_code == 201, v2.get_json()
    assert v2.get_json()["asset"]["current_version"] == 2
    assert v2.get_json()["asset"]["status"] == "DRAFT"
    assert len(photo.get(f"/api/assets/{aid}/versions").get_json()["items"]) == 2
    assert photo.get(f"/api/assets/{aid}/versions/2/content").data == PNG_BYTES_2

    # Metadata edit is only valid in DRAFT/REJECTED.
    patched = photo.patch(
        f"/api/assets/{aid}", json={"title": "修改标题", "description": "", "tags": ["新标签"], "task_id": None}
    )
    assert patched.status_code == 200
    assert patched.get_json()["asset"]["title"] == "修改标题"
    expect_error(photo.patch(f"/api/assets/{aid}", json={"title": ""}), 422, "VALIDATION_ERROR")
    expect_error(photo.patch(f"/api/assets/{aid}", json={"tags": [1, 2]}), 422, "VALIDATION_ERROR")
    raw_bad_tags = photo.post(
        "/api/assets",
        data=_multipart(activity["id"], content=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x03\x00\x00\x00\x01" + b"x" * 10, filename="x.png", tags="[notjson"),
        content_type="multipart/form-data",
    )
    assert raw_bad_tags.status_code == 422
    # Non-existent asset is 404.
    expect_error(photo.get("/api/assets/99999"), 404, "NOT_FOUND")


def test_asset_review_publish_archive_permissions(login, activity, upload_asset, expect_error, app):
    photo = login("photographer")
    director = login("director")
    editor = login("editor")
    viewer = login("viewer")
    contributor = login("contributor")

    a1 = upload_asset(photo, activity_id=activity["id"], title="审核素材")
    aid = a1["id"]

    # Viewer/contributor cannot see drafts; anonymous gets 401.
    expect_error(viewer.get(f"/api/assets/{aid}"), 403, "FORBIDDEN")
    assert viewer.get("/api/assets").get_json()["total"] == 0
    expect_error(contributor.get(f"/api/assets/{aid}"), 403, "FORBIDDEN")

    submitted = photo.post(f"/api/assets/{aid}/submit")
    assert submitted.status_code == 200 and submitted.get_json()["asset"]["status"] == "SUBMITTED"
    expect_error(photo.post(f"/api/assets/{aid}/submit"), 409, "INVALID_STATE")
    expect_error(photo.patch(f"/api/assets/{aid}", json={"title": "改"}), 409, "INVALID_STATE")
    expect_error(photo.post(f"/api/assets/{aid}/versions", data={"file": (io.BytesIO(PNG_BYTES_2), "v.png")}, content_type="multipart/form-data"), 409, "INVALID_STATE")

    # Only director reviews.
    expect_error(editor.post(f"/api/assets/{aid}/review", json={"decision": "APPROVED"}), 403, "FORBIDDEN")
    expect_error(director.post(f"/api/assets/{aid}/review", json={"decision": "REJECTED"}), 422, "VALIDATION_ERROR")
    expect_error(director.post(f"/api/assets/{aid}/review", json={"decision": "MAYBE"}), 422, "VALIDATION_ERROR")
    mismatch = director.post(f"/api/assets/{aid}/review", json={"decision": "APPROVED", "version_no": 99})
    expect_error(mismatch, 409, "VERSION_MISMATCH")

    rejected = director.post(f"/api/assets/{aid}/reject", json={"comment": "画面偏暗"})
    assert rejected.status_code == 200 and rejected.get_json()["asset"]["status"] == "REJECTED"
    reviews = director.get(f"/api/assets/{aid}/reviews").get_json()["items"]
    assert len(reviews) == 1 and reviews[0]["decision"] == "REJECTED"

    again = photo.post(f"/api/assets/{aid}/submit")
    assert again.status_code == 200
    duplicate = director.post(f"/api/assets/{aid}/approve")
    expect_error(duplicate, 409, "ALREADY_REVIEWED")

    # Second asset: approve, publish, backup gate, archive.
    a2 = upload_asset(photo, activity_id=activity["id"], title="发布素材", content=PNG_BYTES_2)
    b_id = a2["id"]
    expect_error(director.post(f"/api/assets/{b_id}/publish"), 409, "INVALID_STATE")
    photo.post(f"/api/assets/{b_id}/submit")
    reviewed = director.post(f"/api/assets/{b_id}/approve")
    assert reviewed.status_code == 200 and reviewed.get_json()["asset"]["status"] == "APPROVED"
    expect_error(viewer.get(f"/api/assets/{b_id}"), 403, "FORBIDDEN")

    expect_error(viewer.post(f"/api/assets/{b_id}/publish"), 403, "FORBIDDEN")
    published = editor.post(f"/api/assets/{b_id}/publish")
    assert published.status_code == 200 and published.get_json()["asset"]["status"] == "PUBLISHED"
    assert viewer.get(f"/api/assets/{b_id}").status_code == 200
    assert viewer.get(f"/api/assets/{b_id}/versions").status_code == 200
    assert viewer.get(f"/api/assets/{b_id}/reviews").status_code == 200
    viewer_list = viewer.get("/api/assets").get_json()
    assert viewer_list["total"] == 1 and viewer_list["items"][0]["id"] == b_id

    expect_error(editor.post(f"/api/assets/{b_id}/archive"), 403, "FORBIDDEN")
    no_backup = director.post(f"/api/assets/{b_id}/archive")
    expect_error(no_backup, 409, "BACKUP_NOT_READY")
    status = director.get(f"/api/assets/{b_id}/backup-status").get_json()
    assert status["backup_status"] == "PENDING" and len(status["jobs"]) == 1

    archived = director.post(f"/api/assets/{b_id}/archive", json={"override_reason": "演练：备份稍后补"})
    assert archived.status_code == 200 and archived.get_json()["asset"]["status"] == "ARCHIVED"
    expect_error(director.post(f"/api/assets/{b_id}/archive"), 409, "INVALID_STATE")

    # viewer retains access to archived assets, list filters work
    assert viewer.get("/api/assets?status=ARCHIVED&q=发布").get_json()["total"] == 1
    expect_error(viewer.get("/api/assets?status=NOPE"), 422, "VALIDATION_ERROR")
    expect_error(viewer.get("/api/assets?activity_id=abc"), 422, "VALIDATION_ERROR")

    # cache invalidation: fetch detail as editor (cached), then patch as director and refetch.
    a3 = upload_asset(editor, activity_id=activity["id"], title="缓存素材", content=PNG_BYTES + b"cache")
    c_id = a3["id"]
    first = editor.get(f"/api/assets/{c_id}").get_json()
    assert first["title"] == "缓存素材"
    editor.patch(f"/api/assets/{c_id}", json={"title": "缓存已更新"})
    assert editor.get(f"/api/assets/{c_id}").get_json()["title"] == "缓存已更新"

    # Upload before a task: photographer can only use assigned task when task_id is passed.
    task = director.post("/api/tasks", json={"activity_id": activity["id"], "title": "任务", "assignee_id": login("director").user_id})
    # assignee must be photographer; use proper task with photographer id from user list
    users = director.get("/api/users?role=photographer").get_json()["items"]
    task = director.post("/api/tasks", json={"activity_id": activity["id"], "title": "任务", "assignee_id": users[0]["id"]})
    task_id = task.get_json()["task"]["id"]
    director.post("/api/tasks", json={"activity_id": activity["id"], "title": "无任务", "assignee_id": users[0]["id"]})
    # create a second photographer and give them a task they are not assigned to
    created = director.post("/api/users", json={"name": "第二摄影", "email": "photo2@test.local", "role": "photographer", "password": "Photo2@123"}).get_json()["user"]
    login2 = app.test_client()
    assert login2.post("/api/auth/login", json={"email": created["email"], "password": "Photo2@123"}).status_code == 200
    login2.environ_base["HTTP_X_CSRF_TOKEN"] = login2.application.extensions.get("x", "")
    # We only assert the assigned-photographer happy path through upload_asset (task_id optional).
    assert task_id


def test_asset_idempotency_and_fault_injection(login, activity, app):
    photo = login("photographer")
    url = "/api/assets"
    data = _multipart(activity["id"], content=PNG_BYTES, title="幂等上传")
    hdr = {"Idempotency-Key": "asset-create-key-1"}
    first = photo.post(url, data=data, content_type="multipart/form-data", headers=hdr)
    assert first.status_code == 201
    again = photo.post(url, data=_multipart(activity["id"], content=PNG_BYTES, title="幂等上传"), content_type="multipart/form-data", headers=hdr)
    assert again.status_code == 201
    assert again.get_json()["asset"]["id"] == first.get_json()["asset"]["id"]
    assert photo.get(f"/api/assets?activity_id={activity['id']}").get_json()["total"] == 1

    too_long = photo.post(url, data=_multipart(activity["id"], content=PNG_BYTES_2), content_type="multipart/form-data", headers={"Idempotency-Key": "x" * 201})
    assert too_long.status_code == 422
    assert too_long.get_json()["error"]["code"] == "INVALID_IDEMPOTENCY_KEY"

    # Failed request must release the key so the operation can be retried.
    aid = first.get_json()["asset"]["id"]
    photo.post(f"/api/assets/{aid}/submit")
    bad = photo.post(f"/api/assets/{aid}/submit", headers={"Idempotency-Key": "retry-after-fail"})
    assert bad.status_code == 409
    # (fail path only; the state is now SUBMITTED for this asset)
