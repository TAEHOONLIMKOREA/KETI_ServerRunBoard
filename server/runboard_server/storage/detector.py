"""스토리지 노드 판정: 용량 행, 항목·노드 건강, 뱃지, 노드 합계·속도. 전부 순수 함수다.

건강은 ok / warn / crit 셋이다. 노드 건강은 용량 행·디스크·어레이 중 가장 나쁜 것이고, 수집 오류 중 ERROR·
NO_PERMISSION 이 있으면 적어도 warn 이다. NOT_SUPPORTED(SMART 없음, USB 브리지 등)는 늘 그런 것이라 건강을
올리지 않고 상세에만 보인다.

용량 행은 카드와 이력의 단위다. ZFS 가 아닌 볼륨 하나씩, 그리고 ZFS 풀 하나씩이다. ZFS 데이터셋은 저마다 풀
전체의 여유 공간을 보여 같은 값이 겹치므로 풀로 묶는다. 사용률은 df 처럼 used/(used+free) 다 (예약 블록은 빠진다).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from runboard_common.schemas import ReportError
from runboard_common.storage import ArrayReport, DiskReport, StorageReport, VolumeReport
from runboard_server.config import StorageSection

Level = Literal["ok", "warn", "crit"]
_RANK = {"ok": 0, "warn": 1, "crit": 2}
# 다른 노드의 용량인 원격 파일시스템. 에이전트는 보내지 않지만 합계에 섞이지 않게 한 번 더 거른다
_NETWORK_FS = frozenset({"cifs", "smb3", "smbfs", "ceph", "glusterfs", "autofs"})
# 노드 건강을 올리는 수집 오류 코드
_RAISING_CODES = frozenset({"ERROR", "NO_PERMISSION"})
RATES = ("read_bps", "write_bps", "rx_bps", "tx_bps")


def worst(levels: Iterable[Level]) -> Level:
    return max(levels, key=_RANK.__getitem__, default="ok")


def pct(part: int | None, whole: int | None) -> float | None:
    """part/whole·100. 모르거나 whole 이 0 이면 None."""
    if part is None or not whole:
        return None
    return part / whole * 100


def is_network_fs(fstype: str) -> bool:
    return fstype.startswith(("nfs", "fuse.")) or fstype in _NETWORK_FS


def inodes_pct(volume: VolumeReport) -> float | None:
    return pct(volume.inodes_used, volume.inodes_total)


def used_pct(used: int, free: int) -> float:
    """df 의 Use%: used/(used+free)·100. 둘 다 0 이면 0."""
    return pct(used, used + free) or 0.0


@dataclass(frozen=True, slots=True)
class CapacityRow:
    """카드의 용량 한 줄. id 는 이력(storage_capacity_samples)의 cap_id 이기도 하다."""

    id: str
    label: str
    kind: Literal["volume", "zfs_pool"]
    device: str
    fstype: str
    used_bytes: int
    free_bytes: int
    inodes_pct: float | None
    readonly: bool

    @property
    def size_bytes(self) -> int:
        return self.used_bytes + self.free_bytes

    @property
    def used_pct(self) -> float:
        return used_pct(self.used_bytes, self.free_bytes)


def capacity_rows(report: StorageReport) -> list[CapacityRow]:
    """볼륨(보고 순서) 다음에 ZFS 풀(데이터셋이 처음 나온 순서). 같은 마운트 위치는 처음 것만.

    풀은 ZFS 데이터셋 device 의 첫 마디다. 그 이름의 ZFS 어레이가 용량(size·used)을 보냈으면 그 값, 아니면
    데이터셋 used 의 합과 free 의 최댓값이다. 풀은 데이터셋이 모두 읽기 전용일 때만 읽기 전용이다 (풀을
    readonly 로 가져온 경우). 마운트된 데이터셋이 없는 풀(zvol 만 쓰는 풀 등)도 어레이가 용량을 보냈으면 그
    뒤에 어레이 순서로 둔다. 이 풀은 읽기 전용으로 보지 않는다.
    """
    rows: list[CapacityRow] = []
    seen: set[str] = set()
    pools: dict[str, list[VolumeReport]] = {}
    for v in report.volumes:
        if v.fstype == "zfs":
            pools.setdefault(v.device.split("/")[0], []).append(v)
        elif not is_network_fs(v.fstype) and v.mount not in seen:
            seen.add(v.mount)
            rows.append(
                CapacityRow(
                    id=v.mount,
                    label=v.mount,
                    kind="volume",
                    device=v.device,
                    fstype=v.fstype,
                    used_bytes=v.used_bytes,
                    free_bytes=v.free_bytes,
                    inodes_pct=inodes_pct(v),
                    readonly=v.readonly,
                )
            )
    sized = {
        a.name: a
        for a in report.arrays
        if a.kind == "zfs" and a.size_bytes is not None and a.used_bytes is not None
    }
    for name in sized:  # 마운트된 데이터셋이 없는 풀
        pools.setdefault(name, [])
    for pool, datasets in pools.items():
        array = sized.get(pool)
        if array is not None:
            used, free = array.used_bytes, max(0, array.size_bytes - array.used_bytes)
        else:
            used, free = sum(d.used_bytes for d in datasets), max(d.free_bytes for d in datasets)
        rows.append(
            CapacityRow(
                id=f"zfs:{pool}",
                label=pool,
                kind="zfs_pool",
                device=pool,
                fstype="zfs",
                used_bytes=used,
                free_bytes=free,
                inodes_pct=None,
                readonly=bool(datasets) and all(d.readonly for d in datasets),
            )
        )
    return rows


# ---------------------------------------------------------------------- 건강


def usage_level(used: float | None, inodes: float | None, st: StorageSection) -> Level:
    """사용률·inode 사용률 중 높은 쪽이 usage_crit_pct 이상이면 crit, usage_warn_pct 이상이면 warn."""
    top = max((p for p in (used, inodes) if p is not None), default=None)
    if top is None or top < st.usage_warn_pct:
        return "ok"
    return "crit" if top >= st.usage_crit_pct else "warn"


def volume_level(
    used: float | None, inodes: float | None, readonly: bool, st: StorageSection
) -> Level:
    """용량 행·볼륨의 건강. 사용률 판정에 더해 읽기 전용이면 적어도 warn."""
    level = usage_level(used, inodes, st)
    return worst((level, "warn")) if readonly else level


def row_level(row: CapacityRow, st: StorageSection) -> Level:
    return volume_level(row.used_pct, row.inodes_pct, row.readonly, st)


def disk_counters(disk: DiskReport) -> bool:
    """재할당·보류 섹터(ATA 5·197)나 NVMe 미디어 오류가 하나라도 있는가."""
    counters = (disk.reallocated_sectors, disk.pending_sectors, disk.media_errors)
    return any((c or 0) > 0 for c in counters)


def disk_hot(disk: DiskReport, st: StorageSection) -> bool:
    """HDD 는 disk_temp_warn_c, SSD·NVMe 와 회전 여부를 모르는 디스크는 ssd_temp_warn_c 이상이면 뜨겁다."""
    if disk.temp_c is None:
        return False
    limit = st.disk_temp_warn_c if disk.rotational else st.ssd_temp_warn_c
    return disk.temp_c >= limit


def disk_level(disk: DiskReport, st: StorageSection) -> Level:
    if disk.smart_health == "failed":
        return "crit"
    if disk_counters(disk) or disk_hot(disk, st):
        return "warn"
    return "ok"


def array_level(array: ArrayReport) -> Level:
    return "ok" if array.healthy else "crit"


def collect_error(errors: Iterable[ReportError]) -> bool:
    """노드 건강을 올리는 수집 오류(ERROR·NO_PERMISSION)가 있는가."""
    return any(e.code in _RAISING_CODES for e in errors)


def node_health(
    rows: Iterable[Level],
    disks: Iterable[Level],
    arrays: Iterable[Level],
    errors: Iterable[ReportError],
) -> Level:
    level = worst((*rows, *disks, *arrays))
    return worst((level, "warn")) if collect_error(errors) else level


def badges(
    rows: list[CapacityRow],
    disks: list[DiskReport],
    arrays: list[ArrayReport],
    errors: list[ReportError],
    st: StorageSection,
) -> list[str]:
    """GPU 뱃지처럼 화면에 그대로 쓰는 한국어. 같은 뱃지는 한 번, 이 순서로."""
    out: list[str] = []
    usage = {usage_level(r.used_pct, r.inodes_pct, st) for r in rows}
    if "crit" in usage:
        out.append("용량 부족")
    elif "warn" in usage:
        out.append("용량 주의")
    if any(r.readonly for r in rows):
        out.append("읽기 전용")
    if any(not a.healthy for a in arrays):
        out.append("어레이 이상")
    if any(a.sync_action for a in arrays):
        out.append("동기화 중")
    if any(d.smart_health == "failed" for d in disks):
        out.append("디스크 고장")
    if any(disk_counters(d) for d in disks):
        out.append("디스크 주의")
    if any(disk_hot(d, st) for d in disks):
        out.append("디스크 온도")
    if collect_error(errors):
        out.append("수집 오류")
    return out


# ---------------------------------------------------------------------- 합계·속도


def total(values: Iterable[float | None]) -> float | None:
    """None 은 빼고 더한다. 전부 None 이면 None (수집 불가는 0 이 아니다)."""
    kept = [v for v in values if v is not None]
    return sum(kept) if kept else None


def node_rates(report: StorageReport) -> dict[str, float | None]:
    """노드 전체 속도: 디스크 읽기·쓰기의 합, NIC 수신·송신의 합."""
    return {
        "read_bps": total(d.read_bps for d in report.disks),
        "write_bps": total(d.write_bps for d in report.disks),
        "rx_bps": total(n.rx_bps for n in report.nets),
        "tx_bps": total(n.tx_bps for n in report.nets),
    }
