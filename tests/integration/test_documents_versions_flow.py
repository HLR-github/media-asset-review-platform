import hashlib


def _doc(resp):
    return resp.get_json()["document"]


def test_document_create_crud_versions_and_conflicts(login, activity, expect_error):
    editor = login("editor")
    director = login("director")
    viewer = login("viewer")

    expect_error(viewer.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "NEWS", "title": "x"}), 403, "FORBIDDEN")
    expect_error(editor.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "BAD", "title": "x"}), 422, "VALIDATION_ERROR")
    expect_error(editor.post("/api/documents", json={"doc_type": "NEWS", "title": "x", "activity_id": 99999}), 422, "VALIDATION_ERROR")
    expect_error(editor.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "NEWS", "title": ""}), 422, "VALIDATION_ERROR")
    expect_error(editor.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "NEWS", "title": "x", "content": 123}), 422, "VALIDATION_ERROR")

    created = editor.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "NEWS", "title": "新闻稿 A",
        "content": "第一版正文", "change_summary": "原稿",
    })
    assert created.status_code == 201
    doc = _doc(created)
    did = doc["id"]
    assert doc["owner_id"] == editor.user_id
    assert doc["status"] == "DRAFT" and doc["current_version_no"] == 1
    assert doc["current_version"]["content"] == "第一版正文"
    assert doc["current_version"]["content_hash"] == hashlib.sha256("第一版正文".encode()).hexdigest()
    assert doc["current_version"]["change_summary"] == "原稿"
    assert doc["versions"][0]["version_no"] == 1

    # nested creation alias
    nested = director.post(f"/api/activities/{activity['id']}/documents", json={
        "doc_type": "NEWS", "title": "嵌套创建新闻稿", "content": "正文", "change_summary": "",
    })
    assert nested.status_code == 201
    assert _doc(nested)["activity_id"] == activity["id"]

    # Draft visibility and list filters
    expect_error(viewer.get(f"/api/documents/{did}"), 403, "FORBIDDEN")
    expect_error(viewer.get(f"/api/documents/{did}/versions"), 403, "FORBIDDEN")
    assert viewer.get("/api/documents").get_json()["total"] == 0
    listing = editor.get("/api/documents?q=新闻稿&doc_type=NEWS&status=DRAFT&activity_id=%d&mine=1" % activity["id"])
    assert listing.status_code == 200
    assert listing.get_json()["total"] == 1  # only the editor-owned doc matches mine=1
    expect_error(editor.get("/api/documents?doc_type=BAD"), 422, "VALIDATION_ERROR")
    expect_error(editor.get("/api/documents?status=BAD"), 422, "VALIDATION_ERROR")
    expect_error(editor.get("/api/documents?activity_id=x"), 422, "VALIDATION_ERROR")
    assert director.get("/api/documents?mine=1").get_json()["total"] == 1

    # Title-only patch does not need base_version_no.
    renamed = editor.patch(f"/api/documents/{did}", json={"title": "新闻稿 A（改名）"})
    assert renamed.status_code == 200 and _doc(renamed)["title"] == "新闻稿 A（改名）"
    noop = editor.patch(f"/api/documents/{did}", json={"title": "新闻稿 A（改名）"})
    assert noop.status_code == 200 and _doc(noop)["current_version_no"] == 1
    expect_error(editor.patch(f"/api/documents/{did}", json={"title": ""}), 422, "VALIDATION_ERROR")

    # Content patch requires base_version_no and rejects stale base with latest summary.
    missing_base = editor.patch(f"/api/documents/{did}", json={"content": "无基准"})
    expect_error(missing_base, 422, "VALIDATION_ERROR")
    stale = editor.patch(f"/api/documents/{did}", json={"content": "旧标签页内容", "base_version_no": 99})
    body = expect_error(stale, 409, "VERSION_MISMATCH")
    details = body["error"]["details"]
    assert details["base_version_no"] == 99 and details["current_version_no"] == 1
    assert details["latest"]["id"] == doc["current_version"]["id"]
    assert "content" not in details["latest"]
    assert details["latest_change_summary"] == "原稿"

    patched = editor.patch(f"/api/documents/{did}", json={
        "content": "第二版正文", "base_version_no": 1, "change_summary": "第二轮编辑",
    })
    assert patched.status_code == 200
    doc2 = _doc(patched)
    assert doc2["current_version_no"] == 2
    assert doc2["current_version"]["base_version_no"] == 1
    assert doc2["current_version"]["change_summary"] == "第二轮编辑"
    assert doc2["versions"][0]["content"] == "第一版正文"

    same = editor.patch(f"/api/documents/{did}", json={"content": "第二版正文", "base_version_no": 2})
    assert same.status_code == 200 and _doc(same)["current_version_no"] == 2

    # PUT /draft requires base_version_no and non-empty content.
    expect_error(editor.put(f"/api/documents/{did}/draft", json={"content": "x"}), 422, "VALIDATION_ERROR")
    expect_error(editor.put(f"/api/documents/{did}/draft", json={"base_version_no": 2}), 422, "EMPTY_CONTENT")
    expect_error(editor.put(f"/api/documents/{did}/draft", json={"base_version_no": 2, "content": "   "}), 422, "EMPTY_CONTENT")
    saved = editor.put(f"/api/documents/{did}/draft", json={
        "base_version_no": 2, "content": "第三版正文", "title": "新闻稿 A（定稿）", "change_summary": "校对完成",
    })
    assert saved.status_code == 200
    d3 = _doc(saved)
    assert d3["current_version_no"] == 3 and d3["title"] == "新闻稿 A（定稿）"
    assert d3["current_version"]["base_version_no"] == 2
    assert d3["current_version"]["change_summary"] == "校对完成"
    again_same = editor.put(f"/api/documents/{did}/draft", json={"base_version_no": 3, "content": "第三版正文"})
    assert again_same.status_code == 200 and _doc(again_same)["current_version_no"] == 3

    versions = editor.get(f"/api/documents/{did}/versions").get_json()
    assert versions["current_version_no"] == 3 and len(versions["items"]) == 3
    assert [v["version_no"] for v in versions["items"]] == [1, 2, 3]

    diff = editor.get(f"/api/documents/{did}/diff?from=1&to=3")
    assert diff.status_code == 200
    db = diff.get_json()
    assert db["from"] == 1 and db["to"] == 3
    assert "-第一版正文" in db["diff"] and "+第三版正文" in db["diff"]
    assert db["from_hash"] == doc["current_version"]["content_hash"]
    expect_error(editor.get(f"/api/documents/{did}/diff?from=1"), 422, "VALIDATION_ERROR")
    expect_error(editor.get(f"/api/documents/{did}/diff?from=1&to=99"), 404, "NOT_FOUND")
    assert editor.get(f"/api/documents/{did}/diff?from=1&to=1").get_json()["diff"] == ""

    # Other editor (not owner/collab) cannot view or edit; director can.
    photo = login("photographer")
    expect_error(photo.get(f"/api/documents/{did}"), 403, "FORBIDDEN")
    expect_error(photo.patch(f"/api/documents/{did}", json={"title": "x"}), 403, "FORBIDDEN")
    assert director.get(f"/api/documents/{did}").status_code == 200

    # Closed activity blocks new documents.
    director.patch(f"/api/activities/{activity['id']}", json={"status": "CLOSED"})
    closed = editor.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "NEWS", "title": "关闭后"})
    expect_error(closed, 409, "ACTIVITY_CLOSED")


