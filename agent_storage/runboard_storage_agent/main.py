"""runboard-storage-agent CLI.

runboard-storage-agent run [--config PATH] [--server URL] [--token T] [--node NAME] [--node-id ID]
                           [--interval S] [--fake] [--fake-degraded] [--once] [--print] [--log-level L]
runboard-storage-agent version

interval(기본 10초)마다 수집해 보고한다. SMART·zpool·du 는 워커 스레드에서 따로 돌고 루프는 그 결과만 쓴다
(collector/system.py). 종료 코드: 0 정상, 1 --once 의 수집·전송 실패, 2 설정 오류.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from runboard_storage_agent import __version__
from runboard_storage_agent.collector import make_collector
from runboard_storage_agent.config import DEFAULT_CONFIG_PATH, AgentConfig, load_config
from runboard_storage_agent.reporter import Reporter

log = logging.getLogger("runboard_storage_agent")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="runboard-storage-agent", description="RunBoard 스토리지 노드 에이전트"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="수집·보고 루프 실행")
    run.add_argument("--config", type=Path, help=f"TOML 설정 파일 (기본 {DEFAULT_CONFIG_PATH})")
    run.add_argument("--server", help="서버 URL. 예: http://<서버 주소>:55400")
    run.add_argument("--token", help="노드 토큰")
    run.add_argument("--node", dest="node_name", help="노드 이름 (기본 짧은 호스트명)")
    run.add_argument(
        "--node-id", help="고정 노드 식별자. 재부팅·호스트명 변경 뒤에도 같은 노드로 인식된다"
    )
    run.add_argument("--interval", type=float, help="수집·보고 주기 초 (기본 10)")
    run.add_argument("--fake", action="store_true", help="가짜 수집기 사용")
    run.add_argument(
        "--fake-degraded",
        action="store_true",
        help="가짜 수집기의 md0 을 degraded 로, 디스크 하나를 SMART 실패로",
    )
    run.add_argument(
        "--once",
        action="store_true",
        help="한 번만 수집·보고하고 종료. SMART·zpool 을 먼저 읽고 du 는 건너뛴다",
    )
    run.add_argument(
        "--print", dest="print_json", action="store_true", help="보고 JSON 을 stdout 에 출력"
    )
    run.add_argument("--log-level", default="INFO")

    sub.add_parser("version", help="버전 출력")
    return parser


def _overrides_from_args(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "server_url": args.server,
        "token": args.token,
        "node_name": args.node_name,
        "node_id": args.node_id,
        "interval": args.interval,
        "collector": "fake" if args.fake else None,
        "fake": {"degraded": True} if args.fake_degraded else None,
    }


def run_loop(
    cfg: AgentConfig,
    *,
    once: bool,
    print_json: bool,
    stop: threading.Event,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """interval 마다 수집·전송한다. print 도 전송과 같은 때 한다."""
    collector = make_collector(cfg)
    reporter = (
        Reporter(cfg.server_url, cfg.token or "", timeout=cfg.timeout, clock=clock)
        if cfg.server_url
        else None
    )
    log.info(
        "시작: node=%s collector=%s server=%s 주기=%gs smart=%s",
        cfg.node_name,
        cfg.collector,
        cfg.server_url or "(전송 안 함)",
        cfg.interval,
        "켬" if cfg.smart else "끔",
    )
    exit_code = 0
    try:
        if once:
            collector.prime()
        else:
            collector.start()
        while not stop.is_set():
            started = clock()
            try:
                report = collector.collect()
            except Exception:
                log.exception("수집 실패")
                if once:
                    return 1
                stop.wait(cfg.interval)
                continue

            if reporter is not None and not reporter.ready(clock()):
                ok = False  # 백오프 중. 다음 주기에 다시 본다
            else:
                if print_json:
                    print(report.model_dump_json(indent=2), flush=True)
                ok = reporter.send(report) if reporter else True
            if once:
                exit_code = 0 if ok else 1
                break

            elapsed = clock() - started
            stop.wait(max(0.0, cfg.interval - elapsed))
    finally:
        collector.close()
        if reporter:
            reporter.close()
    return exit_code


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0

    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")  # Windows 콘솔에서 한글 로그가 깨지지 않게
    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    try:
        cfg = load_config(args.config, overrides=_overrides_from_args(args))
    except (OSError, ValueError, TypeError) as exc:  # 없거나 읽을 수 없는 파일, 잘못된 값
        log.error("설정 오류: %s", exc)
        return 2

    if not cfg.server_url and not args.print_json:
        log.error("--server 또는 --print 중 하나는 필요하다")
        return 2
    if cfg.server_url and not cfg.token:
        log.error("--token (또는 RUNBOARD_TOKEN) 이 필요하다")
        return 2

    stop = threading.Event()

    def _handle_signal(signum, frame):
        log.info("종료 신호 수신 (%s)", signum)
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _handle_signal)

    return run_loop(cfg, once=args.once, print_json=args.print_json, stop=stop)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
