"""노드 터미널: 접속 대상 판정, 호스트 키 등록(관리 API), WebSocket 프로토콜(검사 순서와 닫는 코드), SSH 중계
(PTY·입출력·크기 변경·종료 코드), 제한, 세션 종료 알림, 그리고 서버 프로세스의 SSH 신원을 쓰지 않는 것.

SSH 서버는 테스트 안에서 asyncssh 로 띄운다 (127.0.0.1 의 빈 포트, 자기 이벤트 루프 스레드). 비밀번호와 키보드
대화형(질문 '암호: ') 인증, 크기를 알려 주는 작은 에코 셸이다. 노드는 관리 API 의 SSH 주소로 그 서버를 가리킨다.
WebSocket 은 Starlette TestClient 로 몬다. 내부망 브라우저는 client=("10.0.0.5", 50000) 이다.
로그인은 진짜 계정·세션을 쓴다 (WebSocket 은 첫 메시지의 토큰을 계정 서비스로 본다).
"""

import asyncio
import contextlib
import json
import logging
import socket
import threading
import time

import anyio
import asyncssh
import pytest
from fastapi.testclient import TestClient

from runboard_server.accounts import hash_password, token_hash
from runboard_server.api import terminal as terminal_api
from runboard_server.config import TerminalSection
from runboard_server.main import create_app
from runboard_server.terminal import ssh
from runboard_server.terminal import target as tg
from runboard_server.terminal.hub import FAILURE_MSG, LIMIT_MSG, OpenTerminal, TerminalHub
from runboard_server.terminal.target import SshTarget, resolve

T0 = 1_760_600_000.0
PASSWORD = "node-pass-1"
LAN = ("10.0.0.5", 50000)
WAN = ("203.0.113.9", 50000)
WS = "/api/v1/terminal/storage/nas01/ws"
TARGET = "/api/v1/terminal/storage/nas01"


# ---------------------------------------------------------------------- 테스트 SSH 서버


class Sshd:
    """테스트 SSH 서버 하나. 인증 시도를 events 에 남긴다: ("begin", 계정), ("password"|"kbdint", 성공),
    ("publickey", 지문). hold 를 정하면 비밀번호 확인 결과를 그것이 설 때까지 늦춘다 (노드의 pam_faildelay 처럼).
    drop 이면 틀린 비밀번호에 실패를 알리지 않고 끊는다 (노드의 MaxAuthTries 1 처럼).
    """

    def __init__(self, host: str, mode: str, key, authorized) -> None:
        self.host = host
        self.mode = mode  # password | kbdint | both | publickey (비밀번호 방법을 받지 않는다)
        self.key = key  # 서버 호스트 키
        self.authorized = authorized  # 받아 주는 사용자 공개 키 (없으면 공개 키 인증은 늘 실패)
        self.hold: threading.Event | None = None
        self.drop = False
        self.events: list[tuple] = []
        self.port = 0
        self.acceptor = None
        self.servers: SshServers | None = None

    @property
    def fingerprint(self) -> str:
        return self.key.get_fingerprint()

    def stop(self) -> None:
        """듣기를 멈춘다. 그 뒤 이 포트로의 연결은 거부된다."""
        self.servers.stop(self)

    def count(self, name: str) -> int:
        return sum(1 for e in self.events if e[0] == name)


class _AuthServer(asyncssh.SSHServer):
    def __init__(self, sshd: Sshd) -> None:
        self.sshd = sshd

    def begin_auth(self, username: str) -> bool:
        self.sshd.events.append(("begin", username))
        return True

    def password_auth_supported(self) -> bool:
        return self.sshd.mode in ("password", "both")

    def validate_password(self, username: str, password: str):
        ok = password == PASSWORD
        self.sshd.events.append(("password", ok))
        return self._answer(ok)

    def kbdint_auth_supported(self) -> bool:
        return self.sshd.mode in ("kbdint", "both")

    def get_kbdint_challenge(self, username, lang, submethods):
        return "", "", "", [("암호: ", False)]  # 번역된 PAM 질문 ('password' 가 없다)

    def validate_kbdint_response(self, username, responses):
        ok = list(responses) == [PASSWORD]
        self.sshd.events.append(("kbdint", ok))
        return self._answer(ok)

    def _answer(self, ok: bool):
        """확인 결과. hold 가 있으면 그것이 선 뒤에 돌려준다 (asyncssh 가 코루틴을 기다린다). drop 이면 OpenSSH 처럼
        'Too many authentication failures' 로 끊는다 (asyncssh 가 이 예외를 DISCONNECT 로 보낸다).
        """
        if self.sshd.drop and not ok:
            raise asyncssh.ProtocolError("Too many authentication failures")
        hold = self.sshd.hold
        if hold is None:
            return ok

        async def later() -> bool:
            await asyncio.to_thread(hold.wait, 10)
            return ok

        return later()

    def public_key_auth_supported(self) -> bool:
        return True

    def validate_public_key(self, username, key) -> bool:
        self.sshd.events.append(("publickey", key.get_fingerprint()))
        allowed = self.sshd.authorized
        return allowed is not None and key.get_fingerprint() == allowed.get_fingerprint()


async def _shell(process) -> None:
    """크기를 알려 주는 작은 에코 셸. 'exit' 를 받으면 종료 코드 3 으로 끝난다."""
    width, height, _, _ = process.get_terminal_size()
    process.stdout.write(f"size {width}x{height}\r\n".encode())
    try:
        while True:
            try:
                data = await process.stdin.read(1024)
            except asyncssh.TerminalSizeChanged as exc:
                process.stdout.write(f"size {exc.width}x{exc.height}\r\n".encode())
                continue
            if not data:
                break
            if data.strip() == b"exit":
                process.exit(3)
                return
            process.stdout.write(data)
    except (asyncssh.Error, OSError):
        return
    process.exit(0)


