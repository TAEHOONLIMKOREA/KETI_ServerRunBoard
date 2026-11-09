"""디렉터리 사용량: du. 워커 스레드에서 한 번에 하나씩 잰다.

명령: nice -n19 ionice -c3 du -sx -B1 -- <경로> (LC_ALL=C). ionice 는 우선순위를 따르는 I/O 스케줄러(bfq 등)에서만
효과가 있다 (NVMe 기본값 none 에서는 없다).
- used_bytes = stdout 마지막 줄의 첫 숫자. 종료 코드 1 은 일부 항목을 못 읽었거나 도중에 사라졌다는 뜻이라 값은
  쓰고, stderr 첫 줄을 error 에 적는다
- 숫자가 없으면 used_bytes None + error. 시간 제한(1800초)을 넘기면 "시간 초과"
- 다음 바퀴는 지난 바퀴가 끝나고 dir_usage_interval 뒤에 돈다
- glob 은 실제 디렉터리(심볼릭 링크·파일 제외)로만 펼친다. MAX_PATH 자를 넘는 경로는 뺀다. glob 이 아닌 경로를
  설정 순서대로 먼저 넣고 남은 자리를 glob 마다 정렬한 결과로 채워 MAX_DIRS 개까지 잰다. glob 이 아닌 경로는
  디렉터리가 아니어도 넣는다 (du 를 돌리지 않고 사유를 error 에)
du 의 문제는 DirUsage.error 에만 적고 보고의 errors 에는 넣지 않는다. 경로를 뺀 것만 errors 의 (node, limit) 다.
"""

from __future__ import annotations

import glob
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from runboard_common.schemas import ReportError
from runboard_storage_agent.commands import TIMEOUT_MESSAGE, CommandResult, Runner
from runboard_storage_agent.workers import HUNG_MESSAGE, Worker

DU_TIMEOUT_S = 1800.0
MAX_DIRS = 200
MAX_PATH = 256


def du_command(path: str) -> list[str]:
    return ["nice", "-n19", "ionice", "-c3", "du", "-sx", "-B1", "--", path]


def parse_du(result: CommandResult) -> tuple[int | None, str | None]:
    """(used_bytes, error)."""
    if result.timed_out:
        return None, TIMEOUT_MESSAGE
    used = None
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if lines and lines[-1].split()[0].isdigit():
        used = int(lines[-1].split()[0])
    if result.returncode == 0 and used is not None:
        return used, None
    stderr = next((line.strip() for line in result.stderr.splitlines() if line.strip()), None)
    error = stderr or result.error
    if error is None:
        error = "du 가 크기를 내지 않았다" if used is None else f"du 종료 코드 {result.returncode}"
    return used, error[:200]


def _has_glob(pattern: str) -> bool:
    return any(c in pattern for c in "*?[")


def expand_dir_paths(
    patterns: Sequence[str],
) -> tuple[list[str], list[str], list[tuple[str, int, int]]]:
    """(잴 경로, MAX_PATH 를 넘어 뺀 경로, MAX_DIRS 에 걸려 다 넣지 못한 (패턴, 찾은 수, 넣은 수)).

    glob 이 아닌 경로가 먼저다. 그다음 glob 마다 정렬한 결과로 남은 자리를 채운다. 잴 경로는 정렬해 돌려준다.
    """
    chosen: set[str] = set()
    too_long: list[str] = []
    cut: list[tuple[str, int, int]] = []
    # 두 번 적은 패턴은 한 번만 본다 (limit 오류도 하나). 안정 정렬이라 설정 순서는 그대로
    for pattern in sorted(dict.fromkeys(patterns), key=_has_glob):
        if _has_glob(pattern):
            matches = [p for p in glob.glob(pattern) if os.path.isdir(p) and not os.path.islink(p)]
        else:
            matches = [pattern]
        usable = []
        for path in sorted({os.path.normpath(p) for p in matches}):
            if len(path) > MAX_PATH:
                too_long.append(path)
            else:
                usable.append(path)
        for path in usable:
            if len(chosen) < MAX_DIRS:
                chosen.add(path)
        kept = sum(path in chosen for path in usable)
        if kept < len(usable):
            cut.append((pattern, len(usable), kept))
    return sorted(chosen), too_long, cut


def _not_a_dir(path: str) -> str | None:
    if os.path.islink(path):
        return "심볼릭 링크라 재지 않는다"
    if not os.path.exists(path):
        return "없는 경로다"
    if not os.path.isdir(path):
        return "디렉터리가 아니다"
    return None


@dataclass(frozen=True)
class DuSnapshot:
    dirs: tuple[dict[str, Any], ...] = ()  # DirUsage 필드
    errors: tuple[ReportError, ...] = ()


class DuWorker(Worker):
    name = "du"

    def __init__(
        self,
        patterns: Sequence[str],
        *,
        period: float,
        runner: Runner | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(period, runner=runner, clock=clock, after_end=True)
        self.patterns = tuple(patterns)
        self.snapshot = DuSnapshot()
        self._wall = wall_clock
        self._entries: dict[str, dict[str, Any]] = {}
        self._errors: tuple[ReportError, ...] = ()
        self._current: str | None = None  # 지금 du 가 도는 경로

    def run_pass(self) -> None:
        paths, too_long, cut = expand_dir_paths(self.patterns)
        errors = [
            ReportError(
                scope="node",
                item="limit",
                code="NOT_SUPPORTED",
                message=f"경로가 {MAX_PATH}자를 넘어 재지 않는다: {path[:120]}…",
            )
            for path in too_long
        ]
        errors += [
            ReportError(
                scope="node",
                item="limit",
                code="NOT_SUPPORTED",
                message=f"{pattern}: {found}개 중 {kept}개만 잰다",
            )
            for pattern, found, kept in cut
        ]
        self._errors = tuple(errors)
        # 지난 바퀴의 값은 다시 잴 때까지 그대로 보낸다
        self._entries = {
            p: self._entries.get(p)
            or {"path": p, "used_bytes": None, "measured_ts": None, "error": None}
            for p in paths
        }
        self._publish()
        for path in paths:
            if self._stop.is_set():
                break
            self._entries[path] = self._measure(path)
            self._publish()

    def _measure(self, path: str) -> dict[str, Any]:
        problem = _not_a_dir(path)
        if problem:
            return {"path": path, "used_bytes": None, "measured_ts": self._wall(), "error": problem}
        self._current = path
        try:
            result = self.run(du_command(path), DU_TIMEOUT_S)
        finally:
            self._current = None
        used, error = parse_du(result)
        return {"path": path, "used_bytes": used, "measured_ts": self._wall(), "error": error}

    def _publish(self) -> None:
        self.snapshot = DuSnapshot(tuple(dict(e) for e in self._entries.values()), self._errors)

    def current(self, now: float) -> DuSnapshot:
        """루프가 읽는 결과. du 하나가 시간 제한의 3배를 넘게 돌고 있으면 그 경로에 "응답 없음"."""
        snapshot, path = self.snapshot, self._current
        if path is None or not self.hung(now):
            return snapshot
        dirs = tuple(
            {**d, "error": HUNG_MESSAGE} if d["path"] == path else d for d in snapshot.dirs
        )
        return DuSnapshot(dirs, snapshot.errors)
