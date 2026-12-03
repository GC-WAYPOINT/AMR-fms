"""관리자용 사용자 계정 관리."""
from __future__ import annotations

from typing import Literal, NoReturn

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, SecretStr

from fms_server.users import (
    UserConflict,
    UserNotFound,
    UserStore,
    UserStoreError,
)

router = APIRouter(prefix="/api/v1/users", tags=["users"])
UserRole = Literal["ADMIN", "OPERATOR", "TRAINER"]


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login_id: str
    password: SecretStr
    name: str
    role: UserRole
    is_active: bool = True


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login_id: str | None = None
    name: str | None = None
    role: UserRole | None = None
    is_active: bool | None = None


class PasswordReset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: SecretStr


def _raise_store_error(exc: UserStoreError) -> NoReturn:
    if isinstance(exc, UserNotFound):
        code = status.HTTP_404_NOT_FOUND
    elif isinstance(exc, UserConflict):
        code = status.HTTP_409_CONFLICT
    else:
        code = 422
    raise HTTPException(code, str(exc)) from None


@router.get("")
def list_users(request: Request):
    return {"users": UserStore(request.app.state.db).list()}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreate, request: Request):
    try:
        return UserStore(request.app.state.db).create(
            body.login_id, body.password.get_secret_value(), body.name, body.role, body.is_active
        )
    except UserStoreError as exc:
        _raise_store_error(exc)


@router.get("/{user_id}")
def get_user(user_id: int, request: Request):
    try:
        return UserStore(request.app.state.db).get(user_id)
    except UserStoreError as exc:
        _raise_store_error(exc)


@router.patch("/{user_id}")
def update_user(user_id: int, body: UserUpdate, request: Request):
    try:
        return UserStore(request.app.state.db).update(
            user_id, body.model_dump(exclude_unset=True)
        )
    except UserStoreError as exc:
        _raise_store_error(exc)


@router.post("/{user_id}/password")
def reset_user_password(user_id: int, body: PasswordReset, request: Request):
    try:
        UserStore(request.app.state.db).reset_password(
            user_id, body.password.get_secret_value()
        )
    except UserStoreError as exc:
        _raise_store_error(exc)
    return {"password_reset": user_id}


@router.delete("/{user_id}")
def delete_user(user_id: int, request: Request):
    try:
        UserStore(request.app.state.db).delete(user_id)
    except UserStoreError as exc:
        _raise_store_error(exc)
    return {"deleted": user_id}
