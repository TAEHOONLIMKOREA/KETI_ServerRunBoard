"""runboard-server 관리 명령: nodes (돌고 있는 서버의 관리 API 호출) 와 accounts (DB 직접).

    runboard-server nodes list                       [--kind gpu|storage] [--server URL] [--user 아이디]
    runboard-server nodes rename <노드> <화면 이름>  [--kind gpu|storage] [--server URL] [--user 아이디]
    runboard-server nodes remove <노드> [--yes]      [--kind gpu|storage] [--server URL] [--user 아이디]
    runboard-server accounts list                        [--config PATH]
    runboard-server accounts create <아이디> --name … --affiliation … [--email …] [--role …] [--password-stdin]
    runboard-server accounts set-role <아이디> <role>    [--config PATH]
    runboard-server accounts reset-password <아이디>     [--password-stdin]
    runboard-server accounts delete <아이디> [--yes]

nodes: GPU 노드와 스토리지 노드를 함께 다룬다. --kind 를 주면 그 종류만 보고 그 안에서 <노드> 를 찾는다.
<노드> 는 식별자·화면 이름·호스트명 중 하나로, 노드 하나에만 맞아야 한다. 서버 주소는 --server (nodes
바로 뒤에 적어도 된다), 없으면 RUNBOARD_SERVER_URL, 그것도 없으면 http://127.0.0.1:8000. 관리 API 는 로그인이
필요하므로 --user(또는 RUNBOARD_USER)로 관리자 로그인한다. 비밀번호는 RUNBOARD_PASSWORD 또는 물어서 받는다.
accounts: 돌고 있는 서버가 아니라 DB 를 직접 고친다 (settings.ini·runboard.yaml 을 읽는다). 마지막 관리자는
내리거나 지울 수 없다. 처음 관리자는 'accounts create <아이디> … --role admin' 으로 만들거나, 웹에서 가입한 뒤
'accounts set-role <아이디> admin' 으로 올린다.
API·연결 오류는 사유를 보여 주고 1, 사용법 오류는 2 (argparse) 로 끝난다.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import os
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection, Sequence
from http.client import HTTPException, InvalidURL
from pathlib import Path
from typing import Any

from runboard_server.accounts import (
    check_affiliation,
    check_email,
    check_login_id,
    check_name,
    check_password,
    hash_password,
)
from runboard_server.errors import Conflict, Invalid

DEFAULT_SERVER = "http://127.0.0.1:8000"
SERVER_ENV = "RUNBOARD_SERVER_URL"
USER_ENV = "RUNBOARD_USER"
PASSWORD_ENV = "RUNBOARD_PASSWORD"
TIMEOUT_S = 10.0
NODES_API = "/api/v1/admin/nodes"
LOGIN_API = "/api/v1/auth/login"
LOGOUT_API = "/api/v1/auth/logout"
# 웹 format.ts 의 connLabel 과 같다
CONN_LABEL = {"online": "정상", "delayed": "지연", "offline": "비활성화"}
ROLE_LABEL = {"pending": "대기자", "user": "이용자", "admin": "관리자"}
KIND_LABEL = {"gpu": "GPU", "storage": "스토리지"}
# 다시 등록될 때 받는 자동 이름 (서버 설정의 display_name_prefix 기본값)
KIND_NAME = {"gpu": "Server_n", "storage": "Storage_n"}
FIELD_LABEL = {"display_name": "화면 이름"}
NODE_HELP = "노드 하나에만 맞는 식별자·화면 이름·호스트명"
KIND_HELP = "gpu(GPU 서버) 또는 storage(스토리지 노드)만 본다. 식별자가 두 종류에서 겹칠 때 고른다"
SERVER_HELP = f"서버 주소 (기본: {SERVER_ENV}, 없으면 {DEFAULT_SERVER})"
USER_HELP = (
    f"관리자 아이디로 로그인 (기본: {USER_ENV}). 비밀번호는 {PASSWORD_ENV} 또는 물어서 받는다"
)


class CliError(Exception):
    """사유를 그대로 보여 주고 종료 코드 1 로 끝나는 실패."""


# ---------------------------------------------------------------------- HTTP


def http(
    method: str, url: str, body: Any = None, headers: dict[str, str] | None = None
) -> tuple[int, bytes]:
    """요청 하나를 보내 (상태 코드, 본문) 을 돌려준다. 4xx·5xx 응답도 그대로 돌려준다.

    CLI 의 HTTP 는 전부 여기를 지난다. 테스트는 이 함수를 FastAPI TestClient 로 바꿔 끼운다.
    headers 는 세션 헤더(Authorization: Session <토큰>) 같은 추가 헤더다.
    """
    data = None if body is None else json.dumps(body).encode("utf-8")
    head = {"Accept": "application/json"}
    if data is not None:
        head["Content-Type"] = "application/json"
    if headers:
        head.update(headers)
    try:
        req = urllib.request.Request(url, data=data, headers=head, method=method)
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read()
    # 포트가 숫자가 아닌 주소 등. InvalidURL 도 HTTPException 이라 아래보다 먼저 잡는다
    except (ValueError, InvalidURL) as exc:
        raise CliError(f"서버 주소가 올바르지 않다: {url} ({exc})") from None
    except OSError as exc:  # 연결 거부, 이름 풀이 실패, 시간 초과. URLError 도 OSError 다
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        raise CliError(f"서버에 연결할 수 없다: {url} ({reason})") from None
    except HTTPException as exc:  # HTTP 가 아닌 포트에 붙었다 (BadStatusLine 등)
        raise CliError(f"RunBoard 서버의 응답이 아니다: {url} ({exc!r})") from None


def call(
    server: str, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
) -> Any:
    """관리 API 를 부르고 JSON 본문을 돌려준다. 오류 응답이면 서버가 적은 사유로 CliError.

    RunBoard 는 오류도 JSON 으로 준다. 서버 안에서 처리하지 못한 예외(500)만 'Internal Server Error' 글자다.
    401 은 로그인이 없거나 관리자가 아니다 (관리 API 는 관리자만). --user 로 로그인하라고 알린다.
    """
    url = server + path
    status, raw = http(method, url, body, headers)
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        if status < 500:  # HTTP 는 맞지만 다른 서버다 (웹 서버의 HTML 등)
            raise CliError(f"RunBoard 서버의 응답이 아니다 (HTTP {status}): {url}") from None
        payload = None
    if status == 401:
        raise CliError("관리자 계정으로 로그인해야 한다: --user <아이디>")
    if status >= 500:
        raise CliError(
            _detail(payload) or f"서버에서 오류가 났다 (HTTP {status}): {url}. 서버 로그를 본다"
        )
    if status >= 400:
        raise CliError(_detail(payload) or f"요청이 실패했다 (HTTP {status}): {url}")
    return payload


def _detail(payload: Any) -> str | None:
    """FastAPI 오류 본문의 사유. 검증 오류(422)는 항목마다 이어 붙인다."""
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        return " / ".join(_issue(i) for i in detail if isinstance(i, dict)) or None
    return None


def _issue(issue: dict) -> str:
    """서버가 직접 쓴 문장(Value error)은 그대로, pydantic 기본 문장은 항목 이름을 앞에 붙인다 (웹 api.ts 와 같다)."""
    msg = str(issue.get("msg", ""))
    if msg.startswith("Value error, "):
        return msg.removeprefix("Value error, ")
    loc = issue.get("loc") or []
    field = str(loc[-1]) if len(loc) > 1 else ""
    return f"{FIELD_LABEL.get(field, field)}: {msg}" if field else msg


def server_url(value: str | None) -> str:
    """--server, RUNBOARD_SERVER_URL, 기본 주소 순. 스킴이 없으면 http:// 로 본다 (서버는 HTTP 만 연다)."""
    url = (value or os.environ.get(SERVER_ENV) or DEFAULT_SERVER).strip()
    if "://" not in url:
        url = f"http://{url}"
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError as exc:  # 닫히지 않은 IPv6 대괄호 등
        raise CliError(f"서버 주소가 올바르지 않다: {url} ({exc})") from None
    if parts.scheme not in ("http", "https"):
        raise CliError(f"서버 주소는 http:// 로 시작한다: {url}")
    if not parts.hostname:
        raise CliError(f"서버 주소에 호스트가 없다: {url}")
    return url.rstrip("/")


