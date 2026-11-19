"""터미널 접속 대상: ssh_targets 한 행(SshTarget)과 터미널을 열 수 있는지의 판정. 순수 함수다.

접속 주소는 관리자가 정한 주소(ssh_targets.host), 없으면 노드가 보고한 IP 다. 보고된 IP 는 에이전트가 정하는 값이라
(등록 토큰이 있으면 누구나 바꾼다) IP 글자여야 하고(이름은 풀지 않는다) terminal.allowed_networks 안이어야 한다.
관리자 주소는 관리자가 고른 것이라 망을 보지 않는다. 호스트 키는 관리자가 등록한 것만 믿는다 (자동 등록 없음).
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from runboard_server.config import TerminalSection

DEFAULT_PORT = 22

DISABLED = "터미널을 쓰지 않도록 설정돼 있다"
OUTSIDE = "외부망에서는 터미널을 열 수 없다"
NO_ACCESS = "이 서버의 터미널을 열 권한이 없다"
NO_ADDRESS = "노드 주소가 없다"
BAD_ADDRESS = "보고된 주소를 쓸 수 없다"
NO_KEY = "호스트 키가 등록되지 않았다"


@dataclass(frozen=True)
class SshTarget:
    """ssh_targets 한 행. host·port 는 관리자가 정한 값(없으면 None), host_key 는 등록한 공개 키 한 줄."""

    kind: str
    key: str
    host: str | None = None
    port: int | None = None
    host_key: str | None = None
    fingerprint: str | None = None
    key_seen_ts: float | None = None


class TerminalTarget(BaseModel):
    """터미널 창이 먼저 읽는 접속 대상 (GET /api/v1/terminal/{kind}/{key})."""

    kind: Literal["gpu", "storage"]
    key: str
    display_name: str
    host: str | None = Field(
        description="접속할 주소. 관리자 주소, 없으면 보고된 IP. 쓸 수 있는 주소가 없으면 null"
    )
    port: int = Field(description="관리자 포트, 없으면 22")
    fingerprint: str | None = Field(description="등록한 호스트 키 지문 (SHA256:…). 없으면 null")
    available: bool
    reason: str | None = Field(description="열 수 없는 까닭. 열 수 있으면 null")


def parse_ip(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """IP 글자만 받는다 (호스트명은 None, DNS 를 묻지 않는다). IPv4-mapped IPv6 는 IPv4 로 바꾼다."""
    if not value:
        return None
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def in_networks(value: str | None, networks: list[str]) -> bool:
    """value 가 IP 이고 networks 중 하나 안인가. 버전(IPv4·IPv6)이 다른 망은 늘 밖이다."""
    ip = parse_ip(value)
    return ip is not None and any(ip in ipaddress.ip_network(n, strict=False) for n in networks)


def port_of(ssh: SshTarget | None) -> int:
    return ssh.port if ssh is not None and ssh.port else DEFAULT_PORT


def node_host(
    cfg: TerminalSection, reported_ip: str | None, ssh: SshTarget | None
) -> tuple[str | None, str | None]:
    """(접속할 주소, 쓸 수 없는 까닭). 관리자 주소가 있으면 그대로 쓴다. 호스트 키 등록도 같은 주소로 간다."""
    if ssh is not None and ssh.host:
        return ssh.host, None
    if not reported_ip:
        return None, NO_ADDRESS
    ip = parse_ip(reported_ip)
    if ip is None:
        return None, BAD_ADDRESS
    if not in_networks(str(ip), cfg.allowed_networks):
        return str(ip), BAD_ADDRESS
    return str(ip), None


def resolve(
    cfg: TerminalSection,
    *,
    kind: str,
    key: str,
    display_name: str,
    reported_ip: str | None,
    ssh: SshTarget | None,
    client_host: str | None,
    allowed: bool = True,
) -> TerminalTarget:
    """터미널을 열 수 있는가. 까닭은 먼저 걸린 하나: 설정 → 브라우저 주소 → 권한 → 노드 주소 → 호스트 키.

    client_host 는 서버가 본 브라우저의 접속 주소다 (X-Forwarded-For 는 보지 않는다). allowed 는 그 계정이 이 노드에
    사용(use) 수준인가다 (access.py). WebSocket 은 계정을 알기 전에 설정·브라우저 주소를 먼저 보므로 같은 순서다.
    """
    host, problem = node_host(cfg, reported_ip, ssh)
    pinned = ssh is not None and bool(ssh.host_key)
    if not cfg.enabled:
        reason = DISABLED
    elif not in_networks(client_host, cfg.allowed_clients):
        reason = OUTSIDE
    elif not allowed:
        reason = NO_ACCESS
    elif problem is not None:
        reason = problem
    elif not pinned:
        reason = NO_KEY
    else:
        reason = None
    return TerminalTarget(
        kind=kind,
        key=key,
        display_name=display_name,
        host=host,
        port=port_of(ssh),
        fingerprint=ssh.fingerprint if pinned else None,
        available=reason is None,
        reason=reason,
    )
