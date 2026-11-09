"""스토리지 이력: 엔진이 쓴 5분 버킷을 고정 격자로 (24시간 5분 288점, 7일 1시간 168점). 전부 순수 함수다.

용량은 칸의 마지막 값이다 (1시간 칸이면 그 안에서 가장 늦은 5분 버킷). 속도는 평균이고 1시간으로 묶을 때
5분 버킷의 보고 수(samples)로 가중한다. 데이터가 없는 칸은 값이 null 인 점, ts 는 칸 시작(정수)이다.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from runboard_server.core.history import bucket_start
from runboard_server.storage.detector import RATES, used_pct
from runboard_server.storage.views import (
    StorageCapacityPoint,
    StorageCapacitySeries,
    StorageIoPoint,
)

POOL_PREFIX = "zfs:"  # ZFS 풀 용량 행의 id 앞머리. 볼륨 id 는 마운트 위치라 '/' 로 시작한다


@dataclass(frozen=True, slots=True)
class CapacitySample:
    """storage_capacity_samples 한 행."""

    cap_id: str
    ts: int
    used_bytes: int
    free_bytes: int


@dataclass(frozen=True, slots=True)
class IoSample:
    """storage_io_samples 한 행."""

    ts: int
    read_bps: float | None
    write_bps: float | None
    rx_bps: float | None
    tx_bps: float | None
    samples: int


def capacity_label(cap_id: str) -> str:
    """용량 행 id → 화면 이름: 볼륨은 마운트 위치, ZFS 풀은 풀 이름."""
    return cap_id.removeprefix(POOL_PREFIX)


def _grid(start: int, size: int, count: int) -> range:
    return range(start, start + size * count, size)


def capacity_series(
    samples: Iterable[CapacitySample], start: int, size: int, count: int
) -> list[StorageCapacitySeries]:
    """샘플이 하나라도 있는 용량 행마다 고정 격자 하나, id 순. 칸마다 가장 늦은 버킷의 값."""
    last: dict[str, dict[int, CapacitySample]] = {}
    for s in samples:
        slots = last.setdefault(s.cap_id, {})
        slot = bucket_start(s.ts, size)
        if slot not in slots or s.ts > slots[slot].ts:
            slots[slot] = s
    return [
        StorageCapacitySeries(
            id=cap_id,
            label=capacity_label(cap_id),
            points=[_capacity_point(ts, last[cap_id].get(ts)) for ts in _grid(start, size, count)],
        )
        for cap_id in sorted(last)
    ]


def _capacity_point(ts: int, s: CapacitySample | None) -> StorageCapacityPoint:
    if s is None:
        return StorageCapacityPoint(
            ts=ts, used_bytes=None, free_bytes=None, size_bytes=None, used_pct=None
        )
    return StorageCapacityPoint(
        ts=ts,
        used_bytes=s.used_bytes,
        free_bytes=s.free_bytes,
        size_bytes=s.used_bytes + s.free_bytes,
        used_pct=used_pct(s.used_bytes, s.free_bytes),
    )


def _weighted(pairs: Iterable[tuple[float | None, int]]) -> float | None:
    """(값, 보고 수) 의 가중 평균. 값이 None 인 것은 뺀다."""
    kept = [(value, weight) for value, weight in pairs if value is not None and weight > 0]
    weights = sum(weight for _, weight in kept)
    return sum(value * weight for value, weight in kept) / weights if weights else None


def io_points(
    samples: Iterable[IoSample], start: int, size: int, count: int
) -> list[StorageIoPoint]:
    """노드 속도의 고정 격자. 칸 안 버킷들을 보고 수로 가중 평균한다 (5분 칸이면 그 버킷 값)."""
    groups: dict[int, list[IoSample]] = {}
    for s in samples:
        groups.setdefault(bucket_start(s.ts, size), []).append(s)
    return [
        StorageIoPoint(
            ts=ts,
            **{
                name: _weighted((getattr(s, name), s.samples) for s in groups.get(ts, ()))
                for name in RATES
            },
        )
        for ts in _grid(start, size, count)
    ]
