"""SQLAlchemy 모델. 서버가 시작할 때 create_all 로 없는 표를 만들고 Repository._migrate 가 빠진 열과
인덱스를 더한다. Alembic 은 쓰지 않는다.

작업·세션 ID 는 정수 autoincrement 가 아니라 uuid4 hex 문자열이다.
메모리에서 먼저 만들고 DB 왕복 없이 연결하기 위해서다.
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class Base(DeclarativeBase):
    pass


class Clipped(TypeDecorator):
    """길이를 넘는 문자열을 잘라서 쓰는 VARCHAR(n).

    PostgreSQL 은 길이를 넘는 값이 하나라도 있으면 그 트랜잭션 전체를 거부한다.
    컨테이너 이름·이미지·라벨처럼 에이전트가 길이 제한 없이 보내는 표시용 열에만 쓴다. 식별자 열은 자르지 않는다.
    """

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return value[: self.impl.length] if value else value


class NodeRow(Base):
    __tablename__ = "nodes"

    name: Mapped[str] = mapped_column(
        String(64), primary_key=True
    )  # 식별자: 에이전트 node_id, 없으면 노드 이름
    hostname: Mapped[str | None] = mapped_column(String(64))  # 에이전트가 보고한 이름
    display_name: Mapped[str | None] = mapped_column(String(64))  # 화면 이름. 처음 보면 Server_n
    seq: Mapped[int | None] = mapped_column(Integer)  # 처음 본 순서
    ip: Mapped[str | None] = mapped_column(String(64))
    boot_id: Mapped[str | None] = mapped_column(String(64))
    driver_version: Mapped[str | None] = mapped_column(String(32))
    cuda_version: Mapped[str | None] = mapped_column(String(32))
    agent_version: Mapped[str | None] = mapped_column(String(32))
    first_seen: Mapped[float] = mapped_column(Float)
    last_received_ts: Mapped[float] = mapped_column(Float)
    last_measured_ts: Mapped[float] = mapped_column(Float)
    clock_skew_s: Mapped[float] = mapped_column(Float, default=0.0)
    conn_status: Mapped[str] = mapped_column(String(16), default="online")


class GpuRow(Base):
    __tablename__ = "gpus"

    uuid: Mapped[str] = mapped_column(String(80), primary_key=True)
    node_name: Mapped[str] = mapped_column(ForeignKey("nodes.name"), index=True)
    index: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(128))
    memory_total_mb: Mapped[int] = mapped_column(Integer)
    mig_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen: Mapped[float] = mapped_column(Float)


class GpuSampleRow(Base):
    __tablename__ = "gpu_samples"
    __table_args__ = (
        Index("ix_gpu_samples_gpu_ts", "gpu_uuid", "ts"),
        # 5분 집계와 보존 정리는 GPU 구분 없이 시각 범위로 읽고 지운다
        Index("ix_gpu_samples_ts", "ts"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    gpu_uuid: Mapped[str] = mapped_column(String(80))
    ts: Mapped[float] = mapped_column(Float)
    received_ts: Mapped[float] = mapped_column(Float)
    util_gpu: Mapped[int | None] = mapped_column(Integer)
    util_mem: Mapped[int | None] = mapped_column(Integer)
    mem_used_mb: Mapped[int | None] = mapped_column(Integer)
    temp_c: Mapped[int | None] = mapped_column(Integer)
    power_w: Mapped[float | None] = mapped_column(Float)
    # 저장 시점에 이 GPU 에 열린 세션이 있었는가. 열을 추가하기 전 샘플은 NULL
    occupied: Mapped[bool | None] = mapped_column(Boolean)


class GpuSample5mRow(Base):
    """5분 집계. 엔진이 닫힌 버킷마다 원본 샘플을 GPU 별로 묶어 쓴다 (core/history.py).

    값의 이름은 history.Point 와 같다. 1시간 이력은 이 행들을 samples 로 가중해 다시 묶는다.
    """

    __tablename__ = "gpu_samples_5m"
    # 보존 정리와 집계를 이어 할 위치는 GPU 구분 없이 bucket_ts 로 찾는다
    __table_args__ = (Index("ix_gpu_samples_5m_bucket", "bucket_ts"),)

    gpu_uuid: Mapped[str] = mapped_column(String(80), primary_key=True)
    # 버킷 시작 (epoch 초, 300 의 배수). 정수라서 실수와 비교하면 인덱스를 못 쓴다 (repo._bucket_bound)
    bucket_ts: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    util_avg: Mapped[float | None] = mapped_column(Float)
    util_max: Mapped[int | None] = mapped_column(Integer)
    mem_avg_mb: Mapped[float | None] = mapped_column(Float)
    mem_max_mb: Mapped[int | None] = mapped_column(Integer)
    temp_max: Mapped[int | None] = mapped_column(Integer)
    power_avg: Mapped[float | None] = mapped_column(Float)
    occupied_ratio: Mapped[float | None] = mapped_column(Float)  # 열린 세션이 있던 샘플의 비율
    samples: Mapped[int] = mapped_column(Integer)  # 묶은 원본 샘플 수


class WorkloadRow(Base):
    __tablename__ = "workloads"
    __table_args__ = (
        Index("ix_workloads_owner_first_seen", "owner", "first_seen"),
        Index("ix_workloads_project_first_seen", "project", "first_seen"),
        Index("ix_workloads_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(160), index=True)
    node: Mapped[str] = mapped_column(String(64), index=True)
    type: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(Clipped(200))
    container_id: Mapped[str | None] = mapped_column(String(80))
    container_name: Mapped[str | None] = mapped_column(Clipped(200))
    image: Mapped[str | None] = mapped_column(Clipped(300))
    project: Mapped[str | None] = mapped_column(Clipped(100))  # 라벨 값
    job: Mapped[str | None] = mapped_column(Clipped(100))  # 라벨 값
    owner: Mapped[str | None] = mapped_column(Clipped(64))  # 미등록 라벨 소유자는 원문 그대로 온다
    owner_source: Mapped[str] = mapped_column(String(16), default="none")
    service_name: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    first_seen: Mapped[float] = mapped_column(Float)
    last_seen: Mapped[float] = mapped_column(Float)
    end_ts: Mapped[float | None] = mapped_column(Float)


class SessionRow(Base):
    __tablename__ = "gpu_sessions"
    __table_args__ = (
        # 프로세스 하나에 열린 세션은 하나. 끝난 세션은 같은 키가 또 있을 수 있다: 노드를 지운 뒤 다시
        # 등록되거나 24시간 넘게 끊겼다 돌아왔는데 같은 프로세스가 아직 돌고 있으면 새 세션으로 시작한다
        Index(
            "uq_session_open_key",
            "gpu_uuid",
            "boot_id",
            "pid",
            "proc_start_ts",
            unique=True,
            postgresql_where=text("status <> 'ended'"),
        ),
        Index("ix_sessions_gpu_start", "gpu_uuid", "start_ts"),
        Index("ix_sessions_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workload_id: Mapped[str] = mapped_column(ForeignKey("workloads.id"), index=True)
    node: Mapped[str] = mapped_column(String(64), index=True)
    gpu_uuid: Mapped[str] = mapped_column(String(80))
    boot_id: Mapped[str] = mapped_column(String(64))
    pid: Mapped[int] = mapped_column(Integer)
    proc_start_ts: Mapped[float | None] = mapped_column(Float)
    exec_username: Mapped[str | None] = mapped_column(String(64))
    exec_uid: Mapped[int | None] = mapped_column(Integer)
    cmdline: Mapped[str] = mapped_column(Text, default="")
    proc_type: Mapped[str] = mapped_column(String(4), default="C")
    status: Mapped[str] = mapped_column(String(16))
    start_ts: Mapped[float] = mapped_column(Float)
    last_seen_ts: Mapped[float] = mapped_column(Float)
    end_ts: Mapped[float | None] = mapped_column(Float)
    ended_reason: Mapped[str | None] = mapped_column(String(32))
    unknown_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    unknown_since: Mapped[float | None] = mapped_column(Float)
    miss_count: Mapped[int] = mapped_column(Integer, default=0)
    mem_used_mb: Mapped[int | None] = mapped_column(Integer)
    mem_max_mb: Mapped[int] = mapped_column(Integer, default=0)
    mem_gb_hours: Mapped[float] = mapped_column(Float, default=0.0)
    util_sm: Mapped[int | None] = mapped_column(Integer)
    util_sum: Mapped[float] = mapped_column(Float, default=0.0)
    util_samples: Mapped[int] = mapped_column(Integer, default=0)


# ---------------------------------------------------------------------- 스토리지 노드 (storage/)


class StorageNodeRow(Base):
    """스토리지 노드. last_report 에 마지막 보고 전체(StorageReport JSON)를 두어 재시작 뒤에도 마지막 값을 보인다.

    식별자 말고는 에이전트가 보낸 글자라 Clipped 다. ip 는 IP 주소로 읽히는 값만 둔다 (아니면 NULL).
    """

    __tablename__ = "storage_nodes"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)  # 에이전트 node_id, 없으면 이름
    hostname: Mapped[str | None] = mapped_column(Clipped(64))
    display_name: Mapped[str | None] = mapped_column(Clipped(64))  # 화면 이름. 처음 보면 Storage_n
    seq: Mapped[int | None] = mapped_column(Integer)  # 처음 본 순서 (스토리지끼리)
    ip: Mapped[str | None] = mapped_column(Clipped(64))
    boot_id: Mapped[str | None] = mapped_column(Clipped(64))
    agent_version: Mapped[str | None] = mapped_column(Clipped(32))
    first_seen: Mapped[float] = mapped_column(Float)
    last_received_ts: Mapped[float] = mapped_column(Float)
    last_measured_ts: Mapped[float] = mapped_column(Float)
    clock_skew_s: Mapped[float] = mapped_column(Float, default=0.0)
    conn_status: Mapped[str] = mapped_column(Clipped(16), default="online")
    last_report: Mapped[dict | None] = mapped_column(JSON)  # StorageReport.model_dump(mode="json")


class StorageCapacitySampleRow(Base):
    """용량 행(볼륨 하나나 ZFS 풀 하나)의 5분 버킷. 버킷 안 마지막 보고의 값이다 (엔진이 버킷을 닫을 때 쓴다).

    cap_id 는 볼륨이면 마운트 위치, ZFS 풀이면 'zfs:<풀>' 이다.
    """

    __tablename__ = "storage_capacity_samples"
    # 보존 정리는 노드 구분 없이 bucket_ts 로 지운다
    __table_args__ = (Index("ix_storage_capacity_samples_bucket", "bucket_ts"),)

    node: Mapped[str] = mapped_column(String(64), primary_key=True)
    bucket_ts: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # 300 의 배수
    cap_id: Mapped[str] = mapped_column(String(260), primary_key=True)
    used_bytes: Mapped[int] = mapped_column(BigInteger)
    free_bytes: Mapped[int] = mapped_column(BigInteger)


class StorageIoSampleRow(Base):
    """노드 전체 속도(디스크 읽기·쓰기 합, NIC 수신·송신 합)의 5분 버킷. 값은 버킷 안 보고들의 평균이다.

    지표마다 null 인 보고는 빼고 평균한다. samples 는 버킷의 보고 수로, 1시간으로 묶을 때 가중치다.
    """

    __tablename__ = "storage_io_samples"
    __table_args__ = (Index("ix_storage_io_samples_bucket", "bucket_ts"),)

    node: Mapped[str] = mapped_column(String(64), primary_key=True)
    bucket_ts: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    read_bps: Mapped[float | None] = mapped_column(Float)
    write_bps: Mapped[float | None] = mapped_column(Float)
    rx_bps: Mapped[float | None] = mapped_column(Float)
    tx_bps: Mapped[float | None] = mapped_column(Float)
    samples: Mapped[int] = mapped_column(Integer)


class StorageWatchedContainerRow(Base):
    """스토리지 노드의 감시 대상 컨테이너. 이름으로 가리킨다 (다시 만들면 ID 가 바뀐다). 관리자가 컨테이너 표에서 켠다.

    감시 대상이 실행 중이 아니거나 목록에서 사라지면 '컨테이너 중지' 뱃지가 붙는다. 노드를 지우면 이 행도 지운다.
    """

    __tablename__ = "storage_watched_containers"

    node_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    added_ts: Mapped[float] = mapped_column(Float)
    added_by: Mapped[str | None] = mapped_column(String(32))  # 켠 관리자의 login_id


# ---------------------------------------------------------------------- 노드 터미널 (terminal/)


class SshTargetRow(Base):
    """노드 터미널의 SSH 접속 정보. 관리자가 정한 주소·포트와 관리자가 등록한 호스트 키.

    호스트 키는 노드(종류·식별자)에 붙는다. 보고된 IP 나 관리자 주소가 바뀌어도 그대로라 다른 키를 내는 서버는
    거부된다. 노드를 지우면 이 행도 지운다.
    """

    __tablename__ = "ssh_targets"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # gpu | storage
    key: Mapped[str] = mapped_column(String(64), primary_key=True)  # 노드 식별자
    host: Mapped[str | None] = mapped_column(String(255))  # 관리자 주소. NULL 이면 보고된 IP
    port: Mapped[int | None] = mapped_column(Integer)  # NULL 이면 22
    host_key: Mapped[str | None] = mapped_column(Text)  # 등록한 OpenSSH 공개 키 한 줄
    fingerprint: Mapped[str | None] = mapped_column(String(100))  # SHA256:…
    key_seen_ts: Mapped[float | None] = mapped_column(Float)  # 키를 등록한 시각


# ---------------------------------------------------------------------- 등록 정보 (registry.py)


class UserRow(Base):
    """등록 사용자. position 순서대로 앞 8명이 대시보드 고유색을 받는다.

    account_id 는 이 사용자(Linux 계정)에 연결된 로그인 계정이다. 계정 하나에 사용자 하나이고(유일 인덱스, NULL 은 여럿),
    계정을 지우면 비워진다. 관리 API PUT /admin/users/{username}/account 로만 바꾼다.
    """

    __tablename__ = "users"
    __table_args__ = (Index("uq_users_account", "account_id", unique=True),)

    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String(64))
    email: Mapped[str | None] = mapped_column(String(128))
    slack_id: Mapped[str | None] = mapped_column(String(64))
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)
    position: Mapped[int] = mapped_column(Integer, default=0)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id", ondelete="SET NULL"))


class ServiceRow(Base):
    """공용 서비스 레지스트리. id 순서대로 매칭해서 먼저 맞는 것이 이긴다. 담당자를 지우면 담당자만 비운다."""

    __tablename__ = "services"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    match_exec_account: Mapped[str | None] = mapped_column(String(64))
    match_container_pattern: Mapped[str | None] = mapped_column(String(200))
    match_image_pattern: Mapped[str | None] = mapped_column(String(200))
    owner: Mapped[str | None] = mapped_column(ForeignKey("users.username", ondelete="SET NULL"))
    idle_exempt: Mapped[bool] = mapped_column(Boolean, default=True)


# ---------------------------------------------------------------------- 공지 (notices.py)


class NoticeRow(Base):
    """헤더 아래 공지 배너. until 이 지나면 화면에서 내려가고 행은 지울 때까지 남는다."""

    __tablename__ = "notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    text: Mapped[str] = mapped_column(String(200))
    level: Mapped[str] = mapped_column(String(16))  # info | warning
    until: Mapped[float | None] = mapped_column(Float)  # NULL 이면 지울 때까지 보인다
    created_ts: Mapped[float] = mapped_column(Float)


# ---------------------------------------------------------------------- 계정·세션 (accounts.py)


class AccountRow(Base):
    """로그인 계정. 역할 pending(대기자)·user(이용자)·admin(관리자). 비밀번호는 scrypt 해시만 둔다."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    login_id: Mapped[str] = mapped_column(String(32), unique=True)  # 영문 소문자·숫자
    password_hash: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(64))
    affiliation: Mapped[str] = mapped_column(String(100))  # 소속
    email: Mapped[str | None] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(16))  # pending | user | admin
    created_ts: Mapped[float] = mapped_column(Float)
    approved_ts: Mapped[float | None] = mapped_column(Float)  # user·admin 로 올린 시각
    approved_by: Mapped[str | None] = mapped_column(String(32))  # 올린 관리자의 login_id
    last_login_ts: Mapped[float | None] = mapped_column(Float)


