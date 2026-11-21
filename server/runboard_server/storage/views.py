"""스토리지 API 응답 모델 (/api/v1/storage). 엔진이 만들고 라우터가 그대로 돌려준다. 프론트는 이 모양에 의존한다.

바이트는 정수, 속도는 바이트/초다. 사용률은 df 처럼 used/(used+free)·100 이다. 항목마다 건강은 health
(ok | warn | crit) 이고, 어레이의 level 은 RAID 수준 그대로다.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from runboard_common.schemas import ReportError
from runboard_common.storage import (
    ArrayReport,
    ContainerReport,
    DirUsage,
    DiskReport,
    DockerInfo,
    NetReport,
    VolumeReport,
)
from runboard_server.ports import PortOut
from runboard_server.views import AccessLevel, NoticeOut

Health = Literal["ok", "warn", "crit"]


class StorageCapacityOut(BaseModel):
    """카드의 용량 한 줄: ZFS 가 아닌 볼륨 하나 또는 ZFS 풀 하나."""

    id: str = Field(
        description="볼륨은 마운트 위치, ZFS 풀은 'zfs:<풀>'. 이력의 용량 행 id 와 같다"
    )
    label: str = Field(description="마운트 위치 또는 풀 이름")
    kind: Literal["volume", "zfs_pool"]
    device: str = Field(description="볼륨은 장치(/dev/md0), ZFS 풀은 풀 이름")
    fstype: str
    used_bytes: int
    free_bytes: int
    size_bytes: int = Field(description="used + free. 예약 블록은 빠진다")
    used_pct: float = Field(description="used/size·100. size 가 0 이면 0")
    inodes_pct: float | None = Field(description="볼륨만. 파일시스템이 알려 주지 않으면 null")
    readonly: bool
    health: Health


class StorageVolumeOut(VolumeReport):
    """볼륨 표의 한 줄 (ZFS 데이터셋 포함). total_bytes 는 예약 블록까지 든 전체다."""

    used_pct: float = Field(description="used/(used+free)·100. 둘 다 0 이면 0")
    inodes_pct: float | None
    health: Health
    containers: list[str] = Field(
        default_factory=list,
        description="이 볼륨에 호스트 경로를 마운트한 컨테이너 이름 (노드 상세에서만 채운다)",
    )


class StorageDiskOut(DiskReport):
    health: Health


class StorageArrayOut(ArrayReport):
    health: Health


class StorageContainerOut(ContainerReport):
    """컨테이너 표의 한 줄. 보고 값에 감시 여부와 판정을 더한다."""

    launcher: str | None = Field(description="만든 계정 (runboard.launcher 라벨)")
    watched: bool = Field(
        description="감시 대상인가 (관리자가 켠다). 감시 대상이 멈추면 컨테이너 중지"
    )
    restarts_recent: int = Field(description="최근 10분 동안 늘어난 재시작 횟수")
    flags: list[str] = Field(
        description="이 컨테이너의 뱃지: 컨테이너 중지·재시작 반복·컨테이너 이상·메모리 부족 종료"
    )
    level: Health = Field(
        description="flags 로 정한 건강. 컨테이너 중지는 crit, 그 밖의 뱃지는 warn"
    )


class StorageContainerSummary(BaseModel):
    """카드의 컨테이너 한 줄. 실행 중이 아닌 것은 모두 중지로 센다 (exited·created·paused·restarting·dead)."""

    total: int
    running: int
    stopped: int
    watched: int = Field(description="감시 대상 수 (목록에 없는 것 포함)")
    watched_down: int = Field(description="감시 대상 중 실행 중임을 확인하지 못한 수")
    flagged: int = Field(description="뱃지가 붙은 컨테이너 수")


class StorageNodeOut(BaseModel):
    kind: Literal["storage"] = "storage"
    key: str = Field(description="노드 식별자. 에이전트 node_id, 없으면 노드 이름. API 경로에 쓴다")
    display_name: str = Field(description="화면 이름. 처음 보고한 순서대로 Storage_n 을 자동 배정")
    hostname: str
    node_id: str | None
    ip: str | None
    conn_status: str
    last_received_ts: float
    last_measured_ts: float
    age_s: float
    report_interval_s: float | None
    clock_skew_s: float
    clock_skew_flag: bool
    boot_id: str
    agent_version: str
    os: str | None
    kernel: str | None
    uptime_s: float | None
    cpu_percent: float | None
    load_1m: float | None
    mem_used_mb: int | None
    mem_total_mb: int | None
    size_bytes: int = Field(description="용량 행 합계")
    used_bytes: int
    free_bytes: int
    used_pct: float | None = Field(
        description="used/size·100. 용량 행이 없거나 size 가 0 이면 null"
    )
    read_bps: float | None = Field(description="디스크 읽기의 합. 디스크가 전부 null 이면 null")
    write_bps: float | None
    rx_bps: float | None = Field(description="NIC 수신의 합. NIC 가 전부 null 이면 null")
    tx_bps: float | None
    health: Health
    badges: list[str]
    errors: list[ReportError]
    capacity: list[StorageCapacityOut] = Field(description="볼륨(보고 순서) 다음에 ZFS 풀")
    volumes: list[StorageVolumeOut]
    disks: list[StorageDiskOut]
    arrays: list[StorageArrayOut]
    nets: list[NetReport]
    dirs: list[DirUsage]
    container_summary: StorageContainerSummary | None = Field(
        default=None,
        description="null 이면 컨테이너를 수집하지 않는 노드 (옛 에이전트, 끔, Docker 없음·읽지 못함)",
    )
    containers: list[StorageContainerOut] | None = Field(
        default=None,
        description="컨테이너 전부. 노드 상세(/nodes/{key})에서만 채우고 개요에서는 null 이다",
    )
    watched_missing: list[str] = Field(
        default_factory=list,
        description="감시 대상인데 목록에 없는(또는 Docker 를 읽지 못해 확인 못 한) 이름. 노드 상세에서만 채운다",
    )
    docker: DockerInfo | None = Field(default=None, description="Docker 버전과 디스크 사용량")
    port_count: int | None = Field(
        default=None,
        description="지금 밖에 연 포트 수 ((포트, 프로토콜) 수). null 이면 포트를 읽지 않는 노드",
    )
    ports_read_ts: float | None = Field(default=None, description="포트를 마지막으로 읽은 시각")
    ports: list[PortOut] | None = Field(
        default=None, description="포트 표. 노드 상세(/nodes/{key})에서만 채운다"
    )
    access: AccessLevel = Field(
        default="use", description="이 노드에 대한 내 수준. view 는 보기만, use 는 터미널도 연다"
    )


class StorageSummary(BaseModel):
    """끊긴 노드도 마지막 값으로 센다."""

    nodes: int
    nodes_offline: int
    nodes_warn: int
    nodes_crit: int
    size_bytes: int
    used_bytes: int
    free_bytes: int


class StorageOverviewOut(BaseModel):
    generated_ts: float
    summary: StorageSummary
    nodes: list[StorageNodeOut] = Field(description="처음 본 순서(seq)")
    notices: list[NoticeOut] = Field(description="GPU overview 의 notices 와 같은 목록")


class StorageCapacityPoint(BaseModel):
    """칸의 마지막 값. 데이터가 없는 칸은 값이 전부 null 이다."""

    ts: int
    used_bytes: int | None
    free_bytes: int | None
    size_bytes: int | None
    used_pct: float | None


class StorageCapacitySeries(BaseModel):
    id: str
    label: str
    points: list[StorageCapacityPoint]


class StorageIoPoint(BaseModel):
    """칸의 평균 속도 (바이트/초). 데이터가 없는 칸은 null 이다."""

    ts: int
    read_bps: float | None
    write_bps: float | None
    rx_bps: float | None
    tx_bps: float | None


class StorageHistoryOut(BaseModel):
    key: str
    display_name: str
    range: str = Field(description="24h | 7d")
    step_s: int = Field(description="점 간격(초). 24h 는 300 (288점), 7d 는 3600 (168점)")
    from_ts: int = Field(description="첫 점의 구간 시작")
    to_ts: int = Field(description="마지막 점의 구간 끝. 닫힌 구간까지만 담는다")
    capacity: list[StorageCapacitySeries] = Field(
        description="범위 안에 샘플이 하나라도 있는 용량 행, id 순. 점은 빈 칸 없이 고정 격자"
    )
    io: list[StorageIoPoint] = Field(description="노드 전체 속도. 빈 칸 없이 고정 격자")
