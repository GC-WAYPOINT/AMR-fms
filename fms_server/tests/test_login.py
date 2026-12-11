from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from fms_server.appdb import AppDb
from fms_server.auth import ACCESS_TOKEN_TTL_SECONDS, AuthStore
from fms_server.main import app


@pytest.fixture
def login_api(tmp_path):
    with TestClient(app) as client:
        db = AppDb(tmp_path / "data")
        auth_store = AuthStore(tmp_path / "keys")
        admin_key = auth_store.create("test-admin", "admin", "test-admin-api-key-0123456789")
        app.state.db = db
        app.state.auth = auth_store
        app.state.settings = dataclasses.replace(app.state.settings, auth=True)
        try:
            yield client, {"Authorization": f"Bearer {admin_key}"}, db, tmp_path / "keys"
        finally:
            db.close()


def _create_user(client, admin_headers, login_id, role, password="valid-password-123"):
    response = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={"login_id": login_id, "password": password, "name": login_id, "role": role},
    )
    assert response.status_code == 201
    return response.json()


def _login(client, login_id, password):
    return client.post(
        "/api/v1/auth/login",
        json={"login_id": login_id, "password": password},
    )


def test_login_issues_access_token_and_authenticates_user(login_api):
    client, admin_headers, _, keys_root = login_api
    _create_user(client, admin_headers, "first-admin", "ADMIN")
    operator = _create_user(client, admin_headers, "operator-one", "OPERATOR")

    response = _login(client, operator["login_id"], "valid-password-123")

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == ACCESS_TOKEN_TTL_SECONDS == 8 * 60 * 60
    assert body["user"] == {
        "user_id": operator["user_id"],
        "login_id": "operator-one",
        "name": "operator-one",
        "role": "OPERATOR",
    }
    token_headers = {"Authorization": f"Bearer {body['access_token']}"}
    assert client.get("/api/v1/robots", headers=token_headers).status_code == 200
    assert AuthStore(keys_root).verify(body["access_token"]) == {"user_id": operator["user_id"]}


def test_login_access_token_expires_after_eight_hours(login_api, monkeypatch):
    client, admin_headers, _, _ = login_api
    admin = _create_user(client, admin_headers, "first-admin", "ADMIN")
    current_time = [1_800_000_000]
    monkeypatch.setattr("fms_server.auth._now_epoch", lambda: current_time[0])

    response = _login(client, admin["login_id"], "valid-password-123")
    token_headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    assert client.get("/api/v1/users", headers=token_headers).status_code == 200

    current_time[0] += ACCESS_TOKEN_TTL_SECONDS
    assert client.get("/api/v1/users", headers=token_headers).status_code == 401


def test_login_locks_after_five_failures_and_allows_retry_after_five_minutes(
    login_api, monkeypatch
):
    client, admin_headers, db, _ = login_api
    admin = _create_user(client, admin_headers, "first-admin", "ADMIN")
    now = [datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr("fms_server.users._utc_now", lambda: now[0])
    monkeypatch.setattr("fms_server.auth._now_epoch", lambda: int(now[0].timestamp()))

    for _ in range(4):
        assert _login(client, admin["login_id"], "incorrect-password").status_code == 401
    # 잠금도 같은 401 응답이다 (계정 열거 방지) — 잠긴 동안은 맞는 비밀번호도 거절
    assert _login(client, admin["login_id"], "incorrect-password").status_code == 401
    assert _login(client, admin["login_id"], "valid-password-123").status_code == 401

    stored = db.query(
        "SELECT fail_count, locked_until FROM user WHERE user_id = ?", (admin["user_id"],)
    )[0]
    assert stored["fail_count"] == 5
    assert isinstance(stored["locked_until"], float)                       # DB 는 epoch 초 (INF-01)
    assert datetime.fromtimestamp(stored["locked_until"], timezone.utc) == now[0] + timedelta(minutes=5)

    now[0] += timedelta(minutes=5)
    retry = _login(client, admin["login_id"], "valid-password-123")
    assert retry.status_code == 200
    stored = db.query(
        "SELECT fail_count, locked_until, last_login_at FROM user WHERE user_id = ?",
        (admin["user_id"],),
    )[0]
    assert stored["fail_count"] == 0
    assert stored["locked_until"] is None
    assert stored["last_login_at"] is not None


def test_login_requires_authentication_to_be_enabled(login_api):
    client, _, _, _ = login_api
    app.state.settings = dataclasses.replace(app.state.settings, auth=False)

    response = _login(client, "unknown", "incorrect-password")

    assert response.status_code == 503


def test_logout_revokes_only_that_token(login_api):
    """FR-U-02 / API-002: 로그아웃하면 그 토큰만 폐기되고 같은 토큰은 401, 다른 세션과 API 키는 그대로다."""
    client, admin_headers, _, _ = login_api
    _create_user(client, admin_headers, "first-admin", "ADMIN")
    _create_user(client, admin_headers, "operator-one", "OPERATOR")
    first = _login(client, "operator-one", "valid-password-123").json()["access_token"]
    second = _login(client, "operator-one", "valid-password-123").json()["access_token"]
    headers = {"Authorization": f"Bearer {first}"}
    assert client.get("/api/v1/sites", headers=headers).status_code == 200
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/v1/sites", headers=headers).status_code == 401
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 401
    assert client.get("/api/v1/sites", headers={"Authorization": f"Bearer {second}"}).status_code == 200
    assert client.post("/api/v1/auth/logout", headers=admin_headers).status_code == 204   # API 키는 지우지 않는다
    assert client.get("/api/v1/sites", headers=admin_headers).status_code == 200
    assert client.post("/api/v1/auth/logout").status_code == 401
