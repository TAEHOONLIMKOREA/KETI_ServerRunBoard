"""외부 명령 실행. smartctl·zpool·zfs·du 는 모두 여기를 거친다.

모든 명령에 시간 제한이 있다. 시간이 지나면 죽이고 KILL_WAIT_S 만 더 기다린다. subprocess.run 은 죽인 뒤 끝날
때까지 기다리므로, 끊을 수 없는 I/O(D 상태)에 걸린 명령이면 영영 돌아오지 않는다. 그래도 끝나지 않은 프로세스는
CommandResult.lingering 으로 넘긴다. 워커는 그것이 끝날 때까지 새 명령을 띄우지 않는다 (같은 장치에 매달린
프로세스가 쌓이지 않게).

LC_ALL=C 로 실행해 출력 문구가 번역되지 않게 하고, PATH 에 sbin 을 더한다 (smartctl·zpool 이 있는 곳).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

KILL_WAIT_S = 5.0
TIMEOUT_MESSAGE = "시간 초과"
_SBIN = ("/usr/local/sbin", "/usr/sbin", "/sbin")


@dataclass
class CommandResult:
    returncode: int | None = None  # None = 실행하지 못했거나 시간 초과로 죽였다
    stdout: str = ""
    stderr: str = ""
    missing: bool = False  # 명령이 설치돼 있지 않다
    timed_out: bool = False
    error: str | None = None  # 실행하지 못한 사유
    lingering: Any = None  # 죽였는데도 끝나지 않은 프로세스 (poll() 이 None 인 동안 살아 있다)

    def first_line(self, limit: int = 200) -> str | None:
        """사유로 보여 줄 한 줄: stderr 첫 줄, 없으면 stdout 첫 줄, 없으면 error."""
        for text in (self.stderr, self.stdout):
            for line in text.splitlines():
                if line.strip():
                    return line.strip()[:limit]
        return self.error[:limit] if self.error else None


Runner = Callable[[Sequence[str], float], CommandResult]


def command_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env["LC_ALL"] = "C"
    parts = [p for p in env.get("PATH", "/usr/bin:/bin").split(":") if p]
    parts += [p for p in _SBIN if p not in parts]
    env["PATH"] = ":".join(parts)
    return env


def _text(data: bytes | None) -> str:
    return data.decode("utf-8", "replace") if data else ""


def run_command(
    argv: Sequence[str], timeout: float, *, kill_wait: float = KILL_WAIT_S
) -> CommandResult:
    """명령을 실행해 결과를 돌려준다. 예외를 던지지 않는다."""
    try:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=command_env(),
        )
    except FileNotFoundError:
        return CommandResult(missing=True, error=f"명령이 없다: {argv[0]}")
    except OSError as exc:
        return CommandResult(error=f"{argv[0]}: {exc.strerror or exc}")
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            out, err = proc.communicate(timeout=kill_wait)
        except subprocess.TimeoutExpired:
            # 끊을 수 없는 I/O 라 죽지 않았거나, 자식 프로세스가 파이프를 잡고 있다. 더 기다리지 않는다
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            return CommandResult(
                timed_out=True,
                error=TIMEOUT_MESSAGE,
                lingering=proc if proc.poll() is None else None,
            )
        return CommandResult(
            stdout=_text(out), stderr=_text(err), timed_out=True, error=TIMEOUT_MESSAGE
        )
    return CommandResult(returncode=proc.returncode, stdout=_text(out), stderr=_text(err))
