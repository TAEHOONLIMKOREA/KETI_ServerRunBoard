"""서버 테스트 공용 픽스처. fake 수집기 시나리오(agent_gpu/runboard_agent/collector/fake.py)에 맞춘 설정과 등록 정보.

스토리지 보고는 storage_report 가 스키마(runboard_common.storage)로 바로 만든다. 스토리지 에이전트 패키지는
서버와 따로 설치되므로 import 하지 않는다.

DB 테스트는 PostgreSQL 에서 돈다. RUNBOARD_TEST_DB_URL(접속 URL, DB 이름은 아무것이나)의 서버에
runboard_test_<pid> DB 를 만들고 끝나면 지운다. CREATEDB 권한이 있어야 한다 (없으면 오류로 끝난다).
RUNBOARD_TEST_DB_URL 이 없으면 DB 테스트는 건너뛴다.
"""

import hashlib
import os

import pytest
from sqlalchemy import create_engine, make_url, text

from runboard_agent.collector.fake import FakeCollector
from runboard_common.schemas import NodeReport
from runboard_common.storage import (
    ArrayReport,
    DirUsage,
    DiskReport,
    NetReport,
    StorageNodeInfo,
    StorageReport,
    VolumeReport,
)
from runboard_server.access import BUILTIN_NAME, GroupEntry, GroupNode
from runboard_server.accounts import Account
from runboard_server.api.accounts import current_account
from runboard_server.config import AuthSection, ServerConfig, ServerSection
from runboard_server.db.models import Base
from runboard_server.db.repo import Repository
from runboard_server.registry import (
    Registry,
    ServiceEntry,
    ServiceFields,
    UserEntry,
)

T0 = 1_760_600_000.0


