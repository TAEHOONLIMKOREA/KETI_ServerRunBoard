"""asyncssh 호출: 호스트 키 가져오기와 비밀번호 로그인. 서버 프로세스의 SSH 신원·설정은 하나도 쓰지 않는다.

asyncssh 인자의 기본값 () 는 '서버 프로세스의 것을 읽는다' 는 뜻이다: ~/.ssh/id_* 키(client_keys), ~/.ssh/config,
ssh-agent, Kerberos(GSS), ~/.ssh 의 X.509 신뢰 목록. 그래서 끄는 값(None·False)을 하나하나 넘긴다.
known_hosts 에는 등록한 키 객체 하나만 넣는다. 글자를 넣으면 asyncssh 가 파일 경로로 읽는다.
"""

from __future__ import annotations

import asyncio

import asyncssh

KEEPALIVE_S = 30


class FetchError(Exception):
    """호스트 키를 가져오지 못했다. 메시지는 화면에 보이는 짧은 까닭이다."""


class Client(asyncssh.SSHClient):
    """접속 하나의 클라이언트 쪽. 비밀번호는 접속마다 한 번만 보낸다 (키보드 대화형이든 password 든 먼저 묻는 쪽).
    실패하면 asyncssh 가 서버가 알려 준 방법을 처음부터 다시 고르는데, 그때 또 보내면 실패한 접속 하나가 노드에
    실패를 둘 이상 남겨 노드의 fail2ban 에 일찍 걸린다.

    키보드 대화형은 질문이 하나인 라운드에 질문 글자와 상관없이 비밀번호로 답한다. PAM 질문은 '암호: ' 처럼
    번역돼 있어 asyncssh 기본 처리('password' 를 찾는다)로는 답하지 못한다.

    접속마다 새로 만들어 connect 에 넘기고, 접속이 끝나면(성공·오류·취소) failed 를 본다.
    """

    def __init__(self, password: str) -> None:
        self._password = password
        self._sent = False  # 이 접속에서 비밀번호를 보냈다
        self._authenticated = False  # 노드가 인증을 받아 줬다
        self._kbdint_tried = False

    @property
    def failed(self) -> bool:
        """비밀번호를 보냈는데 인증되지 않았다. 결과가 어떻든 노드(fail2ban)는 이 접속을 실패로 센다: 거절, 첫 실패에
        끊음(MaxAuthTries 1, ProtocolError), 결과를 기다리다 시간 초과(PAM 지연이 timeout 보다 길다)·취소.
        """
        return self._sent and not self._authenticated

    def _once(self) -> str | None:
        """보낼 비밀번호. 이 접속에서 이미 보냈으면 None (그 방법을 그만둔다)."""
        if self._sent:
            return None
        self._sent = True
        return self._password

    def auth_completed(self) -> None:
        self._authenticated = True

    def password_auth_requested(self) -> str | None:
        return self._once()

    def kbdint_auth_requested(self) -> str | None:
        # 다시 고를 때 키보드 대화형을 또 시작하지 않는다 (보낼 비밀번호가 없어 시작해도 그만둔다)
        if self._kbdint_tried:
            return None
        self._kbdint_tried = True
        return ""  # 하위 방법은 서버가 고른다

    def kbdint_challenge_received(
        self, name: str, instructions: str, lang: str, prompts: list[tuple[str, bool]]
    ) -> list[str] | None:
        if len(prompts) == 1:
            password = self._once()
            return None if password is None else [password]
        # 안내만 있는 라운드는 빈 답, 질문이 여럿이면 답하지 않고 다음 방법(password)으로 넘어간다
        return [] if not prompts else None


async def fetch_host_key(host: str, port: int, timeout: float) -> tuple[str, str]:
    """노드의 호스트 키 (OpenSSH 공개 키 한 줄, 'SHA256:…' 지문). 키 교환까지만 하고 끊는다 (자격 증명을 보내지 않는다).

    config=None 이라 ~/.ssh/config 를 읽지 않는다. GSS·X.509 신뢰·known_hosts 는 asyncssh 가 이 호출에서 늘 끈다.
    """
    try:
        key = await asyncio.wait_for(asyncssh.get_server_host_key(host, port, config=None), timeout)
    except asyncio.TimeoutError:
        raise FetchError("응답이 없다") from None
    except (OSError, ValueError):  # 연결 거부·이름 풀기 실패 등
        raise FetchError("연결할 수 없다") from None
    except asyncssh.Error:
        raise FetchError("SSH 서버와 키를 주고받지 못했다") from None
    if key is None:
        raise FetchError("서버가 호스트 키를 보내지 않았다")
    return key.export_public_key("openssh").decode("ascii").strip(), key.get_fingerprint()


async def connect(
    host: str, port: int, username: str, client: Client, pinned: str, timeout: float
) -> asyncssh.SSHClientConnection:
    """비밀번호 로그인 (키보드 대화형, 안 되면 password). 비밀번호는 client(이 접속의 Client)가 둘 중 한 번만 보낸다
    (password= 로 넘기면 asyncssh 가 키보드 대화형이 실패한 뒤 password 로 한 번 더 보낸다). 개인 키는 쓰지 않는다.
    등록한 키(pinned, OpenSSH 공개 키 한 줄)를 내는 서버만 믿는다.

    timeout 은 TCP 연결·키 교환·인증을 합친 제한이다. 실패: asyncssh.KeyImportError(등록한 키가 깨졌다, 접속 전),
    SASLPrepError(ValueError, SASLprep 이 받지 않는 SSH 계정, 접속 전), asyncssh.HostKeyNotVerifiable(다른 키),
    asyncssh.PermissionDenied(인증), OSError·ValueError(IDNA 로 바꿀 수 없는 주소)·asyncio.TimeoutError(연결),
    그 밖의 asyncssh.Error. 비밀번호를 보낸 뒤의 실패는 어느 것이든 노드가 실패로 세므로 부른 쪽은 client.failed 로
    센다. 보내기 전에 끝난 접속(주소·TCP 오류, 호스트 키 불일치, 접속 전 오류, 인증 전 시간 초과)은 세지 않는다.
    """
    return await asyncssh.connect(
        host,
        port=port,
        username=username,
        client_keys=None,
        agent_path=None,
        agent_forwarding=False,
        known_hosts=([asyncssh.import_public_key(pinned)], [], []),
        config=None,
        gss_host=None,
        gss_auth=False,
        gss_kex=False,
        host_based_auth=False,
        x509_trusted_certs=None,
        x509_trusted_cert_paths=None,
        preferred_auth="keyboard-interactive,password",
        connect_timeout=timeout,
        keepalive_interval=KEEPALIVE_S,
        x11_forwarding=False,
        client_factory=lambda: client,  # 부른 쪽이 접속 뒤에 client.failed 를 본다
    )
