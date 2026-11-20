"""스토리지 노드의 최신 상태 in-memory 와 열린 5분 버킷.

대시보드 조회는 여기만 읽는다. 보고는 늘 노드의 최신 상태 전체라 마지막 보고를 그대로 들고 있다.
엔진(storage/engine.py)이 GPU 엔진과 같은 락 안에서 고친다.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from runboard_common.storage import StorageNodeInfo, StorageReport
from runboard_server.storage.detector import RATES, CapacityRow


@dataclass
class Bucket:
    """열린 5분 버킷. 용량 행마다 버킷 안 마지막 used/free, 노드 속도마다 합과 수 (null 인 보고는 뺀다)."""

    ts: int  # 버킷 시작 (300 의 배수)
    capacity: dict[str, tuple[int, int]] = field(default_factory=dict)
    sums: dict[str, float] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    samples: int = 0  # 더한 보고 수

    def add(self, rows: Iterable[CapacityRow], rates: dict[str, float | None]) -> None:
        self.samples += 1
        for row in rows:
            self.capacity[row.id] = (row.used_bytes, row.free_bytes)
        for name, value in rates.items():
            if value is not None:
                self.sums[name] = self.sums.get(name, 0.0) + value
                self.counts[name] = self.counts.get(name, 0) + 1

    def means(self) -> dict[str, float | None]:
        """속도마다 평균. 버킷 안 보고가 전부 null 이면 None."""
        return {
            name: self.sums[name] / self.counts[name] if self.counts.get(name) else None
            for name in RATES
        }


@dataclass
class StorageNodeState:
    key: str
    report: StorageReport  # 마지막 보고. 재시작 복원은 storage_nodes.last_report 에서 읽는다
    first_seen: float
    received_ts: float
    measured_ts: float
    clock_skew_s: float = 0.0
    clock_skew_flag: bool = False
    conn_status: str = "online"
    display_name: str | None = None  # 화면 이름. 처음 보면 엔진이 Storage_n 을 붙인다
    seq: int | None = None  # 처음 본 순서 (스토리지 노드끼리)
    # 호스트명·IP·부팅 ID·에이전트 버전이 바뀌어 persist 간격을 기다리지 않고 노드 행을 쓴다
    info_dirty: bool = False
    # 노드 행을 마지막으로 쓴 수신 시각. 0 이면 아직이다 (복원 뒤 첫 보고도 쓴다)
    last_persist_ts: float = 0.0
    bucket: Bucket | None = None  # 열린 5분 버킷. DB 없이 돌면 늘 None
    # 컨테이너 ID → (시각, 재시작 횟수) 바뀐 때만 (detector.track_restarts). 재시작하면 비어서 시작한다
    restarts: dict[str, list[tuple[float, int]]] = field(default_factory=dict)

    @property
    def info(self) -> StorageNodeInfo:
        return self.report.node
