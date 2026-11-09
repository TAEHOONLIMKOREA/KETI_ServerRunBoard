"""스토리지 에이전트 테스트 공용 픽스처: 가짜 /proc·/sys·/etc 트리와 미리 정한 출력을 돌려주는 명령 실행기."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from runboard_storage_agent.commands import CommandResult


class Tree:
    """tmp_path 아래의 가짜 루트. proc·sys·etc 를 SystemCollector 에 넘긴다."""

    def __init__(self, root: Path) -> None:
        self.root = root
        for name in ("proc", "sys", "etc"):
            (root / name).mkdir(exist_ok=True)

    @property
    def proc(self) -> str:
        return str(self.root / "proc")

    @property
    def sys(self) -> str:
        return str(self.root / "sys")

    @property
    def etc(self) -> str:
        return str(self.root / "etc")

    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def mkdir(self, rel: str) -> Path:
        path = self.root / rel
        path.mkdir(parents=True, exist_ok=True)
        return path

    def link(self, rel: str, target: str) -> Path:
        """rel 에 target(트리 안 상대 경로)을 가리키는 심볼릭 링크."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        dest = self.root / target
        dest.mkdir(parents=True, exist_ok=True)
        os.symlink(dest, path)
        return path

    def block_disk(
        self,
        name: str,
        sectors: int,
        *,
        rotational: int = 1,
        model: str | None = None,
        serial: str | None = None,
        device_target: str | None = None,
    ) -> None:
        base = f"sys/block/{name}"
        self.write(f"{base}/size", f"{sectors}\n")
        self.write(f"{base}/queue/rotational", f"{rotational}\n")
        if device_target:
            self.link(f"{base}/device", device_target)
            device = device_target
        else:
            device = f"{base}/device"
            self.mkdir(device)
        if model is not None:
            self.write(f"{device}/model", f"{model}  \n")
        if serial is not None:
            self.write(f"{device}/serial", f"{serial}\n")


class CannedRunner:
    """명령 → 미리 정한 결과. 키는 argv 의 앞부분 튜플이고 가장 길게 맞는 것을 쓴다. 모르는 명령은 '없음'.

    값이 함수면 argv 를 넘겨 부른다. 받은 명령은 calls 에 남는다. block 에 맞는 명령은 release 가 set 될 때까지
    멈춘다 (멈춘 명령 흉내).
    """

    def __init__(self, responses: dict[tuple[str, ...], object] | None = None) -> None:
        self.responses: dict[tuple[str, ...], object] = dict(responses or {})
        self.calls: list[tuple[str, ...]] = []
        self.block: tuple[str, ...] | None = None
        self.blocked = threading.Event()
        self.release = threading.Event()

    def __call__(self, argv: Sequence[str], timeout: float) -> CommandResult:
        argv = tuple(argv)
        self.calls.append(argv)
        if self.block is not None and argv[: len(self.block)] == self.block:
            self.blocked.set()
            self.release.wait(10)
        keys = [k for k in self.responses if argv[: len(k)] == k]
        if not keys:
            return CommandResult(missing=True, error=f"명령이 없다: {argv[0]}")
        value = self.responses[max(keys, key=len)]
        return value(argv) if callable(value) else value  # type: ignore[return-value]


def ok(stdout: str = "", returncode: int = 0, stderr: str = "") -> CommandResult:
    return CommandResult(returncode=returncode, stdout=stdout, stderr=stderr)


class FakeStat:
    """os.statvfs_result 흉내."""

    def __init__(self, blocks: int, bfree: int, bavail: int, files: int = 0, ffree: int = 0):
        self.f_frsize = 4096
        self.f_blocks = blocks
        self.f_bfree = bfree
        self.f_bavail = bavail
        self.f_files = files
        self.f_ffree = ffree


def wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path)


@pytest.fixture
def helpers():
    """테스트 파일끼리 import 할 수 없어(--import-mode=importlib) 도우미를 픽스처로 넘긴다."""

    class Helpers:
        CannedRunner = CannedRunner
        FakeStat = FakeStat
        ok = staticmethod(ok)
        wait_until = staticmethod(wait_until)

    return Helpers