class SshServers:
    """테스트 SSH 서버들. 자기 이벤트 루프를 별도 스레드에서 돌린다 (앱은 TestClient 의 루프에서 돈다)."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="test-sshd", daemon=True)
        self.thread.start()
        self.running: list[Sshd] = []

    def _run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def start(self, *, host="127.0.0.1", port=0, mode="both", key=None, authorized=None) -> Sshd:
        sshd = Sshd(host, mode, key or asyncssh.generate_private_key("ssh-ed25519"), authorized)

        async def listen():
            return await asyncssh.listen(
                host,
                port,
                server_host_keys=[sshd.key],
                server_factory=lambda: _AuthServer(sshd),
                process_factory=_shell,
                line_editor=False,
                encoding=None,
            )

        sshd.acceptor = self._run(listen())
        sshd.port = sshd.acceptor.get_port()
        sshd.servers = self
        self.running.append(sshd)
        return sshd

    def stop(self, sshd: Sshd) -> None:
        async def stop() -> None:
            sshd.acceptor.close()
            await sshd.acceptor.wait_closed()

        if sshd in self.running:
            self.running.remove(sshd)
            self._run(stop())

    def close(self) -> None:
        for sshd in list(self.running):
            with contextlib.suppress(Exception):
                self.stop(sshd)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


@pytest.fixture
def sshd():
    """테스트 SSH 서버를 띄우는 함수. 끝나면 모두 닫는다."""
    servers = SshServers()
    yield servers.start
    servers.close()


# ---------------------------------------------------------------------- 앱·계정·노드


@pytest.fixture
def app(config, repo, storage_report, share):
    """nas01 은 '전체' 그룹에 사용 수준으로 넣는다 (이용자가 터미널을 연다). 권한 검사는 test_access 에 있다."""

    class Clock:
        now = T0

    application = create_app(config, repo, start_scheduler=False)
    application.state.engine.clock = lambda: Clock.now
    application.state.clock = Clock
    application.state.storage.ingest(storage_report(now=T0, node="nas01"))
    share(application, "storage", "nas01")
    return application


@pytest.fixture
def client(app):
    with TestClient(app, client=LAN) as c:
        yield c


def auth(token: str) -> dict:
    return {"Authorization": f"Session {token}"}


def account(repo, login_id: str, role: str = "user") -> int:
    acc = repo.create_account(
        login_id=login_id,
        password_hash=hash_password("password1"),
        name="이름",
        affiliation="KETI",
        email=None,
        role=role,
        created_ts=T0,
        approved_ts=None if role == "pending" else T0,
        approved_by=None,
    )
    return acc.id


def login(client, login_id: str, password: str = "password1") -> str:
    r = client.post("/api/v1/auth/login", json={"login_id": login_id, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture
def admin(client, repo) -> str:
    """관리자 세션 토큰."""
    account(repo, "boss", "admin")
    return login(client, "boss")


def point(client, admin: str, sshd: Sshd, key="nas01", kind="storage", *, host=True) -> dict:
    """노드의 SSH 주소를 테스트 서버로 정하고 호스트 키를 등록한다. 돌려준 NodeBrief."""
    r = client.put(
        f"/api/v1/admin/nodes/{key}/ssh?kind={kind}",
        json={"host": sshd.host if host else None, "port": sshd.port},
        headers=auth(admin),
    )
    assert r.status_code == 200, r.text
    r = client.post(f"/api/v1/admin/nodes/{key}/ssh-key?kind={kind}", headers=auth(admin))
    assert r.status_code == 200, r.text
    assert r.json()["ssh_fingerprint"] == sshd.fingerprint
    return r.json()


# ---------------------------------------------------------------------- WebSocket 도우미


def connect_msg(token: str, username="tester", password=PASSWORD, cols=100, rows=30) -> dict:
    return {
        "type": "connect",
        "token": token,
        "username": username,
        "password": password,
        "cols": cols,
        "rows": rows,
    }


def recv(ws, timeout: float = 10.0) -> dict:
    """서버가 보낸 ASGI 메시지 하나. TestClient 의 receive 는 한도 없이 기다려서 한도를 둔다."""

    async def get():
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    return ws.portal.call(get)


def text(ws) -> dict:
    """다음 글자 메시지 (사이의 터미널 출력은 건너뛴다)."""
    while True:
        message = recv(ws)
        assert message["type"] == "websocket.send", message
        if message.get("text") is not None:
            return json.loads(message["text"])


def closed(ws) -> int:
    message = recv(ws)
    assert message["type"] == "websocket.close", message
    return message["code"]


def refused(ws, code: int, message: str) -> None:
    assert text(ws) == {"type": "error", "message": message}
    assert closed(ws) == code


def read_until(ws, needle: bytes) -> bytes:
    out = b""
    while needle not in out:
        message = recv(ws)
        assert message["type"] == "websocket.send" and message.get("bytes") is not None, message
        out += message["bytes"]
    return out


def open_terminal(ws, token: str, **kw) -> dict:
    ws.send_json(connect_msg(token, **kw))
    assert text(ws) == {"type": "status", "state": "connecting"}
    status = text(ws)
    assert status["state"] == "connected", status
    return status


def ssh_fails(client, token: str, message: str, code: int = 1011, **kw) -> None:
    with client.websocket_connect(WS) as ws:
        ws.send_json(connect_msg(token, **kw))
        assert text(ws) == {"type": "status", "state": "connecting"}
        refused(ws, code, message)


def refused_before_ssh(client, token: str, code: int, message: str, path=WS, **kw) -> None:
    with client.websocket_connect(path) as ws:
        ws.send_json(connect_msg(token, **kw))
        refused(ws, code, message)


def until(check, timeout: float = 10.0) -> None:
    """check() 가 참일 때까지 기다린다 (테스트 SSH 서버는 자기 스레드에서 돈다)."""
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "기다리던 일이 오지 않았다"
        time.sleep(0.01)


# ---------------------------------------------------------------------- 접속 대상 판정 (순수)


def _resolve(cfg=None, *, ip="10.0.5.21", ssh=None, client="10.0.0.5"):
    return resolve(
        cfg or TerminalSection(),
        kind="storage",
        key="nas01",
        display_name="Storage_1",
        reported_ip=ip,
        ssh=ssh,
        client_host=client,
    )


PINNED = SshTarget(kind="storage", key="nas01", host_key="ssh-ed25519 AAAA", fingerprint="SHA256:x")


def test_target_reasons_in_order():
    ok = _resolve(ssh=PINNED)
    assert (ok.available, ok.reason, ok.host, ok.port, ok.fingerprint) == (
        True,
        None,
        "10.0.5.21",
        22,
        "SHA256:x",
    )
    off = TerminalSection(enabled=False)
    assert _resolve(off, ip=None, client="203.0.113.9").reason == tg.DISABLED, "설정이 먼저"
    assert _resolve(ip=None, client="203.0.113.9").reason == tg.OUTSIDE, "브라우저 주소가 그다음"
    assert _resolve(ip=None).reason == tg.NO_ADDRESS
    assert _resolve(ip="10.0.5.21").reason == tg.NO_KEY, "주소가 맞으면 호스트 키"
    assert _resolve(ip="10.0.5.21", ssh=PINNED).fingerprint == "SHA256:x"
    assert _resolve(ip="10.0.5.21").fingerprint is None


def test_client_gate():
    for client in ("10.0.0.5", "192.168.1.20", "127.0.0.1", "::1", "fd00::5"):
        assert _resolve(ssh=PINNED, client=client).available, client
    for client in ("203.0.113.9", "8.8.8.8", "2001:db8::1", "testclient", "", None):
        assert _resolve(ssh=PINNED, client=client).reason == tg.OUTSIDE, client
    # 172.16/12 는 기본에서 뺐다. 컨테이너의 서버는 외부 접속을 Docker 브리지 게이트웨이 주소로 볼 수 있다
    for client in ("172.17.0.1", "172.20.0.1"):
        assert _resolve(ssh=PINNED, client=client).reason == tg.OUTSIDE, client
    assert _resolve(ssh=PINNED, client="::ffff:10.0.0.5").available, "IPv4-mapped IPv6 는 IPv4 로"
    wide = TerminalSection(allowed_clients=["0.0.0.0/0", "::/0"])
    assert _resolve(wide, ssh=PINNED, client="203.0.113.9").available, "관리자가 넓힐 수 있다"


def test_reported_address_must_be_an_allowed_ip():
    for ip in ("nas01.lab", "localhost", "10.0.5.21:22"):
        out = _resolve(ip=ip, ssh=PINNED)
        assert (out.reason, out.host) == (tg.BAD_ADDRESS, None), "이름은 풀지 않는다"
    for ip in ("172.17.0.1", "127.0.0.1", "169.254.169.254", "0.0.0.0", "8.8.8.8", "fe80::1"):
        out = _resolve(ip=ip, ssh=PINNED)
        assert (out.reason, out.host) == (tg.BAD_ADDRESS, ip), ip
    out = _resolve(ip="::ffff:10.0.5.21", ssh=PINNED)
    assert (out.available, out.host) == (True, "10.0.5.21")
    docker = TerminalSection(allowed_networks=["10.0.0.0/8", "172.16.0.0/12"])
    assert _resolve(docker, ip="172.17.0.1", ssh=PINNED).available, "직접 더하면 된다"


def test_admin_address_overrides_the_reported_ip():
    ssh = SshTarget(kind="storage", key="nas01", host="nas01.lab", port=2222, host_key="k")
    out = _resolve(ip="not-an-ip", ssh=ssh)
    assert (out.available, out.host, out.port) == (True, "nas01.lab", 2222), (
        "관리자 주소는 망을 안 본다"
    )
    port_only = SshTarget(kind="storage", key="nas01", port=2222, host_key="k")
    assert (_resolve(ssh=port_only).host, _resolve(ssh=port_only).port) == ("10.0.5.21", 2222)


# ---------------------------------------------------------------------- 대상 조회 API


def test_target_api(client, app, repo, admin, fake_report, share):
    account(repo, "user1")
    account(repo, "wait1", "pending")
    user, pending = login(client, "user1"), login(client, "wait1")
    r = client.get(TARGET, headers=auth(user))
    assert r.status_code == 200
    assert r.json() == {
        "kind": "storage",
        "key": "nas01",
        "display_name": "Storage_1",
        "host": "10.0.5.21",
        "port": 22,
        "fingerprint": None,
        "available": False,
        "reason": "호스트 키가 등록되지 않았다",
    }
    assert client.get(TARGET).status_code == 401
    assert client.get(TARGET, headers=auth(pending)).status_code == 403
    assert client.get("/api/v1/terminal/storage/nope", headers=auth(user)).status_code == 404
    assert client.get("/api/v1/terminal/disk/nas01", headers=auth(user)).status_code == 404
    assert client.get("/api/v1/terminal/gpu/nas01", headers=auth(user)).status_code == 404

    app.state.engine.ingest(fake_report(now=T0, node="fake01"))
    gpu = "/api/v1/terminal/gpu/fake01"
    assert client.get(gpu, headers=auth(user)).status_code == 404, "미배정 노드는 없는 노드와 같다"
    assert client.get(gpu, headers=auth(admin)).status_code == 200, "관리자는 미배정 노드도 본다"
    share(app, "gpu", "fake01", "view")
    r = client.get(gpu, headers=auth(user))
    assert r.status_code == 200 and r.json()["display_name"] == "Server_1"
    assert (r.json()["available"], r.json()["reason"]) == (False, tg.NO_ACCESS), "보기 수준"
    share(app, "gpu", "fake01", "use")
    assert client.get(gpu, headers=auth(user)).json()["reason"] == "호스트 키가 등록되지 않았다"

    wan = TestClient(app, client=WAN)
    r = wan.get(TARGET, headers=auth(user))
    assert (r.json()["available"], r.json()["reason"]) == (
        False,
        "외부망에서는 터미널을 열 수 없다",
    )


# ---------------------------------------------------------------------- 연결과 중계


def test_pin_connect_and_relay(client, app, repo, admin, sshd):
    server = sshd(mode="kbdint")
    brief = point(client, admin, server)
    assert (brief["kind"], brief["ssh_host"], brief["ssh_port"]) == (
        "storage",
        "127.0.0.1",
        server.port,
    )
    nodes = client.get("/api/v1/admin/nodes", headers=auth(admin)).json()
    assert nodes[0]["ssh_fingerprint"] == server.fingerprint, "목록에도 지문"
    assert server.events == [], "호스트 키 등록은 인증을 시작하지 않는다"

    account(repo, "user1")
    user = login(client, "user1")
    r = client.get(TARGET, headers=auth(user)).json()
    assert (r["available"], r["host"], r["port"], r["fingerprint"]) == (
        True,
        "127.0.0.1",
        server.port,
        server.fingerprint,
    )

    with client.websocket_connect(WS) as ws:
        status = open_terminal(ws, user)
        assert status == {
            "type": "status",
            "state": "connected",
            "host": "127.0.0.1",
            "port": server.port,
            "username": "tester",
            "fingerprint": server.fingerprint,
        }
        assert app.state.terminals.open_count() == 1
        assert b"size 100x30" in read_until(ws, b"size 100x30"), "connect 의 크기로 PTY 를 연다"
        ws.send_bytes("hello 한글".encode())
        read_until(ws, "hello 한글".encode())
        ws.send_json({"type": "resize", "cols": 120, "rows": 40})
        read_until(ws, b"size 120x40")
        ws.send_json({"type": "resize", "cols": 5000, "rows": 1})
        read_until(ws, b"size 500x5")
        ws.send_bytes(b"exit\n")
        assert text(ws) == {"type": "exit", "status": 3}
        assert closed(ws) == 1000
    assert server.events == [("begin", "tester"), ("kbdint", True)], "'암호: ' 에 비밀번호로 답했다"
    assert app.state.terminals.open_count() == 0


def test_password_auth_and_bad_messages(client, app, repo, admin, sshd):
    server = sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")

    with client.websocket_connect(WS) as ws:
        open_terminal(ws, user, cols=3, rows=9999)
        read_until(ws, b"size 10x200")  # 처음 크기도 범위 안으로 맞춘다
        ws.send_text('{"type":"resize","cols":"80","rows":24}')
        refused(ws, 4400, "잘못된 메시지다")
    assert server.events == [("begin", "tester"), ("password", True)]

    bad_first = [
        b"\x00binary",
        "not json",
        json.dumps({"type": "resize", "cols": 80, "rows": 24}),
        json.dumps({**connect_msg(user), "username": "a b"}),
        json.dumps({**connect_msg(user), "username": ""}),
        json.dumps({**connect_msg(user), "username": "x" * 65}),
        json.dumps({**connect_msg(user), "password": ""}),
        json.dumps({**connect_msg(user), "password": "p" * 1025}),
        json.dumps({**connect_msg(user), "cols": "80"}),
        json.dumps({**connect_msg(user), "rows": True}),
        json.dumps({**connect_msg(user), "token": 5}),
    ]
    for first in bad_first:
        with client.websocket_connect(WS) as ws:
            if isinstance(first, bytes):
                ws.send_bytes(first)
            else:
                ws.send_text(first)
            refused(ws, 4400, "잘못된 메시지다")


def test_deeply_nested_json_is_a_bad_message(client, app, repo, admin, sshd):
    """아주 깊게 겹친 배열은 json.loads 가 RecursionError(ValueError 가 아니다)를 낸다. 64 KiB 안이라 서버까지 온다.
    처리하지 못한 예외(1006)가 아니라 4400 이다.
    """
    deep = "[" * 30000 + "]" * 30000
    with client.websocket_connect(WS) as ws:
        ws.send_text(deep)
        refused(ws, 4400, "잘못된 메시지다")
    point(client, admin, sshd(mode="password"))
    account(repo, "user1")
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, login(client, "user1"))
        ws.send_text(deep)  # 연 뒤의 글자 메시지(resize 자리)도 같다
        refused(ws, 4400, "잘못된 메시지다")


def test_unencodable_or_unprepared_fields_are_4400(client, app, repo, admin, sshd, caplog):
    """짝 없는 서로게이트(JSON 의 "\\ud800")는 UTF-8 로 바꿀 수 없어 토큰 해시·SSH 에서 예외가 난다. 로그인 전에도
    닿으므로 서버 오류(1011, 예외 로그)가 아니라 4400 이다. SSH 의 SASLprep 이 받지 않는 계정(방향 표시 U+200E,
    사용자 정의 영역 글자)도 처리하지 못한 예외가 아니라 4400 이다. 접속 전에 막혀 노드에 닿지 않고 실패로도
    세지 않는다.
    """
    server = sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")
    caplog.set_level(logging.DEBUG, logger="runboard_server")
    for field in ("token", "username", "password"):
        with client.websocket_connect(WS) as ws:
            ws.send_text(json.dumps({**connect_msg(user), field: "\ud800"}))
            refused(ws, 4400, "잘못된 메시지다")
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == [], caplog.text
    for username in ("a\u200eb", "a\ue000b"):
        ssh_fails(client, user, "SSH 계정에 쓸 수 없는 글자가 있다", code=4400, username=username)
    assert server.events == [], "노드에 닿지 않는다"
    assert app.state.terminals._node_fails == {}, "인증 실패로 세지 않는다"


def test_admin_host_that_cannot_be_encoded_is_unreachable(client, app, repo, admin, sshd, caplog):
    """IDNA 로 바꿀 수 없는 관리자 주소('a..b', 63자 넘는 이름)는 이름 풀기에서 ValueError(UnicodeError)가 난다. SSH
    계정 글자 탓(4400)이 아니라 다른 연결 오류처럼 1011 이다. 노드에 닿지 않고 실패로도 세지 않는다.
    """
    server = sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")
    caplog.set_level(logging.DEBUG, logger="runboard_server")
    for host in ("a..b", "x" * 64 + ".lab"):
        r = client.put(
            "/api/v1/admin/nodes/nas01/ssh?kind=storage",
            json={"host": host, "port": server.port},
            headers=auth(admin),
        )
        assert r.json()["ssh_fingerprint"] == server.fingerprint, "주소를 바꿔도 등록한 키는 그대로"
        ssh_fails(client, user, "연결할 수 없다")
    assert server.events == [], "노드에 닿지 않는다"
    assert app.state.terminals._node_fails == {}, "인증 실패로 세지 않는다"
    assert "a..b:" in caplog.text and "Unicode" in caplog.text, "종류만 남긴다"


def test_first_message_timeout(client, monkeypatch):
    monkeypatch.setattr(terminal_api, "FIRST_MESSAGE_S", 0.2)
    with client.websocket_connect(WS) as ws:
        refused(ws, 4400, "접속 정보가 오지 않았다")


def test_check_order_and_codes(client, app, repo, admin, sshd):
    account(repo, "user1")
    account(repo, "wait1", "pending")
    user, pending = login(client, "user1"), login(client, "wait1")
    unknown = "/api/v1/terminal/storage/nope/ws"

    refused_before_ssh(client, "", 4401, "로그인이 필요하다")
    refused_before_ssh(client, "bogus-token", 4401, "로그인이 필요하다", path=unknown)
    with client.websocket_connect(WS) as ws:
        message = connect_msg(user)
        del message["token"]
        ws.send_json(message)
        refused(ws, 4401, "로그인이 필요하다")
    refused_before_ssh(client, pending, 4403, "승인 대기 중인 계정이다", path=unknown)
    refused_before_ssh(client, user, 4404, "노드가 없다: nope", path=unknown)
    refused_before_ssh(client, user, 4404, "노드가 없다: nas01", path="/api/v1/terminal/x/nas01/ws")
    refused_before_ssh(client, user, 4403, "호스트 키가 등록되지 않았다")

    server = sshd(mode="password")
    point(client, admin, server)
    wan = TestClient(app, client=WAN)
    refused_before_ssh(wan, user, 4403, "외부망에서는 터미널을 열 수 없다")
    app.state.config.terminal.enabled = False
    refused_before_ssh(client, user, 4403, "터미널을 쓰지 않도록 설정돼 있다")
    app.state.config.terminal.enabled = True
    assert server.events == [], "거절된 접속은 노드에 닿지 않는다"
    ssh_fails(client, user, "인증에 실패했다", password="wrong-pass")


def test_unreachable_node(client, app, repo, admin, sshd):
    """테스트는 127.0.0.x 의 테스트 서버에만 접속한다 (보고된 IP 10.0.5.21 은 실제 랩 주소일 수 있다)."""
    server = sshd(mode="password")
    point(client, admin, server)
    server.stop()  # 연결 거부
    account(repo, "user1")
    user = login(client, "user1")
    ssh_fails(client, user, "연결할 수 없다")
    r = client.post("/api/v1/admin/nodes/nas01/ssh-key?kind=storage", headers=auth(admin))
    assert (r.status_code, r.json()["detail"]) == (
        502,
        "호스트 키를 가져오지 못했다: 연결할 수 없다",
    )
    nas = client.get("/api/v1/admin/nodes", headers=auth(admin)).json()[0]
    assert nas["ssh_fingerprint"] == server.fingerprint, "가져오지 못하면 등록한 키는 그대로"


# ---------------------------------------------------------------------- 호스트 키 고정


def test_mismatch_after_repinning(client, app, repo, admin, sshd):
    first, second = sshd(mode="password"), sshd(mode="password")
    point(client, admin, first)
    account(repo, "user1")
    user = login(client, "user1")
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, user)
        ws.send_bytes(b"exit\n")
        assert text(ws) == {"type": "exit", "status": 3}

    r = client.put(
        "/api/v1/admin/nodes/nas01/ssh?kind=storage",
        json={"host": "127.0.0.1", "port": second.port},
        headers=auth(admin),
    )
    assert r.json()["ssh_fingerprint"] == first.fingerprint, "주소를 바꿔도 등록한 키는 그대로"
    ssh_fails(
        client, user, "호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다", code=4403
    )
    assert second.events == [], "다른 키를 낸 서버에는 비밀번호를 보내지 않는다"

    r = client.post("/api/v1/admin/nodes/nas01/ssh-key?kind=storage", headers=auth(admin))
    assert r.json()["ssh_fingerprint"] == second.fingerprint, "다시 등록하면 지금 키"
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, user)
    assert second.count("password") == 1


def test_reported_ip_change_keeps_the_pin(client, app, repo, admin, sshd, storage_report):
    """에이전트(등록 토큰이 있으면 누구나)가 보고 IP 를 바꿔도 등록한 키가 아닌 서버에는 접속하지 않는다."""
    app.state.config.terminal.allowed_networks.append("127.0.0.0/8")
    app.state.storage.ingest(storage_report(now=T0 + 1, node="nas01", ip="127.0.0.1"))
    first = sshd(host="127.0.0.1", mode="password")
    second = sshd(host="127.0.0.2", port=first.port, mode="password")
    point(client, admin, first, host=False)  # 주소는 보고된 IP, 포트만 정한다
    account(repo, "user1")
    user = login(client, "user1")
    with client.websocket_connect(WS) as ws:
        assert open_terminal(ws, user)["host"] == "127.0.0.1"

    app.state.storage.ingest(storage_report(now=T0 + 2, node="nas01", ip="127.0.0.2"))
    r = client.get(TARGET, headers=auth(user)).json()
    assert (r["host"], r["fingerprint"], r["available"]) == ("127.0.0.2", first.fingerprint, True)
    ssh_fails(
        client, user, "호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다", code=4403
    )
    assert second.events == [], "바뀐 주소의 서버에는 비밀번호를 보내지 않는다"

    app.state.storage.ingest(storage_report(now=T0 + 3, node="nas01", ip="nas01.lab"))
    assert client.get(TARGET, headers=auth(user)).json()["reason"] == "보고된 주소를 쓸 수 없다"
    app.state.storage.ingest(storage_report(now=T0 + 4, node="nas01", ip=None))
    assert client.get(TARGET, headers=auth(user)).json()["reason"] == "노드 주소가 없다"


# ---------------------------------------------------------------------- 제한


def test_open_limits(client, app, repo, admin, sshd):
    server = sshd(mode="password")
    point(client, admin, server)
    cfg = app.state.config.terminal
    cfg.max_per_account, cfg.max_total = 1, 2
    for name in ("user1", "user2", "user3"):
        account(repo, name)
    one, two, three = login(client, "user1"), login(client, "user2"), login(client, "user3")
    with client.websocket_connect(WS) as first:
        open_terminal(first, one)
        refused_before_ssh(client, one, 4403, LIMIT_MSG)  # 계정당 1
        with client.websocket_connect(WS) as second:
            open_terminal(second, two)
            refused_before_ssh(client, three, 4403, LIMIT_MSG)  # 전체 2
    with client.websocket_connect(WS) as again:
        open_terminal(again, three)


def test_waiting_socket_cap(app, client):
    """첫 메시지를 기다리는 소켓은 접속 주소 하나에 4개, 모두 16개까지다. 한 곳이 자리를 다 잡아 남을 막지 못한다."""
    others = [TestClient(app, client=(f"10.0.1.{i}", 50000)) for i in range(1, 4)]
    with contextlib.ExitStack() as stack:
        for _ in range(4):
            stack.enter_context(client.websocket_connect(WS))
        with client.websocket_connect(WS) as ws:
            refused(ws, 4403, LIMIT_MSG)  # 한 주소에 4개
        for other in others:
            for _ in range(4):
                stack.enter_context(other.websocket_connect(WS))
        with TestClient(app, client=("10.0.1.9", 50000)).websocket_connect(WS) as ws:
            refused(ws, 4403, LIMIT_MSG)  # 모두 16개
    assert app.state.terminals._waiting == {}, "다 닫히면 주소별 기록도 지운다"
    with client.websocket_connect(WS) as ws:  # 다 닫히면 다시 받는다
        ws.send_text("x")
        refused(ws, 4400, "잘못된 메시지다")


def test_refused_before_waiting(app, client):
    """다른 사이트의 페이지(Origin)·외부망 브라우저·꺼진 설정은 첫 메시지를 기다리지 않고 바로 막는다. 로그인 전이라
    누구나 닿으므로 기다리는 자리를 차지하지 않는다.
    """
    wan = TestClient(app, client=WAN)
    with contextlib.ExitStack() as stack:
        for _ in range(20):
            ws = stack.enter_context(wan.websocket_connect(WS))
            refused(ws, 4403, "외부망에서는 터미널을 열 수 없다")
        for origin in ("http://evil.example", "http://testserver:8080", "null") * 7:
            ws = stack.enter_context(client.websocket_connect(WS, headers={"origin": origin}))
            refused(ws, 4403, "다른 사이트에서는 열 수 없다")
        for _ in range(4):  # 같은 주소의 자리 넷이 그대로 있다
            stack.enter_context(client.websocket_connect(WS))
        with client.websocket_connect(WS) as ws:
            refused(ws, 4403, LIMIT_MSG)
    app.state.config.terminal.enabled = False
    with client.websocket_connect(WS) as ws:
        refused(ws, 4403, "터미널을 쓰지 않도록 설정돼 있다")


def test_same_origin_or_no_origin_goes_on(client):
    """Origin 의 호스트[:포트]가 Host 와 같으면, 또는 Origin 이 없으면(브라우저가 아니다) 첫 메시지까지 간다."""
    for headers in (
        {},
        {"origin": "http://testserver"},
        {"host": "keties.iptime.org:55400", "origin": "http://keties.iptime.org:55400"},
        {"host": "10.0.3.54:55400", "origin": "http://10.0.3.54:55400"},
        {"host": "[::1]:8000", "origin": "http://[::1]:8000"},
    ):
        with client.websocket_connect(WS, headers=headers) as ws:
            ws.send_text("x")
            refused(ws, 4400, "잘못된 메시지다")
    with client.websocket_connect(
        WS, headers={"host": "keties.iptime.org:55400", "origin": "http://10.0.3.54:55400"}
    ) as ws:
        refused(ws, 4403, "다른 사이트에서는 열 수 없다")


def test_auth_failure_limits(client, app, repo, admin, sshd):
    server = sshd(mode="password")
    point(client, admin, server)
    for name in ("user1", "user2", "user3"):
        account(repo, name)
    one, two, three = login(client, "user1"), login(client, "user2"), login(client, "user3")
    for _ in range(3):
        ssh_fails(client, one, "인증에 실패했다", password="wrong-pass")
    seen = len(server.events)
    refused_before_ssh(client, one, 4403, FAILURE_MSG)  # (계정, 노드) 3회
    assert len(server.events) == seen, "막힌 접속은 노드에 닿지 않는다"
    ssh_fails(client, two, "인증에 실패했다", password="wrong-pass")
    refused_before_ssh(client, two, 4403, FAILURE_MSG)  # 노드 4회 (모든 계정)
    refused_before_ssh(client, three, 4403, FAILURE_MSG)
    assert server.count("password") == 4, "fail2ban 의 기본 sshd 감옥(10분에 5번)보다 적다"

    app.state.clock.now += 601  # 흐르는 10분이 지났다
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, one)


@pytest.mark.parametrize("mode", ["both", "password", "kbdint"])
def test_password_is_sent_once_per_connect(client, app, repo, admin, sshd, mode):
    """노드가 키보드 대화형과 password 를 다 받아도 접속 하나는 비밀번호를 한 번만 보낸다. 실패한 접속이 노드에
    실패를 하나만 남겨야 노드 상한(4번)이 노드의 fail2ban 보다 먼저 막는다. 5번째 접속은 노드에 닿지 않는다.
    """
    server = sshd(mode=mode)
    point(client, admin, server)
    method = "password" if mode == "password" else "kbdint"  # 둘 다 받으면 키보드 대화형이 먼저
    names = [f"user{i}" for i in range(1, 6)]
    for name in names:
        account(repo, name)
    tokens = [login(client, name) for name in names]
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, tokens[0])
    assert server.events == [("begin", "tester"), (method, True)]
    for token in tokens[:4]:  # 계정마다 한 번 (계정·노드 상한 3 에 걸리지 않게)
        server.events.clear()
        ssh_fails(client, token, "인증에 실패했다", password="wrong-pass")
        assert server.events == [("begin", "tester"), (method, False)], "실패한 접속 하나에 한 번"
    server.events.clear()
    refused_before_ssh(client, tokens[4], 4403, FAILURE_MSG)
    assert server.events == [], "막힌 접속은 노드에 닿지 않는다"


def test_hub_counts_connects_waiting_for_auth():
    """인증 결과를 기다리는 접속은 (계정, 노드)·노드의 실패 몫을 하나씩 잡는다. 그 때문에 막히면 LIMIT_MSG, 기록된
    실패로 막히면 FAILURE_MSG 다. auth_done 이 몫을 풀고 인증 실패만 기록한다. auth_done 없이 닫혀도(release) 몫이
    남지 않는다.
    """
    hub = TerminalHub(TerminalSection(max_per_account=10), lambda: T0)

    def admit(account_id: int, key: str = "nas01") -> tuple[OpenTerminal, str | None]:
        terminal = OpenTerminal(account_id, "h", "storage", key, loop=None)
        return terminal, hub.admit(terminal)

    first = [admit(1) for _ in range(3)]
    assert [why for _, why in first] == [None, None, None]
    assert admit(1)[1] == LIMIT_MSG, "결과를 기다리는 접속 셋이 (계정, 노드) 몫을 다 잡았다"
    assert admit(1, "nas02")[1] is None, "노드마다 따로 센다"
    (a, _), (b, _), (c, _) = first
    hub.auth_done(a, failed=True)
    assert admit(1)[1] == LIMIT_MSG, "실패 하나 + 기다리는 둘"
    hub.auth_done(b, failed=False)  # 성공. 열린 채로 몫을 푼다
    hub.release(c)  # auth_done 없이 닫혔다
    assert hub.authenticating_count() == 1, "nas02 의 것만 남았다"
    for _ in range(2):
        d, why = admit(1)
        assert why is None
        hub.auth_done(d, failed=True)
    assert admit(1)[1] == FAILURE_MSG, "기록된 실패 셋"
    assert admit(2)[1] is None, "노드 실패 셋: 몫이 하나 남았다"
    assert admit(3)[1] == LIMIT_MSG, "그 몫은 다른 계정의 결과를 기다리는 접속이 잡았다"


def test_connects_waiting_for_auth_count_against_the_caps(client, app, repo, admin, sshd):
    """실패는 노드의 결과가 와야 기록되는데 결과는 늦게 올 수 있다 (pam_faildelay 는 2초쯤). 결과를 기다리는 접속도
    몫을 잡으므로 노드에 실패가 셋이면 동시에 연 둘 중 하나만 노드에 닿아 넷을 넘지 않는다.
    """
    server = sshd(mode="password")
    point(client, admin, server)
    names = [f"user{i}" for i in range(1, 6)]
    for name in names:
        account(repo, name)
    tokens = [login(client, name) for name in names]
    for token in tokens[:3]:  # 계정마다 한 번 (계정·노드 상한 3 에 걸리지 않게)
        ssh_fails(client, token, "인증에 실패했다", password="wrong-pass")
    server.hold = threading.Event()
    with client.websocket_connect(WS) as first:
        first.send_json(connect_msg(tokens[3], password="wrong-pass"))
        assert text(first) == {"type": "status", "state": "connecting"}
        refused_before_ssh(client, tokens[4], 4403, LIMIT_MSG)  # 넷째 몫을 첫 접속이 잡았다
        server.hold.set()
        refused(first, 1011, "인증에 실패했다")
    assert server.count("password") == 4, "fail2ban 의 기본 sshd 감옥(10분에 5번)보다 적다"
    refused_before_ssh(client, tokens[4], 4403, FAILURE_MSG)
    assert server.count("password") == 4, "막힌 접속은 노드에 닿지 않는다"


def test_auth_wait_is_released_on_every_outcome(client, app, repo, admin, sshd):
    """인증 결과를 기다리던 몫은 결과가 어떻든 풀린다 (성공은 열린 채로). 실패로는 비밀번호를 보냈는데 인증되지 않은
    접속을 센다: 거절, 보낸 뒤 취소(TestClient 가 닫으면 핸들러를 취소한다). 보내기 전에 끝난 접속(인증 전 시간 초과·
    호스트 키 불일치·연결 거부)은 세지 않는다.
    """
    hub = app.state.terminals
    server, other = sshd(mode="password"), sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")

    def state() -> tuple[int, int, int]:
        """(열린 터미널, 결과를 기다리는 터미널, 노드의 인증 실패)."""
        fails = hub._node_fails.get(("storage", "nas01"), [])
        return hub.open_count(), hub.authenticating_count(), len(fails)

    def via(port: int) -> None:
        """노드의 SSH 주소(포트)를 바꾼다. 등록한 키는 그대로다."""
        r = client.put(
            "/api/v1/admin/nodes/nas01/ssh?kind=storage",
            json={"host": "127.0.0.1", "port": port},
            headers=auth(admin),
        )
        assert r.json()["ssh_fingerprint"] == server.fingerprint

    with client.websocket_connect(WS) as ws:
        open_terminal(ws, user)
        assert state() == (1, 0, 0), "성공은 열린 채로 푼다"
    ssh_fails(client, user, "인증에 실패했다", password="wrong-pass")
    assert state() == (0, 0, 1)

    server.hold = threading.Event()
    with client.websocket_connect(WS) as ws:
        ws.send_json(connect_msg(user, password="wrong-pass"))
        assert text(ws) == {"type": "status", "state": "connecting"}
        until(lambda: server.count("password") == 3)  # 노드가 비밀번호를 받고 결과를 미룬다
    server.hold.set()
    assert state() == (0, 0, 2), "보낸 뒤 취소"

    silent = socket.socket()  # 연결은 받지만 SSH 인사를 보내지 않는다
    silent.bind(("127.0.0.1", 0))
    silent.listen(4)
    app.state.config.terminal.connect_timeout_s = 0.5
    try:
        via(silent.getsockname()[1])
        ssh_fails(client, user, "연결할 수 없다")
    finally:
        silent.close()
    assert state() == (0, 0, 2), "인증 전 시간 초과"
    via(other.port)
    ssh_fails(
        client, user, "호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다", code=4403
    )
    assert state() == (0, 0, 2), "호스트 키 불일치"
    other.stop()
    ssh_fails(client, user, "연결할 수 없다")
    assert state() == (0, 0, 2), "연결 거부"
    assert other.events == [], "보내기 전에 끝났다"


@pytest.mark.parametrize("mode", ["password", "kbdint"])
def test_every_connect_that_sent_the_password_counts(client, app, repo, admin, sshd, mode):
    """노드의 fail2ban 은 비밀번호를 받고 인증하지 않은 접속을 결과와 상관없이 센다. 그래서 거절만이 아니라 첫 실패에
    끊는 노드(MaxAuthTries 1, asyncssh 는 ProtocolError)와 보낸 뒤 시간 초과(PAM 지연이 connect_timeout_s 보다 길다)도
    실패로 센다. 문구는 결과마다 그대로다. 셋이면 (계정, 노드)가 막힌다.
    """
    server = sshd(mode=mode)
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")

    def seen() -> tuple[int, int]:
        """(노드가 받은 비밀번호, 노드의 인증 실패)."""
        fails = app.state.terminals._node_fails.get(("storage", "nas01"), [])
        return server.count(mode), len(fails)

    server.drop = True
    ssh_fails(client, user, "연결할 수 없다", password="wrong-pass")
    assert seen() == (1, 1), "첫 실패에 끊었다"
    server.drop = False
    ssh_fails(client, user, "인증에 실패했다", password="wrong-pass")
    assert seen() == (2, 2)
    server.hold = threading.Event()  # 결과가 제한 시간보다 늦다
    app.state.config.terminal.connect_timeout_s = 1.0
    try:
        ssh_fails(client, user, "연결할 수 없다", password="wrong-pass")
    finally:
        server.hold.set()
    assert seen() == (3, 3), "보낸 뒤 시간 초과"
    refused_before_ssh(client, user, 4403, FAILURE_MSG)  # (계정, 노드) 3회
    assert seen() == (3, 3), "막힌 접속은 노드에 닿지 않는다"


def test_refusal_before_the_password_is_not_counted(client, app, repo, admin, sshd):
    """비밀번호 방법을 받지 않는 노드(공개 키만)는 비밀번호를 보내기 전에 거절로 끝난다. 문구는 인증 실패 그대로지만
    노드에 남은 실패가 없으므로 세지 않는다. 몇 번을 해도 막히지 않는다.
    """
    server = sshd(mode="publickey")
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")
    for _ in range(4):
        ssh_fails(client, user, "인증에 실패했다")
    assert server.count("begin") == 4, "노드까지는 닿았다"
    assert server.count("password") == server.count("kbdint") == 0
    assert app.state.terminals._node_fails == {}
    assert app.state.terminals._pair_fails == {}


def test_unreadable_pinned_key_ends_before_connecting(client, app, repo, admin, sshd):
    """등록한 키를 읽을 수 없으면(asyncssh.KeyImportError, 이것도 ValueError 다) 키가 다를 때처럼 4403 이다. 연결 오류
    (1011)로 빠지지 않는다. 접속 전에 끝나 노드에 닿지 않고 실패로도 세지 않는다.
    """
    server = sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")
    repo.pin_host_key("storage", "nas01", "키가 아닌 글자", server.fingerprint, T0)
    ssh_fails(
        client, user, "호스트 키가 등록된 키와 다르다. 관리자가 키를 다시 등록해야 한다", code=4403
    )
    assert server.events == [], "노드에 닿지 않는다"
    assert app.state.terminals._node_fails == {}, "인증 실패로 세지 않는다"


# ---------------------------------------------------------------------- 세션 종료


def test_logout_and_account_changes_close_terminals(client, app, repo, admin, sshd):
    server = sshd(mode="password")
    point(client, admin, server)
    user_id = account(repo, "user1")
    token = login(client, "user1")
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, token)
        assert client.post("/api/v1/auth/logout", headers=auth(token)).status_code == 204
        refused(ws, 4401, "로그인이 끝났다")

    token = login(client, "user1")
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, token)
        r = client.patch(
            f"/api/v1/admin/accounts/{user_id}", json={"role": "pending"}, headers=auth(admin)
        )
        assert r.status_code == 200
        refused(ws, 4403, "로그인이 끝났다")

    client.patch(f"/api/v1/admin/accounts/{user_id}", json={"role": "user"}, headers=auth(admin))
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, token)  # 역할만 바뀌었으니 세션은 그대로다
        r = client.put(
            f"/api/v1/admin/accounts/{user_id}/password",
            json={"new_password": "password2"},
            headers=auth(admin),
        )
        assert r.status_code == 204
        refused(ws, 4401, "로그인이 끝났다")

    token = login(client, "user1", "password2")
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, token)
        client.patch(
            f"/api/v1/admin/accounts/{user_id}", json={"role": "admin"}, headers=auth(admin)
        )
        ws.send_bytes(b"still here")
        read_until(ws, b"still here")  # 관리자로 올라가도 열려 있다
        assert (
            client.delete(f"/api/v1/admin/accounts/{user_id}", headers=auth(admin)).status_code
            == 204
        )
        refused(ws, 4401, "로그인이 끝났다")
    assert app.state.terminals.open_count() == 0


def test_password_change_keeps_this_session(client, app, repo, admin, sshd):
    """자기 비밀번호를 바꾸면 다른 세션의 터미널만 닫힌다."""
    server = sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    here, other = login(client, "user1"), login(client, "user1")
    with client.websocket_connect(WS) as mine, client.websocket_connect(WS) as theirs:
        open_terminal(mine, here)
        open_terminal(theirs, other)
        r = client.put(
            "/api/v1/auth/me/password",
            json={"current_password": "password1", "new_password": "password3"},
            headers=auth(here),
        )
        assert r.status_code == 204
        refused(theirs, 4401, "로그인이 끝났다")
        mine.send_bytes(b"ok")
        read_until(mine, b"ok")


def test_periodic_session_recheck(client, app, repo, admin, sshd):
    """알림 없이 세션이 사라져도(CLI 가 DB 를 고침) 다시 보기 간격 안에 닫힌다."""
    server = sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    token = login(client, "user1")
    app.state.terminals.recheck_s = 0.2
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, token)
        repo.delete_session(token_hash(token))
        app.state.clock.now += 6  # 조회 캐시(5초)가 지났다
        refused(ws, 4401, "로그인이 끝났다")


# ---------------------------------------------------------------------- 서버 프로세스의 SSH 신원


def test_server_ssh_identity_and_config_are_never_used(
    client, app, repo, admin, sshd, tmp_path, monkeypatch
):
    """HOME 의 ~/.ssh/id_ed25519 를 테스트 서버가 받아 주고 ~/.ssh/config 가 모든 호스트를 딴 곳으로 돌린다.

    틀린 비밀번호로는 들어가지 못해야 하고(공개 키를 내밀지 않는다), 요청한 주소로 가야 한다(config 를 읽지 않는다).
    """
    user_key = asyncssh.generate_private_key("ssh-ed25519")
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    user_key.write_private_key(str(ssh_dir / "id_ed25519"))
    user_key.write_public_key(str(ssh_dir / "id_ed25519.pub"))
    (ssh_dir / "config").write_text(
        "Host *\n  Hostname 192.0.2.1\n  Port 1\n  User root\n  IdentityFile ~/.ssh/id_ed25519\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SSH_AUTH_SOCK", str(tmp_path / "no-agent"))
    server = sshd(mode="password", authorized=user_key)

    async def default_client() -> None:
        conn = await asyncssh.connect(
            "127.0.0.1", port=server.port, username="tester", known_hosts=None, config=None
        )
        conn.close()

    asyncio.run(default_client())  # 대조: asyncssh 기본값이면 HOME 의 키로 들어간다
    assert server.count("publickey") >= 1 and server.count("password") == 0
    server.events.clear()

    point(client, admin, server)  # config 를 읽으면 192.0.2.1:1 로 가서 실패한다
    account(repo, "user1")
    user = login(client, "user1")
    ssh_fails(client, user, "인증에 실패했다", password="wrong-pass")
    assert server.events == [("begin", "tester"), ("password", False)], (
        "요청한 서버에 닿았고 공개 키는 한 번도 내밀지 않았다"
    )


def test_logs_never_carry_connect_fields(client, app, repo, admin, sshd, caplog):
    """토큰·비밀번호는 어디에도, SSH 계정은 인증에 성공한 뒤에만 남는다 (계정 칸에 비밀번호를 칠 수 있다)."""
    server = sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    token = login(client, "user1")
    caplog.set_level(logging.DEBUG, logger="runboard_server")
    typed = "pw-typed-as-user"
    ssh_fails(client, token, "인증에 실패했다", username=typed, password="wrong-secret-1")
    with client.websocket_connect(WS) as ws:
        ws.send_text(json.dumps({**connect_msg(token), "cols": "x"}))
        refused(ws, 4400, "잘못된 메시지다")
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, token)
        ws.send_bytes(b"exit\n")
        assert text(ws) == {"type": "exit", "status": 3}
    logs = caplog.text
    assert "터미널 인증 실패: user1 → Storage_1" in logs and "접속 10.0.0.5" in logs
    assert f"터미널 열림: user1 → Storage_1 (tester@127.0.0.1:{server.port}" in logs
    assert "터미널 닫힘: user1 → Storage_1" in logs
    for secret in (token, typed, "wrong-secret-1", PASSWORD):
        assert secret not in logs, secret


def test_asyncssh_options_are_exact(monkeypatch):
    """asyncssh 의 () 기본값은 서버 프로세스의 키·설정·에이전트·GSS·X.509 신뢰를 읽는다. 끄는 값을 하나하나 넘긴다.

    preferred_auth 에 publickey 가 없어 위 HOME 테스트는 client_keys 하나만 바뀌어서는 실패하지 않는다. 그래서
    넘기는 인자 자체를 본다.
    """
    seen: dict = {}

    async def fake_connect(host, **kw):
        seen.update(host=host, **kw)
        return "conn"

    async def fake_fetch(host, port, **kw):
        seen.update(fetch=(host, port, kw))
        return asyncssh.generate_private_key("ssh-ed25519").convert_to_public()

    monkeypatch.setattr(ssh.asyncssh, "connect", fake_connect)
    monkeypatch.setattr(ssh.asyncssh, "get_server_host_key", fake_fetch)
    pinned = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    client = ssh.Client(PASSWORD)
    assert asyncio.run(ssh.connect("10.0.5.21", 2222, "tester", client, pinned, 7.0)) == "conn"
    factory = seen.pop("client_factory")
    trusted, ca, revoked = seen.pop("known_hosts")
    assert seen == {
        "host": "10.0.5.21",
        "port": 2222,
        "username": "tester",
        "client_keys": None,
        "agent_path": None,
        "agent_forwarding": False,
        "config": None,
        "gss_host": None,
        "gss_auth": False,
        "gss_kex": False,
        "host_based_auth": False,
        "x509_trusted_certs": None,
        "x509_trusted_cert_paths": None,
        "preferred_auth": "keyboard-interactive,password",
        "connect_timeout": 7.0,
        "keepalive_interval": 30,
        "x11_forwarding": False,
    }
    assert all(isinstance(k, asyncssh.SSHKey) for k in trusted), "글자는 파일 경로로 읽힌다"
    assert [k.export_public_key().decode() for k in trusted] == [pinned] and ca == revoked == []
    assert factory() is client, "부른 쪽이 접속 뒤에 그 client 를 본다"
    assert isinstance(client, asyncssh.SSHClient)
    assert client.kbdint_auth_requested() == "" and client.kbdint_auth_requested() is None
    assert not client.failed, "아직 보내지 않았다"
    assert client.kbdint_challenge_received("", "", "", [("암호: ", False)]) == [PASSWORD]
    assert client.failed, "보냈는데 인증되지 않았다"
    assert client.password_auth_requested() is None, (
        "비밀번호는 접속마다 한 번 (password= 를 넘기지 않는다)"
    )
    assert client.kbdint_challenge_received("", "", "", [("암호: ", False)]) is None
    assert client.kbdint_challenge_received("", "안내", "", []) == []
    assert client.kbdint_challenge_received("", "", "", [("a", False), ("b", False)]) is None
    other = ssh.Client(PASSWORD)
    assert other.password_auth_requested() == PASSWORD and other.password_auth_requested() is None
    assert other.kbdint_challenge_received("", "", "", [("암호: ", False)]) is None
    other.auth_completed()  # 노드가 받아 줬다
    assert not other.failed

    host_key, fingerprint = asyncio.run(ssh.fetch_host_key("10.0.5.21", 2222, 3.0))
    assert seen["fetch"] == ("10.0.5.21", 2222, {"config": None}), "~/.ssh/config 를 읽지 않는다"
    assert host_key.startswith("ssh-ed25519 ") and fingerprint.startswith("SHA256:")


# ---------------------------------------------------------------------- 관리 API (SSH)


def test_admin_ssh_endpoints(client, app, repo, admin, sshd, fake_report):
    base = "/api/v1/admin/nodes/nas01"
    for body in (
        {"host": "a b"},
        {"host": "nas\x00"},
        {"host": "10.0.5.21:22"},
        {"host": "x" * 256},
        {"host": 5},
        {"port": 0},
        {"port": 70000},
        {"port": True},
        {"port": "22"},
        {"port": 22.5},
    ):
        r = client.put(f"{base}/ssh?kind=storage", json=body, headers=auth(admin))
        assert r.status_code == 422, body
    r = client.put(f"{base}/ssh", json={"host": " nas01.lab ", "port": 2222}, headers=auth(admin))
    assert r.status_code == 200
    assert (r.json()["ssh_host"], r.json()["ssh_port"], r.json()["ssh_fingerprint"]) == (
        "nas01.lab",
        2222,
        None,
    )
    r = client.put(f"{base}/ssh", json={"host": "fe80::1", "port": None}, headers=auth(admin))
    assert (r.json()["ssh_host"], r.json()["ssh_port"]) == ("fe80::1", None), "IPv6 는 그대로"
    r = client.put(f"{base}/ssh", json={"host": "", "port": None}, headers=auth(admin))
    assert (r.json()["ssh_host"], r.json()["ssh_port"]) == (None, None), "빈 주소는 보고된 IP"
    assert repo.ssh_target("storage", "nas01") is None, "남는 값이 없는 행은 지운다"

    server = sshd(mode="password")
    point(client, admin, server)
    r = client.delete(f"{base}/ssh-key", headers=auth(admin))
    assert r.status_code == 204
    (nas,) = client.get("/api/v1/admin/nodes", headers=auth(admin)).json()
    assert (nas["ssh_host"], nas["ssh_port"], nas["ssh_fingerprint"]) == (
        "127.0.0.1",
        server.port,
        None,
    ), "초기화는 키만 지운다"
    r = client.patch(f"{base}?kind=storage", json={"display_name": "백업"}, headers=auth(admin))
    assert (r.json()["display_name"], r.json()["ssh_port"]) == ("백업", server.port), (
        "PATCH 도 채운다"
    )

    account(repo, "user1")
    user = login(client, "user1")
    assert client.post(f"{base}/ssh-key", headers=auth(user)).status_code == 403
    assert client.put(f"{base}/ssh", json={}, headers=auth(user)).status_code == 403
    assert client.delete(f"{base}/ssh-key", headers=auth(user)).status_code == 403
    for method in ("post", "delete"):
        r = getattr(client, method)("/api/v1/admin/nodes/nope/ssh-key", headers=auth(admin))
        assert r.status_code == 404, method
    assert (
        client.put("/api/v1/admin/nodes/nope/ssh", json={}, headers=auth(admin)).status_code == 404
    )

    app.state.engine.ingest(fake_report(now=T0, node="nas01"))  # 같은 식별자의 GPU 노드
    r = client.post(f"{base}/ssh-key", headers=auth(admin))
    assert (r.status_code, r.json()["detail"]) == (409, "종류를 지정한다 (?kind=gpu|storage)")


def test_pin_refuses_an_agent_chosen_name(client, app, admin, storage_report):
    """보고된 주소가 IP 가 아니면 키를 가져오러 가지도 않는다 (에이전트가 정한 이름은 풀지 않는다)."""
    app.state.storage.ingest(storage_report(now=T0 + 1, node="nas01", ip="nas01.lab"))
    r = client.post("/api/v1/admin/nodes/nas01/ssh-key", headers=auth(admin))
    assert (r.status_code, r.json()["detail"]) == (
        502,
        "호스트 키를 가져오지 못했다: 보고된 주소를 쓸 수 없다",
    )
    app.state.storage.ingest(storage_report(now=T0 + 2, node="nas01", ip=None))
    r = client.post("/api/v1/admin/nodes/nas01/ssh-key", headers=auth(admin))
    assert r.json()["detail"] == "호스트 키를 가져오지 못했다: 노드 주소가 없다"


def test_node_deletion_removes_ssh_target(client, app, repo, admin, sshd, fake_report):
    server = sshd(mode="password")
    point(client, admin, server)
    app.state.engine.ingest(fake_report(now=T0, node="fake01"))
    point(client, admin, server, key="fake01", kind="gpu")
    assert set(repo.ssh_targets()) == {("storage", "nas01"), ("gpu", "fake01")}
    app.state.clock.now += 120  # 둘 다 끊긴다
    assert (
        client.delete("/api/v1/admin/nodes/nas01?kind=storage", headers=auth(admin)).status_code
        == 204
    )
    assert client.delete("/api/v1/admin/nodes/fake01", headers=auth(admin)).status_code == 204
    assert repo.ssh_targets() == {}, "다시 등록되는 노드가 옛 주소·키를 이어받지 않는다"


def test_gpu_node_terminal(client, app, repo, admin, sshd, fake_report, share):
    app.state.engine.ingest(fake_report(now=T0, node="fake01"))
    share(app, "gpu", "fake01")
    server = sshd(mode="both")
    point(client, admin, server, key="fake01", kind="gpu")
    account(repo, "user1")
    user = login(client, "user1")
    with client.websocket_connect("/api/v1/terminal/gpu/fake01/ws") as ws:
        open_terminal(ws, user)
        read_until(ws, b"size 100x30")
    assert server.events[:2] == [("begin", "tester"), ("kbdint", True)], "키보드 대화형이 먼저"


def test_kbdint_is_tried_once_per_connection(client, app, repo, admin, sshd):
    """키보드 대화형이 실패하면 asyncssh 는 방법을 처음부터 다시 고른다. 한 접속에 한 번만 해야 노드의 MaxAuthTries·
    fail2ban 까지 같은 비밀번호를 되풀이하지 않는다.
    """
    server = sshd(mode="kbdint")
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")
    started = time.monotonic()
    ssh_fails(client, user, "인증에 실패했다", password="wrong-pass")
    assert time.monotonic() - started < 5, "제한 시간까지 되풀이하지 않는다"
    assert server.count("kbdint") == 1


# ---------------------------------------------------------------------- 서버별 권한 (access.py)


def _builtin(client, admin: str) -> dict:
    return next(
        g for g in client.get("/api/v1/admin/groups", headers=auth(admin)).json() if g["builtin"]
    )


def _set_builtin_nodes(client, admin: str, nodes: list[dict]) -> None:
    builtin = _builtin(client, admin)
    r = client.put(
        f"/api/v1/admin/groups/{builtin['id']}/nodes", json={"nodes": nodes}, headers=auth(admin)
    )
    assert r.status_code == 200, r.text


def test_hidden_and_view_only_nodes_cannot_open_a_terminal(client, app, repo, admin, sshd):
    """보지 못하는 노드는 없는 노드와 같이 4404, 보기 수준이면 4403 이다. 관리자는 미배정 노드도 연다."""
    server = sshd(mode="password")
    point(client, admin, server)
    account(repo, "user1")
    user = login(client, "user1")

    _set_builtin_nodes(client, admin, [])
    refused_before_ssh(client, user, 4404, "노드가 없다: nas01")
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, admin)

    _set_builtin_nodes(client, admin, [{"kind": "storage", "key": "nas01", "level": "view"}])
    refused_before_ssh(client, user, 4403, tg.NO_ACCESS)
    assert server.count("begin") == 1, "권한이 없으면 노드에 접속하지 않는다 (관리자 접속 하나뿐)"

    _set_builtin_nodes(client, admin, [{"kind": "storage", "key": "nas01", "level": "use"}])
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, user)


def test_losing_access_closes_open_terminals_right_away(client, app, repo, admin, sshd):
    """그룹을 고치면 열린 터미널이 30초를 기다리지 않고 권한을 다시 본다. 보기로 내려가도 닫힌다."""
    server = sshd(mode="password")
    point(client, admin, server)
    user_id = account(repo, "user1")
    user = login(client, "user1")
    r = client.post("/api/v1/admin/groups", json={"name": "스토리지팀"}, headers=auth(admin))
    team = r.json()["id"]
    client.put(
        f"/api/v1/admin/groups/{team}/members", json={"account_ids": [user_id]}, headers=auth(admin)
    )
    nodes = {"nodes": [{"kind": "storage", "key": "nas01", "level": "use"}]}
    client.put(f"/api/v1/admin/groups/{team}/nodes", json=nodes, headers=auth(admin))
    _set_builtin_nodes(client, admin, [{"kind": "storage", "key": "nas01", "level": "view"}])

    with client.websocket_connect(WS) as ws:
        open_terminal(ws, user)
        started = time.monotonic()
        r = client.put(
            f"/api/v1/admin/groups/{team}/members", json={"account_ids": []}, headers=auth(admin)
        )
        assert r.status_code == 200
        refused(ws, 4403, terminal_api.ACCESS_ENDED)
        assert time.monotonic() - started < 5, "주기(30초)를 기다리지 않는다"

    client.put(
        f"/api/v1/admin/groups/{team}/members", json={"account_ids": [user_id]}, headers=auth(admin)
    )
    with client.websocket_connect(WS) as ws:
        open_terminal(ws, user)
        assert client.delete(f"/api/v1/admin/groups/{team}", headers=auth(admin)).status_code == 204
        refused(ws, 4403, terminal_api.ACCESS_ENDED)
