def _doc(resp):
    return resp.get_json()["document"]


def test_collaborator_lifecycle_and_contributor_visibility(login, activity, seeded, upload_asset, expect_error):
    director = login("director")
    editor = login("editor")
    contributor = login("contributor")

    doc = _doc(director.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "PUSH", "title": "推送协同稿", "content": "原内容",
    }))
    did = doc["id"]

    # No collaboration yet: contributor cannot see doc or its activity.
    expect_error(contributor.get(f"/api/documents/{did}"), 403, "FORBIDDEN")
    assert contributor.get("/api/activities").get_json()["total"] == 0
    expect_error(editor.get(f"/api/documents/{did}"), 403, "FORBIDDEN")

    bad_role = director.post(f"/api/documents/{did}/collaborators", json={"user_id": seeded["editor"]["id"], "role": "OWNER"})
    expect_error(bad_role, 422, "VALIDATION_ERROR")
    wrong_user = director.post(f"/api/documents/{did}/collaborators", json={"user_id": seeded["viewer"]["id"]})
    expect_error(wrong_user, 422, "VALIDATION_ERROR")
    missing_user = director.post(f"/api/documents/{did}/collaborators", json={"user_id": 999999})
    expect_error(missing_user, 422, "VALIDATION_ERROR")
    bad_email = director.post(f"/api/documents/{did}/collaborators", json={"email": "none@test.local"})
    expect_error(bad_email, 422, "VALIDATION_ERROR")
    no_ident = director.post(f"/api/documents/{did}/collaborators", json={})
    expect_error(no_ident, 422, "VALIDATION_ERROR")
    bad_id = director.post(f"/api/documents/{did}/collaborators", json={"user_id": "abc"})
    expect_error(bad_id, 422, "VALIDATION_ERROR")
    owner_wrong_role = director.post(f"/api/documents/{did}/collaborators", json={"user_id": seeded["director"]["id"]})
    expect_error(owner_wrong_role, 422, "VALIDATION_ERROR")
    editor_doc = _doc(editor.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "PUSH", "title": "编辑自有稿", "content": "正文",
    }))
    owner = director.post(f"/api/documents/{editor_doc['id']}/collaborators", json={"user_id": seeded["editor"]["id"]})
    expect_error(owner, 409, "ALREADY_COLLABORATOR")

    added_editor = director.post(f"/api/documents/{did}/collaborators", json={"user_id": seeded["editor"]["id"], "role": "EDITOR"})
    assert added_editor.status_code == 201
    assert added_editor.get_json()["collaborator"]["role"] == "EDITOR"
    assert editor.get(f"/api/documents/{did}").status_code == 200
    edit_as_collab = editor.patch(f"/api/documents/{did}", json={"content": "编辑协作者改的内容", "base_version_no": 1})
    assert edit_as_collab.status_code == 200
    assert _doc(edit_as_collab)["current_version_no"] == 2
    # Collaborator editor can edit but cannot submit someone else's document.
    deny_submit = editor.post(f"/api/documents/{did}/submit")
    expect_error(deny_submit, 403, "FORBIDDEN")
    # ...and cannot manage collaborators.
    expect_error(editor.post(f"/api/documents/{did}/collaborators", json={"user_id": seeded["contributor"]["id"]}), 403, "FORBIDDEN")

    added_contrib = director.post(f"/api/documents/{did}/collaborators", json={"email": seeded["contributor"]["email"]})
    assert added_contrib.status_code == 201
    assert added_contrib.get_json()["collaborator"]["role"] == "CONTRIBUTOR"
    duplicate = director.post(f"/api/documents/{did}/collaborators", json={"email": seeded["contributor"]["email"]})
    expect_error(duplicate, 409, "ALREADY_COLLABORATOR")

    assert contributor.get(f"/api/documents/{did}").status_code == 200
    assert contributor.get(f"/api/documents/{did}/versions").status_code == 200
    assert contributor.get("/api/documents").get_json()["total"] == 1
    assert contributor.get("/api/activities").get_json()["total"] == 1
    assert contributor.get(f"/api/activities/{activity['id']}").status_code == 200
    expect_error(contributor.get(f"/api/activities/{activity['id']}/analytics"), 200) if False else None
    assert contributor.get(f"/api/activities/{activity['id']}/analytics").status_code == 200

    # Contributors may edit collaborator PUSH docs but never submit them.
    edited = contributor.patch(f"/api/documents/{did}", json={
        "content": "通讯员建议内容", "base_version_no": 2, "change_summary": "通讯员补充",
    })
    assert edited.status_code == 200 and _doc(edited)["current_version_no"] == 3
    expect_error(contributor.post(f"/api/documents/{did}/submit"), 403, "FORBIDDEN")

    # Contributor can see assets in activity once assigned to a PUSH document.
    asset = upload_asset(director, activity_id=activity["id"], title="贡献者可见素材")
    assert contributor.get(f"/api/assets/{asset['id']}").status_code == 200
    assert contributor.get(f"/api/assets?activity_id={activity['id']}").get_json()["total"] == 1

    roles = director.get(f"/api/documents/{did}/collaborators").get_json()["items"]
    assert {c["role"] for c in roles} == {"EDITOR", "CONTRIBUTOR"}
    expect_error(director.delete(f"/api/documents/{did}/collaborators/999999"), 404, "NOT_FOUND")
    expect_error(editor.delete(f"/api/documents/{did}/collaborators/{seeded['contributor']['id']}"), 403, "FORBIDDEN")
    removed = director.delete(f"/api/documents/{did}/collaborators/{seeded['contributor']['id']}")
    assert removed.status_code == 200 and removed.get_json() == {"ok": True}
    expect_error(contributor.get(f"/api/documents/{did}"), 403, "FORBIDDEN")
    assert contributor.get("/api/documents").get_json()["total"] == 0
    assert contributor.get("/api/activities").get_json()["total"] == 0

    # Contributors can only ever see PUSH docs, even if a collab row exists on NEWS.
    news = _doc(director.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "NEWS", "title": "新闻不向通讯员开放", "content": "正文",
    }))
    director.post(f"/api/documents/{news['id']}/collaborators", json={"user_id": seeded["contributor"]["id"], "role": "CONTRIBUTOR"})
    expect_error(contributor.get(f"/api/documents/{news['id']}"), 403, "FORBIDDEN")
    assert contributor.get("/api/documents").get_json()["total"] == 0
    # And contributors cannot create documents directly.
    expect_error(contributor.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "PUSH", "title": "无权新建", "content": "x",
    }), 403, "FORBIDDEN")
