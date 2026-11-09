"""스토리지 판정 (storage/detector.py): 용량 행, 항목·노드 건강, 뱃지, 노드 합계·속도. DB 없이 순수 함수만 본다.

storage_report 의 가짜 NAS: / (40%), /boot, /srv/archive (92% → 주의), ZFS 풀 tank (쓸 수 있는 15 TB 중 11 TB),
md0 raid6, SSD 1개 + HDD 7개, NIC 2개.
"""

import pytest

from runboard_common.schemas import ReportError
from runboard_common.storage import (
    ArrayReport,
    DiskReport,
    NetReport,
    StorageNodeInfo,
    StorageReport,
    VolumeReport,
)
from runboard_server.config import StorageSection
from runboard_server.storage.detector import (
    CapacityRow,
    badges,
    capacity_rows,
    disk_level,
    node_health,
    node_rates,
    row_level,
    usage_level,
    volume_level,
)

GB = 10**9
ST = StorageSection()


def volume(mount: str, used: int, free: int, fstype: str = "ext4", **kw) -> VolumeReport:
    kw.setdefault("device", f"/dev/{mount.strip('/') or 'root'}")
    return VolumeReport(
        mount=mount, fstype=fstype, total_bytes=used + free, used_bytes=used, free_bytes=free, **kw
    )


def disk(name: str = "sda", **kw) -> DiskReport:
    return DiskReport(name=name, **kw)


def error(code: str) -> ReportError:
    return ReportError(scope="disk:sda", item="smart", code=code, message="x")


def capacity_rows_of(volumes: list[VolumeReport]):
    info = StorageNodeInfo(name="n", boot_id="b", agent_version="1", measured_ts=0.0)
    return capacity_rows(StorageReport(node=info, volumes=volumes))


def test_capacity_rows_are_volumes_then_zfs_pools(storage_report):
    rows = capacity_rows(storage_report())
    assert [(r.id, r.label, r.kind, r.device, r.fstype) for r in rows] == [
        ("/", "/", "volume", "/dev/nvme0n1p2", "ext4"),
        ("/boot", "/boot", "volume", "/dev/nvme0n1p1", "ext4"),
        ("/srv/archive", "/srv/archive", "volume", "/dev/md0", "xfs"),
        ("zfs:tank", "tank", "zfs_pool", "tank", "zfs"),
    ], "ZFS 데이터셋 셋은 풀 한 줄로 묶는다. 볼륨(보고 순서) 다음에 풀"
    root, _boot, archive, tank = rows
    assert (root.used_bytes, root.free_bytes, root.size_bytes) == (400 * GB, 550 * GB, 950 * GB)
    assert root.used_pct == pytest.approx(400 / 950 * 100), (
        "df 처럼 used/(used+free). 예약 블록은 빠진다"
    )
    assert root.inodes_pct == pytest.approx(10.0)
    assert archive.used_pct == pytest.approx(92.0)
    assert (tank.used_bytes, tank.free_bytes, tank.size_bytes) == (
        11_000 * GB,
        4_000 * GB,
        15_000 * GB,
    ), "ZFS 어레이가 보낸 쓸 수 있는 용량 (루트 데이터셋 used+avail)"
    assert (tank.inodes_pct, tank.readonly) == (None, False), "풀에는 inode 사용률이 없다"


def test_zfs_pool_falls_back_to_datasets_without_array_capacity(storage_report):
    """풀 이름의 ZFS 어레이가 없거나 용량을 보내지 않으면 데이터셋 used 의 합과 free 의 최댓값."""
    bare = ArrayReport(name="tank", kind="zfs", state="ONLINE", healthy=True, used_bytes=1)
    md_named_tank = ArrayReport(name="tank", kind="md", state="clean", healthy=True, size_bytes=1)
    for arrays in ([], [bare], [md_named_tank]):
        tank = capacity_rows(storage_report(arrays=arrays))[-1]
        assert tank.id == "zfs:tank"
        assert (tank.used_bytes, tank.free_bytes) == ((48 + 8_200 + 3_100) * GB, 4_000 * GB)


