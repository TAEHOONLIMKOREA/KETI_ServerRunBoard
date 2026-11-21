"""호스트가 듣는 포트 (서버별 포트 현황). 워커 스레드가 ports_interval(기본 30초)마다 /proc/net 을 읽는다.

읽기는 runboard_common.listen 이 한다. 스토리지 에이전트는 root 라 듣는 프로세스의 PID·이름과 그 프로세스가 속한
컨테이너(호스트 네트워크 컨테이너)까지 붙인다. 보고 루프는 가장 최근 것을 싣는다. 첫 바퀴 전에는 None 이다.
/proc/net/tcp 나 udp 를 읽지 못하면 (node, ports, ERROR) 를 남기고 읽은 것만 보낸다.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from runboard_common.listen import read_listen_ports
from runboard_common.schemas import ReportError
from runboard_storage_agent.workers import Worker


@dataclass(frozen=True)
class PortSnapshot:
    ports: tuple[dict[str, Any], ...] | None = None  # None = 아직 읽지 않음
    errors: tuple[ReportError, ...] = ()


class ListenWorker(Worker):
    name = "ports"

    def __init__(
        self,
        *,
        period: float,
        proc_root: str = "/proc",
        resolve: bool | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(period, clock=clock)
        self.proc_root = proc_root
        self.resolve = resolve
        self.snapshot = PortSnapshot()

    def run_pass(self) -> None:
        ports, failed = read_listen_ports(self.proc_root, self.resolve)
        errors: tuple[ReportError, ...] = ()
        if failed:
            message = f"읽지 못했다: {', '.join(failed)}"[:200]
            errors = (ReportError(scope="node", item="ports", code="ERROR", message=message),)
        self.snapshot = PortSnapshot(tuple(ports), errors)
