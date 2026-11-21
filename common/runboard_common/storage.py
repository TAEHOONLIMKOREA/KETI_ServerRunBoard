"""스토리지 에이전트 ↔ 서버 보고 스키마.

스토리지 에이전트(agent_storage)가 POST /api/v1/storage/report 로 보내는 보고 JSON 이다. GPU 보고(schemas.py)와
따로 둔다. 원칙은 같다: 에이전트는 사실만 보내고, 수집할 수 없는 값은 0 이 아니라 None 이며 사유는 errors 에 남긴다.

속도(…_bps, …_iops)는 직전 수집과의 차이를 그 사이 시간으로 나눈 값이다. 첫 수집에는 비교할 값이 없어 None 이다.
목록 길이는 MAX_ITEMS 까지다. 에이전트는 넘치는 항목을 잘라 내고 errors 에 (node, limit) 를 남긴다.

containers·docker·listen_ports 는 나중에 더한 선택 필드다. None 은 수집하지 않음(옛 에이전트, 설정으로 끔, Docker
소켓 없음, Docker 가 응답하지 않음), 빈 목록은 없음이다. 컨테이너 포트와 듣는 포트의 합은 MAX_PORTS 까지다.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from runboard_common.schemas import (
    MAX_CONTAINERS,
    MAX_PORTS,
    ContainerBrief,
    ListenPort,
    ReportError,
    count_ports,
)

STORAGE_SCHEMA_VERSION = 1

# 보고 한 건의 목록 길이 상한. 넘으면 서버가 422 로 거절한다
MAX_ITEMS = {"volumes": 512, "disks": 256, "arrays": 64, "nets": 64, "dirs": 256, "errors": 256}
MAX_ARRAY_DEVICES = 128
MAX_CONTAINER_MOUNTS = 32

DeviceName = Annotated[str, Field(min_length=1, max_length=64)]


class StorageNodeInfo(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    node_id: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description="재부팅·재설치 뒤에도 같은 노드임을 알리는 고정 식별자. 없으면 name 이 식별자",
    )
    ip: str | None = Field(default=None, max_length=64)
    boot_id: str = Field(min_length=1, max_length=64, description="재부팅마다 바뀌는 식별자")
    agent_version: str = Field(min_length=1, max_length=32)
    measured_ts: float = Field(description="에이전트가 수집한 시각 (epoch)")
    report_interval_s: float | None = Field(
        default=None, gt=0, description="다음 보고까지의 최대 간격(초). 서버는 연결 판정에 더한다"
    )
    os: str | None = Field(
        default=None, max_length=128, description='배포판 이름. 예: "Ubuntu 22.04.4 LTS"'
    )
    kernel: str | None = Field(default=None, max_length=128)
    uptime_s: float | None = Field(default=None, ge=0)
    cpu_percent: float | None = Field(default=None, ge=0, le=100)
    load_1m: float | None = Field(default=None, ge=0)
    mem_used_mb: int | None = Field(default=None, ge=0)
    mem_total_mb: int | None = Field(default=None, ge=0)


class VolumeReport(BaseModel):
    """마운트된 로컬 파일시스템 하나. 같은 장치(major:minor)가 여러 곳에 마운트돼 있으면 처음 것만 보낸다.

    NFS·CIFS 같은 네트워크 파일시스템은 보내지 않는다 (다른 노드의 용량이다).
    """

    mount: str = Field(min_length=1, max_length=256, description="마운트 위치")
    device: str = Field(max_length=256, description="/dev/md0 등. ZFS 는 데이터셋 이름 (tank/data)")
    fstype: str = Field(max_length=32)
    total_bytes: int = Field(ge=0)
    used_bytes: int = Field(ge=0)
    free_bytes: int = Field(ge=0, description="일반 계정이 쓸 수 있는 남은 용량 (df 의 Avail)")
    inodes_total: int | None = Field(
        default=None, ge=0, description="None = 파일시스템이 알려 주지 않음"
    )
    inodes_used: int | None = Field(default=None, ge=0)
    readonly: bool = Field(
        default=False, description="파일시스템 자체가 읽기 전용 (mountinfo 의 super options 가 ro)"
    )


class DiskReport(BaseModel):
    """물리 디스크 하나 (sda, nvme0n1). 파티션·md·dm 장치는 넣지 않는다."""

    name: str = Field(min_length=1, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    serial: str | None = Field(default=None, max_length=128)
    size_bytes: int | None = Field(default=None, ge=0)
    rotational: bool | None = Field(default=None, description="True = HDD, False = SSD·NVMe")
    read_bps: float | None = Field(default=None, ge=0)
    write_bps: float | None = Field(default=None, ge=0)
    read_iops: float | None = Field(default=None, ge=0)
    write_iops: float | None = Field(default=None, ge=0)
    busy_pct: float | None = Field(
        default=None, ge=0, le=100, description="장치가 I/O 를 처리한 시간 비율"
    )
    temp_c: int | None = None
    smart_health: Literal["passed", "failed"] | None = Field(
        default=None, description="smartctl 의 전체 판정. None = 수집하지 않음·수집 불가"
    )
    power_on_hours: int | None = Field(default=None, ge=0)
    reallocated_sectors: int | None = Field(default=None, ge=0, description="ATA 5")
    pending_sectors: int | None = Field(default=None, ge=0, description="ATA 197")
    media_errors: int | None = Field(default=None, ge=0, description="NVMe media_errors")


class ArrayReport(BaseModel):
    """소프트웨어 RAID(md) 하나나 ZFS 풀 하나. ZFS 풀의 name 은 그 풀 데이터셋 device 의 첫 마디와 같다."""

    name: str = Field(min_length=1, max_length=64, description="md0, tank")
    kind: Literal["md", "zfs"]
    level: str | None = Field(
        default=None,
        max_length=32,
        description="RAID 수준. md: md/level (raid1, raid5…), zfs: mirror·raidz1·raidz2·raidz3·draid·stripe·mixed",
    )
    state: str = Field(
        max_length=32,
        description="md: degraded 또는 md/array_state (clean, active…), zfs: zpool health (ONLINE, DEGRADED…)",
    )
    healthy: bool = Field(description="빠지거나 고장 난 장치가 없고 상태가 정상인가")
    size_bytes: int | None = Field(
        default=None,
        ge=0,
        description="md: 배열 크기, zfs: 쓸 수 있는 용량 (루트 데이터셋 used+avail)",
    )
    used_bytes: int | None = Field(
        default=None, ge=0, description="zfs: 루트 데이터셋 used (zfs list -d 0). md 는 None"
    )
    devices: list[DeviceName] = Field(
        default_factory=list, max_length=MAX_ARRAY_DEVICES, description="구성 장치"
    )
    failed_devices: list[DeviceName] = Field(
        default_factory=list, max_length=MAX_ARRAY_DEVICES, description="빠지거나 고장 난 장치"
    )
    sync_action: str | None = Field(
        default=None,
        max_length=32,
        description="진행 중인 작업: resync·recovery·check·repair·reshape·scrub·resilver. 없으면 None",
    )
    sync_pct: float | None = Field(default=None, ge=0, le=100)


class NetReport(BaseModel):
    """물리 네트워크 인터페이스 하나 (/sys/class/net/<이름>/device 가 있는 것). bond 묶음·브리지·VLAN 은 넣지 않는다."""

    name: str = Field(min_length=1, max_length=64)
    rx_bps: float | None = Field(default=None, ge=0)
    tx_bps: float | None = Field(default=None, ge=0)
    speed_mbps: int | None = Field(default=None, ge=0)
    up: bool | None = None


class DirUsage(BaseModel):
    """설정한 디렉터리의 사용량 (du). 오래 걸려 따로 주기를 두고 재므로 잰 시각을 같이 보낸다.

    du 의 실패·일부만 읽음은 error 에만 적고 보고의 errors 에는 넣지 않는다.
    """

    path: str = Field(min_length=1, max_length=256)
    used_bytes: int | None = Field(default=None, ge=0, description="None = 아직 재지 않았거나 실패")
    measured_ts: float | None = Field(default=None, description="잰 시각 (epoch)")
    error: str | None = Field(default=None, max_length=200)


class ContainerMount(BaseModel):
    """컨테이너의 마운트 하나 (GET /containers/json 의 Mounts)."""

    type: str | None = Field(default=None, max_length=16, description="bind·volume·tmpfs 등")
    source: str | None = Field(
        default=None,
        max_length=256,
        description="호스트 경로. 볼륨은 /var/lib/docker/volumes/<이름>/_data, tmpfs 는 None",
    )
    destination: str = Field(min_length=1, max_length=256, description="컨테이너 안 경로")
    name: str | None = Field(default=None, max_length=128, description="볼륨 이름 (type volume)")
    readonly: bool = False


class ContainerReport(ContainerBrief):
    """스토리지 노드의 컨테이너 하나: 목록·포트(ContainerBrief)에 상태·마운트·자원을 더한다.

    상태는 GET /containers/{id}/json 의 State·RestartCount·HostConfig.RestartPolicy 다. 자원은 cgroup v2 의
    cpu.stat·memory.current·memory.stat·memory.max·io.stat 에서 읽고, 도는 컨테이너만 있다. 읽지 못하면 None.
    """

    health: Literal["starting", "healthy", "unhealthy"] | None = Field(
        default=None, description="HEALTHCHECK 결과. 검사가 없으면 None"
    )
    created_ts: float | None = Field(default=None, description="만든 시각 (epoch)")
    started_ts: float | None = Field(default=None, description="마지막으로 시작한 시각")
    finished_ts: float | None = Field(default=None, description="마지막으로 끝난 시각")
    exit_code: int | None = Field(default=None, description="마지막 종료 코드")
    oom_killed: bool | None = Field(default=None, description="마지막 종료가 메모리 부족(OOM)인가")
    restart_count: int | None = Field(
        default=None, ge=0, description="재시작 정책으로 다시 띄운 횟수 (Docker 의 RestartCount)"
    )
    restart_policy: str | None = Field(
        default=None, max_length=32, description="no·always·unless-stopped·on-failure"
    )
    mounts: list[ContainerMount] = Field(default_factory=list, max_length=MAX_CONTAINER_MOUNTS)
    cpu_pct: float | None = Field(
        default=None, ge=0, description="코어 하나를 100 으로 본 CPU 사용률 (docker stats 와 같다)"
    )
    mem_used_bytes: int | None = Field(
        default=None,
        ge=0,
        description="memory.current 에서 inactive_file 을 뺀 값 (docker stats 와 같다)",
    )
    mem_limit_bytes: int | None = Field(
        default=None, ge=0, description="memory.max. 한도가 없거나 모르면 None"
    )
    read_bps: float | None = Field(default=None, ge=0, description="io.stat 의 rbytes 합의 속도")
    write_bps: float | None = Field(default=None, ge=0, description="io.stat 의 wbytes 합의 속도")


class DockerInfo(BaseModel):
    """노드의 Docker. 버전은 컨테이너 목록과 같이, 디스크 사용량(GET /system/df)은 느려서 따로 긴 주기로 읽는다."""

    version: str | None = Field(default=None, max_length=32, description="Docker Engine 버전")
    api_version: str | None = Field(default=None, max_length=16)
    images_bytes: int | None = Field(
        default=None, ge=0, description="이미지 전체 (겹치는 층은 한 번)"
    )
    containers_bytes: int | None = Field(
        default=None, ge=0, description="컨테이너의 쓰기 층 합 (SizeRw)"
    )
    volumes_bytes: int | None = Field(
        default=None, ge=0, description="볼륨 합. 크기를 모르는 볼륨은 뺀다"
    )
    build_cache_bytes: int | None = Field(default=None, ge=0)
    df_measured_ts: float | None = Field(
        default=None, description="디스크 사용량을 잰 시각 (epoch)"
    )


class StorageReport(BaseModel):
    """스토리지 에이전트가 보내는 보고 1건. 항상 노드의 최신 상태 전체다."""

    schema_version: int = STORAGE_SCHEMA_VERSION
    node: StorageNodeInfo
    volumes: list[VolumeReport] = Field(default_factory=list, max_length=MAX_ITEMS["volumes"])
    disks: list[DiskReport] = Field(default_factory=list, max_length=MAX_ITEMS["disks"])
    arrays: list[ArrayReport] = Field(default_factory=list, max_length=MAX_ITEMS["arrays"])
    nets: list[NetReport] = Field(default_factory=list, max_length=MAX_ITEMS["nets"])
    dirs: list[DirUsage] = Field(default_factory=list, max_length=MAX_ITEMS["dirs"])
    errors: list[ReportError] = Field(
        default_factory=list,
        max_length=MAX_ITEMS["errors"],
        description="scope: node·volume:<mount>·disk:<이름>·array:<이름>·net:<이름>·container:<이름>. "
        "code 가 NOT_SUPPORTED 인 것은 노드 상태를 경고로 올리지 않는다",
    )
    containers: list[ContainerReport] | None = Field(
        default=None,
        max_length=MAX_CONTAINERS,
        description="Docker 컨테이너 전부 (멈춘 것 포함). None = 수집하지 않음, [] = 컨테이너 없음",
    )
    docker: DockerInfo | None = Field(default=None, description="None = Docker 를 읽지 않음")
    listen_ports: list[ListenPort] | None = Field(
        default=None,
        max_length=MAX_PORTS,
        description="호스트가 듣는 포트 (ports_interval 마다 읽은 가장 최근 것). None = 읽지 않음",
    )

    @model_validator(mode="after")
    def _port_total(self) -> StorageReport:
        total = count_ports(self.containers, self.listen_ports)
        if total > MAX_PORTS:
            raise ValueError(f"포트가 {MAX_PORTS}개를 넘는다: {total}")
        return self
