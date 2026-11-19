"""열린 터미널 목록과 SSH 인증 실패 기록 (app.state.terminals 에 하나).

제한을 여기서 센다: 첫 메시지를 기다리는 소켓 수(전체·접속 주소별), 계정당·전체 터미널 수(인증된 접속 메시지를
받은 때부터), (계정, 노드)·노드별 SSH 인증 실패 수(흐르는 10분, 인증 결과를 기다리는 접속도 하나씩). 노드에 가는
접속은 모두 이 서버의 IP 에서 나가므로 실패를 묶어 세어야 노드의 fail2ban 이 이 서버를 막지 않는다.

이벤트 루프에서 고친다. 세션 종료 알림(AccountService 의 revoke 리스너)은 아무 스레드에서나 오므로 상태는 모두
threading.Lock 으로 지키고(잠깐만 잡는다), 알림은 loop.call_soon_threadsafe 로 그 터미널의 루프에 넘긴다.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from runboard_server.config import TerminalSection

MAX_WAITING = 16  # 첫 메시지(connect)를 기다리는 소켓 수
MAX_WAITING_PER_IP = 4  # 그중 한 접속 주소가 차지하는 수. 한 곳이 자리를 다 잡아 남을 막지 못하게
RECHECK_S = 30.0  # 열린 터미널이 세션을 다시 보는 간격
FAILURE_WINDOW_S = 600.0
# 실패한 접속 하나가 노드에 비밀번호를 한 번 보낸다 (ssh.Client). fail2ban 의 기본 sshd 감옥은 10분에 5번이면
# 막으므로 노드 하나에 4번까지만 보낸다 (인증 결과를 기다리는 접속도 센다, admit)
FAILURES_PER_PAIR = 3  # (계정, 노드) 하나의 인증 실패 상한 (흐르는 10분)
FAILURES_PER_NODE = 4  # 노드 하나(모든 계정)의 인증 실패 상한
_TABLE_CAP = 10_000

LIMIT_MSG = "터미널을 더 열 수 없다"
FAILURE_MSG = "접속 실패가 너무 많다. 잠시 뒤 다시 한다"


@dataclass(eq=False)
class OpenTerminal:
    """열린 터미널 하나. 인증된 접속 메시지를 받고 제한을 지난 때부터 닫힐 때까지 목록에 있다."""

    account_id: int
    token_hash: str
    kind: str
    key: str
    loop: asyncio.AbstractEventLoop
    wake: asyncio.Event = field(default_factory=asyncio.Event)  # 세션을 바로 다시 본다
    gone: bool = False  # 그 세션이 지워졌다 (로그아웃·만료). 조회 없이 닫는다
    authenticating: bool = False  # SSH 인증 결과를 기다린다 (admit 이 세우고 auth_done 이 내린다)

    def notify(self, gone: bool) -> None:
        """세션 종료 알림. 이 터미널의 루프에서 불린다."""
        if gone:
            self.gone = True
        self.wake.set()


def _count(table: dict, key, now: float) -> int:
    """key 의 흐르는 10분 안 실패 수. 지난 기록은 버리고 비면 키를 지운다."""
    stamps = table.get(key)
    if not stamps:
        return 0
    stamps[:] = [t for t in stamps if t > now - FAILURE_WINDOW_S]
    if not stamps:
        del table[key]
    return len(stamps)


def _record(table: dict, key, now: float) -> None:
    if key not in table:
        table[key] = []
        while len(table) > _TABLE_CAP:  # 가장 먼저 들어온 키부터 버린다
            table.pop(next(iter(table)))
    table[key].append(now)


class TerminalHub:
    """열린 터미널·제한·인증 실패. 시계는 엔진 시계를 받는다 (테스트가 시각을 옮긴다)."""

    def __init__(self, cfg: TerminalSection, clock: Callable[[], float]) -> None:
        self.cfg = cfg
        self.clock = clock
        self.recheck_s = RECHECK_S
        self._lock = threading.Lock()
        self._open: list[OpenTerminal] = []
        self._waiting: dict[str, int] = {}  # 접속 주소 → 첫 메시지를 기다리는 소켓 수
        self._pair_fails: dict[tuple[int, str, str], list[float]] = {}
        self._node_fails: dict[tuple[str, str], list[float]] = {}

    # ------------------------------------------------------------------ 인증 전 (첫 메시지 대기)

    def begin_wait(self, ip: str) -> bool:
        with self._lock:
            mine = self._waiting.get(ip, 0)
            if mine >= MAX_WAITING_PER_IP or sum(self._waiting.values()) >= MAX_WAITING:
                return False
            self._waiting[ip] = mine + 1
            return True

    def end_wait(self, ip: str) -> None:
        with self._lock:
            left = self._waiting.get(ip, 0) - 1
            if left > 0:
                self._waiting[ip] = left
            else:
                self._waiting.pop(ip, None)

    # ------------------------------------------------------------------ 열린 터미널

    def admit(self, terminal: OpenTerminal) -> str | None:
        """제한 안이면 목록에 넣고 None, 아니면 거절 까닭.

        받은 접속은 SSH 인증 결과가 올 때까지(auth_done) 실패 몫을 하나 잡는다. 실패는 결과가 와야 기록되므로
        잡지 않으면 동시에 연 접속이 모두 확인을 지나 노드에 상한보다 많이 보낸다. 기록된 실패로 막히면
        FAILURE_MSG, 결과를 기다리는 접속 때문이면 곧 풀리므로 LIMIT_MSG 다.
        """
        now = self.clock()
        pair = (terminal.account_id, terminal.kind, terminal.key)
        node = (terminal.kind, terminal.key)
        with self._lock:
            mine = sum(1 for t in self._open if t.account_id == terminal.account_id)
            if len(self._open) >= self.cfg.max_total or mine >= self.cfg.max_per_account:
                return LIMIT_MSG
            pair_fails = _count(self._pair_fails, pair, now)
            node_fails = _count(self._node_fails, node, now)
            if pair_fails >= FAILURES_PER_PAIR or node_fails >= FAILURES_PER_NODE:
                return FAILURE_MSG
            trying = [t for t in self._open if t.authenticating and (t.kind, t.key) == node]
            pair_trying = sum(1 for t in trying if t.account_id == terminal.account_id)
            if (
                pair_fails + pair_trying >= FAILURES_PER_PAIR
                or node_fails + len(trying) >= FAILURES_PER_NODE
            ):
                return LIMIT_MSG
            terminal.authenticating = True
            self._open.append(terminal)
        return None

    def auth_done(self, terminal: OpenTerminal, failed: bool) -> None:
        """SSH 인증 결과가 왔다 (성공·인증 실패·다른 오류·취소). 잡은 몫을 풀고 failed(비밀번호를 보냈는데 인증되지
        않았다, ssh.Client.failed)면 실패로 기록한다 (계정·노드 둘 다에 센다). 부르지 못하고 닫혀도 release 가 목록에서
        빼므로 몫이 남지 않는다.
        """
        now = self.clock()
        with self._lock:
            terminal.authenticating = False
            if failed:
                _record(self._pair_fails, (terminal.account_id, terminal.kind, terminal.key), now)
                _record(self._node_fails, (terminal.kind, terminal.key), now)

    def release(self, terminal: OpenTerminal) -> None:
        with self._lock:
            if terminal in self._open:
                self._open.remove(terminal)

    def open_count(self) -> int:
        with self._lock:
            return len(self._open)

    def authenticating_count(self) -> int:
        """SSH 인증 결과를 기다리는 터미널 수."""
        with self._lock:
            return sum(1 for t in self._open if t.authenticating)

    # ------------------------------------------------------------------ 세션 종료 알림

    def revoked(self, account_id: int, hashed: str | None, reason: str) -> None:
        """AccountService 의 revoke 리스너. 아무 스레드에서나 온다.

        hashed 가 있으면(로그아웃·만료) 그 세션의 터미널을 조회 없이 닫는다. 없으면(역할 변경·계정 삭제·비밀번호
        변경·재설정) 그 계정의 터미널이 세션을 바로 다시 본다. 남은 세션이면 그대로 둔다.
        """
        with self._lock:
            hits = [
                t
                for t in self._open
                if t.account_id == account_id and (hashed is None or t.token_hash == hashed)
            ]
        for terminal in hits:
            with contextlib.suppress(RuntimeError):  # 루프가 이미 닫혔다 (서버 종료 중)
                terminal.loop.call_soon_threadsafe(terminal.notify, hashed is not None)

    def access_changed(self) -> None:
        """서버 권한(그룹·구성원·그룹의 서버)이 바뀌었다. 열린 터미널이 모두 세션과 권한을 바로 다시 본다.

        관리 API 가 권한 사본을 바꾼 뒤 부른다 (스레드풀에서).
        """
        with self._lock:
            hits = list(self._open)
        for terminal in hits:
            with contextlib.suppress(RuntimeError):
                terminal.loop.call_soon_threadsafe(terminal.notify, False)
