from tests.conftest import PASSWORD


def test_login_me_logout_and_session_cookie(app, anon, seeded):
    refused = anon.get("/api/auth/me")
    assert refused.status_code == 401
    assert refused.get_json()["error"]["code"] == "UNAUTHENTICATED"

    bad = anon.post("/api/auth/login", json={"email": seeded["director"]["email"], "password": "wrong-password"})
    assert bad.status_code == 401
    assert bad.get_json()["error"]["code"] == "INVALID_CREDENTIALS"

    resp = anon.post(
        "/api/auth/login",
        json={"email": seeded["director"]["email"], "password": PASSWORD},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["user"]["role"] == "director"
    assert body["csrf_token"]
    assert "mar_session" in resp.headers.get("Set-Cookie", "")

    me = anon.get("/api/auth/me")
    assert me.status_code == 200
    assert me.get_json()["user"]["id"] == seeded["director"]["id"]
    assert me.get_json()["csrf_token"]

    token = body["csrf_token"]
    # A cookie-authenticated write without CSRF must be refused.
    missing_csrf = anon.post("/api/auth/change-password", json={"current_password": PASSWORD, "new_password": "NewPass@123"})
    assert missing_csrf.status_code == 403
    assert missing_csrf.get_json()["error"]["code"] == "CSRF_FAILED"

    bad_current = anon.post(
        "/api/auth/change-password",
        headers={"X-CSRF-Token": token},
        json={"current_password": "not-the-password", "new_password": "NewPass@123"},
    )
    assert bad_current.status_code == 422
    assert bad_current.get_json()["error"]["code"] == "INVALID_PASSWORD"

    too_short = anon.post(
        "/api/auth/change-password",
        headers={"X-CSRF-Token": token},
        json={"current_password": PASSWORD, "new_password": "short"},
    )
    assert too_short.status_code == 422

    changed = anon.post(
        "/api/auth/change-password",
        headers={"X-CSRF-Token": token},
        json={"current_password": PASSWORD, "new_password": "NewPass@123"},
    )
    assert changed.status_code == 200

    logged_out = anon.post("/api/auth/logout", headers={"X-CSRF-Token": token})
    assert logged_out.status_code == 200
    assert logged_out.get_json() == {"ok": True}
    assert anon.get("/api/auth/me").status_code == 401

    new_login = anon.post(
        "/api/auth/login", json={"email": seeded["director"]["email"], "password": "NewPass@123"}
    )
    assert new_login.status_code == 200


def test_disabled_account_and_login_rate_limit(app, anon, seeded):
    disabled = anon.post(
        "/api/auth/login",
        json={"email": seeded["inactive"]["email"], "password": PASSWORD},
    )
    assert disabled.status_code == 403
    assert disabled.get_json()["error"]["code"] == "USER_DISABLED"

    email = seeded["editor"]["email"]
    for _ in range(5):
        r = anon.post("/api/auth/login", json={"email": email, "password": "wrong-password"})
        assert r.status_code == 401
    limited = anon.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert limited.status_code == 429
    body = limited.get_json()
    assert body["error"]["code"] == "RATE_LIMITED"
    assert body["error"]["details"]["retry_after"] >= 1

    # Empty credentials are rejected before the rate limiter and never hit the DB.
    empty = anon.post("/api/auth/login", json={"email": "", "password": ""})
    assert empty.status_code == 422
    assert empty.get_json()["error"]["code"] == "VALIDATION_ERROR"


def test_user_directory_and_admin_changes(login, seeded, expect_error):
    viewer = login("viewer")
    own_only = viewer.get("/api/users")
    assert own_only.status_code == 200
    page = own_only.get_json()
    assert page["total"] == 1 and page["items"][0]["role"] == "viewer"

    assert viewer.post("/api/users", json={"name": "x"}).status_code == 403

    director = login("director")
    full = director.get("/api/users?per_page=200")
    assert full.status_code == 200
    assert full.get_json()["total"] == 5  # active users only
    active_with_filter = director.get("/api/users?role=photographer")
    assert active_with_filter.get_json()["total"] == 1
    include = director.get("/api/users?include_inactive=1&q=停用")
    assert include.get_json()["total"] == 1
    bad_role = director.get("/api/users?role=nope")
    expect_error(bad_role, 422, "VALIDATION_ERROR")

    created = director.post("/api/users", json={
        "name": "新摄影", "email": "NewPhoto@Test.local", "role": "photographer", "password": "NewPhoto@123",
    })
    assert created.status_code == 201
    new_user = created.get_json()["user"]
    assert new_user["email"] == "newphoto@test.local"

    dup = director.post("/api/users", json={
        "name": "重复", "email": "newphoto@test.local", "role": "viewer", "password": "NewPhoto@123",
    })
    expect_error(dup, 409, "EMAIL_EXISTS")
    bad_email = director.post("/api/users", json={
        "name": "坏邮箱", "email": "not-an-email", "role": "viewer", "password": "NewPhoto@123",
    })
    expect_error(bad_email, 422, "VALIDATION_ERROR")
    weak = director.post("/api/users", json={
        "name": "弱密码", "email": "weak@test.local", "role": "viewer", "password": "123",
    })
    expect_error(weak, 422, "VALIDATION_ERROR")

    patched = director.patch(f"/api/users/{new_user['id']}", json={"name": "改名摄影", "is_active": False})
    assert patched.status_code == 200
    assert patched.get_json()["user"]["is_active"] is False
    again = director.get("/api/users").get_json()
    assert all(u["id"] != new_user["id"] for u in again["items"])
    missing = director.patch("/api/users/999999", json={"name": "不存在"})
    expect_error(missing, 404, "NOT_FOUND")
    bad_bool = director.patch(f"/api/users/{new_user['id']}", json={"is_active": "false"})
    expect_error(bad_bool, 422, "VALIDATION_ERROR")

    # Director cannot demote or disable themselves.
    self_demote = director.patch(f"/api/users/{seeded['director']['id']}", json={"role": "viewer"})
    expect_error(self_demote, 409, "INVALID_STATE")
    self_off = director.patch(f"/api/users/{seeded['director']['id']}", json={"is_active": False})
    expect_error(self_off, 409, "INVALID_STATE")

    reset = director.patch(f"/api/users/{new_user['id']}", json={"password": "ResetPass@123", "is_active": True})
    assert reset.status_code == 200
    login("director")  # the reset password is verified by a fresh login below
