"""로그인·계정 API (/api/v1/auth, /api/v1/admin/accounts, /api/v1/admin/agent-token).

신원의 유일한 출처는 current_account 다. 'Authorization: Session <토큰>' 를 읽고 절대 예외를 올리지 않는다
(쿠키는 읽지 않는다). require_login·require_user·require_admin 가 그 위에 역할 문을 세운다. 테스트는
app.dependency_overrides[current_account] 로 로그인을 흉내 낸다 (conftest 의 authorize).

가입·로그인·로그아웃은 공개, me·profile·password 는 로그인하면 누구나(대기자 포함), admin/** 은 관리자만.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.requests import HTTPConnection

from runboard_server.accounts import (
    Account,
    AccountService,
    check_affiliation,
    check_email,
    check_login_id,
    check_name,
    check_password,
    session_token,
    token_hash,
)

log = logging.getLogger(__name__)

# 경로의 계정 행 번호. 상한은 DB 정수 열의 최댓값 (admin.py 의 RowId 와 같은 규칙)
RowId = Annotated[int, Path(ge=1, le=2_147_483_647, description="계정 행 번호")]

Role = Literal["pending", "user", "admin"]


# ---------------------------------------------------------------------- 신원·문지기


def current_account(conn: HTTPConnection) -> Account | None:
    """신원의 유일한 출처. 헤더의 세션 토큰으로 계정을 찾는다. DB 없이 돌면 None. 절대 예외를 올리지 않는다."""
    service: AccountService | None = getattr(conn.app.state, "accounts", None)
    if service is None:
        return None
    token = session_token(conn.headers.get("authorization"))
    if not token:
        return None
    try:
        return service.lookup(token)
    except Exception:
        log.exception("세션 조회 실패")
        return None


# current_account 를 Annotated 로 감싸면 FastAPI 가 주입하면서 테스트의 dependency_overrides 도 먹는다
CurrentAccount = Annotated["Account | None", Depends(current_account)]


def require_login(conn: HTTPConnection, account: CurrentAccount) -> Account:
    if account is None:
        if getattr(conn.app.state, "accounts", None) is None:
            raise HTTPException(status_code=503, detail="DB 없이 실행 중이라 로그인할 수 없다")
        raise HTTPException(status_code=401, detail="로그인이 필요하다")
    return account


LoggedIn = Annotated[Account, Depends(require_login)]


def require_user(account: LoggedIn) -> Account:
    if account.role == "pending":
        raise HTTPException(status_code=403, detail="승인 대기 중인 계정이다")
    return account


def require_admin(account: LoggedIn) -> Account:
    if account.role != "admin":
        raise HTTPException(status_code=403, detail="관리자만 할 수 있다")
    return account


AdminAccount = Annotated[Account, Depends(require_admin)]


# ---------------------------------------------------------------------- 입출력 모델


class SignupIn(BaseModel):
    login_id: str
    password: str
    name: str
    affiliation: str
    email: str | None = None

    _login = field_validator("login_id")(lambda cls, v: check_login_id(v))
    _name = field_validator("name")(lambda cls, v: check_name(v))
    _aff = field_validator("affiliation")(lambda cls, v: check_affiliation(v))
    _email = field_validator("email")(lambda cls, v: check_email(v))
    _pw = field_validator("password")(lambda cls, v: check_password(v))

    @model_validator(mode="after")
    def _pw_not_login(self) -> SignupIn:
        if self.password == self.login_id:
            raise ValueError("비밀번호가 아이디와 같다")
        return self


class LoginIn(BaseModel):
    # 규칙(32자)보다 넉넉히 받는다. 규칙에 맞지 않으면 모르는 아이디처럼 401, 이보다 길면 422 다
    login_id: str = Field(max_length=256)
    password: str

    @field_validator("login_id")
    @classmethod
    def _lower(cls, value: str) -> str:
        return value.strip().lower()


class ProfileIn(BaseModel):
    name: str
    affiliation: str
    email: str | None = None

    _name = field_validator("name")(lambda cls, v: check_name(v))
    _aff = field_validator("affiliation")(lambda cls, v: check_affiliation(v))
    _email = field_validator("email")(lambda cls, v: check_email(v))


class PasswordChangeIn(BaseModel):
    current_password: str
    new_password: str

    _pw = field_validator("new_password")(lambda cls, v: check_password(v))


class PasswordResetIn(BaseModel):
    new_password: str

    _pw = field_validator("new_password")(lambda cls, v: check_password(v))


class AccountPatch(BaseModel):
    """있는 필드만 바꾼다 (exclude_unset). email 을 null 로 보내면 비운다."""

    role: Role | None = None
    name: str | None = None
    affiliation: str | None = None
    email: str | None = None

    @field_validator("role")
    @classmethod
    def _role(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("역할을 고른다")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("이름을 적는다")
        return check_name(value)

    @field_validator("affiliation")
    @classmethod
    def _aff(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("소속을 적는다")
        return check_affiliation(value)

    _email = field_validator("email")(lambda cls, v: check_email(v))


class AccountOut(BaseModel):
    id: int
    login_id: str
    name: str
    affiliation: str
    email: str | None
    role: Role
    created_ts: float
    approved_ts: float | None
    approved_by: str | None
    last_login_ts: float | None


class MeOut(AccountOut):
    pending_count: int | None = Field(
        default=None, description="대기 중인 가입 신청 수. 관리자에게만 숫자, 아니면 null"
    )


class LoginOut(BaseModel):
    account: AccountOut
    token: str


# ---------------------------------------------------------------------- 도우미


def _service(request: Request) -> AccountService:
    service: AccountService | None = getattr(request.app.state, "accounts", None)
    if service is None:
        raise HTTPException(status_code=503, detail="DB 없이 실행 중이라 로그인할 수 없다")
    return service


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _ua(request: Request) -> str | None:
    return request.headers.get("user-agent")


def _out(account: Account) -> AccountOut:
    return AccountOut(**dataclasses.asdict(account))


def _me(service: AccountService, account: Account) -> MeOut:
    pending = service.count_pending() if account.role == "admin" else None
    return MeOut(**dataclasses.asdict(account), pending_count=pending)


def _check_new_password(value: str, login_id: str) -> None:
    """새 비밀번호의 아이디-일치 검사. 길이는 모델이 이미 봤다."""
    try:
        check_password(value, login_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


# ---------------------------------------------------------------------- 공개·로그인 라우터

auth_router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@auth_router.post("/signup", response_model=LoginOut, status_code=201)
def signup(body: SignupIn, request: Request) -> LoginOut:
    service = _service(request)
    account, token = service.signup(
        login_id=body.login_id,
        password=body.password,
        name=body.name,
        affiliation=body.affiliation,
        email=body.email,
        ip=_ip(request),
        user_agent=_ua(request),
    )
    return LoginOut(account=_out(account), token=token)


@auth_router.post("/login", response_model=LoginOut)
def login(body: LoginIn, request: Request) -> LoginOut:
    service = _service(request)
    account, token = service.login(
        login_id=body.login_id,
        password=body.password,
        ip=_ip(request),
        user_agent=_ua(request),
    )
    return LoginOut(account=_out(account), token=token)


@auth_router.post("/logout", status_code=204, response_class=Response)
def logout(request: Request) -> Response:
    """제시한 세션을 지운다. 세션이 없어도 204. DB 없이 돌아도 204."""
    service: AccountService | None = getattr(request.app.state, "accounts", None)
    if service is not None:
        service.logout(session_token(request.headers.get("authorization")))
    return Response(status_code=204)


@auth_router.get("/me", response_model=MeOut)
def me(request: Request, account: LoggedIn) -> MeOut:
    return _me(_service(request), account)


@auth_router.put("/me", response_model=MeOut)
def update_me(body: ProfileIn, request: Request, account: LoggedIn) -> MeOut:
    service = _service(request)
    updated = service.update_profile(
        account.id, name=body.name, affiliation=body.affiliation, email=body.email
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="계정이 없다")
    return _me(service, updated)


@auth_router.put("/me/password", status_code=204, response_class=Response)
def change_my_password(body: PasswordChangeIn, request: Request, account: LoggedIn) -> Response:
    """현재 비밀번호가 맞아야 한다 (틀리면 422, 401 이 아니다). 바꾸면 이 계정의 다른 세션을 지운다."""
    service = _service(request)
    _check_new_password(body.new_password, account.login_id)
    token = session_token(request.headers.get("authorization"))
    service.change_password(
        account.id,
        keep_token_hash=token_hash(token),
        current_password=body.current_password,
        new_password=body.new_password,
        ip=_ip(request),
    )
    return Response(status_code=204)


# ---------------------------------------------------------------------- 관리자 라우터

admin_router = APIRouter(
    prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)]
)


@admin_router.get("/accounts", response_model=list[AccountOut])
def list_accounts(request: Request) -> list[AccountOut]:
    """대기자가 먼저, 그다음 가입 순."""
    return [_out(a) for a in _service(request).admin_list()]


@admin_router.patch("/accounts/{account_id}", response_model=AccountOut)
def patch_account(
    account_id: RowId,
    body: AccountPatch,
    request: Request,
    admin: AdminAccount,
) -> AccountOut:
    changes = body.model_dump(exclude_unset=True)
    account = _service(request).admin_patch(account_id, changes, actor_login=admin.login_id)
    if account is None:
        raise HTTPException(status_code=404, detail="계정이 없다")
    return _out(account)


@admin_router.put("/accounts/{account_id}/password", status_code=204, response_class=Response)
def reset_account_password(account_id: RowId, body: PasswordResetIn, request: Request) -> Response:
    """그 계정의 비밀번호를 재설정하고 세션을 모두 지운다."""
    service = _service(request)
    target = service.admin_get(account_id)
    if target is None:
        raise HTTPException(status_code=404, detail="계정이 없다")
    _check_new_password(body.new_password, target.login_id)
    service.admin_reset_password(account_id, body.new_password)
    return Response(status_code=204)


@admin_router.delete("/accounts/{account_id}", status_code=204, response_class=Response)
def delete_account(account_id: RowId, request: Request, admin: AdminAccount) -> Response:
    if account_id == admin.id:
        raise HTTPException(status_code=409, detail="자기 계정은 지울 수 없다")
    if not _service(request).admin_delete(account_id):
        raise HTTPException(status_code=404, detail="계정이 없다")
    return Response(status_code=204)


@admin_router.get("/agent-token")
def agent_token(request: Request) -> dict:
    """에이전트 등록 토큰. 메뉴얼의 설치 명령에 넣으려고 관리자에게만 준다."""
    return {"token": request.app.state.config.auth.shared_token}