# ---------------------------------------------------------------------- 노드 찾기·표


def _login(server: str, user: str) -> str:
    """관리자로 로그인하고 세션 토큰을 돌려준다. 관리자가 아니면 로그아웃하고 CliError."""
    password = os.environ.get(PASSWORD_ENV) or getpass.getpass(f"{user} 비밀번호: ")
    status, raw = http("POST", server + LOGIN_API, {"login_id": user, "password": password})
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = None
    if status == 429:
        raise CliError(_detail(payload) or "로그인 시도가 너무 많다. 잠시 뒤 다시 한다")
    if status >= 400:
        raise CliError(_detail(payload) or "아이디 또는 비밀번호가 맞지 않다")
    if not isinstance(payload, dict) or "token" not in payload:
        raise CliError(f"RunBoard 서버의 응답이 아니다: {server}{LOGIN_API}")
    token = payload["token"]
    if (payload.get("account") or {}).get("role") != "admin":
        _logout(server, {"Authorization": f"Session {token}"})
        raise CliError(f"관리자 계정이 아니다: {user}")
    return token


def _logout(server: str, headers: dict[str, str]) -> None:
    with contextlib.suppress(CliError):
        http("POST", server + LOGOUT_API, None, headers)


def _nodes(
    server: str, headers: dict[str, str] | None = None, kind: str | None = None
) -> list[dict]:
    """관리용 노드 목록 (GPU 다음에 스토리지). kind 를 주면 그 종류만."""
    nodes = call(server, "GET", NODES_API, headers=headers)
    if not isinstance(nodes, list):
        raise CliError(f"RunBoard 서버의 응답이 아니다: {server}{NODES_API}")
    if kind is not None:
        nodes = [n for n in nodes if _kind(n) == kind]
    return nodes


