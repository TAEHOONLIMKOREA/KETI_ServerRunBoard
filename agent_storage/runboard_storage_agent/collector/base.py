"""수집기 인터페이스. system 과 fake 두 구현이 있다."""

from __future__ import annotations

from typing import Protocol

from runboard_common.storage import StorageReport


class Collector(Protocol):
    def start(self) -> None:
        """백그라운드 워커(외부 명령)를 시작한다."""
        ...

    def prime(self) -> None:
        """--once 용: 워커가 할 일을 한 바퀴 지금 돈다 (du 는 빼고)."""
        ...

    def collect(self) -> StorageReport:
        """현재 노드 상태를 보고 1건으로 만든다. 실패한 항목은 errors 에 담고 예외를 던지지 않는다."""
        ...

    def close(self) -> None: ...
