"""fms.db 사용자 계정과 bcrypt 비밀번호 관리."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import bcrypt

from fms_server.appdb import AppDb, iso

USER_ROLES = ("ADMIN", "OPERATOR", "TRAINER")
_PASSWORD_MIN_LENGTH = 8
_BCRYPT_MAX_BYTES = 72
_LOGIN_ATTEMPT_LIMIT = 5
_LOGIN_LOCKOUT = timedelta(minutes=5)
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


class InvalidCredentials(UserStoreError):
    pass


class AccountLocked(UserStoreError):
    pass


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> float:
    """fms.db 시각 컬럼은 UTC epoch 초 (INF-01, appdb.now() 와 같은 단위)."""
    return value.timestamp()


def _parse_timestamp(value) -> datetime:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    parsed = datetime.fromisoformat(value)   # v1 시절 ISO 문자열이 남아 있을 때
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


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
        for key in ("locked_until", "last_login_at", "created_at", "updated_at"):   # DB epoch → API ISO
            if key in user and isinstance(user[key], (int, float)):
                user[key] = iso(user[key])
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

    def authenticate(self, login_id: str, password: str) -> dict:
        if not isinstance(login_id, str) or not isinstance(password, str):
            raise InvalidCredentials("아이디 또는 비밀번호가 올바르지 않다")

        login_id = login_id.strip()
        if not login_id:
            raise InvalidCredentials("아이디 또는 비밀번호가 올바르지 않다")

        outcome = None
        account = None
        with self._db.transaction() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS}, password_hash FROM user WHERE login_id = ?",
                (login_id,),
            ).fetchone()
            if row is None or not row["is_active"]:
                outcome = "invalid"
            else:
                now = _utc_now()
                locked_until = (
                    _parse_timestamp(row["locked_until"]) if row["locked_until"] else None
                )
                if locked_until is not None and now < locked_until:
                    outcome = "locked"
                else:
                    fail_count = 0 if locked_until is not None else row["fail_count"]
                    try:
                        encoded_password = password.encode("utf-8")
                    except UnicodeEncodeError:
                        encoded_password = b""
                        password_encodable = False
                    else:
                        password_encodable = len(encoded_password) <= _BCRYPT_MAX_BYTES
                    valid = password_encodable and bcrypt.checkpw(
                        encoded_password, row["password_hash"].encode("ascii")
                    )
                    if not valid:
                        fail_count += 1
                        new_lock = (
                            _timestamp(now + _LOGIN_LOCKOUT)
                            if fail_count >= _LOGIN_ATTEMPT_LIMIT
                            else None
                        )
                        conn.execute(
                            "UPDATE user SET fail_count = ?, locked_until = ?, "
                            "updated_at = ? WHERE user_id = ?",
                            (fail_count, new_lock, _timestamp(now), row["user_id"]),
                        )
                        outcome = "locked" if new_lock else "invalid"
                    else:
                        conn.execute(
                            "UPDATE user SET fail_count = 0, locked_until = NULL, "
                            "last_login_at = ?, updated_at = ? WHERE user_id = ?",
                            (_timestamp(now), _timestamp(now), row["user_id"]),
                        )
                        account = conn.execute(
                            f"SELECT {_USER_COLUMNS} FROM user WHERE user_id = ?",
                            (row["user_id"],),
                        ).fetchone()

        if outcome == "locked":
            raise AccountLocked("계정이 잠겨 있다. 잠시 후 다시 시도해라")
        if outcome == "invalid":
            raise InvalidCredentials("아이디 또는 비밀번호가 올바르지 않다")
        if account is None:
            raise RuntimeError("로그인 성공 계정을 조회하지 못했다")
        return self._public(account)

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
                    f"UPDATE user SET {assignments} "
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
                "UPDATE user SET password_hash = ?, fail_count = 0, locked_until = NULL "
                "WHERE user_id = ?",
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