def _kind(node: dict) -> str:
    """노드 종류. kind 가 없는 옛 서버의 목록은 전부 GPU 노드다."""
    return node.get("kind") or "gpu"


def resolve(nodes: list[dict], name: str) -> dict:
    """식별자·화면 이름·호스트명 중 하나가 name 인 노드. 노드 하나에만 맞아야 한다. 없거나 여럿이면 CliError.

    식별자가 맞아도 먼저 고르지 않는다. node_id 를 붙여 다시 설치한 노드는 호스트명으로 등록됐던 옛 노드와
    호스트명이 같고 그 호스트명이 옛 노드의 식별자다. 새로 등록된 노드의 식별자가 다른 노드의 화면 이름일
    수도 있다. 이럴 때 말없이 한쪽을 고치거나 지우지 않는다.
    """
    found = [n for n in nodes if name in (n["key"], n["display_name"], n["hostname"])]
    if len(found) == 1:
        return found[0]
    if not found:
        raise CliError(f"노드가 없다: {name}. 'runboard-server nodes list' 로 이름과 식별자를 본다")
    listed = ", ".join(_label(n) for n in found)
    raise CliError(
        f"'{name}' 에 맞는 노드가 {len(found)}개다: {listed}. "
        "노드 하나에만 맞는 화면 이름이나 식별자로 지정한다"
    )


def _label(node: dict) -> str:
    """'Server_1 (GPU, 식별자 fake01, 호스트명 fake01)', 'Storage_1 (스토리지, 식별자 nas01, 호스트명 nas01)'."""
    kind = KIND_LABEL.get(_kind(node), _kind(node))
    return f"{node['display_name']} ({kind}, 식별자 {node['key']}, 호스트명 {node['hostname']})"


def _width(text: str) -> int:
    """터미널에서 차지하는 칸 수. 한글 같은 전각 문자는 두 칸이다."""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in text)


def table(header: Sequence[str], rows: Sequence[Sequence[str]], right: Collection[int] = ()) -> str:
    """칸을 맞춘 표. right 는 오른쪽에 붙일 열 번호."""
    lines = [header, *rows]
    widths = [max(_width(line[i]) for line in lines) for i in range(len(header))]
    out = []
    for line in lines:
        cells = []
        for i, cell in enumerate(line):
            pad = " " * (widths[i] - _width(cell))
            cells.append(pad + cell if i in right else cell + pad)
        out.append("  ".join(cells).rstrip())
    return "\n".join(out)


def ago(seconds: float) -> str:
    """'12초 전'. 웹 format.ts 의 fmtAgo 와 같다."""
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}초 전"
    if s < 3600:
        return f"{s // 60}분 전"
    if s < 86400:
        return f"{s // 3600}시간 전"
    return f"{s // 86400}일 전"