def test_zfs_pool_without_mounted_datasets_comes_from_its_array(storage_report):
    """zvol 만 쓰는 풀처럼 마운트된 데이터셋이 없어도 어레이가 용량을 보냈으면 한 줄이다. 데이터셋 풀 뒤에 온다."""
    vols = ArrayReport(
        name="vols", kind="zfs", state="ONLINE", healthy=True, size_bytes=900, used_bytes=600
    )
    bare = ArrayReport(name="bare", kind="zfs", state="ONLINE", healthy=True)
    md = ArrayReport(name="md1", kind="md", state="clean", healthy=True, size_bytes=50)
    report = storage_report(arrays=[vols, *storage_report().arrays, bare, md])
    rows = capacity_rows(report)
    assert [r.id for r in rows] == ["/", "/boot", "/srv/archive", "zfs:tank", "zfs:vols"], (
        "용량을 모르는 풀과 md 어레이는 줄이 없다"
    )
    assert rows[-1] == CapacityRow(
        id="zfs:vols",
        label="vols",
        kind="zfs_pool",
        device="vols",
        fstype="zfs",
        used_bytes=600,
        free_bytes=300,
        inodes_pct=None,
        readonly=False,
    )


def test_capacity_rows_skip_network_fs_and_repeated_mounts(storage_report):
    volumes = [
        volume("/", 1, 1),
        volume("/mnt/nfs", 5, 5, fstype="nfs4"),
        volume("/mnt/smb", 5, 5, fstype="cifs"),
        volume("/mnt/sshfs", 5, 5, fstype="fuse.sshfs"),
        volume("/mnt/ntfs", 2, 2, fstype="fuseblk"),
        volume("/", 9, 9, device="/dev/sdz1"),  # 같은 위치에 겹쳐 마운트
        volume("/pool/a", 3, 7, fstype="zfs", device="pool/a", readonly=True),
        volume("/pool", 1, 7, fstype="zfs", device="pool"),
        volume("/empty", 0, 0),
    ]
    rows = capacity_rows(storage_report(volumes=volumes, arrays=[]))
    assert [r.id for r in rows] == ["/", "/mnt/ntfs", "/empty", "zfs:pool"], (
        "원격 파일시스템은 다른 노드의 용량이라 빼고, 같은 마운트 위치는 처음 것만. fuseblk 는 로컬이다"
    )
    assert rows[0].used_bytes == 1
    assert rows[2].used_pct == 0.0, "크기가 0 이면 0"
    pool = rows[3]
    assert (pool.used_bytes, pool.free_bytes, pool.readonly) == (4, 7, False), (
        "데이터셋 하나만 읽기 전용이면 풀은 읽기 전용이 아니다"
    )
    both = [volume("/p", 1, 1, fstype="zfs", device="p", readonly=True)]
    assert capacity_rows(storage_report(volumes=both, arrays=[]))[0].readonly is True


@pytest.mark.parametrize(
    ("used", "inodes", "level"),
    [
        (84.9, None, "ok"),
        (85.0, None, "warn"),
        (94.9, 10.0, "warn"),
        (95.0, None, "crit"),
        (10.0, 96.0, "crit"),  # inode 가 먼저 바닥난다 (작은 파일이 많은 데이터셋)
        (10.0, 85.0, "warn"),
        (None, None, "ok"),
    ],
)
def test_usage_level_uses_the_higher_of_space_and_inodes(used, inodes, level):
    assert usage_level(used, inodes, ST) == level


def test_readonly_volume_is_at_least_warn_and_thresholds_follow_config():
    assert volume_level(10.0, None, True, ST) == "warn"
    assert volume_level(99.0, None, True, ST) == "crit"
    tight = StorageSection(usage_warn_pct=70, usage_crit_pct=80)
    assert [usage_level(p, None, tight) for p in (69.9, 70, 80)] == ["ok", "warn", "crit"]
    row = capacity_rows_of([volume("/ro", 1, 9, readonly=True)])[0]
    assert row_level(row, ST) == "warn"


