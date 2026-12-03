"""fms.db 사용자 계정과 bcrypt 비밀번호 관리."""
from __future__ import annotations

import sqlite3

import bcrypt

from fms_server.appdb import AppDb

USER_ROLES = ("ADMIN", "OPERATOR", "TRAINER")
_PASSWORD_MIN_LENGTH = 8
_BCRYPT_MAX_BYTES = 72
_USER_COLUMNS = (
    "user_id, login_id, name, role, is_active, fail_count, "
    "locked_until, last_login_at, created_at, updated_at"
)


class UserStoreError(ValueError):
    pass


class UserNotFound(UserStoreError):
    pass


class UserConflict(UserStoreError):
    pass


class LastAdminConflict(UserConflict):
    pass


class UserStore:
    def __init__(self, db: AppDb) -> None:
        self._db = db

    @staticmethod
    def _login_id(value: str) -> str:
        if not isinstance(value, str):
            raise UserStoreError("로그인 ID는 문자열이어야 한다")
        value = value.strip()
        if not value or len(value) > 64:
            raise UserStoreError("로그인 ID는 1~64자여야 한다")
        return value

    @staticmethod
    def _name(value: str) -> str:
        if not isinstance(value, str):
            raise UserStoreError("이름은 문자열이어야 한다")
        value = value.strip()
        if not value or len(value) > 64:
            raise UserStoreError("이름은 1~64자여야 한다")
        return value

    @staticmethod
    def _role(value: str) -> str:
        if not isinstance(value, str):
            raise UserStoreError("역할은 문자열이어야 한다")
        if value not in USER_ROLES:
            raise UserStoreError(f"역할은 {', '.join(USER_ROLES)} 중 하나여야 한다")
        return value

    @staticmethod
    def _password_hash(password: str) -> str:
        if not isinstance(password, str):
            raise UserStoreError("비밀번호는 문자열이어야 한다")
        try:
            encoded = password.encode("utf-8")
        except UnicodeEncodeError:
            raise UserStoreError("비밀번호에 사용할 수 없는 문자가 있다") from None
        if len(password) < _PASSWORD_MIN_LENGTH:
            raise UserStoreError(f"비밀번호는 {_PASSWORD_MIN_LENGTH}자 이상이어야 한다")
        if b"\x00" in encoded:
            raise UserStoreError("비밀번호에 사용할 수 없는 문자가 있다")
        if len(encoded) > _BCRYPT_MAX_BYTES:
            raise UserStoreError("bcrypt 비밀번호는 UTF-8 인코딩 기준 72바이트 이하여야 한다")
        return bcrypt.hashpw(encoded, bcrypt.gensalt(rounds=12)).decode("ascii")

    @staticmethod
    def _public(row: sqlite3.Row) -> dict:
        user = dict(row)
        user["is_active"] = bool(user["is_active"])
        return user

    @staticmethod
    def _active_admin_count(conn: sqlite3.Connection) -> int:
        return conn.execute(
            "SELECT count(*) FROM user WHERE role = 'ADMIN' AND is_active = 1"
        ).fetchone()[0]

    def list(self) -> list[dict]:
        rows = self._db.query(f"SELECT {_USER_COLUMNS} FROM user ORDER BY user_id")
        return [self._public(row) for row in rows]

    def get(self, user_id: int) -> dict:
        rows = self._db.query(
            f"SELECT {_USER_COLUMNS} FROM user WHERE user_id = ?", (user_id,)
        )
        if not rows:
            raise UserNotFound(f"사용자 {user_id}를 찾을 수 없다")
        return self._public(rows[0])

    def create(
        self, login_id: str, password: str, name: str, role: str, is_active: bool = True
    ) -> dict:
        login_id = self._login_id(login_id)
        name = self._name(name)
        role = self._role(role)
        password_hash = self._password_hash(password)
        with self._db.transaction() as conn:
            if self._active_admin_count(conn) == 0 and not (role == "ADMIN" and is_active):
                raise LastAdminConflict("첫 사용자 계정은 활성 ADMIN이어야 한다")
            try:
                cursor = conn.execute(
                    "INSERT INTO user (login_id, password_hash, name, role, is_active) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (login_id, password_hash, name, role, int(is_active)),
                )
            except sqlite3.IntegrityError as exc:
                if getattr(exc, "sqlite_errorname", "") == "SQLITE_CONSTRAINT_UNIQUE":
                    raise UserConflict(f"로그인 ID {login_id!r}가 이미 있다") from exc
                raise
            row = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM user WHERE user_id = ?", (cursor.lastrowid,)
            ).fetchone()
            return self._public(row)

    def update(self, user_id: int, changes: dict) -> dict:
        if not changes:
            raise UserStoreError("수정할 항목이 없다")
        values = {}
        for field, value in changes.items():
            if field == "login_id":
                values[field] = self._login_id(value)
            elif field == "name":
                values[field] = self._name(value)
            elif field == "role":
                values[field] = self._role(value)
            elif field == "is_active":
                if not isinstance(value, bool):
                    raise UserStoreError("is_active는 true 또는 false여야 한다")
                values[field] = int(value)
            else:
                raise UserStoreError(f"수정할 수 없는 항목: {field}")

        with self._db.transaction() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM user WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                raise UserNotFound(f"사용자 {user_id}를 찾을 수 없다")
            was_active_admin = row["role"] == "ADMIN" and bool(row["is_active"])
            will_be_active_admin = (
                values.get("role", row["role"]) == "ADMIN"
                and values.get("is_active", bool(row["is_active"]))
            )
            next_admin_count = (
                self._active_admin_count(conn)
                - int(was_active_admin)
                + int(will_be_active_admin)
            )
            if next_admin_count < 1:
                raise LastAdminConflict("활성 ADMIN 계정은 최소 한 명 유지해야 한다")

            assignments = ", ".join(f"{field} = ?" for field in values)
            params = [*values.values(), user_id]
            try:
                conn.execute(
                    f"UPDATE user SET {assignments}, "
                    "updated_at = strftime('%Y-%m-%d %H:%M:%f','now') "
                    "WHERE user_id = ?",
                    params,
                )
            except sqlite3.IntegrityError as exc:
                if getattr(exc, "sqlite_errorname", "") == "SQLITE_CONSTRAINT_UNIQUE":
                    raise UserConflict("로그인 ID가 이미 있다") from exc
                raise
            updated = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM user WHERE user_id = ?", (user_id,)
            ).fetchone()
            return self._public(updated)

    def reset_password(self, user_id: int, password: str) -> None:
        password_hash = self._password_hash(password)
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE user SET password_hash = ?, fail_count = 0, locked_until = NULL, "
                "updated_at = strftime('%Y-%m-%d %H:%M:%f','now') WHERE user_id = ?",
                (password_hash, user_id),
            )
            if cursor.rowcount == 0:
                raise UserNotFound(f"사용자 {user_id}를 찾을 수 없다")

    def delete(self, user_id: int) -> None:
        with self._db.transaction() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS} FROM user WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                raise UserNotFound(f"사용자 {user_id}를 찾을 수 없다")
            if row["role"] == "ADMIN" and row["is_active"] and self._active_admin_count(conn) <= 1:
                raise LastAdminConflict("활성 ADMIN 계정은 최소 한 명 유지해야 한다")
            try:
                conn.execute("DELETE FROM user WHERE user_id = ?", (user_id,))
            except sqlite3.IntegrityError as exc:
                if getattr(exc, "sqlite_errorname", "") == "SQLITE_CONSTRAINT_FOREIGNKEY":
                    raise UserConflict(
                        "업무 기록이 참조하는 사용자는 삭제할 수 없다. 계정을 비활성화해라"
                    ) from exc
                raise
