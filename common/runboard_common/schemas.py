"""RunBoard 에이전트 ↔ 서버 보고 스키마.

에이전트가 POST /api/v1/report 로 보내는 보고 JSON 을 pydantic 모델로 정의한다 (README_DEV.md '6. API').
에이전트는 보내기 전에, 서버는 받은 뒤에 같은 모델로 검증한다.

원칙:
- 에이전트는 사실만 보낸다. 소유자 판정은 서버가 한다.
- 수집할 수 없는 값은 0 이 아니라 None 이다. 왜 못 얻었는지는 errors 에 남긴다.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

SCHEMA_VERSION = 1

# 에이전트의 Docker 소켓 중계(docker-proxy)가 새 컨테이너에 붙이는 실행 계정 라벨.
# 이 라벨이 있으면 서버는 컨테이너 이름으로 소유자를 짐작하지 않는다
LAUNCHER_LABEL = "runboard.launcher"

ProcessType = Literal["C", "G", "C+G"]

# 노드의 Docker 컨테이너 목록(포트 현황·스토리지 컨테이너 현황)의 상한. 넘으면 서버가 422 로 거절한다
MAX_CONTAINERS = 256
MAX_CONTAINER_PORTS = 256  # 컨테이너 하나가 연 포트
MAX_CONTAINER_LABELS = 16
MAX_PORTS = 2048  # 보고 한 건의 포트 합계: 컨테이너가 연 포트 + 호스트가 듣는 포트
# 컨테이너 라벨 중 보고에 싣는 것. compose 프로젝트·서비스는 따로 싣는다
LABEL_PREFIX = "runboard."
COMPOSE_PROJECT_LABEL = "com.docker.compose.project"
COMPOSE_SERVICE_LABEL = "com.docker.compose.service"

LabelKey = Annotated[str, Field(min_length=1, max_length=128)]
LabelValue = Annotated[str, Field(max_length=256)]


class ContainerInfo(BaseModel):
    """프로세스가 속한 컨테이너. 에이전트가 cgroup 과 Docker 조회로 채운다."""

    id: str = Field(min_length=12, description="컨테이너 ID (전체 또는 12자 이상 접두)")
    name: str | None = None
    image: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)


class PortBinding(BaseModel):
    """컨테이너가 호스트에 연 포트 하나 (docker run -p). 호스트 포트가 없는 EXPOSE 는 넣지 않는다.

    도는 컨테이너는 Docker 가 실제로 묶은 것(GET /containers/json 의 Ports), 멈춘 컨테이너는 다시 시작하면 묶을
    것(HostConfig.PortBindings)이다. 멈춘 컨테이너의 주소가 비어 있으면(모든 주소) 0.0.0.0 으로 적는다.
    """

    host_ip: str = Field(max_length=64, description="묶인 주소. 0.0.0.0·:: 는 모든 주소")
    host_port: int = Field(ge=1, le=65535)
    container_port: int = Field(ge=1, le=65535)
    protocol: Literal["tcp", "udp", "sctp"] = "tcp"


class ContainerBrief(BaseModel):
    """노드의 Docker 컨테이너 하나. 멈춘 것도 넣는다 (GET /containers/json?all=1).

    GPU 노드는 이것만 보내고(포트 현황), 스토리지 노드는 상태·자원까지 더한 ContainerReport(storage.py)를 보낸다.
    라벨은 runboard. 으로 시작하는 것만 싣는다 (실행 계정 runboard.launcher, 소유자 runboard.owner 등).
    """

    id: str = Field(min_length=12, max_length=64, description="컨테이너 ID (전체 64자)")
    name: str = Field(min_length=1, max_length=128, description="앞의 / 를 뗀 이름")
    image: str = Field(max_length=256, description="만들 때 준 이미지 이름")
    state: str = Field(
        max_length=16,
        description="created·running·paused·restarting·removing·exited·dead",
    )
    network_mode: str | None = Field(
        default=None,
        max_length=64,
        description="HostConfig.NetworkMode: bridge·host·none·container:<id>·<네트워크 이름>",
    )
    compose_project: str | None = Field(default=None, max_length=128)
    compose_service: str | None = Field(default=None, max_length=128)
    labels: dict[LabelKey, LabelValue] = Field(
        default_factory=dict,
        max_length=MAX_CONTAINER_LABELS,
        description="runboard. 으로 시작하는 라벨만",
    )
    ports: list[PortBinding] = Field(default_factory=list, max_length=MAX_CONTAINER_PORTS)


class ListenPort(BaseModel):
    """호스트가 듣는 소켓 하나 (/proc/net/tcp·tcp6 의 LISTEN, udp·udp6 의 상대 없는 소켓). ss -tuln 과 같다.

    pid·command·container_id 는 root 로 도는 에이전트(스토리지)만 채운다. 비root(GPU 에이전트)는 다른 계정의
    프로세스를 읽지 못해 계정까지만 보낸다.
    """

    address: str = Field(max_length=64, description="묶인 주소. 0.0.0.0·:: 는 모든 주소")
    port: int = Field(ge=1, le=65535)
    protocol: Literal["tcp", "udp"]
    uid: int | None = Field(default=None, ge=0, description="소켓을 연 계정의 uid")
    user: str | None = Field(default=None, max_length=32, description="그 uid 의 계정 이름")
    pid: int | None = Field(default=None, ge=1, description="듣는 프로세스")
    command: str | None = Field(
        default=None,
        max_length=64,
        description="그 프로세스의 이름 (/proc/<pid>/comm. 인자는 없다)",
    )
    container_id: str | None = Field(
        default=None,
        min_length=12,
        max_length=64,
        description="그 프로세스가 속한 컨테이너 (호스트 네트워크 컨테이너)",
    )


def count_ports(containers: list[ContainerBrief] | None, listen: list[ListenPort] | None) -> int:
    return sum(len(c.ports) for c in containers or ()) + len(listen or ())


class ProcessReport(BaseModel):
    """GPU 를 점유 중인 프로세스 하나. 호스트 PID 네임스페이스 기준."""

    pid: int = Field(ge=1)
    ppid: int | None = None
    pgid: int | None = Field(default=None, description="프로세스 그룹 ID. 작업 묶음 키")
    type: ProcessType = "C"
    mem_used_mb: int | None = Field(default=None, ge=0, description="None = 수집 불가")
    util_sm: int | None = Field(default=None, ge=0, le=100, description="None = 수집 불가")
    exec_username: str | None = Field(default=None, description="실행 계정. 사실이며 소유자가 아님")
    exec_uid: int | None = None
    cmdline: str = Field(default="", max_length=200, description="마스킹·절단된 명령어")
    proc_start_ts: float | None = Field(default=None, description="프로세스 시작 시각 (epoch)")
    container: ContainerInfo | None = None


class GpuReport(BaseModel):
    index: int = Field(ge=0)
    uuid: str = Field(min_length=1)
    name: str
    mem_total_mb: int = Field(ge=0)
    mem_used_mb: int | None = Field(default=None, ge=0)
    util_gpu: int | None = Field(default=None, ge=0, le=100)
    util_mem: int | None = Field(default=None, ge=0, le=100)
    temp_c: int | None = None
    power_w: float | None = None
    power_limit_w: float | None = None
    mig_enabled: bool = False
    processes: list[ProcessReport] = Field(default_factory=list)


class NodeInfo(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    node_id: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description="재부팅·재설치 뒤에도 같은 노드임을 알리는 고정 식별자 (설치 때 만든 UUID 등). 없으면 name 이 식별자",
    )
    ip: str | None = None
    boot_id: str = Field(min_length=1, description="재부팅마다 바뀌는 식별자")
    driver_version: str | None = None
    cuda_version: str | None = None
    agent_version: str
    measured_ts: float = Field(description="에이전트가 수집한 시각 (epoch)")
    report_interval_s: float | None = Field(
        default=None,
        gt=0,
        description="다음 보고까지의 최대 간격(초). 동작 중 1초, 유휴 30초. 서버는 연결 판정에 더한다",
    )
    cpu_percent: float | None = None
    mem_used_mb: int | None = None
    mem_total_mb: int | None = None


class ReportError(BaseModel):
    """수집 실패·미지원 항목. UI 에서 '수집 불가' 와 건강 축 판정에 쓴다."""

    scope: str = Field(description='"node", "gpu:<index>", "gpu:<index>/pid:<pid>"')
    item: str = Field(description='"nvml_init", "process_util", "container", ...')
    code: str = Field(description='"NOT_SUPPORTED", "NO_PERMISSION", "ERROR"')
    message: str | None = None


class NodeReport(BaseModel):
    """에이전트가 보내는 보고 1건. 항상 노드의 최신 상태 전체다.

    주기는 적응형이다: GPU 동작 중 1초, 유휴 30초 (에이전트 설정). 그 값을 node.report_interval_s 에 적는다.
    """

    schema_version: int = SCHEMA_VERSION
    node: NodeInfo
    gpus: list[GpuReport] = Field(default_factory=list)
    errors: list[ReportError] = Field(default_factory=list)
    containers: list[ContainerBrief] | None = Field(
        default=None,
        max_length=MAX_CONTAINERS,
        description="Docker 컨테이너 전부 (포트 현황). 에이전트가 ports_interval 마다 새로 읽은 보고에만 싣는다. "
        "None = 이번 보고에서 읽지 않음 (listen_ports 가 있으면 Docker 를 읽지 못함), [] = 컨테이너 없음",
    )
    listen_ports: list[ListenPort] | None = Field(
        default=None,
        max_length=MAX_PORTS,
        description="호스트가 듣는 포트. containers 와 같은 때 싣는다. None = 이번 보고에서 읽지 않음",
    )

    @model_validator(mode="after")
    def _port_total(self) -> NodeReport:
        total = count_ports(self.containers, self.listen_ports)
        if total > MAX_PORTS:
            raise ValueError(f"포트가 {MAX_PORTS}개를 넘는다: {total}")
        return self