@pytest.mark.parametrize(
    ("fields", "level"),
    [
        ({"smart_health": "passed", "temp_c": 40}, "ok"),
        ({"smart_health": "failed"}, "crit"),
        ({"reallocated_sectors": 1}, "warn"),
        ({"pending_sectors": 3}, "warn"),
        ({"media_errors": 2}, "warn"),
        ({"rotational": True, "temp_c": 54}, "ok"),
        ({"rotational": True, "temp_c": 55}, "warn"),  # HDD 는 55도
        ({"rotational": False, "temp_c": 69}, "ok"),  # SSD·NVMe 는 70도
        ({"rotational": False, "temp_c": 70}, "warn"),
        ({"rotational": None, "temp_c": 60}, "ok"),  # 회전 여부를 모르면 SSD 기준
        ({"smart_health": "failed", "temp_c": 80, "rotational": True}, "crit"),
    ],
)
def test_disk_level(fields, level):
    assert disk_level(disk(**fields), ST) == level


def test_not_supported_errors_never_raise_node_health():
    """SMART 없음·USB 브리지 같은 NOT_SUPPORTED 는 늘 그런 것이라 상세에만 보이고 건강·뱃지를 올리지 않는다."""
    assert node_health(["ok"], ["ok"], [], [error("NOT_SUPPORTED")]) == "ok"
    assert node_health(["ok"], [], [], [error("ERROR")]) == "warn"
    assert node_health(["ok"], [], [], [error("NO_PERMISSION")]) == "warn"
    assert node_health(["warn"], ["crit"], ["ok"], [error("ERROR")]) == "crit", "가장 나쁜 것"
    assert node_health([], [], [], []) == "ok"
    rows = capacity_rows_of([volume("/", 1, 9)])
    assert badges(rows, [], [], [error("NOT_SUPPORTED")], ST) == []
    assert badges(rows, [], [], [error("NO_PERMISSION")], ST) == ["수집 오류"]


def test_badges_in_order_and_deduped(storage_report):
    assert node_badges(storage_report()) == ["용량 주의"], "/srv/archive 92%"
    assert node_badges(storage_report(degraded=True)) == [
        "용량 주의",
        "어레이 이상",
        "동기화 중",
        "디스크 고장",
        "디스크 주의",
    ], "md0 이 빠진 장치로 복구 중이고 sdc 의 SMART 가 failed (재할당·보류 섹터)"

    full = [volume("/a", 96, 4), volume("/b", 99, 1), volume("/c", 90, 10, readonly=True)]
    hot = [disk("nvme0n1", rotational=False, temp_c=71), disk("sda", rotational=True, temp_c=60)]
    scrub = ArrayReport(name="tank", kind="zfs", state="ONLINE", healthy=True, sync_action="scrub")
    report = storage_report(volumes=full, disks=hot, arrays=[scrub], errors=[error("ERROR")] * 2)
    assert node_badges(report) == [
        "용량 부족",
        "읽기 전용",
        "동기화 중",
        "디스크 온도",
        "수집 오류",
    ], "용량 부족이 있으면 용량 주의는 빼고, 같은 뱃지는 한 번. 동기화(scrub)는 이상이 아니다"


def node_badges(report) -> list[str]:
    return badges(capacity_rows(report), report.disks, report.arrays, report.errors, ST)


def test_node_rates_sum_parts_and_skip_nulls(storage_report):
    assert node_rates(storage_report()) == {
        "read_bps": 2e6 + 7 * 10e6,
        "write_bps": 1e6 + 7 * 5e6,
        "rx_bps": 6e6 + 180e6,
        "tx_bps": 2e6 + 95e6,
    }, "디스크 읽기·쓰기의 합, NIC 수신·송신의 합"
    report = storage_report(
        disks=[disk("sda", read_bps=None, write_bps=3.0), disk("sdb", read_bps=None)],
        nets=[NetReport(name="eno1", rx_bps=None, tx_bps=None)],
    )
    assert node_rates(report) == {
        "read_bps": None,
        "write_bps": 3.0,
        "rx_bps": None,
        "tx_bps": None,
    }, "null 은 빼고 더하고 전부 null 이면 null (수집 불가는 0 이 아니다)"
    assert node_rates(storage_report(disks=[], nets=[]))["read_bps"] is None
