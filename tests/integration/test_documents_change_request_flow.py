def _doc(resp):
    return resp.get_json()["document"]


def test_change_request_accept_reject_withdraw(login, activity, seeded, expect_error):
    director = login("director")
    contributor = login("contributor")
    editor = login("editor")

    doc = _doc(director.post("/api/documents", json={
        "activity_id": activity["id"], "doc_type": "PUSH", "title": "推送改稿", "content": "正文V1",
    }))
    did = doc["id"]
    v1 = doc["current_version"]
    director.post(f"/api/documents/{did}/collaborators", json={"user_id": seeded["contributor"]["id"]})

    draft_cr = contributor.post(f"/api/documents/{did}/change-requests", json={
        "base_version_id": v1["id"], "proposed_content": "草稿期建议", "change_summary": "x",
    })
    expect_error(draft_cr, 409, "INVALID_STATE")
    director.post(f"/api/documents/{did}/submit")

    # validation branches
    expect_error(contributor.post(f"/api/documents/{did}/change-requests", json={"proposed_content": "x", "change_summary": "x"}), 422, "VALIDATION_ERROR")
    expect_error(contributor.post(f"/api/documents/{did}/change-requests", json={"base_version_id": 999999, "proposed_content": "x", "change_summary": "x"}), 422, "VALIDATION_ERROR")
    expect_error(contributor.post(f"/api/documents/{did}/change-requests", json={"base_version_id": v1["id"], "proposed_content": "正文V1", "change_summary": "x"}), 422, "VALIDATION_ERROR")
    expect_error(contributor.post(f"/api/documents/{did}/change-requests", json={"base_version_id": v1["id"], "proposed_content": "x", "change_summary": ""}), 422, "VALIDATION_ERROR")
    expect_error(contributor.post(f"/api/documents/{did}/change-requests", json={"base_version_id": v1["id"], "proposed_content": 9, "change_summary": "x"}), 422, "VALIDATION_ERROR")
    expect_error(contributor.post(f"/api/documents/{did}/change-requests", json={"base_version_id": v1["id"], "proposed_content": "字" * 20001, "change_summary": "x"}), 422, "VALIDATION_ERROR")
    other_doc = _doc(director.post("/api/documents", json={"activity_id": activity["id"], "doc_type": "NEWS", "title": "别的稿", "content": "甲"}))
    wrong_base = contributor.post(f"/api/documents/{did}/change-requests", json={
        "base_version_id": other_doc["current_version"]["id"], "proposed_content": "x", "change_summary": "x",
    })
    expect_error(wrong_base, 422, "VALIDATION_ERROR")
    expect_error(editor.post(f"/api/documents/{did}/change-requests", json={"base_version_id": v1["id"], "proposed_content": "x", "change_summary": "x"}), 403, "FORBIDDEN")

    first = contributor.post(f"/api/documents/{did}/change-requests", json={
        "base_version_id": v1["id"], "proposed_content": "正文V2（修改）", "change_summary": "补充数据",
    })
    assert first.status_code == 201
    cr1 = first.get_json()["change_request"]
    assert cr1["status"] == "OPEN" and cr1["base_version_no"] == 1
    assert cr1["proposer_id"] == contributor.user_id and cr1["proposer_name"]
    crid = cr1["id"]

    listing = contributor.get(f"/api/documents/{did}/change-requests").get_json()["items"]
    assert len(listing) == 1
    detail = _doc(director.get(f"/api/documents/{did}"))
    assert detail["open_change_requests"] == 1
    assert len(detail["change_requests"]) == 1

    expect_error(editor.patch(f"/api/change-requests/{crid}", json={"change_summary": "别人改"}), 403, "FORBIDDEN")
    expect_error(contributor.patch("/api/change-requests/999999", json={"change_summary": "x"}), 404, "NOT_FOUND")
    updated = contributor.patch(f"/api/change-requests/{crid}", json={
        "proposed_content": "正文V2（修改后）", "change_summary": "补充数据并润色",
    })
    assert updated.status_code == 200
    assert updated.get_json()["change_request"]["change_summary"] == "补充数据并润色"
    expect_error(contributor.patch(f"/api/change-requests/{crid}", json={"proposed_content": "正文V1"}), 422, "VALIDATION_ERROR")
    expect_error(contributor.patch(f"/api/change-requests/{crid}", json={"change_summary": ""}), 422, "VALIDATION_ERROR")

    expect_error(contributor.post(f"/api/change-requests/{crid}/accept"), 403, "FORBIDDEN")
    expect_error(director.post(f"/api/change-requests/{crid}/resolve", json={"decision": "NOPE"}), 422, "VALIDATION_ERROR")
    must_be_draft = director.post(f"/api/change-requests/{crid}/accept")
    expect_error(must_be_draft, 409, "INVALID_STATE")

    # A second request that is withdrawn must not be acceptable later.
    cr2 = contributor.post(f"/api/documents/{did}/change-requests", json={
        "base_version_id": v1["id"], "proposed_content": "另一个建议", "change_summary": "建议二",
    }).get_json()["change_request"]
    expect_error(director.post(f"/api/change-requests/{cr2['id']}/withdraw"), 403, "FORBIDDEN")
    withdrawn = contributor.post(f"/api/change-requests/{cr2['id']}/withdraw")
    assert withdrawn.status_code == 200 and withdrawn.get_json()["change_request"]["status"] == "WITHDRAWN"
    expect_error(contributor.post(f"/api/change-requests/{cr2['id']}/withdraw"), 409, "INVALID_STATE")
    expect_error(contributor.patch(f"/api/change-requests/{cr2['id']}", json={"change_summary": "x"}), 409, "INVALID_STATE")
    expect_error(director.post(f"/api/change-requests/{cr2['id']}/accept"), 409, "INVALID_STATE")

    # Return the document to DRAFT, then accept cr1 -> new version.
    returned = director.post(f"/api/documents/{did}/return", json={"comment": "按建议修改"})
    assert returned.status_code == 200
    accepted = director.post(f"/api/change-requests/{crid}/resolve", json={"decision": "ACCEPTED", "comment": "采纳"})
    assert accepted.status_code == 200
    body = accepted.get_json()
    cr1a = body["change_request"]
    doc2 = body["document"]
    assert cr1a["status"] == "ACCEPTED" and cr1a["resolved_version_no"] == 2
    assert cr1a["reviewer_id"] == director.user_id and cr1a["review_comment"] == "采纳"
    assert doc2["status"] == "DRAFT" and doc2["current_version_no"] == 2
    assert doc2["current_version"]["content"] == "正文V2（修改后）"
    assert doc2["current_version"]["base_version_no"] == 1
    assert doc2["current_version"]["source_change_request_id"] == crid
    assert doc2["current_version"]["author_id"] == contributor.user_id
    assert doc2["current_version"]["change_summary"] == "补充数据并润色"
    assert doc2["versions"][0]["content"] == "正文V1"
    assert doc2["approved_version_id"] is None and doc2["submitted_version_id"] is None
    expect_error(director.post(f"/api/change-requests/{crid}/accept"), 409, "INVALID_STATE")

    # While back in DRAFT, new change requests are not allowed.
    expect_error(contributor.post(f"/api/documents/{did}/change-requests", json={
        "base_version_id": doc2["current_version"]["id"], "proposed_content": "再改", "change_summary": "x",
    }), 409, "INVALID_STATE")

    director.post(f"/api/documents/{did}/submit")
    cr3 = contributor.post(f"/api/documents/{did}/change-requests", json={
        "base_version_id": doc2["current_version"]["id"], "proposed_content": "正文V3", "change_summary": "再补充",
    }).get_json()["change_request"]
    no_comment = director.post(f"/api/change-requests/{cr3['id']}/reject")
    expect_error(no_comment, 422, "VALIDATION_ERROR")
    rejected = director.post(f"/api/change-requests/{cr3['id']}/reject", json={"comment": "不采用"})
    assert rejected.status_code == 200
    cr3r = rejected.get_json()["change_request"]
    assert cr3r["status"] == "REJECTED" and cr3r["review_comment"] == "不采用"
    # Document stays SUBMITTED while a request is rejected, then can still be approved.
    approved = director.post(f"/api/documents/{did}/approve")
    assert approved.status_code == 200 and _doc(approved)["status"] == "APPROVED"
    expect_error(director.post(f"/api/change-requests/{cr3['id']}/reject", json={"comment": "x"}), 409, "INVALID_STATE")
