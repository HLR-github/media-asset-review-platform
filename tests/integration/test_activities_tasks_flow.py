

def test_activity_create_list_filter_detail_patch(login, activity_factory, expect_error):
    director = login("director")
    editor = login("editor")

    denied = editor.post("/api/activities", json={"title": "不应创建"})
    expect_error(denied, 403, "FORBIDDEN")
    missing = director.post("/api/activities", json={"title": "  "})
    expect_error(missing, 422, "VALIDATION_ERROR")

    created = director.post("/api/activities", json={
        "title": "年度策划活动", "description": "冬季活动", "term": "2026冬",
        "category": "新闻", "deadline_at": "2027-01-31T12:00:00+08:00",
    })
    assert created.status_code == 201
    act = created.get_json()["activity"]
    assert act["title"] == "年度策划活动"
    assert act["status"] == "OPEN"
    assert act["deadline_at"].startswith("2027-01-31T04:00:00")

    bad_date = director.post("/api/activities", json={"title": "坏日期", "deadline_at": "not-a-date"})
    expect_error(bad_date, 422, "VALIDATION_ERROR")
    too_long = director.post("/api/activities", json={"title": "x" * 201})
    expect_error(too_long, 422, "VALIDATION_ERROR")

    activity_factory(title="另一活动", term="2027春")
    page = director.get("/api/activities?q=年度&status=OPEN&term=2026冬&category=新闻")
    assert page.status_code == 200
    body = page.get_json()
    assert body["total"] == 1 and body["items"][0]["title"] == "年度策划活动"
    bad_page = director.get("/api/activities?page=abc")
    expect_error(bad_page, 422, "VALIDATION_ERROR")

    detail = editor.get(f"/api/activities/{act['id']}")
    assert detail.status_code == 200
    assert detail.get_json()["stats"] == {"assets": 0, "documents": 0, "tasks": 0}
    expect_error(director.get("/api/activities/99999"), 404, "NOT_FOUND")

    patched = director.patch(f"/api/activities/{act['id']}", json={
        "title": "改名活动", "description": "新描述", "term": "2027春", "category": "专题",
        "deadline_at": None, "status": "CLOSED",
    })
    assert patched.status_code == 200
    assert patched.get_json()["activity"]["status"] == "CLOSED"
    assert patched.get_json()["activity"]["title"] == "改名活动"
    bad_status = director.patch(f"/api/activities/{act['id']}", json={"status": "BAD"})
    expect_error(bad_status, 422, "VALIDATION_ERROR")
    bad_title = director.patch(f"/api/activities/{act['id']}", json={"title": ""})
    expect_error(bad_title, 422, "VALIDATION_ERROR")

    # Contributor has no collaboration yet, so even the list is empty.
    contributor = login("contributor")
    listing = contributor.get("/api/activities").get_json()
    assert listing["total"] == 0