def test_document_review_publish_archive_and_copy_to_push(login, activity, expect_error):
    editor = login("editor")
    director = login("director")
    viewer = login("viewer")

    created = editor.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "NEWS", "title": "待审新闻稿", "content": "初始正文",
    })
    doc = _doc(created)
    did = doc["id"]
    version_id = doc["current_version"]["id"]

    expect_error(editor.post(f"/api/documents/{did}/submit"), 200) if False else None
    # Editor owns the doc and may submit.
    submitted = editor.post(f"/api/documents/{did}/submit")
    assert submitted.status_code == 200 and _doc(submitted)["status"] == "SUBMITTED"
    expect_error(editor.post(f"/api/documents/{did}/submit"), 409, "INVALID_STATE")
    expect_error(editor.patch(f"/api/documents/{did}", json={"title": "不可编辑"}), 409, "INVALID_STATE")
    expect_error(editor.put(f"/api/documents/{did}/draft", json={"base_version_no": 1, "content": "x"}), 409, "INVALID_STATE")
    expect_error(editor.put(f"/api/documents/{did}/draft", json={"title": "x"}), 409, "INVALID_STATE")

    expect_error(editor.post(f"/api/documents/{did}/review", json={"decision": "APPROVED"}), 403, "FORBIDDEN")
    expect_error(director.post(f"/api/documents/{did}/review", json={"decision": "BAD"}), 422, "VALIDATION_ERROR")
    expect_error(director.post(f"/api/documents/{did}/review", json={"decision": "REJECTED"}), 422, "VALIDATION_ERROR")
    expect_error(director.post(f"/api/documents/{did}/review", json={"decision": "APPROVED", "version_no": 99}), 409, "VERSION_MISMATCH")

    approved = director.post(f"/api/documents/{did}/review", json={"decision": "APPROVED", "comment": "通过", "version_no": 1})
    assert approved.status_code == 200
    approved_doc = _doc(approved)
    assert approved_doc["status"] == "APPROVED"
    assert approved_doc["approved_version_id"] == version_id
    assert approved_doc["reviews"][0]["decision"] == "APPROVED"
    assert approved_doc["reviews"][0]["comment"] == "通过"
    expect_error(director.post(f"/api/documents/{did}/approve"), 409, "INVALID_STATE")

    expect_error(editor.post(f"/api/documents/{did}/publish"), 200) if False else None
    expect_error(viewer.post(f"/api/documents/{did}/publish"), 403, "FORBIDDEN")
    pub = editor.post(f"/api/documents/{did}/publish")
    assert pub.status_code == 200 and _doc(pub)["status"] == "PUBLISHED"
    assert viewer.get(f"/api/documents/{did}").status_code == 200
    assert viewer.get(f"/api/documents/{did}/versions").status_code == 200
    assert viewer.get("/api/documents").get_json()["total"] == 1

    unpub = editor.post(f"/api/documents/{did}/unpublish")
    assert unpub.status_code == 200 and _doc(unpub)["status"] == "APPROVED"
    expect_error(editor.post(f"/api/documents/{did}/unpublish"), 409, "INVALID_STATE")
    editor.post(f"/api/documents/{did}/publish")

    # Copy to push requires a PUBLISHED NEWS doc and director/editor.
    expect_error(editor.post(f"/api/documents/{did}/copy-to-push"), 201) if False else None
    copied = editor.post(f"/api/documents/{did}/copy-to-push", json={"title": "推送稿甲"})
    assert copied.status_code == 201
    push = _doc(copied)
    assert push["doc_type"] == "PUSH" and push["status"] == "DRAFT"
    assert push["source_news_id"] == did
    assert push["current_version"]["content"] == "初始正文"
    assert push["title"] == "推送稿甲"
    assert push["current_version"]["change_summary"].startswith("复制自新闻稿")
    default_copy = editor.post(f"/api/documents/{did}/copy-to-push", json={})
    assert default_copy.status_code == 201
    assert "推送稿" in _doc(default_copy)["title"]
    expect_error(viewer.post(f"/api/documents/{did}/copy-to-push"), 403, "FORBIDDEN")
    expect_error(editor.post(f"/api/documents/{push['id']}/copy-to-push"), 409, "INVALID_STATE")

    archived = editor.post(f"/api/documents/{did}/archive")
    assert archived.status_code == 200 and _doc(archived)["status"] == "ARCHIVED"
    expect_error(editor.post(f"/api/documents/{did}/archive"), 409, "INVALID_STATE")
    assert viewer.get(f"/api/documents/{did}").status_code == 200
    expect_error(editor.post(f"/api/documents/{did}/publish"), 409, "INVALID_STATE")


