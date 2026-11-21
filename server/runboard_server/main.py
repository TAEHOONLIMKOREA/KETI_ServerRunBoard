"""runboard-server 진입점.

    runboard-server [--config runboard.yaml] [--host 0.0.0.0] [--port 8000]
    runboard-server nodes [--user 아이디] list | rename <노드> <화면 이름> | remove <노드> [--yes]
    runboard-server accounts list | create | set-role | reset-password | delete

명령 없이 실행하면 서버를 띄운다. DB 접속 정보는 실행 디렉터리의 settings.ini 에서 읽는다 (RUNBOARD_SETTINGS 로
경로 변경). nodes 는 돌고 있는 서버의 관리 API 를 부르는 명령(cli.py)이라 설정 파일과 DB 를 읽지 않는다.
accounts 는 DB 를 직접 고친다 (cli.py).

lifespan 에서 DB 복원과 10초 주기 tick 태스크를 돌린다 (APScheduler 없이 asyncio). tick 은 연결 판정에
더해 닫힌 5분 버킷을 집계하고 1시간마다 보존 기간이 지난 행을 지운다 (복원 때도 한 번). 스토리지 엔진은
GPU 엔진과 락·시계를 같이 쓰고, 복원과 tick 은 GPU 다음에 따로 한다. 끌 때는 스토리지의 열린 5분 버킷을 쓴다.
사용자·공용 서비스는 DB 에서 읽고 /admin 화면(관리 API)에서 고친다.
노드 터미널(api/terminal.py)은 열린 터미널 목록(app.state.terminals)을 두고, 로그아웃·역할 변경 등 계정 서비스의
세션 종료 알림을 받아 그 계정의 터미널을 바로 닫는다.
서버별 권한(그룹)의 사본은 app.state.access 다. 처음 뜰 때 '전체' 그룹이 없으면 만든다 (그룹이 하나도 없던 DB 면 그때
있던 노드를 모두 넣어 올린 직후의 화면이 전과 같다).
web_dist 가 설정돼 있으면 빌드된 프론트를 / 에서 정적 서빙한다.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from runboard_server import __version__, cli
from runboard_server.access import BUILTIN_NAME, AccessControl
from runboard_server.accounts import AccountError, AccountService
from runboard_server.api import accounts as accounts_api
from runboard_server.api import admin, ingest, query
from runboard_server.api import ports as ports_api
from runboard_server.api import storage as storage_api
from runboard_server.api import terminal as terminal_api
from runboard_server.config import ServerConfig, load_server_config
from runboard_server.core.engine import Engine
from runboard_server.db.repo import Repository
from runboard_server.errors import Conflict, Invalid
from runboard_server.middleware import BodyLimitMiddleware, SecurityHeadersMiddleware
from runboard_server.registry import Registry
from runboard_server.storage.engine import StorageEngine
from runboard_server.terminal.hub import TerminalHub

log = logging.getLogger("runboard_server")

TICK_INTERVAL_S = 10.0
WS_MAX_SIZE = 64 * 1024  # WebSocket 메시지 상한. uvicorn 기본(16 MiB)은 한 메시지를 통째로 모은다


async def _ticker(engine: Engine, storage: StorageEngine, interval: float) -> None:
    """GPU tick 다음에 스토리지 tick. 한쪽이 실패해도 다른 쪽은 돈다."""
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(engine.tick)
        except Exception:
            log.exception("tick 실패")
        try:
            await asyncio.to_thread(storage.tick)
        except Exception:
            log.exception("스토리지 tick 실패")


def create_app(
    cfg: ServerConfig | None = None,
    repo: Repository | None = None,
    *,
    start_scheduler: bool = True,
    use_db: bool = True,
    registry: Registry | None = None,
) -> FastAPI:
    """registry 는 DB 없이(use_db=False) 띄우는 테스트용. 주지 않으면 DB 에서 읽는다."""
    cfg = cfg or load_server_config()
    if repo is None and use_db:
        repo = Repository(cfg.server.db_url)
    engine = Engine(cfg, repo, registry=registry)
    # 스토리지 엔진은 GPU 엔진의 락과 시계를 같이 쓴다 (테스트가 engine.clock 을 바꾸면 둘 다 따라간다).
    # 화면 이름은 두 종류에서 겹치면 안 되므로 서로의 이름을 보게 잇는다. 둘 다 같은 락 안에서 부른다
    storage = StorageEngine(cfg, repo, lock=engine.lock, clock=lambda: engine.clock())
    engine.other_names = storage.names
    storage.other_names = engine.names
    storage.shown_notices = engine.shown_notices
    storage.resolver = lambda: (
        engine.resolver
    )  # 포트 현황의 소유자. 등록 정보가 바뀌면 엔진이 새로 만든다
    # 계정 서비스는 엔진과 같은 시계를 쓴다 (테스트가 engine.clock 을 바꾸면 인증도 따라간다). DB 없으면 None
    accounts = (
        AccountService(
            repo,
            clock=lambda: engine.clock(),
            session_days=cfg.auth.session_days,
            session_max_days=cfg.auth.session_max_days,
        )
        if repo is not None
        else None
    )
    # 열린 터미널·제한. 시계는 엔진 것 (테스트가 실패 기록 구간을 옮긴다)
    terminals = TerminalHub(cfg.terminal, clock=lambda: engine.clock())
    if accounts is not None:
        accounts.add_revoke_listener(terminals.revoked)
    access = AccessControl()
    if repo is not None:
        seeded = repo.ensure_builtin_group(engine.clock())
        if seeded is not None:
            log.info(
                "서버 권한: '%s' 그룹을 만들었다 (GPU 노드 %d개, 스토리지 노드 %d개를 사용 수준으로 넣었다)",
                BUILTIN_NAME,
                *seeded,
            )
        access.set_groups(repo.load_groups())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.restore()
        storage.restore()
        task = (
            asyncio.create_task(_ticker(engine, storage, TICK_INTERVAL_S))
            if start_scheduler
            else None
        )
        db = repo.engine.url.render_as_string(hide_password=True) if repo else "없음"
        log.info("RunBoard server %s 시작 (db=%s)", __version__, db)
        try:
            yield
        finally:
            if task:
                task.cancel()
            try:  # 스토리지의 열린 5분 버킷. 다시 켜면 열린 버킷 없이 시작한다
                storage.flush()
            except Exception:
                log.exception("종료 때 스토리지 버킷 저장 실패")
            if repo is not None:
                repo.close()

    app = FastAPI(title="RunBoard", version=__version__, lifespan=lifespan)
    app.state.config = cfg
    app.state.engine = engine
    app.state.storage = storage
    app.state.repo = repo
    app.state.accounts = accounts
    app.state.terminals = terminals
    app.state.access = access
    app.include_router(ingest.router)
    app.include_router(query.health_router)
    app.include_router(accounts_api.auth_router)
    app.include_router(query.router)
    app.include_router(storage_api.router)
    app.include_router(ports_api.router)
    app.include_router(terminal_api.router)
    app.include_router(admin.router)
    app.include_router(accounts_api.admin_router)
    # 바깥쪽부터: 보안 헤더 → 본문 크기 제한 → 앱 (뒤에 더한 것이 바깥이다)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_exception_handler(Conflict, _conflict)
    app.add_exception_handler(Invalid, _invalid)
    app.add_exception_handler(AccountError, _account_error)
    app.add_exception_handler(RequestValidationError, _validation_error)

    if cfg.server.web_dist:
        _mount_web(app, Path(cfg.server.web_dist))
    return app


async def _conflict(request: Request, exc: Conflict) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


async def _invalid(request: Request, exc: Invalid) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


async def _account_error(request: Request, exc: AccountError) -> JSONResponse:
    """계정 서비스 오류 (속도 제한 429, 자격 증명 401, 현재 비밀번호 422, 가입 마감 409 등)."""
    return JSONResponse(status_code=exc.status, content={"detail": str(exc)})


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI 기본과 같은 422. 되돌려 주는 입력값(input)을 JSON 으로 못 바꾸면 빼고 보낸다.

    NaN 이나 짝 없는 서로게이트(UTF-8 이 아닌 CLI 인자 등)가 든 입력, JSON 이 아닌 Content-Type 의 UTF-8 이 아닌
    본문(입력값이 bytes)은 기본 처리로는 422 대신 500 이 되고, 그 traceback 에 비밀번호가 든 본문이 남는다.
    """
    errors = exc.errors()
    try:
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})
    except ValueError:
        # NaN 은 allow_nan=False, 서로게이트는 UnicodeEncodeError, bytes 는 UnicodeDecodeError
        errors = [{k: v for k, v in e.items() if k != "input"} for e in errors]
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


