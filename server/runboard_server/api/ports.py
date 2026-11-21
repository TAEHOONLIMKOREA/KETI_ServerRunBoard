"""포트 현황 API (/api/v1/ports). 이용자(user) 이상만 본다 (router 전체에 require_user).

볼 수 있는 노드(current_scope)의 포트 표를 노드마다 담는다. GPU 노드(대시보드 순서) 다음에 스토리지 노드다.
엔진의 메모리만 읽는다. 표를 만드는 규칙은 ports.py 에 있다. 노드 하나의 표는 GPU·스토리지 노드 상세의 ports 에도 있다.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from runboard_server.api.accounts import UserScope, require_user
from runboard_server.ports import PortsOut

router = APIRouter(prefix="/api/v1", tags=["ports"], dependencies=[Depends(require_user)])


@router.get("/ports", response_model=PortsOut)
def ports(request: Request, scope: UserScope) -> PortsOut:
    engine = request.app.state.engine
    now = engine.clock()
    nodes = engine.port_nodes(now, scope) + request.app.state.storage.port_nodes(now, scope)
    return PortsOut(generated_ts=now, nodes=nodes)