class AuthSessionRow(Base):
    """로그인 세션. 토큰 원문은 두지 않고 sha256 hex 만 둔다. 계정이 지워지면 함께 지워진다."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("ix_auth_sessions_account", "account_id"),
        Index("ix_auth_sessions_expires", "expires_ts"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 hex
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    created_ts: Mapped[float] = mapped_column(Float)
    last_seen_ts: Mapped[float] = mapped_column(Float)
    expires_ts: Mapped[float] = mapped_column(Float)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(Clipped(200))


# ---------------------------------------------------------------------- 서버별 권한 (access.py)


class GroupRow(Base):
    """서버를 함께 보유하는 단위 (팀, 과제). builtin 은 '전체' 그룹 하나뿐이고 승인된 계정 모두가 구성원이다
    (group_members 에 행을 두지 않는다). 이름은 대소문자를 가리지 않고 겹치지 않는다 (관리 API 가 본다).
    """

    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    note: Mapped[str | None] = mapped_column(String(200))
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_ts: Mapped[float] = mapped_column(Float)


class GroupMemberRow(Base):
    """그룹의 구성원 (로그인 계정). 그룹이나 계정을 지우면 함께 지워진다."""

    __tablename__ = "group_members"
    __table_args__ = (Index("ix_group_members_account", "account_id"),)

    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    added_ts: Mapped[float] = mapped_column(Float)
    added_by: Mapped[str | None] = mapped_column(String(32))  # 넣은 관리자의 login_id


class GroupNodeRow(Base):
    """그룹에 배정한 노드와 수준 (view 보기, use 사용). 노드는 (종류, 식별자)로 가리킨다.

    GPU 노드와 스토리지 노드가 다른 표라 외래 키가 없다. 노드를 지울 때 저장소가 노드 행과 한 트랜잭션에서 지운다
    (같은 식별자로 다시 등록되는 노드가 권한을 이어받지 않게).
    """

    __tablename__ = "group_nodes"
    __table_args__ = (Index("ix_group_nodes_node", "kind", "node_key"),)

    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # gpu | storage
    node_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    level: Mapped[str] = mapped_column(String(8))  # view | use
    added_ts: Mapped[float] = mapped_column(Float)
    added_by: Mapped[str | None] = mapped_column(String(32))