def _status(node: dict) -> str:
    return CONN_LABEL.get(node["conn_status"], node["conn_status"])


def _node_path(node: dict) -> str:
    """고르고 지우는 경로. 식별자가 두 종류에서 겹칠 수 있어 종류를 늘 붙인다."""
    return f"{NODES_API}/{urllib.parse.quote(node['key'], safe='')}?kind={_kind(node)}"


def _confirm(question: str) -> bool:
    try:
        answer = input(f"{question} [y/N] ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() in ("y", "yes")


# ---------------------------------------------------------------------- 명령


def cmd_list(server: str, args: argparse.Namespace, headers: dict[str, str] | None = None) -> int:
    nodes = _nodes(server, headers, args.kind)
    if not nodes:
        print("아직 보고한 노드가 없다.")
        return 0
    header = ("종류", "화면 이름", "식별자", "호스트명", "상태", "마지막 보고", "GPU")
    rows = [
        (
            KIND_LABEL.get(_kind(n), _kind(n)),
            n["display_name"],
            n["key"],
            n["hostname"],
            _status(n),
            ago(n["age_s"]),
            str(n["gpu_count"]) if _kind(n) == "gpu" else "-",
        )
        for n in nodes
    ]
    print(table(header, rows, right={6}))
    return 0


def cmd_rename(server: str, args: argparse.Namespace, headers: dict[str, str] | None = None) -> int:
    node = resolve(_nodes(server, headers, args.kind), args.node)
    out = call(server, "PATCH", _node_path(node), {"display_name": args.name}, headers)
    print(
        f"화면 이름을 바꿨다: {node['display_name']} → {out['display_name']} (식별자 {node['key']})"
    )
    return 0


def cmd_remove(server: str, args: argparse.Namespace, headers: dict[str, str] | None = None) -> int:
    """보고 중인 노드는 서버가 거절한다 (409). 확인은 거절 여부와 상관없이 먼저 받는다.

    스토리지 노드에는 작업·세션이 없어 그 설명을 빼고 묻는다.
    """
    node = resolve(_nodes(server, headers, args.kind), args.node)
    kind = _kind(node)
    if not args.yes:
        if sys.stdin is None or not sys.stdin.isatty():
            raise CliError(
                "확인할 터미널이 없어 지우지 않는다. 터미널에서 실행하거나 --yes 를 붙인다"
            )
        jobs = (
            "열린 작업은 '노드 삭제'로 끝나고 지난 작업·세션 이력은 남는다. "
            if kind == "gpu"
            else ""
        )
        question = (
            f"{_label(node)} 노드를 지운다 (상태 {_status(node)}, 마지막 보고 {ago(node['age_s'])}). "
            f"{jobs}계속할까?"
        )
        if not _confirm(question):
            print("지우지 않았다.")
            return 1
    call(server, "DELETE", _node_path(node), headers=headers)
    print(f"노드를 지웠다: {_label(node)}")
    name = KIND_NAME.get(kind, KIND_NAME["gpu"])
    print(f"이 노드의 에이전트가 다시 보고하면 새 이름({name})으로 다시 등록된다.")
    return 0


# ---------------------------------------------------------------------- 계정 (DB 직접)


def _stamp(ts: float | None) -> str:
    return "-" if ts is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _read_password(args: argparse.Namespace) -> str:
    """--password-stdin 이면 표준 입력 한 줄, 아니면 두 번 물어 확인한다."""
    if getattr(args, "password_stdin", False):
        password = sys.stdin.readline().rstrip("\n")
        if not password:
            raise CliError("표준 입력에서 비밀번호를 읽지 못했다")
        return password
    password = getpass.getpass("비밀번호: ")
    if password != getpass.getpass("비밀번호 확인: "):
        raise CliError("비밀번호가 서로 다르다")
    return password


def _resolve_account(repo, login_id: str):
    account = repo.account_by_login_id(login_id.strip().lower())
    if account is None:
        raise CliError(f"계정이 없다: {login_id}")
    return account


def cmd_accounts_list(repo, args: argparse.Namespace) -> int:
    accounts = repo.list_accounts()
    if not accounts:
        print("등록된 계정이 없다.")
        return 0
    header = ("아이디", "이름", "소속", "역할", "가입", "마지막 로그인")
    rows = [
        (
            a.login_id,
            a.name,
            a.affiliation,
            ROLE_LABEL.get(a.role, a.role),
            _stamp(a.created_ts),
            _stamp(a.last_login_ts),
        )
        for a in accounts
    ]
    print(table(header, rows))
    return 0


def cmd_accounts_create(repo, args: argparse.Namespace) -> int:
    login_id = check_login_id(args.login_id)
    name = check_name(args.name)
    affiliation = check_affiliation(args.affiliation)
    email = check_email(args.email)
    password = check_password(_read_password(args), login_id)
    now = time.time()
    repo.create_account(
        login_id=login_id,
        password_hash=hash_password(password),
        name=name,
        affiliation=affiliation,
        email=email,
        role=args.role,
        created_ts=now,
        approved_ts=now if args.role != "pending" else None,
        approved_by=None,
    )
    print(f"계정을 만들었다: {login_id} ({ROLE_LABEL[args.role]})")
    return 0


def cmd_accounts_set_role(repo, args: argparse.Namespace) -> int:
    account = _resolve_account(repo, args.login_id)
    repo.patch_account(account.id, {"role": args.role}, now=time.time(), actor_login=None)
    print(f"역할을 바꿨다: {account.login_id} → {ROLE_LABEL[args.role]}")
    return 0


def cmd_accounts_reset_password(repo, args: argparse.Namespace) -> int:
    """관리 API 의 재설정처럼 그 계정의 세션을 모두 지운다 (돌고 있는 서버는 5초 캐시 뒤에 본다)."""
    account = _resolve_account(repo, args.login_id)
    password = check_password(_read_password(args), account.login_id)
    repo.set_password(account.id, hash_password(password))
    repo.delete_account_sessions(account.id)
    print(f"비밀번호를 재설정했다: {account.login_id} (로그인 세션을 모두 끝냈다)")
    return 0


def cmd_accounts_delete(repo, args: argparse.Namespace) -> int:
    account = _resolve_account(repo, args.login_id)
    if not args.yes:
        if sys.stdin is None or not sys.stdin.isatty():
            raise CliError(
                "확인할 터미널이 없어 지우지 않는다. 터미널에서 실행하거나 --yes 를 붙인다"
            )
        role = ROLE_LABEL.get(account.role, account.role)
        if not _confirm(f"{account.login_id} ({role}) 계정을 지운다. 계속할까?"):
            print("지우지 않았다.")
            return 1
    repo.delete_account(account.id)
    print(f"계정을 지웠다: {account.login_id}")
    return 0


# ---------------------------------------------------------------------- 명령 등록·실행


def add_commands(parser: argparse.ArgumentParser) -> None:
    """runboard-server 에 관리 명령을 붙인다. 명령 없이 실행하면 지금처럼 서버를 띄운다 (main.py)."""
    commands = parser.add_subparsers(
        dest="command",
        title="관리 명령",
        metavar="{nodes,accounts}",
        description="명령 없이 실행하면 서버를 띄운다. nodes 는 관리 API 호출, accounts 는 DB 직접",
    )
    _add_nodes(commands)
    _add_accounts(commands)


def _add_nodes(commands) -> None:
    nodes = commands.add_parser(
        "nodes",
        help="노드(GPU·스토리지) 목록, 화면 이름 변경, 끊긴 노드 삭제",
        description=f"서버 주소는 --server, 없으면 {SERVER_ENV}, 그것도 없으면 {DEFAULT_SERVER}. "
        "관리 API 는 로그인이 필요하므로 --user 로 관리자 로그인한다",
    )
    nodes.add_argument("--server", metavar="URL", help=SERVER_HELP)
    nodes.add_argument("--user", metavar="아이디", help=USER_HELP)
    nodes.add_argument("--kind", choices=KIND_LABEL, help=KIND_HELP)
    # 동작 뒤에 적어도 된다. 적지 않았을 때 nodes 뒤에 적은 값을 None 으로 덮지 않게 기본값을 두지 않는다
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--server", metavar="URL", default=argparse.SUPPRESS, help=SERVER_HELP)
    common.add_argument("--user", metavar="아이디", default=argparse.SUPPRESS, help=USER_HELP)
    common.add_argument("--kind", choices=KIND_LABEL, default=argparse.SUPPRESS, help=KIND_HELP)
    actions = nodes.add_subparsers(dest="action", metavar="{list,rename,remove}", required=True)

    sub = actions.add_parser("list", parents=[common], help="노드 목록 (대시보드 순서)")
    sub.set_defaults(handler=cmd_list)

    sub = actions.add_parser("rename", parents=[common], help="화면 이름 변경")
    sub.add_argument("node", help=NODE_HELP)
    sub.add_argument(
        "name", help="새 화면 이름. 다른 노드의 화면 이름·식별자·호스트명과 겹치지 않게, 64자 이하"
    )
    sub.set_defaults(handler=cmd_rename)

    sub = actions.add_parser("remove", parents=[common], help="끊긴(비활성화) 노드 삭제")
    sub.add_argument("node", help=NODE_HELP)
    sub.add_argument("-y", "--yes", action="store_true", help="묻지 않고 지운다")
    sub.set_defaults(handler=cmd_remove)


def _add_accounts(commands) -> None:
    accounts = commands.add_parser(
        "accounts",
        help="계정 목록·생성·역할·비밀번호·삭제 (DB 직접)",
        description="돌고 있는 서버가 아니라 DB 를 직접 고친다 (settings.ini·runboard.yaml 을 읽는다)",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=argparse.SUPPRESS, help="runboard.yaml 경로")
    actions = accounts.add_subparsers(
        dest="action", metavar="{list,create,set-role,reset-password,delete}", required=True
    )

    sub = actions.add_parser("list", parents=[common], help="계정 목록")
    sub.set_defaults(handler=cmd_accounts_list)

    sub = actions.add_parser("create", parents=[common], help="계정 생성")
    sub.add_argument("login_id", metavar="아이디", help="영문 소문자·숫자 3~32자")
    sub.add_argument("--name", required=True, help="이름")
    sub.add_argument("--affiliation", required=True, help="소속")
    sub.add_argument("--email", help="이메일 (선택)")
    sub.add_argument("--role", choices=["pending", "user", "admin"], default="pending")
    sub.add_argument(
        "--password-stdin", action="store_true", help="표준 입력에서 비밀번호를 읽는다"
    )
    sub.set_defaults(handler=cmd_accounts_create)

    sub = actions.add_parser("set-role", parents=[common], help="역할 변경")
    sub.add_argument("login_id", metavar="아이디")
    sub.add_argument("role", choices=["pending", "user", "admin"])
    sub.set_defaults(handler=cmd_accounts_set_role)

    sub = actions.add_parser("reset-password", parents=[common], help="비밀번호 재설정")
    sub.add_argument("login_id", metavar="아이디")
    sub.add_argument(
        "--password-stdin", action="store_true", help="표준 입력에서 비밀번호를 읽는다"
    )
    sub.set_defaults(handler=cmd_accounts_reset_password)

    sub = actions.add_parser("delete", parents=[common], help="계정 삭제")
    sub.add_argument("login_id", metavar="아이디")
    sub.add_argument("-y", "--yes", action="store_true", help="묻지 않고 지운다")
    sub.set_defaults(handler=cmd_accounts_delete)


def run(args: argparse.Namespace) -> int:
    """관리 명령 하나를 실행하고 종료 코드를 돌려준다."""
    try:
        if args.command == "accounts":
            return _run_accounts(args)
        return _run_nodes(args)
    except CliError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1


def _run_nodes(args: argparse.Namespace) -> int:
    """nodes 명령. --user 가 있으면 먼저 관리자 로그인하고 세션 헤더를 매 호출에 붙인다."""
    server = server_url(args.server)
    user = getattr(args, "user", None) or os.environ.get(USER_ENV)
    headers = token = None
    if user:
        token = _login(server, user)
        headers = {"Authorization": f"Session {token}"}
    try:
        return args.handler(server, args, headers)
    finally:
        if token is not None:
            _logout(server, headers)


def _run_accounts(args: argparse.Namespace) -> int:
    """accounts 명령. load_server_config 로 DB 에 붙어 저장소를 직접 쓴다."""
    from runboard_server.config import load_server_config
    from runboard_server.db.repo import Repository

    try:
        cfg = load_server_config(getattr(args, "config", None))
    except (FileNotFoundError, ValueError) as exc:
        raise CliError(str(exc)) from None
    repo = Repository(cfg.server.db_url)
    try:
        return args.handler(repo, args)
    except (Conflict, Invalid, ValueError) as exc:
        raise CliError(str(exc)) from None
    finally:
        repo.close()
