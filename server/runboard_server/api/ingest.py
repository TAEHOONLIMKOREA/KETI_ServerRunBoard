"""POST /api/v1/report — GPU 에이전트 보고 수신. POST /api/v1/storage/report — 스토리지 에이전트 보고 수신.

둘 다 로그인 없이 에이전트 토큰(Bearer)으로만 받는다. 본문 크기는 미들웨어가 2 MiB 로 막는다.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response

from runboard_common.schemas import NodeReport
from runboard_common.storage import StorageReport
from runboard_server.api.auth import bearer_token, verify_node_token

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["ingest"])
_NOT_FINITE = "숫자 값에 NaN·Infinity 는 쓸 수 없다"


def _finite(value: Any) -> bool:
    """NaN·Infinity 가 없는가. JSON 의 NaN·Infinity 는 스키마를 지난다 (응답에서는 null 이 된다).

    NaN 은 어떤 비교도 거짓이고 합·평균도 NaN 으로 만든다 (시각이면 기록 정리·저장 간격 판정이 멈춘다).
    DB 의 JSON 열(스토리지의 마지막 보고)은 NaN 을 받지 않아 보고마다 500 이 된다.
    """
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_finite(v) for v in value.values())
    if isinstance(value, list):
        return all(_finite(v) for v in value)
    return True


@router.post("/report", status_code=204, response_class=Response)
def post_report(
    report: NodeReport, request: Request, authorization: str | None = Header(default=None)
) -> Response:
    cfg = request.app.state.config
    token = bearer_token(authorization)
    if not verify_node_token(cfg.auth, report.node.name, token, report.node.node_id):
        log.warning("인증 실패: node=%s", report.node.name)
        raise HTTPException(status_code=401, detail="invalid node token")
    if not _finite(report.model_dump()):
        raise HTTPException(status_code=422, detail=_NOT_FINITE)
    request.app.state.engine.ingest(report)
    return Response(status_code=204)


@router.post("/storage/report", status_code=204, response_class=Response)
def post_storage_report(
    report: StorageReport, request: Request, authorization: str | None = Header(default=None)
) -> Response:
    """목록 길이 상한(MAX_ITEMS 등)을 넘는 보고는 스키마가 422 로 거절한다."""
    cfg = request.app.state.config
    token = bearer_token(authorization)
    if not verify_node_token(cfg.auth, report.node.name, token, report.node.node_id):
        log.warning("인증 실패: storage node=%s", report.node.name)
        raise HTTPException(status_code=401, detail="invalid node token")
    if not _finite(report.model_dump()):
        raise HTTPException(status_code=422, detail=_NOT_FINITE)
    request.app.state.storage.ingest(report)
    return Response(status_code=204)
