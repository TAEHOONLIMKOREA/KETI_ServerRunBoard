"""서버별 포트 현황: 노드의 컨테이너 포트와 호스트가 듣는 포트를 표 한 벌로 (P2-4). 순수 함수다.

노드마다 마지막 포트 스냅숏(PortSnapshot)이 있다. GPU 노드는 에이전트가 ports_interval(기본 30초)마다 새로 읽은 보고에만
싣고 서버가 메모리에 둔다 (DB 에 쓰지 않는다. 서버를 다시 켜면 다음 스냅숏 때 채워진다). 스토리지 노드는 보고마다 싣는다.

표의 줄:
- 컨테이너가 연 포트(PortBinding) 하나가 한 줄. 멈춘 컨테이너가 잡아 둔 포트는 stopped 다 (지금은 열려 있지 않다)
- 호스트가 듣는 포트(ListenPort) 중 도는 컨테이너가 연 것과 같은 (주소, 포트, 프로토콜)은 뺀다. Docker 의 docker-proxy 가
  그 포트를 듣기 때문이다. 0.0.0.0 과 :: 는 같은 '모든 주소', 127.0.0.1 과 ::1 은 같은 '로컬'로 본다
- 듣는 프로세스가 컨테이너에 든 것(호스트 네트워크 컨테이너, root 에이전트만 안다)은 그 컨테이너의 줄로, 나머지는 호스트 줄
- 범위(scope): 묶인 주소가 루프백(127.0.0.0/8, ::1)이면 local, 아니면 external. external 은 그 서버가 있는 망에서 닿는다는
  뜻이고, 인터넷에서 닿는지(공유기의 포트포워딩·방화벽)는 모른다
- 소유자: 컨테이너는 GPU 작업과 같은 순서 (소유자 라벨 → 만든 계정 → 컨테이너명 규칙 → 공용 서비스 담당자), 호스트 줄은
  듣는 계정이 공용 서비스의 실행 계정이면 그 담당자, 등록 사용자·별칭이면 그 사용자 (root 는 빼고). core/owner.py

이어진 번호와 IPv4·IPv6 를 한 줄로 묶는 것은 웹이 한다 (web/src/ports.ts). 여기서는 줄을 그대로 둔다.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from runboard_common.schemas import LAUNCHER_LABEL, ContainerBrief, ListenPort, ReportError

PORT_ITEMS = frozenset({"docker", "ports"})  # 포트 현황의 수집 오류 (scope node)
BOUND_STATES = frozenset({"running", "paused"})

Scope = Literal["external", "local"]
OwnerSource = Literal["label", "launcher", "container_rule", "service", "account", "none"]


@dataclass(frozen=True)
class PortSnapshot:
    """노드 하나의 포트 스냅숏. containers·listen 이 None 이면 읽지 못했다 (또는 읽지 않는 에이전트)."""

    containers: tuple[ContainerBrief, ...] | None
    listen: tuple[ListenPort, ...] | None
    errors: tuple[ReportError, ...]
    read_ts: float


def port_errors(errors: Iterable[ReportError]) -> list[ReportError]:
    return [e for e in errors if e.scope == "node" and e.item in PORT_ITEMS]


def addr_key(address: str) -> str:
    """같은 뜻의 주소를 하나로: 모든 주소는 '*', 루프백은 'local'."""
    if address in ("", "0.0.0.0", "::", "*"):
        return "*"
    return "local" if scope_of(address) == "local" else address


def scope_of(address: str) -> Scope:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "local" if address == "localhost" else "external"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return "local" if ip.is_loopback else "external"


class PortOut(BaseModel):
    """포트 표의 한 줄."""

    address: str = Field(description="묶인 주소. 0.0.0.0·:: 는 모든 주소")
    port: int = Field(description="호스트 포트")
    protocol: str
    scope: Scope = Field(
        description="external: 그 서버가 있는 망에서 닿는다, local: 그 서버 안에서만"
    )
    source: Literal["container", "host"] = Field(
        description="container: 컨테이너가 연 포트, host: 컨테이너가 아닌 프로세스가 듣는 포트"
    )
    stopped: bool = Field(
        description="멈춘 컨테이너가 잡아 둔 포트. 다시 시작하면 연다 (지금은 닫혀 있다)"
    )
    container_id: str | None = None
    container_name: str | None = None
    image: str | None = None
    state: str | None = Field(default=None, description="컨테이너 상태")
    container_port: int | None = Field(default=None, description="컨테이너 안 포트")
    network_mode: str | None = None
    compose_project: str | None = None
    compose_service: str | None = None
    launcher: str | None = Field(default=None, description="만든 계정 (runboard.launcher)")
    owner: str | None = None
    owner_display: str | None = None
    owner_source: OwnerSource = "none"
    user: str | None = Field(default=None, description="듣는 프로세스의 계정 (호스트가 듣는 포트)")
    pid: int | None = None
    command: str | None = Field(default=None, description="듣는 프로세스의 이름")


def _container_fields(c: ContainerBrief, resolver) -> dict:
    owner, source = resolver.container_owner(c.name, c.image, c.labels)
    return {
        "container_id": c.id,
        "container_name": c.name,
        "image": c.image or None,
        "state": c.state,
        "network_mode": c.network_mode,
        "compose_project": c.compose_project,
        "compose_service": c.compose_service,
        "launcher": c.labels.get(LAUNCHER_LABEL),
        "owner": owner,
        "owner_display": resolver.display_name(owner),
        "owner_source": source,
    }


def _find(containers: Sequence[ContainerBrief], cid: str) -> ContainerBrief | None:
    return next((c for c in containers if c.id.startswith(cid) or cid.startswith(c.id)), None)


def port_rows(snap: PortSnapshot | None, resolver) -> list[PortOut]:
    """스냅숏 하나의 표. 포트·프로토콜·주소 순. 스냅숏이 없으면 빈 목록."""
    if snap is None:
        return []
    containers = list(snap.containers or ())
    rows: list[PortOut] = []
    opened: set[tuple[str, int, str]] = set()  # 도는 컨테이너가 연 (주소, 포트, 프로토콜)
    for c in containers:
        fields = _container_fields(c, resolver) if c.ports else {}
        stopped = c.state not in BOUND_STATES
        for p in c.ports:
            if not stopped:
                opened.add((addr_key(p.host_ip), p.host_port, p.protocol))
            rows.append(
                PortOut(
                    address=p.host_ip,
                    port=p.host_port,
                    protocol=p.protocol,
                    scope=scope_of(p.host_ip),
                    source="container",
                    stopped=stopped,
                    container_port=p.container_port,
                    **fields,
                )
            )
    for lp in snap.listen or ():
        if (addr_key(lp.address), lp.port, lp.protocol) in opened:
            continue  # docker-proxy: 컨테이너 줄에 있다
        base = {
            "address": lp.address,
            "port": lp.port,
            "protocol": lp.protocol,
            "scope": scope_of(lp.address),
            "stopped": False,
            "user": lp.user,
            "pid": lp.pid,
            "command": lp.command,
        }
        owner_c = _find(containers, lp.container_id) if lp.container_id else None
        if owner_c is not None:
            rows.append(
                PortOut(
                    **base,
                    source="container",
                    container_port=lp.port,
                    **_container_fields(owner_c, resolver),
                )
            )
            continue
        owner, source = resolver.account_owner(lp.user, lp.uid)
        rows.append(
            PortOut(
                **base,
                source="host",
                container_id=lp.container_id,
                owner=owner,
                owner_display=resolver.display_name(owner),
                owner_source=source,
            )
        )
    rows.sort(key=lambda r: (r.port, r.protocol, r.address, r.container_name or ""))
    return rows


def port_count(rows: Iterable[PortOut]) -> int:
    """카드의 '포트 N': 지금 열린(멈춘 컨테이너 것은 빼고) 외부 포트의 (포트, 프로토콜) 수."""
    return len({(r.port, r.protocol) for r in rows if r.scope == "external" and not r.stopped})


class PortNodeOut(BaseModel):
    """GET /api/v1/ports 의 노드 하나."""

    kind: Literal["gpu", "storage"]
    key: str
    display_name: str
    hostname: str
    ip: str | None
    conn_status: str
    collected: bool = Field(
        description="포트 스냅숏이 있는가. 없으면 옛 에이전트이거나 아직 읽지 않았다"
    )
    read_ts: float | None = Field(description="포트를 읽은 시각 (에이전트 시계)")
    errors: list[ReportError] = Field(description="Docker·듣는 포트를 읽다 난 오류")
    port_count: int
    ports: list[PortOut]


class PortsOut(BaseModel):
    generated_ts: float
    nodes: list[PortNodeOut] = Field(
        description="볼 수 있는 노드 전부. GPU 노드(대시보드 순서) 다음에 스토리지 노드"
    )
