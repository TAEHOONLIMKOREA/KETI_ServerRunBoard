"""관리 API (/api/v1/admin). 웹 관리 화면(/admin)과 runboard-server nodes 명령(cli.py)이 쓴다.

사용자·공용 서비스는 DB 에 쓰고 다시 읽어 엔진에 넣는다. DB 가 원본이고 엔진은 그 사본으로 판정한다.
공지도 DB 에 쓰고 다시 읽지만 판정과 무관하므로 등록 정보와 따로 넣는다 (작업을 다시 판정하지 않는다).
노드는 이미 DB 에 있으므로 목록, 화면 이름 변경과 삭제만 한다. GPU 노드와 스토리지 노드를 함께 다루고
식별자가 두 종류에서 겹칠 수 있어 ?kind=gpu|storage 로 가린다.
노드의 터미널 접속 정보(ssh_targets)도 여기서 고친다: SSH 주소·포트, 호스트 키 등록·초기화.
스토리지 노드의 감시 대상 컨테이너(storage_watched_containers)도 DB 에 쓰고 스토리지 엔진의 사본을 바꾼다.
서버별 권한(그룹·구성원·그룹의 서버)도 DB 에 쓰고 다시 읽어 권한 사본(access.py)에 넣는다. 사용자에 로그인 계정을
잇는 것도 여기다. router 전체에 require_admin 을 걸어 관리자만 쓴다 (계정 API 는 api/accounts.py).
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from runboard_server.access import AccessControl, GroupEntry, GroupNode
from runboard_server.api.accounts import AdminAccount, reload_access, require_admin
from runboard_server.errors import Conflict
from runboard_server.notices import NoticeEntry, NoticeFields
from runboard_server.registry import (
    Registry,
    ServiceEntry,
    ServiceFields,
    Text,
    UserEntry,
    UserFields,
    check_chars,
)
from runboard_server.terminal.ssh import FetchError, fetch_host_key
from runboard_server.terminal.target import SshTarget, node_host, parse_ip, port_of
from runboard_server.views import NodeBrief

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])

# 경로의 행 번호. 상한은 DB 정수 열의 최댓값이다. 그 밖의 값은 PostgreSQL 이 비교도 못 해 500 이 된다
RowId = Annotated[int, Path(ge=1, le=2_147_483_647, description="DB 행 번호")]
Kind = Literal["gpu", "storage"]
NodeKind = Annotated[
    Kind | None, Query(description="gpu | storage. 없으면 두 종류에서 찾는다 (둘 다에 있으면 409)")
]


class UserOrder(BaseModel):
    usernames: list[str] = Field(
        description="사용자 전체를 새 순서대로. 앞 8명이 대시보드 고유색을 받는다"
    )


class NodeRename(BaseModel):
    display_name: str = Field(max_length=64)

    @field_validator("display_name")
    @classmethod
    def _display_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("화면 이름을 적는다")
        return check_chars(value, "화면 이름")


class WatchedContainers(BaseModel):
    names: list[Annotated[str, Field(max_length=128)]] = Field(
        default_factory=list, max_length=256, description="감시 대상 컨테이너 이름 전부"
    )

    @field_validator("names")
    @classmethod
    def _names(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for name in value:
            name = name.strip().lstrip("/")
            if not name:
                raise ValueError("컨테이너 이름을 적는다")
            check_chars(name, "컨테이너 이름")
            if name not in out:
                out.append(name)
        return out


class GroupFields(BaseModel):
    name: str = Field(max_length=64)
    note: Text = Field(default=None, max_length=200)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("그룹 이름을 적는다")
        return check_chars(value, "그룹 이름")

    @field_validator("note")
    @classmethod
    def _note(cls, value: str | None) -> str | None:
        return None if value is None else check_chars(value, "메모")


class GroupMembers(BaseModel):
    account_ids: list[int] = Field(max_length=10_000, description="구성원 계정 id 전부")

    @field_validator("account_ids")
    @classmethod
    def _ids(cls, value: list[int]) -> list[int]:
        if any(not 1 <= a <= 2_147_483_647 for a in value):
            raise ValueError("계정 번호가 올바르지 않다")
        return sorted(set(value))


class GroupNodes(BaseModel):
    nodes: list[GroupNode] = Field(max_length=10_000, description="그룹의 노드 전부와 수준")

    @field_validator("nodes")
    @classmethod
    def _unique(cls, value: list[GroupNode]) -> list[GroupNode]:
        seen: set[tuple[str, str]] = set()
        for n in value:
            if (n.kind, n.key) in seen:
                raise ValueError(f"같은 노드가 두 번 있다: {n.key}")
            seen.add((n.kind, n.key))
        return value


class UserAccountLink(BaseModel):
    account_id: int | None = Field(
        default=None, ge=1, le=2_147_483_647, description="잇는 로그인 계정. null 이면 끊는다"
    )


class SshAddress(BaseModel):
    """관리자가 정하는 터미널 SSH 주소·포트. null(빈 주소)이면 보고된 IP·22 를 쓴다."""

    host: str | None = Field(default=None, description="호스트명 또는 IP. 포트는 port 로 따로")
    port: int | None = Field(default=None, description="1~65535")

    @field_validator("host", mode="before")
    @classmethod
    def _host(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("주소는 글자로 적는다")
        value = value.strip()
        if not value:
            return None
        if len(value) > 255:
            raise ValueError("주소는 255자 이하다")
        if any(c.isspace() or unicodedata.category(c) == "Cc" for c in value):
            raise ValueError("주소에 공백·제어 문자는 넣지 않는다")
        if any(unicodedata.category(c) == "Cs" for c in value):  # DB 에 넣지 못해 500 이 된다
            raise ValueError("주소에 쓸 수 없는 글자가 있다")
        if ":" in value and parse_ip(value) is None:
            raise ValueError("주소 형식이 올바르지 않다")
        return value

    @field_validator("port", mode="before")
    @classmethod
    def _port(cls, value: object) -> int | None:
        if value is None:
            return None
        if type(value) is not int or not 1 <= value <= 65535:
            raise ValueError("포트는 1~65535 사이의 정수다")
        return value


def _repo(request: Request):
    repo = request.app.state.repo
    if repo is None:
        raise HTTPException(status_code=503, detail="DB 없이 실행 중이라 고칠 수 없다")
    return repo


def _registry(request: Request) -> Registry:
    return request.app.state.engine.registry


def _reload(request: Request, reclassify: bool = True) -> Registry:
    registry = _repo(request).load_registry()
    request.app.state.engine.set_registry(registry, reclassify=reclassify)
    return registry


def _access(request: Request) -> AccessControl:
    return request.app.state.access


def _not_found(subject: str, key: object) -> HTTPException:
    """subject 는 조사까지: '사용자가', '서비스가'."""
    return HTTPException(status_code=404, detail=f"{subject} 없다: {key}")


def _require_user(registry: Registry, username: str | None) -> None:
    if username is not None and registry.user(username) is None:
        raise HTTPException(status_code=422, detail=f"등록되지 않은 사용자다: {username}")


def _check_names(registry: Registry, username: str, names: list[str]) -> None:
    """이름·별칭은 사용자끼리 겹치면 안 된다 (대소문자 무시). 겹치면 판정이 어느 쪽인지 알 수 없다."""
    for name in names:
        owner = registry.name_owner(name)
        if owner is not None and owner != username:
            raise Conflict(f"{owner} 사용자가 이미 쓰는 이름·별칭이다: {name}")


# ---------------------------------------------------------------------- 사용자


@router.get("/users", response_model=list[UserEntry])
def list_users(request: Request) -> list[UserEntry]:
    return _registry(request).users


@router.post("/users", response_model=UserEntry, status_code=201)
def create_user(user: UserEntry, request: Request) -> UserEntry:
    repo = _repo(request)
    registry = _registry(request)
    if registry.user(user.username) is not None:
        raise Conflict(f"이미 등록된 사용자다: {user.username}")
    _check_names(registry, user.username, [user.username, *user.aliases])
    repo.add_user(user)
    return _reload(request).user(user.username) or user


@router.put("/users/{username}", response_model=UserEntry)
def update_user(username: str, fields: UserFields, request: Request) -> UserEntry:
    """로그인 계정 연결(account_id)은 그대로다."""
    repo = _repo(request)
    _check_names(_registry(request), username, fields.aliases)
    if not repo.update_user(username, fields):
        raise _not_found("사용자가", username)
    return _reload(request).user(username) or UserEntry(username=username, **fields.model_dump())


@router.put("/users/{username}/account", response_model=UserEntry)
def link_user_account(username: str, body: UserAccountLink, request: Request) -> UserEntry:
    """사용자(Linux 계정)에 로그인 계정을 잇는다. 계정 하나에 사용자 하나다 (다른 사용자에 이어져 있으면 409).

    소유자 판정과는 상관없어 열린 작업을 다시 판정하지 않는다. GPU 예약(설계 문서)이 이 연결을 쓴다.
    """
    if not _repo(request).link_user_account(username, body.account_id):
        raise _not_found("사용자가", username)
    user = _reload(request, reclassify=False).user(username)
    if user is None:  # 그사이 지워졌다
        raise _not_found("사용자가", username)
    log.info("사용자 %s 계정 연결: %s", username, body.account_id or "없음")
    return user


@router.delete("/users/{username}", status_code=204, response_class=Response)
def delete_user(username: str, request: Request) -> Response:
    """담당 서비스는 담당자가 비워진다. 작업 이력의 소유자 이름은 남는다."""
    if not _repo(request).delete_user(username):
        raise _not_found("사용자가", username)
    _reload(request)
    return Response(status_code=204)


@router.put("/user-order", response_model=list[UserEntry])
def reorder_users(order: UserOrder, request: Request) -> list[UserEntry]:
    if not _repo(request).reorder_users(order.usernames):
        raise Conflict("사용자 목록이 지금과 다르다. 새로 읽고 다시 한다")
    return _reload(request).users


# ---------------------------------------------------------------------- 공용 서비스


def _check_service(registry: Registry, service: ServiceFields, service_id: int | None) -> None:
    _require_user(registry, service.owner)
    for other in registry.services:
        if other.id != service_id and other.name.lower() == service.name.lower():
            raise Conflict(f"같은 이름의 서비스가 이미 있다: {other.name}")


@router.get("/services", response_model=list[ServiceEntry])
def list_services(request: Request) -> list[ServiceEntry]:
    return _registry(request).services


@router.post("/services", response_model=ServiceEntry, status_code=201)
def create_service(service: ServiceFields, request: Request) -> ServiceEntry:
    repo = _repo(request)
    _check_service(_registry(request), service, None)
    service_id = repo.add_service(service)
    _reload(request)
    return ServiceEntry(id=service_id, **service.model_dump())


@router.put("/services/{service_id}", response_model=ServiceEntry)
def update_service(service_id: RowId, service: ServiceFields, request: Request) -> ServiceEntry:
    repo = _repo(request)
    _check_service(_registry(request), service, service_id)
    if not repo.update_service(service_id, service):
        raise _not_found("서비스가", service_id)
    _reload(request)
    return ServiceEntry(id=service_id, **service.model_dump())


@router.delete("/services/{service_id}", status_code=204, response_class=Response)
def delete_service(service_id: RowId, request: Request) -> Response:
    if not _repo(request).delete_service(service_id):
        raise _not_found("서비스가", service_id)
    _reload(request)
    return Response(status_code=204)


# ---------------------------------------------------------------------- 서버별 권한 (그룹)


def _group(request: Request, group_id: int) -> GroupEntry:
    group = _access(request).group(group_id)
    if group is None:
        raise _not_found("그룹이", group_id)
    return group


def _check_group_name(request: Request, name: str, group_id: int | None) -> None:
    """그룹 이름은 대소문자를 가리지 않고 겹치지 않는다."""
    for other in _access(request).groups:
        if other.id != group_id and other.name.lower() == name.lower():
            raise Conflict(f"같은 이름의 그룹이 이미 있다: {other.name}")


@router.get("/groups", response_model=list[GroupEntry])
def list_groups(request: Request) -> list[GroupEntry]:
    """'전체' 그룹이 먼저, 그다음 이름 순."""
    return list(_access(request).groups)


@router.post("/groups", response_model=GroupEntry, status_code=201)
def create_group(body: GroupFields, request: Request, admin: AdminAccount) -> GroupEntry:
    repo = _repo(request)
    _check_group_name(request, body.name, None)
    created = repo.create_group(body.name, body.note, request.app.state.engine.clock())
    reload_access(request)
    log.info("그룹 추가: %s (관리자 %s)", body.name, admin.login_id)
    return _access(request).group(created.id) or created


@router.put("/groups/{group_id}", response_model=GroupEntry)
def update_group(group_id: RowId, body: GroupFields, request: Request) -> GroupEntry:
    """이름·메모. '전체' 그룹의 이름은 바꾸지 못한다 (409)."""
    repo = _repo(request)
    _check_group_name(request, body.name, group_id)
    if not repo.update_group(group_id, body.name, body.note):
        raise _not_found("그룹이", group_id)
    reload_access(request)
    return _group(request, group_id)


@router.delete("/groups/{group_id}", status_code=204, response_class=Response)
def delete_group(group_id: RowId, request: Request, admin: AdminAccount) -> Response:
    """구성원과 노드 배정도 지운다. 그 그룹으로만 보던 노드는 그 구성원에게 보이지 않는다. '전체' 그룹은 409."""
    if not _repo(request).delete_group(group_id):
        raise _not_found("그룹이", group_id)
    reload_access(request)
    log.info("그룹 삭제: %d (관리자 %s)", group_id, admin.login_id)
    return Response(status_code=204)


@router.put("/groups/{group_id}/members", response_model=GroupEntry)
def set_group_members(
    group_id: RowId, body: GroupMembers, request: Request, admin: AdminAccount
) -> GroupEntry:
    """구성원 전부를 바꾼다. 없는 계정은 422, '전체' 그룹은 409 (승인된 계정 모두가 구성원이다)."""
    repo = _repo(request)
    now = request.app.state.engine.clock()
    if not repo.set_group_members(group_id, body.account_ids, now, admin.login_id):
        raise _not_found("그룹이", group_id)
    reload_access(request)
    return _group(request, group_id)


@router.put("/groups/{group_id}/nodes", response_model=GroupEntry)
def set_group_nodes(
    group_id: RowId, body: GroupNodes, request: Request, admin: AdminAccount
) -> GroupEntry:
    """그룹의 노드 전부와 수준(view 보기, use 사용)을 바꾼다. 없는 노드는 422.

    노드 삭제와 같은 엔진 락 안에서 확인하고 쓴다. 확인과 쓰기 사이에 삭제가 끼면 지워진 노드의 배정이 남아, 같은
    식별자로 다시 등록되는 노드가 권한을 이어받는다 (두 엔진은 락을 같이 쓴다).
    """
    repo = _repo(request)
    state = request.app.state
    engines = {"gpu": state.engine, "storage": state.storage}
    with state.engine.lock:
        for n in body.nodes:
            if not engines[n.kind].has_node(n.key):
                raise HTTPException(status_code=422, detail=f"노드가 없다: {n.key}")
        if not repo.set_group_nodes(group_id, body.nodes, state.engine.clock(), admin.login_id):
            raise _not_found("그룹이", group_id)
    reload_access(request)
    return _group(request, group_id)


# ---------------------------------------------------------------------- 공지


def _reload_notices(request: Request) -> None:
    request.app.state.engine.set_notices(_repo(request).load_notices())


@router.get("/notices", response_model=list[NoticeEntry])
def list_notices(request: Request) -> list[NoticeEntry]:
    """기한이 지난 것까지 전부, 배너 순서. 대시보드(overview)에는 기한 전인 것만 나간다."""
    return request.app.state.engine.notices


@router.post("/notices", response_model=NoticeEntry, status_code=201)
def create_notice(notice: NoticeFields, request: Request) -> NoticeEntry:
    created = _repo(request).add_notice(notice, request.app.state.engine.clock())
    _reload_notices(request)
    return created


@router.put("/notices/{notice_id}", response_model=NoticeEntry)
def update_notice(notice_id: RowId, notice: NoticeFields, request: Request) -> NoticeEntry:
    """일찍 내리려면 until 을 지난 시각으로 저장한다."""
    updated = _repo(request).update_notice(notice_id, notice)
    if updated is None:
        raise _not_found("공지가", notice_id)
    _reload_notices(request)
    return updated


@router.delete("/notices/{notice_id}", status_code=204, response_class=Response)
def delete_notice(notice_id: RowId, request: Request) -> Response:
    if not _repo(request).delete_notice(notice_id):
        raise _not_found("공지가", notice_id)
    _reload_notices(request)
    return Response(status_code=204)


# ---------------------------------------------------------------------- 노드


def _nodes_of(request: Request, key: str, kind: Kind | None) -> tuple[Kind, object]:
    """노드의 종류와 그 노드를 가진 엔진 (GPU 또는 스토리지). kind 가 없으면 두 종류에서 찾는다. 없으면 404.

    두 종류에 다 있으면(한 머신에서 두 에이전트가 node_id 없이 호스트명으로 보고) 어느 쪽인지 모르니 409.
    엔진 락을 잡으므로 async 라우트는 스레드풀에서 부른다.
    """
    engines = {"gpu": request.app.state.engine, "storage": request.app.state.storage}
    if kind is not None:
        if not engines[kind].has_node(key):
            raise _not_found("노드가", key)
        return kind, engines[kind]
    found = [k for k, engine in engines.items() if engine.has_node(key)]
    if len(found) > 1:
        raise Conflict("종류를 지정한다 (?kind=gpu|storage)")
    if not found:
        raise _not_found("노드가", key)
    return found[0], engines[found[0]]


def _with_ssh(brief: NodeBrief, target: SshTarget | None) -> NodeBrief:
    if target is None:
        return brief
    return brief.model_copy(
        update={
            "ssh_host": target.host,
            "ssh_port": target.port,
            "ssh_fingerprint": target.fingerprint,
        }
    )


def _with_groups(request: Request, brief: NodeBrief) -> NodeBrief:
    """노드를 배정한 그룹 (권한 사본에서). 비면 미배정이다."""
    return brief.model_copy(update={"groups": _access(request).node_groups(brief.kind, brief.key)})


def _save_ssh(nodes, key: str, save: Callable[[], SshTarget]) -> NodeBrief:
    """노드가 있을 때만 터미널 접속 정보를 쓰고(save) 노드 한 줄에 채운다. 없으면 쓰지 않고 404.

    노드 삭제와 같은 엔진 락 안에서 한다. 삭제는 노드 행과 접속 정보 행을 함께 지운다. 확인과 쓰기 사이에 삭제가
    끼면 지워진 노드의 행이 남고, 같은 식별자로 다시 등록되는 노드가 그 주소·키를 이어받는다.
    """
    with nodes.lock:
        brief = nodes.node_brief(key)
        if brief is None:
            raise _not_found("노드가", key)
        return _with_ssh(brief, save())


@router.get("/nodes", response_model=list[NodeBrief])
def list_nodes(request: Request) -> list[NodeBrief]:
    """화면 이름·식별자·연결 상태만 담은 목록. GPU 노드(대시보드 순서) 다음에 스토리지 노드(같은 규칙).

    ssh_* 는 엔진 락을 놓은 뒤 DB 에서 한 번에 읽어 채우고, groups 는 권한 사본에서 채운다.
    """
    briefs = request.app.state.engine.node_list() + request.app.state.storage.node_list()
    repo = request.app.state.repo
    targets = repo.ssh_targets() if repo is not None and briefs else {}
    return [_with_groups(request, _with_ssh(b, targets.get((b.kind, b.key)))) for b in briefs]


@router.patch("/nodes/{key}", response_model=NodeBrief)
def rename_node(key: str, body: NodeRename, request: Request, kind: NodeKind = None) -> NodeBrief:
    kind, nodes = _nodes_of(request, key, kind)
    out = nodes.rename_node(key, body.display_name)
    if out is None:
        raise _not_found("노드가", key)
    repo = request.app.state.repo
    out = _with_ssh(out, repo.ssh_target(kind, key) if repo is not None else None)
    return _with_groups(request, out)


@router.delete("/nodes/{key}", status_code=204, response_class=Response)
def delete_node(key: str, request: Request, kind: NodeKind = None) -> Response:
    """끊긴 노드만 지운다. 그 에이전트가 다시 보고하면 새 Server_n·Storage_n 으로 다시 등록된다 (미배정으로).

    터미널 접속 정보(주소·호스트 키)와 그룹 배정도 같이 지운다 (저장소가 노드 행과 한 트랜잭션에서).
    """
    _, nodes = _nodes_of(request, key, kind)
    if not nodes.delete_node(key):
        raise _not_found("노드가", key)
    reload_access(request)
    return Response(status_code=204)


@router.put("/nodes/{key}/watched-containers", response_model=WatchedContainers)
def set_watched_containers(
    key: str, body: WatchedContainers, request: Request, admin: AdminAccount
) -> WatchedContainers:
    """스토리지 노드의 감시 대상 컨테이너를 names 로 바꾼다 (이름 순으로 돌려준다).

    감시 대상이 실행 중이 아니거나 목록에서 사라지면 '컨테이너 중지' 뱃지가 붙는다. 지금 목록에 없는 이름도 받는다
    (지웠다가 다시 만들 컨테이너). 노드 삭제와 같은 엔진 락 안에서 쓴다 (지워진 노드의 행이 남지 않게).
    """
    repo = _repo(request)
    storage = request.app.state.storage
    with storage.lock:
        if not storage.has_node(key):
            raise _not_found("노드가", key)
        names = repo.set_watched_containers(key, body.names, storage.clock(), admin.login_id)
        storage.set_watched(key, names)
    log.info(
        "스토리지 노드 %s 감시 대상: %s (관리자 %s)",
        key,
        ", ".join(sorted(names)) or "없음",
        admin.login_id,
    )
    return WatchedContainers(names=sorted(names))


# ---------------------------------------------------------------------- 노드 터미널 (SSH)


@router.put("/nodes/{key}/ssh", response_model=NodeBrief)
def set_node_ssh(key: str, body: SshAddress, request: Request, kind: NodeKind = None) -> NodeBrief:
    """터미널 SSH 주소·포트. null 이면 보고된 IP·22. 등록한 호스트 키는 그대로 둔다 (다른 키를 내면 거부된다)."""
    repo = _repo(request)
    kind, nodes = _nodes_of(request, key, kind)
    brief = _save_ssh(nodes, key, lambda: repo.set_ssh_address(kind, key, body.host, body.port))
    log.info("노드 %s(%s) SSH 주소: %s:%s", key, kind, body.host or "보고된 IP", body.port or 22)
    return _with_groups(request, brief)


@router.post("/nodes/{key}/ssh-key", response_model=NodeBrief)
async def pin_node_host_key(key: str, request: Request, kind: NodeKind = None) -> NodeBrief:
    """노드의 지금 호스트 키를 가져와 등록한다 (있으면 바꾼다). 키 교환까지만 하고 자격 증명은 보내지 않는다.

    가져오는 주소는 터미널과 같다 (관리자 주소, 없으면 allowed_networks 안의 보고된 IP). 실패하면 502.
    async 라우트라 저장소·엔진 호출은 스레드풀로 넘긴다.
    """
    repo = _repo(request)
    cfg = request.app.state.config.terminal
    kind, nodes = await run_in_threadpool(_nodes_of, request, key, kind)
    address = await run_in_threadpool(nodes.node_address, key)
    if address is None:
        raise _not_found("노드가", key)
    current = await run_in_threadpool(repo.ssh_target, kind, key)
    host, problem = node_host(cfg, address[1], current)
    port = port_of(current)
    if problem is not None:
        raise HTTPException(status_code=502, detail=f"호스트 키를 가져오지 못했다: {problem}")
    try:
        host_key, fingerprint = await fetch_host_key(host, port, cfg.connect_timeout_s)
    except FetchError as exc:
        log.warning("노드 %s(%s) 호스트 키 가져오기 실패 (%s:%d): %s", key, kind, host, port, exc)
        raise HTTPException(status_code=502, detail=f"호스트 키를 가져오지 못했다: {exc}") from None
    seen = request.app.state.engine.clock()
    brief = await run_in_threadpool(
        _save_ssh, nodes, key, lambda: repo.pin_host_key(kind, key, host_key, fingerprint, seen)
    )
    log.info("노드 %s(%s) 호스트 키 등록 (%s:%d): %s", key, kind, host, port, fingerprint)
    return _with_groups(request, brief)


@router.delete("/nodes/{key}/ssh-key", status_code=204, response_class=Response)
def unpin_node_host_key(key: str, request: Request, kind: NodeKind = None) -> Response:
    """등록한 호스트 키를 지운다. 다시 등록할 때까지 그 노드의 터미널은 열리지 않는다."""
    repo = _repo(request)
    kind, nodes = _nodes_of(request, key, kind)
    _save_ssh(nodes, key, lambda: repo.unpin_host_key(kind, key))
    log.info("노드 %s(%s) 호스트 키 초기화", key, kind)
    return Response(status_code=204)
