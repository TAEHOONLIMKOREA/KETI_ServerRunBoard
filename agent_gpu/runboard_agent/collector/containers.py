"""노드의 Docker 컨테이너 전부 (서버별 포트 현황).

docker 패키지의 저수준 API 로 목록(GET /containers/json?all=1)을 읽고, 멈춘·재시작 중인 컨테이너만 상세
(GET /containers/{id}/json)를 더 읽어 다시 시작하면 묶을 포트(HostConfig.PortBindings)를 얻는다. 응답 해석은
runboard_common.dockerjson 이 스토리지 에이전트와 같이 한다. Docker 소켓 중계를 지나도 조회는 그대로 통한다.
보고에는 이름·이미지·상태·네트워크·runboard 라벨·compose 프로젝트·서비스·포트만 싣는다 (환경변수·명령줄은 싣지 않는다).
"""

from __future__ import annotations

from typing import Any

from runboard_common.dockerjson import BOUND_STATES, as_dict, as_list, brief_entry, state_of


def list_containers(client: Any) -> list[dict[str, Any]]:
    """docker.DockerClient 로 컨테이너 전부. 목록과 상세 사이에 지워진 컨테이너는 뺀다."""
    out = []
    for item in as_list(client.api.containers(all=True)):
        item = as_dict(item)
        if not isinstance(item.get("Id"), str):
            continue
        detail = None
        if state_of(item, None) not in BOUND_STATES:
            try:
                detail = client.api.inspect_container(item["Id"])
            except Exception as exc:  # docker.errors.NotFound. docker 를 여기서 import 하지 않는다
                if type(exc).__name__ == "NotFound":
                    continue
                raise
        out.append(brief_entry(item, detail))
    return out
