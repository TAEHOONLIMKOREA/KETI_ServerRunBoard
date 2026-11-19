"""스토리지 조회 API (/api/v1/storage). 전부 읽기 전용이고 이용자(user) 이상만 본다 (router 전체에 require_user).

이력 조회만 DB 를 읽고 나머지는 스토리지 엔진의 메모리 상태를 읽는다. 보고 수신은 api/ingest.py 에 있다.
응답에는 그 계정이 볼 수 있는 노드(current_scope)의 것만 담는다. 보지 못하는 노드는 없는 것과 같은 404 다.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from runboard_server.api.accounts import UserScope, require_user
from runboard_server.core.history import Range
from runboard_server.storage.views import StorageHistoryOut, StorageNodeOut, StorageOverviewOut

router = APIRouter(prefix="/api/v1/storage", tags=["storage"], dependencies=[Depends(require_user)])


def _not_found(key: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"노드가 없다: {key}")


@router.get("/overview", response_model=StorageOverviewOut)
def overview(request: Request, scope: UserScope) -> StorageOverviewOut:
    return request.app.state.storage.overview(scope=scope)


@router.get("/nodes/{key}", response_model=StorageNodeOut)
def node(key: str, request: Request, scope: UserScope) -> StorageNodeOut:
    out = request.app.state.storage.node_view(key, scope=scope)
    if out is None:
        raise _not_found(key)
    return out


@router.get("/nodes/{key}/history", response_model=StorageHistoryOut)
def node_history(
    key: str, request: Request, scope: UserScope, range: Range = "24h"
) -> StorageHistoryOut:
    """노드 상세 이력 차트용. 24h 는 5분 288점, 7d 는 1시간 168점. 용량 행마다, 속도는 노드 전체로 고정 격자다."""
    if request.app.state.repo is None:
        raise HTTPException(status_code=503, detail="DB 없이 실행 중이라 이력이 없다")
    out = request.app.state.storage.history(key, range, scope=scope)
    if out is None:
        raise _not_found(key)
    return out
