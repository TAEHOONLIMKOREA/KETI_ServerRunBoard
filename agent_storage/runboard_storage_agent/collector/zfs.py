"""ZFS 풀: zpool·zfs 명령. 워커 스레드에서 interval 마다 읽는다 (명령마다 시간 제한 15초).

- 풀 목록과 상태: zpool list -Hp -o name,health. state 는 health 그대로 (ONLINE, DEGRADED…)
- 용량: zfs list -Hp -o name,used,avail -d 0 (풀 루트 데이터셋). used_bytes = used, size_bytes = used + avail.
  zpool list 의 size·alloc 은 raidz 패리티까지 센 원시 용량이라 쓰지 않는다
- 구성 장치·진행 작업: zpool status. 장치는 맨 끝(leaf) vdev 이름 그대로이고, 고장은 상태가 ONLINE 이 아닌 것이다.
  예비(spares)는 넣지 않는다. level 은 최상위 vdev 종류(-N 을 뗀 mirror·raidz2·draid2…)가 모두 같으면 그것,
  디스크를 바로 붙였으면 stripe, 섞여 있으면 mixed 다
- zpool 이 없거나 "no pools available"·"modules are not loaded" 면 풀이 없는 것이다 (오류 아님)
명령이 실패하면 지난 값을 그대로 두고 node 에 zpool 오류를 남긴다.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from runboard_common.schemas import ReportError
from runboard_storage_agent.commands import TIMEOUT_MESSAGE, CommandResult, Runner
from runboard_storage_agent.workers import Worker

ZPOOL_TIMEOUT_S = 15.0
_SECTIONS = frozenset({"logs", "cache", "spares", "special", "dedup"})
_NO_ZFS = ("no pools available", "modules are not loaded")
_PCT_DONE = re.compile(r"(\d+(?:\.\d+)?)% done")

T = TypeVar("T")


def parse_zpool_list(text: str) -> list[tuple[str, str]]:
    """(풀 이름, health) 목록."""
    out = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].strip():
            out.append((parts[0].strip(), parts[1].strip()))
    return out


def parse_zfs_list(text: str) -> dict[str, tuple[int, int]]:
    """루트 데이터셋 이름 → (used, avail) 바이트."""
    out: dict[str, tuple[int, int]] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        try:
            out[parts[0].strip()] = (int(parts[1]), int(parts[2]))
        except ValueError:
            continue
    return out


@dataclass
class PoolStatus:
    level: str | None = None
    devices: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    sync_action: str | None = None
    sync_pct: float | None = None


def vdev_type(name: str) -> str:
    """mirror-0 → mirror, raidz2-1 → raidz2, draid2:4d:11c:1s-0 → draid2."""
    return re.sub(r"-\d+$", "", name).split(":")[0]


def _scan(lines: Sequence[str]) -> tuple[str | None, float | None]:
    """scan: 줄과 그 뒤 탭으로 이어지는 줄에서 진행 중인 작업과 진행률."""
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("scan:"):
            continue
        head = stripped[len("scan:") :].strip()
        if "in progress" not in head:
            return None, None
        parts = [head]
        for more in lines[i + 1 :]:
            if not more.startswith("\t"):
                break
            parts.append(more.strip())
        before = head.split("in progress")[0]
        action = "resilver" if "resilver" in before else "scrub" if "scrub" in before else None
        m = _PCT_DONE.search(" ".join(parts))
        pct = min(100.0, float(m.group(1))) if m and action else None
        return action, pct
    return None, None


def _config(lines: Sequence[str]) -> list[tuple[int, str, str | None]]:
    """config: 아래 표의 (깊이, 이름, 상태). 깊이 0 은 풀 자신과 logs·cache·spares 같은 구역이다."""
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == "config:")
    except StopIteration:
        return []
    entries: list[tuple[int, str, str | None]] = []
    for line in lines[start + 1 :]:
        if not line.strip():
            if entries:
                break
            continue
        if not line.startswith("\t"):
            break
        body = line[1:]
        stripped = body.lstrip(" ")
        parts = stripped.split()
        if not entries and parts[0] == "NAME":
            continue  # 머리줄 (NAME STATE READ WRITE CKSUM)
        depth = (len(body) - len(stripped)) // 2
        entries.append((depth, parts[0], parts[1] if len(parts) > 1 else None))
    return entries


def parse_zpool_status(text: str) -> dict[str, PoolStatus]:
    pools: dict[str, PoolStatus] = {}
    for block in re.split(r"(?m)^\s*pool:[ \t]*", text)[1:]:
        lines = block.splitlines()
        if not lines or not lines[0].strip():
            continue
        status = PoolStatus()
        status.sync_action, status.sync_pct = _scan(lines)
        entries = _config(lines)
        section: str | None = None  # None = 풀 루트 아래의 데이터 vdev
        top_types: list[str] = []
        for i, (depth, name, state) in enumerate(entries):
            if depth == 0:
                section = None if i == 0 else name
                continue
            leaf = i + 1 >= len(entries) or entries[i + 1][0] <= depth
            if name.startswith("indirect-"):  # 장치 제거 뒤 남는 자리. 실제 장치가 아니다
                continue
            if section is None and depth == 1:
                top_types.append("stripe" if leaf else vdev_type(name))
            if leaf and section != "spares":
                status.devices.append(name)
                if state != "ONLINE":
                    status.failed.append(name)
        kinds = set(top_types)
        status.level = None if not kinds else kinds.pop() if len(kinds) == 1 else "mixed"
        pools[lines[0].strip()] = status
    return pools


def zfs_array(
    name: str, health: str, sizes: tuple[int, int] | None, status: PoolStatus | None
) -> dict[str, Any]:
    status = status or PoolStatus()
    return {
        "name": name,
        "kind": "zfs",
        "level": status.level,
        "state": health,
        "healthy": health == "ONLINE" and not status.failed,
        "size_bytes": sizes[0] + sizes[1] if sizes else None,
        "used_bytes": sizes[0] if sizes else None,
        "devices": list(status.devices),
        "failed_devices": list(status.failed),
        "sync_action": status.sync_action,
        "sync_pct": status.sync_pct,
    }


@dataclass(frozen=True)
class ZfsSnapshot:
    arrays: tuple[dict[str, Any], ...] = ()
    errors: tuple[ReportError, ...] = ()


def _no_zfs(result: CommandResult) -> bool:
    text = f"{result.stdout}\n{result.stderr}".lower()
    return result.missing or any(hint in text for hint in _NO_ZFS)


class ZpoolWorker(Worker):
    name = "zpool"

    def __init__(
        self,
        *,
        period: float,
        runner: Runner | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(period, runner=runner, clock=clock)
        self.snapshot = ZfsSnapshot()
        self._sizes: dict[str, tuple[int, int]] = {}
        self._status: dict[str, PoolStatus] = {}

    def run_pass(self) -> None:
        listing = self.run(["zpool", "list", "-Hp", "-o", "name,health"], ZPOOL_TIMEOUT_S)
        if not listing.timed_out and _no_zfs(listing):
            self.snapshot = ZfsSnapshot()
            return
        if listing.returncode != 0:  # 지난 값을 그대로 두고 오류만 바꾼다
            error = _error("zpool list", listing)
            self.snapshot = ZfsSnapshot(self.snapshot.arrays, (error,))
            return
        pools = parse_zpool_list(listing.stdout)
        errors: list[ReportError] = []
        if pools:
            self._sizes = self._read(
                ["zfs", "list", "-Hp", "-o", "name,used,avail", "-d", "0"],
                parse_zfs_list,
                self._sizes,
                errors,
            )
            self._status = self._read(["zpool", "status"], parse_zpool_status, self._status, errors)
        arrays = tuple(
            zfs_array(name, health, self._sizes.get(name), self._status.get(name))
            for name, health in pools
        )
        self.snapshot = ZfsSnapshot(arrays, tuple(errors))

    def _read(
        self,
        argv: list[str],
        parse: Callable[[str], T],
        last: T,
        errors: list[ReportError],
    ) -> T:
        result = self.run(argv, ZPOOL_TIMEOUT_S)
        if result.returncode != 0:
            errors.append(_error(" ".join(argv[:2]), result))
            return last
        return parse(result.stdout)


def _error(what: str, result: CommandResult) -> ReportError:
    reason = TIMEOUT_MESSAGE if result.timed_out else result.first_line() or "실패"
    return ReportError(scope="node", item="zpool", code="ERROR", message=f"{what}: {reason}"[:200])
