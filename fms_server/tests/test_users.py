from __future__ import annotations

import dataclasses

import bcrypt
import pytest
from fastapi.testclient import TestClient

from fms_server.appdb import AppDb
from fms_server.auth import AuthStore
from fms_server.main import app


@pytest.fixture
def users_api(tmp_path):
    with TestClient(app) as client:
        db = AppDb(tmp_path / "data")
        key_store = AuthStore(tmp_path / "keys")
        headers = {}
        for role in ("admin", "operator"):
            key = key_store.create(role, role, f"{role}-api-key-for-tests-012345")
            headers[role] = {"Authorization": f"Bearer {key}"}
        app.state.db = db
        app.state.auth = key_store
        app.state.settings = dataclasses.replace(app.state.settings, auth=True)
        try:
            yield client, headers, db
        finally:
            db.close()


def _create(client, headers, login_id, role, password="initial-password-123"):
    return client.post(
        "/api/v1/users",
        headers=headers,
        json={"login_id": login_id, "password": password, "name": login_id, "role": role},
    )


def test_first_admin_is_created_through_admin_key_and_password_is_hashed(users_api):
    client, headers, db = users_api

    assert _create(client, headers["admin"], "first-op", "OPERATOR").status_code == 409
    assert _create(client, headers["admin"], "bad-role", "ROOT").status_code == 422
    response = _create(client, headers["admin"], "first-admin", "ADMIN")
    assert response.status_code == 201
    user = response.json()
    assert user["role"] == "ADMIN"
    assert "password" not in user and "password_hash" not in user

    password_hash = db.query(
        "SELECT password_hash FROM user WHERE user_id = ?", (user["user_id"],)
    )[0]["password_hash"]
    assert password_hash.startswith("$2b$12$")
    assert bcrypt.checkpw(b"initial-password-123", password_hash.encode("ascii"))

    listing = client.get("/api/v1/users", headers=headers["admin"]).json()["users"]
    assert len(listing) == 1
    assert "password_hash" not in listing[0]


def test_admin_can_crud_accounts_and_reset_password(users_api):
    client, headers, db = users_api
    admin = _create(client, headers["admin"], "admin-one", "ADMIN").json()
    operator_response = _create(client, headers["admin"], "operator-one", "OPERATOR")
    assert operator_response.status_code == 201
    operator = operator_response.json()

    assert client.get(
        f"/api/v1/users/{operator['user_id']}", headers=headers["admin"]
    ).json()["role"] == "OPERATOR"

    updated = client.patch(
        f"/api/v1/users/{operator['user_id']}",
        headers=headers["admin"],
        json={"login_id": "trainer-one", "name": "교육 담당", "role": "TRAINER", "is_active": False},
    )
    assert updated.status_code == 200
    assert updated.json()["login_id"] == "trainer-one"
    assert updated.json()["role"] == "TRAINER"
    assert updated.json()["is_active"] is False

    with db.transaction() as conn:
        conn.execute(
            "UPDATE user SET fail_count = 5, locked_until = '2099-01-01' WHERE user_id = ?",
            (operator["user_id"],),
        )
    reset = client.post(
        f"/api/v1/users/{operator['user_id']}/password",
        headers=headers["admin"],
        json={"password": "replacement-password-456"},
    )
    assert reset.status_code == 200
    account = client.get(
        f"/api/v1/users/{operator['user_id']}", headers=headers["admin"]
    ).json()
    assert "password_hash" not in account
    stored_hash = db.query(
        "SELECT password_hash, fail_count, locked_until FROM user WHERE user_id = ?",
        (operator["user_id"],),
    )[0]
    assert bcrypt.checkpw(b"replacement-password-456", stored_hash["password_hash"].encode("ascii"))
    assert stored_hash["fail_count"] == 0 and stored_hash["locked_until"] is None

    deleted = client.delete(
        f"/api/v1/users/{operator['user_id']}", headers=headers["admin"]
    )
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": operator["user_id"]}
    assert client.get(
        f"/api/v1/users/{operator['user_id']}", headers=headers["admin"]
    ).status_code == 404
    assert client.get(f"/api/v1/users/{admin['user_id']}", headers=headers["admin"]).status_code == 200


def test_last_active_admin_cannot_be_downgraded_disabled_or_deleted(users_api):
    client, headers, _ = users_api
    first = _create(client, headers["admin"], "admin-one", "ADMIN").json()
    first_url = f"/api/v1/users/{first['user_id']}"

    assert client.patch(first_url, headers=headers["admin"], json={"role": "OPERATOR"}).status_code == 409
    assert client.patch(first_url, headers=headers["admin"], json={"is_active": False}).status_code == 409
    assert client.delete(first_url, headers=headers["admin"]).status_code == 409

    second = _create(client, headers["admin"], "admin-two", "ADMIN").json()
    assert client.patch(first_url, headers=headers["admin"], json={"role": "OPERATOR"}).status_code == 200
    second_url = f"/api/v1/users/{second['user_id']}"
    assert client.patch(second_url, headers=headers["admin"], json={"is_active": False}).status_code == 409
    assert client.delete(second_url, headers=headers["admin"]).status_code == 409


def test_non_admin_cannot_manage_users_and_disabled_auth_does_not_expose_api(users_api):
    client, headers, _ = users_api
    assert client.get("/api/v1/users").status_code == 401
    assert client.get("/api/v1/users", headers=headers["operator"]).status_code == 403

    app.state.settings = dataclasses.replace(app.state.settings, auth=False)
    assert client.get("/api/v1/users").status_code == 503


def test_delete_preserves_accounts_referenced_by_business_records(users_api):
    client, headers, db = users_api
    _create(client, headers["admin"], "admin-one", "ADMIN")
    operator = _create(client, headers["admin"], "operator-one", "OPERATOR").json()

    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO experiment_scenario "
            "(name, map_id, cond, robot_count, duration_sec, seeds, yaml_text, yaml_sha256, created_by) "
            "VALUES ('scenario', 'map', 'DATA', 1, 1, '[]', '{}', 'hash', ?)",
            (operator["user_id"],),
        )

    response = client.delete(
        f"/api/v1/users/{operator['user_id']}", headers=headers["admin"]
    )
    assert response.status_code == 409
    assert "비활성화" in response.json()["detail"]
    assert client.get(
        f"/api/v1/users/{operator['user_id']}", headers=headers["admin"]
    ).status_code == 200


@pytest.mark.parametrize(
    "password",
    ["short", "x" * 73, "🙂" * 19],
)
def test_password_limits_are_rejected_without_echoing_password(users_api, password):
    client, headers, _ = users_api
    response = _create(client, headers["admin"], "first-admin", "ADMIN", password=password)
    assert response.status_code == 422
    assert password not in response.text


def test_user_times_epoch_in_db_iso_in_api(tmp_path):
    """INF-01: fms.db 시각은 epoch 초(REAL), API 응답은 ISO 8601 UTC."""
    from fms_server.users import UserStore

    db = AppDb(tmp_path)
    try:
        store = UserStore(db)
        user = store.create("epoch-user", "valid-password-123", "시각", "ADMIN")
        store.update(user["user_id"], {"name": "시각2"})
        row = db.query("SELECT created_at, updated_at FROM user WHERE user_id = ?", (user["user_id"],))[0]
        assert isinstance(row["created_at"], float) and isinstance(row["updated_at"], float)
        got = store.get(user["user_id"])
        assert got["created_at"].endswith("+00:00") and got["updated_at"].endswith("+00:00")
    finally:
        db.close()