def test_tasks_assignee_permissions_and_filters(login, activity, task_factory, seeded, expect_error):
    director = login("director")
    photographer = login("photographer")
    editor = login("editor")

    denied = editor.post("/api/tasks", json={"activity_id": activity["id"], "title": "x"})
    expect_error(denied, 403, "FORBIDDEN")
    wrong_assignee = director.post("/api/tasks", json={
        "activity_id": activity["id"], "title": "x", "assignee_id": seeded["editor"]["id"],
    })
    expect_error(wrong_assignee, 422, "VALIDATION_ERROR")
    bad_activity = director.post("/api/tasks", json={"activity_id": 99999, "title": "x"})
    expect_error(bad_activity, 404, "NOT_FOUND")

    created = director.post("/api/tasks", json={
        "activity_id": activity["id"], "title": "拍摄现场", "description": "带设备",
        "assignee_id": seeded["photographer"]["id"], "due_at": "2027-01-01T09:00:00Z",
    })
    assert created.status_code == 201
    task = created.get_json()["task"]
    assert task["status"] == "TODO" and task["assignee_name"]

    mine = photographer.get("/api/tasks?mine=1&status=TODO&activity_id=%d" % activity["id"])
    assert mine.status_code == 200 and mine.get_json()["total"] == 1
    assert photographer.get(f"/api/activities/{activity['id']}/tasks").get_json()["total"] == 1
    other_param = photographer.get("/api/tasks?assignee_id=%d" % seeded["editor"]["id"])
    expect_error(other_param, 403, "FORBIDDEN")
    bad_assignee_q = director.get("/api/tasks?assignee_id=abc")
    expect_error(bad_assignee_q, 422, "VALIDATION_ERROR")
    bad_status_q = director.get("/api/tasks?status=BAD")
    expect_error(bad_status_q, 422, "VALIDATION_ERROR")

    # Assignee can update status only; director can update fields.
    updated = photographer.patch(f"/api/tasks/{task['id']}", json={"status": "DOING"})
    assert updated.status_code == 200 and updated.get_json()["task"]["status"] == "DOING"
    ignored_title = photographer.patch(f"/api/tasks/{task['id']}", json={"title": "不能改标题"})
    assert ignored_title.status_code == 200
    assert ignored_title.get_json()["task"]["title"] == "拍摄现场"
    invalid = photographer.patch(f"/api/tasks/{task['id']}", json={"status": "BAD"})
    expect_error(invalid, 422, "VALIDATION_ERROR")
    forbidden = editor.patch(f"/api/tasks/{task['id']}", json={"status": "DONE"})
    expect_error(forbidden, 403, "FORBIDDEN")

    admin_edit = director.patch(f"/api/tasks/{task['id']}", json={
        "title": "改标题", "description": "改描述", "due_at": None, "status": "DONE",
    })
    assert admin_edit.status_code == 200 and admin_edit.get_json()["task"]["status"] == "DONE"
    bad_admin = director.patch(f"/api/tasks/{task['id']}", json={"assignee_id": seeded["viewer"]["id"]})
    expect_error(bad_admin, 422, "VALIDATION_ERROR")
    unassign = director.patch(f"/api/tasks/{task['id']}", json={"assignee_id": None})
    assert unassign.get_json()["task"]["assignee_id"] is None
    expect_error(director.patch(f"/api/tasks/{task['id']}", json={"title": ""}), 422, "VALIDATION_ERROR")
    expect_error(director.patch("/api/tasks/99999", json={"title": "x"}), 404, "NOT_FOUND")

    nested_missing = director.get("/api/activities/99999/tasks")
    expect_error(nested_missing, 404, "NOT_FOUND")
    contributor = login("contributor")
    expect_error(contributor.get(f"/api/activities/{activity['id']}/tasks"), 403, "FORBIDDEN")


def test_activity_analytics_with_assets_and_tasks(login, activity, task_factory, upload_asset):
    director = login("director")
    photographer = login("photographer")
    act_id = activity["id"]
    upload_asset(photographer, activity_id=act_id, title="分析素材", content=(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x00IEND\xaeB`\x82"
    ))
    task_factory(act_id, assignee="photographer", status="DONE", title="已完成任务")
    task_factory(act_id, assignee="photographer", status="TODO", title="待办任务")

    analytics = director.get(f"/api/activities/{act_id}/analytics")
    assert analytics.status_code == 200
    body = analytics.get_json()
    assert body["assets"]["DRAFT"] == 1
    assert body["tasks"]["total"] == 2 and body["tasks"]["DONE"] == 1
    assert body["tasks"]["completion_rate"] == 50.0
    assert body["documents"]["DRAFT"] == 0

    detail = director.get(f"/api/activities/{act_id}").get_json()
    assert detail["stats"] == {"assets": 1, "documents": 0, "tasks": 2}
    # Activity assets in use are reflected in asset filters.
    filtered = director.get(f"/api/assets?activity_id={act_id}&status=DRAFT&q=分析")
    assert filtered.status_code == 200 and filtered.get_json()["total"] == 1


def test_activity_and_task_events_reach_authorized_sse_subscribers(login, expect_error):
    import json

    director = login("director")
    contributor = login("contributor")
    redis = director.application.extensions["redis"]
    for key in redis.scan_iter("sse:recent:*"):
        redis.delete(key)
    redis.delete("events:seq")

    created = director.post("/api/activities", json={"title": "SSE 活动"})
    assert created.status_code == 201
    activity = created.get_json()["activity"]
    events = [json.loads(x) for x in redis.lrange(
        f"sse:recent:{director.user_id}", 0, -1
    )]
    assert any(e["type"] == "activity.created" and e["entity_id"] == activity["id"] for e in events)
    assert redis.llen("sse:recent:%d" % contributor.user_id) == 0

    task = director.post("/api/tasks", json={"activity_id": activity["id"], "title": "活动任务"}).get_json()["task"]
    events = [json.loads(x) for x in redis.lrange(
        f"sse:recent:{director.user_id}", 0, -1
    )]
    assert any(e["type"] == "task.assigned" and e["entity_id"] == task["id"] for e in events)
    director.patch(f"/api/activities/{activity['id']}", json={"title": "SSE 活动已更新"})
    events = [json.loads(x) for x in redis.lrange(
        f"sse:recent:{director.user_id}", 0, -1
    )]
    assert any(e["type"] == "activity.updated" for e in events)
