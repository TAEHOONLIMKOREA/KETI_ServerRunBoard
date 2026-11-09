"""백그라운드 워커. 외부 명령(smartctl·zpool·du)은 이 스레드들에서만 돈다.

보고 루프는 /proc·/sys·statvfs 만 읽고 명령을 기다리지 않는다. 워커는 결과를 새 객체로 만들어 통째로 바꿔
끼우고(snapshot), 루프는 가장 최근 것을 읽는다. 명령 하나가 시간 제한의 HUNG_FACTOR 배보다 오래 돌고 있으면
hung() 이 True 다. 루프는 그때 "응답 없음" 오류를 붙이고 지난 값을 그대로 보낸다.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence

from runboard_storage_agent.commands import CommandResult, Runner, run_command

log = logging.getLogger(__name__)

HUNG_FACTOR = 3.0
HUNG_MESSAGE = "응답 없음"
LINGER_POLL_S = 1.0  # 죽지 않은 프로세스가 끝났는지 보는 간격


class Worker:
    """period 마다 run_pass() 를 도는 데몬 스레드. after_end 면 간격을 지난 바퀴가 끝난 때부터 잰다."""

    name = "worker"

    def __init__(
        self,
        period: float,
        *,
        runner: Runner | None = None,
        clock: Callable[[], float] = time.monotonic,
        after_end: bool = False,
    ) -> None:
        self.period = period
        self.after_end = after_end
        self.passes = 0  # 끝낸 바퀴 수
        self._runner = runner or run_command
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._busy: tuple[float, float] | None = None  # (지금 명령의 시작 시각, 시간 제한)

    def run_pass(self) -> None:
        raise NotImplementedError

    def run_once(self) -> None:
        """한 바퀴. 예외는 남기고 삼킨다 (워커가 죽으면 값이 영영 갱신되지 않는다)."""
        try:
            self.run_pass()
        except Exception:
            log.exception("%s 워커 실패", self.name)
        self.passes += 1

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name=f"runboard-{self.name}", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def hung(self, now: float) -> bool:
        busy = self._busy
        return busy is not None and now - busy[0] > HUNG_FACTOR * busy[1]

    def run(self, argv: Sequence[str], timeout: float) -> CommandResult:
        """명령 하나를 실행한다. 도는 동안 hung() 이 그 시작 시각을 본다."""
        self._busy = (self._clock(), timeout)
        try:
            result = self._runner(argv, timeout)
            proc = result.lingering
            # 죽지 않은 프로세스가 끝날 때까지 새 명령을 띄우지 않는다. 그동안 루프는 응답 없음을 알린다.
            # --once 처럼 루프 스레드에서 직접 돌 때는 기다리지 않는다
            if proc is not None and threading.current_thread() is self._thread:
                while proc.poll() is None and not self._stop.wait(LINGER_POLL_S):
                    pass
            return result
        finally:
            self._busy = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            started = self._clock()
            self.run_once()
            elapsed = self._clock() - started
            self._stop.wait(self.period if self.after_end else max(0.0, self.period - elapsed))
