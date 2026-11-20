"""Docker Engine API 응답(JSON) 읽기. GPU 에이전트(docker 패키지)와 스토리지 에이전트(httpx)가 같이 쓴다.

순수 함수다. GET /containers/json?all=1 의 한 줄(item)과 GET /containers/{id}/json(detail)을 받아 보고 스키마
(schemas.ContainerBrief, storage.ContainerReport)의 값으로 바꾼다. 상세 응답의 환경변수와 명령줄(Config.Env·Cmd)은
비밀값이 들 수 있어 읽지 않는다.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable, Mapping
from typing import Any

from runboard_common.schemas import COMPOSE_PROJECT_LABEL, COMPOSE_SERVICE_LABEL, LABEL_PREFIX

PROTOCOLS = frozenset({"tcp", "udp", "sctp"})
BOUND_STATES = frozenset({"running", "paused"})  # 포트가 묶여 있는 상태. 나머지는 Ports 가 빈다
# 2025-10-16T03:12:45.123456789Z, 2025-10-16T12:12:45+09:00
_RFC3339 = re.compile(
    r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)$", re.IGNORECASE
)


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def as_text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def parse_rfc3339(value: Any) -> float | None:
    """Docker 의 시각 글자 → epoch. '0001-01-01T00:00:00Z'(아직 없음)와 읽지 못하는 값은 None."""
    if not isinstance(value, str):
        return None
    m = _RFC3339.match(value.strip())
    if not m:
        return None
    year, month, day, hour, minute, sec, frac, zone = m.groups()
    if int(year) < 1971:
        return None
    try:
        ts = calendar.timegm((int(year), int(month), int(day), int(hour), int(minute), int(sec)))
    except (ValueError, OverflowError):
        return None
    if frac:
        ts += int(frac[:9].ljust(9, "0")) / 1e9
    if zone.upper() != "Z":
        sign = 1 if zone[0] == "+" else -1
        ts -= sign * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
    return float(ts)


def _port(value: Any) -> int | None:
    port = as_int(value)
    return port if port is not None and 1 <= port <= 65535 else None


def _binding(host_ip: str, host_port: int, container_port: int, protocol: str) -> dict[str, Any]:
    return {
        "host_ip": host_ip,
        "host_port": host_port,
        "container_port": container_port,
        "protocol": protocol,
    }


def published_ports(ports: Iterable[Any]) -> list[dict[str, Any]]:
    """GET /containers/json 의 Ports 중 호스트 포트가 있는 것. 같은 줄은 한 번."""
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for p in ports:
        p = as_dict(p)
        host_port, container_port = _port(p.get("PublicPort")), _port(p.get("PrivatePort"))
        protocol = str(p.get("Type") or "tcp").lower()
        if host_port is None or container_port is None or protocol not in PROTOCOLS:
            continue
        key = (str(p.get("IP") or "0.0.0.0"), host_port, container_port, protocol)
        if key not in seen:
            seen.add(key)
            out.append(_binding(*key))
    return out


def bound_ports(bindings: Any) -> list[dict[str, Any]]:
    """HostConfig.PortBindings ({"80/tcp": [{"HostIp": "", "HostPort": "8080"}]}): 멈춘 컨테이너가 다시 시작하면
    묶을 포트. 주소가 비면 0.0.0.0, 호스트 포트가 비었거나(Docker 가 고른다) 범위면 뺀다.
    """
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for spec, hosts in sorted(as_dict(bindings).items()):
        number, _, protocol = str(spec).partition("/")
        protocol = (protocol or "tcp").lower()
        container_port = _port(number)
        if container_port is None or protocol not in PROTOCOLS:
            continue
        for host in as_list(hosts):
            host = as_dict(host)
            host_port = _port(host.get("HostPort"))
            if host_port is None:
                continue
            key = (str(host.get("HostIp") or "0.0.0.0"), host_port, container_port, protocol)
            if key not in seen:
                seen.add(key)
                out.append(_binding(*key))
    return out


def labels_of(labels: Mapping[str, Any]) -> dict[str, str]:
    """runboard. 라벨만, 키 순서로."""
    return {
        str(k): str(v)
        for k, v in sorted(labels.items())
        if isinstance(k, str) and k.startswith(LABEL_PREFIX) and v is not None
    }


def state_of(item: Mapping[str, Any], detail: Mapping[str, Any] | None) -> str:
    state = as_dict(as_dict(detail).get("State"))
    return str(state.get("Status") or item.get("State") or "unknown").lower()


def brief_entry(item: Mapping[str, Any], detail: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """목록 한 줄과 상세(없으면 None)로 ContainerBrief 의 값. 멈춘·재시작 중인 컨테이너는 목록의 Ports 가 비므로
    상세가 있으면 HostConfig.PortBindings 로 채운다.
    """
    cid = str(item.get("Id") or "")
    names = [n for n in as_list(item.get("Names")) if isinstance(n, str) and n.strip("/")]
    labels = as_dict(item.get("Labels"))
    detail = as_dict(detail)
    status = state_of(item, detail)
    host_config = as_dict(detail.get("HostConfig")) or as_dict(item.get("HostConfig"))
    ports = published_ports(as_list(item.get("Ports")))
    if not ports and status not in BOUND_STATES:
        ports = bound_ports(host_config.get("PortBindings"))
    return {
        "id": cid,
        "name": names[0].lstrip("/") if names else cid[:12],
        "image": str(item.get("Image") or as_dict(detail.get("Config")).get("Image") or ""),
        "state": status,
        "network_mode": as_text(host_config.get("NetworkMode")),
        "compose_project": as_text(labels.get(COMPOSE_PROJECT_LABEL)),
        "compose_service": as_text(labels.get(COMPOSE_SERVICE_LABEL)),
        "labels": labels_of(labels),
        "ports": ports,
    }