def make_config(**overrides) -> ServerConfig:
    cfg = ServerConfig(
        server=ServerSection(persist_interval_s=30),
        auth=AuthSection(
            node_tokens={
                "fake01": "dev-token-fake01",
                "gpu01": "sha256:" + hashlib.sha256(b"dev-token-gpu01").hexdigest(),
            }
        ),
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def make_registry() -> Registry:
    return Registry(
        users=[
            UserEntry(username="taehoon", display_name="임태훈", aliases=["th"]),
            UserEntry(username="minsu", display_name="김민수"),
            UserEntry(username="jihye"),
        ],
        services=[
            ServiceEntry(id=1, name="ollama", match_exec_account="ollama", owner="taehoon"),
            ServiceEntry(
                id=2,
                name="vllm",
                match_container_pattern="^vllm",
                match_image_pattern="vllm/vllm-openai",
                owner=None,
            ),
        ],
    )


def _authorize(app, role: str = "admin", **overrides) -> Account:
    """app 의 current_account 를 덮어써 로그인을 흉내 낸다. 실제 로그인·토큰은 test_accounts 에서 따로 본다."""
    account = Account(
        id=overrides.pop("id", 1),
        login_id=overrides.pop("login_id", "admin"),
        name=overrides.pop("name", "관리자"),
        affiliation=overrides.pop("affiliation", "KETI"),
        email=overrides.pop("email", None),
        role=role,
        created_ts=overrides.pop("created_ts", T0),
        approved_ts=overrides.pop("approved_ts", None),
        approved_by=overrides.pop("approved_by", None),
        last_login_ts=overrides.pop("last_login_ts", None),
    )
    for key, value in overrides.items():
        setattr(account, key, value)
    app.dependency_overrides[current_account] = lambda: account
    return account


@pytest.fixture
def authorize():
    """app, role 로 로그인을 흉내 내는 함수. 역할 문(require_user·require_admin)을 지나게 한다."""
    return _authorize


def _share(app, kind: str, key: str, level: str = "use") -> None:
    """노드를 '전체' 그룹에 넣는다 (승인된 계정 모두가 본다). 처음 보고한 노드는 미배정이라 이용자에게 보이지 않는다.

    DB 가 있으면 관리 API 와 같은 저장소 메서드로 쓰고 다시 읽는다. 없으면 권한 사본만 바꾼다.
    """
    access = app.state.access
    repo = app.state.repo
    groups = repo.load_groups() if repo is not None else list(access.groups)
    builtin = next((g for g in groups if g.builtin), None) or GroupEntry(
        id=1, name=BUILTIN_NAME, builtin=True, created_ts=T0
    )
    nodes = [n for n in builtin.nodes if (n.kind, n.key) != (kind, key)]
    nodes.append(GroupNode(kind=kind, key=key, level=level))
    if repo is not None:
        repo.set_group_nodes(builtin.id, nodes, T0, None)
        access.set_groups(repo.load_groups())
    else:
        others = [g for g in groups if not g.builtin]
        access.set_groups([builtin.model_copy(update={"nodes": nodes}), *others])


@pytest.fixture
def share():
    """app, 종류, 식별자[, 수준] 으로 노드를 '전체' 그룹에 넣는 함수 (이용자가 그 노드를 보게)."""
    return _share


@pytest.fixture
def config() -> ServerConfig:
    return make_config()


@pytest.fixture
def registry() -> Registry:
    return make_registry()


def _fake_report(now: float = T0, node: str = "fake01", **kw) -> NodeReport:
    return FakeCollector(node_name=node, clock=lambda: now, **kw).collect()


@pytest.fixture
def fake_report():
    """fake 수집기 보고를 만드는 함수. importlib 모드라 conftest 를 import 하지 않고 픽스처로 받는다."""
    return _fake_report


GB = 10**9


def _storage_volumes() -> list[VolumeReport]:
    """/ (40%), /boot, /srv/archive (xfs on md0, 92% → 주의), ZFS 풀 tank 의 데이터셋 셋 (여유는 풀 공용)."""
    return [
        VolumeReport(
            mount="/",
            device="/dev/nvme0n1p2",
            fstype="ext4",
            total_bytes=1000 * GB,
            used_bytes=400 * GB,
            free_bytes=550 * GB,  # 예약 블록 50 GB
            inodes_total=60_000_000,
            inodes_used=6_000_000,
        ),
        VolumeReport(
            mount="/boot",
            device="/dev/nvme0n1p1",
            fstype="ext4",
            total_bytes=2 * GB,
            used_bytes=GB // 2,
            free_bytes=GB,
            inodes_total=131_072,
            inodes_used=400,
        ),
        VolumeReport(
            mount="/srv/archive",
            device="/dev/md0",
            fstype="xfs",
            total_bytes=24_000 * GB,
            used_bytes=22_080 * GB,
            free_bytes=1_920 * GB,
            inodes_total=2_000_000_000,
            inodes_used=1_000_000,
        ),
        *(
            VolumeReport(
                mount=f"/{name}",
                device=name,
                fstype="zfs",
                total_bytes=used + 4_000 * GB,
                used_bytes=used,
                free_bytes=4_000 * GB,
                inodes_total=8_000_000_000,
                inodes_used=1_000,
            )
            for name, used in (
                ("tank", 48 * GB),
                ("tank/data", 8_200 * GB),
                ("tank/backup", 3_100 * GB),
            )
        ),
    ]


def _storage_disks(degraded: bool) -> list[DiskReport]:
    """nvme0n1 (SSD 41도) + HDD sda~sdg. degraded 면 sdc 의 SMART 가 failed (재할당·보류 섹터)."""
    disks = [
        DiskReport(
            name="nvme0n1",
            model="SAMSUNG MZVL21T0HCLR-00B00",
            serial="S676NF0R000001",
            size_bytes=1024 * GB,
            rotational=False,
            read_bps=2e6,
            write_bps=1e6,
            temp_c=41,
            smart_health="passed",
            power_on_hours=9_400,
            media_errors=0,
        )
    ]
    for i, name in enumerate(("sda", "sdb", "sdc", "sdd", "sde", "sdf", "sdg")):
        failed = degraded and name == "sdc"
        disks.append(
            DiskReport(
                name=name,
                model="WDC WUH721212ALE6L4" if i < 4 else "ST16000NM001G-2KK103",
                serial=f"8HJ{i:05d}",
                size_bytes=(12_000 if i < 4 else 16_000) * GB,
                rotational=True,
                read_bps=10e6,
                write_bps=5e6,
                busy_pct=12.0,
                temp_c=35 + i % 3,
                smart_health="failed" if failed else "passed",
                power_on_hours=21_300,
                reallocated_sectors=8 if failed else 0,
                pending_sectors=2 if failed else 0,
            )
        )
    return disks


def _storage_arrays(degraded: bool) -> list[ArrayReport]:
    """md0 raid6 (sda1~sdd1) 와 ZFS 풀 tank (raidz2, 쓸 수 있는 용량 15 TB 중 11 TB 사용)."""
    md0 = ArrayReport(
        name="md0",
        kind="md",
        level="raid6",
        state="degraded" if degraded else "clean",
        healthy=not degraded,
        size_bytes=24_000 * GB,
        devices=["sda1", "sdb1", "sdc1", "sdd1"],
        failed_devices=["sdc1"] if degraded else [],
        sync_action="recovery" if degraded else None,
        sync_pct=12.5 if degraded else None,
    )
    tank = ArrayReport(
        name="tank",
        kind="zfs",
        level="raidz2",
        state="ONLINE",
        healthy=True,
        size_bytes=15_000 * GB,
        used_bytes=11_000 * GB,
        devices=["sde", "sdf", "sdg"],
    )
    return [md0, tank]


def _storage_report(
    now: float = T0,
    node: str = "nas01",
    node_id: str | None = None,
    *,
    ip: str | None = "10.0.5.21",
    interval: float | None = 10.0,
    degraded: bool = False,
    **parts,
) -> StorageReport:
    """스토리지 에이전트 보고 (가짜 NAS). 서버 테스트는 runboard_storage_agent 를 import 하지 않고 이것을 쓴다.

    parts 로 volumes·disks·arrays·nets·dirs·errors·containers·docker·listen_ports 를 통째로 바꾼다. 뒤의 셋은
    기본이 None 이다 (컨테이너·포트를 수집하지 않는 에이전트).
    """
    info = StorageNodeInfo(
        name=node,
        node_id=node_id,
        ip=ip,
        boot_id=f"boot-{node}",
        agent_version="0.1.0",
        measured_ts=now,
        report_interval_s=interval,
        os="Ubuntu 22.04.4 LTS",
        kernel="5.15.0-122-generic",
        uptime_s=864_000.0,
        cpu_percent=7.5,
        load_1m=0.42,
        mem_used_mb=12_000,
        mem_total_mb=64_000,
    )
    content = {
        "volumes": _storage_volumes(),
        "disks": _storage_disks(degraded),
        "arrays": _storage_arrays(degraded),
        "nets": [
            NetReport(name="eno1", rx_bps=6e6, tx_bps=2e6, speed_mbps=1_000, up=True),
            NetReport(name="enp65s0f0", rx_bps=180e6, tx_bps=95e6, speed_mbps=10_000, up=True),
        ],
        "dirs": [
            DirUsage(path="/srv/archive/projects", used_bytes=14_200 * GB, measured_ts=now - 600),
            DirUsage(path="/tank/data/datasets", used_bytes=None, error="du: 시간 초과"),
        ],
        "errors": [],
        "containers": None,
        "docker": None,
        "listen_ports": None,
    }
    unknown = set(parts) - set(content)
    if unknown:
        raise TypeError(f"모르는 항목: {unknown}")
    content.update(parts)
    return StorageReport(node=info, **content)


@pytest.fixture
def storage_report():
    """스토리지 보고(가짜 NAS)를 만드는 함수. fake_report 처럼 픽스처로 받는다."""
    return _storage_report


@pytest.fixture(scope="session")
def pg_url():
    base = os.environ.get("RUNBOARD_TEST_DB_URL")
    if not base:
        pytest.skip("RUNBOARD_TEST_DB_URL 이 없다 (PostgreSQL 접속 URL). DB 테스트를 건너뛴다")
    url = make_url(base)
    name = f"runboard_test_{os.getpid()}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield url.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def repo(pg_url):
    """빈 표로 시작하는 저장소."""
    r = Repository(pg_url)
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with r.engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield r
    r.close()


@pytest.fixture
def seed():
    """등록 정보를 DB 에 넣는 함수. 관리 API 와 같은 저장소 메서드를 쓴다."""

    def _seed(repo: Repository, registry: Registry) -> None:
        for user in registry.users:
            repo.add_user(user)
        for service in registry.services:
            repo.add_service(ServiceFields(**service.model_dump(exclude={"id"})))

    return _seed
