"""물리 디스크: /sys/block 과 /proc/diskstats.

이름이 DISK_NAME 에 맞는 것만 디스크다. 파티션·md·dm·loop 와 NVMe 경로 장치(nvme0c0n1), mmcblk0boot0 은 빠진다.
크기가 0 인 장치(빈 카드 리더)도 뺀다. sysfs 의 크기와 diskstats 의 섹터는 장치의 블록 크기와 상관없이 512 바이트
단위다. SATA 디스크의 sysfs 모델명은 16자로 잘려 있고 시리얼이 없다. SMART 값이 있으면 그것이 덮는다.
속도는 직전 수집과의 차이를 그 사이 시간으로 나눈다. 카운터가 줄었으면(장치 재연결) None 이다.
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass
from typing import Any

from runboard_storage_agent.files import read_int, read_text

DISK_NAME = re.compile(r"^(sd[a-z]+|hd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)$")
SECTOR = 512
_FAMILIES = ("hd", "mmcblk", "nvme", "sd", "vd", "xvd")
_NVME_CONTROLLER = re.compile(r"^nvme\d+$")


@dataclass(frozen=True)
class DiskInfo:
    name: str
    size_bytes: int
    rotational: bool | None
    model: str | None
    serial: str | None
    controller: str | None = None  # nvmeXnY 의 NVMe 컨트롤러 (nvmeX). SMART 는 컨트롤러에 묻는다


def _sort_key(name: str) -> tuple[str, int, list[Any]]:
    """sda…sdz 다음 sdaa, nvme2n1 다음 nvme10n1."""
    family = next((p for p in _FAMILIES if name.startswith(p)), "")
    parts = [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name)]
    return (family, len(name), parts)


def nvme_controller(block_dir: str, name: str) -> str | None:
    """nvmeXnY 의 컨트롤러. device 링크가 컨트롤러(nvmeX)를 가리키면 그것, 아니면 이름에서 (멀티패스 등)."""
    target = os.path.basename(os.path.realpath(os.path.join(block_dir, "device")))
    if _NVME_CONTROLLER.match(target):
        return target
    m = re.match(r"^(nvme\d+)n\d+$", name)
    return m.group(1) if m else None


def discover_disks(sys_root: str) -> list[DiskInfo]:
    block = os.path.join(sys_root, "block")
    try:
        names = [n for n in os.listdir(block) if DISK_NAME.match(n)]
    except OSError:
        return []
    out: list[DiskInfo] = []
    for name in sorted(names, key=_sort_key):
        base = os.path.join(block, name)
        sectors = read_int(os.path.join(base, "size"))
        if not sectors:
            continue
        rotational = read_text(os.path.join(base, "queue", "rotational"))
        nvme = name.startswith("nvme")
        serial = read_text(os.path.join(base, "device", "serial")) if nvme else None
        out.append(
            DiskInfo(
                name=name,
                size_bytes=sectors * SECTOR,
                rotational=None if rotational not in ("0", "1") else rotational == "1",
                model=read_text(os.path.join(base, "device", "model")) or None,
                serial=serial or None,
                controller=nvme_controller(base, name) if nvme else None,
            )
        )
    return out


def read_hwmon_temp(sys_root: str, name: str) -> int | None:
    """sysfs hwmon 의 온도(°C). NVMe 는 컨트롤러 아래 hwmonN, SATA 는 drivetemp 모듈이 있을 때 device/hwmon/hwmonN."""
    base = glob.escape(os.path.join(sys_root, "block", name, "device"))
    for pattern in ("hwmon*/temp1_input", "hwmon/hwmon*/temp1_input"):
        for path in sorted(glob.glob(os.path.join(base, pattern))):
            value = read_int(path)
            if value is not None:
                return round(value / 1000)
    return None


@dataclass(frozen=True)
class DiskCounters:
    reads: int
    read_sectors: int
    writes: int
    write_sectors: int
    io_ticks_ms: int  # 장치가 I/O 를 처리한 누적 시간


def parse_diskstats(text: str) -> dict[str, DiskCounters]:
    """/proc/diskstats: major minor 이름, 그 뒤 읽기 횟수·병합·섹터·ms, 쓰기 횟수·병합·섹터·ms, 진행 중, io_ticks …"""
    out: dict[str, DiskCounters] = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 14:
            continue
        try:
            v = [int(x) for x in fields[3:14]]
        except ValueError:
            continue
        out[fields[2]] = DiskCounters(
            reads=v[0], read_sectors=v[2], writes=v[4], write_sectors=v[6], io_ticks_ms=v[9]
        )
    return out


def per_second(prev: int, cur: int, dt: float, scale: float = 1.0) -> float | None:
    """카운터 차이 / 시간. 카운터가 줄었으면 None."""
    delta = cur - prev
    return None if delta < 0 or dt <= 0 else delta * scale / dt


def disk_rates(prev: DiskCounters | None, cur: DiskCounters, dt: float) -> dict[str, float | None]:
    keys = ("read_bps", "write_bps", "read_iops", "write_iops", "busy_pct")
    if prev is None or dt <= 0:
        return dict.fromkeys(keys)
    busy_ms = per_second(prev.io_ticks_ms, cur.io_ticks_ms, dt)
    return {
        "read_bps": per_second(prev.read_sectors, cur.read_sectors, dt, SECTOR),
        "write_bps": per_second(prev.write_sectors, cur.write_sectors, dt, SECTOR),
        "read_iops": per_second(prev.reads, cur.reads, dt),
        "write_iops": per_second(prev.writes, cur.writes, dt),
        # 초당 ms / 1000 × 100. 카운터 갱신 시점 차이로 100 을 조금 넘을 수 있어 자른다
        "busy_pct": None if busy_ms is None else min(100.0, busy_ms / 10.0),
    }
