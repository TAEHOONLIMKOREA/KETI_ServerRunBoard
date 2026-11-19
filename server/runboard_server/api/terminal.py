"""노드 터미널 API. GET /api/v1/terminal/{kind}/{key} (이용자 이상) 는 접속 대상을 돌려주고, WebSocket
/api/v1/terminal/{kind}/{key}/ws 는 브라우저와 노드의 SSH 셸(PTY)을 잇는다.

WebSocket 은 브라우저가 헤더를 못 붙이므로 바로 받고, 첫 메시지(connect)의 세션 토큰으로 로그인을 본다. 검사 순서:
다른 사이트(Origin) → 설정·브라우저 주소 → 첫 메시지 자리(hub) → 토큰 → 계정(이용자 이상) → 노드(볼 수 있는
노드만, access.py) → 열 수 있는가(target.resolve. 사용 수준 포함) → 제한(hub) → SSH. 앞의 둘은 로그인 전이라 누구나
닿으므로 첫 메시지를 기다리기 전에 본다. 열린 터미널은 30초마다와 권한이 바뀔 때 세션과 권한을 다시 본다.
실패는 모두 {"type":"error"} 를 보내고 닫는다. HTTPException 은 쓰지 않는다 (핸드셰이크 거절은 브라우저가 까닭을 못
읽는다). 닫는 코드는 4400 잘못된 메시지, 4401 세션, 4403 허용 안 됨·제한·호스트 키, 4404 노드, 1011 SSH 실패,
1000 정상 종료다.

    브라우저 → 서버  글자 {"type":"connect","token","username","password","cols","rows"} (처음 한 번, 10초 안)
                      글자 {"type":"resize","cols","rows"}, 바이너리 = 입력
    서버 → 브라우저  글자 {"type":"status","state":"connecting"}
                      글자 {"type":"status","state":"connected","host","port","username","fingerprint"}
                      글자 {"type":"error","message"} / {"type":"exit","status"}, 바이너리 = 터미널 출력

핸들러는 이벤트 루프에서 돈다. 저장소·엔진·계정 서비스 호출은 전부 run_in_threadpool 로 넘기고 (DB 를 기다리는 동안
대시보드·보고가 멈추지 않게) 루프에서는 asyncssh 와 WebSocket 입출력만 한다.
접속 메시지와 그 필드(토큰·계정·비밀번호)는 로그에 남기지 않는다. 열림·닫힘 로그의 SSH 계정은 인증에 성공한 것이다.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass

import asyncssh
from asyncssh.saslprep import SASLPrepError
from fastapi import APIRouter, HTTPException, Request, WebSocket
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketDisconnect

from runboard_server.access import EVERYTHING, Scope
from runboard_server.accounts import token_hash
from runboard_server.api.accounts import UserScope
from runboard_server.terminal import ssh
from runboard_server.terminal.hub import LIMIT_MSG, OpenTerminal, TerminalHub
from runboard_server.terminal.target import (
    DISABLED,
    NO_KEY,
    OUTSIDE,
    SshTarget,
    TerminalTarget,
    in_networks,
    resolve,
)

log = logging.getLogger(__name__)

# 경로 전체에 require_user 를 걸지 않는다. WebSocket 경로에서 문지기가 HTTPException 을 내면 브라우저는 까닭 없이
# 끊긴다. 대상 조회(GET)에만 걸고 WebSocket 은 첫 메시지의 토큰으로 직접 본다
router = APIRouter(prefix="/api/v1/terminal", tags=["terminal"])

FIRST_MESSAGE_S = 10.0  # 접속 메시지를 기다리는 시간
FOLLOWUP_S = 6.0  # 종료 알림 뒤 한 번 더 보는 때. 계정 조회 캐시(5초)가 지난 뒤다
EXIT_WAIT_S = 2.0  # 출력이 끝난 뒤 종료 코드를 기다리는 시간
READ_CHUNK = 32 * 1024
COLS = (10, 500)
ROWS = (5, 200)

BAD_MESSAGE = "잘못된 메시지다"
CROSS_SITE = "다른 사이트에서는 열 수 없다"
NO_CONNECT = "접속 정보가 오지 않았다"
NO_DB = "DB 없이 실행 중이라 로그인할 수 없다"
LOGIN_NEEDED = "로그인이 필요하다"
PENDING = "승인 대기 중인 계정이다"
LOGIN_ENDED = "로그인이 끝났다"
ACCESS_ENDED = "이 서버의 터미널 권한이 없어졌다"
SERVER_ERROR = "서버 오류로 열 수 없다"
KEY_MISMATCH = "호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다"
BAD_CHARS = "SSH 계정에 쓸 수 없는 글자가 있다"
AUTH_FAILED = "인증에 실패했다"
UNREACHABLE = "연결할 수 없다"
NO_SHELL = "셸을 열 수 없다"
CONNECTION_LOST = "연결이 끊겼다"


@dataclass(frozen=True, repr=False)
class _Connect:
    """검사를 지난 접속 메시지. repr 을 막아 예외·로그에 비밀번호가 찍히지 않게 한다."""

    token: str
    username: str
    password: str
    cols: int
    rows: int

    def __repr__(self) -> str:
        return "_Connect(…)"


def _clamp(cols: int, rows: int) -> tuple[int, int]:
    return min(max(cols, COLS[0]), COLS[1]), min(max(rows, ROWS[0]), ROWS[1])


def _size(data: dict) -> tuple[int, int] | None:
    """cols·rows 가 정수(bool 아님)면 범위 안으로 맞춘 값."""
    cols, rows = data.get("cols"), data.get("rows")
    if type(cols) is not int or type(rows) is not int:
        return None
    return _clamp(cols, rows)


def _json_text(message: dict) -> dict | None:
    text = message.get("text")
    if text is None:
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):  # 아주 깊게 겹친 [[[…]]] 는 RecursionError 다
        return None
    return data if isinstance(data, dict) else None


def _parse_connect(message: dict) -> _Connect | None:
    """첫 메시지. 형식이 틀리면 None (값은 어디에도 남기지 않는다). 토큰이 없으면 빈 토큰이다 (4401)."""
    data = _json_text(message)
    if data is None or data.get("type") != "connect":
        return None
    token = data.get("token", "")
    username, password = data.get("username"), data.get("password")
    if not all(isinstance(v, str) for v in (token, username, password)):
        return None
    # 짝 없는 서로게이트(JSON 의 "\ud800")는 UTF-8 로 바꿀 수 없어 토큰 해시·SSH 에서 예외가 난다
    if any(unicodedata.category(c) == "Cs" for v in (token, username, password) for c in v):
        return None
    if not 1 <= len(username) <= 64 or any(
        c.isspace() or unicodedata.category(c) == "Cc" for c in username
    ):
        return None
    if not 1 <= len(password) <= 1024:
        return None
    size = _size(data)
    if size is None:
        return None
    return _Connect(token, username, password, *size)


def _parse_resize(message: dict) -> tuple[int, int] | None:
    data = _json_text(message)
    if data is None or data.get("type") != "resize":
        return None
    return _size(data)


def _node_address(app, kind: str, key: str) -> tuple[str, str | None] | None:
    """(화면 이름, 보고된 IP). 공용 엔진 락을 잡으므로 스레드풀에서 부른다. 모르는 종류·노드면 None."""
    engine = {"gpu": app.state.engine, "storage": app.state.storage}.get(kind)
    return None if engine is None else engine.node_address(key)


def _scope(app, account) -> Scope:
    access = getattr(app.state, "access", None)
    return access.scope(account) if access is not None else EVERYTHING


def _lookup(
    app, kind: str, key: str, client_host: str | None, scope: Scope
) -> tuple[TerminalTarget, SshTarget | None] | None:
    """(접속 대상, ssh_targets 행). 엔진 락과 DB 를 쓰므로 스레드풀에서 부른다.

    모르는 노드와 scope 가 보지 못하는 노드는 None 이다. 보기(view) 수준이면 열 수 없다는 까닭(NO_ACCESS)이 붙는다.
    """
    if not scope.sees(kind, key):
        return None
    node = _node_address(app, kind, key)
    if node is None:
        return None
    repo = app.state.repo
    row = repo.ssh_target(kind, key) if repo is not None else None
    target = resolve(
        app.state.config.terminal,
        kind=kind,
        key=key,
        display_name=node[0],
        reported_ip=node[1],
        ssh=row,
        client_host=client_host,
        allowed=scope.uses(kind, key),
    )
    return target, row


@router.get("/{kind}/{key}", response_model=TerminalTarget)
def terminal_target(kind: str, key: str, request: Request, scope: UserScope) -> TerminalTarget:
    """터미널 창이 먼저 읽는다. 열 수 없으면 available false 와 그 까닭(reason). 보지 못하는 노드는 404."""
    client = request.client.host if request.client else None
    found = _lookup(request.app, kind, key, client, scope)
    if found is None:
        raise HTTPException(status_code=404, detail=f"노드가 없다: {key}")
    return found[0]


# ---------------------------------------------------------------------- WebSocket


async def _send(ws: WebSocket, data: dict) -> bool:
    """글자 메시지 하나. 브라우저가 이미 끊었으면 False."""
    try:
        await ws.send_json(data)
    except (WebSocketDisconnect, RuntimeError, OSError):
        return False
    return True


async def _close(ws: WebSocket, code: int, last: dict | None = None) -> None:
    """마지막 메시지를 보내고 닫는다. 브라우저가 이미 끊었으면 조용히 끝낸다."""
    if last is not None and not await _send(ws, last):
        return
    with contextlib.suppress(WebSocketDisconnect, RuntimeError, OSError):
        await ws.close(code)


async def _fail(ws: WebSocket, code: int, message: str) -> None:
    await _close(ws, code, {"type": "error", "message": message})


def _refusal(ws: WebSocket, client: str) -> str | None:
    """첫 메시지를 기다리기 전에 막는 까닭. 막지 않으면 None (로그인 전이라 누구나 여기까지 온다).

    Origin 이 있으면 그 호스트[:포트]가 Host 와 같아야 한다 (WebSocket 에는 CORS 가 걸리지 않아 다른 사이트의
    페이지도 연다). Origin 이 없으면(브라우저가 아니다) 다음 검사로 간다. 설정·브라우저 주소는 resolve 와 같은
    까닭을 쓴다.
    """
    origin = ws.headers.get("origin")
    if origin is not None:
        try:
            netloc = urllib.parse.urlsplit(origin).netloc
        except ValueError:  # 닫히지 않은 IPv6 대괄호 등
            netloc = ""
        if netloc.lower() != ws.headers.get("host", "").lower():
            return CROSS_SITE
    cfg = ws.app.state.config.terminal
    if not cfg.enabled:
        return DISABLED
    if not in_networks(client, cfg.allowed_clients):
        return OUTSIDE
    return None


@router.websocket("/{kind}/{key}/ws")
async def terminal_ws(websocket: WebSocket, kind: str, key: str) -> None:
    await websocket.accept()
    client = websocket.client.host if websocket.client else ""  # 빈 주소는 내부망 검사에서 막힌다
    refused = _refusal(websocket, client)
    if refused is not None:
        await _fail(websocket, 4403, refused)
        return
    hub: TerminalHub = websocket.app.state.terminals
    if not hub.begin_wait(client):
        await _fail(websocket, 4403, LIMIT_MSG)
        return
    try:
        first = await asyncio.wait_for(websocket.receive(), FIRST_MESSAGE_S)
    except asyncio.TimeoutError:
        await _fail(websocket, 4400, NO_CONNECT)
        return
    finally:
        hub.end_wait(client)
    if first["type"] == "websocket.disconnect":
        return
    connect = _parse_connect(first)
    if connect is None:
        await _fail(websocket, 4400, BAD_MESSAGE)
        return
    await _open(websocket, kind, key, connect)


async def _open(ws: WebSocket, kind: str, key: str, connect: _Connect) -> None:
    """접속 메시지를 받은 뒤: 세션 → 노드 → 열 수 있는가 → 제한 → SSH."""
    app = ws.app
    hub: TerminalHub = app.state.terminals
    accounts = app.state.accounts
    client = ws.client.host if ws.client else None
    if accounts is None:
        await _fail(ws, 4401, NO_DB)
        return
    try:
        account = await run_in_threadpool(accounts.lookup, connect.token)
    except Exception:
        log.exception("터미널 세션 조회 실패")
        await _fail(ws, 1011, SERVER_ERROR)
        return
    if account is None:
        await _fail(ws, 4401, LOGIN_NEEDED)
        return
    if account.role == "pending":
        await _fail(ws, 4403, PENDING)
        return
    try:
        found = await run_in_threadpool(_lookup, app, kind, key, client, _scope(app, account))
    except Exception:
        log.exception("터미널 접속 대상 조회 실패")
        await _fail(ws, 1011, SERVER_ERROR)
        return
    if found is None:
        await _fail(ws, 4404, f"노드가 없다: {key}")
        return
    target, row = found
    if not target.available or row is None or not row.host_key:
        await _fail(ws, 4403, target.reason or NO_KEY)
        return
    terminal = OpenTerminal(
        account_id=account.id,
        token_hash=token_hash(connect.token),
        kind=kind,
        key=key,
        loop=asyncio.get_running_loop(),
    )
    refused = hub.admit(terminal)
    if refused is not None:
        await _fail(ws, 4403, refused)
        return
    try:
        await _ssh(ws, terminal, account.login_id, target, row.host_key, connect, client)
    finally:
        hub.release(terminal)


async def _ssh(
    ws: WebSocket,
    terminal: OpenTerminal,
    login_id: str,
    target: TerminalTarget,
    host_key: str,
    connect: _Connect,
    client: str | None,
) -> None:
    """SSH 접속 → 셸 → 중계. 끝나면 SSH 를 닫는다 (브라우저가 닫아도, 셸이 끝나도)."""
    app = ws.app
    cfg = app.state.config.terminal
    hub: TerminalHub = app.state.terminals
    where = f"{target.host}:{target.port}"
    who = f"{login_id} → {target.display_name}"
    if not await _send(ws, {"type": "status", "state": "connecting"}):
        return
    ssh_client = ssh.Client(connect.password)  # 접속 뒤에 비밀번호를 보냈는지 본다
    try:
        conn = await ssh.connect(
            target.host,
            target.port,
            connect.username,
            ssh_client,
            host_key,
            cfg.connect_timeout_s,
        )
    except asyncssh.KeyImportError:
        log.warning("터미널: 등록된 호스트 키를 읽을 수 없다: %s (%s)", who, where)
        await _fail(ws, 4403, KEY_MISMATCH)
        return
    except asyncssh.HostKeyNotVerifiable:
        log.warning("터미널 호스트 키 불일치: %s (%s, 접속 %s)", who, where, client)
        await _fail(ws, 4403, KEY_MISMATCH)
        return
    except asyncssh.PermissionDenied:
        log.info("터미널 인증 실패: %s (%s, 접속 %s)", who, where, client)
        await _fail(ws, 1011, AUTH_FAILED)
        return
    except SASLPrepError as exc:
        # SASLprep 이 받지 않는 SSH 계정 (U+200E 같은 방향 표시, 사용자 정의 영역 글자 등). 접속 전에 난다
        log.info("터미널 접속 실패: %s (%s, 접속 %s): %s", who, where, client, type(exc).__name__)
        await _fail(ws, 4400, BAD_CHARS)
        return
    except (OSError, ValueError, asyncio.TimeoutError, asyncssh.Error) as exc:
        # 예외 글에는 SSH 계정이 들어 있을 수 있어 종류만 남긴다. ValueError 는 IDNA 로 바꿀 수 없는 관리자 주소
        # ('a..b', 63자 넘는 이름) 등이다. KeyImportError·SASLPrepError 도 ValueError 라 그 앞에 둔다
        log.info("터미널 접속 실패: %s (%s, 접속 %s): %s", who, where, client, type(exc).__name__)
        await _fail(ws, 1011, UNREACHABLE)
        return
    finally:
        # 결과가 어떻든(성공·오류·취소) 인증을 기다리던 몫을 푼다. 실패로는 비밀번호를 보냈는데 인증되지 않은 접속을
        # 모두 센다 (ssh.Client.failed: 거절만이 아니라 노드가 끊거나 보낸 뒤 시간이 다 돼도 노드의 fail2ban 은 센다)
        hub.auth_done(terminal, ssh_client.failed)
    started: float | None = None
    try:
        try:
            # 로그인 셸 (명령 없이). PTY 라 stderr 도 한 흐름으로 온다
            process = await conn.create_process(
                term_type="xterm-256color",
                term_size=(connect.cols, connect.rows),
                encoding=None,
                stderr=asyncssh.STDOUT,
            )
        except (OSError, asyncssh.Error) as exc:
            log.info("터미널 셸 열기 실패: %s (%s): %s", who, where, type(exc).__name__)
            await _fail(ws, 1011, NO_SHELL)
            return
        connected = {
            "type": "status",
            "state": "connected",
            "host": target.host,
            "port": target.port,
            "username": connect.username,
            "fingerprint": target.fingerprint,
        }
        if not await _send(ws, connected):
            return
        started = time.monotonic()
        log.info("터미널 열림: %s (%s@%s, 접속 %s)", who, connect.username, where, client)
        code, last = await _relay(ws, process, terminal, connect.token)
        if code is not None:
            await _close(ws, code, last)
    finally:
        conn.close()
        if started is not None:
            log.info(
                "터미널 닫힘: %s (%s@%s, 접속 %s, %.0f초)",
                who,
                connect.username,
                where,
                client,
                time.monotonic() - started,
            )


async def _relay(
    ws: WebSocket, process, terminal: OpenTerminal, token: str
) -> tuple[int | None, dict | None]:
    """브라우저 ↔ 셸. 먼저 끝난 쪽으로 (닫는 코드, 마지막 메시지)를 정한다. 브라우저가 닫았으면 (None, None).

    세션 종료(로그아웃·삭제·대기자로 강등)가 가장 앞이고, 그다음 브라우저 쪽, 마지막이 셸 쪽이다.
    """
    output = asyncio.create_task(_pump_output(ws, process))
    typing = asyncio.create_task(_pump_input(ws, process))
    watch = asyncio.create_task(_watch(ws, terminal, token))
    tasks = (output, typing, watch)
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)

    def ended(task: asyncio.Task):
        """스스로 끝난 태스크의 결과 (취소됐거나 예외면 None)."""
        if task.cancelled() or task.exception() is not None:
            if not task.cancelled():
                log.warning("터미널 중계 오류: %s", type(task.exception()).__name__)
            return None
        return task.result()

    session = ended(watch)
    if session is not None:
        code, message = session
        return code, {"type": "error", "message": message}
    browser = ended(typing)
    if browser == "bad":
        return 4400, {"type": "error", "message": BAD_MESSAGE}
    shell = ended(output)
    if browser == "client" or shell == "client":
        return None, None
    if shell == "eof":
        with contextlib.suppress(asyncio.TimeoutError, asyncssh.Error, OSError):
            await asyncio.wait_for(process.wait_closed(), EXIT_WAIT_S)
        if process.exit_status is not None:
            return 1000, {"type": "exit", "status": process.exit_status}
    return 1011, {"type": "error", "message": CONNECTION_LOST}


async def _pump_output(ws: WebSocket, process) -> str:
    """셸 → 브라우저. 'eof' 셸 출력이 끝났다, 'lost' SSH 가 끊겼다, 'client' 브라우저가 끊겼다."""
    while True:
        try:
            data = await process.stdout.read(READ_CHUNK)
        except (asyncssh.Error, OSError):
            return "lost"
        if not data:
            return "eof"
        try:
            await ws.send_bytes(data)
        except (WebSocketDisconnect, RuntimeError, OSError):
            return "client"


async def _pump_input(ws: WebSocket, process) -> str:
    """브라우저 → 셸. 바이너리는 입력, 글자는 resize. 'client' 브라우저가 닫았다, 'bad' 잘못된 메시지,
    'lost' 셸에 쓸 수 없다.
    """
    while True:
        message = await ws.receive()
        if message["type"] == "websocket.disconnect":
            return "client"
        data = message.get("bytes")
        try:
            if data is not None:
                if data:
                    process.stdin.write(data)
                    await process.stdin.drain()  # SSH 창이 차면 브라우저 입력을 늦춘다
                continue
            size = _parse_resize(message)
            if size is None:
                return "bad"
            process.change_terminal_size(*size)
        except (asyncssh.Error, OSError):
            return "lost"


async def _watch(ws: WebSocket, terminal: OpenTerminal, token: str) -> tuple[int, str]:
    """세션이 끝나거나 권한이 없어지면 (닫는 코드, 까닭)을 돌려준다: 세션이 없으면 4401, 대기자로 바뀌었으면 4403,
    이 노드에 사용(use) 수준이 아니게 됐으면 4403 ACCESS_ENDED.

    hub.recheck_s(30초)마다, 그리고 종료 알림(hub.revoked)·권한 변경 알림(hub.access_changed)이 오면 바로 계정
    서비스로 세션을 다시 보고(스레드풀, 5초 캐시) 권한 사본으로 수준을 본다. 알림과 겹친 조회가 옛 값을 캐시에 넣었을
    수 있어 알림 뒤에는 캐시가 지난 뒤 한 번 더 본다. DB 오류는 닫지 않고 다음에 다시 본다.
    """
    hub: TerminalHub = ws.app.state.terminals
    accounts = ws.app.state.accounts
    followup = False
    while True:
        try:
            await asyncio.wait_for(terminal.wake.wait(), FOLLOWUP_S if followup else hub.recheck_s)
            woke = True
        except asyncio.TimeoutError:
            woke = False
        terminal.wake.clear()
        if terminal.gone:
            return 4401, LOGIN_ENDED
        try:
            account = await run_in_threadpool(accounts.lookup, token)
        except Exception:
            log.warning("터미널 세션 다시 보기 실패. 다음에 다시 본다", exc_info=True)
            followup = False
            continue
        if account is None:
            return 4401, LOGIN_ENDED
        if account.role == "pending":
            return 4403, LOGIN_ENDED
        if not _scope(ws.app, account).uses(terminal.kind, terminal.key):
            return 4403, ACCESS_ENDED
        followup = woke
