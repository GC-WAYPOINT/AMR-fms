"""로그인과 API 키 관리.

    POST   /api/v1/auth/login           {login_id, password} -> 8시간 access token
    POST   /api/v1/auth/logout          로그인 토큰 폐기 -> 204 (FR-U-02, API-002)
    GET    /api/v1/auth/me              인증 사용 여부와 내 역할
    GET    /api/v1/auth/keys            API 키 목록 (admin)
    POST   /api/v1/auth/keys            {name, role} -> API 키 원문은 응답에서만 표시 (admin)
    DELETE /api/v1/auth/keys/{name}     API 키 삭제 (admin)
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, SecretStr

from fms_server.api.events import record
from fms_server.auth import ACCESS_TOKEN_TTL_SECONDS, AuthError, _token, resolve_identity
from fms_server.users import AccountLocked, InvalidCredentials, UserStore

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login_id: str
    password: SecretStr


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    role: str = "viewer"


@router.post("/login")
def login(body: LoginIn, request: Request):
    if not getattr(request.app.state.settings, "auth", False):
        raise HTTPException(503, "로그인 API를 쓰려면 FMS_AUTH=1 이어야 한다")
    try:
        user = UserStore(request.app.state.db).authenticate(
            body.login_id, body.password.get_secret_value()
        )
    except AccountLocked as exc:
        raise HTTPException(status.HTTP_423_LOCKED, str(exc)) from None
    except InvalidCredentials as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    access_token = request.app.state.auth.issue_access_token(user["user_id"])
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_TTL_SECONDS,
        "user": {
            "user_id": user["user_id"],
            "login_id": user["login_id"],
            "name": user["name"],
            "role": user["role"],
        },
    }


@router.post("/logout", status_code=204)
def logout(request: Request):
    """자기 로그인 토큰을 폐기한다. 이후 같은 토큰은 401. API 키로 부르면 아무것도 지우지 않는다."""
    if not getattr(request.app.state.settings, "auth", False):
        return Response(status_code=204)
    if request.app.state.auth.revoke_access_token(_token(request)):
        record(request, "auth.logout")
    return Response(status_code=204)


@router.get("/me")
def me(request: Request):
    enabled = bool(getattr(request.app.state.settings, "auth", False))
    identity = resolve_identity(request) if enabled else None
    return {"enabled": enabled, "name": identity["name"] if identity else None,
            "role": identity["role"] if identity else (None if enabled else "admin")}


@router.get("/keys")
def list_keys(request: Request):
    return {"keys": request.app.state.auth.list()}


@router.post("/keys")
def create_key(body: KeyIn, request: Request):
    try:
        key = request.app.state.auth.create(body.name, body.role)
    except AuthError as exc:
        raise HTTPException(422, str(exc)) from None
    record(request, "auth.key_created", name=body.name, role=body.role)
    return {"name": body.name.strip(), "role": body.role, "key": key}


@router.delete("/keys/{name}")
def delete_key(name: str, request: Request):
    try:
        request.app.state.auth.delete(name)
    except AuthError as exc:
        raise HTTPException(422, str(exc)) from None
    record(request, "auth.key_deleted", name=name)
    return {"deleted": name}
