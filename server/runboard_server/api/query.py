"""조회 API (/api/v1). 전부 읽기 전용이다. 이력 조회만 DB 를 읽고 나머지는 엔진의 메모리 상태를 읽는다.

조회는 이용자(user) 이상만 본다 (router 전체에 require_user). healthz 만 로그인 없이 보도록 따로 뺀다.
응답에는 그 계정이 볼 수 있는 노드(current_scope)의 것만 담는다. 보지 못하는 노드·GPU·작업은 없는 것과 같은 404 다.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from runboard_server import __version__
from runboard_server.api.accounts import UserScope, require_user
from runboard_server.core.engine import Engine
from runboard_server.core.history import RAW_MAX_S, Range, Step
from runboard_server.views import (
    GpuHistoryOut,
    NodeHistoryOut,
    NodeOut,
    OverviewOut,
    UserDetailOut,
    UsersOut,
    WorkloadOut,
    WorkloadsOut,
)

router = APIRouter(prefix="/api/v1", tags=["query"], dependencies=[Depends(require_user)])
# healthz 는 로그인 없이 본다 (로드밸런서·배포 확인용). 경로는 그대로 /api/v1/healthz
health_router = APIRouter(prefix="/api/v1", tags=["health"])
# from·to 로 받는 epoch 초의 범위 (1970 ~ 2100). 터무니없이 큰 값은 bucket_ts(BIGINT) 비교에서 DB 오류가 난다
_TS_MAX = 4_102_444_800


def _not_found(subject: str, key: str) -> HTTPException:
    """subject 는 조사까지: '노드가', 'GPU 가'."""
    return HTTPException(status_code=404, detail=f"{subject} 없다: {key}")


def _history(request: Request) -> Engine:
    """이력은 DB 에만 있다."""
    if request.app.state.repo is None:
        raise HTTPException(status_code=503, detail="DB 없이 실행 중이라 이력이 없다")
    return request.app.state.engine


@router.get("/overview", response_model=OverviewOut)
def overview(request: Request, scope: UserScope) -> OverviewOut:
    return request.app.state.engine.overview(scope=scope)


@router.get("/nodes", response_model=list[NodeOut])
def nodes(request: Request, scope: UserScope) -> list[NodeOut]:
    return request.app.state.engine.overview(scope=scope).nodes


@router.get("/nodes/{name}", response_model=NodeOut)
def node(name: str, request: Request, scope: UserScope) -> NodeOut:
    out = request.app.state.engine.node_view(name, scope=scope)
    if out is None:
        raise _not_found("노드가", name)
    return out


@router.get("/nodes/{key}/history", response_model=NodeHistoryOut)
def node_history(
    key: str, request: Request, scope: UserScope, range: Range = "24h"
) -> NodeHistoryOut:
    """노드 상세 이력 차트용. 24h 는 5분 288점, 7d 는 1시간 168점. GPU 별로 빈 칸 없는 고정 격자다."""
    out = _history(request).node_history(key, range, scope=scope)
    if out is None:
        raise _not_found("노드가", key)
    return out


@router.get("/gpus/{uuid}/history", response_model=GpuHistoryOut)
def gpu_history(
    uuid: str,
    request: Request,
    scope: UserScope,
    start: float | None = Query(
        default=None,
        alias="from",
        ge=0,
        le=_TS_MAX,
        allow_inf_nan=False,
        description="epoch 초. 기본은 to 의 24시간 전",
    ),
    end: float | None = Query(
        default=None,
        alias="to",
        ge=0,
        le=_TS_MAX,
        allow_inf_nan=False,
        description="epoch 초. 기본은 지금",
    ),
    step: Step = "5m",
) -> GpuHistoryOut:
    """[from, to) 의 이력. 데이터가 있는 점만 돌려준다. raw 는 24시간 이내만."""
    engine = _history(request)
    end = engine.clock() if end is None else end
    start = end - RAW_MAX_S if start is None else start
    if start >= end:
        raise HTTPException(status_code=422, detail="from 은 to 보다 앞이어야 한다")
    if step == "raw" and end - start > RAW_MAX_S:
        raise HTTPException(
            status_code=422,
            detail="raw 는 24시간 이내만 조회한다. 더 긴 구간은 step=5m 이나 1h 로 본다",
        )
    out = engine.gpu_history(uuid, start, end, step, scope=scope)
    if out is None:
        raise _not_found("GPU 가", uuid)
    return out


@router.get("/workloads", response_model=WorkloadsOut)
def workloads(
    request: Request,
    scope: UserScope,
    owner: str | None = Query(default=None, description="username 또는 _unknown"),
    node: str | None = None,
    type: str | None = None,
    project: str | None = None,
    status: str | None = None,
) -> WorkloadsOut:
    return request.app.state.engine.workloads_view(
        owner=owner, node=node, type_=type, project=project, status=status, scope=scope
    )


@router.get("/workloads/{workload_id}", response_model=WorkloadOut)
def workload(workload_id: str, request: Request, scope: UserScope) -> WorkloadOut:
    out = request.app.state.engine.workload_view(workload_id, scope=scope)
    if out is None:
        raise _not_found("작업이", workload_id)
    return out


@router.get("/users", response_model=UsersOut)
def users(request: Request, scope: UserScope) -> UsersOut:
    return request.app.state.engine.users_view(scope=scope)


@router.get("/users/{username}", response_model=UserDetailOut)
def user(username: str, request: Request, scope: UserScope) -> UserDetailOut:
    out = request.app.state.engine.user_view(username, scope=scope)
    if out is None:
        raise _not_found("사용자가", username)
    return out


@health_router.get("/healthz")
def healthz(request: Request) -> dict:
    engine = request.app.state.engine
    return {"status": "ok", "version": __version__, "nodes": len(engine.state.nodes)}