def test_document_return_new_version_and_duplicate_review(login, activity, expect_error):
    editor = login("editor")
    director = login("director")
    created = editor.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "NEWS", "title": "退回稿", "content": "交审正文",
    })
    doc = _doc(created)
    did = doc["id"]
    editor.post(f"/api/documents/{did}/submit")

    returned = director.post(f"/api/documents/{did}/return", json={"comment": "补充数据"})
    assert returned.status_code == 200
    ret = _doc(returned)
    assert ret["status"] == "DRAFT"
    assert ret["last_returned_version_no"] == 1
    assert ret["reviews"][0]["decision"] == "REJECTED"
    expect_error(director.post(f"/api/documents/{did}/approve"), 409, "INVALID_STATE")
    assert editor.patch(f"/api/documents/{did}", json={"title": "根据意见修改"}).status_code == 200

    # New version from returned draft; base must be current (v1).
    newv = editor.put(f"/api/documents/{did}/draft", json={
        "base_version_no": 1, "content": "补充数据后的正文", "change_summary": "按审稿意见补充",
    })
    assert newv.status_code == 200
    d = _doc(newv)
    assert d["current_version_no"] == 2 and d["status"] == "DRAFT"
    assert d["submitted_version_id"] is None and d["versions"][1]["base_version_no"] == 1

    # Resubmit and re-review v1 without new version would be a duplicate.
    editor.post(f"/api/documents/{did}/submit")
    approved = director.post(f"/api/documents/{did}/approve")
    assert approved.status_code == 200 and _doc(approved)["status"] == "APPROVED"
    assert _doc(approved)["approved_version_id"] == _doc(newv)["current_version"]["id"]

    # Direct duplicate scenario: a second doc approved on v1, returned, resubmitted unchanged.
    d2 = _doc(editor.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "NEWS", "title": "重复审核", "content": "一稿"}))
    did2 = d2["id"]
    editor.post(f"/api/documents/{did2}/submit")
    director.post(f"/api/documents/{did2}/return", json={"comment": "重交"} )
    editor.post(f"/api/documents/{did2}/submit")
    expect_error(director.post(f"/api/documents/{did2}/approve"), 409, "ALREADY_REVIEWED")

    # Empty content cannot be submitted: create blank doc directly.
    blank = editor.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "NEWS", "title": "空稿", "content": ""})
    assert blank.status_code == 201
    expect_error(editor.post(f"/api/documents/{_doc(blank)['id']}/submit"), 422, "EMPTY_CONTENT")
    # Overlong content is rejected.
    too_long = editor.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "NEWS", "title": "超长稿", "content": "字" * 20001})
    expect_error(too_long, 422, "VALIDATION_ERROR")