def _mount_web(app: FastAPI, dist: Path) -> None:
    index = dist / "index.html"
    if not index.is_file():
        log.warning("web_dist 에 index.html 이 없다: %s (API 만 제공)", dist)
        return
    assets = dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")
    dist_resolved = dist.resolve()

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404)
        try:
            candidate = (dist / full_path).resolve() if full_path else None
            if candidate and candidate.is_file() and candidate.is_relative_to(dist_resolved):
                return FileResponse(candidate)
        except (ValueError, OSError):  # NUL(%00)이 든 경로, 너무 긴 이름 등. 그런 파일은 없다
            raise HTTPException(status_code=404) from None
        return FileResponse(index)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runboard-server", description="RunBoard 중앙 서버")
    parser.add_argument("--config", type=Path, help="runboard.yaml 경로 (기본: RUNBOARD_CONFIG)")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--version", action="version", version=__version__)
    cli.add_commands(parser)
    args = parser.parse_args(argv)
    if args.command is not None:
        return cli.run(args)

    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")  # Windows 콘솔에서 한글 로그가 깨지지 않게
    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # asyncssh 는 INFO 부터 SSH 계정을 남긴다 ('Auth failed for user …'). 터미널 접속 메시지의 필드는 로그에 남기지
    # 않으므로(비밀번호를 계정 칸에 잘못 쳐도 남지 않게) 경고부터만 받는다
    logging.getLogger("asyncssh").setLevel(logging.WARNING)
    try:
        cfg = load_server_config(args.config)
    except (FileNotFoundError, ValueError) as exc:  # 값 누락·YAML 검증 실패는 ValueError
        log.error("%s", exc)
        return 2

    import uvicorn

    app = create_app(cfg)
    level = args.log_level.lower()
    uvicorn.run(
        app,
        host=args.host or cfg.server.host,
        port=args.port or cfg.server.port,
        workers=1,
        # DEBUG 에서는 websockets 가 프레임 내용(터미널 비밀번호·입력)을 남기므로 uvicorn 은 info 로 둔다
        log_level="info" if level == "debug" else level,
        ws_max_size=WS_MAX_SIZE,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
